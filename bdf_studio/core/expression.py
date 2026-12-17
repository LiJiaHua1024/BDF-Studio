from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from operator import attrgetter

import numpy as np

from bdf_studio.core.models import EnvelopePoint, Project, Track

_NEUTRAL = 0.5
_DYNAMIC_RANGE_DB = 12.0
_ATTR_TICKS = attrgetter("ticks")


def _forward_curved_segment_array(
    project: Project,
    ratios: np.ndarray,
    start_ticks: float,
    end_ticks: float,
    start_bpm: float,
    end_bpm: float,
    curve_mid_bpm: float,
) -> np.ndarray:
    """Vectorized exact forward integral of one 64-piece curved tempo segment from ratio 0."""
    pieces = 64
    full_span = end_ticks - start_ticks
    if full_span == 0:
        return np.zeros_like(ratios, dtype=np.float64)
    piece_span = full_span / pieces
    grid = np.arange(pieces + 1, dtype=np.float64) / pieces
    boundary_bpm = np.asarray(
        [project._curve_bpm_at(start_bpm, end_bpm, float(r), curve_mid_bpm) for r in grid],
        dtype=np.float64,
    )
    piece_seconds = np.asarray(
        [
            project._linear_piece_seconds(piece_span, float(boundary_bpm[i]), float(boundary_bpm[i + 1]))
            for i in range(pieces)
        ],
        dtype=np.float64,
    )
    cumulative = np.concatenate(([0.0], np.cumsum(piece_seconds)))
    clamped = np.clip(np.asarray(ratios, dtype=np.float64), 0.0, 1.0)
    scaled = clamped * pieces
    piece_idx = np.clip(np.floor(scaled).astype(np.int64), 0, pieces - 1)
    # Exact endpoint ratio == 1.0 evaluates to total cumulative duration without overrun
    at_end = clamped >= 1.0
    local_end = scaled - piece_idx
    b_start = boundary_bpm[piece_idx]
    b_end = boundary_bpm[piece_idx + 1]
    p_end_bpm = b_start + (b_end - b_start) * local_end
    sub_span = piece_span * local_end

    partial = np.zeros_like(clamped, dtype=np.float64)
    non_zero = (sub_span > 0.0) & (~at_end)
    if np.any(non_zero):
        bs_nz = b_start[non_zero]
        pe_nz = p_end_bpm[non_zero]
        sp_nz = sub_span[non_zero]
        const_m = np.abs(pe_nz - bs_nz) < 1e-9
        sub_out = np.empty_like(sp_nz)
        if np.any(const_m):
            sub_out[const_m] = sp_nz[const_m] / project.ppq * 60.0 / bs_nz[const_m]
        var_m = ~const_m
        if np.any(var_m):
            sub_out[var_m] = (
                (60.0 / project.ppq)
                * sp_nz[var_m]
                / (pe_nz[var_m] - bs_nz[var_m])
                * np.log(pe_nz[var_m] / bs_nz[var_m])
            )
        partial[non_zero] = sub_out

    out = cumulative[piece_idx] + partial
    if np.any(at_end):
        out[at_end] = cumulative[-1]
    out[clamped <= 0.0] = 0.0
    return out


