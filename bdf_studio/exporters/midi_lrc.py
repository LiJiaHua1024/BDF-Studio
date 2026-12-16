from __future__ import annotations

from pathlib import Path

import mido
from mido.midifiles.meta import meta_charset

from bdf_studio.core.expression import envelope_value
from bdf_studio.core.instruments import ai_instrument_performance_segments
from bdf_studio.core.midi_clips import visible_midi_notes
from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.pitch import note_expression_cents
from bdf_studio.core.timing import stepped_tempo_events


def _bend_value(cents: float, range_cents: float = 600.0) -> int:
    clamped = max(-range_cents, min(range_cents, cents))
    return int(round(clamped / range_cents * 8191.0))


def _note_pitchbend_events(project: Project, track: Track, channel: int) -> list[tuple[int, int]]:
    """Return (tick, signed pitch-wheel value) events for continuous pitch expression.

    Events are sampled on the continuous-time expression curve and mapped back through the
    piecewise tempo map, avoiding the linear-tempo inversion errors that made older MIDI
    exports lose expression timing.
    """
    events: list[tuple[int, int]] = []
    last_value: int | None = None
    for note in track.active_vocal_notes():
        start_s = project.ticks_to_seconds(note.start_ticks)
        end_s = project.ticks_to_seconds(note.end_ticks)
        duration_ms = max(1e-9, (end_s - start_s) * 1000.0)
        frames = max(1, int((end_s - start_s) / 0.02))
        positions = [start_s + min(end_s - start_s, index * 0.02) for index in range(frames + 1)]
        if positions[-1] < end_s - 1e-9:
            positions.append(end_s)
        emitted_for_note = False
        for position_s in positions:
            absolute_ticks = project.seconds_to_ticks_float(position_s)
            offset_ms = (position_s - start_s) * 1000.0
            cents = note_expression_cents(note, offset_ms, duration_ms)
            cents += envelope_value(track.active_vocal_automation().pitch_cents, absolute_ticks, default=0.0)
            value = _bend_value(cents)
            if value != last_value:
                events.append((int(round(absolute_ticks)), value))
                last_value = value
                emitted_for_note = True
        if emitted_for_note and last_value != 0:
            events.append((note.end_ticks, 0))
            last_value = 0
    if not any(value != 0 for _, value in events):
        return []
    return events


