import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.score_batch_imports import place_imported_score_file_batch
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.ufdata import import_ufdata
from tests.test_ufdata import SAMPLE
from tests.test_vocal_midi_drag_import import write_overlap_midi
from tests.test_vocal_musicxml_drag_import import write_mixed_musicxml, write_vocal_musicxml


def write_ufdata(path: Path) -> Path:
    path.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return path


def parsed_pair(tmp_path: Path):
    xml_path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    ufdata_path = write_ufdata(tmp_path / "choir.ufdata")
    return [
        ("musicxml", import_musicxml(xml_path)),
        ("ufdata", import_ufdata(ufdata_path)),
    ]


def test_score_file_batch_preserves_drop_order_file_zero_and_atomic_target_boundary(tmp_path):
    project = Project(title="Batch destination", ppq=480)
    result = place_imported_score_file_batch(project, parsed_pair(tmp_path), start_ticks=480)

    assert result["files_imported"] == 2
    assert [track.name for track in project.tracks] == ["Lead Vocal", "Lead", "Harmony"]
    assert [track.notes[0].start_ticks for track in project.tracks] == [480, 480, 480]
    assert all(track.vocal_clips and track.notes[0].clip_id == track.vocal_clips[0].id for track in project.tracks)
    assert result["vocal_tracks_imported"] == 3
    assert result["vocal_notes_imported"] == 6
    assert [file["format"] for file in result["file_results"]] == ["musicxml", "ufdata"]

    targeted = Project(title="Occupied", ppq=480)
    target = targeted.add_track(Track(name="Existing", type=TrackType.VOCAL))
    before = targeted.model_dump(mode="json")
    with pytest.raises(ValueError, match="empty arrangement canvas"):
        place_imported_score_file_batch(targeted, parsed_pair(tmp_path), target_track_id=target.id, start_ticks=480)
    assert targeted.model_dump(mode="json") == before


def test_score_file_batch_mixed_musicxml_preserves_instrumental_group(tmp_path):
    xml_path = write_mixed_musicxml(tmp_path / "mixed.musicxml")
    ufdata_path = write_ufdata(tmp_path / "choir.ufdata")
    items = [("musicxml", import_musicxml(xml_path)), ("ufdata", import_ufdata(ufdata_path))]
    project = Project(title="Mixed batch", ppq=480)

    result = place_imported_score_file_batch(project, items, start_ticks=960)

    assert [track.name for track in project.tracks] == ["Lead Vocal", "Keys", "Lead", "Harmony"]
    keys = project.tracks[1]
    assert keys.type == TrackType.MIDI
    assert keys.midi_program == 0
    assert keys.midi_channel == 1
    assert keys.midi_clips[0].start_ticks == 960
    assert result["instrumental_parts_imported"] == 1
    assert result["instrumental_clips_imported"] == 1


def test_import_score_files_endpoint_success_and_malformed_atomicity(tmp_path, monkeypatch):
    xml_path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    ufdata_path = write_ufdata(tmp_path / "choir.ufdata")
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="Batch API", ppq=480)
    store.save(project)

    with xml_path.open("rb") as xml_handle, ufdata_path.open("rb") as ufdata_handle:
        response = client.post(
            f"/api/projects/{project.id}/import-score-files",
            files=[
                ("files", ("lead.musicxml", xml_handle, "application/vnd.recordare.musicxml+xml")),
                ("files", ("choir.ufdata", ufdata_handle, "application/json")),
            ],
            data={"start_ticks": "480"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["files_imported"] == 2
    assert payload["vocal_tracks_imported"] == 3
    assert [track.name for track in store.get(project.id).tracks] == ["Lead Vocal", "Lead", "Harmony"]

    before = len(store.get(project.id).tracks)
    with xml_path.open("rb") as xml_handle:
        malformed = client.post(
            f"/api/projects/{project.id}/import-score-files",
            files=[
                ("files", ("lead.musicxml", xml_handle, "application/vnd.recordare.musicxml+xml")),
                ("files", ("bad.ufdata", b"not json", "application/json")),
            ],
            data={"start_ticks": "4800"},
        )
    assert malformed.status_code == 422
    assert len(store.get(project.id).tracks) == before

    vocal_target = Track(name="Target", type=TrackType.VOCAL)
    targeted = Project(title="Targeted", ppq=480, tracks=[vocal_target])
    store.save(targeted)
    with xml_path.open("rb") as xml_handle, ufdata_path.open("rb") as ufdata_handle:
        occupied = client.post(
            f"/api/projects/{targeted.id}/import-score-files",
            files=[
                ("files", ("lead.musicxml", xml_handle, "application/vnd.recordare.musicxml+xml")),
                ("files", ("choir.ufdata", ufdata_handle, "application/json")),
            ],
            data={"track_id": vocal_target.id, "start_ticks": "480"},
        )
    assert occupied.status_code == 422
    assert "empty arrangement canvas" in occupied.text
    assert len(store.get(targeted.id).tracks) == 1


def test_import_score_files_endpoint_split_polyphony_applies_to_midi_in_mixed_batch(tmp_path, monkeypatch):
    xml_path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    midi_path = write_overlap_midi(tmp_path / "overlap.mid")
    store = ProjectStore(tmp_path / "split-api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="Split batch API", ppq=480)
    store.save(project)

    with xml_path.open("rb") as xml_handle, midi_path.open("rb") as midi_handle:
        response = client.post(
            f"/api/projects/{project.id}/import-score-files",
            files=[
                ("files", ("lead.musicxml", xml_handle, "application/vnd.recordare.musicxml+xml")),
                ("files", ("overlap.mid", midi_handle, "audio/midi")),
            ],
            data={"start_ticks": "480", "split_polyphony": "true"},
        )

    assert response.status_code == 200, response.text
    assert [track.name for track in store.get(project.id).tracks] == ["Lead Vocal", "Choir voice 1", "Choir voice 2"]


def test_import_score_files_cli_and_mcp(tmp_path, monkeypatch):
    xml_path = write_vocal_musicxml(tmp_path / "lead.musicxml")
    ufdata_path = write_ufdata(tmp_path / "choir.ufdata")
    cli_store = ProjectStore(tmp_path / "cli-data" / "projects")
    cli_project = Project(title="CLI batch", ppq=480)
    cli_store.save(cli_project)
    env = dict(**__import__("os").environ, BDF_STUDIO_DATA_DIR=str(tmp_path / "cli-data"))
    completed = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-score-files", cli_project.id, str(xml_path), str(ufdata_path), "--start-ticks", "480"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        capture_output=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["files_imported"] == 2
    assert payload["vocal_tracks_imported"] == 3
    assert [track.name for track in cli_store.get(cli_project.id).tracks] == ["Lead Vocal", "Lead", "Harmony"]

    mcp_store = ProjectStore(tmp_path / "mcp-data" / "projects")
    monkeypatch.setattr(mcp_module, "store", mcp_store)
    mcp_project = Project(title="MCP batch", ppq=480)
    mcp_store.save(mcp_project)
    payload = json.loads(mcp_module.import_score_files_into_project(mcp_project.id, [str(xml_path), str(ufdata_path)], start_ticks=480))
    assert payload["files_imported"] == 2
    assert payload["vocal_tracks_imported"] == 3
    assert [track.name for track in mcp_store.get(mcp_project.id).tracks] == ["Lead Vocal", "Lead", "Harmony"]
