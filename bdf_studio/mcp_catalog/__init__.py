"""Unified tool catalog combining all 5 domain shards plus gateway-native helpers."""
from __future__ import annotations

import math
import re
from functools import lru_cache

from bdf_studio.mcp_catalog.schema import (
    DOMAIN_BY_ID,
    DOMAINS,
    DomainSpec,
    ParamSpec,
    ToolCatalogEntry,
    UnitKind,
)

__all__ = [
    "DOMAIN_BY_ID",
    "DOMAINS",
    "DomainSpec",
    "ParamSpec",
    "ToolCatalogEntry",
    "UnitKind",
    "get_catalog",
    "resolve_tool_name",
    "search_catalog",
]

_GATEWAY_NATIVE_ENTRIES: dict[str, ToolCatalogEntry] = {
    "get_project_summary": ToolCatalogEntry(
        name="get_project_summary",
        domain="project",
        action="summary",
        summary="Return a compact human-readable overview of a project's tempo, meter, tracks, clips, and note previews.",
        when_to_use="Inspecting an existing project's IDs, tracks, tempo/meter, chords, and note spans without pulling a 50KB raw JSON dump.",
        when_not_to_use="When you need full raw phoneme timings or every single automation point; use get_project with select instead.",
        keywords=("summary", "overview", "inspect", "project", "tracks", "notes", "摘要", "概览", "查看工程", "项目信息", "轨道列表"),
        params={
            "project_id": ParamSpec(
                name="project_id",
                description="Target project ID (from list_projects or create_project).",
            ),
            "max_notes_per_track": ParamSpec(
                name="max_notes_per_track",
                description="Maximum preview notes returned per track (default 16; set 0 to omit note previews).",
                example=16,
            ),
        },
        example={"project_id": "proj_abc123", "max_notes_per_track": 16},
        returns="Compact project metadata, tracks with bar:beat spans and pitch ranges, buses, and chord clips.",
    ),
    "musical_convert": ToolCatalogEntry(
        name="musical_convert",
        domain="project",
        action="convert",
        summary="Convert musical positions, durations, pitches, and chords, or print a project bar ruler.",
        when_to_use="Need exact cross-unit values (bar:beat, ticks, seconds across tempo ramps, MIDI/note names, chord fields) without mental math.",
        when_not_to_use="Before normal bdf_call edits; bdf_call already translates human units automatically.",
        keywords=("convert", "ruler", "unit", "tick", "bar", "beat", "bpm", "midi", "pitch", "chord", "seconds", "换算", "标尺", "小节", "拍号", "音名", "度量衡"),
        params={
            "project_id": ParamSpec(
                name="project_id",
                description="Project ID whose PPQ, tempo map, and signature map govern conversion. Empty uses standalone bpm/time_signature/ppq.",
            ),
            "positions": ParamSpec(
                name="positions",
                description="List of positions to convert (e.g. ['1:1', '5:2.5', '12.5s', 1920]).",
                example=["1:1", "5:1", "12.5s"],
            ),
            "durations": ParamSpec(
                name="durations",
                description="List of durations to convert at reference_position (e.g. ['1/4', '1/8.', '2 bars', '1.5s']).",
                example=["1/4", "1/8.", "1 bar"],
            ),
            "pitches": ParamSpec(
                name="pitches",
                description="List of note names or MIDI numbers (e.g. ['C4', 'F#4', 69]).",
                example=["C4", "F#4", 69],
            ),
            "chords": ParamSpec(
                name="chords",
                description="List of chord symbols to decompose into root, quality, and bass_pc (e.g. ['Am7', 'F#m7/C#']).",
                example=["Am7", "F#m7/C#"],
            ),
            "reference_position": ParamSpec(
                name="reference_position",
                description="Anchor timeline position for duration conversions across tempo or meter changes (default '1:1').",
                example="1:1",
            ),
            "include_ruler": ParamSpec(
                name="include_ruler",
                description="Include a bar-by-bar table of ticks, seconds, meter, and BPM (auto-enabled when no conversion lists are given).",
            ),
            "start_bar": ParamSpec(
                name="start_bar",
                description="First 1-based bar number for the ruler table (default 1).",
            ),
            "bar_count": ParamSpec(
                name="bar_count",
                description="Number of bars in the ruler table (1-256, default 16).",
            ),
            "bpm": ParamSpec(
                name="bpm",
                description="Standalone BPM when project_id is empty (1-360, default 120).",
            ),
            "time_signature": ParamSpec(
                name="time_signature",
                description="Standalone meter like '4/4', '3/4', '6/8' when project_id is empty.",
            ),
            "ppq": ParamSpec(
                name="ppq",
                description="Standalone pulses per quarter note when project_id is empty (default 480).",
            ),
        },
        example={"project_id": "proj_abc123", "positions": ["5:1"], "pitches": ["F#4"], "include_ruler": True},
        returns="Converted positions, durations, pitches, chords, and/or bar ruler table.",
    ),
}


