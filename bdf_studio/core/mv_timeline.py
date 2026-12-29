"""Derive everything a lyric video needs to know about the music.

The timeline is computed on demand from the project (and, for audio features, from a
rendered master WAV). It is plain JSON so the browser renderer can consume it as-is.
Nothing here is persisted.
"""
from __future__ import annotations

import base64
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from bdf_studio.core.audio import check_audio_file_budget
from bdf_studio.core.models import Project

TIMELINE_VERSION = 1
ENERGY_RATE = 20  # Hz, broadband/band envelopes
SPECTRUM_RATE = 30  # Hz, matches 30fps video with AnalyserNode-equivalent linear smoothing + gravity falloff
SPECTRUM_BANDS = 32

_REST_TOKENS = frozenset({"", "_", "sp", "ap", "sil", "pau", "br", "r"})
_MELISMA_TOKENS = frozenset({"-", "+", "~", "—"})
_LINE_END_PUNCT = set("，。！？；、,.!?;…")
_LATIN = re.compile(r"[A-Za-z0-9'’]")


@dataclass
class _Token:
    text: str
    start: float
    end: float
    pitch: int
    track_id: str


def _is_wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in {"W", "F"}


def _display_units(text: str) -> float:
    """Width estimate in CJK full-width units (latin letters count ~0.55)."""
    return sum(1.0 if _is_wide(ch) else (0.3 if ch.isspace() else 0.55) for ch in text)


def _is_latin_token(text: str) -> bool:
    return bool(_LATIN.search(text)) and not any(_is_wide(ch) for ch in text)


def _audible_vocal_tracks(project: Project):
    tracks = project.vocal_tracks()
    soloed = [t for t in tracks if getattr(t, "solo", False)]
    pool = soloed or tracks
    return [t for t in pool if not getattr(t, "mute", False)]


def _track_tokens(project: Project, track) -> list[_Token]:
    tokens: list[_Token] = []
    for note in track.active_vocal_notes():
        raw = (note.lyric or "").strip()
        start = project.ticks_to_seconds(note.start_ticks)
        end = project.ticks_to_seconds(note.start_ticks + note.duration_ticks)
        if raw in _MELISMA_TOKENS:
            if tokens and start - tokens[-1].end <= 0.08:
                tokens[-1].end = max(tokens[-1].end, end)
            continue
        if raw.lower() in _REST_TOKENS:
            continue
        tokens.append(_Token(raw, start, end, int(note.pitch), track.id))
    return tokens


def _join_words(tokens: list[_Token]) -> list[dict[str, Any]]:
    """Return display words; latin syllables ending with '-' glue to the next token."""
    words: list[dict[str, Any]] = []
    for tok in tokens:
        text = tok.text
        glue_next = text.endswith("-") and len(text) > 1 and _is_latin_token(text[:-1])
        if glue_next:
            text = text[:-1]
        space = False
        if words and _is_latin_token(text) and not words[-1].get("_glue"):
            prev = words[-1]["text"]
            space = bool(prev) and (_is_latin_token(prev) or prev[-1] in ",.!?;")
        words.append({
            "text": text,
            "start": round(tok.start, 4),
            "end": round(max(tok.end, tok.start + 0.02), 4),
            "pitch": tok.pitch,
            "space": space,
            "_glue": glue_next,
        })
    for word in words:
        word.pop("_glue", None)
    return words


def _split_gap(project: Project, at_seconds: float) -> float:
    """Rest length that ends a line: a little over half a beat, at least 0.28 s."""
    ticks = project.seconds_to_ticks(at_seconds)
    beat_seconds = project.tick_duration_seconds(ticks, project.beat_unit_ticks_at(ticks))
    return max(0.28, 0.6 * beat_seconds)