def _ticks_to_seconds_array(project: Project, ticks: np.ndarray | Sequence[float]) -> np.ndarray:
    """Vectorized exact counterpart of Project.ticks_to_seconds across arbitrary tempo maps."""
    points = project.normalized_tempo_map()
    samples = np.asarray(ticks, dtype=np.float64)
    first = points[0]
    inv_ppq_60 = 60.0 / float(project.ppq)
    if len(points) == 1:
        return (samples - first.ticks) * (inv_ppq_60 / first.bpm)

    out = np.empty(samples.shape, dtype=np.float64)
    before = samples <= first.ticks
    if np.any(before):
        out[before] = (samples[before] - first.ticks) * (inv_ppq_60 / first.bpm)
    if np.all(before):
        return out

    segments: list[tuple[float, float, float, float, float, bool, float | None]] = []
    elapsed = 0.0
    previous = first
    for point in points[1:]:
        seg_s = project._segment_seconds(
            previous.ticks,
            point.ticks,
            previous.bpm,
            point.bpm,
            point.curve == "linear",
            point.curve_mid_bpm,
        )
        segments.append(
            (
                float(previous.ticks),
                float(point.ticks),
                elapsed,
                float(previous.bpm),
                float(point.bpm),
                point.curve == "linear",
                point.curve_mid_bpm,
            )
        )
        elapsed += seg_s
        previous = point

    end_ticks = np.asarray([seg[1] for seg in segments], dtype=np.float64)
    rem_mask = ~before
    rem_samples = samples[rem_mask]
    rem_out = np.empty(rem_samples.shape, dtype=np.float64)
    # Project.ticks_to_seconds uses `if ticks <= point.ticks:` -> searchsorted(..., side="left")
    idxs = np.searchsorted(end_ticks, rem_samples, side="left")

    for row, (s_tick, e_tick, base_s, s_bpm, e_bpm, is_lin, mid_bpm) in enumerate(segments):
        m = idxs == row
        if not np.any(m):
            continue
        local_t = rem_samples[m] - s_tick
        span = e_tick - s_tick
        if not is_lin or span <= 0.0:
            rem_out[m] = base_s + local_t * (inv_ppq_60 / s_bpm)
        elif mid_bpm is not None:
            ratios = local_t / max(1e-9, span)
            rem_out[m] = base_s + _forward_curved_segment_array(
                project, ratios, s_tick, e_tick, s_bpm, e_bpm, mid_bpm
            )
        else:
            ratios = local_t / max(1e-9, span)
            p_end_bpm = s_bpm + (e_bpm - s_bpm) * ratios
            tick_span = span * ratios
            seg_res = np.zeros_like(local_t)
            nz = tick_span != 0.0
            if np.any(nz):
                ts_nz = tick_span[nz]
                pe_nz = p_end_bpm[nz]
                diff = pe_nz - s_bpm
                const_m = np.abs(diff) < 1e-9
                sub = np.empty_like(ts_nz)
                if np.any(const_m):
                    sub[const_m] = ts_nz[const_m] * (inv_ppq_60 / s_bpm)
                var_m = ~const_m
                if np.any(var_m):
                    sub[var_m] = inv_ppq_60 * ts_nz[var_m] / diff[var_m] * np.log(pe_nz[var_m] / s_bpm)
                seg_res[nz] = sub
            rem_out[m] = base_s + seg_res

    tail_m = idxs >= len(segments)
    if np.any(tail_m):
        rem_out[tail_m] = elapsed + (rem_samples[tail_m] - previous.ticks) * (inv_ppq_60 / previous.bpm)

    out[rem_mask] = rem_out
    return out


def _invert_curved_segment_array(
    project: Project,
    seconds: np.ndarray,
    start_ticks: float,
    end_ticks: float,
    start_bpm: float,
    end_bpm: float,
    curve_mid_bpm: float,
) -> np.ndarray:
    """Vectorized inverse of one 64-piece curved tempo segment."""
    pieces = 64
    full_span = end_ticks - start_ticks
    piece_span = full_span / pieces
    ratios = np.arange(pieces + 1, dtype=np.float64) / pieces
    boundary_bpm = np.asarray(
        [project._curve_bpm_at(start_bpm, end_bpm, float(ratio), curve_mid_bpm) for ratio in ratios],
        dtype=np.float64,
    )
    piece_seconds = np.asarray(
        [
            project._linear_piece_seconds(piece_span, float(boundary_bpm[index]), float(boundary_bpm[index + 1]))
            for index in range(pieces)
        ],
        dtype=np.float64,
    )
    cumulative = np.concatenate(([0.0], np.cumsum(piece_seconds)))
    piece_indexes = np.clip(np.searchsorted(cumulative[1:], seconds, side="left"), 0, pieces - 1)
    elapsed = cumulative[piece_indexes]
    piece_start_bpm = boundary_bpm[piece_indexes]
    piece_end_bpm = boundary_bpm[piece_indexes + 1]
    remaining = seconds - elapsed
    offsets = np.empty_like(seconds)
    constant = np.abs(piece_end_bpm - piece_start_bpm) < 1e-9
    if np.any(constant):
        offsets[constant] = remaining[constant] * piece_start_bpm[constant] / 60.0 * project.ppq
    varying = ~constant
    if np.any(varying):
        local_bpm = piece_start_bpm[varying] * np.exp(
            remaining[varying] * project.ppq / 60.0 * (piece_end_bpm[varying] - piece_start_bpm[varying]) / piece_span
        )
        offsets[varying] = piece_span * (local_bpm - piece_start_bpm[varying]) / (piece_end_bpm[varying] - piece_start_bpm[varying])
    return start_ticks + full_span * piece_indexes / pieces + offsets