@lru_cache(maxsize=1)
def get_catalog() -> dict[str, ToolCatalogEntry]:
    """Load and merge all catalog shards into one immutable-order dictionary."""
    from bdf_studio.mcp_catalog.part_library_io import ENTRIES as lib_io_entries
    from bdf_studio.mcp_catalog.part_mix_ai_video import ENTRIES as mix_ai_entries
    from bdf_studio.mcp_catalog.part_project_tracks import ENTRIES as proj_entries
    from bdf_studio.mcp_catalog.part_vocal_notes_midi import ENTRIES as notes_entries
    from bdf_studio.mcp_catalog.part_vocal_synth_audio import ENTRIES as synth_entries

    merged: dict[str, ToolCatalogEntry] = {}
    for shard in (
        proj_entries,
        _GATEWAY_NATIVE_ENTRIES,
        notes_entries,
        synth_entries,
        mix_ai_entries,
        lib_io_entries,
    ):
        for key, entry in shard.items():
            if key in merged:
                raise RuntimeError(f"duplicate catalog tool key: {key}")
            merged[key] = entry
    return merged


@lru_cache(maxsize=1)
def _cli_lookup() -> dict[str, str]:
    catalog = get_catalog()
    mapping: dict[str, str] = {}
    for name, entry in catalog.items():
        mapping[name.lower()] = name
        mapping[f"{entry.domain}.{entry.action}".lower()] = name
        mapping[f"{entry.domain} {entry.action}".lower()] = name
        mapping[f"{entry.domain}:{entry.action}".lower()] = name
        action_snake = entry.action.replace("-", "_")
        mapping[f"{entry.domain}.{action_snake}".lower()] = name
        mapping[f"{entry.domain} {action_snake}".lower()] = name
        mapping[f"{entry.domain}:{action_snake}".lower()] = name
        mapping[name.replace("_", "-").lower()] = name
    return mapping


def resolve_tool_name(ref: str) -> str | None:
    """Resolve an exact tool name, kebab-case name, or 'domain.action' / 'domain action' shorthand."""
    raw = str(ref or "").strip()
    if not raw:
        return None
    normalized = re.sub(r"\s+", " ", raw.lower())
    return _cli_lookup().get(normalized)


_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _tokenize_bilingual(text: str) -> list[str]:
    """Tokenize English words + Chinese characters and bigrams for strong cross-lingual recall."""
    lowered = text.lower().replace("_", " ").replace("-", " ")
    tokens = _TOKEN_RE.findall(lowered)
    # Add 2-char Chinese bigrams so phrases like '变速', '和弦', '分轨' score cleanly
    for run in _ZH_RUN_RE.findall(lowered):
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


@lru_cache(maxsize=1)
def _search_index() -> tuple[list[tuple[ToolCatalogEntry, list[str], dict[str, int], str]], dict[str, float], float]:
    catalog = get_catalog()
    docs: list[tuple[ToolCatalogEntry, list[str], dict[str, int], str]] = []
    df: dict[str, int] = {}
    total_len = 0
    for entry in catalog.values():
        d_spec = DOMAIN_BY_ID.get(entry.domain)
        # Weight name/action/keywords higher by repeating them cleanly in the indexed bag
        parts = [
            entry.name,
            entry.name,
            entry.action,
            entry.domain,
            " ".join(entry.keywords),
            " ".join(entry.keywords),
            entry.summary,
            entry.when_to_use,
            " ".join(entry.params.keys()),
        ]
        if d_spec:
            parts.extend([d_spec.title, d_spec.zh_title, " ".join(d_spec.keywords)])
        blob = " ".join(parts)
        toks = _tokenize_bilingual(blob)
        tf: dict[str, int] = {}
        for tok in toks:
            tf[tok] = tf.get(tok, 0) + 1
        for tok in tf:
            df[tok] = df.get(tok, 0) + 1
        total_len += len(toks)
        docs.append((entry, toks, tf, blob.lower()))
    n_docs = max(1, len(docs))
    idf = {tok: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5)) for tok, freq in df.items()}
    avgdl = total_len / n_docs
    return docs, idf, avgdl


def search_catalog(query: str, *, limit: int = 12, domain: str | None = None) -> list[ToolCatalogEntry]:
    """BM25 + exact/substring bilingual search over all registered BDF Studio tools."""
    clean = str(query or "").strip().lower()
    docs, idf, avgdl = _search_index()
    if domain:
        dom = domain.strip().lower()
        docs = [d for d in docs if d[0].domain == dom]
    if not clean:
        return [d[0] for d in docs[:limit]]

    q_tokens = _tokenize_bilingual(clean)
    k1, b = 1.5, 0.75
    scored: list[tuple[float, ToolCatalogEntry]] = []
    for entry, toks, tf, blob in docs:
        score = 0.0
        dl = max(1, len(toks))
        for qt in q_tokens:
            freq = tf.get(qt, 0)
            if freq > 0:
                score += idf.get(qt, 0.5) * (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / avgdl))
        # Direct exact/substring boosts
        if clean == entry.name.lower() or clean == f"{entry.domain}.{entry.action}".lower():
            score += 50.0
        elif clean in entry.name.lower() or clean in entry.action.lower():
            score += 12.0
        if any(clean == kw.lower() for kw in entry.keywords):
            score += 15.0
        elif clean in blob:
            score += 4.0
        if score > 0.0:
            scored.append((score, entry))

    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    return [entry for _, entry in scored[:limit]]
