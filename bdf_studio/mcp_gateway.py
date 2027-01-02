"""Progressive-disclosure MCP gateway, unified unit dispatcher, declarative batching, and projection.

Exposes 3 stable top-level MCP tools (``bdf_help``, ``bdf_call``, ``musical_convert``)
to keep the KV-cached tool declaration prefix compact (~1.5k-2.5k tokens instead of ~29k
tokens for 210 flat tools) while routing to all BDF Studio capabilities with automatic
musical-unit translation, lossless argument repair, field projection, and self-healing errors.
"""
from __future__ import annotations

import difflib
import inspect
import json
import math
import re
from typing import Annotated, Any, get_args, get_origin

from pydantic import Field

from bdf_studio.core.models import Project, TimeSignature
from bdf_studio.core.musical_units import (
    annotate_human_units,
    convert_musical_units,
    normalize_clip_local_note_sequence,
    normalize_note_sequence,
    parse_chord_symbol,
    parse_delta_ticks,
    parse_duration_to_seconds,
    parse_duration_to_ticks,
    parse_pitch_class,
    parse_pitch_to_midi,
    parse_position_to_seconds,
    parse_position_to_ticks,
    parse_time_signature,
)
from bdf_studio.mcp_catalog import (
    DOMAIN_BY_ID,
    DOMAINS,
    get_catalog,
    resolve_tool_name,
    search_catalog,
)
from bdf_studio.mcp_catalog.schema import ParamSpec, ToolCatalogEntry

MAX_PIPELINE_STEPS = 32
_STEP_REF_FULL_RE = re.compile(r"^\$([A-Za-z0-9_]+)((?:\.[A-Za-z0-9_]+|\[\d+\])*)$")
_STEP_REF_INLINE_RE = re.compile(r"\$\{([A-Za-z0-9_]+)((?:\.[A-Za-z0-9_]+|\[\d+\])*)\}")
_PATH_TOKEN_RE = re.compile(r"\.([A-Za-z0-9_]+)|\[(\d+)\]")


