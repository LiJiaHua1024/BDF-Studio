"""Golden interoperability round-trip tests for .ustx, .svp, .mid, and .mxl (BDF Studio v0.5.0).

Every format exercises the real production import -> edit notes/lyrics/BPM -> export -> re-import
path (no source-regex assertions). Key metadata asserted with no silent loss:
note count / start / duration / pitch / lyric, BPM & tempo anchor, initial time signature and
measure-addressed signature markers.

Capability matrix verified against the current codebase (production code is NOT modified here):
- .ustx: import_ustx + export_ustx (OpenUtau 0.10). Preserves notes, lyrics, pitch, BPM/tempo map,
  initial meter + section signatures, and project title (via `name`).
  Lossy: Note.velocity (not part of the OpenUtau note schema); non-vocal/MIDI-clip tracks (USTX has
  voice_parts/wave_parts only, so MIDI-clip notes cannot round-trip).
- .svp: import_svp + export_svp (Synthesizer V Studio JSON). Preserves notes, lyrics, pitch,
  BPM/tempo map, and meter/time signatures.
  Lossy: Project.title (not serialized; importer falls back to filename stem); Note.velocity;
  non-vocal/MIDI-clip tracks (exporter writes an empty mainGroup, so notes cannot round-trip).
- .mid: import_midi + export_midi. Vocal round-trip preserves notes, lyrics, pitch, velocity,
  BPM/tempo map, and time signatures. Instrument MIDI-clip tracks round-trip via `general_midi=True`.
  Lossy: Project.title (no sequence-level title is written/read; importer falls back to filename stem).
- .mxl: IMPORT ONLY in v0.5.0 (import_musicxml). There is no MusicXML/MXL exporter in
  bdf_studio.exporters and no `mxl` export format in the REST/CLI/MCP export maps. Existing import
  capability (compressed .mxl and repository MusicXML fixture) is tested, edits are exported through
  the supported lossless vocal path (.ustx), and the missing .mxl export leg is recorded as a strict
  xfail instead of being faked or silently omitted.
"""

from __future__ import annotations

import importlib
import json
import zipfile
from pathlib import Path

import mido
import pytest
import yaml

from bdf_studio.core.models import (
    MidiClip,
    MidiNote,
    Note,
    Project,
    TempoPoint,
    Track,
    TrackType,
)
from bdf_studio.exporters.midi_lrc import export_midi
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ustx import import_ustx

REPO_ROOT = Path(__file__).resolve().parents[1]
MXL_REPO_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "timewise_grace_verses.musicxml"

TRACK_NAME = "Golden Lead"
INITIAL_BPM = 120.0
EDITED_BPM = 96.0
MXL_INITIAL_BPM = 116.0

# (start_ticks, duration_ticks, pitch, lyric) for the shared golden vocal fixture.
INITIAL_NOTES = [
    (0, 480, 60, "你"),
    (480, 480, 62, "好"),
    (960, 960, 64, "世界"),
]
EDITED_NOTES = [
    (0, 480, 65, "我"),
    (480, 480, 67, "很"),
    (960, 1440, 69, "明天"),
    (2400, 480, 72, "走"),
]
INITIAL_VELOCITIES = [84, 86, 88]
EDITED_VELOCITIES = [101, 102, 103, 104]

INITIAL_TIME_SIGNATURE = (4, 4)
INITIAL_SIGNATURE_POINTS = [(2, 3, 4)]

_SVP_BLICKS_PER_TICK_AT_PPQ480 = 1_470_000

_MXL_CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container>
 <rootfiles>
  <rootfile full-path="score.musicxml" media-type="application/vnd.recordare.musicxml+xml"/>
 </rootfiles>