def _seconds_to_ticks_array(project: Project, seconds: np.ndarray | Sequence[float]) -> np.ndarray:
    """Vectorized exact inverse of Project.ticks_to_seconds for automation DSP."""
    points = project.normalized_tempo_map()
    samples = np.asarray(seconds, dtype=np.float64)
    first = points[0]
    first_rate = first.bpm / 60.0 * project.ppq
    if len(points) == 1:
        return first.ticks + samples * first_rate

    result = first.ticks + samples * first_rate

    segments = []
    elapsed = 0.0
    previous = first
    for point in points[1:]:
        segment_seconds = project._segment_seconds(
            previous.ticks,
            point.ticks,
            previous.bpm,
            point.bpm,
            point.curve == "linear",
            point.curve_mid_bpm,
        )
        segments.append((elapsed, elapsed + segment_seconds, previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve == "linear", point.curve_mid_bpm))
        elapsed += segment_seconds
        previous = point
    segments.append((elapsed, np.inf, previous.ticks, previous.ticks, previous.bpm, previous.bpm, False, None))

    end_seconds = np.asarray([segment[1] for segment in segments], dtype=np.float64)
    # Match Project.seconds_to_ticks_float (`if seconds <= elapsed + segment_seconds:`):
    # side="left" selects the earliest segment whose end_second >= sample.
    indexes = np.searchsorted(end_seconds, samples, side="left")
    for row, segment in enumerate(segments):
        start_second, _, start_ticks, end_ticks, start_bpm, end_bpm, linear, curve_mid_bpm = segment
        mask = (indexes == row) & (samples > 0.0)
        if not np.any(mask):
            continue
        local_seconds = samples[mask] - start_second
        if linear and curve_mid_bpm is not None:
            result[mask] = _invert_curved_segment_array(
                project,
                local_seconds,
                start_ticks,
                end_ticks,
                start_bpm,
                end_bpm,
                curve_mid_bpm,
            )
        elif linear and abs(end_bpm - start_bpm) > 1e-9:
            span = end_ticks - start_ticks
            bpm = start_bpm * np.exp(local_seconds * project.ppq / 60.0 * (end_bpm - start_bpm) / span)
            result[mask] = start_ticks + span * (bpm - start_bpm) / (end_bpm - start_bpm)
        else:
            result[mask] = start_ticks + local_seconds * start_bpm / 60.0 * project.ppq
    return result


