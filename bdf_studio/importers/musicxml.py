from __future__ import annotations

import copy
import math
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path, PurePosixPath

from bdf_studio.core.models import (
    PPQ,
    MidiClip,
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

_STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
MAX_MXL_MEMBERS = 256
MAX_MXL_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_MXL_CONTAINER_BYTES = 1 * 1024 * 1024
MAX_XML_FILE_BYTES = 64 * 1024 * 1024
MAX_MUSICXML_DURATION_UNITS = 10_000_000
MAX_MUSICXML_SCORE_TICKS = 100_000_000


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in list(element) if _local(child.tag) == name]


def _child(element: ET.Element, name: str) -> ET.Element | None:
    return next((child for child in list(element) if _local(child.tag) == name), None)


def _text(element: ET.Element | None, name: str, default: str = "") -> str:
    if element is None:
        return default
    found = _child(element, name)
    return (found.text or "").strip() if found is not None else default


def _int_text(element: ET.Element | None, name: str, default: int = 0) -> int:
    value = _text(element, name)
    if not value:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"MusicXML {name} must be numeric: {value!r}") from exc
    if not math.isfinite(parsed) or abs(parsed) > MAX_MUSICXML_DURATION_UNITS:
        raise ValueError(f"MusicXML {name} value is out of range or non-finite: {value!r}")
    return int(parsed)


@dataclass
class _RawMusicNote:
    start_ticks: int
    duration_ticks: int
    pitch: int
    lyric: str
    voice: str
    staff: str
    order: int
    lyric_texts: dict[str, str] = field(default_factory=dict)
    tie_start: bool = False
    tie_stop: bool = False
    slur_active: bool = False

    @property
    def end_ticks(self) -> int:
        return self.start_ticks + self.duration_ticks


def _validate_archive_member_name(name: str) -> str:
    text = str(name or "").replace("\\", "/").strip()
    if not text or "\x00" in text or text.startswith("/") or (len(text) >= 2 and text[1] == ":"):
        raise ValueError(f"unsafe compressed MusicXML member path: {name!r}")
    parts = PurePosixPath(text).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"unsafe compressed MusicXML member path: {name!r}")
    return text


def _read_bounded_member(archive: zipfile.ZipFile, member_name: str, max_bytes: int) -> bytes:
    safe_name = _validate_archive_member_name(member_name)
    info = archive.getinfo(safe_name)
    if info.file_size < 0 or info.file_size > max_bytes:
        raise ValueError(f"compressed MusicXML member {safe_name!r} exceeds size limit")
    chunks: list[bytes] = []
    read_total = 0
    with archive.open(info, "r") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            read_total += len(chunk)
            if read_total > max_bytes:
                raise ValueError(f"compressed MusicXML member {safe_name!r} exceeds uncompressed size limit")
            chunks.append(chunk)
    return b"".join(chunks)