</container>
"""

_MXL_SCORE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
 <part-list>
  <score-part id="P1"><part-name>Golden Lead</part-name></score-part>
 </part-list>
 <part id="P1">
  <measure number="1">
   <attributes>
    <divisions>480</divisions>
    <time><beats>4</beats><beat-type>4</beat-type></time>
   </attributes>
   <direction><sound tempo="116"/></direction>
   <note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>你</text></lyric></note>
   <note><pitch><step>D</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>好</text></lyric></note>
   <note><pitch><step>E</step><octave>4</octave></pitch><duration>960</duration><voice>1</voice><lyric><text>世界</text></lyric></note>
  </measure>
  <measure number="2">
   <note><rest/><duration>1920</duration><voice>1</voice></note>
  </measure>
  <measure number="3">
   <attributes><time><beats>3</beats><beat-type>4</beat-type></time></attributes>
   <note><rest/><duration>1440</duration><voice>1</voice></note>
  </measure>
 </part>
</score-partwise>
"""


def _note_rows(project: Project, track_index: int = 0) -> list[tuple[int, int, int, str]]:
    track = project.tracks[track_index]
    return [
        (note.start_ticks, note.duration_ticks, note.pitch, note.lyric)
        for note in track.active_vocal_notes()
    ]


def _golden_metadata(project: Project) -> dict[str, object]:
    """Canonical key-metadata snapshot compared across every export/import boundary."""
    return {
        "track_name": project.tracks[0].name,
        "bpm": round(float(project.bpm), 6),
        "tempo_points": [
            (point.ticks, round(float(point.bpm), 6))
            for point in project.normalized_tempo_map()
        ],
        "time_signature": (
            project.time_signature.numerator,
            project.time_signature.denominator,
        ),
        "signature_points": [
            (point.bar, point.numerator, point.denominator)
            for point in project.signature_map
        ],
        "notes": _note_rows(project),
    }


def _expected_golden(bpm: float, notes: list[tuple[int, int, int, str]]) -> dict[str, object]:
    return {
        "track_name": TRACK_NAME,
        "bpm": round(float(bpm), 6),
        "tempo_points": [(0, round(float(bpm), 6))],
        "time_signature": INITIAL_TIME_SIGNATURE,
        "signature_points": INITIAL_SIGNATURE_POINTS,
        "notes": notes,
    }


def _apply_golden_edits(project: Project) -> None:
    """Edit notes/lyrics/BPM on the imported project so the export round-trip proves edits survive."""
    assert _note_rows(project) == INITIAL_NOTES
    project.bpm = EDITED_BPM
    project.tempo_map = [TempoPoint(ticks=0, bpm=EDITED_BPM)]
    track = project.tracks[0]
    ordered = track.active_vocal_notes()
    ordered[0].pitch = 65
    ordered[0].lyric = "我"
    ordered[0].velocity = EDITED_VELOCITIES[0]
    ordered[1].pitch = 67
    ordered[1].lyric = "很"
    ordered[1].velocity = EDITED_VELOCITIES[1]
    ordered[2].pitch = 69
    ordered[2].lyric = "明天"
    ordered[2].velocity = EDITED_VELOCITIES[2]
    ordered[2].duration_ticks = 1440
    track.add_note(
        Note(
            start_ticks=2400,
            duration_ticks=480,
            pitch=72,
            lyric="走",
            velocity=EDITED_VELOCITIES[3],
        )
    )