class CompiledEnvelope:
    """Pre-sorted, vectorized automation envelope evaluator with O(log P) / C-level np.interp lookup."""

    __slots__ = (
        "default",
        "empty",
        "first_tick",
        "first_val",
        "last_tick",
        "last_val",
        "pure_linear",
        "single",
        "step_arr",
        "step_list",
        "tick_list",
        "ticks_arr",
        "val_list",
        "values_arr",
    )

    def __init__(
        self,
        tick_list: list[float],
        val_list: list[float],
        step_list: list[bool],
        default: float = _NEUTRAL,
    ) -> None:
        self.default = float(default)
        n = len(tick_list)
        self.empty = n == 0
        self.single = n == 1
        self.tick_list = tick_list
        self.val_list = val_list
        self.step_list = step_list
        if n == 0:
            self.first_tick = 0.0
            self.last_tick = 0.0
            self.first_val = self.default
            self.last_val = self.default
            self.ticks_arr = np.empty(0, dtype=np.float64)
            self.values_arr = np.empty(0, dtype=np.float64)
            self.step_arr = np.empty(0, dtype=bool)
            self.pure_linear = True
            return
        self.first_tick = tick_list[0]
        self.last_tick = tick_list[-1]
        self.first_val = val_list[0]
        self.last_val = val_list[-1]
        self.ticks_arr = np.asarray(tick_list, dtype=np.float64)
        self.values_arr = np.asarray(val_list, dtype=np.float64)
        self.step_arr = np.asarray(step_list, dtype=bool)
        has_step = any(step_list[:-1]) if n > 1 else False
        has_dup = bool(n > 1 and np.any(np.diff(self.ticks_arr) <= 0.0))
        self.pure_linear = (not has_step) and (not has_dup)

    @classmethod
    def from_points(cls, points: Sequence[EnvelopePoint] | None, default: float = _NEUTRAL) -> CompiledEnvelope:
        if not points:
            return cls([], [], [], default=default)
        ordered = sorted(points, key=_ATTR_TICKS) if len(points) > 1 else list(points)
        tick_list = [float(p.ticks) for p in ordered]
        val_list = [float(p.value) for p in ordered]
        step_list = [getattr(p, "curve", "linear") == "step" for p in ordered]
        return cls(tick_list, val_list, step_list, default=default)

    def value_at(self, ticks: float) -> float:
        if self.empty:
            return self.default
        t = float(ticks)
        if t <= self.first_tick:
            return self.first_val
        if t >= self.last_tick:
            return self.last_val
        idx = bisect_left(self.tick_list, t)
        left_i = idx - 1
        r_tick = self.tick_list[idx]
        if self.step_list[left_i]:
            return self.val_list[idx] if t >= r_tick else self.val_list[left_i]
        l_tick = self.tick_list[left_i]
        span = r_tick - l_tick
        if span < 1e-9:
            span = 1e-9
        l_val = self.val_list[left_i]
        return l_val + (self.val_list[idx] - l_val) * ((t - l_tick) / span)

    def values_at(self, ticks: np.ndarray | Sequence[float]) -> np.ndarray:
        arr = np.asarray(ticks, dtype=np.float64)
        if self.empty:
            return np.full(arr.shape, self.default, dtype=np.float64)
        if self.single:
            return np.full(arr.shape, self.first_val, dtype=np.float64)
        if self.pure_linear:
            return np.interp(arr, self.ticks_arr, self.values_arr, left=self.first_val, right=self.last_val)

        out = np.empty(arr.shape, dtype=np.float64)
        low = arr <= self.first_tick
        high = arr >= self.last_tick
        if np.any(low):
            out[low] = self.first_val
        if np.any(high):
            out[high] = self.last_val
        mid = ~(low | high)
        if np.any(mid):
            m_t = arr[mid]
            r_idx = np.searchsorted(self.ticks_arr, m_t, side="left")
            l_idx = r_idx - 1
            l_t = self.ticks_arr[l_idx]
            r_t = self.ticks_arr[r_idx]
            l_v = self.values_arr[l_idx]
            r_v = self.values_arr[r_idx]
            span = np.maximum(1e-9, r_t - l_t)
            lin_v = l_v + (r_v - l_v) * ((m_t - l_t) / span)
            step_m = self.step_arr[l_idx]
            if np.any(step_m):
                step_v = np.where(m_t >= r_t, r_v, l_v)
                out[mid] = np.where(step_m, step_v, lin_v)
            else:
                out[mid] = lin_v
        return out


def envelope_values_array(
    points: Sequence[EnvelopePoint] | None,
    ticks: np.ndarray | Sequence[float],
    default: float = _NEUTRAL,
) -> np.ndarray:
    """Vectorized batch evaluation of an automation envelope across an array of ticks."""
    return CompiledEnvelope.from_points(points, default=default).values_at(ticks)


def envelope_value(points: list[EnvelopePoint], ticks: float, default: float = _NEUTRAL) -> float:
    """Linearly (or step) interpolate a project-time automation envelope in O(log P) lookup."""
    n = len(points)
    if n == 0:
        return default
    if n == 1:
        return float(points[0].value)
    if n == 2:
        p0, p1 = points[0], points[1]
        if p0.ticks > p1.ticks:
            p0, p1 = p1, p0
        if ticks <= p0.ticks:
            return float(p0.value)
        if ticks >= p1.ticks:
            return float(p1.value)
        if p0.curve == "step":
            return float(p1.value if ticks >= p1.ticks else p0.value)
        span = max(1e-9, p1.ticks - p0.ticks)
        return float(p0.value + (p1.value - p0.value) * ((ticks - p0.ticks) / span))

    ordered = sorted(points, key=_ATTR_TICKS)
    if ticks <= ordered[0].ticks:
        return float(ordered[0].value)
    if ticks >= ordered[-1].ticks:
        return float(ordered[-1].value)
    idx = bisect_left(ordered, ticks, key=_ATTR_TICKS)
    left = ordered[idx - 1]
    right = ordered[idx]
    if left.curve == "step":
        return float(right.value if ticks >= right.ticks else left.value)
    span = max(1e-9, right.ticks - left.ticks)
    ratio = (ticks - left.ticks) / span
    return float(left.value + (right.value - left.value) * ratio)


