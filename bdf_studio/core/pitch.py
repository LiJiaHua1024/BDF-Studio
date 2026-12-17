from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
import math
from operator import attrgetter

import numpy as np

from .expression import CompiledEnvelope, _seconds_to_ticks_array, _ticks_to_seconds_array
from .models import Note, Project

_ATTR_TICKS = attrgetter("ticks")
_ATTR_OFFSET_MS = attrgetter("offset_ms")


def midi_to_hz(pitch: float) -> float:
    return 440.0 * (2.0 ** ((pitch - 69.0) / 12.0))


def hz_to_midi(hz: float) -> float:
    if hz <= 0:
        raise ValueError("0Hz/unvoiced frames have no MIDI pitch")
    return 69.0 + 12.0 * math.log2(hz / 440.0)


def transpose_notes_preserve_intervals(notes: Sequence[Note], semitones: int) -> list[tuple[int, int]]:
    """Return (note id, new pitch) while requiring exact interval conservation."""
    if not notes:
        return []
    original = [note.pitch for note in notes]
    shifted = [pitch + semitones for pitch in original]
    if min(shifted) < 0 or max(shifted) > 127:
        raise ValueError("transposition rejected: would require clamping or octave folding")
    before = [b - a for a, b in zip(original, original[1:], strict=False)]
    after = [b - a for a, b in zip(shifted, shifted[1:], strict=False)]
    if before != after:
        raise AssertionError("internal error: semitone interval conservation violated")
    return [(note.id, pitch) for note, pitch in zip(notes, shifted, strict=False)]


def validate_no_octave_folding(original: Sequence[int], rendered: Sequence[float], tolerance_cents: float = 60.0) -> None:
    """Validate rendered F0 follows target pitch without isolated octave substitutions."""
    if len(original) != len(rendered):
        raise ValueError("target/rendered pitch lengths differ")
    for index, (target, actual) in enumerate(zip(original, rendered, strict=False)):
        cents = abs((actual - target) * 100.0)
        octave_distance = abs(cents - 1200.0)
        if octave_distance < tolerance_cents:
            raise ValueError(f"note {index} appears octave-folded ({cents:.1f} cents off)")


def sanitize_f0(f0_hz: Iterable[float], max_gap_frames: int = 8) -> np.ndarray:
    """Remove 0Hz/unvoiced pollution and interpolate only short internal gaps."""
    arr = np.asarray(list(f0_hz), dtype=np.float64).copy()
    arr[~np.isfinite(arr)] = np.nan
    arr[arr <= 0.0] = np.nan
    valid = np.flatnonzero(np.isfinite(arr))
    if len(valid) == 0:
        return arr
    first, last = int(valid[0]), int(valid[-1])
    x = np.arange(first, last + 1)
    xp = valid[(valid >= first) & (valid <= last)]
    fp = arr[xp]
    interp = np.interp(x, xp, fp)
    isnan = ~np.isfinite(arr[first:last + 1])
    if np.any(isnan):
        groups: list[tuple[int, int]] = []
        start = None
        for i, missing in enumerate(isnan):
            if missing and start is None:
                start = i
            if start is not None and (not missing or i == len(isnan) - 1):
                end = i if not missing else i + 1
                groups.append((start, end))
                start = None
        for a, b in groups:
            if b - a > max_gap_frames:
                interp[a:b] = np.nan
    arr[first:last + 1] = interp
    return arr


