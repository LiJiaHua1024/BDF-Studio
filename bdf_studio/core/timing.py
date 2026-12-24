from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .models import Note, Project


@dataclass(frozen=True)
class BeatAnchor:
    note_id: str
    vowel_onset_ticks: int
    consonant_preonset_ms: float
    beat_phase_ms: float


def ticks_to_ms(ticks: float, bpm: float, ppq: int) -> float:
    if bpm <= 0 or ppq <= 0:
        raise ValueError("bpm and ppq must be positive")
    return ticks / ppq * (60_000.0 / bpm)


def ms_to_ticks(ms: float, bpm: float, ppq: int) -> float:
    if bpm <= 0 or ppq <= 0:
        raise ValueError("bpm and ppq must be positive")
    return ms * bpm / 60_000.0 * ppq


def beat_phase_ms(ticks: int, ppq: int, bpm: float) -> float:
    beat_ticks = ticks % ppq
    return ticks_to_ms(beat_ticks, bpm, ppq)


def validate_absolute_beat_anchor(notes: Iterable[Note], ppq: int, bpm: float, tolerance_ms: float = 1.0, project: Project | None = None) -> list[BeatAnchor]:
    """Validate that vowel onset stays on the symbolic note onset.

    Consonants may precede the onset by 40-90ms, but they must never move the vowel or
    accumulate duration drift. The note position itself is the absolute musical anchor.
    """
    anchors: list[BeatAnchor] = []
    for note in sorted(notes, key=lambda n: n.start_ticks):
        vowels = [p for p in note.phonemes if p.is_vowel]
        if vowels:
            first_vowel = min(vowels, key=lambda p: p.start_ms)
            if abs(first_vowel.start_ms) > tolerance_ms:
                raise ValueError(
                    f"note {note.id} vowel onset is {first_vowel.start_ms:.2f}ms, not beat-anchored"
                )
            consonants = [p for p in note.phonemes if not p.is_vowel and p.start_ms < 0]
            if consonants:
                preonset = abs(min(p.start_ms for p in consonants))
                if not 35.0 <= preonset <= 95.0:
                    raise ValueError(
                        f"note {note.id} consonant preonset {preonset:.1f}ms outside safe 40-90ms zone"
                    )
            else:
                preonset = 0.0
        else:
            preonset = 0.0
        anchors.append(
            BeatAnchor(
                note_id=note.id,
                vowel_onset_ticks=note.start_ticks,
                consonant_preonset_ms=preonset,
                beat_phase_ms=beat_phase_ms(note.start_ticks, ppq, project.bpm_at(note.start_ticks) if project is not None else bpm),
            )
        )
    return anchors



def stepped_tempo_events(project: Project, resolution_ticks: int = 120) -> list[tuple[int, float]]:
    """Approximate step/linear tempo automation as ordered stepped tempo events.

    MIDI and several host project formats encode tempo as discrete events rather than
    continuous ramp curves. Each stepped interval uses the exact duration-preserving
    effective BPM over [t0, t1) so cumulative timestamps never drift across tempo ramps.
    """
    points = project.normalized_tempo_map()
    events: dict[int, float] = {0: float(points[0].bpm)}
    ppq = float(project.ppq)
    linear_segments: list[tuple[list[int], float]] = []
    for previous, point in zip(points, points[1:], strict=False):
        span = point.ticks - previous.ticks
        if point.curve == "linear" and span > 0:
            step = max(1, min(int(resolution_ticks), span))
            boundaries = list(range(int(previous.ticks), int(point.ticks), step))
            boundaries.append(int(point.ticks))
            linear_segments.append((boundaries, float(point.bpm)))
        else:
            events[int(point.ticks)] = float(point.bpm)
    if linear_segments:
        import numpy as np

        from .expression import _ticks_to_seconds_array

        flat_ticks: list[int] = []
        slices: list[tuple[int, int, list[int], float]] = []
        cursor = 0
        for boundaries, end_bpm in linear_segments:
            next_cursor = cursor + len(boundaries)
            flat_ticks.extend(boundaries)
            slices.append((cursor, next_cursor, boundaries, end_bpm))
            cursor = next_cursor
        all_secs = _ticks_to_seconds_array(project, np.asarray(flat_ticks, dtype=np.float64))
        for s_i, e_i, boundaries, end_bpm in slices:
            seg_secs = all_secs[s_i:e_i]
            for idx in range(len(boundaries) - 1):
                t0 = boundaries[idx]
                t1 = boundaries[idx + 1]
                dt_s = float(seg_secs[idx + 1] - seg_secs[idx])
                if dt_s > 1e-12:
                    bpm_eff = ((t1 - t0) / ppq) * 60.0 / dt_s
                else:
                    bpm_eff = float(project.bpm_at(t0))
                events[t0] = float(bpm_eff)
            events[boundaries[-1]] = end_bpm
    return sorted(events.items())

def quantize_ticks(ticks: float, ppq: int, division: int = 4) -> int:
    if ppq <= 0 or division <= 0:
        raise ValueError("ppq and division must be positive")
    step = max(1, ppq // division)
    return int(round(ticks / step) * step)


def project_duration_seconds(project: Project) -> float:
    return project.ticks_to_seconds(project.duration_ticks())