_VELOCITY_NEUTRAL = 90


def velocity_gain_db(velocity: int) -> float:
    """Map OpenACE note velocity to explicit post-render loudness gain."""
    value = max(1, min(127, int(velocity)))
    if value >= _VELOCITY_NEUTRAL:
        return (value - _VELOCITY_NEUTRAL) / 37.0 * 6.0
    return (value - _VELOCITY_NEUTRAL) / 89.0 * 18.0


def apply_note_velocity(audio: np.ndarray, sample_rate: int, project: Project, track: Track) -> tuple[np.ndarray, bool]:
    """Apply per-note velocity as click-safe post-render gain.

    SoulX-Singer's score interface does not consume velocity as neural articulation
    conditioning. OpenACE therefore treats the velocity lane honestly as a per-note
    loudness-performance control: the existing default value 90 is transparent,
    higher values reach +6 dB at 127, and lower values reach -18 dB at 1. Gains are
    placed by exact tempo-aware note boundaries and smoothed over approximately 4 ms
    so step changes do not create sample discontinuities.
    """
    notes = sorted(track.notes, key=lambda note: (note.start_ticks, note.pitch))
    if not notes or not len(audio):
        return audio, False
    gain_db = [velocity_gain_db(note.velocity) for note in notes]
    if all(abs(value) < 0.01 for value in gain_db):
        return audio, False
    if audio.ndim == 1:
        audio = audio[:, None]
    envelope = np.ones(len(audio), dtype=np.float32)
    boundary_ticks = np.empty(len(notes) * 2, dtype=np.float64)
    for idx, note in enumerate(notes):
        boundary_ticks[2 * idx] = note.start_ticks
        boundary_ticks[2 * idx + 1] = note.start_ticks + note.duration_ticks
    boundary_seconds = _ticks_to_seconds_array(project, boundary_ticks)
    boundary_samples = np.clip(np.rint(boundary_seconds * sample_rate).astype(np.int64), 0, len(audio))
    for idx, db in enumerate(gain_db):
        start = int(boundary_samples[2 * idx])
        end = max(start, int(boundary_samples[2 * idx + 1]))
        if end > start:
            envelope[start:end] = float(10.0 ** (db / 20.0))
    smooth_width = max(3, int(round(sample_rate * 0.004)) | 1)
    kernel = np.ones(smooth_width, dtype=np.float32) / float(smooth_width)
    envelope = np.convolve(envelope, kernel, mode="same").astype(np.float32)
    processed = np.array(audio, dtype=np.float32, copy=True)
    processed *= envelope[:, None]
    peak = float(np.max(np.abs(processed))) if processed.size else 0.0
    if peak > 0.98:
        processed *= 0.98 / peak
    return processed, True


def apply_dynamic_envelope(audio: np.ndarray, sample_rate: int, project: Project, track: Track) -> tuple[np.ndarray, bool]:
    """Apply the Dynamic lane as honest post-render gain automation."""
    points = list(track.automation.dynamic)
    if not points or not len(audio):
        return audio, False
    if audio.ndim == 1:
        audio = audio[:, None]
    ordered = sorted(points, key=_ATTR_TICKS)
    point_ticks = np.asarray([point.ticks for point in ordered], dtype=np.float64)
    point_values = np.clip(np.asarray([point.value for point in ordered], dtype=np.float64), 0.0, 1.0)
    processed = np.array(audio, dtype=np.float32, copy=True)
    peak = 0.0
    chunk_size = 262144
    for start in range(0, len(audio), chunk_size):
        end = min(len(audio), start + chunk_size)
        sample_seconds = (start + np.arange(end - start, dtype=np.float64)) / sample_rate
        sample_ticks = _seconds_to_ticks_array(project, sample_seconds)
        values = np.interp(sample_ticks, point_ticks, point_values, left=point_values[0], right=point_values[-1])
        gains = 10.0 ** (((values - _NEUTRAL) * _DYNAMIC_RANGE_DB) / 20.0)
        processed[start:end] *= gains[:, None].astype(np.float32)
        if end:
            peak = max(peak, float(np.max(np.abs(processed[start:end]))))
    if peak > 0.98:
        processed *= 0.98 / peak
    return processed, True


