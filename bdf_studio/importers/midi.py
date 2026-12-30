from __future__ import annotations

import re
from pathlib import Path

import mido
from mido.midifiles.meta import meta_charset

from bdf_studio.core.models import (
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
)
from bdf_studio.core.phonemes import _ORDERED_REST_LYRICS, is_latin_lyric_letter

MAX_MIDI_TRACKS = 256
MAX_MIDI_EVENTS = 500_000
MAX_MIDI_NOTES = 100_000
_MIDI_META_CHARSETS = ("utf-8", "gb2312", "cp932", "gb18030", "latin-1")


def _decode_midi_meta_text(raw: str) -> str:
    """Decode lossless latin-1 MIDI meta text using UTF-8 -> GB2312 -> Shift-JIS -> GB18030 -> Latin-1."""
    if not raw:
        return ""
    try:
        raw_bytes = raw.encode("latin-1")
    except UnicodeEncodeError:
        return raw
    for encoding in _MIDI_META_CHARSETS:
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin-1", errors="replace")


def _clean_midi_lyric_chunk(raw_text: str) -> str:
    """Strip KAR paragraph/line-break control markers (\\, /, CR/LF) and C0/C1 controls."""
    if not raw_text:
        return ""
    text = raw_text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    segments = re.split(r"[\r\n]+", text)
    cleaned_segments: list[str] = []
    for seg in segments:
        stripped = re.sub(r"^\s*[\\/]+", "", seg)
        stripped = re.sub(r"[\x00-\x1f\x7f-\x9f]+", "", stripped)
        if stripped:
            cleaned_segments.append(stripped)
    return "".join(cleaned_segments)


def _language_for_lyrics(text: str) -> str:
    """Infer the supported vocal language for MIDI lyric text."""
    if any("\u3040" <= char <= "\u30ff" for char in text):
        return "ja"
    has_cjk = any("\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" for char in text)
    has_latin = any(is_latin_lyric_letter(char) for char in text)
    if has_cjk and has_latin:
        return "mixed"
    if has_cjk:
        return "zh"
    if has_latin:
        return "en"
    return "zh"