def export_midi(project: Project, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    mid = mido.MidiFile(type=1, ticks_per_beat=project.ppq, charset="utf-8")
    tempo_track = mido.MidiTrack()
    master_events: list[tuple[int, str, object]] = []
    for point in project.normalized_signature_map():
        master_events.append((max(0, project.ticks_for_bar(point.bar)), "signature", point))
    for tick, bpm in stepped_tempo_events(project):
        master_events.append((max(0, int(round(tick))), "tempo", bpm))
    last_master_tick = 0
    for tick, kind, payload in sorted(master_events, key=lambda item: (item[0], item[1] != "signature")):
        delta = max(0, tick - last_master_tick)
        if kind == "signature":
            point = payload
            tempo_track.append(mido.MetaMessage("time_signature", numerator=point.numerator, denominator=point.denominator, time=delta))
        else:
            tempo_track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(float(payload)), time=delta))
        last_master_tick = tick
    tempo_track.append(mido.MetaMessage("end_of_track", time=0))
    mid.tracks.append(tempo_track)
    melodic_tracks = [track for track in project.tracks if track.type in {TrackType.VOCAL, TrackType.MIDI, TrackType.AI_INSTRUMENT}]
    explicit_channels = {int(track.midi_channel) for track in melodic_tracks if track.midi_channel is not None}
    used_auto_channels: set[int] = set(explicit_channels)
    non_drum_channels = [ch for ch in range(16) if ch != 9]
    auto_fallback_pool = [ch for ch in non_drum_channels if ch not in explicit_channels] or non_drum_channels
    auto_track_index = 0
    for track in melodic_tracks:
        if track.midi_channel is not None:
            channel = int(track.midi_channel)
        else:
            free_channel = next((ch for ch in non_drum_channels if ch not in used_auto_channels), None)
            if free_channel is not None:
                channel = free_channel
                used_auto_channels.add(channel)
            else:
                channel = auto_fallback_pool[auto_track_index % len(auto_fallback_pool)]
            auto_track_index += 1
        mt = mido.MidiTrack()
        mt.append(mido.MetaMessage("track_name", name=track.name, time=0))
        events = []
        if track.type in {TrackType.MIDI, TrackType.AI_INSTRUMENT}:
            # Non-source General MIDI tracks default to program zero. AI instrument
            # tracks carry the explicit open MIDI-DDSP/URMP program instead.
            program = track.midi_program if track.midi_program is not None else 0
            events.append((0, 0, mido.Message("program_change", channel=channel, program=program, time=0)))
            performance_segments = ai_instrument_performance_segments(project, track) if track.type == TrackType.AI_INSTRUMENT else {}
            for clip in sorted(track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
                if clip.disabled:
                    continue
                for key, points in (clip.controller_curves or {}).items():
                    for point in points:
                        if point.tick > clip.duration_ticks:
                            continue
                        absolute = clip.start_ticks + point.tick
                        if key == "pitch_bend":
                            events.append((absolute, 2, mido.Message("pitchwheel", channel=channel, pitch=point.value, time=0)))
                        elif key.startswith("cc"):
                            events.append((absolute, 2, mido.Message("control_change", channel=channel, control=int(key[2:]), value=point.value, time=0)))
                if performance_segments:
                    performed_notes = [note for note_index, _source in enumerate(clip.notes) for note in performance_segments.get((clip.id, note_index), [])]
                    performed_notes.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
                else:
                    performed_notes = visible_midi_notes(clip)
                for note in performed_notes:
                    absolute_start = clip.start_ticks + note.start_ticks
                    absolute_end = clip.start_ticks + note.end_ticks
                    events.append((absolute_start, 3, mido.Message("note_on", channel=channel, note=note.pitch, velocity=note.velocity, time=0)))
                    events.append((absolute_end, 0, mido.Message("note_off", channel=channel, note=note.pitch, velocity=0, time=0)))
        else:
            if track.midi_program is not None:
                events.append((0, 0, mido.Message("program_change", channel=channel, program=track.midi_program, time=0)))
            # Select RPN 0/0 and set pitch-bend sensitivity to ±6 semitones, matching
            # OpenACE's validated ±600-cent pitch automation lane. Importers without RPN
            # support still receive standard 14-bit pitchwheel curves.
            for controller, value in ((101, 0), (100, 0), (6, 6), (38, 0)):
                events.append((0, 0, mido.Message("control_change", channel=channel, control=controller, value=value, time=0)))
            for note in track.active_vocal_notes():
                if note.lyric:
                    events.append((note.start_ticks, 1, mido.MetaMessage("lyrics", text=note.lyric, time=0)))
                events.append((note.start_ticks, 3, mido.Message("note_on", channel=channel, note=note.pitch, velocity=note.velocity, time=0)))
                events.append((note.end_ticks, 0, mido.Message("note_off", channel=channel, note=note.pitch, velocity=0, time=0)))
            for tick, value in _note_pitchbend_events(project, track, channel):
                events.append((tick, 2, mido.Message("pitchwheel", channel=channel, pitch=value, time=0)))
        events.sort(key=lambda item: (item[0], item[1]))
        last = 0
        for absolute, _order, message in events:
            message.time = max(0, absolute - last)
            mt.append(message)
            last = absolute
        mt.append(mido.MetaMessage("end_of_track", time=0))
        mid.tracks.append(mt)
    # Modern DAWs commonly use UTF-8 lyric events for CJK projects. Mido defaults to
    # latin-1, so scope the charset override to encoding this file.
    with meta_charset("utf-8"):
        mid.save(str(output_path))
    return output_path


def _lrc_time(seconds: float) -> str:
    total_centiseconds = max(0, int(round(max(0.0, float(seconds)) * 100.0)))
    minutes, rem_cs = divmod(total_centiseconds, 6000)
    whole_seconds, cs = divmod(rem_cs, 100)
    return f"[{minutes:02d}:{whole_seconds:02d}.{cs:02d}]"


def export_lrc(project: Project, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "[ti:" + project.title + "]",
        "[ar:BDF Studio]",
        "[al:BDF Studio Project]",
        "[by:BDF Studio]",
    ]
    timed_lyrics: list[tuple[int, int, int, str, str]] = []
    for track_index, track in enumerate(project.vocal_tracks()):
        for note in track.active_vocal_notes():
            lyric = note.lyric.strip()
            if not lyric or lyric == "-":
                continue
            timed_lyrics.append((int(note.start_ticks), track_index, int(note.pitch), str(note.id), lyric))
    timed_lyrics.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    for start_ticks, _track_index, _pitch, _note_id, lyric in timed_lyrics:
        lines.append(_lrc_time(project.ticks_to_seconds(start_ticks)) + lyric)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path
