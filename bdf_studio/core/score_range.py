"""Explicit score-range slicing for MIDI/Ufdata export.

ACE documents selection export but not its exact boundary semantics. This module
implements BDF Studio's documented interpretation: overlapping score content is cut at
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


def _envelope_boundary_point(ordered: list[EnvelopePoint], tick: int) -> EnvelopePoint:
    exact = [point for point in ordered if int(point.ticks) == tick]
    if exact:
        return exact[-1].model_copy(deep=True)
    value = envelope_value(ordered, tick, default=0.0)
    first = ordered[0]
    last = ordered[-1]
    curve = "linear"
    voiced = None
    absolute_pitch = None
    if tick < int(first.ticks):
        curve = "step"
        absolute_pitch = first.absolute_pitch
    elif tick > int(last.ticks):
        curve = last.curve
        voiced = last.voiced
        absolute_pitch = last.absolute_pitch
    else:
        for left, right in zip(ordered, ordered[1:], strict=False):
            if int(left.ticks) < tick < int(right.ticks):
                curve = left.curve
                voiced = left.voiced
                if left.curve == "step":
                    absolute_pitch = left.absolute_pitch
                elif left.absolute_pitch is not None and right.absolute_pitch is not None:
                    span = max(1e-9, int(right.ticks) - int(left.ticks))
                    ratio = (tick - int(left.ticks)) / span
                    absolute_pitch = float(left.absolute_pitch) + (float(right.absolute_pitch) - float(left.absolute_pitch)) * ratio
                break
    return EnvelopePoint(ticks=tick, value=value, curve=curve, voiced=voiced, absolute_pitch=absolute_pitch)


def _slice_envelope(points: list[EnvelopePoint], start: int, end: int) -> list[EnvelopePoint]:
    ordered = sorted(points, key=lambda point: point.ticks)
    if not ordered:
        return []
    start_anchor = _envelope_boundary_point(ordered, start)
    start_anchor.ticks = 0
    by_tick: dict[int, EnvelopePoint] = {0: start_anchor}
    for point in ordered:
        if start < point.ticks < end:
            shifted = point.model_copy(deep=True)
            shifted.ticks = point.ticks - start
            by_tick[shifted.ticks] = shifted
    if int(ordered[-1].ticks) >= end:
        end_anchor = _envelope_boundary_point(ordered, end)
        end_anchor.ticks = end - start
        by_tick[end_anchor.ticks] = end_anchor
    return [by_tick[tick] for tick in sorted(by_tick)]


def slice_project_score_range(project: Project, start_ticks: int, end_ticks: int, track_ids: list[str] | None = None) -> Project:
    """Return a zero-based score-only project slice for MIDI/Ufdata export.

    The half-open `[start_ticks, end_ticks)` range cuts overlapping vocal notes and
    MIDI clip notes at the boundaries. Disabled MIDI clips and non-score audio/video
    content are omitted. Symbolic lyric/phoneme text travels with a cut vocal note;
    BDF Studio does not invent new phoneme timing for the cropped fragment.
    """
    start = int(start_ticks)
    end = int(end_ticks)
    if start < 0 or end <= start:
        raise ValueError("score range requires 0 <= start_ticks < end_ticks")

    selected_track_ids = None if track_ids is None else {str(track_id) for track_id in track_ids if str(track_id)}
    if track_ids is not None and not selected_track_ids:
        raise ValueError("score range track_ids must contain at least one non-empty track id")
    if selected_track_ids is not None:
        existing_track_ids = {track.id for track in project.tracks}
        missing_track_ids = sorted(selected_track_ids - existing_track_ids)
        if missing_track_ids:
            raise ValueError(f"unknown score export track ids: {', '.join(missing_track_ids)}")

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
            track.automation = VocalAutomation(
                pitch_cents=_slice_envelope(effective_automation.pitch_cents, start, end),
                dynamic=_slice_envelope(effective_automation.dynamic, start, end),
                air=_slice_envelope(effective_automation.air, start, end),
                falsetto=_slice_envelope(effective_automation.falsetto, start, end),
                tension=_slice_envelope(effective_automation.tension, start, end),
                energy=_slice_envelope(effective_automation.energy, start, end),
                gender=_slice_envelope(effective_automation.gender, start, end),
                volume=_slice_envelope(effective_automation.volume, start, end),
                pan=_slice_envelope(effective_automation.pan, start, end),
            )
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
    sliced.time_signature = TimeSignature(numerator=active_signature.numerator, denominator=active_signature.denominator)
    signature_points: list[TimeSignaturePoint] = []
    current_bar = 0
    current_tick = 0
    current_bar_ticks = Project._signature_bar_ticks(
        sliced.ppq,
        TimeSignaturePoint.model_construct(bar=0, numerator=active_signature.numerator, denominator=active_signature.denominator),
    )
    for point in project.normalized_signature_map()[1:]:
        absolute = project.ticks_for_bar(point.bar)
        if start < absolute < end:
            shifted = absolute - start
            min_bar = (signature_points[-1].bar + 1) if signature_points else 1
            offset_bars = max(0, int(round((shifted - current_tick) / max(1, current_bar_ticks))))
            mapped_bar = max(min_bar, current_bar + offset_bars)
            mapped = TimeSignaturePoint(
                bar=mapped_bar,
                numerator=point.numerator,
                denominator=point.denominator,
            )
            signature_points.append(mapped)
            current_tick += (mapped_bar - current_bar) * current_bar_ticks
            current_bar = mapped_bar
            current_bar_ticks = Project._signature_bar_ticks(sliced.ppq, mapped)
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
