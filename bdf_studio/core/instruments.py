"""Open neural-instrument catalog and validation.

These instruments are the Apache-2.0 MIDI-DDSP/URMP capability set. They are not
ACE Studio's proprietary AI instruments and must not be presented as such.
"""
from __future__ import annotations

from bdf_studio.core.midi_clips import control_value_at, visible_midi_notes
from bdf_studio.core.models import MidiNote, Project, Track, TrackType

AI_INSTRUMENTS = {
    "violin": {"program": 40, "category": "Strings"},
    "viola": {"program": 41, "category": "Strings"},
    "cello": {"program": 42, "category": "Strings"},
    "double bass": {"program": 43, "category": "Strings"},
    "flute": {"program": 73, "category": "Woodwinds"},
    "oboe": {"program": 68, "category": "Woodwinds"},
    "clarinet": {"program": 71, "category": "Woodwinds"},
    "saxophone": {"program": 66, "category": "Woodwinds"},
    "bassoon": {"program": 70, "category": "Woodwinds"},
    "trumpet": {"program": 56, "category": "Brass"},
    "horn": {"program": 60, "category": "Brass"},
    "trombone": {"program": 57, "category": "Brass"},
    "tuba": {"program": 58, "category": "Brass"},
}


def validate_instrument_name(name: str) -> str:
    normalized = str(name or "").strip().lower().replace("_", " ").replace("-", " ")
    if normalized not in AI_INSTRUMENTS:
        choices = ", ".join(sorted(AI_INSTRUMENTS))
        raise ValueError(f"unsupported open neural instrument {name!r}; choose one of: {choices}")
    return normalized