class GatewayError(ValueError):
    """Structured, self-healing error returned by bdf_call with recovery hints."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        super().__init__(json.dumps(payload, ensure_ascii=False, indent=2))


def _dumps(value: Any) -> str:
    compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(compact) > 65536:
        return compact
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _fallback_project() -> Project:
    return Project(title="Unit Reference", ppq=480, bpm=120.0, time_signature=TimeSignature())


def _resolve_project_for_units(args: dict[str, Any]) -> Project | None:
    project_id = args.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        return None
    from bdf_studio import mcp_server

    try:
        return mcp_server._store().get(project_id.strip())
    except Exception:
        return None


def _get_callable(tool_name: str):
    from bdf_studio import mcp_server

    fn = getattr(mcp_server, tool_name, None)
    if fn is None or not callable(fn):
        raise KeyError(f"tool callable not found: {tool_name}")
    return fn


def _annotation_type_label(ann: Any) -> str:
    if ann is inspect._empty:
        return "any"
    if isinstance(ann, str):
        return ann
    origin = get_origin(ann)
    if origin is None:
        return getattr(ann, "__name__", str(ann))
    inner = ", ".join(_annotation_type_label(a) for a in get_args(ann))
    return f"{getattr(origin, '__name__', str(origin))}[{inner}]"


def _describe_single_tool(entry: ToolCatalogEntry) -> dict[str, Any]:
    fn = _get_callable(entry.name)
    sig = inspect.signature(fn)
    params_out: dict[str, Any] = {}
    for pname, param in sig.parameters.items():
        pspec = entry.params.get(pname)
        info: dict[str, Any] = {
            "type": _annotation_type_label(param.annotation),
            "required": param.default is inspect._empty,
            "description": pspec.description if pspec else "",
        }
        if param.default is not inspect._empty:
            info["default"] = param.default
        if pspec:
            if pspec.unit:
                info["unit"] = pspec.unit
            if pspec.enum:
                info["enum"] = list(pspec.enum)
            if pspec.fields:
                info["fields"] = dict(pspec.fields)
            if pspec.example is not None:
                info["example"] = pspec.example
        params_out[pname] = info

    doc: dict[str, Any] = {
        "name": entry.name,
        "domain": entry.domain,
        "cli": f"bdf-tool {entry.domain} {entry.action}",
        "summary": entry.summary,
        "when_to_use": entry.when_to_use,
        "params": params_out,
    }
    if entry.when_not_to_use:
        doc["when_not_to_use"] = entry.when_not_to_use
    if entry.aliases:
        doc["aliases"] = dict(entry.aliases)
    if entry.example:
        doc["example"] = dict(entry.example)
    if entry.returns:
        doc["returns"] = entry.returns
    if entry.pitfalls:
        doc["pitfalls"] = entry.pitfalls
    if entry.destructive:
        doc["destructive"] = True
    if entry.long_running:
        doc["long_running"] = True
    return doc


def _canonical_units_guide() -> dict[str, str]:
    return {
        "position": "1-based 'bar:beat' (e.g. '1:1', '3:2.5', '3:2:3'); also accepts '12.5s', '500ms', '4 beats', '960t', or raw numbers.",
        "duration": "Note values ('1/4', '1/8.', '1/8t', '1/2+1/8'), '2 beats', '1 bar', '2.5s', '480t', or raw numbers.",
        "pitch": "Scientific note name ('C4'=60, 'F#4'=66, 'Bb3'=58) or MIDI integer 0-127.",
        "chord": "Chord symbol ('C', 'Am7', 'F#m7/C#', 'G7sus4') or root pitch class + quality.",
        "time_signature": "Meter string ('4/4', '3/4', '6/8') or numerator/denominator.",
        "sequential_notes": "In batch_add_notes, omit 'start' to auto-advance from the previous note end; insert rests with {'rest': '1/8'}.",
    }


def bdf_help_impl(topic: str = "", query: str = "", limit: int = 12) -> str:
    """Progressive-disclosure catalog lookup shared by MCP and CLI."""
    catalog = get_catalog()
    clean_topic = str(topic or "").strip()
    clean_query = str(query or "").strip()
    capped_limit = max(1, min(40, int(limit)))

    if not clean_topic and not clean_query:
        counts: dict[str, int] = {}
        for entry in catalog.values():
            counts[entry.domain] = counts.get(entry.domain, 0) + 1
        return _dumps({
            "total_tools": len(catalog),
            "canonical_units": _canonical_units_guide(),
            "domains": [
                {
                    "id": d.id,
                    "title": d.title,
                    "zh_title": d.zh_title,
                    "tool_count": counts.get(d.id, 0),
                    "summary": d.summary,
                }
                for d in DOMAINS
            ],
            "next_step": "Call bdf_help(topic='<domain>') to list tools in one domain, bdf_help(topic='<tool_name>') for full parameter schema, or bdf_help(query='<keyword>') to search in English or Chinese.",
        })

    if clean_topic:
        # 1. Domain listing
        domain_key = clean_topic.lower()
        if domain_key in DOMAIN_BY_ID:
            d = DOMAIN_BY_ID[domain_key]
            domain_tools = [e for e in catalog.values() if e.domain == domain_key]
            return _dumps({
                "domain": d.id,
                "title": d.title,
                "zh_title": d.zh_title,
                "summary": d.summary,
                "tool_count": len(domain_tools),
                "tools": [
                    {
                        "name": e.name,
                        "cli": f"{e.domain} {e.action}",
                        "summary": e.summary,
                        **({"destructive": True} if e.destructive else {}),
                        **({"long_running": True} if e.long_running else {}),
                    }
                    for e in domain_tools
                ],
                "next_step": "Call bdf_help(topic='<tool_name>') or comma-separated tool names to inspect exact parameters before calling bdf_call.",
            })

        # 2. Exact single or comma-separated tool details
        parts = [p.strip() for p in clean_topic.split(",") if p.strip()]
        resolved_entries: list[ToolCatalogEntry] = []
        unresolved: list[str] = []
        for part in parts[:8]:
            resolved = resolve_tool_name(part)
            if resolved and resolved in catalog:
                resolved_entries.append(catalog[resolved])
            else:
                unresolved.append(part)
        if resolved_entries:
            payload: dict[str, Any] = {
                "tools": [_describe_single_tool(e) for e in resolved_entries],
                "canonical_units": _canonical_units_guide(),
            }
            if unresolved:
                payload["not_found"] = unresolved
                payload["suggestions"] = {
                    u: [e.name for e in search_catalog(u, limit=5)] for u in unresolved
                }
            return _dumps(payload)

        # 3. Topic did not match an exact domain or tool -> treat as search query
        clean_query = f"{clean_topic} {clean_query}".strip()

    matches = search_catalog(clean_query, limit=capped_limit)
    return _dumps({
        "query": clean_query,
        "match_count": len(matches),
        "matches": [
            {
                "name": e.name,
                "domain": e.domain,
                "cli": f"{e.domain} {e.action}",
                "summary": e.summary,
                "when_to_use": e.when_to_use,
            }
            for e in matches
        ],
        "next_step": (
            "Call bdf_help(topic='<tool_name>') for full parameter details, or bdf_help() with empty arguments to view all 12 domains."
        ),
    })


def _extract_path(obj: Any, path_expr: str) -> Any:
    current = obj
    for match in _PATH_TOKEN_RE.finditer(path_expr):
        attr, idx_str = match.group(1), match.group(2)
        if attr is not None:
            if not isinstance(current, dict) or attr not in current:
                raise KeyError(f"key {attr!r} not found while resolving reference {path_expr!r}")
            current = current[attr]
        else:
            idx = int(idx_str)
            if not isinstance(current, list) or idx < 0 or idx >= len(current):
                raise KeyError(f"index [{idx}] out of range while resolving reference {path_expr!r}")
            current = current[idx]
    return current


_STEP_ALLOWED_KEYS = frozenset({"tool", "args", "as", "select", "human_units"})
_STEP_ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LITERAL_DOLLAR_SENTINEL = "\x00BDF_LITERAL_DOLLAR\x00"


def _resolve_step_refs(value: Any, results_by_key: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {k: _resolve_step_refs(v, results_by_key) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_step_refs(item, results_by_key) for item in value]
    if not isinstance(value, str):
        return value

    escaped = value.replace("$$", _LITERAL_DOLLAR_SENTINEL)
    full_match = _STEP_REF_FULL_RE.fullmatch(escaped)
    if full_match:
        key, path_expr = full_match.group(1), full_match.group(2)
        if key not in results_by_key:
            available = ", ".join(sorted(results_by_key)) or "(none yet)"
            raise ValueError(
                f"unknown step reference '${key}'; available references: {available} "
                f"(use '$$' for a literal '$', e.g. '$${key}')"
            )
        return _extract_path(results_by_key[key], path_expr) if path_expr else results_by_key[key]

    if "${" in escaped:
        def _replace(m: re.Match[str]) -> str:
            key, path_expr = m.group(1), m.group(2)
            if key not in results_by_key:
                available = ", ".join(sorted(results_by_key)) or "(none yet)"
                raise ValueError(
                    f"unknown step reference '${{{key}}}'; available references: {available} "
                    f"(use '$$' for a literal '$')"
                )
            resolved = _extract_path(results_by_key[key], path_expr) if path_expr else results_by_key[key]
            return str(resolved)

        escaped = _STEP_REF_INLINE_RE.sub(_replace, escaped)

    return escaped.replace(_LITERAL_DOLLAR_SENTINEL, "$")


def _project_parsed_paths(data: Any, parsed_paths: list[list[str]]) -> Any:
    if not parsed_paths:
        return data
    if isinstance(data, list):
        return [_project_parsed_paths(item, parsed_paths) for item in data]
    if not isinstance(data, dict):
        return None

    projected: dict[str, Any] = {}
    nested_groups: dict[str, list[list[str]]] = {}
    array_groups: dict[str, list[list[str]]] = {}

    for segs in parsed_paths:
        if not segs:
            continue
        head, tail = segs[0], segs[1:]
        if head.endswith("[]"):
            field_name = head[:-2]
            if not tail:
                projected[field_name] = data.get(field_name) if field_name else data
            else:
                array_groups.setdefault(field_name, []).append(tail)
        elif not tail:
            projected[head] = data.get(head)
        else:
            nested_groups.setdefault(head, []).append(tail)

    for key, subpaths in nested_groups.items():
        val = data.get(key)
        projected[key] = _project_parsed_paths(val, subpaths) if val is not None else None

    for arr_field, subpaths in array_groups.items():
        items = data.get(arr_field) if arr_field else data
        if not isinstance(items, list):
            projected[arr_field] = None
            continue
        projected[arr_field] = [_project_parsed_paths(item, subpaths) for item in items]

    return projected


def project_fields(payload: Any, select: list[str] | None) -> Any:
    """Recursively project selected dot/array paths (e.g. ['id', 'tracks[].id', 'tracks[].notes[].pitch'])."""
    if not select:
        return payload
    parsed_paths = [
        [seg for seg in str(s).strip().split(".") if seg]
        for s in select
        if str(s).strip()
    ]
    parsed_paths = [p for p in parsed_paths if p]
    if not parsed_paths:
        return payload
    return _project_parsed_paths(payload, parsed_paths)


def _coerce_json_string(value: Any, param_name: str) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            try:
                json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"parameter '{param_name}' must be valid JSON (or pass a native JSON object/array directly): {exc}"
                ) from exc
        return value
    if isinstance(value, (dict, list, int, float, bool)) or value is None:
        return json.dumps(value, ensure_ascii=False)
    raise ValueError(f"parameter '{param_name}' must be a JSON string or native object/array")


def _find_existing_start_ticks(
    project: Project | None,
    *,
    track_id: str | None = None,
    note_id: str | None = None,
    breath_id: str | None = None,
    clip_id: str | None = None,
    kind: str = "any",
) -> int | None:
    if project is None:
        return None
    if note_id and track_id:
        for track in project.tracks:
            if track.id == track_id:
                for note in track.notes:
                    if note.id == note_id:
                        return int(note.start_ticks)
        return None
    if breath_id and track_id:
        for track in project.tracks:
            if track.id == track_id:
                for breath in track.breaths:
                    if breath.id == breath_id:
                        return int(breath.start_ticks)
        return None
    if clip_id:
        if kind in {"chord", "any"}:
            for cclip in project.chord_track.clips:
                if cclip.id == clip_id:
                    return int(cclip.start_ticks)
        if kind in {"midi", "audio", "any"}:
            for track in project.tracks:
                if track_id and track.id != track_id:
                    continue
                if kind in {"midi", "any"}:
                    for mclip in track.midi_clips or []:
                        if mclip.id == clip_id:
                            return int(mclip.start_ticks)
                if kind in {"audio", "any"}:
                    for aclip in track.clips or []:
                        if aclip.id == clip_id:
                            return int(aclip.start_ticks)
    return None


def _normalize_note_patch(
    patch: Any,
    project: Project,
    *,
    default_start_ticks: int = 0,
) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    out = dict(patch)
    if "start" in out:
        if "start_ticks" in out:
            raise ValueError("patch: specify 'start' or 'start_ticks', not both")
        out["start_ticks"] = parse_position_to_ticks(out.pop("start"), project)
    elif "start_ticks" in out:
        if isinstance(out["start_ticks"], bool):
            raise ValueError("patch 'start_ticks' must not be a boolean")
        if not isinstance(out["start_ticks"], int):
            out["start_ticks"] = parse_position_to_ticks(out["start_ticks"], project)

    ref_start = out.get("start_ticks", default_start_ticks)
    if not isinstance(ref_start, int) or isinstance(ref_start, bool):
        ref_start = default_start_ticks

    if "duration" in out:
        if "duration_ticks" in out:
            raise ValueError("patch: specify 'duration' or 'duration_ticks', not both")
        out["duration_ticks"] = parse_duration_to_ticks(
            out.pop("duration"), project, start_ticks=ref_start
        )
    elif "duration_ticks" in out:
        if isinstance(out["duration_ticks"], bool):
            raise ValueError("patch 'duration_ticks' must not be a boolean")
        if not isinstance(out["duration_ticks"], int):
            out["duration_ticks"] = parse_duration_to_ticks(
                out["duration_ticks"], project, start_ticks=ref_start
            )

    if "pitch" in out:
        out["pitch"] = parse_pitch_to_midi(out["pitch"])
    return out


def _normalize_tempo_points(points: Any, project: Project) -> list[dict[str, Any]]:
    if not isinstance(points, list):
        raise ValueError("tempo points must be a list of objects")
    result: list[dict[str, Any]] = []
    for idx, raw in enumerate(points):
        if not isinstance(raw, dict):
            raise ValueError(f"points[{idx}] must be an object")
        item = dict(raw)
        pos_keys = [k for k in ("ticks", "at", "start", "position", "bar_beat") if k in item]
        if len(pos_keys) > 1:
            raise ValueError(f"points[{idx}]: specify only one position key (got {', '.join(pos_keys)})")
        if pos_keys:
            k = pos_keys[0]
            item["ticks"] = parse_position_to_ticks(item.pop(k), project)
        result.append(item)
    return result


def _normalize_signature_points(points: Any, project: Project) -> list[dict[str, Any]]:
    if not isinstance(points, list):
        raise ValueError("signature points must be a list of objects")
    result: list[dict[str, Any]] = []
    for idx, raw in enumerate(points):
        if not isinstance(raw, dict):
            raise ValueError(f"points[{idx}] must be an object")
        item = dict(raw)
        if "time_signature" in item:
            if "numerator" in item or "denominator" in item:
                raise ValueError(
                    f"points[{idx}]: specify 'time_signature' or 'numerator'/'denominator', not both"
                )
            num, den = parse_time_signature(item.pop("time_signature"))
            item["numerator"] = num
            item["denominator"] = den
        pos_keys = [k for k in ("bar", "bar_1based", "at", "position", "bar_beat") if k in item]
        if len(pos_keys) > 1:
            raise ValueError(
                f"points[{idx}]: specify only one bar/position key (got {', '.join(pos_keys)})"
            )
        if "at" in item or "position" in item or "bar_beat" in item:
            key = pos_keys[0]
            raw_pos = item.pop(key)
            ticks = parse_position_to_ticks(raw_pos, project)
            bar_idx = project.bar_at_tick(ticks)
            if bar_idx < 1:
                raise ValueError(
                    f"points[{idx}]: section signature marker at {raw_pos!r} resolves to bar 1; "
                    f"edit initial time_signature for bar 1 and use bar 2 or later for section markers"
                )
            item["bar"] = bar_idx
        elif "bar_1based" in item:
            raw_b1 = item.pop("bar_1based")
            if isinstance(raw_b1, bool):
                raise ValueError(f"points[{idx}]: bar_1based must be an integer >= 2")
            b1 = int(raw_b1)
            if b1 < 2:
                raise ValueError(f"points[{idx}]: bar_1based must be >= 2; edit the initial time_signature for bar 1")
            item["bar"] = b1 - 1
        result.append(item)
    return result


def _normalize_breath_obj(
    raw: Any,
    project: Project,
    *,
    default_start_ticks: int = 0,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("breath must be an object")
    out = dict(raw)
    if "start" in out:
        if "start_ticks" in out:
            raise ValueError("breath: specify 'start' or 'start_ticks', not both")
        out["start_ticks"] = parse_position_to_ticks(out.pop("start"), project)
    elif "start_ticks" in out:
        out["start_ticks"] = parse_position_to_ticks(out["start_ticks"], project)
    st = out.get("start_ticks", default_start_ticks)
    if not isinstance(st, int) or isinstance(st, bool):
        st = default_start_ticks
    if "duration" in out:
        if "duration_ticks" in out:
            raise ValueError("breath: specify 'duration' or 'duration_ticks', not both")
        out["duration_ticks"] = parse_duration_to_ticks(out.pop("duration"), project, start_ticks=st)
    elif "duration_ticks" in out:
        out["duration_ticks"] = parse_duration_to_ticks(out["duration_ticks"], project, start_ticks=st)
    return out


def _normalize_audio_clip_obj(
    raw: Any,
    project: Project,
    *,
    default_start_ticks: int = 0,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("clip must be an object")
    out = dict(raw)
    if "start" in out:
        if "start_ticks" in out:
            raise ValueError("clip: specify 'start' or 'start_ticks', not both")
        out["start_ticks"] = parse_position_to_ticks(out.pop("start"), project)
    elif "start_ticks" in out and out["start_ticks"] is not None:
        out["start_ticks"] = parse_position_to_ticks(out["start_ticks"], project)
    st = out.get("start_ticks", default_start_ticks)
    if not isinstance(st, int) or isinstance(st, bool):
        st = default_start_ticks
    if "duration" in out:
        if "duration_ticks" in out:
            raise ValueError("clip: specify 'duration' or 'duration_ticks', not both")
        out["duration_ticks"] = parse_duration_to_ticks(out.pop("duration"), project, start_ticks=st)
    elif "duration_ticks" in out and out["duration_ticks"] is not None:
        out["duration_ticks"] = parse_duration_to_ticks(out["duration_ticks"], project, start_ticks=st)
    if "offset" in out:
        if "offset_ticks" in out:
            raise ValueError("clip: specify 'offset' or 'offset_ticks', not both")
        out["offset_ticks"] = parse_duration_to_ticks(
            out.pop("offset"), project, start_ticks=0, allow_zero=True
        )
    elif "offset_ticks" in out and out["offset_ticks"] is not None:
        out["offset_ticks"] = parse_duration_to_ticks(
            out["offset_ticks"], project, start_ticks=0, allow_zero=True
        )
    return out


def _normalize_expression_points(points: Any, project: Project) -> list[dict[str, Any]]:
    if not isinstance(points, list):
        raise ValueError("expression points must be a list of objects")
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(points):
        if not isinstance(raw, dict):
            raise ValueError(f"points[{idx}] must be an object")
        item = dict(raw)
        pos_keys = [k for k in ("ticks", "at", "start", "position", "bar_beat") if k in item]
        if len(pos_keys) > 1:
            raise ValueError(
                f"points[{idx}]: specify only one position key (got {', '.join(pos_keys)})"
            )
        if pos_keys:
            k = pos_keys[0]
            item["ticks"] = parse_position_to_ticks(item.pop(k), project)
        if "absolute_pitch" in item and isinstance(item["absolute_pitch"], str):
            item["absolute_pitch"] = float(parse_pitch_to_midi(item["absolute_pitch"]))
        out.append(item)
    return out


def _normalize_midi_notes(
    notes: Any,
    project: Project,
    *,
    clip_start_ticks: int = 0,
) -> list[dict[str, Any]]:
    if not isinstance(notes, list):
        raise ValueError("notes must be a list of MIDI note objects")
    return normalize_clip_local_note_sequence(notes, project, clip_start_ticks=clip_start_ticks)


_TRACK_LANGUAGE_ALIASES: dict[str, str] = {
    "zh-cn": "zh",
    "mandarin": "zh",
    "cmn": "zh",
    "en-us": "en",
    "en-gb": "en",
    "english": "en",
    "jp": "ja",
    "japanese": "ja",
    "cantonese": "yue",
    "zh-hk": "yue",
    "multilingual": "mixed",
    "zh-en": "mixed",
    "en-zh": "mixed",
    "yue-en": "mixed-yue",
    "en-yue": "mixed-yue",
    "cantonese-english": "mixed-yue",
}

_EFFECT_KIND_ALIASES: dict[str, str] = {
    "compressor": "vocal_compressor",
    "reverb": "studio_reverb",
    "deesser": "vocal_deesser",
    "de-esser": "vocal_deesser",
    "limiter": "master_limiter",
}


def _normalize_known_enum_alias(tool_name: str, param_name: str, value: Any) -> Any:
    if not isinstance(value, str):
        return value
    low = value.strip().lower()
    if tool_name == "add_track" and param_name == "language":
        return _TRACK_LANGUAGE_ALIASES.get(low, low)
    if tool_name == "create_builtin_project_template" and param_name == "locale":
        if low.startswith("zh"):
            return "zh"
        if low.startswith("en"):
            return "en"
    if tool_name in {"add_effect", "like_fx"} and param_name in {"kind", "effect_type"}:
        return _EFFECT_KIND_ALIASES.get(low, value)
    return value


def _exact_scalar_kind(annotation: Any) -> str | None:
    """Return 'bool', 'int', or 'float' only if annotation is strictly that scalar (optionally Optional)."""
    if annotation is inspect._empty:
        return None
    if isinstance(annotation, str):
        raw = annotation.strip()
        if any(ch in raw for ch in ("[", "(", ",")):
            return None
        parts = [p.strip() for p in raw.split("|") if p.strip() and p.strip() != "None"]
        if len(parts) != 1:
            return None
        token = parts[0]
        return token if token in {"bool", "int", "float"} else None

    if annotation is bool:
        return "bool"
    if annotation is int:
        return "int"
    if annotation is float:
        return "float"
    origin = get_origin(annotation)
    if origin is not None and str(origin) in {"typing.Union", "<class 'types.UnionType'>"}:
        non_none = [a for a in get_args(annotation) if a is not type(None)]
        if len(non_none) == 1:
            return _exact_scalar_kind(non_none[0])
    return None


def _coerce_scalar_for_annotation(value: Any, annotation: Any, param_name: str) -> Any:
    """Lossless coercion for stringified scalars on strictly-typed bool/int/float parameters."""
    if value is None or not isinstance(value, str):
        return value
    kind = _exact_scalar_kind(annotation)
    if kind is None:
        return value
    stripped = value.strip()
    if kind == "bool":
        if stripped.lower() in {"true", "1", "yes"}:
            return True
        if stripped.lower() in {"false", "0", "no"}:
            return False
    elif kind == "int":
        if re.fullmatch(r"[+-]?\d+", stripped):
            return int(stripped)
    elif kind == "float":
        if re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", stripped):
            val = float(stripped)
            if math.isfinite(val):
                return val
    return value


def _build_error_hint(entry: ToolCatalogEntry, param_name: str | None = None) -> dict[str, Any]:
    hint: dict[str, Any] = {
        "inspect_schema": f"Call bdf_help(topic='{entry.name}') to inspect full parameter docs.",
    }
    if param_name and param_name in entry.params:
        pspec = entry.params[param_name]
        hint["param"] = param_name
        hint["param_description"] = pspec.description
        if pspec.unit:
            hint["unit"] = pspec.unit
        if pspec.enum:
            hint["allowed_values"] = list(pspec.enum)
        if pspec.fields:
            hint["expected_fields"] = dict(pspec.fields)
    if entry.example:
        hint["example"] = {"tool": entry.name, "args": entry.example}
    return hint


def normalize_tool_arguments(
    entry: ToolCatalogEntry,
    raw_args: dict[str, Any],
) -> tuple[dict[str, Any], Project | None]:
    """Validate, expand aliases, translate musical units, and coerce arguments for one tool."""
    if not isinstance(raw_args, dict):
        raise GatewayError({
            "ok": False,
            "tool": entry.name,
            "error": f"args must be a JSON object (got {type(raw_args).__name__})",
            "hint": _build_error_hint(entry),
        })

    fn = _get_callable(entry.name)
    sig = inspect.signature(fn)
    valid_params = set(sig.parameters)
    working = dict(raw_args)

    # 1. Virtual composite aliases & convenience anchors
    batch_default_start = None
    if entry.name == "batch_add_notes" and "start" in working and "start" not in valid_params:
        batch_default_start = working.pop("start")

    if "chord" in working and entry.aliases.get("chord") == "__chord__":
        conflicts = sorted(k for k in ("root", "quality", "bass_pc", "clear_bass") if k in working)
        if conflicts:
            raise GatewayError({
                "ok": False,
                "tool": entry.name,
                "error": (
                    f"conflicting arguments: 'chord' cannot be combined with {', '.join(conflicts)}; "
                    f"pass either 'chord' alone or explicit root/quality/bass_pc"
                ),
                "hint": _build_error_hint(entry, "root"),
            })
        chord_text = working.pop("chord")
        try:
            root_pc, quality, bass_pc = parse_chord_symbol(chord_text)
        except ValueError as exc:
            raise GatewayError({
                "ok": False,
                "tool": entry.name,
                "error": str(exc),
                "hint": _build_error_hint(entry, "root"),
            }) from exc
        working["root"] = root_pc
        working["quality"] = quality
        if bass_pc is not None:
            working["bass_pc"] = bass_pc
            working["clear_bass"] = False
        else:
            working["clear_bass"] = True

    if "time_signature" in working and entry.aliases.get("time_signature") == "__time_signature__":
        conflicts = sorted(k for k in ("numerator", "denominator") if k in working)
        if conflicts:
            raise GatewayError({
                "ok": False,
                "tool": entry.name,
                "error": (
                    f"conflicting arguments: 'time_signature' cannot be combined with {', '.join(conflicts)}"
                ),
                "hint": _build_error_hint(entry, "numerator"),
            })
        sig_val = working.pop("time_signature")
        try:
            num, den = parse_time_signature(sig_val)
        except ValueError as exc:
            raise GatewayError({
                "ok": False,
                "tool": entry.name,
                "error": str(exc),
                "hint": _build_error_hint(entry, "numerator"),
            }) from exc
        working["numerator"] = num
        working["denominator"] = den

    # 2. Expand normal short aliases (e.g. start -> start_ticks, duration -> duration_ticks)
    for alias, target in entry.aliases.items():
        if target.startswith("__"):
            continue
        if alias in working and alias not in valid_params:
            if target in working:
                raise GatewayError({
                    "ok": False,
                    "tool": entry.name,
                    "error": f"conflicting arguments: passed both alias '{alias}' and canonical '{target}'",
                    "hint": _build_error_hint(entry, target),
                })
            working[target] = working.pop(alias)

    # 3. Unknown argument detection with fuzzy self-healing suggestions
    unknown = sorted(k for k in working if k not in valid_params)
    if unknown:
        all_candidates = sorted(valid_params | set(entry.aliases))
        suggestions = {
            u: difflib.get_close_matches(u, all_candidates, n=3, cutoff=0.45)
            for u in unknown
        }
        raise GatewayError({
            "ok": False,
            "tool": entry.name,
            "error": f"unknown argument(s): {', '.join(unknown)}",
            "valid_params": sorted(valid_params),
            **({"aliases": dict(entry.aliases)} if entry.aliases else {}),
            "did_you_mean": suggestions,
            "hint": _build_error_hint(entry),
        })

    # 4. Missing required arguments check
    missing_req = [
        pname
        for pname, param in sig.parameters.items()
        if param.default is inspect._empty and pname not in working
    ]
    if missing_req:
        raise GatewayError({
            "ok": False,
            "tool": entry.name,
            "error": f"missing required argument(s): {', '.join(missing_req)}",
            "hint": _build_error_hint(entry, missing_req[0]),
        })

    # 5. Resolve project context for exact variable-meter / variable-tempo conversion
    project = _resolve_project_for_units(working)
    ref_project = project if project is not None else _fallback_project()

    # Pass 1: translate position parameters first so durations know start_ticks!
    resolved_start_ticks = 0
    for pname in list(working):
        val = working[pname]
        if val is None:
            continue
        pspec: ParamSpec | None = entry.params.get(pname)
        if pspec is None or not pspec.unit:
            continue
        try:
            if pspec.unit == "pos_ticks":
                is_full_song_sentinel = entry.name in {"export_project", "export_video"} and (
                    (isinstance(val, (int, float)) and not isinstance(val, bool) and val == -1)
                    or (isinstance(val, str) and val.strip() in {"-1", "-1.0"})
                )
                if is_full_song_sentinel:
                    working[pname] = -1
                else:
                    working[pname] = parse_position_to_ticks(val, ref_project, default_unit="ticks")
                    if pname in {"start_ticks", "arrangement_start_ticks", "split_ticks", "cursor_ticks"}:
                        resolved_start_ticks = working[pname]
            elif pspec.unit == "pos_seconds":
                working[pname] = parse_position_to_seconds(val, ref_project, default_unit="seconds")
                if pname in {"start_s", "start_seconds"}:
                    resolved_start_ticks = ref_project.seconds_to_ticks(working[pname])
            elif pspec.unit == "pos_seconds_list":
                if isinstance(val, (int, float, str)):
                    val = [val]
                if not isinstance(val, list):
                    raise ValueError(f"'{pname}' must be a list of positions (e.g. ['1:1', '5:1'] or [0.5, 5.0])")
                working[pname] = [
                    parse_position_to_seconds(item, ref_project, default_unit="seconds")
                    for item in val
                ]
        except ValueError as exc:
            raise GatewayError({
                "ok": False,
                "tool": entry.name,
                "error": f"invalid '{pname}': {exc}",
                "hint": _build_error_hint(entry, pname),
            }) from exc

    # Pass 2: translate durations, deltas, pitches, complex payloads, enums, and scalar coercions
    for pname in list(working):
        val = working[pname]
        if val is None:
            continue
        pspec = entry.params.get(pname)
        param = sig.parameters[pname]
        try:
            if pspec and pspec.unit:
                u = pspec.unit
                if u in {"pos_ticks", "pos_seconds", "pos_seconds_list"}:
                    pass
                elif u == "dur_ticks":
                    working[pname] = parse_duration_to_ticks(
                        val, ref_project, start_ticks=resolved_start_ticks, default_unit="ticks"
                    )
                elif u == "dur_ticks_zero":
                    working[pname] = parse_duration_to_ticks(
                        val,
                        ref_project,
                        start_ticks=resolved_start_ticks,
                        default_unit="ticks",
                        allow_zero=True,
                    )
                elif u == "dur_seconds":
                    working[pname] = parse_duration_to_seconds(
                        val,
                        ref_project,
                        start_ticks=resolved_start_ticks,
                        default_unit="seconds",
                        allow_zero=(entry.name == "flash_generate_from_score"),
                    )
                elif u == "delta_ticks":
                    working[pname] = parse_delta_ticks(
                        val, ref_project, reference_ticks=resolved_start_ticks
                    )
                elif u == "pitch_midi":
                    working[pname] = parse_pitch_to_midi(val)
                elif u == "pitch_class":
                    working[pname] = parse_pitch_class(val)
                elif u == "notes_seq":
                    working[pname] = normalize_note_sequence(
                        val, ref_project, default_start=batch_default_start
                    )
                elif u == "note_patch":
                    note_anchor = _find_existing_start_ticks(
                        project,
                        track_id=working.get("track_id"),
                        note_id=working.get("note_id"),
                    )
                    working[pname] = _normalize_note_patch(
                        val,
                        ref_project,
                        default_start_ticks=note_anchor if note_anchor is not None else 0,
                    )
                elif u == "tempo_points":
                    working[pname] = _normalize_tempo_points(val, ref_project)
                elif u == "signature_points":
                    sig_ref = ref_project
                    if working.get("numerator") is not None or working.get("denominator") is not None:
                        new_num = int(
                            _coerce_scalar_for_annotation(working["numerator"], int, "numerator")
                            if working.get("numerator") is not None
                            else ref_project.time_signature.numerator
                        )
                        new_den = int(
                            _coerce_scalar_for_annotation(working["denominator"], int, "denominator")
                            if working.get("denominator") is not None
                            else ref_project.time_signature.denominator
                        )
                        sig_ref = ref_project.model_copy(
                            update={"time_signature": TimeSignature(numerator=new_num, denominator=new_den)}
                        )
                    working[pname] = _normalize_signature_points(val, sig_ref)
                elif u == "breath_obj":
                    breath_anchor = _find_existing_start_ticks(
                        project,
                        track_id=working.get("track_id"),
                        breath_id=working.get("breath_id"),
                    )
                    working[pname] = _normalize_breath_obj(
                        val,
                        ref_project,
                        default_start_ticks=breath_anchor if breath_anchor is not None else 0,
                    )
                elif u == "audio_clip_obj":
                    clip_anchor = _find_existing_start_ticks(
                        project,
                        track_id=working.get("track_id"),
                        clip_id=working.get("clip_id"),
                        kind="audio",
                    )
                    working[pname] = _normalize_audio_clip_obj(
                        val,
                        ref_project,
                        default_start_ticks=clip_anchor if clip_anchor is not None else 0,
                    )
                elif u == "midi_notes":
                    mclip_anchor = _find_existing_start_ticks(
                        project,
                        clip_id=working.get("clip_id"),
                        kind="midi",
                    )
                    working[pname] = _normalize_midi_notes(
                        val,
                        ref_project,
                        clip_start_ticks=mclip_anchor if mclip_anchor is not None else 0,
                    )
                elif u == "expression_points":
                    working[pname] = _normalize_expression_points(val, ref_project)
                elif u == "json_str":
                    working[pname] = _coerce_json_string(val, pname)
            else:
                working[pname] = _coerce_scalar_for_annotation(val, param.annotation, pname)

            # Support human musical units inside edit_midi_clip patch with conflict & anchor awareness
            if entry.name == "edit_midi_clip" and pname == "patch" and isinstance(working[pname], dict):
                patch_copy = dict(working[pname])
                if "at" in patch_copy and "split_ticks" in patch_copy:
                    raise ValueError("patch: specify 'at' or 'split_ticks', not both")
                if "at" in patch_copy:
                    patch_copy["split_ticks"] = parse_position_to_ticks(patch_copy.pop("at"), ref_project)
                elif "split_ticks" in patch_copy:
                    if isinstance(patch_copy["split_ticks"], bool):
                        raise ValueError("patch 'split_ticks' must not be a boolean")
                    if not isinstance(patch_copy["split_ticks"], int):
                        patch_copy["split_ticks"] = parse_position_to_ticks(patch_copy["split_ticks"], ref_project)

                if "start" in patch_copy and "start_ticks" in patch_copy:
                    raise ValueError("patch: specify 'start' or 'start_ticks', not both")
                if "start" in patch_copy:
                    patch_copy["start_ticks"] = parse_position_to_ticks(patch_copy.pop("start"), ref_project)
                elif "start_ticks" in patch_copy:
                    if isinstance(patch_copy["start_ticks"], bool):
                        raise ValueError("patch 'start_ticks' must not be a boolean")
                    if not isinstance(patch_copy["start_ticks"], int):
                        patch_copy["start_ticks"] = parse_position_to_ticks(patch_copy["start_ticks"], ref_project)

                existing_clip_start = _find_existing_start_ticks(
                    project, clip_id=working.get("clip_id"), kind="midi"
                )
                patch_start_ref = patch_copy.get(
                    "start_ticks",
                    existing_clip_start if existing_clip_start is not None else resolved_start_ticks,
                )
                if not isinstance(patch_start_ref, int) or isinstance(patch_start_ref, bool):
                    patch_start_ref = resolved_start_ticks

                if "duration" in patch_copy and "duration_ticks" in patch_copy:
                    raise ValueError("patch: specify 'duration' or 'duration_ticks', not both")
                if "duration" in patch_copy:
                    patch_copy["duration_ticks"] = parse_duration_to_ticks(
                        patch_copy.pop("duration"), ref_project, start_ticks=patch_start_ref
                    )
                elif "duration_ticks" in patch_copy:
                    if isinstance(patch_copy["duration_ticks"], bool):
                        raise ValueError("patch 'duration_ticks' must not be a boolean")
                    if not isinstance(patch_copy["duration_ticks"], int):
                        patch_copy["duration_ticks"] = parse_duration_to_ticks(
                            patch_copy["duration_ticks"], ref_project, start_ticks=patch_start_ref
                        )
                working[pname] = patch_copy

            working[pname] = _normalize_known_enum_alias(entry.name, pname, working[pname])

            if pspec and pspec.enum and isinstance(working[pname], str) and working[pname] != "":
                if working[pname] not in pspec.enum:
                    close = difflib.get_close_matches(working[pname], list(pspec.enum), n=3, cutoff=0.4)
                    raise ValueError(
                        f"unsupported value {working[pname]!r}; allowed: {', '.join(pspec.enum)}"
                        + (f" (did you mean {', '.join(close)}?)" if close else "")
                    )
        except ValueError as exc:
            raise GatewayError({
                "ok": False,
                "tool": entry.name,
                "error": f"invalid '{pname}': {exc}",
                "hint": _build_error_hint(entry, pname),
            }) from exc

    return working, project


async def _invoke_single(
    tool_ref: str,
    raw_args: dict[str, Any] | None,
    *,
    select: list[str] | None = None,
    human_units: bool = True,
) -> Any:
    catalog = get_catalog()
    resolved_name = resolve_tool_name(tool_ref)
    if not resolved_name or resolved_name not in catalog:
        suggestions = [
            {"name": e.name, "domain": e.domain, "summary": e.summary}
            for e in search_catalog(str(tool_ref or ""), limit=6)
        ]
        raise GatewayError({
            "ok": False,
            "error": f"unknown tool {tool_ref!r}",
            "did_you_mean": suggestions,
            "hint": "Call bdf_help() to browse the 12 domains or bdf_help(query='<keyword>') to find the exact tool name.",
        })

    entry = catalog[resolved_name]
    normalized_args, _ = normalize_tool_arguments(entry, raw_args or {})
    fn = _get_callable(entry.name)
    try:
        raw_out = fn(**normalized_args)
        if inspect.isawaitable(raw_out):
            raw_out = await raw_out
    except GatewayError:
        raise
    except Exception as exc:
        raise GatewayError({
            "ok": False,
            "tool": entry.name,
            "error": f"{type(exc).__name__}: {exc}",
            "hint": _build_error_hint(entry),
        }) from exc

    if isinstance(raw_out, str):
        try:
            parsed: Any = json.loads(raw_out)
        except json.JSONDecodeError:
            parsed = raw_out
    else:
        parsed = raw_out

    if human_units and entry.name not in {"get_project_summary", "musical_convert"}:
        # Reload fresh project so mutations (tempo/signature changes) reflect immediately
        fresh_project = _resolve_project_for_units(normalized_args)
        if fresh_project is None and isinstance(parsed, dict) and isinstance(parsed.get("id"), str):
            pid = parsed["id"]
            if pid.startswith(("project_", "proj_")):
                fresh_project = _resolve_project_for_units({"project_id": pid})
        if fresh_project is not None:
            if entry.name == "edit_chord_track" and normalized_args.get("operation") in {
                "insert",
                "update",
                "resize-chord",
            }:
                parent_start = _find_existing_start_ticks(
                    fresh_project, clip_id=normalized_args.get("clip_id"), kind="chord"
                )
                parsed = annotate_human_units(
                    parsed,
                    fresh_project,
                    clip_offset_ticks=parent_start,
                    is_clip_local=True,
                )
            else:
                parsed = annotate_human_units(parsed, fresh_project)

    if select:
        parsed = project_fields(parsed, select)
    return parsed


async def bdf_call_impl(
    tool: str = "",
    args: dict[str, Any] | None = None,
    steps: list[dict[str, Any]] | None = None,
    select: list[str] | None = None,
    human_units: bool = True,
) -> str:
    """Execute one BDF Studio tool or a declarative multi-step pipeline."""
    has_single = bool(str(tool or "").strip())
    has_steps = steps is not None
    if has_single and has_steps:
        raise GatewayError({
            "ok": False,
            "error": "specify either 'tool' (single call) or 'steps' (pipeline), not both",
            "hint": "Use tool + args for one operation, or steps=[{tool, args, as?, select?}, ...] for multi-step batching.",
        })
    if not has_single and not has_steps:
        raise GatewayError({
            "ok": False,
            "error": "either 'tool' or a non-empty 'steps' list is required",
            "hint": "Call bdf_help() to browse available tools, then invoke bdf_call(tool='...', args={...}).",
        })

    if has_single:
        result = await _invoke_single(
            tool, args or {}, select=select, human_units=human_units
        )
        return _dumps(result)

    assert steps is not None
    if len(steps) == 0:
        raise GatewayError({
            "ok": False,
            "error": "'steps' must be a non-empty list of step objects",
            "hint": "Provide 1-32 steps of shape {'tool': '<name>', 'args': {...}, 'as'?: '<alias>', 'select'?: ['id']}.",
        })
    if len(steps) > MAX_PIPELINE_STEPS:
        raise GatewayError({
            "ok": False,
            "error": f"pipeline supports at most {MAX_PIPELINE_STEPS} steps per call (got {len(steps)})",
            "hint": "Split into two bdf_call(steps=...) calls or batch notes into one batch_add_notes step.",
        })

    results_by_key: dict[str, Any] = {}
    step_outputs: list[dict[str, Any]] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict) or not str(step.get("tool") or "").strip():
            raise GatewayError({
                "ok": False,
                "failed_step": idx,
                "completed_steps": step_outputs,
                "error": f"steps[{idx}] must be an object with a non-empty 'tool' name",
                "hint": "Each step has shape {'tool': '<name>', 'args': {...}, 'as'?: '<alias>', 'select'?: ['id']}.",
            })
        unknown_step_keys = sorted(set(step) - _STEP_ALLOWED_KEYS)
        if unknown_step_keys:
            suggestions = {
                u: difflib.get_close_matches(u, sorted(_STEP_ALLOWED_KEYS), n=2, cutoff=0.45)
                for u in unknown_step_keys
            }
            raise GatewayError({
                "ok": False,
                "failed_step": idx,
                "tool": str(step.get("tool") or ""),
                "completed_steps": step_outputs,
                "error": f"steps[{idx}] has unknown key(s): {', '.join(unknown_step_keys)}",
                "allowed_step_keys": sorted(_STEP_ALLOWED_KEYS),
                "did_you_mean": suggestions,
                "hint": "Each step accepts only: tool, args, as, select, human_units.",
            })
        step_tool = str(step["tool"]).strip()
        step_alias = str(step.get("as") or "").strip()
        if step_alias:
            if step_alias == "prev" or not _STEP_ALIAS_RE.fullmatch(step_alias):
                raise GatewayError({
                    "ok": False,
                    "failed_step": idx,
                    "tool": step_tool,
                    "completed_steps": step_outputs,
                    "error": (
                        f"steps[{idx}] invalid alias 'as={step_alias!r}'; alias must start with a letter or '_', "
                        f"contain only letters/digits/'_', and cannot be 'prev' or numeric"
                    ),
                    "hint": "Use a descriptive identifier such as 'proj', 'lead', or 'chorus'.",
                })
        step_select = step.get("select")
        step_human = step.get("human_units", human_units)
        raw_step_args = step.get("args") or {}
        try:
            resolved_step_args = _resolve_step_refs(raw_step_args, results_by_key)
        except (ValueError, KeyError) as exc:
            raise GatewayError({
                "ok": False,
                "failed_step": idx,
                "tool": step_tool,
                "completed_steps": step_outputs,
                "error": f"step reference resolution failed: {exc}",
                "hint": "Reference previous results with '$0.id', '$prev.tracks[0].id', or '$<as_name>.field'. Escape literal '$' as '$$'.",
            }) from exc

        try:
            full_result = await _invoke_single(
                step_tool,
                resolved_step_args,
                select=None,
                human_units=bool(step_human),
            )
        except GatewayError as exc:
            err_payload = dict(exc.payload)
            err_payload["failed_step"] = idx
            err_payload["completed_steps"] = step_outputs
            raise GatewayError(err_payload) from exc

        results_by_key[str(idx)] = full_result
        results_by_key["prev"] = full_result
        if step_alias:
            results_by_key[step_alias] = full_result

        exposed = project_fields(full_result, step_select) if step_select else full_result
        entry_summary: dict[str, Any] = {
            "step": idx,
            "tool": resolve_tool_name(step_tool) or step_tool,
            "result": exposed,
        }
        if step_alias:
            entry_summary["as"] = step_alias
        step_outputs.append(entry_summary)

    final_payload: dict[str, Any] = {
        "ok": True,
        "step_count": len(step_outputs),
        "steps": step_outputs,
    }
    if select:
        final_payload["selected"] = project_fields(results_by_key["prev"], select)
    return _dumps(final_payload)


def musical_convert_impl(
    project_id: str = "",
    positions: list[int | float | str] | None = None,
    durations: list[int | float | str] | None = None,
    pitches: list[int | str] | None = None,
    chords: list[str] | None = None,
    reference_position: int | float | str = "1:1",
    include_ruler: bool = False,
    start_bar: int = 1,
    bar_count: int = 16,
    bpm: float = 120.0,
    time_signature: str = "4/4",
    ppq: int = 480,
) -> str:
    """Zero-side-effect musical unit converter and project ruler."""
    project = None
    if str(project_id or "").strip():
        from bdf_studio import mcp_server

        project = mcp_server._store().get(project_id.strip())
    result = convert_musical_units(
        project,
        positions=positions,
        durations=durations,
        pitches=pitches,
        chords=chords,
        reference_position=reference_position,
        include_ruler=include_ruler,
        start_bar=start_bar,
        bar_count=bar_count,
        bpm=bpm,
        time_signature=time_signature,
        ppq=ppq,
    )
    return _dumps(result)


# ---------------------------------------------------------------------------
# FastMCP top-level gateway tools (strictly crafted per Prompt Engineering Guide)
# ---------------------------------------------------------------------------


def bdf_help(
    topic: Annotated[
        str,
        Field(
            default="",
            description=(
                "Empty string lists all 12 domains. Pass a domain id (e.g. 'vocal_notes', 'ai_music') "
                "to list its tools, or one/comma-separated tool names (e.g. 'batch_add_notes,set_tempo_map') "
                "to get full parameter schemas, allowed enums, unit tags, and minimal examples."
            ),
        ),
    ] = "",
    query: Annotated[
        str,
        Field(
            default="",
            description=(
                "Search across all registered tools in English or Chinese (e.g. 'harmony', '变速', '和弦', '分轨', 'export wav'). "
                "Use when you do not know the exact domain or tool name."
            ),
        ),
    ] = "",
    limit: Annotated[
        int,
        Field(
            default=12,
            ge=1,
            le=40,
            description="Maximum number of search matches to return (1-40).",
        ),
    ] = 12,
) -> str:
    """Discover BDF Studio DAW tools and inspect exact parameter schemas on demand.

    Use this before calling an unfamiliar tool with bdf_call, or with empty arguments to view
    the 12 domain map and canonical musical unit syntax. Do not guess parameter names or opaque
    dict keys — inspect them here first.
    """
    return bdf_help_impl(topic=topic, query=query, limit=limit)


def _mcp_error_result(payload: dict[str, Any]):
    from mcp.types import CallToolResult, TextContent

    return CallToolResult(
        isError=True,
        content=[TextContent(type="text", text=_dumps(payload))],
    )


async def bdf_call(
    tool: Annotated[
        str,
        Field(
            default="",
            description=(
                "Single tool name (e.g. 'create_project', 'batch_add_notes', 'get_project_summary') "
                "or 'domain.action' shorthand. Omit when using 'steps'."
            ),
        ),
    ] = "",
    args: Annotated[
        dict[str, Any] | None,
        Field(
            default=None,
            description=(
                "Arguments object for single-tool execution. Automatically translates unified musical units "
                "('1:1', '3:2.5', '1/4', '1/8.', '2 bars', '12.5s', 'C4', 'F#m7/C#', '3/4') and short aliases "
                "('start', 'end', 'duration', 'chord', 'time_signature') into exact project ticks, seconds, or MIDI."
            ),
        ),
    ] = None,
    steps: Annotated[
        list[dict[str, Any]] | None,
        Field(
            default=None,
            description=(
                "Declarative multi-step pipeline (1-32 steps) executed in one turn with no code sandbox. "
                "Each item accepts only {'tool': str, 'args'?: dict, 'as'?: str, 'select'?: list[str], 'human_units'?: bool}. "
                "Reference earlier outputs in later args via '$0.id', '$prev.tracks[0].id', or '${alias.field}' (escape literal '$' as '$$'). "
                "Execution stops on first error and returns completed steps plus a recovery hint."
            ),
        ),
    ] = None,
    select: Annotated[
        list[str] | None,
        Field(
            default=None,
            description=(
                "Optional field projection paths to trim large responses (e.g. ['id', 'bpm', 'tracks[].id', 'tracks[].name']). "
                "Prefer get_project_summary or select instead of fetching raw 50KB get_project dumps."
            ),
        ),
    ] = None,
    human_units: Annotated[
        bool,
        Field(
            default=True,
            description="When true (default), attaches readable coordinates (bar_beat, start_s, pitch_name, chord_name) alongside raw ticks/MIDI.",
        ),
    ] = True,
) -> str:
    """Execute any BDF Studio DAW tool or multi-step workflow with automatic musical-unit translation.

    Canonical unit convention (recommended; raw ticks/seconds/MIDI are also accepted seamlessly):
    - Position: 1-based 'bar:beat' ('1:1', '5:2.5') or '12.5s'
    - Duration: note value ('1/4', '1/8.', '1/8t'), '2 beats', '1 bar', or '2.5s'
    - Pitch: scientific note name ('C4'=60, 'F#4'=66, 'Bb3'=58); Chords: 'Am7', 'F#m7/C#'
    - Sequential melody: in batch_add_notes, omit 'start' to continue from the previous note and use {'rest': '1/8'} for rests.

    Use 'steps' to chain setup/compose workflows in one round trip. On validation error, read the returned
    'hint', 'allowed_values', or 'did_you_mean' to fix in one retry.
    """
    try:
        return await bdf_call_impl(
            tool=tool,
            args=args,
            steps=steps,
            select=select,
            human_units=human_units,
        )
    except GatewayError as exc:
        return _mcp_error_result(exc.payload)


def musical_convert(
    project_id: Annotated[
        str,
        Field(
            default="",
            description="Project ID to use its exact PPQ, tempo ramps, and variable time signatures. Leave empty to use bpm/time_signature/ppq defaults.",
        ),
    ] = "",
    positions: Annotated[
        list[int | float | str] | None,
        Field(
            default=None,
            description="Timeline positions to convert into ticks, 1-based bar:beat, and seconds (e.g. ['1:1', '5:3.5', '12.5s', 1920]).",
        ),
    ] = None,
    durations: Annotated[
        list[int | float | str] | None,
        Field(
            default=None,
            description="Durations to convert at reference_position (e.g. ['1/4', '1/8.', '1/8t', '2 bars', '1.5s', 480]).",
        ),
    ] = None,
    pitches: Annotated[
        list[int | str] | None,
        Field(
            default=None,
            description="Pitches to convert between note name, MIDI 0-127, pitch class, and Hz (e.g. ['C4', 'F#4', 69]).",
        ),
    ] = None,
    chords: Annotated[
        list[str] | None,
        Field(
            default=None,
            description="Chord symbols to parse into root, quality, and bass_pc (e.g. ['C', 'Am7', 'F#m7/C#']).",
        ),
    ] = None,
    reference_position: Annotated[
        int | float | str,
        Field(
            default="1:1",
            description="Anchor position used when converting durations across tempo ramps or meter changes.",
        ),
    ] = "1:1",
    include_ruler: Annotated[
        bool,
        Field(
            default=False,
            description="When true (or when no items are passed), include a bar-by-bar ruler table of ticks, seconds, meter, and BPM.",
        ),
    ] = False,
    start_bar: Annotated[
        int,
        Field(default=1, ge=1, description="First 1-based bar number for the ruler table."),
    ] = 1,
    bar_count: Annotated[
        int,
        Field(default=16, ge=1, le=256, description="Number of bars to include in the ruler table (1-256)."),
    ] = 16,
    bpm: Annotated[
        float,
        Field(default=120.0, gt=0.0, le=360.0, description="Standalone BPM used only when project_id is empty."),
    ] = 120.0,
    time_signature: Annotated[
        str,
        Field(default="4/4", description="Standalone meter (e.g. '3/4', '6/8') used only when project_id is empty."),
    ] = "4/4",
    ppq: Annotated[
        int,
        Field(default=480, ge=1, le=96000, description="Standalone PPQ used only when project_id is empty."),
    ] = 480,
) -> str:
    """Convert musical units and inspect a project's exact tempo/meter bar ruler without side effects.

    Use this whenever you need exact cross-unit numbers (bar:beat, ticks, seconds across tempo
    ramps, note durations, MIDI/note names, chord decompositions) instead of mental arithmetic.
    Not required before bdf_call, which already accepts human units directly.
    """
    try:
        return musical_convert_impl(
            project_id=project_id,
            positions=positions,
            durations=durations,
            pitches=pitches,
            chords=chords,
            reference_position=reference_position,
            include_ruler=include_ruler,
            start_bar=start_bar,
            bar_count=bar_count,
            bpm=bpm,
            time_signature=time_signature,
            ppq=ppq,
        )
    except Exception as exc:
        return _mcp_error_result({
            "ok": False,
            "tool": "musical_convert",
            "error": str(exc),
            "hint": {
                "positions": "1-based 'bar:beat' ('1:1', '3:2.5'), '12.5s', '500ms', '4 beats', or ticks",
                "durations": "'1/4', '1/8.', '1/8t', '2 bars', '1.5 beats', or '2.5s'",
                "pitches": "'C4' (=60), 'F#4' (=66), 'Bb3' (=58), or MIDI int 0-127",
                "chords": "'C', 'Am7', 'F#m7/C#', 'G7sus4'",
            },
        })


def register_gateway_tools(mcp) -> None:
    """Register the 3 compact progressive-disclosure gateway tools on a FastMCP instance."""
    mcp.tool(structured_output=False)(bdf_help)
    mcp.tool(structured_output=False)(bdf_call)
    mcp.tool(structured_output=False)(musical_convert)