def _segment(project: Project, tokens: list[_Token], max_units: float = 15.0, max_seconds: float = 7.5) -> list[list[_Token]]:
    if not tokens:
        return []
    lines: list[list[_Token]] = [[tokens[0]]]
    for prev, tok in zip(tokens, tokens[1:], strict=False):
        gap = tok.start - prev.end
        if gap >= _split_gap(project, prev.end) or prev.text[-1:] in _LINE_END_PUNCT:
            lines.append([tok])
        else:
            lines[-1].append(tok)

    def too_long(line: list[_Token]) -> bool:
        units = _display_units("".join(t.text for t in line))
        return len(line) > 1 and (units > max_units or line[-1].end - line[0].start > max_seconds)

    def split(line: list[_Token]) -> list[list[_Token]]:
        if not too_long(line):
            return [line]
        n = len(line)
        best, best_score = n // 2, -1e9
        for i in range(1, n):
            gap = line[i].start - line[i - 1].end
            balance = 1.0 - abs(i - n / 2) / (n / 2)
            punct = 0.6 if line[i - 1].text[-1:] in _LINE_END_PUNCT else 0.0
            score = gap * 4.0 + balance + punct
            if score > best_score:
                best, best_score = i, score
        return split(line[:best]) + split(line[best:])

    out: list[list[_Token]] = []
    for line in lines:
        out.extend(split(line))

    # Fold single-token lines into the nearer neighbour when the merge stays readable.
    merged: list[list[_Token]] = []
    for line in out:
        if merged and len(line) == 1:
            prev = merged[-1]
            gap = line[0].start - prev[-1].end
            if gap < 1.2 and _display_units("".join(t.text for t in prev + line)) <= max_units + 2:
                prev.extend(line)
                continue
        merged.append(line)
    final: list[list[_Token]] = []
    for line in merged:
        if final and len(final[-1]) == 1:
            single = final[-1]
            gap = line[0].start - single[-1].end
            if gap < 1.2 and _display_units("".join(t.text for t in single + line)) <= max_units + 2:
                final[-1] = single + line
                continue
        final.append(line)
    return final


def build_lyric_lines(project: Project) -> list[dict[str, Any]]:
    tracks = _audible_vocal_tracks(project)
    per_track = [(t, _track_tokens(project, t)) for t in tracks]
    per_track = [(t, toks) for t, toks in per_track if toks]
    if not per_track:
        return []
    lead_id = max(per_track, key=lambda item: len(item[1]))[0].id
    lines: list[dict[str, Any]] = []
    for track, toks in per_track:
        for segment in _segment(project, toks):
            words = _join_words(segment)
            text = "".join((" " if w["space"] else "") + w["text"] for w in words)
            lines.append({
                "start": words[0]["start"],
                "end": words[-1]["end"],
                "text": text,
                "words": words,
                "track": track.id,
                "role": "lead" if track.id == lead_id else "harmony",
            })
    lead_spans = [(ln["start"], ln["end"]) for ln in lines if ln["role"] == "lead"]
    for line in lines:
        if line["role"] != "lead" and not any(s < line["end"] and line["start"] < e for s, e in lead_spans):
            line["role"] = "lead"  # a non-overlapping second singer takes the lead slot
    lines.sort(key=lambda ln: (ln["start"], 0 if ln["role"] == "lead" else 1))
    for index, line in enumerate(lines):
        line["index"] = index
    return lines


def build_beats(project: Project, duration: float) -> tuple[list[float], list[float]]:
    beats: list[float] = []
    bars: list[float] = []
    end_ticks = project.seconds_to_ticks(duration) + project.ppq
    bar = 0
    while True:
        bar_start = project.ticks_for_bar(bar)
        if bar_start > end_ticks or bar > 4000:
            break
        sig = project.signature_at_bar(bar)
        unit = project.ppq * 4 / sig.denominator
        bars.append(round(project.ticks_to_seconds(bar_start), 4))
        for k in range(sig.numerator):
            beats.append(round(project.ticks_to_seconds(bar_start + k * unit), 4))
        bar += 1
    return beats, bars


def build_chords(project: Project) -> list[dict[str, Any]]:
    from bdf_studio.core.chords import chord_label, expanded_chord_events

    out = []
    for start, duration, event in expanded_chord_events(project):
        out.append({
            "start": round(project.ticks_to_seconds(start), 4),
            "end": round(project.ticks_to_seconds(start + duration), 4),
            "name": chord_label(event),
            "root": int(event.root),
        })
    out.sort(key=lambda c: c["start"])
    return out


def _normalize(values: np.ndarray, lo_pct: float = 5.0, hi_pct: float = 98.0) -> np.ndarray:
    if values.size == 0:
        return values
    lo, hi = np.percentile(values, lo_pct), np.percentile(values, hi_pct)
    if hi - lo < 1e-6:
        return np.zeros_like(values)
    return np.clip((values - lo) / (hi - lo), 0.0, 1.0)


def _smooth(values: np.ndarray, attack: float, release: float) -> np.ndarray:
    out = np.empty_like(values)
    level = 0.0
    for i, v in enumerate(values):
        coef = attack if v > level else release
        level += (v - level) * coef
        out[i] = level
    return out


