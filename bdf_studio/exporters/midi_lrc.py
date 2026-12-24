from __future__ import annotations

import math
import struct
from pathlib import Path

import mido
import numpy as np

from bdf_studio.core.expression import (
    _seconds_to_ticks_array,
    _ticks_to_seconds_array,
)
from bdf_studio.core.instruments import ai_instrument_performance_segments
from bdf_studio.core.midi_clips import visible_midi_notes
from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.pitch import CompiledPitchEnvelope, note_expression_cents_array
from bdf_studio.core.platform_utils import atomic_write_bytes, atomic_write_text
from bdf_studio.core.timing import stepped_tempo_events


def _init_midi_lookup_tables() -> tuple[tuple[bytes, ...], tuple[bytes, ...], tuple[bytes, ...], tuple[bytes, ...]]:
    vlq = [b"\x00"] * 16384
    for v in range(1, 0x80):
        vlq[v] = bytes((v,))
    for v in range(0x80, 0x4000):
        vlq[v] = bytes((((v >> 7) & 0x7F) | 0x80, v & 0x7F))
    pw = tuple(bytes((v & 0x7F, (v >> 7) & 0x7F)) for v in range(16384))
    d2 = tuple(bytes((a, b)) for a in range(128) for b in range(128))
    d1 = tuple(bytes((a,)) for a in range(128))
    return tuple(vlq), pw, d2, d1


_VLQ_FAST, _PW_PAYLOAD, _DATA2_PAYLOAD, _DATA1_PAYLOAD = _init_midi_lookup_tables()


def _bend_value(cents: float, range_cents: float = 600.0) -> int:
    clamped = max(-range_cents, min(range_cents, cents))
    return int(round(clamped / range_cents * 8191.0))


def _encode_vlq_large(value: int) -> bytes:
    v = max(0, int(value))
    if v < 0x4000:
        return _VLQ_FAST[v]
    if v < 0x200000:
        return bytes((((v >> 14) & 0x7F) | 0x80, ((v >> 7) & 0x7F) | 0x80, v & 0x7F))
    if v < 0x10000000:
        return bytes(
            (
                ((v >> 21) & 0x7F) | 0x80,
                ((v >> 14) & 0x7F) | 0x80,
                ((v >> 7) & 0x7F) | 0x80,
                v & 0x7F,
            )
        )
    parts = [v & 0x7F]
    v >>= 7
    while v:
        parts.append((v & 0x7F) | 0x80)
        v >>= 7
    parts.reverse()
    return bytes(parts)


def _meta_text_bytes(meta_type: int, text: str) -> bytes:
    payload = text.encode("utf-8")
    n = len(payload)
    vlq = _VLQ_FAST[n] if n < 0x4000 else _encode_vlq_large(n)
    return bytes((0xFF, meta_type & 0x7F)) + vlq + payload


def _serialize_track_chunk(track_events: list[tuple[int, int, bytes]], leading_raw: bytes = b"") -> bytes:
    buf = bytearray()
    if leading_raw:
        buf.extend(leading_raw)
    last = 0
    running_status = -1
    extend = buf.extend
    append = buf.append
    vlq_fast = _VLQ_FAST
    vlq_large = _encode_vlq_large

    for packed_key, status, payload in track_events:
        absolute = packed_key >> 28
        delta = absolute - last if absolute > last else 0
        extend(vlq_fast[delta] if delta < 0x4000 else vlq_large(delta))
        if status >= 0xF0:
            extend(payload)
            running_status = -1
        elif status == running_status:
            extend(payload)
        else:
            append(status)
            extend(payload)
            running_status = status
        last = absolute

    extend(b"\x00\xff\x2f\x00")
    return b"MTrk" + struct.pack(">I", len(buf)) + bytes(buf)