def apply_air_envelope(audio: np.ndarray, sample_rate: int, project: Project, track: Track) -> tuple[np.ndarray, bool]:
    """Apply Air as time-varying high-frequency emphasis derived from the rendered vocal."""
    points = list(track.automation.air)
    if not points or not len(audio):
        return audio, False
    from scipy import signal

    if audio.ndim == 1:
        audio = audio[:, None]
    mono_reference = np.mean(audio, axis=1)
    sos = signal.butter(2, min(3000.0, sample_rate * 0.45), btype="lowpass", fs=sample_rate, output="sos")
    low = signal.sosfiltfilt(sos, mono_reference)
    residue = (mono_reference - low)[:, None]
    ordered = sorted(points, key=_ATTR_TICKS)
    point_ticks = np.asarray([point.ticks for point in ordered], dtype=np.float64)
    point_values = np.clip(np.asarray([point.value for point in ordered], dtype=np.float64), 0.0, 1.0)
    processed = np.array(audio, dtype=np.float32, copy=True)
    chunk_size = 262144
    for start in range(0, len(processed), chunk_size):
        end = min(len(processed), start + chunk_size)
        sample_seconds = (start + np.arange(end - start, dtype=np.float64)) / sample_rate
        sample_ticks = _seconds_to_ticks_array(project, sample_seconds)
        values = np.interp(sample_ticks, point_ticks, point_values, left=point_values[0], right=point_values[-1])
        bipolar = (values - _NEUTRAL) * 2.0
        amounts = np.where(bipolar >= 0.0, bipolar * 1.8, bipolar * 0.8)
        processed[start:end] += residue[start:end] * amounts[:, None].astype(np.float32)
    peak = float(np.max(np.abs(processed))) if processed.size else 0.0
    if peak > 0.98:
        processed *= 0.98 / peak
    return processed, True


def apply_energy_envelope(audio: np.ndarray, sample_rate: int, project: Project, track: Track) -> tuple[np.ndarray, bool]:
    """Apply Energy as time-varying harmonic-density DSP."""
    points = list(track.automation.energy)
    if not points or not len(audio):
        return audio, False
    from scipy import signal

    if audio.ndim == 1:
        audio = audio[:, None]
    source = np.asarray(audio, dtype=np.float32)
    drive = 2.4
    excited = np.tanh(source * drive) / np.tanh(drive)
    harmonic = excited - source
    cutoff = min(5200.0, sample_rate * 0.38)
    sos = signal.butter(2, cutoff, btype="lowpass", fs=sample_rate, output="sos")
    softened = signal.sosfiltfilt(sos, source, axis=0)
    ordered = sorted(points, key=_ATTR_TICKS)
    point_ticks = np.asarray([point.ticks for point in ordered], dtype=np.float64)
    point_values = np.clip(np.asarray([point.value for point in ordered], dtype=np.float64), 0.0, 1.0)
    processed = np.array(source, dtype=np.float32, copy=True)
    chunk_size = 262144
    for start in range(0, len(processed), chunk_size):
        end = min(len(processed), start + chunk_size)
        sample_seconds = (start + np.arange(end - start, dtype=np.float64)) / sample_rate
        sample_ticks = _seconds_to_ticks_array(project, sample_seconds)
        values = np.interp(sample_ticks, point_ticks, point_values, left=point_values[0], right=point_values[-1])
        bipolar = (values - _NEUTRAL) * 2.0
        positive = np.clip(bipolar, 0.0, 1.0)[:, None].astype(np.float32)
        negative = np.clip(-bipolar, 0.0, 1.0)[:, None].astype(np.float32)
        softened_mix = source[start:end] * (1.0 - negative * 0.55) + softened[start:end] * negative * 0.55
        processed[start:end] = softened_mix + harmonic[start:end] * positive * 1.4
    peak = float(np.max(np.abs(processed))) if processed.size else 0.0
    if peak > 0.98:
        processed *= 0.98 / peak
    return processed, True


