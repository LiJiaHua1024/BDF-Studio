import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project
from bdf_studio.importers.ufdata import import_ufdata
from tests.test_ufdata import SAMPLE


def write_ufdata(path: Path) -> Path:
    path.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return path


def test_place_vocal_ufdata_preserves_notes_phonemes_pitch_file_zero_and_clips(tmp_path):
    imported = import_ufdata(write_ufdata(tmp_path / "sample.ufdata"))
    project = Project(title="Destination", ppq=480)
    target = project.add_track(Track(name="Lead target", type=TrackType.VOCAL, language="en"))
    result = place_imported_vocal_midi_project(project, imported, target_track_id=target.id, start_ticks=960, source_format="Ufdata")
    assert result["vocal_notes_imported"] == 3  # Lead target plus appended Harmony track
    lead = project.tracks[0]
    assert [(n.start_ticks, n.duration_ticks, n.pitch, n.lyric, [p.symbol for p in n.phonemes]) for n in lead.notes] == [
        (960, 480, 60, "Hel", ["hh", "eh", "l"]),
        (1440, 480, 62, "lo", ["l", "ow"]),
    ]
    assert lead.vocal_clips[0].start_ticks == 960
    assert all(note.clip_id == lead.vocal_clips[0].id for note in lead.notes)
    assert [(p.ticks, p.value, p.curve) for p in lead.vocal_clips[0].automation.pitch_cents] == [(960, 20.0, "step"), (1200, 40.0, "step"), (1440, -10.0, "step")]
    harmony = project.tracks[1]
    assert harmony.name == "Harmony"
    assert harmony.notes[0].start_ticks == 960
    assert project.bpm == 120.0


def test_lyricless_ufdata_overlap_does_not_invent_false_melisma(tmp_path):
    payload = json.loads(json.dumps(SAMPLE))
    payload["project"]["tracks"] = [{"name": "Overlap", "notes": [
        {"key": 60, "tickOn": 0, "tickOff": 480, "lyric": "", "phoneme": None},
        {"key": 62, "tickOn": 240, "tickOff": 720, "lyric": "", "phoneme": None},
    ]}]
    path = tmp_path / "lyricless.ufdata"
    path.write_text(json.dumps(payload), encoding="utf-8")
    track = import_ufdata(path).tracks[0]
    assert [note.lyric for note in track.notes] == ["", ""]


def test_place_vocal_ufdata_preserves_absolute_pitch_automation(tmp_path):
    payload = json.loads(json.dumps(SAMPLE))
    payload["project"]["tracks"] = [{"name": "Absolute", "notes": [
        {"key": 60, "tickOn": 0, "tickOff": 480, "lyric": "ah", "phoneme": "aa"},
    ], "pitch": {"ticks": [0, 240, 480], "values": [60.5, None, 61.0], "isAbsolute": True}}]
    path = tmp_path / "absolute.ufdata"
    path.write_text(json.dumps(payload), encoding="utf-8")
    imported = import_ufdata(path)
    project = Project(title="Absolute destination", ppq=480)

    place_imported_vocal_midi_project(project, imported, start_ticks=960, source_format="Ufdata")

    clip = project.tracks[0].vocal_clips[0]
    assert [(point.ticks, point.value, point.absolute_pitch) for point in clip.automation.pitch_cents] == [
        (960, 0.0, 60.5),
        (1200, 0.0, None),
        (1440, 0.0, 61.0),
    ]


def test_import_vocal_ufdata_endpoint_and_error_atomicity(tmp_path, monkeypatch):
    path = write_ufdata(tmp_path / "sample.ufdata")
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="API destination", ppq=480)
    midi_target = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    store.save(project)
    with path.open("rb") as handle:
        response = client.post(f"/api/projects/{project.id}/import-vocal-ufdata", files={"file": ("sample.ufdata", handle, "application/json")}, data={"start_ticks": "480"})
    assert response.status_code == 200, response.text
    assert response.json()["vocal_notes_imported"] == 3
    saved = store.get(project.id)
    vocals = [track for track in saved.tracks if track.type == TrackType.VOCAL]
    assert len(vocals) == 2
    assert vocals[0].notes[0].start_ticks == 480
    assert vocals[0].vocal_clips[0].automation.pitch_cents[0].ticks == 480

    before = len(vocals[0].notes)
    with path.open("rb") as handle:
        wrong_target = client.post(f"/api/projects/{project.id}/import-vocal-ufdata", files={"file": ("sample.ufdata", handle, "application/json")}, data={"track_id": midi_target.id, "start_ticks": "4800"})
    assert wrong_target.status_code == 422
    assert "vocal Ufdata drag import requires" in wrong_target.text
    assert "vocal MIDI drag import" not in wrong_target.text
    assert len(next(track for track in store.get(project.id).tracks if track.type == TrackType.VOCAL).notes) == before

    malformed = client.post(f"/api/projects/{project.id}/import-vocal-ufdata", files={"file": ("bad.ufdata", b"not json", "application/json")}, data={"start_ticks": "0"})
    assert malformed.status_code == 422
    assert "invalid Ufdata JSON" in malformed.text
    wrong_suffix = client.post(f"/api/projects/{project.id}/import-vocal-ufdata", files={"file": ("sample.json", b"{}", "application/json")}, data={"start_ticks": "0"})
    assert wrong_suffix.status_code == 400


def test_import_vocal_ufdata_cli_and_mcp_atoms(tmp_path, monkeypatch):
    path = write_ufdata(tmp_path / "sample.ufdata")
    cli_data = tmp_path / "cli-data"
    cli_store = ProjectStore(cli_data / "projects")
    cli_project = Project(title="CLI destination", ppq=480)
    cli_target = cli_project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    cli_store.save(cli_project)
    env = dict(__import__("os").environ)
    env["BDF_STUDIO_DATA_DIR"] = str(cli_data)
    cli = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "import-vocal-ufdata", cli_project.id, str(path), "--track", cli_target.id, "--start-ticks", "960"], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    assert json.loads(cli.stdout)["vocal_notes_imported"] == 3
    saved_cli = ProjectStore(cli_data / "projects").get(cli_project.id)
    assert saved_cli.tracks[0].notes[0].start_ticks == 960
    assert len(saved_cli.tracks) == 2

    mcp_store = ProjectStore(tmp_path / "mcp-data" / "projects")
    monkeypatch.setattr(mcp_module, "store", mcp_store)
    mcp_project = Project(title="MCP destination", ppq=480)
    mcp_store.save(mcp_project)
    payload = json.loads(mcp_module.import_vocal_ufdata_into_project(mcp_project.id, str(path), start_ticks=960))
    assert payload["vocal_notes_imported"] == 3
    saved_mcp = mcp_store.get(mcp_project.id)
    assert [track.name for track in saved_mcp.tracks] == ["Lead", "Harmony"]
    assert saved_mcp.tracks[0].vocal_clips[0].automation.pitch_cents[0].ticks == 960