def import_midi(path: Path, title: str | None = None, general_midi: bool = False, split_polyphony: bool = False) -> Project:
    # Load with lossless latin-1 so non-UTF-8 CJK meta strings (GBK/Shift-JIS) do not crash
    # mido during file parsing; decode individual meta text strings cleanly below (FMT-B-04).
    with meta_charset("latin-1"):
        mid = mido.MidiFile(str(path), charset="latin-1")
    raw_tpb = getattr(mid, "ticks_per_beat", None)
    if raw_tpb is None or int(raw_tpb) <= 0:
        raise ValueError(
            "SMPTE timecode MIDI files (non-positive ticks_per_beat) are not supported; export using musical PPQ ticks"
        )
    if len(mid.tracks) > MAX_MIDI_TRACKS:
        raise ValueError(f"MIDI file exceeds maximum supported track count ({MAX_MIDI_TRACKS})")
    project = Project(title=title or path.stem, ppq=int(raw_tpb))
    tempo_events: dict[int, float] = {}
    signature_events: dict[int, tuple[int, int]] = {}
    total_events = 0
    for midi_track in mid.tracks:
        abs_ticks = 0
        for msg in midi_track:
            total_events += 1
            if total_events > MAX_MIDI_EVENTS:
                raise ValueError(f"MIDI file exceeds maximum supported event count ({MAX_MIDI_EVENTS})")
            abs_ticks += msg.time
            if msg.type == "set_tempo":
                raw_tempo = int(getattr(msg, "tempo", 0))
                if raw_tempo <= 0:
                    raise ValueError("invalid MIDI set_tempo event: tempo must be positive")
                tempo_events[abs_ticks] = round(mido.tempo2bpm(raw_tempo), 6)
            elif msg.type == "time_signature":
                numerator = int(getattr(msg, "numerator", 4))
                denominator = int(getattr(msg, "denominator", 4))
                if 1 <= numerator <= 32 and 1 <= denominator <= 32 and (denominator & (denominator - 1)) == 0:
                    signature_events[abs_ticks] = (numerator, denominator)
    if tempo_events:
        ordered = sorted(tempo_events.items())
        if ordered[0][0] != 0:
            ordered.insert(0, (0, 120.0))
        project.tempo_map = [TempoPoint(ticks=ticks, bpm=bpm, curve="step") for ticks, bpm in ordered]
        project.bpm = project.tempo_map[0].bpm
    else:
        project.tempo_map = [TempoPoint(ticks=0, bpm=120.0, curve="step")]
        project.bpm = 120.0
    if signature_events:
        ordered_sigs = sorted(signature_events.items())
        if ordered_sigs[0][0] == 0:
            init_num, init_den = ordered_sigs[0][1]
            remaining_sigs = ordered_sigs[1:]
        else:
            init_num, init_den = 4, 4
            remaining_sigs = ordered_sigs
        project.time_signature = TimeSignature(numerator=init_num, denominator=init_den)
        current_bar = 0
        current_tick = 0
        current_bar_ticks = max(1, int(round(project.ppq * 4 / init_den * init_num)))
        sig_points: dict[int, TimeSignaturePoint] = {}
        for tick, (num, den) in remaining_sigs:
            bar_offset = max(1 if tick > current_tick else 0, int(round((tick - current_tick) / current_bar_ticks)))
            target_bar = max(1, current_bar + bar_offset)
            current_tick += (target_bar - current_bar) * current_bar_ticks
            current_bar = target_bar
            current_bar_ticks = max(1, int(round(project.ppq * 4 / den * num)))
            sig_points[target_bar] = TimeSignaturePoint(bar=target_bar, numerator=num, denominator=den)
        project.signature_map = [sig_points[bar] for bar in sorted(sig_points)]
    total_notes = 0
    for track_index, midi_track in enumerate(mid.tracks):
        active: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
        pending_lyric = ""
        abs_ticks = 0
        channel_data: dict[int, dict[str, object]] = {}
        bend_range: dict[int, float] = {}
        rpn_selection: dict[int, tuple[int, int]] = {}
        for msg in midi_track:
            abs_ticks += msg.time
            if msg.type == "lyrics":
                pending_lyric += _clean_midi_lyric_chunk(_decode_midi_meta_text(str(msg.text or "")))
                continue
            channel = getattr(msg, "channel", 0)
            data = channel_data.setdefault(channel, {"notes": [], "program": None})
            if msg.type == "program_change":
                data["program"] = msg.program
            elif msg.type == "control_change":
                if msg.control in {100, 101}:
                    msb, lsb = rpn_selection.get(channel, (127, 127))
                    if msg.control == 101:
                        msb = msg.value
                    else:
                        lsb = msg.value
                    rpn_selection[channel] = (msb, lsb)
                elif msg.control in {98, 99}:
                    rpn_selection.pop(channel, None)
                    data.setdefault("controllers", {}).setdefault(f"cc{msg.control}", []).append(MidiControlPoint(tick=abs_ticks, value=msg.value))
                elif msg.control == 6 and rpn_selection.get(channel) == (0, 0):
                    bend_range[channel] = float(msg.value)
                elif msg.control not in {6, 38, 100, 101}:
                    data.setdefault("controllers", {}).setdefault(f"cc{msg.control}", []).append(MidiControlPoint(tick=abs_ticks, value=msg.value))
            elif msg.type == "pitchwheel":
                range_semitones = bend_range.get(channel, 2.0)
                scale = 8192.0 if msg.pitch < 0 else 8191.0
                cents = msg.pitch / scale * range_semitones * 100.0
                clamped_cents = max(-600.0, min(600.0, round(cents, 3)))
                data.setdefault("pitch_cents", []).append(EnvelopePoint(ticks=abs_ticks, value=clamped_cents))
                data.setdefault("controllers", {}).setdefault("pitch_bend", []).append(MidiControlPoint(tick=abs_ticks, value=msg.pitch))
            elif msg.type == "note_on" and msg.velocity > 0:
                active.setdefault((channel, msg.note), []).append((abs_ticks, msg.velocity, pending_lyric))
                pending_lyric = ""
            elif msg.type in {"note_off", "note_on"} and (msg.type == "note_off" or msg.velocity == 0):
                key = (channel, msg.note)
                queue = active.get(key)
                if queue:
                    total_notes += 1
                    if total_notes > MAX_MIDI_NOTES:
                        raise ValueError(f"MIDI file exceeds maximum supported note count ({MAX_MIDI_NOTES})")
                    start, velocity, lyric = queue.pop(0)
                    duration = max(1, abs_ticks - start)
                    data["notes"].append(Note(start_ticks=start, duration_ticks=duration, pitch=msg.note, velocity=velocity, lyric=lyric))
        channels_with_notes = [(channel, data) for channel, data in sorted(channel_data.items()) if data["notes"]]
        if not channels_with_notes:
            continue
        raw_base_name = next((m.name for m in midi_track if m.type == "track_name"), None)
        base_name = _decode_midi_meta_text(str(raw_base_name)) if raw_base_name is not None else f"Track {track_index + 1}"
        for channel, data in channels_with_notes:
            name = base_name if len(channels_with_notes) == 1 else f"{base_name} ch{channel + 1}"
            ordered_notes = sorted(data["notes"], key=lambda n: (n.start_ticks, n.pitch))
            if general_midi or channel == 9:
                clip_end = max(1, max(note.start_ticks + note.duration_ticks for note in ordered_notes))
                midi_notes = [MidiNote(start_ticks=note.start_ticks, duration_ticks=note.duration_ticks, pitch=note.pitch, velocity=note.velocity) for note in ordered_notes]
                imported_track = Track(
                    name=name,
                    type=TrackType.MIDI,
                    notes=[],
                    midi_channel=channel,
                    midi_program=data["program"],
                    midi_clips=[MidiClip(name=f"{name} clip", start_ticks=0, duration_ticks=clip_end, notes=midi_notes, controller_curves=data.get("controllers", {}))],
                )
                project.add_track(imported_track)
                if not general_midi and channel == 9:
                    warnings = project.metadata.setdefault("midi_import_warnings", [])
                    if isinstance(warnings, list):
                        warnings.append(f"MIDI channel 10 percussion track '{name}' imported as MIDI percussion rather than vocal melody")
                continue
            lyric_text = "".join(str(note.lyric or "") for note in ordered_notes)
            track_language = _language_for_lyrics(lyric_text) if lyric_text.strip() else "zh"
            for note in ordered_notes:
                if note.lyric.strip() and note.lyric.strip() != "-":
                    # Kanji-only syllables of a Japanese song must not be read as Mandarin.
                    note.language = "ja" if track_language == "ja" else _language_for_lyrics(note.lyric)
            if split_polyphony:
                # ACE documents Ctrl/⌘-drag split-polyphony import but not its voice allocation.
                # BDF Studio uses deterministic lowest-free chronological lanes: the first layer
                # receives the earliest/lowest simultaneous note, and each later note joins the
                # first layer whose previous note has ended.
                layers: list[list[Note]] = []
                layer_ends: list[int] = []
                for note in ordered_notes:
                    for layer_index, layer_end in enumerate(layer_ends):
                        if note.start_ticks >= layer_end:
                            layers[layer_index].append(note)
                            layer_ends[layer_index] = note.end_ticks
                            break
                    else:
                        layers.append([note])
                        layer_ends.append(note.end_ticks)
                for layer_index, layer_notes in enumerate(layers):
                    layer_name = name if len(layers) == 1 else f"{name} voice {layer_index + 1}"
                    imported_track = Track(
                        name=layer_name,
                        notes=layer_notes,
                        language=track_language,
                        midi_channel=channel,
                        midi_program=data["program"],
                    )
                    imported_track.automation.pitch_cents.extend(point.model_copy(deep=True) for point in data.get("pitch_cents", []))
                    imported_track.automation.pitch_cents.sort(key=lambda point: point.ticks)
                    project.add_track(imported_track)
                continue
            overlapped_ids: set[str] = set()
            latest_end = -1
            for note in ordered_notes:
                if note.start_ticks < latest_end:
                    overlapped_ids.add(note.id)
                latest_end = max(latest_end, note.start_ticks + note.duration_ticks)
            trimmed_notes: list[Note] = []
            for index, note in enumerate(ordered_notes):
                if index + 1 < len(ordered_notes):
                    following = ordered_notes[index + 1]
                    if note.start_ticks + note.duration_ticks > following.start_ticks:
                        trimmed = following.start_ticks - note.start_ticks
                        if trimmed <= 0:
                            continue
                        note.duration_ticks = trimmed
                trimmed_notes.append(note)
            ordered_notes = trimmed_notes
            has_sung_antecedent = False
            for note in ordered_notes:
                if note.id in overlapped_ids and has_sung_antecedent:
                    # ACE represents overlapped imported pitches as melismatic continuations
                    # rather than independent simultaneous syllables on a monophonic vocal track.
                    note.lyric = "-"
                    note.language = None
                lyric = note.lyric.strip()
                if lyric.lower() in _ORDERED_REST_LYRICS:
                    has_sung_antecedent = False
                elif lyric not in {"-", "+"}:
                    has_sung_antecedent = True
            imported_track = Track(
                name=name,
                notes=ordered_notes,
                language=track_language,
                midi_channel=channel,
                midi_program=data["program"],
            )
            imported_track.automation.pitch_cents.extend(data.get("pitch_cents", []))
            imported_track.automation.pitch_cents.sort(key=lambda point: point.ticks)
            project.add_track(imported_track)
    if not project.tracks:
        project.add_track(Track(name="Vocal 1"))
    return project