def apply_tension_envelope(audio: np.ndarray, sample_rate: int, project: Project, track: Track) -> tuple[np.ndarray, bool]:
    """Apply Tension as time-varying vocal presence-band DSP."""
    points = list(track.automation.tension)
    if not points or not len(audio):
        return audio, False
    from scipy import signal

    if audio.ndim == 1:
        audio = audio[:, None]
    source = np.asarray(audio, dtype=np.float32)
    low_cut = min(900.0, sample_rate * 0.12)
    high_cut = min(5500.0, sample_rate * 0.42)
    low_sos = signal.butter(2, low_cut, btype="lowpass", fs=sample_rate, output="sos")
    high_sos = signal.butter(2, high_cut, btype="lowpass", fs=sample_rate, output="sos")
    low = signal.sosfiltfilt(low_sos, source, axis=0)
    high = signal.sosfiltfilt(high_sos, source, axis=0)
    presence = high - low
    ordered = sorted(points, key=_ATTR_TICKS)
    point_ticks = np.asarray([point.ticks for point in ordered], dtype=np.float64)
    point_values = np.clip(np.asarray([point.value for point in ordered], dtype=np.float64), 0.0, 1.0)
    processed = np.array(source, dtype=np.float32, copy=True)
    chunk_size = 262144
    for start in range(0, len(processed), chunk_size):
        end = min(len(processed), start + chunk_size)
        sample_seconds = (start + np.arange(end - start, dtype=np.float64)) / sample_rate
        sample_ticks = _seconds_to_ticks_array(project, sample_seconds)
        values = np.interp(sample_ticks, point_ticks, point_values, left=point_values[0], right=point_values[-1])
        bipolar = (values - _NEUTRAL) * 2.0
        amounts = (bipolar * 0.75)[:, None].astype(np.float32)
        processed[start:end] += presence[start:end] * amounts
    peak = float(np.max(np.abs(processed))) if processed.size else 0.0
    if peak > 0.98:
        processed *= 0.98 / peak
    return processed, True


def apply_falsetto_envelope(audio: np.ndarray, sample_rate: int, project: Project, track: Track) -> tuple[np.ndarray, bool]:
    """Apply Falsetto as spectral-tilt DSP without changing the note pitch."""
    points = list(track.automation.falsetto)
    if not points or not len(audio):
        return audio, False
    from scipy import signal

    if audio.ndim == 1:
        audio = audio[:, None]
    source = np.asarray(audio, dtype=np.float32)
    chest_cut = min(650.0, sample_rate * 0.12)
    upper_cut = min(2200.0, sample_rate * 0.35)
    chest_sos = signal.butter(2, chest_cut, btype="lowpass", fs=sample_rate, output="sos")
    upper_sos = signal.butter(2, upper_cut, btype="lowpass", fs=sample_rate, output="sos")
    chest = signal.sosfiltfilt(chest_sos, source, axis=0)
    lowpassed_upper = signal.sosfiltfilt(upper_sos, source, axis=0)
    upper = source - lowpassed_upper
    ordered = sorted(points, key=_ATTR_TICKS)
    point_ticks = np.asarray([point.ticks for point in ordered], dtype=np.float64)
    point_values = np.clip(np.asarray([point.value for point in ordered], dtype=np.float64), 0.0, 1.0)
    processed = np.array(source, dtype=np.float32, copy=True)
    chunk_size = 262144
    for start in range(0, len(processed), chunk_size):
        end = min(len(processed), start + chunk_size)
        sample_seconds = (start + np.arange(end - start, dtype=np.float64)) / sample_rate
        sample_ticks = _seconds_to_ticks_array(project, sample_seconds)
        values = np.interp(sample_ticks, point_ticks, point_values, left=point_values[0], right=point_values[-1])
        bipolar = (values - _NEUTRAL) * 2.0
        positive = np.clip(bipolar, 0.0, 1.0)[:, None].astype(np.float32)
        negative = np.clip(-bipolar, 0.0, 1.0)[:, None].astype(np.float32)
        processed[start:end] = (
            source[start:end]
            - chest[start:end] * positive * 0.28
            + upper[start:end] * positive * 0.45
            + chest[start:end] * negative * 0.25
            - upper[start:end] * negative * 0.25
        )
    peak = float(np.max(np.abs(processed))) if processed.size else 0.0
    if peak > 0.98:
        processed *= 0.98 / peak
    return processed, True