def _write_ustx_input(path: Path) -> Path:
    notes = [
        {
            "position": start,
            "duration": duration,
            "tone": pitch,
            "lyric": lyric,
            "pitch": {
                "data": [
                    {"x": -40, "y": 0, "shape": "io"},
                    {"x": 40, "y": 0, "shape": "io"},
                ],
                "snap_first": True,
            },
            "vibrato": {
                "length": 0,
                "period": 175,
                "depth": 25,
                "in": 10,
                "out": 10,
                "shift": 0,
                "drift": 0,
                "vol_link": 0,
            },
            "tuning": 0,
            "phoneme_expressions": [],
            "phoneme_overrides": [],
        }
        for start, duration, pitch, lyric in INITIAL_NOTES
    ]
    payload = {
        "name": "Golden USTX Input",
        "comment": "Hand-authored valid OpenUtau 0.10 USTX fixture for golden interop tests",
        "output_dir": "Vocal",
        "cache_dir": "UCache",
        "ustx_version": "0.10",
        "expressions": {},
        "exp_selectors": ["dyn", "pitd"],
        "exp_primary": 0,
        "exp_secondary": 1,
        "key": 0,
        "time_signatures": [
            {"bar_position": 0, "beat_per_bar": 4, "beat_unit": 4},
            {"bar_position": 2, "beat_per_bar": 3, "beat_unit": 4},
        ],
        "tempos": [{"position": 0, "bpm": INITIAL_BPM}],
        "tracks": [
            {
                "track_name": TRACK_NAME,
                "track_color": "Purple",
                "singer": "",
                "phonemizer": "OpenUtau.Core.DefaultPhonemizer",
                "mute": False,
                "solo": False,
                "volume": 0.0,
                "pan": 0.0,
            }
        ],
        "voice_parts": [
            {
                "name": TRACK_NAME,
                "comment": "BDF Studio voice_id: zero-shot-reference | lang=zh | engine=auto",
                "track_no": 0,
                "position": 0,
                "duration": 1920,
                "notes": notes,
                "curves": [],
                "masked_curves": [],
            }
        ],
        "wave_parts": [],
    }
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _write_svp_input(path: Path) -> Path:
    notes = [
        {
            "musicalType": "singing",
            "onset": start * _SVP_BLICKS_PER_TICK_AT_PPQ480,
            "duration": duration * _SVP_BLICKS_PER_TICK_AT_PPQ480,
            "lyrics": lyric,
            "phonemes": "",
            "accent": "",
            "pitch": pitch,
            "detune": 0,
            "instantMode": True,
            "attributes": {
                "evenSyllableDuration": False,
                "tF0Left": 0.04,
                "tF0Right": 0.04,
                "dF0Left": 0.0,
                "dF0Right": 0.0,
                "dF0Vbr": 0.0,
                "fF0Vbr": 5.5,
                "tF0VbrStart": 0.25,
            },
            "systemAttributes": {},
            "pitchTakes": {"activeTakeId": 0, "takes": []},
            "timbreTakes": {"activeTakeId": 0, "takes": []},
            "expressionTakes": {"activeTakeId": 0, "takes": []},
        }
        for start, duration, pitch, lyric in INITIAL_NOTES
    ]
    payload = {
        "version": 153,
        "time": {
            "meter": [
                {"index": 0, "numerator": 4, "denominator": 4},
                {"index": 2, "numerator": 3, "denominator": 4},
            ],
            "tempo": [{"position": 0, "bpm": INITIAL_BPM}],
        },
        "library": [],
        "tracks": [
            {
                "name": TRACK_NAME,
                "dispColor": "7c5cff",
                "dispOrder": 0,
                "renderEnabled": True,
                "mixer": {
                    "gainDecibel": 0.0,
                    "pan": 0.0,
                    "mute": False,
                    "solo": False,
                    "display": True,
                },
                "mainGroup": {
                    "uuid": "golden-svp-main-group",
                    "name": TRACK_NAME,
                    "notes": notes,
                    "parameters": {},
                },
                "mainRef": {
                    "groupID": "golden-svp-main-group",
                    "blickOffset": 0,
                    "blickAbsoluteBegin": 0,
                    "pitchOffset": 0,
                    "database": {
                        "name": "",
                        "language": "mandarin",
                        "phoneset": "xsampa",
                        "languageOverride": "mandarin",
                        "bdfLanguage": "zh",
                    },
                    "voice": {
                        "vocalModeParams": {},
                        "tension": 0.0,
                        "breathiness": 0.0,
                        "gender": 0.0,
                        "voicing": 1.0,
                        "toneShift": 0.0,
                    },
                    "isInstrumental": False,
                },
                "groups": [],
            }
        ],
        "renderConfig": {
            "sampleRate": 48000,
            "bitDepth": 24,
            "numChannels": 2,
            "aspirationFormat": "wav",
            "exportMixDown": True,
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_midi_input(path: Path) -> Path:
    mid = mido.MidiFile(type=1, ticks_per_beat=480, charset="utf-8")

    conductor = mido.MidiTrack()
    conductor.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    conductor.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(INITIAL_BPM), time=0))
    conductor.append(mido.MetaMessage("time_signature", numerator=3, denominator=4, time=3840))
    conductor.append(mido.MetaMessage("end_of_track", time=0))

    vocal = mido.MidiTrack()
    vocal.append(mido.MetaMessage("track_name", name=TRACK_NAME, time=0))
    previous_end = 0
    for (start, duration, pitch, lyric), velocity in zip(
        INITIAL_NOTES, INITIAL_VELOCITIES, strict=True
    ):
        vocal.append(mido.MetaMessage("lyrics", text=lyric, time=start - previous_end))
        vocal.append(
            mido.Message("note_on", note=pitch, velocity=velocity, channel=0, time=0)
        )
        vocal.append(
            mido.Message("note_off", note=pitch, velocity=0, channel=0, time=duration)
        )
        previous_end = start + duration
    vocal.append(mido.MetaMessage("end_of_track", time=0))

    mid.tracks = [conductor, vocal]
    mid.save(str(path))
    return path


