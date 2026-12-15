import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.musicxml_imports import place_imported_musicxml_project
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project
from bdf_studio.importers.musicxml import import_musicxml

VOCAL_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
 <part-list><score-part id="P1"><part-name>Lead Vocal</part-name></score-part></part-list>
 <part id="P1"><measure number="1">
  <attributes><divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
  <direction><sound tempo="96"/></direction>
  <note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>Hel</text></lyric></note>
  <note><pitch><step>D</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><tie type="start"/><lyric><text>lo</text></lyric></note>
  <note><pitch><step>D</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><tie type="stop"/></note>
  <note><pitch><step>E</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>world</text></lyric></note>
 </measure></part>
</score-partwise>'''

MIXED_XML = VOCAL_XML.replace('</part-list>', '<score-part id="P2"><part-name>Keys</part-name><midi-instrument id="P2-I1"><midi-channel>2</midi-channel><midi-program>1</midi-program></midi-instrument></score-part></part-list>').replace(
    '</score-partwise>',
    '<part id="P2"><measure number="1"><attributes><divisions>480</divisions></attributes><note><pitch><step>C</step><octave>3</octave></pitch><duration>480</duration></note></measure></part></score-partwise>',
)


def write_vocal_musicxml(path: Path) -> Path:
    path.write_text(VOCAL_XML, encoding="utf-8")
    return path


def write_mixed_musicxml(path: Path) -> Path:
    path.write_text(MIXED_XML, encoding="utf-8")
    return path


def test_place_vocal_musicxml_preserves_ties_file_zero_and_durable_clip(tmp_path):
    path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    imported = import_musicxml(path)
    project = Project(title="Destination", ppq=480)
    target = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))

    result = place_imported_vocal_midi_project(project, imported, target_track_id=target.id, start_ticks=960)

    assert result["vocal_notes_imported"] == 3
    assert len(project.tracks) == 1
    placed = project.tracks[0]
    assert [(note.start_ticks, note.duration_ticks, note.pitch, note.lyric) for note in placed.notes] == [
        (960, 480, 60, "Hel"),
        (1440, 960, 62, "lo"),
        (2400, 480, 64, "world"),
    ]
    assert placed.vocal_clips[0].start_ticks == 960
    assert placed.vocal_clips[0].end_ticks == 2880
    assert all(note.clip_id == placed.vocal_clips[0].id for note in placed.notes)
    assert project.bpm == 120.0  # arrangement placement keeps destination tempo authoritative


def test_lyricless_musicxml_overlap_does_not_invent_false_melisma(tmp_path):
    xml = VOCAL_XML.replace('<lyric><text>Hel</text></lyric>', '').replace('<lyric><text>lo</text></lyric>', '').replace('<lyric><text>world</text></lyric>', '')
    xml = xml.replace('<note><pitch><step>D</step><octave>4</octave></pitch>', '<note><chord/><pitch><step>D</step><octave>4</octave></pitch>', 1)
    path = tmp_path / "lyricless-overlap.musicxml"
    path.write_text(xml, encoding="utf-8")
    vocal = import_musicxml(path, mode="vocal").tracks[0]
    assert vocal.type == TrackType.VOCAL
    assert vocal.notes
    assert "-" not in [note.lyric for note in vocal.notes]


def test_mixed_musicxml_places_vocal_and_instrumental_parts_atomically(tmp_path):
    path = tmp_path / "mixed.musicxml"
    path.write_text(MIXED_XML, encoding="utf-8")
    imported = import_musicxml(path)
    project = Project(title="Mixed destination", ppq=480)
    vocal_target = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    tail = project.add_track(Track(name="Tail", type=TrackType.ACCOMPANIMENT))

    result = place_imported_musicxml_project(project, imported, target_track_id=vocal_target.id, start_ticks=960)

    assert result["vocal_notes_imported"] == 3
    assert result["instrumental_clips_imported"] == 1
    assert project.tracks[0].id == vocal_target.id
    assert project.tracks[1].id == tail.id
    keys = project.tracks[-1]
    assert keys.name == "Keys"
    assert keys.type == TrackType.MIDI
    assert keys.midi_program == 0 and keys.midi_channel == 1
    assert keys.midi_clips[0].start_ticks == 960
    assert [(note.start_ticks, note.pitch) for note in keys.midi_clips[0].notes] == [(0, 48)]

    occupied = Project(title="Collision", ppq=480)
    occupied_target = occupied.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en", notes=[Note(start_ticks=960, duration_ticks=240, pitch=67)]))
    before_tracks = len(occupied.tracks)
    with pytest.raises(ValueError, match="overlaps existing"):
        place_imported_musicxml_project(occupied, imported, target_track_id=occupied_target.id, start_ticks=960)
    assert len(occupied.tracks) == before_tracks
    assert not any(track.midi_clips for track in occupied.tracks)


def test_instrumental_musicxml_targets_midi_and_mixed_midi_target_fails_loudly(tmp_path):
    instrumental_xml = MIXED_XML.replace('<lyric><text>Hel</text></lyric>', '').replace('<lyric><text>lo</text></lyric>', '').replace('<lyric><text>world</text></lyric>', '')
    path = tmp_path / "instrumental.musicxml"
    path.write_text(instrumental_xml, encoding="utf-8")
    imported = import_musicxml(path)
    project = Project(title="Instrumental destination", ppq=480)
    midi_target = project.add_track(Track(name="Keys target", type=TrackType.MIDI))

    result = place_imported_musicxml_project(project, imported, target_track_id=midi_target.id, start_ticks=480)

    assert result["vocal_notes_imported"] == 0
    assert result["instrumental_clips_imported"] == 2
    assert len(project.tracks) == 1
    assert [clip.start_ticks for clip in project.tracks[0].midi_clips] == [480, 480]

    mixed_path = tmp_path / "mixed.musicxml"
    mixed_path.write_text(MIXED_XML, encoding="utf-8")
    mixed = import_musicxml(mixed_path)
    before_clips = len(project.tracks[0].midi_clips)
    with pytest.raises(ValueError, match=r"mixed vocal\+instrumental"):
        place_imported_musicxml_project(project, mixed, target_track_id=midi_target.id, start_ticks=2400)
    assert len(project.tracks) == 1
    assert len(project.tracks[0].midi_clips) == before_clips


def test_import_musicxml_endpoint_compressed_and_mixed_placement(tmp_path, monkeypatch):
    source = write_vocal_musicxml(tmp_path / "lead.musicxml")
    mxl = tmp_path / "lead.mxl"
    with zipfile.ZipFile(mxl, "w") as archive:
        archive.writestr("META-INF/container.xml", '''<?xml version="1.0"?><container><rootfiles><rootfile full-path="lead.musicxml"/></rootfiles></container>''')
        archive.write(source, "lead.musicxml")
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="API destination", ppq=480)
    midi_target = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    store.save(project)

    with mxl.open("rb") as handle:
        response = client.post(
            f"/api/projects/{project.id}/import-musicxml",
            files={"file": ("lead.mxl", handle, "application/vnd.recordare.musicxml")},
            data={"start_ticks": "480"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["vocal_notes_imported"] == 3
    assert payload["instrumental_clips_imported"] == 0
    saved = store.get(project.id)
    assert len(saved.tracks) == 2
    vocal_saved = next(track for track in saved.tracks if track.type == TrackType.VOCAL)
    assert vocal_saved.language == "en"
    assert vocal_saved.notes[0].start_ticks == 480
    assert vocal_saved.notes[1].duration_ticks == 960

    mixed = tmp_path / "mixed.musicxml"
    mixed.write_text(MIXED_XML, encoding="utf-8")
    with mixed.open("rb") as handle:
        mixed_response = client.post(
            f"/api/projects/{project.id}/import-musicxml",
            files={"file": ("mixed.musicxml", handle, "application/vnd.recordare.musicxml+xml")},
            data={"start_ticks": "4800"},
        )
    assert mixed_response.status_code == 200, mixed_response.text
    mixed_payload = mixed_response.json()
    assert mixed_payload["vocal_notes_imported"] == 3
    assert mixed_payload["instrumental_clips_imported"] == 1
    saved = store.get(project.id)
    imported_vocal = [track for track in saved.tracks if track.type == TrackType.VOCAL][-1]
    imported_keys = saved.tracks[-1]
    assert imported_vocal.notes[0].start_ticks == 4800
    assert imported_keys.type == TrackType.MIDI
    assert imported_keys.midi_clips[0].start_ticks == 4800
    assert [(note.start_ticks, note.pitch) for note in imported_keys.midi_clips[0].notes] == [(0, 48)]


    with source.open("rb") as handle:
        wrong_target = client.post(
            f"/api/projects/{project.id}/import-musicxml",
            files={"file": ("lead.musicxml", handle, "application/vnd.recordare.musicxml+xml")},
            data={"track_id": midi_target.id, "start_ticks": "0"},
        )
    assert wrong_target.status_code == 422
    assert "vocal MusicXML drag import requires" in wrong_target.text
    assert "vocal MIDI drag import" not in wrong_target.text

    malformed = client.post(
        f"/api/projects/{project.id}/import-musicxml",
        files={"file": ("bad.musicxml", b"not xml", "text/xml")},
        data={"start_ticks": "0"},
    )
    assert malformed.status_code == 422
    assert "invalid MusicXML document" in malformed.text

    wrong_suffix = client.post(
        f"/api/projects/{project.id}/import-musicxml",
        files={"file": ("lead.txt", b"x", "text/plain")},
        data={"start_ticks": "0"},
    )
    assert wrong_suffix.status_code == 400


def test_import_vocal_musicxml_cli_and_mcp_atoms(tmp_path, monkeypatch):
    path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    cli_data = tmp_path / "cli-data"
    cli_store = ProjectStore(cli_data / "projects")
    cli_project = Project(title="CLI destination", ppq=480)
    cli_target = cli_project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    cli_store.save(cli_project)
    env = dict(__import__("os").environ)
    env["BDF_STUDIO_DATA_DIR"] = str(cli_data)
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-musicxml-into-project", cli_project.id, str(path), "--track", cli_target.id, "--start-ticks", "960"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8",
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_payload = json.loads(cli.stdout)
    assert cli_payload["vocal_notes_imported"] == 3
    assert cli_payload["instrumental_clips_imported"] == 0
    saved_cli = ProjectStore(cli_data / "projects").get(cli_project.id)
    assert [(note.start_ticks, note.lyric) for note in saved_cli.tracks[0].notes] == [(960, "Hel"), (1440, "lo"), (2400, "world")]

    mixed_path = tmp_path / "mixed.musicxml"
    mixed_path.write_text(MIXED_XML, encoding="utf-8")
    cli_mixed = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-musicxml-into-project", cli_project.id, str(mixed_path), "--track", cli_target.id, "--start-ticks", "4800"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8",
    )
    assert cli_mixed.returncode == 0, cli_mixed.stderr + cli_mixed.stdout
    assert json.loads(cli_mixed.stdout)["instrumental_clips_imported"] == 1
    saved_cli = ProjectStore(cli_data / "projects").get(cli_project.id)
    assert any(track.type == TrackType.MIDI and track.midi_clips for track in saved_cli.tracks)

    mcp_store = ProjectStore(tmp_path / "mcp-data" / "projects")
    monkeypatch.setattr(mcp_module, "store", mcp_store)
    mcp_project = Project(title="MCP destination", ppq=480)
    mcp_store.save(mcp_project)
    payload = json.loads(mcp_module.import_musicxml_into_project(mcp_project.id, str(mixed_path), start_ticks=960))
    assert payload["vocal_notes_imported"] == 3
    assert payload["instrumental_parts_imported"] == 1
    assert payload["instrumental_tracks_imported"] == 1
    assert payload["instrumental_clips_imported"] == 1
    saved_mcp = mcp_store.get(mcp_project.id)
    assert len(saved_mcp.tracks) == 2
    assert saved_mcp.tracks[0].name == "Lead Vocal"
    assert saved_mcp.tracks[0].language == "en"
    assert saved_mcp.tracks[0].notes[0].start_ticks == 960
    assert any(track.type == TrackType.MIDI and track.midi_clips for track in saved_mcp.tracks)