def correct_octave_errors(f0_hz: Iterable[float], median_window: int = 7, threshold_ratio: float = 1.7) -> np.ndarray:
    """Correct isolated octave jumps while preserving melodic leaps."""
    arr = sanitize_f0(f0_hz)
    valid = np.isfinite(arr)
    if valid.sum() < 3:
        return arr
    out = arr.copy()
    indices = np.flatnonzero(valid)
    for idx in indices:
        lo = max(0, idx - median_window // 2)
        hi = min(len(arr), idx + median_window // 2 + 1)
        neighborhood = arr[lo:hi]
        neighborhood = neighborhood[np.isfinite(neighborhood)]
        neighborhood = neighborhood[neighborhood != arr[idx]]
        if len(neighborhood) < 2:
            continue
        med = float(np.median(neighborhood))
        ratio = arr[idx] / med
        if ratio >= threshold_ratio and abs(arr[idx] / 2.0 - med) / med < 0.12:
            out[idx] = arr[idx] / 2.0
        elif ratio <= 1.0 / threshold_ratio and abs(arr[idx] * 2.0 - med) / med < 0.12:
            out[idx] = arr[idx] * 2.0
    return out


def interpolated_pitch_cents(points: Sequence, offset_ms: float) -> float:
    """Linearly interpolate a per-note pitch-handle curve in cents in O(log P) lookup."""
    n = len(points)
    if n == 0:
        return 0.0
    if n == 1:
        return float(points[0].cents)
    ordered = sorted(points, key=_ATTR_OFFSET_MS)
    if offset_ms <= ordered[0].offset_ms:
        return float(ordered[0].cents)
    if offset_ms >= ordered[-1].offset_ms:
        return float(ordered[-1].cents)
    idx = bisect_left(ordered, offset_ms, key=_ATTR_OFFSET_MS)
    left = ordered[idx - 1]
    right = ordered[idx]
    span = max(1e-9, right.offset_ms - left.offset_ms)
    ratio = (offset_ms - left.offset_ms) / span
    return float(left.cents + (right.cents - left.cents) * ratio)


def vibrato_envelope(note: Note, offset_ms: float, duration_ms: float) -> float:
    """Return the deterministic vibrato amplitude envelope for a note-local offset."""
    vibrato = note.vibrato
    if not vibrato or duration_ms <= 0:
        return 0.0
    start_ms = vibrato.start_ratio * duration_ms
    if offset_ms < start_ms or offset_ms > duration_ms:
        return 0.0
    span_ms = max(1e-9, duration_ms - start_ms)
    attack_ms = max(0.0, min(1.0, vibrato.attack_ratio)) * span_ms
    release_ms = max(0.0, min(1.0, vibrato.release_ratio)) * span_ms
    attack = 1.0 if attack_ms <= 0 else max(0.0, min(1.0, (offset_ms - start_ms) / attack_ms))
    release = 1.0 if release_ms <= 0 else max(0.0, min(1.0, (duration_ms - offset_ms) / release_ms))
    return float(min(attack, release))


def note_expression_cents(note: Note, offset_ms: float, duration_ms: float) -> float:
    """Return deterministic per-note vibrato plus interpolated pitch-handle cents."""
    cents = interpolated_pitch_cents(note.pitch_curve, offset_ms) if note.pitch_curve else 0.0
    if note.vibrato and duration_ms > 0:
        envelope = vibrato_envelope(note, offset_ms, duration_ms)
        if envelope:
            cents += max(0.0, min(2.0, note.pitch_modulation)) * envelope * note.vibrato.depth_cents * math.sin(
                2.0 * math.pi * note.vibrato.frequency_hz * offset_ms / 1000.0 + note.vibrato.phase
            )
    return float(cents)


def note_expression_cents_array(note: Note, offsets_ms: np.ndarray, duration_ms: float) -> np.ndarray:
    """Vectorized per-note pitch-handle curve + vibrato evaluation across an array of offsets_ms."""
    offs = np.asarray(offsets_ms, dtype=np.float64)
    if note.pitch_curve:
        ordered = sorted(note.pitch_curve, key=_ATTR_OFFSET_MS) if len(note.pitch_curve) > 1 else list(note.pitch_curve)
        p_offs = [float(p.offset_ms) for p in ordered]
        p_vals = [float(p.cents) for p in ordered]
        cents = CompiledEnvelope(p_offs, p_vals, [False] * len(p_offs), default=0.0).values_at(offs)
    else:
        cents = np.zeros(offs.shape, dtype=np.float64)

    vibrato = note.vibrato
    if vibrato and duration_ms > 0.0:
        pmod = max(0.0, min(2.0, float(note.pitch_modulation)))
        if pmod > 0.0 and vibrato.depth_cents != 0.0:
            start_ms = vibrato.start_ratio * duration_ms
            active = (offs >= start_ms) & (offs <= duration_ms)
            if np.any(active):
                act_offs = offs[active]
                span_ms = max(1e-9, duration_ms - start_ms)
                attack_ms = max(0.0, min(1.0, vibrato.attack_ratio)) * span_ms
                release_ms = max(0.0, min(1.0, vibrato.release_ratio)) * span_ms
                atk = np.ones_like(act_offs) if attack_ms <= 0.0 else np.clip((act_offs - start_ms) / attack_ms, 0.0, 1.0)
                rel = np.ones_like(act_offs) if release_ms <= 0.0 else np.clip((duration_ms - act_offs) / release_ms, 0.0, 1.0)
                env = np.minimum(atk, rel)
                cents[active] += (
                    pmod
                    * env
                    * vibrato.depth_cents
                    * np.sin(2.0 * np.pi * vibrato.frequency_hz * act_offs / 1000.0 + vibrato.phase)
                )
    return cents


class CompiledPitchEnvelope:
    """Pre-compiled pitch_cents + forward-held voicing evaluator supporting mixed absolute/relative points."""

    __slots__ = ("abs_base_env", "abs_coeff_env", "empty", "has_abs", "legacy_env", "ticks_arr", "voiced_after")

    def __init__(self, points: Sequence | None) -> None:
        if not points:
            self.empty = True
            self.has_abs = False
            self.legacy_env = CompiledEnvelope([], [], [], default=0.0)
            self.abs_base_env = self.legacy_env
            self.abs_coeff_env = self.legacy_env
            self.ticks_arr = np.empty(0, dtype=np.float64)
            self.voiced_after = np.empty(0, dtype=bool)
            return

        self.empty = False
        ordered = sorted(points, key=_ATTR_TICKS) if len(points) > 1 else list(points)
        tick_list = [float(p.ticks) for p in ordered]
        val_list = [float(p.value) for p in ordered]
        step_list = [getattr(p, "curve", "linear") == "step" for p in ordered]
        self.legacy_env = CompiledEnvelope(tick_list, val_list, step_list, default=0.0)
        self.ticks_arr = self.legacy_env.ticks_arr

        abs_raw = [getattr(p, "absolute_pitch", None) for p in ordered]
        self.has_abs = any(a is not None for a in abs_raw)
        if self.has_abs:
            base_vals = [float(a) * 100.0 if a is not None else v for a, v in zip(abs_raw, val_list, strict=False)]
            coeff_vals = [-100.0 if a is not None else 0.0 for a in abs_raw]
            self.abs_base_env = CompiledEnvelope(tick_list, base_vals, step_list, default=0.0)
            self.abs_coeff_env = CompiledEnvelope(tick_list, coeff_vals, step_list, default=0.0)
        else:
            self.abs_base_env = self.legacy_env
            self.abs_coeff_env = self.legacy_env

        # Forward-held voicing state after passing each point (duplicate ticks resolve to last point at that tick)
        self.voiced_after = np.asarray(
            [True if getattr(p, "voiced", None) is None else bool(p.voiced) for p in ordered],
            dtype=bool,
        )

    def evaluate_array(self, ticks: np.ndarray | Sequence[float], reference_pitch: float | None = None) -> tuple[np.ndarray, np.ndarray]:
        arr = np.asarray(ticks, dtype=np.float64)
        if self.empty:
            return np.zeros(arr.shape, dtype=np.float64), np.ones(arr.shape, dtype=bool)
        if reference_pitch is None or not self.has_abs:
            cents = self.legacy_env.values_at(arr)
        else:
            cents = self.abs_base_env.values_at(arr) + float(reference_pitch) * self.abs_coeff_env.values_at(arr)
        v_idx = np.searchsorted(self.ticks_arr, arr, side="right") - 1
        voiced = np.where(v_idx < 0, True, self.voiced_after[np.maximum(0, v_idx)])
        return cents, voiced


def pitch_envelope_state(points: Sequence, tick: float, reference_pitch: float | None = None) -> tuple[float, bool]:
    """Return interpolated pitch cents plus the forward-held user voicing state in O(log P) lookup."""
    if not points:
        return 0.0, True
    ordered = sorted(points, key=_ATTR_TICKS) if len(points) > 1 else list(points)

    def legacy_cents() -> float:
        if tick <= ordered[0].ticks:
            return float(ordered[0].value)
        if tick >= ordered[-1].ticks:
            return float(ordered[-1].value)
        idx = bisect_left(ordered, tick, key=_ATTR_TICKS)
        left = ordered[idx - 1]
        right = ordered[idx]
        if getattr(left, "curve", "linear") == "step":
            return float(right.value if tick >= right.ticks else left.value)
        span = max(1e-9, right.ticks - left.ticks)
        ratio = (tick - left.ticks) / span
        return float(left.value + (right.value - left.value) * ratio)

    if reference_pitch is None or not any(getattr(point, "absolute_pitch", None) is not None for point in ordered):
        cents = legacy_cents()
    else:
        def absolute_value(point) -> float:
            absolute = getattr(point, "absolute_pitch", None)
            if absolute is not None:
                return float(absolute)
            return float(reference_pitch) + float(point.value) / 100.0

        if tick <= ordered[0].ticks:
            absolute = absolute_value(ordered[0])
        elif tick >= ordered[-1].ticks:
            absolute = absolute_value(ordered[-1])
        else:
            idx = bisect_left(ordered, tick, key=_ATTR_TICKS)
            left = ordered[idx - 1]
            right = ordered[idx]
            if getattr(left, "curve", "linear") == "step":
                absolute = absolute_value(right if tick >= right.ticks else left)
            else:
                span = max(1e-9, right.ticks - left.ticks)
                ratio = (tick - left.ticks) / span
                l_abs = absolute_value(left)
                absolute = l_abs + (absolute_value(right) - l_abs) * ratio
        cents = (float(absolute) - float(reference_pitch)) * 100.0

    v_pos = bisect_right(ordered, tick, key=_ATTR_TICKS) - 1
    if v_pos < 0:
        voiced = True
    else:
        raw_v = getattr(ordered[v_pos], "voiced", None)
        voiced = True if raw_v is None else bool(raw_v)
    return cents, voiced


def pitch_curve_for_notes(
    project: Project,
    notes: Sequence[Note],
    frame_ms: float = 10.0,
    pitch_automation: Sequence | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Build target time/F0 curve in seconds/Hz through the piecewise tempo map."""
    if not notes:
        return np.zeros(0), np.zeros(0)
    boundary_ticks = np.empty(len(notes) * 2, dtype=np.float64)
    for idx, note in enumerate(notes):
        boundary_ticks[2 * idx] = note.start_ticks
        boundary_ticks[2 * idx + 1] = note.end_ticks
    boundary_seconds = _ticks_to_seconds_array(project, boundary_ticks)
    end_s = float(np.max(boundary_seconds[1::2]))
    frames = max(1, int(np.ceil(end_s * 1000.0 / frame_ms)) + 1)
    times = np.arange(frames, dtype=np.float64) * frame_ms / 1000.0
    f0 = np.full(frames, np.nan, dtype=np.float64)

    compiled_auto = CompiledPitchEnvelope(pitch_automation) if pitch_automation is not None else None
    frame_ticks = _seconds_to_ticks_array(project, times) if compiled_auto is not None and not compiled_auto.empty else None

    for idx, note in enumerate(notes):
        note_start_ms = float(boundary_seconds[2 * idx]) * 1000.0
        note_end_ms = float(boundary_seconds[2 * idx + 1]) * 1000.0
        duration_ms = max(1e-9, note_end_ms - note_start_ms)
        start = max(0, int(np.floor(note_start_ms / frame_ms)))
        end = min(frames, int(np.ceil(note_end_ms / frame_ms)))
        if end <= start:
            continue
        frame_indices = np.arange(start, end, dtype=np.float64)
        offsets_ms = frame_indices * frame_ms - note_start_ms
        cents = note_expression_cents_array(note, offsets_ms, duration_ms)
        base = midi_to_hz(note.pitch)
        if compiled_auto is not None:
            if compiled_auto.empty:
                f0[start:end] = base * (2.0 ** (cents / 1200.0))
            else:
                auto_cents, voiced = compiled_auto.evaluate_array(frame_ticks[start:end], note.pitch)
                total_cents = cents + auto_cents
                if np.all(voiced):
                    f0[start:end] = base * (2.0 ** (total_cents / 1200.0))
                elif np.any(voiced):
                    sub = f0[start:end]
                    sub[voiced] = base * (2.0 ** (total_cents[voiced] / 1200.0))
        else:
            f0[start:end] = base * (2.0 ** (cents / 1200.0))
    return times, f0