def _note_pitchbend_events(
    project: Project,
    track: Track,
    channel: int,
    notes: list | None = None,
) -> list[tuple[int, int]]:
    """Return (tick, signed pitch-wheel value) events for continuous pitch expression.

    Events are sampled on the continuous-time expression curve and mapped back through the
    piecewise tempo map, avoiding the linear-tempo inversion errors that made older MIDI
    exports lose expression timing.
    """
    notes = track.active_vocal_notes() if notes is None else notes
    if not notes:
        return []
    pitch_points = track.active_vocal_lane("pitch_cents", copy_points=False)
    has_note_expr = any(note.pitch_curve or note.vibrato for note in notes)
    if not pitch_points and not has_note_expr:
        return []

    n_notes = len(notes)
    boundary_ticks = np.empty(n_notes * 2, dtype=np.float64)
    for idx, note in enumerate(notes):
        boundary_ticks[2 * idx] = note.start_ticks
        boundary_ticks[2 * idx + 1] = note.end_ticks
    boundary_seconds = _ticks_to_seconds_array(project, boundary_ticks)

    pos_chunks: list[np.ndarray] = []
    expr_overlays: list[tuple[int, int, np.ndarray]] = []
    slice_bounds: list[tuple[int, int, int]] = []
    cursor = 0

    for idx, note in enumerate(notes):
        start_s = float(boundary_seconds[2 * idx])
        end_s = float(boundary_seconds[2 * idx + 1])
        span_s = end_s - start_s
        frames = max(1, int(span_s / 0.02))
        offsets_s = np.minimum(span_s, np.arange(frames + 1, dtype=np.float64) * 0.02)
        positions = start_s + offsets_s
        if positions[-1] < end_s - 1e-9:
            positions = np.append(positions, end_s)
        pos_chunks.append(positions)
        next_cursor = cursor + len(positions)
        if note.pitch_curve or note.vibrato:
            duration_ms = max(1e-9, span_s * 1000.0)
            offsets_ms = (positions - start_s) * 1000.0
            expr_overlays.append((cursor, next_cursor, note_expression_cents_array(note, offsets_ms, duration_ms)))
        slice_bounds.append((cursor, next_cursor, int(note.end_ticks)))
        cursor = next_cursor

    all_positions_s = np.concatenate(pos_chunks)
    all_ticks_float = _seconds_to_ticks_array(project, all_positions_s)
    if pitch_points:
        compiled_pitch = CompiledPitchEnvelope(pitch_points)
        if compiled_pitch.has_abs:
            all_cents = np.zeros(cursor, dtype=np.float64)
            for (s_i, e_i, _end_t), note in zip(slice_bounds, notes, strict=True):
                note_cents, note_voiced = compiled_pitch.evaluate_array(all_ticks_float[s_i:e_i], float(note.pitch))
                all_cents[s_i:e_i] = np.where(note_voiced, note_cents, 0.0)
        else:
            all_cents, all_voiced = compiled_pitch.evaluate_array(all_ticks_float)
            if not bool(np.all(all_voiced)):
                all_cents = np.where(all_voiced, all_cents, 0.0)
            elif expr_overlays:
                all_cents = all_cents.copy()
    else:
        all_cents = np.zeros(cursor, dtype=np.float64)

    for s_i, e_i, expr_arr in expr_overlays:
        all_cents[s_i:e_i] += expr_arr

    quantized_ticks = np.rint(all_ticks_float).astype(np.int64).tolist()
    quantized_bends = np.rint(np.clip(all_cents, -600.0, 600.0) * (8191.0 / 600.0)).astype(np.int64).tolist()

    events: list[tuple[int, int]] = []
    ev_append = events.append
    last_value: int | None = None
    has_non_zero = False
    for start_i, end_i, note_end_ticks in slice_bounds:
        emitted_for_note = False
        for i in range(start_i, end_i):
            value = quantized_bends[i]
            if value != last_value:
                ev_append((quantized_ticks[i], value))
                if value != 0:
                    has_non_zero = True
                last_value = value
                emitted_for_note = True
        if emitted_for_note and last_value != 0:
            ev_append((note_end_ticks, 0))
            last_value = 0

    if not has_non_zero:
        return []
    return events


