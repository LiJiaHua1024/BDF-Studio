"""Explicit score-range slicing for MIDI/Ufdata export.

ACE documents selection export but not its exact boundary semantics. This module
implements OpenACE's documented interpretation: overlapping score content is cut at
the half-open range boundaries and shifted so the range starts at tick zero.
"""
from __future__ import annotations

from bdf_studio.core.expression import envelope_value
from bdf_studio.core.midi_clips import slice_controller_curves
from bdf_studio.core.models import (
    EnvelopePoint,
    Project,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    TrackType,
    VocalAutomation,
    new_id,
)
from bdf_studio.core.timing import stepped_tempo_events


def _slice_envelope(points: list[EnvelopePoint], start: int, end: int) -> list[EnvelopePoint]:
    ordered = sorted(points, key=lambda point: point.ticks)
    if not ordered:
        return []
    boundary_curve = ordered[0].curve
    for point in ordered:
        if point.ticks <= start:
            boundary_curve = point.curve
        else:
            break
    by_tick: dict[int, EnvelopePoint] = {
        0: EnvelopePoint(ticks=0, value=envelope_value(ordered, start, default=0.0), curve=boundary_curve)
    }
    for point in ordered:
        if start < point.ticks < end:
            shifted = point.model_copy(deep=True)
            shifted.ticks = point.ticks - start
            by_tick[shifted.ticks] = shifted
    return [by_tick[tick] for tick in sorted(by_tick)]


def slice_project_score_range(project: Project, start_ticks: int, end_ticks: int, track_ids: list[str] | None = None) -> Project:
    """Return a zero-based score-only project slice for MIDI/Ufdata export.

    The half-open `[start_ticks, end_ticks)` range cuts overlapping vocal notes and
    MIDI clip notes at the boundaries. Disabled MIDI clips and non-score audio/video
    content are omitted. Symbolic lyric/phoneme text travels with a cut vocal note;
    OpenACE does not invent new phoneme timing for the cropped fragment.
    """
    start = int(start_ticks)
    end = int(end_ticks)
    if start < 0 or end <= start:
        raise ValueError("score range requires 0 <= start_ticks < end_ticks")

    selected_track_ids = None if track_ids is None else {str(track_id) for track_id in track_ids if str(track_id)}
    if track_ids is not None and not selected_track_ids:
        raise ValueError("score range track_ids must contain at least one non-empty track id")

    sliced = project.model_copy(deep=True)
    sliced.tracks = []
    for source_track in project.tracks:
        if selected_track_ids is not None and source_track.id not in selected_track_ids:
            continue
        if source_track.type not in {TrackType.VOCAL, TrackType.MIDI, TrackType.AI_INSTRUMENT}:
            continue
        track = source_track.model_copy(deep=True)
        track.clips = []
        track.breaths = []
        track.render_path = None
        track.created_by_job_id = None
        if track.type == TrackType.VOCAL:
            # Export the sounding score, not disabled clip data. Effective clip-local
            # automation is flattened into the sliced track before removing durable
            # shells so exporters cannot omit it or count the same point twice.
            effective_automation = source_track.active_vocal_automation()
            notes = []
            for note in source_track.active_vocal_notes():
                overlap_start = max(start, note.start_ticks)
                overlap_end = min(end, note.end_ticks)
                if overlap_end <= overlap_start:
                    continue
                item = note.model_copy(deep=True)
                item.id = new_id("note")
                item.clip_id = None
                item.start_ticks = overlap_start - start
                item.duration_ticks = overlap_end - overlap_start
                notes.append(item)
            track.notes = notes
            track.vocal_clips = []
            track.automation = VocalAutomation()
            track.automation.pitch_cents = _slice_envelope(effective_automation.pitch_cents, start, end)
            track.midi_clips = []
        else:
            clips = []
            for clip in sorted(source_track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
                if clip.disabled:
                    continue
                overlap_start = max(start, clip.start_ticks)
                overlap_end = min(end, clip.end_ticks)
                if overlap_end <= overlap_start:
                    continue
                local_start = overlap_start - clip.start_ticks
                local_end = overlap_end - clip.start_ticks
                piece = clip.model_copy(deep=True)
                piece.id = new_id("midiclip")
                piece.start_ticks = overlap_start - start
                piece.duration_ticks = overlap_end - overlap_start
                piece.notes = []
                for note in clip.notes:
                    note_start = max(local_start, note.start_ticks)
                    note_end = min(local_end, note.end_ticks)
                    if note_end <= note_start:
                        continue
                    piece.notes.append(note.model_copy(update={
                        "id": new_id("midinote"),
                        "start_ticks": note_start - local_start,
                        "duration_ticks": note_end - note_start,
                    }))
                piece.controller_curves = slice_controller_curves(clip.controller_curves, local_start, local_end)
                piece.fade_in_ticks = 0
                piece.fade_out_ticks = 0
                clips.append(piece)
            track.notes = []
            track.midi_clips = clips
        if track.notes or track.midi_clips:
            sliced.tracks.append(track)

    start_bpm = float(project.bpm_at(start))
    tempo_points = [TempoPoint(ticks=0, bpm=start_bpm, curve="step")]
    for tick, bpm in stepped_tempo_events(project):
        if start < tick < end:
            tempo_points.append(TempoPoint(ticks=tick - start, bpm=float(bpm), curve="step"))
    sliced.bpm = start_bpm
    sliced.tempo_map = tempo_points

    active_signature = project.signature_at_tick(start)
    start_bar = project.bar_at_tick(start)
    sliced.time_signature = TimeSignature(numerator=active_signature.numerator, denominator=active_signature.denominator)
    signature_points: list[TimeSignaturePoint] = []
    for point in project.normalized_signature_map()[1:]:
        absolute = project.ticks_for_bar(point.bar)
        if start < absolute < end:
            signature_points.append(TimeSignaturePoint(
                bar=max(1, point.bar - start_bar),
                numerator=point.numerator,
                denominator=point.denominator,
            ))
    sliced.signature_map = signature_points
    sliced.chord_track.clips = []
    sliced.video_track.clip = None
    sliced.metadata = dict(project.metadata or {})
    sliced.metadata["score_range_export"] = {
        "source_start_ticks": start,
        "source_end_ticks": end,
        "boundary_semantics": "half-open overlapping notes/clips are cut and shifted to zero; exact ACE selection export semantics are undocumented",
        "track_ids": sorted(selected_track_ids) if selected_track_ids is not None else None,
    }
    return sliced