def _write_mxl_input(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/container.xml", _MXL_CONTAINER_XML.encode("utf-8"))
        archive.writestr("score.musicxml", _MXL_SCORE_XML.encode("utf-8"))
    return path


def test_ustx_import_edit_export_reimport_roundtrip(tmp_path):
    source = _write_ustx_input(tmp_path / "golden_input.ustx")
    imported = import_ustx(source)
    assert imported.title == "Golden USTX Input"
    assert _golden_metadata(imported) == _expected_golden(INITIAL_BPM, INITIAL_NOTES)

    _apply_golden_edits(imported)
    assert _golden_metadata(imported) == _expected_golden(EDITED_BPM, EDITED_NOTES)

    exported = export_ustx(imported, tmp_path / "golden_roundtrip.ustx")
    assert exported.exists()
    reimported = import_ustx(exported)
    assert reimported.title == "Golden USTX Input"
    assert _golden_metadata(reimported) == _expected_golden(EDITED_BPM, EDITED_NOTES)


def test_svp_import_edit_export_reimport_roundtrip(tmp_path):
    source = _write_svp_input(tmp_path / "golden_input.svp")
    imported = import_svp(source)
    assert _golden_metadata(imported) == _expected_golden(INITIAL_BPM, INITIAL_NOTES)

    _apply_golden_edits(imported)
    assert _golden_metadata(imported) == _expected_golden(EDITED_BPM, EDITED_NOTES)

    exported = export_svp(imported, tmp_path / "golden_roundtrip.svp")
    assert exported.exists()
    reimported = import_svp(exported)
    assert _golden_metadata(reimported) == _expected_golden(EDITED_BPM, EDITED_NOTES)


def test_midi_import_edit_export_reimport_roundtrip(tmp_path):
    source = _write_midi_input(tmp_path / "golden_input.mid")
    imported = import_midi(source)
    assert _golden_metadata(imported) == _expected_golden(INITIAL_BPM, INITIAL_NOTES)
    assert [note.velocity for note in imported.tracks[0].active_vocal_notes()] == INITIAL_VELOCITIES

    _apply_golden_edits(imported)
    assert _golden_metadata(imported) == _expected_golden(EDITED_BPM, EDITED_NOTES)
    assert [note.velocity for note in imported.tracks[0].active_vocal_notes()] == EDITED_VELOCITIES

    exported = export_midi(imported, tmp_path / "golden_roundtrip.mid")
    assert exported.exists()
    reimported = import_midi(exported)
    assert _golden_metadata(reimported) == _expected_golden(EDITED_BPM, EDITED_NOTES)
    assert [note.velocity for note in reimported.tracks[0].active_vocal_notes()] == EDITED_VELOCITIES


def test_midi_general_midi_instrument_track_roundtrip(tmp_path):
    project = Project(title="GM MIDI Roundtrip", bpm=100.0)
    track = Track(
        name="Keys",
        type=TrackType.MIDI,
        midi_channel=2,
        midi_program=5,
        midi_clips=[
            MidiClip(
                start_ticks=0,
                duration_ticks=960,
                notes=[
                    MidiNote(start_ticks=0, duration_ticks=480, pitch=64, velocity=111),
                    MidiNote(start_ticks=480, duration_ticks=480, pitch=67, velocity=95),
                ],
            )
        ],
    )
    project.add_track(track)

    exported = export_midi(project, tmp_path / "gm_roundtrip.mid")
    imported = import_midi(exported, general_midi=True)

    assert imported.bpm == pytest.approx(100.0)
    assert (imported.time_signature.numerator, imported.time_signature.denominator) == (4, 4)
    assert len(imported.tracks) == 1
    imported_track = imported.tracks[0]
    assert imported_track.type == TrackType.MIDI
    assert imported_track.name == "Keys"
    assert imported_track.midi_channel == 2
    assert imported_track.midi_program == 5
    clip = imported_track.midi_clips[0]
    assert [
        (note.start_ticks, note.duration_ticks, note.pitch, note.velocity)
        for note in clip.notes
    ] == [
        (0, 480, 64, 111),
        (480, 480, 67, 95),
    ]


def test_mxl_import_edit_export_supported_reimport_preserves_golden_metadata(tmp_path):
    """v0.5.0 imports .mxl only; edits must still survive the available lossless export path (.ustx)."""
    imported = import_musicxml(_write_mxl_input(tmp_path / "golden_input.mxl"))
    assert imported.metadata["musicxml_import"]["format"] == "compressed-mxl"
    assert _golden_metadata(imported) == _expected_golden(MXL_INITIAL_BPM, INITIAL_NOTES)

    _apply_golden_edits(imported)
    assert _golden_metadata(imported) == _expected_golden(EDITED_BPM, EDITED_NOTES)

    exported = export_ustx(imported, tmp_path / "golden_from_mxl.ustx")
    reimported = import_ustx(exported)
    assert _golden_metadata(reimported) == _expected_golden(EDITED_BPM, EDITED_NOTES)


def test_mxl_imports_repo_timewise_grace_verses_fixture(tmp_path):
    mxl_path = tmp_path / "timewise_grace_verses.mxl"
    with zipfile.ZipFile(mxl_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/container.xml", _MXL_CONTAINER_XML.encode("utf-8"))
        archive.writestr("score.musicxml", MXL_REPO_FIXTURE.read_bytes())

    project = import_musicxml(mxl_path)
    assert project.metadata["musicxml_import"]["format"] == "compressed-mxl"
    assert project.metadata["musicxml_import"]["source_structure"] == "score-timewise"
    assert project.bpm == pytest.approx(96.0)
    assert (project.time_signature.numerator, project.time_signature.denominator) == (4, 4)
    assert [
        (point.bar, point.numerator, point.denominator) for point in project.signature_map
    ] == [(1, 3, 4)]
    assert [
        (note.start_ticks, note.duration_ticks, note.pitch, note.lyric)
        for note in project.tracks[0].notes
    ] == [
        (0, 420, 60, "Hel"),
        (420, 60, 59, "-"),
        (480, 960, 62, "lo"),
        (1440, 480, 64, "world"),
    ]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CAPABILITY GAP: .mxl/.musicxml is import-only in v0.5.0; bdf_studio.exporters exposes no "
        "MusicXML/MXL exporter and REST/CLI/MCP export maps have no mxl format."
    ),
)
def test_mxl_import_edit_export_reimport_roundtrip_not_supported(tmp_path):
    imported = import_musicxml(
        _write_mxl_input(tmp_path / "gap_input.mxl"), title="Golden MXL Gap"
    )
    _apply_golden_edits(imported)

    exporters = importlib.import_module("bdf_studio.exporters")
    export_musicxml = getattr(exporters, "export_musicxml", None) or getattr(
        exporters, "export_mxl", None
    )
    assert callable(export_musicxml), "bdf_studio.exporters has no MusicXML/MXL exporter"

    exported = export_musicxml(imported, tmp_path / "gap_out.mxl")
    reimported = import_musicxml(exported, title="Golden MXL Gap")
    assert _golden_metadata(reimported) == _expected_golden(EDITED_BPM, EDITED_NOTES)