def has_overlapping_ai_instrument_notes(project: Project, track: Track) -> bool:
    """Whether visible AI-instrument MIDI events overlap in project time.

    The MIDI-DDSP URMP checkpoint exposed by upstream ``midi_ddsp_synthesize`` is
    monophonic within one instrument part. OpenACE uses this detection to partition
    overlaps into independent voice lanes instead of silently reordering or dropping
    notes. General MIDI tracks remain clip-local and polyphonic.
    """
    events = []
    for clip in sorted(track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
        if clip.disabled:
            continue
        for note in visible_midi_notes(clip):
            start = clip.start_ticks + note.start_ticks
            events.append((start, start + note.duration_ticks))
    events.sort(key=lambda item: (item[0], item[1]))
    active_end = -1
    for start, end in events:
        if start < active_end:
            return True
        active_end = max(active_end, end)
    return False


def ai_instrument_note_lanes(project: Project, track: Track) -> list[list[dict]]:
    """Partition visible note events into deterministic monophonic voice lanes.

    MIDI-DDSP/URMP synthesis is monophonic within one instrument part. OpenACE
    preserves user polyphony honestly by assigning overlapping events to separate
    lanes that can be rendered as independent parts and mixed. Events touching at
    an exact end/start boundary may share a lane; any positive-time overlap cannot.
    """
    events: list[dict] = []
    for clip in sorted(track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
        if clip.disabled:
            continue
        for note_index, note in enumerate(clip.notes):
            local_start = max(0, note.start_ticks)
            local_end = min(int(clip.duration_ticks), note.end_ticks)
            if local_end <= local_start:
                continue
            start = clip.start_ticks + local_start
            end = clip.start_ticks + local_end
            events.append({
                "clip_id": clip.id,
                "note_index": note_index,
                "note_id": note.id,
                "start": start,
                "end": end,
                "pitch": note.pitch,
            })
    events.sort(key=lambda item: (item["start"], item["end"], item["pitch"], item["clip_id"], item["note_index"]))
    lanes: list[list[dict]] = []
    lane_ends: list[int] = []
    for event in events:
        available = [index for index, end in enumerate(lane_ends) if end <= event["start"]]
        if available:
            lane_index = min(available, key=lambda index: (lane_ends[index], index))
            lanes[lane_index].append(event)
            lane_ends[lane_index] = event["end"]
        else:
            lanes.append([event])
            lane_ends.append(event["end"])
    return lanes


def ai_instrument_performance_segments(project: Project, track: Track, continuous_pitch_effects: bool = False) -> dict[tuple[str, int], list[MidiNote]]:
    """Return clip-local performed note segments for the bounded articulation subset.

    MIDI-DDSP accepts only a MIDI performance, not ACE-style neural articulation
    conditioning. OpenACE therefore implements a documented deterministic subset as
    performance transformations: legato connects within a clip, pizzicato shortens
    decay, tremolo re-articulates at 8Hz, mute lowers velocity/shortens slightly,
    and glissando/scoop/arp-fall become bounded chromatic stepped-note
    approximations for portable MIDI. When ``continuous_pitch_effects`` is true,
    glissando/scoop remain single written notes because OpenACE's custom
    MIDI-DDSP driver can apply continuous q_pitch contours; arp-fall remains
    stepped because ACE describes it as a rapid series of notes. Smart/general
    remain the unchanged upstream-neutral performance rather than a fake
    intelligent articulation model. Growl and Split-tones remain absent because
    MIDI-DDSP has no truthful equivalent.
    """
    if track.type != TrackType.AI_INSTRUMENT:
        return {}
    clips = {clip.id: clip for clip in track.midi_clips}
    output: dict[tuple[str, int], list[MidiNote]] = {}

    def local_tick_at_seconds(clip_start_ticks: int, seconds: float) -> int:
        return int(round(project.seconds_to_ticks_float(seconds) - clip_start_ticks))

    def append_stepped_piece(pieces: list[MidiNote], source: MidiNote, pitch: int, start: int, end: int, clip_start_ticks: int, start_seconds: float, end_seconds: float) -> None:
        """Append one monotone stepped-performance piece without overlapping the prior piece."""
        piece_start = max(start, local_tick_at_seconds(clip_start_ticks, start_seconds))
        piece_end = min(end, local_tick_at_seconds(clip_start_ticks, end_seconds))
        if pieces:
            piece_start = max(piece_start, pieces[-1].end_ticks)
        piece_start = min(piece_start, end)
        piece_end = min(piece_end, end)
        if piece_end <= piece_start:
            return
        pitch = max(0, min(127, int(pitch)))
        if pieces and pieces[-1].pitch == pitch and pieces[-1].end_ticks == piece_start:
            pieces[-1].duration_ticks = piece_end - pieces[-1].start_ticks
            return
        pieces.append(source.model_copy(update={
            "start_ticks": piece_start,
            "duration_ticks": piece_end - piece_start,
            "pitch": pitch,
        }))

    def onset_stepped_segments(source: MidiNote, start: int, end: int, clip_start_ticks: int, start_seconds: float, end_seconds: float, step_pitches: list[int], transition_cap_seconds: float) -> list[MidiNote] | None:
        """Build a deterministic chromatic-onset approximation ending on the written pitch."""
        duration_seconds = end_seconds - start_seconds
        transition_seconds = min(transition_cap_seconds, duration_seconds * 0.45)
        if not step_pitches or duration_seconds < 0.12 or transition_seconds < 0.045:
            return None
        pieces: list[MidiNote] = []
        count = len(step_pitches)
        for index, pitch in enumerate(step_pitches):
            piece_start_seconds = start_seconds + transition_seconds * index / count
            piece_end_seconds = start_seconds + transition_seconds * (index + 1) / count
            append_stepped_piece(pieces, source, pitch, start, end, clip_start_ticks, piece_start_seconds, piece_end_seconds)
        append_stepped_piece(pieces, source, source.pitch, start, end, clip_start_ticks, start_seconds + transition_seconds, end_seconds)
        return pieces if len(pieces) > 1 else None

    def tail_stepped_segments(source: MidiNote, start: int, end: int, clip_start_ticks: int, start_seconds: float, end_seconds: float, step_pitches: list[int], tail_cap_seconds: float) -> list[MidiNote] | None:
        """Build a deterministic descending-tail approximation after sustaining the written pitch."""
        duration_seconds = end_seconds - start_seconds
        tail_seconds = min(tail_cap_seconds, duration_seconds * 0.35)
        if not step_pitches or duration_seconds < 0.22 or tail_seconds < 0.075:
            return None
        pieces: list[MidiNote] = []
        tail_start_seconds = end_seconds - tail_seconds
        append_stepped_piece(pieces, source, source.pitch, start, end, clip_start_ticks, start_seconds, tail_start_seconds)
        count = len(step_pitches)
        for index, pitch in enumerate(step_pitches):
            piece_start_seconds = tail_start_seconds + tail_seconds * index / count
            piece_end_seconds = tail_start_seconds + tail_seconds * (index + 1) / count
            append_stepped_piece(pieces, source, pitch, start, end, clip_start_ticks, piece_start_seconds, piece_end_seconds)
        return pieces if len(pieces) > 1 else None

    for lane in ai_instrument_note_lanes(project, track):
        for lane_index, event in enumerate(lane):
            clip = clips[event["clip_id"]]
            source = clip.notes[event["note_index"]]
            start = max(0, source.start_ticks)
            original_end = min(int(clip.duration_ticks), source.end_ticks)
            if original_end <= start:
                continue
            end = original_end
            velocity = source.velocity
            articulation = source.articulation or "smart"
            absolute_start = clip.start_ticks + start
            absolute_end = clip.start_ticks + end
            start_seconds = project.ticks_to_seconds(absolute_start)
            end_seconds = project.ticks_to_seconds(absolute_end)

            stepped_segments: list[MidiNote] | None = None
            if articulation == "legato" and lane_index + 1 < len(lane):
                following = lane[lane_index + 1]
                if following["clip_id"] == clip.id:
                    following_start = max(0, clip.notes[following["note_index"]].start_ticks)
                    end = max(end, min(int(clip.duration_ticks), following_start))
                    absolute_end = clip.start_ticks + end
                    end_seconds = project.ticks_to_seconds(absolute_end)
            elif articulation == "glissando" and lane_index > 0 and not continuous_pitch_effects:
                previous_event = lane[lane_index - 1]
                previous_pitch = clips[previous_event["clip_id"]].notes[previous_event["note_index"]].pitch
                pitch_delta = source.pitch - previous_pitch
                if pitch_delta:
                    direction = 1 if pitch_delta > 0 else -1
                    # ACE does not publish its neural continuous-slide internals. This is
                    # deliberately a bounded chromatic input approximation because the
                    # upstream MIDI-DDSP CLI consumes integer notes and ignores pitchbend.
                    step_pitches = [previous_pitch + direction * step for step in range(abs(pitch_delta))]
                    stepped_segments = onset_stepped_segments(source, start, end, clip.start_ticks, start_seconds, end_seconds, step_pitches, 0.28)
            elif articulation == "scoop" and not continuous_pitch_effects:
                lower = max(0, source.pitch - 2)
                step_pitches = []
                for pitch in range(lower, source.pitch):
                    if pitch not in step_pitches:
                        step_pitches.append(pitch)
                stepped_segments = onset_stepped_segments(source, start, end, clip.start_ticks, start_seconds, end_seconds, step_pitches, 0.18)
            elif articulation == "arp-fall":
                step_pitches = []
                for pitch in range(source.pitch - 1, max(-1, source.pitch - 4), -1):
                    if pitch >= 0 and pitch not in step_pitches:
                        step_pitches.append(pitch)
                stepped_segments = tail_stepped_segments(source, start, end, clip.start_ticks, start_seconds, end_seconds, step_pitches, 0.22)
            elif articulation == "pizzicato":
                duration_seconds = max(0.0, end_seconds - start_seconds)
                if duration_seconds > 0.04:
                    shortened = min(duration_seconds, max(0.04, min(0.22, duration_seconds * 0.38)))
                    end = max(start + 1, local_tick_at_seconds(clip.start_ticks, start_seconds + shortened))
                    absolute_end = clip.start_ticks + end
                    end_seconds = project.ticks_to_seconds(absolute_end)
            elif articulation == "mute":
                duration_seconds = max(0.0, end_seconds - start_seconds)
                if duration_seconds > 0.04:
                    end = max(start + 1, local_tick_at_seconds(clip.start_ticks, start_seconds + duration_seconds * 0.82))
                    absolute_end = clip.start_ticks + end
                    end_seconds = project.ticks_to_seconds(absolute_end)
                velocity = max(18, min(127, int(round(velocity * 0.46))))

            if stepped_segments is not None:
                output[(clip.id, event["note_index"])] = [segment.model_copy(update={"velocity": velocity}) for segment in stepped_segments]
            elif articulation == "tremolo" and end_seconds - start_seconds >= 0.18:
                segments: list[MidiNote] = []
                step_seconds = 0.125
                duty = 0.68
                position = start_seconds
                while position < end_seconds - 0.025:
                    segment_end = min(end_seconds, position + step_seconds)
                    audible_end = min(segment_end, position + step_seconds * duty)
                    segment_start_ticks = max(start, local_tick_at_seconds(clip.start_ticks, position))
                    segment_end_ticks = max(segment_start_ticks + 1, local_tick_at_seconds(clip.start_ticks, audible_end))
                    segment_end_ticks = min(end, segment_end_ticks)
                    if segment_end_ticks > segment_start_ticks:
                        segments.append(source.model_copy(update={
                            "start_ticks": segment_start_ticks,
                            "duration_ticks": segment_end_ticks - segment_start_ticks,
                            "velocity": velocity,
                        }))
                    position = segment_end
                output[(clip.id, event["note_index"])] = segments or [source.model_copy(update={"start_ticks": start, "duration_ticks": end - start, "velocity": velocity})]
            else:
                output[(clip.id, event["note_index"])] = [source.model_copy(update={
                    "start_ticks": start,
                    "duration_ticks": max(1, end - start),
                    "velocity": velocity,
                })]
    return output


def articulation_is_single_continuous_segment(segment: MidiNote, start: int, end: int, pitch: int) -> bool:
    """Whether one render segment still represents the complete visible pitch-effect note."""
    return segment.start_ticks == start and segment.end_ticks == end and segment.pitch == pitch


def ai_instrument_expression_override_parts(project: Project, track: Track, continuous_pitch_effects: bool = False) -> list[dict]:
    """Build lane-ordered neural expression overrides for the custom MIDI-DDSP driver.

    The upstream stock CLI only reads notes. OpenACE therefore passes this JSON sidecar
    to its own driver, which replaces the expression generator's per-note vibrato,
    brightness, volume, or attack conditioning only when the clip has the corresponding explicit lane.
    Absent lanes preserve upstream-generated conditioning; explicit zero is a real
    zero override. When requested, the same sidecar carries bounded continuous
    q_pitch contours for glissando and scoop; arp-fall intentionally remains a
    stepped series of notes. Values are sampled once at each note onset because
    MIDI-DDSP conditioning is scalar per note, not a continuous automation input.
    """
    if track.type != TrackType.AI_INSTRUMENT:
        return []
    clips = {clip.id: clip for clip in track.midi_clips}
    performance = ai_instrument_performance_segments(project, track, continuous_pitch_effects=continuous_pitch_effects)
    parts: list[dict] = []
    for lane_index, lane in enumerate(ai_instrument_note_lanes(project, track)):
        if not lane:
            continue
        notes: list[dict] = []
        for event_index, event in enumerate(lane):
            clip = clips[event["clip_id"]]
            source = clip.notes[event["note_index"]]
            local_onset = max(0, source.start_ticks)
            expression_values = {}
            for expression_key in ("vibrato", "brightness", "volume", "attack"):
                points = (clip.controller_curves or {}).get(expression_key) or []
                if points:
                    expression_values[expression_key] = max(0.0, min(1.0, control_value_at(points, local_onset, expression_key) / 127.0))
            key = (clip.id, event["note_index"])
            continuous_spec = None
            local_start = max(0, source.start_ticks)
            local_end = min(int(clip.duration_ticks), source.end_ticks)
            if continuous_pitch_effects:
                start_seconds = project.ticks_to_seconds(clip.start_ticks + local_start)
                end_seconds = project.ticks_to_seconds(clip.start_ticks + local_end)
                duration_seconds = end_seconds - start_seconds
                articulation = source.articulation or "smart"
                if articulation == "glissando" and event_index > 0:
                    previous_event = lane[event_index - 1]
                    previous_pitch = clips[previous_event["clip_id"]].notes[previous_event["note_index"]].pitch
                    transition_seconds = min(0.28, duration_seconds * 0.45)
                    if source.pitch != previous_pitch and duration_seconds >= 0.12 and transition_seconds >= 0.045:
                        continuous_spec = {
                            "kind": "glissando",
                            "from_pitch": previous_pitch,
                            "to_pitch": source.pitch,
                            "transition_seconds": transition_seconds,
                        }
                elif articulation == "scoop":
                    from_pitch = max(0, source.pitch - 2)
                    transition_seconds = min(0.18, duration_seconds * 0.45)
                    if from_pitch < source.pitch and duration_seconds >= 0.12 and transition_seconds >= 0.045:
                        continuous_spec = {
                            "kind": "scoop",
                            "from_pitch": from_pitch,
                            "to_pitch": source.pitch,
                            "transition_seconds": transition_seconds,
                        }
            for segment in performance.get(key, []):
                absolute_start = clip.start_ticks + segment.start_ticks
                absolute_end = clip.start_ticks + segment.end_ticks
                spec = {
                    "pitch": segment.pitch,
                    "start_seconds": project.ticks_to_seconds(absolute_start),
                    "end_seconds": project.ticks_to_seconds(absolute_end),
                }
                for expression_key, expression_value in expression_values.items():
                    spec[expression_key] = expression_value
                if continuous_spec is not None and articulation_is_single_continuous_segment(segment, local_start, local_end, source.pitch):
                    spec["continuous_pitch"] = continuous_spec
                notes.append(spec)
        notes.sort(key=lambda item: (item["start_seconds"], item["pitch"]))
        parts.append({"part_index": lane_index, "notes": notes})
    return parts


def ai_instrument_vibrato_override_parts(project: Project, track: Track, continuous_pitch_effects: bool = False) -> list[dict]:
    """Backward-compatible wrapper for generalized scalar expression overrides."""
    return ai_instrument_expression_override_parts(project, track, continuous_pitch_effects=continuous_pitch_effects)

def create_ai_instrument_track(project: Project, instrument_name: str, name: str | None = None) -> Track:
    instrument = validate_instrument_name(instrument_name)
    title = str(name or "").strip() or instrument.title()
    track = project.add_track(Track(
        name=title,
        type=TrackType.AI_INSTRUMENT,
        color="#d8a24a",
        voice_id="",
        language="",
        instrument_name=instrument,
        instrument_backend="midi-ddsp",
        midi_program=int(AI_INSTRUMENTS[instrument]["program"]),
    ))
    return track