def analyze_audio(path: Path) -> dict[str, Any]:
    """Band energy envelopes, onsets and a compact visualizer spectrum from a master WAV."""
    import soundfile as sf

    check_audio_file_budget(path)
    audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
    mono = audio.mean(axis=1) if audio.size else np.zeros(1, dtype=np.float32)
    duration = len(mono) / float(sr) if sr else 0.0
    n_fft = 2048
    window = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)

    def frames(rate: int, win_size: int = n_fft) -> np.ndarray:
        win = window if win_size == n_fft else np.hanning(win_size).astype(np.float32)
        count = max(1, int(math.ceil(duration * rate)))
        centers = (np.arange(count) / rate * sr).astype(np.int64)
        padded = np.pad(mono, (win_size // 2, win_size // 2))
        idx = centers[:, None] + np.arange(win_size)[None, :]
        idx = np.clip(idx, 0, len(padded) - 1)
        return np.abs(np.fft.rfft(padded[idx] * win, axis=1))

    mag = frames(ENERGY_RATE)
    power = mag ** 2

    def band(lo: float, hi: float) -> np.ndarray:
        sel = (freqs >= lo) & (freqs < hi)
        return 10.0 * np.log10(power[:, sel].mean(axis=1) + 1e-10)

    low, mid, high = band(20, 250), band(250, 2000), band(2000, 12000)
    rms = 10.0 * np.log10(power.mean(axis=1) + 1e-10)
    flux = np.maximum(0.0, np.diff(np.log1p(mag), axis=0, prepend=np.log1p(mag[:1]))).sum(axis=1)
    env = {
        "rate": ENERGY_RATE,
        "rms": _smooth(_normalize(rms), 0.6, 0.15),
        "low": _smooth(_normalize(low), 0.7, 0.2),
        "mid": _smooth(_normalize(mid), 0.6, 0.15),
        "high": _smooth(_normalize(high), 0.6, 0.2),
        "onset": _normalize(flux, 50.0, 99.5),
    }

    # Industry-standard music visualizer pipeline (Web Audio AnalyserNode + CAVA):
    # 1) 2048-point FFT at 30 Hz across 50 Hz - 10 kHz log bands (avoids sub-50Hz rumble and >10kHz hiss).
    spec_mag = frames(SPECTRUM_RATE, n_fft)
    edges = np.geomspace(50.0, 10000.0, SPECTRUM_BANDS + 1)
    bands = np.stack([
        spec_mag[:, (freqs >= edges[i]) & (freqs < edges[i + 1])].mean(axis=1)
        if np.any((freqs >= edges[i]) & (freqs < edges[i + 1]))
        else np.zeros(len(spec_mag))
        for i in range(SPECTRUM_BANDS)
    ], axis=1)
    # 2) Linear-magnitude EMA smoothing BEFORE dB conversion (AnalyserNode smoothingTimeConstant=0.8 @ 60Hz == 0.64 @ 30Hz).
    lin = np.empty_like(bands)
    lin[0] = bands[0]
    s = 0.64
    for i in range(1, len(bands)):
        lin[i] = s * lin[i - 1] + (1.0 - s) * bands[i]
    # 3) Convert to dB with mild +3 dB/octave pink-noise perceptual tilt on a single global song-wide 55 dB scale
    # (never amplify quiet high-frequency hiss per-band).
    centers = np.sqrt(edges[:-1] * edges[1:])
    tilt_db = 3.0 * np.log2(centers / 200.0)
    db = 20.0 * np.log10(lin + 1e-9) + tilt_db[None, :]
    global_top = float(np.percentile(db, 99.5)) if db.size else 0.0
    spec = np.clip((db - (global_top - 55.0)) / 55.0, 0.0, 1.0)
    # 4) CAVA parabolic gravity falloff: instant upward response, crisp physical gravity drop.
    peak = spec[0].copy()
    fall = np.zeros(SPECTRUM_BANDS, dtype=np.float32)
    prev = spec[0].copy()
    for i in range(1, len(spec)):
        cur = spec[i]
        falling = cur < prev
        fall = np.where(falling, fall + 0.085, 0.0)
        peak = np.where(falling, peak, cur)
        grav = np.maximum(0.0, peak * (1.0 - fall * fall * 2.2))
        spec[i] = np.where(falling, np.maximum(cur, grav), cur)
        prev = spec[i]
    spec_u8 = (np.clip(spec, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)

    return {
        "duration": duration,
        "energy": {k: (np.round(v, 3).tolist() if isinstance(v, np.ndarray) else v) for k, v in env.items()},
        "spectrum": {"rate": SPECTRUM_RATE, "bands": SPECTRUM_BANDS, "data": base64.b64encode(spec_u8.tobytes()).decode("ascii")},
    }


def build_sections(bars: list[float], duration: float, energy: dict[str, Any] | None, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coarse song sections from per-bar loudness and lyric presence."""
    edges = [b for b in bars if b < duration] + [duration]
    if len(edges) < 2:
        return [{"start": 0.0, "end": round(duration, 4), "level": 0.5, "kind": "verse"}]
    rms = np.asarray(energy["rms"], dtype=np.float32) if energy else None
    rate = energy["rate"] if energy else ENERGY_RATE
    levels = []
    for a, b in zip(edges, edges[1:], strict=False):
        if rms is not None and rms.size:
            seg = rms[int(a * rate): max(int(a * rate) + 1, int(b * rate))]
            levels.append(float(seg.mean()) if seg.size else 0.0)
        else:
            levels.append(0.5)
    lv = np.asarray(levels)
    if lv.size >= 3:
        lv = np.convolve(np.pad(lv, 1, mode="edge"), np.ones(3) / 3, mode="valid")
    hi_t = float(np.quantile(lv, 0.66)) if lv.size else 0.5
    lo_t = float(np.quantile(lv, 0.33)) if lv.size else 0.5
    tiers = [2 if v >= hi_t and v - lo_t > 0.08 else (0 if v <= lo_t else 1) for v in lv]
    runs: list[list[int]] = []
    for i, tier in enumerate(tiers):
        if runs and runs[-1][0] == tier:
            runs[-1][2] = i
        else:
            runs.append([tier, i, i])
    # absorb runs shorter than 2 bars into the previous run
    compact: list[list[int]] = []
    for run in runs:
        if compact and run[2] - run[1] + 1 < 2:
            compact[-1][2] = run[2]
        else:
            compact.append(run)
    sections = []
    for n, (tier, i0, i1) in enumerate(compact):
        start, end = edges[i0], edges[i1 + 1]
        sung = any(ln["start"] < end and start < ln["end"] for ln in lines)
        if not sung:
            kind = "intro" if n == 0 else ("outro" if n == len(compact) - 1 else "instrumental")
        else:
            kind = "chorus" if tier == 2 else ("verse" if tier == 0 else "pre")
        sections.append({"start": round(start, 4), "end": round(end, 4), "level": round(float(np.mean(lv[i0:i1 + 1])), 3), "kind": kind})
    return sections


def extract_palette(image_path: Path, count: int = 10) -> list[str]:
    """Dominant colours of a cover image, most populous first."""
    from PIL import Image

    with Image.open(image_path) as img:
        small = img.convert("RGB").resize((96, 96))
        # Fine-grained buckets so a small accent colour is not averaged into a grey neighbour.
        quant = small.quantize(colors=max(count * 2, 24), method=Image.Quantize.MEDIANCUT)
        pal = quant.getpalette() or []
        counts = sorted(quant.getcolors() or [], reverse=True)
    out: list[str] = []
    for _n, idx in counts:
        r, g, b = pal[idx * 3: idx * 3 + 3]
        hexcode = f"#{r:02x}{g:02x}{b:02x}"
        if all(sum(abs(int(hexcode[i:i + 2], 16) - int(o[i:i + 2], 16)) for i in (1, 3, 5)) > 40 for o in out):
            out.append(hexcode)
        if len(out) >= count:
            break
    return out


def build_mv_timeline(
    project: Project,
    *,
    master_wav: Path | None = None,
    cover_path: Path | None = None,
    title: str | None = None,
    artist: str | None = None,
    analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    lines = build_lyric_lines(project)
    if analysis is None and master_wav is not None:
        analysis = analyze_audio(master_wav)
    project_seconds = project.ticks_to_seconds(project.duration_ticks())
    duration = analysis["duration"] if analysis and analysis["duration"] > 0 else max(project_seconds, lines[-1]["end"] + 1.0 if lines else 4.0)
    beats, bars = build_beats(project, duration)
    energy = analysis["energy"] if analysis else None
    palette: list[str] = []
    if cover_path is not None:
        try:
            palette = extract_palette(cover_path)
        except Exception:  # noqa: BLE001 - unreadable art falls back to preset palettes
            palette = []
    tempo = project.normalized_tempo_map()
    return {
        "version": TIMELINE_VERSION,
        "duration": round(duration, 4),
        "title": title if title is not None else project.title,
        "artist": artist or "",
        "bpm": float(tempo[0].bpm) if tempo else float(project.bpm),
        "lines": lines,
        "beats": beats,
        "bars": bars,
        "chords": build_chords(project),
        "energy": energy,
        "spectrum": analysis["spectrum"] if analysis else None,
        "sections": build_sections(bars, duration, energy, lines),
        "palette": palette,
    }