@pytest.mark.parametrize(
    ("exporter", "importer", "filename"),
    [
        (export_ustx, import_ustx, "velocity_gap.ustx"),
        (export_svp, import_svp, "velocity_gap.svp"),
    ],
    ids=["ustx", "svp"],
)
@pytest.mark.xfail(
    strict=True,
    reason=(
        "LOSSY FIELD: neither OpenUtau USTX 0.10 nor SVP note schemas carry per-note velocity; "
        "re-import restores the Note.velocity default instead of the edited value."
    ),
)
def test_ustx_and_svp_velocity_roundtrip_is_lossy(tmp_path, exporter, importer, filename):
    project = Project(title="Velocity Gap", bpm=INITIAL_BPM)
    track = Track(name="Lead")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", velocity=37))
    project.add_track(track)

    exported = exporter(project, tmp_path / filename)
    imported = importer(exported)
    assert imported.tracks[0].notes[0].velocity == 37


def _instrument_gap_project() -> Project:
    project = Project(title="MIDI Clip Gap", bpm=INITIAL_BPM)
    track = Track(
        name="Keys",
        type=TrackType.MIDI,
        midi_program=0,
        midi_clips=[
            MidiClip(
                start_ticks=0,
                duration_ticks=960,
                notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=100)],
            )
        ],
    )
    project.add_track(track)
    return project


