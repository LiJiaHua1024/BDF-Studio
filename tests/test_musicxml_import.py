import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.importers.musicxml import import_musicxml

SAMPLE_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
 <part-list>
  <score-part id="P1"><part-name>Lead Vocal</part-name></score-part>
  <score-part id="P2"><part-name>Keys</part-name><midi-instrument id="P2-I1"><midi-channel>2</midi-channel><midi-program>1</midi-program></midi-instrument></score-part>
 </part-list>
 <part id="P1"><measure number="1">
  <attributes><divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
  <direction><sound tempo="96"/></direction>
  <note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>Hel</text></lyric></note>
  <note><pitch><step>D</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><tie type="start"/><lyric><text>lo</text></lyric></note>
  <note><pitch><step>D</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><tie type="stop"/></note>
  <note><pitch><step>E</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>world</text></lyric></note>
 </measure><measure number="2">
  <attributes><time><beats>3</beats><beat-type>4</beat-type></time></attributes>
  <note><rest/><duration>1440</duration><voice>1</voice></note>
 </measure></part>
 <part id="P2"><measure number="1">
  <attributes><divisions>240</divisions></attributes>
  <note><pitch><step>C</step><octave>3</octave></pitch><duration>240</duration><voice>1</voice></note>
  <note><chord/><pitch><step>E</step><octave>3</octave></pitch><duration>240</duration><voice>1</voice></note>
  <note><chord/><pitch><step>G</step><octave>3</octave></pitch><duration>240</duration><voice>1</voice></note>
  <note><pitch><step>C</step><octave>4</octave></pitch><duration>240</duration><voice>1</voice></note>
 </measure></part>