def export_midi(project: Project, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    master_events: list[tuple[int, int, bytes]] = []
    m_seq = 0
    for point in project.normalized_signature_map():
        denom_pow = int(round(math.log2(max(1, int(point.denominator)))))
        sig_bytes = bytes((0xFF, 0x58, 0x04, int(point.numerator) & 0xFF, denom_pow & 0xFF, 24, 8))
        t_sig = max(0, project.ticks_for_bar(point.bar))
        master_events.append(((t_sig << 28) | (0 << 24) | m_seq, 0xFF, sig_bytes))
        m_seq += 1
    for tick, bpm in stepped_tempo_events(project):
        tempo_us = max(1, min(0xFFFFFF, int(mido.bpm2tempo(float(bpm)))))
        tempo_bytes = bytes((0xFF, 0x51, 0x03, (tempo_us >> 16) & 0xFF, (tempo_us >> 8) & 0xFF, tempo_us & 0xFF))
        t_tmp = max(0, int(round(tick)))
        master_events.append(((t_tmp << 28) | (1 << 24) | m_seq, 0xFF, tempo_bytes))
        m_seq += 1
    master_events.sort()

    track_chunks: list[bytes] = [_serialize_track_chunk(master_events)]

    melodic_tracks = [
        track
        for track in project.tracks
        if track.type in {TrackType.VOCAL, TrackType.MIDI, TrackType.AI_INSTRUMENT}
    ]
    explicit_channels = {int(track.midi_channel) for track in melodic_tracks if track.midi_channel is not None}
    used_auto_channels: set[int] = set(explicit_channels)
    non_drum_channels = [ch for ch in range(16) if ch != 9]
    auto_fallback_pool = [ch for ch in non_drum_channels if ch not in explicit_channels] or non_drum_channels
    auto_track_index = 0

    pw_tbl = _PW_PAYLOAD
    d2_tbl = _DATA2_PAYLOAD
    d1_tbl = _DATA1_PAYLOAD

    for track in melodic_tracks:
        if track.midi_channel is not None:
            channel = int(track.midi_channel) & 0x0F
        else:
            free_channel = next((ch for ch in non_drum_channels if ch not in used_auto_channels), None)
            if free_channel is not None:
                channel = free_channel
                used_auto_channels.add(channel)
            else:
                channel = auto_fallback_pool[auto_track_index % len(auto_fallback_pool)]
            auto_track_index += 1

        leading_name = b"\x00" + _meta_text_bytes(0x03, track.name)
        events: list[tuple[int, int, bytes]] = []
        ev_append = events.append
        seq = 0
        note_on_status = 0x90 | channel
        note_off_status = 0x80 | channel
        cc_status = 0xB0 | channel
        pw_status = 0xE0 | channel
        pc_status = 0xC0 | channel

        if track.type in {TrackType.MIDI, TrackType.AI_INSTRUMENT}:
            program = (track.midi_program if track.midi_program is not None else 0) & 0x7F
            ev_append(((0 << 28) | (0 << 24) | seq, pc_status, d1_tbl[program]))
            seq += 1
            performance_segments = (
                ai_instrument_performance_segments(project, track)
                if track.type == TrackType.AI_INSTRUMENT
                else {}
            )
            for clip in sorted(track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
                if clip.disabled:
                    continue
                clip_start = clip.start_ticks
                clip_dur = clip.duration_ticks
                for key, points in (clip.controller_curves or {}).items():
                    if key == "pitch_bend":
                        for point in points:
                            if point.tick > clip_dur:
                                continue
                            t_ev = max(0, clip_start + point.tick)
                            val14 = point.value + 8192
                            if val14 < 0:
                                val14 = 0
                            elif val14 > 16383:
                                val14 = 16383
                            ev_append(((t_ev << 28) | (2 << 24) | seq, pw_status, pw_tbl[val14]))
                            seq += 1
                    elif key.startswith("cc"):
                        if not key[2:].isdigit() or not (0 <= int(key[2:]) <= 127):
                            raise ValueError(f"unsupported MIDI controller curve key: {key}")
                        ctrl_shift = (int(key[2:]) & 0x7F) << 7
                        for point in points:
                            if point.tick > clip_dur:
                                continue
                            t_ev = max(0, clip_start + point.tick)
                            ev_append(((t_ev << 28) | (2 << 24) | seq, cc_status, d2_tbl[ctrl_shift | (int(point.value) & 0x7F)]))
                            seq += 1
                if performance_segments:
                    performed_notes = [
                        note
                        for note_index, _source in enumerate(clip.notes)
                        for note in performance_segments.get((clip.id, note_index), [])
                    ]
                    performed_notes.sort(key=lambda item: (item.start_ticks, item.pitch, item.id))
                else:
                    performed_notes = visible_midi_notes(clip)
                for note in performed_notes:
                    p_byte = int(note.pitch) & 0x7F
                    v_byte = int(note.velocity) & 0x7F
                    t_on = max(0, clip_start + note.start_ticks)
                    t_off = max(0, clip_start + note.end_ticks)
                    ev_append(((t_on << 28) | (3 << 24) | seq, note_on_status, d2_tbl[(p_byte << 7) | v_byte]))
                    seq += 1
                    ev_append(((t_off << 28) | (0 << 24) | seq, note_off_status, d2_tbl[p_byte << 7]))
                    seq += 1
        else:
            if track.midi_program is not None:
                ev_append(((0 << 28) | (0 << 24) | seq, pc_status, d1_tbl[int(track.midi_program) & 0x7F]))
                seq += 1
            for controller, value in ((101, 0), (100, 0), (6, 6), (38, 0)):
                ev_append(((0 << 28) | (0 << 24) | seq, cc_status, d2_tbl[(controller << 7) | value]))
                seq += 1
            vocal_notes = track.active_vocal_notes()
            for note in vocal_notes:
                t_on = max(0, note.start_ticks)
                t_off = max(0, note.end_ticks)
                if note.lyric:
                    ev_append(((t_on << 28) | (1 << 24) | seq, 0xFF, _meta_text_bytes(0x05, note.lyric)))
                    seq += 1
                p_byte = int(note.pitch) & 0x7F
                v_byte = int(note.velocity) & 0x7F
                ev_append(((t_on << 28) | (3 << 24) | seq, note_on_status, d2_tbl[(p_byte << 7) | v_byte]))
                seq += 1
                ev_append(((t_off << 28) | (0 << 24) | seq, note_off_status, d2_tbl[p_byte << 7]))
                seq += 1
            prio_pw = 2 << 24
            for tick, value in _note_pitchbend_events(project, track, channel, vocal_notes):
                t_pw = tick if tick > 0 else 0
                val14 = value + 8192
                if val14 < 0:
                    val14 = 0
                elif val14 > 16383:
                    val14 = 16383
                ev_append(((t_pw << 28) | prio_pw | seq, pw_status, pw_tbl[val14]))
                seq += 1

        # Pure C-level integer comparison on packed first tuple element (tick << 28 | order << 24 | seq)
        events.sort()
        track_chunks.append(_serialize_track_chunk(events, leading_raw=leading_name))

    ppq_val = int(project.ppq)
    if ppq_val < 1 or ppq_val > 32767:
        raise ValueError("Standard MIDI file PPQ division must be between 1 and 32767")
    if len(track_chunks) > 65535:
        raise ValueError("Standard MIDI file track count exceeds 65535")
    header = b"MThd" + struct.pack(">IHHh", 6, 1, len(track_chunks), ppq_val)
    atomic_write_bytes(output_path, header + b"".join(track_chunks))
    return output_path


def _lrc_time(seconds: float) -> str:
    total_centiseconds = max(0, int(round(max(0.0, float(seconds)) * 100.0)))
    minutes, rem_cs = divmod(total_centiseconds, 6000)
    whole_seconds, cs = divmod(rem_cs, 100)
    return f"[{minutes:02d}:{whole_seconds:02d}.{cs:02d}]"


def _lrc_escape(text: str) -> str:
    return (
        str(text or "")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("[", "(")
        .replace("]", ")")
    )


def export_lrc(project: Project, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "[ti:" + _lrc_escape(project.title) + "]",
        "[ar:BDF Studio]",
        "[al:BDF Studio Project]",
        "[by:BDF Studio]",
    ]
    timed_lyrics: list[tuple[int, int, int, str, str]] = []
    for track_index, track in enumerate(project.vocal_tracks()):
        for note in track.active_vocal_notes():
            lyric = _lrc_escape(note.lyric).strip()
            if not lyric or lyric == "-":
                continue
            timed_lyrics.append((int(note.start_ticks), track_index, int(note.pitch), str(note.id), lyric))
    timed_lyrics.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    if timed_lyrics:
        start_seconds = _ticks_to_seconds_array(project, [item[0] for item in timed_lyrics])
        for sec, item in zip(start_seconds.tolist(), timed_lyrics, strict=False):
            lines.append(_lrc_time(sec) + item[4])
    atomic_write_text(output_path, "\n".join(lines) + "\n", encoding="utf-8")
    return output_path