@pytest.mark.xfail(
    strict=True,
    reason=(
        "LOSSY FIELD: USTX has only voice_parts/wave_parts; non-vocal/MIDI-clip notes are not "
        "serialized and re-import as an AUDIO track with no clips."
    ),
)
def test_ustx_roundtrip_midi_clip_notes_are_lossy(tmp_path):
    exported = export_ustx(_instrument_gap_project(), tmp_path / "midi_clip_gap.ustx")
    imported = import_ustx(exported)
    imported_notes = [
        (note.start_ticks, note.duration_ticks, note.pitch)
        for clip in imported.tracks[0].midi_clips
        for note in clip.notes
    ]
    assert imported_notes == [(0, 480, 60)]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "LOSSY FIELD: export_svp writes an empty mainGroup for non-vocal/MIDI-clip tracks, so "
        "instrument clip notes do not survive export -> import."
    ),
)
def test_svp_roundtrip_midi_clip_notes_are_lossy(tmp_path):
    exported = export_svp(_instrument_gap_project(), tmp_path / "midi_clip_gap.svp")
    imported = import_svp(exported)
    imported_notes = [
        (note.start_ticks, note.duration_ticks, note.pitch)
        for note in imported.tracks[0].active_vocal_notes()
    ]
    assert imported_notes == [(0, 480, 60)]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "LOSSY FIELD: export_svp does not serialize Project.title; import_svp falls back to the "
        "filename stem."
    ),
)
def test_svp_roundtrip_project_title_is_lossy(tmp_path):
    project = Project(title="Golden SVP Title", bpm=INITIAL_BPM)
    track = Track(name="Lead")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project.add_track(track)

    exported = export_svp(project, tmp_path / "different_stem.svp")
    imported = import_svp(exported)
    assert imported.title == "Golden SVP Title"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "LOSSY FIELD: export_midi writes no sequence-level project title; import_midi falls back "
        "to the filename stem."
    ),
)
def test_midi_roundtrip_project_title_is_lossy(tmp_path):
    project = Project(title="Golden MIDI Title", bpm=INITIAL_BPM)
    track = Track(name="Lead")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project.add_track(track)

    exported = export_midi(project, tmp_path / "different_stem.mid")
    imported = import_midi(exported)
    assert imported.title == "Golden MIDI Title"