</score-partwise>'''


def write_sample(tmp_path: Path) -> Path:
    path = tmp_path / "score.musicxml"
    path.write_text(SAMPLE_XML, encoding="utf-8")
    return path


def test_musicxml_core_import_preserves_parts_ties_tempo_signatures_and_polyphony(tmp_path):
    project = import_musicxml(write_sample(tmp_path), title="Score test")
    assert project.title == "Score test"
    assert project.bpm == 96
    assert project.tempo_map[0].ticks == 0
    assert (project.time_signature.numerator, project.time_signature.denominator) == (4, 4)
    assert [(point.bar, point.numerator, point.denominator) for point in project.signature_map] == [(1, 3, 4)]
    assert len(project.tracks) == 2

    vocal = project.tracks[0]
    assert vocal.type.value == "vocal"
    assert vocal.language == "en"
    assert [(n.start_ticks, n.duration_ticks, n.pitch, n.lyric) for n in vocal.notes] == [
        (0, 480, 60, "Hel"),
        (480, 960, 62, "lo"),
        (1440, 480, 64, "world"),
    ]

    keys = project.tracks[1]
    assert keys.type.value == "midi"
    assert keys.midi_program == 0 and keys.midi_channel == 1
    clip = keys.midi_clips[0]
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in clip.notes] == [
        (0, 480, 48), (0, 480, 52), (0, 480, 55), (480, 480, 60),
    ]
    assert project.metadata["musicxml_import"]["overlap_policy"].startswith("vocal overlaps")


def test_musicxml_compressed_mxl_and_forced_modes(tmp_path):
    source = write_sample(tmp_path)
    mxl = tmp_path / "score.mxl"
    with zipfile.ZipFile(mxl, "w") as archive:
        archive.writestr("META-INF/container.xml", '''<?xml version="1.0"?><container><rootfiles><rootfile full-path="score.musicxml" media-type="application/vnd.recordare.musicxml+xml"/></rootfiles></container>''')
        archive.write(source, "score.musicxml")
    project = import_musicxml(mxl)
    assert len(project.tracks) == 2
    assert project.metadata["musicxml_import"]["format"] == "compressed-mxl"

    mixed_xml = SAMPLE_XML.replace('Hel', '你', 1)
    mixed_path = tmp_path / 'mixed.musicxml'
    mixed_path.write_text(mixed_xml, encoding='utf-8')
    assert import_musicxml(mixed_path).tracks[0].language == 'mixed'
    cjk_xml = SAMPLE_XML.replace('Hel', '你', 1).replace('lo', '好', 1).replace('world', '呀', 1)
    cjk_path = tmp_path / 'cjk.musicxml'
    cjk_path.write_text(cjk_xml, encoding='utf-8')
    assert import_musicxml(cjk_path).tracks[0].language == 'zh'

    midi_project = import_musicxml(source, mode="midi")
    assert all(track.type.value == "midi" for track in midi_project.tracks)
    vocal_project = import_musicxml(source, mode="vocal")
    assert all(track.type.value == "vocal" for track in vocal_project.tracks)


def test_musicxml_backup_voices_are_positioned_and_explicitly_converted(tmp_path):
    xml = SAMPLE_XML.replace(
        '<note><pitch><step>E</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>world</text></lyric></note>',
        '<note><pitch><step>E</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>world</text></lyric></note><backup><duration>1440</duration></backup><note><pitch><step>G</step><octave>3</octave></pitch><duration>960</duration><voice>2</voice><lyric><text>low</text></lyric></note>',
        1,
    )
    path = tmp_path / 'voices.musicxml'
    path.write_text(xml, encoding='utf-8')
    vocal = import_musicxml(path).tracks[0]
    assert vocal.type.value == 'vocal'
    assert all(left.start_ticks + left.duration_ticks <= right.start_ticks for left, right in zip(vocal.notes, vocal.notes[1:], strict=False))
    assert any(note.lyric == '-' for note in vocal.notes)
    midi = import_musicxml(path, mode='midi').tracks[0].midi_clips[0].notes
    assert any(note.pitch == 55 and note.start_ticks == 480 and note.duration_ticks == 960 for note in midi)


def test_musicxml_timewise_grace_and_multiple_lyric_verses_from_real_sample():
    fixture = Path(__file__).parent / "fixtures" / "timewise_grace_verses.musicxml"
    project = import_musicxml(fixture)
    assert project.metadata["musicxml_import"]["source_structure"] == "score-timewise"
    assert project.metadata["musicxml_import"]["grace_notes"] == {"imported": 1, "dropped_without_preceding_room": 0}
    assert project.metadata["musicxml_import"]["lyric_verses"]["available"] == ["1", "2"]
    assert project.bpm == 96
    assert (project.time_signature.numerator, project.time_signature.denominator) == (4, 4)
    assert [(point.bar, point.numerator, point.denominator) for point in project.signature_map] == [(1, 3, 4)]

    vocal = project.tracks[0]
    assert [(note.start_ticks, note.duration_ticks, note.pitch, note.lyric) for note in vocal.notes] == [
        (0, 420, 60, "Hel"),
        (420, 60, 59, "-"),
        (480, 960, 62, "lo"),
        (1440, 480, 64, "world"),
    ]
    assert vocal.notes[0].lyric_verses == {"1": "Hel", "2": "Hal"}
    assert vocal.notes[2].lyric_verses == {"1": "lo", "2": "lo"}

    keys = project.tracks[1]
    assert keys.type.value == "midi"
    assert keys.midi_program == 0 and keys.midi_channel == 1
    assert [(note.start_ticks, note.duration_ticks, note.pitch) for note in keys.midi_clips[0].notes] == [
        (0, 480, 48), (0, 480, 52), (0, 480, 55), (480, 480, 60),
    ]

    verse2 = import_musicxml(fixture, lyric_verse="2")
    assert [note.lyric for note in verse2.tracks[0].notes] == ["Hal", "-", "lo", "Welt"]
    assert verse2.tracks[0].notes[0].lyric_verses == {"1": "Hel", "2": "Hal"}
    part_summary = next(iter(verse2.metadata["musicxml_import"]["lyric_verses"]["parts"].values()))
    assert part_summary["selected"] == "2"
    with pytest.raises(RuntimeError, match="lyric verse '9' is not present"):
        import_musicxml(fixture, lyric_verse="9")


def test_musicxml_grace_at_score_origin_is_bounded_and_reported(tmp_path):
    path = tmp_path / "grace-origin.musicxml"
    path.write_text(SAMPLE_XML.replace(
        "<pitch><step>C</step><octave>4</octave></pitch><duration>480</duration>",
        "<grace/><pitch><step>B</step><octave>3</octave></pitch></note><note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration>",
        1,
    ), encoding="utf-8")
    project = import_musicxml(path)
    assert project.metadata["musicxml_import"]["grace_notes"] == {"imported": 0, "dropped_without_preceding_room": 1}
    assert [(note.start_ticks, note.duration_ticks, note.pitch) for note in project.tracks[0].notes[:2]] == [(0, 480, 60), (480, 960, 62)]


def test_musicxml_explicit_errors_for_unsupported_or_empty_scores(tmp_path):
    empty = tmp_path / "empty.musicxml"
    empty.write_text("<score-partwise><part-list/><part id='P1'><measure number='1'><note><rest/><duration>480</duration></note></measure></part></score-partwise>", encoding="utf-8")
    with pytest.raises(RuntimeError, match="no pitched notes"):
        import_musicxml(empty)


def test_musicxml_lyric_verse_selection_through_api_cli_and_mcp(tmp_path, monkeypatch):
    fixture = Path(__file__).parent / "fixtures" / "timewise_grace_verses.musicxml"

    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    with fixture.open("rb") as handle:
        response = client.post(
            "/api/import/musicxml",
            files={"file": ("timewise_grace_verses.musicxml", handle, "application/vnd.recordare.musicxml+xml")},
            data={"mode": "auto", "lyric_verse": "2"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["tracks"][0]["notes"][0]["lyric"] == "Hal"
    assert payload["tracks"][0]["notes"][0]["lyric_verses"] == {"1": "Hel", "2": "Hal"}

    env = dict(__import__("os").environ)
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-musicxml", str(fixture), "--title", "Verse score", "--mode", "auto", "--lyric-verse", "2"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8",
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_payload = json.loads(cli.stdout)
    assert cli_payload["tracks"][0]["notes"][0]["lyric"] == "Hal"
    assert cli_payload["metadata"]["musicxml_import"]["lyric_verses"]["available"] == ["1", "2"]

    monkeypatch.setattr(mcp_module, "DATA", tmp_path / "mcp-data")
    monkeypatch.setattr(mcp_module.store, "root", tmp_path / "mcp-data" / "projects")
    mcp_payload = json.loads(mcp_module.import_musicxml_project(str(fixture), "MCP verse score", "auto", "2"))
    assert mcp_payload["tracks"][0]["notes"][0]["lyric"] == "Hal"
    assert mcp_payload["tracks"][0]["notes"][0]["lyric_verses"]["2"] == "Hal"


def test_musicxml_api_cli_and_mcp_atoms(tmp_path, monkeypatch):
    source = write_sample(tmp_path)
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    with source.open("rb") as handle:
        response = client.post("/api/import/musicxml", files={"file": ("score.musicxml", handle, "application/vnd.recordare.musicxml+xml")}, data={"mode": "auto"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["tracks"][0]["type"] == "vocal"
    assert payload["tracks"][1]["type"] == "midi"
    assert store.get(payload["id"]).tracks[0].notes[1].duration_ticks == 960
    assert payload["tracks"][0]["language"] == "en"
    roundtrip = client.put(f"/api/projects/{payload['id']}", json=payload)
    assert roundtrip.status_code == 200, roundtrip.text

    bad = client.post("/api/import/musicxml", files={"file": ("score.txt", b"x", "text/plain")})
    assert bad.status_code == 400

    env = dict(__import__("os").environ)
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-musicxml", str(source), "--title", "CLI score", "--mode", "auto"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8",
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_payload = json.loads(cli.stdout)
    assert cli_payload["title"] == "CLI score"
    assert cli_payload["tracks"][1]["midi_clips"][0]["notes"][1]["pitch"] == 52

    monkeypatch.setattr(mcp_module, "DATA", tmp_path / "mcp-data")
    monkeypatch.setattr(mcp_module.store, "root", tmp_path / "mcp-data" / "projects")
    mcp_payload = json.loads(mcp_module.import_musicxml_project(str(source), "MCP score", "auto"))
    assert mcp_payload["title"] == "MCP score"
    assert mcp_payload["tracks"][0]["notes"][1]["lyric"] == "lo"


def test_compressed_musicxml_missing_rootfile_is_controlled(tmp_path):
    archive_path = tmp_path / "missing-root.mxl"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("META-INF/container.xml", "<container><rootfiles><rootfile full-path='missing.musicxml'/></rootfiles></container>")

    with pytest.raises(RuntimeError, match="rootfile is missing"):
        import_musicxml(archive_path)


def test_project_import_endpoints_return_422_for_malformed_inputs(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)

    bad_midi = client.post("/api/import/midi", files={"file": ("bad.mid", b"x", "audio/midi")})
    assert bad_midi.status_code == 422

    malformed_mxl = tmp_path / "malformed.mxl"
    with zipfile.ZipFile(malformed_mxl, "w") as archive:
        archive.writestr("META-INF/container.xml", "<container><rootfiles><rootfile full-path='missing.musicxml'/></rootfiles></container>")
    with malformed_mxl.open("rb") as handle:
        bad_musicxml = client.post("/api/import/musicxml", files={"file": ("malformed.mxl", handle, "application/vnd.recordare.musicxml")})
    assert bad_musicxml.status_code == 422

    bad_ustx_zip = client.post("/api/import/ustx", files={"file": ("bad.zip", b"not-a-zip", "application/zip")})
    assert bad_ustx_zip.status_code == 422