_XML_ENCODING_RE = re.compile(rb'<\?xml[^>]*encoding\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_XML_ENCODING_TEXT_RE = re.compile(r'(<\?xml[^>]*encoding\s*=\s*["\'])([^"\']+)(["\'])', re.IGNORECASE)
_XML_SAFE_MUSICXML_DOCTYPE_RE = re.compile(
    r'<!DOCTYPE\s+score-(?:partwise|timewise)\s+PUBLIC\s+"[^"]*"\s+"[^"]*"\s*>',
    re.IGNORECASE,
)
_XML_CODEC_ALIASES = {
    "shift_jis": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "x-sjis": "cp932",
    "ms932": "cp932",
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "gb18030": "gb18030",
}


def _parse_musicxml_bytes(raw_bytes: bytes) -> ET.Element:
    head = raw_bytes[:512]
    encoding_match = _XML_ENCODING_RE.search(head)
    declared = encoding_match.group(1).decode("ascii", errors="ignore").strip().lower() if encoding_match else ""
    codec = _XML_CODEC_ALIASES.get(declared, declared or "utf-8")
    try:
        if codec in {"utf-8", "utf8"}:
            decoded = raw_bytes.decode("utf-8-sig")
        else:
            decoded = raw_bytes.decode(codec)
    except (LookupError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"invalid MusicXML document encoding {declared!r}: {exc}") from exc

    lowered = decoded.lower()
    if "<!entity" in lowered:
        raise RuntimeError("MusicXML ENTITY declarations are rejected for security")
    if "<!doctype" in lowered:
        stripped = _XML_SAFE_MUSICXML_DOCTYPE_RE.sub("", decoded)
        if "<!doctype" in stripped.lower():
            raise RuntimeError("MusicXML DOCTYPE declarations with internal subsets or custom DTDs are rejected for security")
        decoded = stripped

    if encoding_match is not None:
        decoded = _XML_ENCODING_TEXT_RE.sub(r'\1UTF-8\3', decoded, count=1)
    return ET.fromstring(decoded.encode("utf-8"))


def _root_from_musicxml(path: Path) -> ET.Element:
    suffix = path.suffix.lower()
    try:
        if suffix == ".mxl":
            with zipfile.ZipFile(path) as archive:
                infos = archive.infolist()
                if len(infos) > MAX_MXL_MEMBERS:
                    raise ValueError(f"compressed MusicXML archive exceeds member count limit ({MAX_MXL_MEMBERS})")
                declared_total = 0
                for info in infos:
                    _validate_archive_member_name(info.filename)
                    if info.file_size < 0:
                        raise ValueError("compressed MusicXML archive contains negative member size")
                    declared_total += int(info.file_size)
                    if declared_total > MAX_MXL_UNCOMPRESSED_BYTES:
                        raise ValueError("compressed MusicXML archive exceeds uncompressed size limit")
                rootfile = ""
                try:
                    container = _parse_musicxml_bytes(_read_bounded_member(archive, "META-INF/container.xml", MAX_MXL_CONTAINER_BYTES))
                    for element in container.iter():
                        if _local(element.tag) == "rootfile":
                            rootfile = element.attrib.get("full-path", "")
                            break
                except KeyError:
                    pass
                if not rootfile:
                    rootfile = next((name for name in archive.namelist() if name.lower().endswith((".musicxml", ".xml"))), "")
                if not rootfile:
                    raise RuntimeError("compressed MusicXML archive contains no score XML rootfile")
                safe_rootfile = _validate_archive_member_name(rootfile)
                try:
                    root_xml = _read_bounded_member(archive, safe_rootfile, MAX_MXL_UNCOMPRESSED_BYTES)
                except KeyError as exc:
                    raise RuntimeError(f"compressed MusicXML rootfile is missing from archive: {rootfile}") from exc
                return _parse_musicxml_bytes(root_xml)
        if path.stat().st_size > MAX_XML_FILE_BYTES:
            raise ValueError("MusicXML document exceeds maximum supported size")
        return _parse_musicxml_bytes(path.read_bytes())
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, zlib.error, NotImplementedError) as exc:
        raise RuntimeError("invalid compressed MusicXML archive") from exc
    except ET.ParseError as exc:
        raise RuntimeError(f"invalid MusicXML document: {exc}") from exc


def _pitch_value(note: ET.Element) -> int:
    pitch = _child(note, "pitch")
    if pitch is None:
        if _child(note, "unpitched") is not None:
            raise RuntimeError("MusicXML unpitched percussion notes are not supported yet")
        raise RuntimeError("MusicXML note is missing pitch/rest data")
    step = _text(pitch, "step").upper()
    if step not in _STEP_SEMITONES:
        raise RuntimeError(f"unsupported MusicXML pitch step: {step or 'missing'}")
    try:
        octave = int(_text(pitch, "octave", "4"))
    except ValueError as exc:
        raise RuntimeError("MusicXML pitch octave must be an integer") from exc
    alter_text = _text(pitch, "alter", "0") or "0"
    try:
        alter_value = float(alter_text)
    except (ValueError, OverflowError) as exc:
        raise RuntimeError(f"unsupported MusicXML pitch alter: {alter_text}") from exc
    if not math.isfinite(alter_value):
        raise ValueError(f"MusicXML pitch alter must be finite: {alter_text!r}")
    if not alter_value.is_integer():
        raise RuntimeError("microtonal MusicXML pitch alterations are not supported yet")
    alter = int(alter_value)
    midi = (octave + 1) * 12 + _STEP_SEMITONES[step] + alter
    if not 0 <= midi <= 127:
        raise RuntimeError(f"MusicXML pitch {step}{octave} is outside MIDI range")
    return midi


def _normalize_musicxml_lyric_text(raw: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(raw or ""))
    cleaned = cleaned.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    return re.sub(r"\s+", " ", cleaned).strip()


def _lyric_texts(note: ET.Element) -> dict[str, str]:
    texts: dict[str, str] = {}
    for index, lyric in enumerate(_children(note, "lyric"), 1):
        verse = lyric.attrib.get("number") or lyric.attrib.get("name") or str(index)
        text = _normalize_musicxml_lyric_text(_text(lyric, "text"))
        if text:
            texts[str(verse)] = text
    return texts


def _verse_sort_key(value: str) -> tuple[int, int | str]:
    return (0, int(value)) if value.isdigit() else (1, value)


def _select_lyric_verse(events: list[_RawMusicNote], requested: str | int | None) -> tuple[str, list[str]]:
    available = sorted({verse for event in events for verse in event.lyric_texts}, key=_verse_sort_key)
    if not available:
        return "", []
    selected = str(requested) if requested not in (None, "") else available[0]
    for event in events:
        event.lyric = event.lyric_texts.get(selected, "")
    return selected, available


def _timewise_to_partwise(root: ET.Element) -> ET.Element:
    """Convert a measure-major score-timewise document into part-major XML."""
    part_list = _child(root, "part-list")
    score_parts = _children(part_list, "score-part") if part_list is not None else []
    part_ids = [part.attrib.get("id", "") for part in score_parts]
    part_ids = [part_id for part_id in part_ids if part_id]
    measures_by_part: dict[str, list[ET.Element]] = {part_id: [] for part_id in part_ids}
    for measure in _children(root, "measure"):
        for part in _children(measure, "part"):
            part_id = part.attrib.get("id", "")
            if not part_id:
                continue
            if part_id not in measures_by_part:
                measures_by_part[part_id] = []
                part_ids.append(part_id)
            converted_measure = ET.Element("measure", dict(measure.attrib))
            for child in list(part):
                converted_measure.append(copy.deepcopy(child))
            measures_by_part[part_id].append(converted_measure)
    converted = ET.Element("score-partwise", dict(root.attrib))
    if part_list is not None:
        converted.append(copy.deepcopy(part_list))
    for part_id in part_ids:
        part_element = ET.Element("part", {"id": part_id})
        for measure in measures_by_part.get(part_id, []):
            part_element.append(measure)
        converted.append(part_element)
    return converted


def _duration_beats(note_or_direction: ET.Element, divisions: int) -> Fraction:
    if divisions <= 0 or divisions > MAX_MUSICXML_DURATION_UNITS:
        raise ValueError(f"MusicXML divisions out of supported range: {divisions}")
    units = _int_text(note_or_direction, "duration", 0)
    if units <= 0:
        raise RuntimeError("MusicXML note/backup/forward is missing a positive duration")
    if units > MAX_MUSICXML_DURATION_UNITS:
        raise ValueError(f"MusicXML duration out of supported range: {units}")
    beats = Fraction(units, divisions)
    if beats * PPQ > MAX_MUSICXML_SCORE_TICKS:
        raise ValueError(f"MusicXML duration ticks out of supported range: {int(round(beats * PPQ))}")
    return beats


def _duration_ticks(note_or_direction: ET.Element, divisions: int) -> int:
    return max(1, int(round(_duration_beats(note_or_direction, divisions) * PPQ)))


def _merge_ties(events: list[_RawMusicNote]) -> list[_RawMusicNote]:
    buckets: dict[tuple[str, str, int], list[_RawMusicNote]] = {}
    for event in events:
        buckets.setdefault((event.voice, event.staff, event.pitch), []).append(event)

    output: list[_RawMusicNote] = []
    for bucket in buckets.values():
        ordered = sorted(bucket, key=lambda event: (event.start_ticks, not event.tie_stop, event.order))
        open_by_end: dict[int, list[_RawMusicNote]] = {}
        for event in ordered:
            matched_key = None
            for delta in (0, -1, 1):
                candidate_key = event.start_ticks + delta
                if open_by_end.get(candidate_key):
                    matched_key = candidate_key
                    break
            queue = open_by_end.get(matched_key) if matched_key is not None else None
            if event.tie_stop and queue:
                prior = queue.pop(0)
                if not queue and matched_key is not None:
                    open_by_end.pop(matched_key, None)
                merged_texts = {**event.lyric_texts, **prior.lyric_texts}
                merged = _RawMusicNote(
                    start_ticks=prior.start_ticks,
                    duration_ticks=max(1, event.end_ticks - prior.start_ticks),
                    pitch=prior.pitch,
                    lyric=prior.lyric or event.lyric,
                    voice=prior.voice,
                    staff=prior.staff,
                    lyric_texts=merged_texts,
                    order=prior.order,
                    tie_start=event.tie_start,
                    tie_stop=False,
                    slur_active=prior.slur_active or event.slur_active,
                )
                if event.tie_start:
                    open_by_end.setdefault(merged.end_ticks, []).append(merged)
                else:
                    output.append(merged)
                continue
            if event.tie_start:
                open_by_end.setdefault(event.end_ticks, []).append(event)
            else:
                output.append(event)
        for pending in open_by_end.values():
            output.extend(pending)
    return sorted(output, key=lambda event: (event.start_ticks, event.pitch, event.order))


def _infer_vocal_language(events: list[_RawMusicNote]) -> str:
    text = "".join(event.lyric for event in events)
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


def _monophonic_vocal_notes(events: list[_RawMusicNote]) -> list[Note]:
    notes = [
        Note(
            start_ticks=e.start_ticks,
            duration_ticks=e.duration_ticks,
            pitch=e.pitch,
            lyric=e.lyric,
            lyric_verses=dict(e.lyric_texts),
            techniques=["slur"] if e.slur_active else [],
        )
        for e in sorted(events, key=lambda item: (item.start_ticks, item.pitch, item.order))
    ]
    overlapped_ids: set[str] = set()
    latest_end = -1
    for note in notes:
        if note.start_ticks < latest_end:
            overlapped_ids.add(note.id)
        latest_end = max(latest_end, note.start_ticks + note.duration_ticks)
    trimmed_notes: list[Note] = []
    for index, note in enumerate(notes):
        if index + 1 < len(notes):
            following = notes[index + 1]
            if note.start_ticks + note.duration_ticks > following.start_ticks:
                trimmed = following.start_ticks - note.start_ticks
                if trimmed <= 0:
                    continue
                note.duration_ticks = trimmed
        trimmed_notes.append(note)
    notes = trimmed_notes
    has_sung_antecedent = False
    for note in notes:
        if note.id in overlapped_ids and has_sung_antecedent:
            # Same explicit default as MIDI import: overlaps become melismatic
            # continuations rather than impossible simultaneous vocal syllables.
            note.lyric = "-"
        lyric = note.lyric.strip()
        if lyric.lower() in _ORDERED_REST_LYRICS:
            has_sung_antecedent = False
        elif lyric not in {"-", "+"}:
            has_sung_antecedent = True
    return notes


def _materialize_grace_notes(
    pending_graces: list[_RawMusicNote],
    events: list[_RawMusicNote],
    cursor: int,
    target_ticks: int,
    cluster_cap_ticks: int,
) -> tuple[int, int]:
    """Materialize a pending grace cluster immediately before the current onset."""
    if not pending_graces:
        return 0, 0
    count = len(pending_graces)
    total = min(count * target_ticks, cluster_cap_ticks, max(0, cursor))
    if total < count:
        pending_graces.clear()
        return 0, count
    cluster_start = cursor - total
    for grace_index, grace in enumerate(pending_graces):
        note_start = cluster_start + int(round(total * grace_index / count))
        note_end = cursor if grace_index == count - 1 else cluster_start + int(round(total * (grace_index + 1) / count))
        duration = max(1, note_end - note_start)
        if note_start + duration > cursor:
            duration = max(1, cursor - note_start)
        grace.start_ticks = max(0, int(note_start))
        grace.duration_ticks = int(duration)
        events.append(grace)
    pending_graces.clear()
    return count, 0


def _parse_musicxml_time(time_element: ET.Element) -> tuple[int, int] | None:
    beats_nodes = _children(time_element, "beats")
    type_nodes = _children(time_element, "beat-type")
    if not beats_nodes and not type_nodes:
        return None
    if not beats_nodes or not type_nodes:
        raise RuntimeError("compound or mixed MusicXML time signatures are not supported yet")
    pairs: list[tuple[int, int]] = []
    for index, beats_node in enumerate(beats_nodes):
        raw_beats = (beats_node.text or "").strip()
        type_node = type_nodes[index] if index < len(type_nodes) else type_nodes[-1]
        raw_type = (type_node.text or "").strip()
        try:
            parts = [int(part.strip()) for part in raw_beats.split("+")]
            beat_type = int(raw_type)
        except ValueError as exc:
            raise RuntimeError("compound or mixed MusicXML time signatures are not supported yet") from exc
        if not parts or any(part <= 0 for part in parts) or beat_type <= 0 or beat_type > 32 or (beat_type & (beat_type - 1)) != 0:
            raise RuntimeError("compound or mixed MusicXML time signatures are not supported yet")
        pairs.append((sum(parts), beat_type))
    common_den = max(den for _num, den in pairs)
    total_num = sum(num * (common_den // den) for num, den in pairs)
    if not 1 <= total_num <= 32:
        raise RuntimeError("compound or mixed MusicXML time signatures are not supported yet")
    return total_num, common_den


def import_musicxml(path: Path, title: str | None = None, mode: str = "auto", lyric_verse: str | int | None = None) -> Project:
    """Import uncompressed/compressed partwise or timewise MusicXML notation data.

    Grace notes are bounded performance ornaments: they are compressed immediately
    before the principal onset without moving notated score timing, and clusters with
    no preceding room are dropped with explicit metadata instead of corrupting time.
    """
    path = Path(path)
    mode = mode.lower()
    if mode not in {"auto", "vocal", "midi"}:
        raise ValueError("MusicXML import mode must be auto, vocal, or midi")
    root = _root_from_musicxml(path)
    root_kind = _local(root.tag)
    if root_kind == "score-timewise":
        root = _timewise_to_partwise(root)
    elif root_kind != "score-partwise":
        raise RuntimeError(f"unsupported MusicXML root element: {root_kind or 'missing'}")

    part_names: dict[str, str] = {}
    part_programs: dict[str, int | None] = {}
    part_channels: dict[str, int | None] = {}
    part_list = _child(root, "part-list")
    for score_part in _children(part_list, "score-part") if part_list is not None else []:
        part_id = score_part.attrib.get("id", "")
        if not part_id:
            continue
        part_names[part_id] = _text(score_part, "part-name") or part_id
        program = None
        channel = None
        midi_instrument = _child(score_part, "midi-instrument")
        if midi_instrument is not None:
            raw_program = _int_text(midi_instrument, "midi-program", 0)
            raw_channel = _int_text(midi_instrument, "midi-channel", 0)
            program = raw_program - 1 if 1 <= raw_program <= 128 else None
            channel = raw_channel - 1 if 1 <= raw_channel <= 16 else None
        part_programs[part_id] = program
        part_channels[part_id] = channel

    project = Project(title=title or path.stem, ppq=PPQ)
    project.metadata["musicxml_import"] = {
        "format": "compressed-mxl" if path.suffix.lower() == ".mxl" else "musicxml",
        "source_structure": root_kind,
        "overlap_policy": "vocal overlaps become sustain continuations; MIDI parts preserve polyphony",
        "language_policy": "deterministic lyric-script inference (kana=ja, Latin=en, CJK=zh, Latin+CJK=mixed)",
        "grace_policy": "grace notes are compressed immediately before the principal onset (target 1/8 beat each, cluster cap 1/2 beat) without moving notated onsets; clusters with no preceding room are dropped and counted",
        "lyric_verse_policy": "the requested or first available verse is active; all verse text is preserved on Note.lyric_verses",
    }
    tempos: dict[int, float] = {}
    imported_parts = 0
    grace_imported = 0
    grace_dropped = 0
    slur_count = 0
    verse_parts: dict[str, dict[str, object]] = {}
    global_verses: set[str] = set()
    requested_verse = str(lyric_verse) if lyric_verse not in (None, "") else ""
    grace_target_ticks = max(1, PPQ // 8)
    grace_cluster_cap_ticks = max(1, PPQ // 2)

    signatures_by_tick: dict[int, tuple[int, int]] = {}
    pickup_pad_ticks = 0
    pickup_computed = False

    for part_index, part in enumerate(_children(root, "part")):
        part_id = part.attrib.get("id", f"P{part_index + 1}")
        name = part_names.get(part_id, f"Part {part_index + 1}")
        divisions = 1
        cursor_beats = Fraction(0)
        last_note_start_beats = Fraction(0)
        order = 0
        events: list[_RawMusicNote] = []
        pending_graces: list[_RawMusicNote] = []
        active_slurs: dict[tuple[str, str], int] = {}
        part_first_sig: tuple[int, int] | None = None

        for measure_index, measure in enumerate(_children(part, "measure")):
            measure_start_beats = cursor_beats
            measure_start_ticks = int(round(measure_start_beats * PPQ))
            measure_max_beats = measure_start_beats
            for element in list(measure):
                kind = _local(element.tag)
                cursor_ticks = int(round(cursor_beats * PPQ))
                if kind == "attributes":
                    if _child(element, "divisions") is not None:
                        new_divisions = _int_text(element, "divisions", 0)
                        if new_divisions <= 0:
                            raise ValueError(f"MusicXML divisions must be positive, got {new_divisions}")
                        divisions = new_divisions
                    for time_element in _children(element, "time"):
                        parsed_time = _parse_musicxml_time(time_element)
                        if parsed_time is not None:
                            signatures_by_tick[measure_start_ticks] = parsed_time
                            if measure_index == 0 and part_first_sig is None:
                                part_first_sig = parsed_time
                elif kind == "sound":
                    if element.attrib.get("tempo"):
                        try:
                            tempo = float(element.attrib["tempo"])
                        except (ValueError, OverflowError):
                            tempo = float("nan")
                        if not math.isfinite(tempo):
                            raise ValueError("MusicXML sound tempo must be finite")
                        if not 1 <= tempo <= 360:
                            raise ValueError(f"MusicXML sound tempo out of supported range (1..360 BPM): {tempo}")
                        tempos[cursor_ticks] = round(tempo, 6)
                elif kind == "direction":
                    for descendant in element.iter():
                        if _local(descendant.tag) == "sound" and descendant.attrib.get("tempo"):
                            try:
                                tempo = float(descendant.attrib["tempo"])
                            except (ValueError, OverflowError):
                                tempo = float("nan")
                            if not math.isfinite(tempo):
                                raise ValueError("MusicXML sound tempo must be finite")
                            if not 1 <= tempo <= 360:
                                raise ValueError(f"MusicXML sound tempo out of supported range (1..360 BPM): {tempo}")
                            tempos[cursor_ticks] = round(tempo, 6)
                elif kind == "note":
                    is_grace = _child(element, "grace") is not None
                    if is_grace:
                        if _child(element, "rest") is None:
                            texts = _lyric_texts(element)
                            first_verse = sorted(texts, key=_verse_sort_key)[0] if texts else ""
                            pending_graces.append(_RawMusicNote(
                                start_ticks=max(0, cursor_ticks),
                                duration_ticks=1,
                                pitch=_pitch_value(element),
                                lyric=texts.get(first_verse, ""),
                                voice=_text(element, "voice") or "1",
                                staff=_text(element, "staff") or "1",
                                order=order,
                                lyric_texts=texts,
                            ))
                            order += 1
                        continue
                    imported, dropped = _materialize_grace_notes(pending_graces, events, cursor_ticks, grace_target_ticks, grace_cluster_cap_ticks)
                    grace_imported += imported
                    grace_dropped += dropped
                    delta_beats = _duration_beats(element, divisions)
                    chord_tone = _child(element, "chord") is not None
                    start_beats = last_note_start_beats if chord_tone else cursor_beats
                    end_beats = start_beats + delta_beats
                    start = max(0, int(round(start_beats * PPQ)))
                    end_tick = max(start + 1, int(round(end_beats * PPQ)))
                    duration = end_tick - start
                    if not chord_tone:
                        last_note_start_beats = cursor_beats
                        cursor_beats = end_beats
                        if cursor_beats > measure_max_beats:
                            measure_max_beats = cursor_beats
                        if cursor_beats * PPQ > MAX_MUSICXML_SCORE_TICKS:
                            raise ValueError("MusicXML score timeline exceeds supported tick range")
                    if _child(element, "rest") is not None:
                        continue
                    pitch = _pitch_value(element)
                    tie_types = {tie.attrib.get("type", "").strip().lower() for tie in _children(element, "tie")}
                    slur_starts = 0
                    slur_stops = 0
                    for notations in _children(element, "notations"):
                        for tied in _children(notations, "tied"):
                            tied_type = tied.attrib.get("type", "").strip().lower()
                            if tied_type:
                                tie_types.add(tied_type)
                        for slur in _children(notations, "slur"):
                            slur_type = slur.attrib.get("type", "").strip().lower()
                            if slur_type == "start":
                                slur_starts += 1
                            elif slur_type == "stop":
                                slur_stops += 1
                    voice_key = (_text(element, "voice") or "1", _text(element, "staff") or "1")
                    if slur_starts:
                        slur_count += slur_starts
                        active_slurs[voice_key] = active_slurs.get(voice_key, 0) + slur_starts
                    is_slurred = active_slurs.get(voice_key, 0) > 0
                    if slur_stops:
                        active_slurs[voice_key] = max(0, active_slurs.get(voice_key, 0) - slur_stops)
                    texts = _lyric_texts(element)
                    first_verse = sorted(texts, key=_verse_sort_key)[0] if texts else ""
                    events.append(_RawMusicNote(
                        start_ticks=start,
                        duration_ticks=duration,
                        pitch=pitch,
                        lyric=texts.get(first_verse, ""),
                        voice=voice_key[0],
                        staff=voice_key[1],
                        order=order,
                        lyric_texts=texts,
                        tie_start="start" in tie_types,
                        tie_stop="stop" in tie_types,
                        slur_active=is_slurred,
                    ))
                    order += 1
                elif kind in {"backup", "forward"}:
                    imported, dropped = _materialize_grace_notes(pending_graces, events, cursor_ticks, grace_target_ticks, grace_cluster_cap_ticks)
                    grace_imported += imported
                    grace_dropped += dropped
                    delta_beats = _duration_beats(element, divisions)
                    if kind == "backup":
                        if delta_beats > cursor_beats:
                            raise RuntimeError("MusicXML backup moves before the start of the score")
                        cursor_beats -= delta_beats
                    else:
                        cursor_beats += delta_beats
                        if cursor_beats > measure_max_beats:
                            measure_max_beats = cursor_beats
                        if cursor_beats * PPQ > MAX_MUSICXML_SCORE_TICKS:
                            raise ValueError("MusicXML score timeline exceeds supported tick range")
                    last_note_start_beats = cursor_beats
            # Detect anacrusis / pickup measure 0 (implicit="yes" or shorter than a full initial bar)
            # so measure 1+ aligns with bar boundaries and signature_map addresses (FMT-B-01).
            if measure_index == 0 and not pickup_computed:
                pickup_computed = True
                actual_beats = measure_max_beats - measure_start_beats
                init_num, init_den = part_first_sig or signatures_by_tick.get(0, (4, 4))
                full_bar_beats = Fraction(init_num * 4, init_den)
                is_implicit = measure.attrib.get("implicit", "").strip().lower() == "yes"
                if actual_beats > 0 and actual_beats < full_bar_beats and (is_implicit or actual_beats < full_bar_beats):
                    pickup_pad_ticks = int(round((full_bar_beats - actual_beats) * PPQ))

        imported, dropped = _materialize_grace_notes(pending_graces, events, int(round(cursor_beats * PPQ)), grace_target_ticks, grace_cluster_cap_ticks)
        grace_imported += imported
        grace_dropped += dropped
        events = _merge_ties(events)
        if not events:
            continue
        imported_parts += 1
        selected_verse, available_verses = _select_lyric_verse(events, requested_verse or None)
        global_verses.update(available_verses)
        has_lyrics = any(event.lyric.strip() for event in events)
        as_vocal = mode == "vocal" or (mode == "auto" and has_lyrics)
        if as_vocal:
            track = Track(name=name, type=TrackType.VOCAL, language=_infer_vocal_language(events), notes=_monophonic_vocal_notes(events))
            track.midi_program = part_programs.get(part_id)
            track.midi_channel = part_channels.get(part_id)
            if available_verses:
                verse_parts[track.id] = {"name": name, "selected": selected_verse, "available": available_verses}
        else:
            clip_end = max(event.end_ticks for event in events)
            midi_notes = [
                MidiNote(start_ticks=event.start_ticks, duration_ticks=event.duration_ticks, pitch=event.pitch)
                for event in events
            ]
            track = Track(
                name=name,
                type=TrackType.MIDI,
                notes=[],
                midi_program=part_programs.get(part_id),
                midi_channel=part_channels.get(part_id),
                midi_clips=[MidiClip(name=f"{name} clip", start_ticks=0, duration_ticks=max(1, clip_end), notes=midi_notes)],
            )
        project.add_track(track)

    if requested_verse and requested_verse not in global_verses:
        available = sorted(global_verses, key=_verse_sort_key)
        raise RuntimeError(f"MusicXML lyric verse {requested_verse!r} is not present; available verses: {', '.join(available) or 'none'}")

    project.metadata["musicxml_import"]["lyric_verses"] = {
        "requested": requested_verse or "first-available",
        "available": sorted(global_verses, key=_verse_sort_key),
        "parts": verse_parts,
    }
    project.metadata["musicxml_import"]["grace_notes"] = {
        "imported": grace_imported,
        "dropped_without_preceding_room": grace_dropped,
    }
    project.metadata["musicxml_import"]["slurs"] = slur_count

    if pickup_pad_ticks > 0:
        # Right-align the pickup measure to the end of bar 0 so bar 1 begins on an exact bar boundary.
        for track in project.tracks:
            for note in track.notes:
                note.start_ticks += pickup_pad_ticks
            for mclip in track.midi_clips:
                mclip.duration_ticks += pickup_pad_ticks
                for mnote in mclip.notes:
                    mnote.start_ticks += pickup_pad_ticks
        if tempos:
            shifted_tempos: dict[int, float] = {}
            for tick, bpm in tempos.items():
                shifted_tempos[0 if tick == 0 else tick + pickup_pad_ticks] = bpm
            tempos = shifted_tempos
        if signatures_by_tick:
            shifted_sigs: dict[int, tuple[int, int]] = {}
            for tick, sig in signatures_by_tick.items():
                shifted_sigs[0 if tick == 0 else tick + pickup_pad_ticks] = sig
            signatures_by_tick = shifted_sigs

    if tempos:
        ordered = sorted(tempos.items())
        if ordered[0][0] != 0:
            ordered.insert(0, (0, 120.0))
        project.tempo_map = [TempoPoint(ticks=ticks, bpm=bpm, curve="step") for ticks, bpm in ordered]
        project.bpm = project.tempo_map[0].bpm
    if signatures_by_tick:
        ordered_sigs = sorted(signatures_by_tick.items())
        if ordered_sigs[0][0] == 0:
            init_num, init_den = ordered_sigs[0][1]
            remaining_sigs = ordered_sigs[1:]
        else:
            init_num, init_den = 4, 4
            remaining_sigs = ordered_sigs
        project.time_signature = TimeSignature(numerator=init_num, denominator=init_den)
        current_bar = 0
        current_tick = 0
        current_bar_ticks = max(1, int(round(PPQ * 4 / init_den * init_num)))
        sig_points: dict[int, TimeSignaturePoint] = {}
        for tick, (num, den) in remaining_sigs:
            if tick <= current_tick:
                continue
            bar_offset = max(1, int(round((tick - current_tick) / current_bar_ticks)))
            target_bar = max(1, current_bar + bar_offset)
            current_tick += (target_bar - current_bar) * current_bar_ticks
            current_bar = target_bar
            current_bar_ticks = max(1, int(round(PPQ * 4 / den * num)))
            sig_points[target_bar] = TimeSignaturePoint(bar=target_bar, numerator=num, denominator=den)
        project.signature_map = [sig_points[bar] for bar in sorted(sig_points)]

    if not project.tracks:
        if imported_parts == 0:
            raise RuntimeError("MusicXML score contains no pitched notes")
        project.add_track(Track(name="Vocal 1"))
    return project
