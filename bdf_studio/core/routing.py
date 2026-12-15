"""Validation and topology helpers for the mixer bus routing DAG."""
from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable

from bdf_studio.core.models import BusTrack, Project, SendRoute, Track

MASTER_OUTPUT_TARGET = "master"

RoutingOwner = Track | BusTrack


def routing_owners(project: Project) -> list[RoutingOwner]:
    return [*project.tracks, *project.buses]


def output_target(value: str | None) -> str:
    target = str(value or MASTER_OUTPUT_TARGET).strip()
    return target or MASTER_OUTPUT_TARGET


def active_sends(owner: RoutingOwner) -> list[SendRoute]:
    return [send for send in (owner.sends or []) if float(send.level) > 0.0]


def bus_target_ids(owner: RoutingOwner, include_inactive_sends: bool = False) -> list[str]:
    """Return unique downstream bus ids for one routing owner."""
    targets: list[str] = []
    direct = output_target(getattr(owner, "output_target", MASTER_OUTPUT_TARGET))
    if direct != MASTER_OUTPUT_TARGET:
        targets.append(direct)
    sends = (owner.sends or []) if include_inactive_sends else active_sends(owner)
    for send in sends:
        target = str(send.target_bus_id).strip()
        if target and target not in targets:
            targets.append(target)
    return targets


def validate_project_routing(project: Project) -> None:
    """Validate cross-object mixer routing references and acyclic bus topology."""
    track_ids = [str(track.id) for track in project.tracks]
    bus_ids = [str(bus.id) for bus in project.buses]
    all_ids = track_ids + bus_ids
    duplicates = sorted({item for item in all_ids if all_ids.count(item) > 1})
    if duplicates:
        raise ValueError("track/bus ids must be unique across the routing namespace: " + ", ".join(duplicates))
    bus_id_set = set(bus_ids)

    for bus in project.buses:
        try:
            volume = float(bus.volume)
            pan = float(bus.pan)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"bus {bus.name!r} volume/pan must be finite numbers") from exc
        if not math.isfinite(volume) or not 0.0 <= volume <= 2.0:
            raise ValueError(f"bus {bus.name!r} volume must be finite and within [0, 2]")
        if not math.isfinite(pan) or not -1.0 <= pan <= 1.0:
            raise ValueError(f"bus {bus.name!r} pan must be finite and within [-1, 1]")

    for owner in routing_owners(project):
        label = "bus" if isinstance(owner, BusTrack) else "track"
        direct = output_target(owner.output_target)
        if direct == owner.id:
            raise ValueError(f"{label} {owner.name!r} cannot output to itself")
        if direct != MASTER_OUTPUT_TARGET and direct not in bus_id_set:
            raise ValueError(f"{label} {owner.name!r} outputs to missing bus: {direct}")
        seen_send_targets: set[str] = set()
        seen_send_ids: set[str] = set()
        validate_send_values(owner.sends or [])
        for send in owner.sends or []:
            send_id = str(send.id).strip()
            if not send_id:
                raise ValueError(f"{label} {owner.name!r} has a send with an empty id")
            if send_id in seen_send_ids:
                raise ValueError(f"{label} {owner.name!r} has duplicate send id: {send_id}")
            seen_send_ids.add(send_id)
            target = str(send.target_bus_id).strip()
            if not target:
                raise ValueError(f"{label} {owner.name!r} has a send with an empty target")
            if target == owner.id:
                raise ValueError(f"{label} {owner.name!r} cannot send to itself")
            if target not in bus_id_set:
                raise ValueError(f"{label} {owner.name!r} sends to missing bus: {target}")
            if target in seen_send_targets:
                raise ValueError(f"{label} {owner.name!r} has duplicate sends to bus: {target}")
            seen_send_targets.add(target)

    edges: dict[str, set[str]] = {bus.id: set() for bus in project.buses}
    for bus in project.buses:
        for target in bus_target_ids(bus, include_inactive_sends=False):
            if target in bus_id_set:
                edges[bus.id].add(target)

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str, path: list[str]) -> None:
        if node in visited:
            return
        if node in visiting:
            start = path.index(node) if node in path else 0
            cycle = " -> ".join(path[start:])
            raise ValueError("bus routing cycle detected: " + cycle)
        visiting.add(node)
        for target in sorted(edges.get(node, set())):
            visit(target, [*path, target])
        visiting.remove(node)
        visited.add(node)

    for bus in project.buses:
        visit(bus.id, [bus.id])


def bus_topology(project: Project) -> list[BusTrack]:
    """Return buses in upstream-to-downstream processing order."""
    validate_project_routing(project)
    bus_by_id = {bus.id: bus for bus in project.buses}
    edges: dict[str, set[str]] = {bus.id: set() for bus in project.buses}
    indegree: dict[str, int] = {bus.id: 0 for bus in project.buses}
    for bus in project.buses:
        for target in bus_target_ids(bus, include_inactive_sends=False):
            if target in bus_by_id and target not in edges[bus.id]:
                edges[bus.id].add(target)
                indegree[target] += 1
    order_index = {bus.id: index for index, bus in enumerate(project.buses)}
    queue = deque(sorted((bus_id for bus_id, degree in indegree.items() if degree == 0), key=lambda item: order_index[item]))
    ordered: list[BusTrack] = []
    while queue:
        bus_id = queue.popleft()
        ordered.append(bus_by_id[bus_id])
        for target in sorted(edges[bus_id], key=lambda item: order_index[item]):
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if len(ordered) != len(project.buses):
        raise ValueError("bus routing cycle detected")
    return ordered


def project_uses_bus_routing(project: Project) -> bool:
    """Whether any active routing edge can alter the legacy direct-to-master sum."""
    for owner in routing_owners(project):
        if output_target(owner.output_target) != MASTER_OUTPUT_TARGET:
            return True
        if active_sends(owner):
            return True
    return False


def cleanup_bus_references(project: Project, bus_id: str) -> None:
    """Retarget direct outputs to Master and remove sends that referenced a deleted bus."""
    for owner in routing_owners(project):
        if output_target(owner.output_target) == bus_id:
            owner.output_target = MASTER_OUTPUT_TARGET
        if owner.sends:
            owner.sends = [send for send in owner.sends if send.target_bus_id != bus_id]


def validate_send_values(sends: Iterable[SendRoute]) -> None:
    for send in sends:
        # Field validators normally enforce this at model construction; this helper
        # makes direct in-place mutation paths fail with the same explicit boundary.
        if not 0.0 <= float(send.level) <= 2.0:
            raise ValueError("send level must be finite and within [0, 2]")
