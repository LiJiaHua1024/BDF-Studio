import json
import subprocess
import sys
from pathlib import Path

import mido
import pytest
from fastapi.testclient import TestClient
from mido.midifiles.meta import meta_charset

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project
from bdf_studio.importers.midi import import_midi


def write_overlap_midi(path: Path, ppq: int = 480, lyric: str = "") -> Path:
    mid = mido.MidiFile(ticks_per_beat=ppq)
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("track_name", name="Choir", time=0))
    track.append(mido.Message("pitchwheel", channel=0, pitch=4096, time=0))
    if lyric:
        track.append(mido.MetaMessage("lyrics", text=lyric, time=0))
    track.append(mido.Message("note_on", channel=0, note=60, velocity=100, time=ppq))
    track.append(mido.Message("note_on", channel=0, note=64, velocity=96, time=ppq // 2))
    track.append(mido.Message("note_off", channel=0, note=60, velocity=0, time=ppq + ppq // 2))
    track.append(mido.Message("note_off", channel=0, note=64, velocity=0, time=0))
    mid.tracks.append(track)
    with meta_charset("utf-8"):
        mid.save(path)
    return path


def test_split_polyphony_import_layers_overlap_without_rewriting_default(tmp_path):
    path = write_overlap_midi(tmp_path / "overlap.mid")

    split = import_midi(path, split_polyphony=True)
    assert len(split.tracks) == 2
    assert [track.name for track in split.tracks] == ["Choir voice 1", "Choir voice 2"]
    first, second = split.tracks
    assert [(note.start_ticks, note.duration_ticks, note.pitch, note.lyric) for note in first.notes] == [(480, 960, 60, "")]
    assert [(note.start_ticks, note.duration_ticks, note.pitch, note.lyric) for note in second.notes] == [(720, 720, 64, "")]
    assert len(first.automation.pitch_cents) == len(second.automation.pitch_cents) == 1

    default = import_midi(path)
    assert len(default.tracks) == 1
    assert [(note.start_ticks, note.duration_ticks, note.pitch, note.lyric) for note in default.tracks[0].notes] == [(480, 240, 60, ""), (720, 720, 64, "")]


def test_place_split_vocal_midi_preserves_file_zero_ppq_and_clip_shell(tmp_path):
    path = write_overlap_midi(tmp_path / "overlap.mid")
    imported = import_midi(path, split_polyphony=True)
    project = Project(title="Destination", ppq=960)

    result = place_imported_vocal_midi_project(project, imported, start_ticks=100)

    assert result["vocal_tracks_imported"] == 2
    assert len(project.tracks) == 2
    first, second = project.tracks
    assert [(note.start_ticks, note.duration_ticks, note.pitch) for note in first.notes] == [(1060, 1920, 60)]
    assert [(note.start_ticks, note.duration_ticks, note.pitch) for note in second.notes] == [(1540, 1440, 64)]
    assert first.vocal_clips[0].start_ticks == 100
    assert first.vocal_clips[0].duration_ticks == 2880
    assert first.notes[0].clip_id == first.vocal_clips[0].id
    assert [point.ticks for point in first.vocal_clips[0].automation.pitch_cents] == [100]
    assert [point.ticks for point in second.vocal_clips[0].automation.pitch_cents] == [100]


def test_place_split_vocal_midi_target_order_and_atomic_collision(tmp_path):
    path = write_overlap_midi(tmp_path / "overlap.mid")
    imported = import_midi(path, split_polyphony=True)
    project = Project(title="Destination", ppq=480)
    target = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    tail = project.add_track(Track(name="Tail", type=TrackType.ACCOMPANIMENT))

    result = place_imported_vocal_midi_project(project, imported, target_track_id=target.id, start_ticks=960)

    assert result["vocal_tracks_imported"] == 2
    assert project.tracks[0].id == target.id
    assert project.tracks[1].name == "Choir voice 2"
    assert project.tracks[2].id == tail.id
    assert [(note.start_ticks, note.pitch) for note in project.tracks[0].notes] == [(1440, 60)]
    assert [(note.start_ticks, note.pitch) for note in project.tracks[1].notes] == [(1680, 64)]

    collision_project = Project(title="Collision", ppq=480)
    collision_target = collision_project.add_track(Track(name="Lead", type=TrackType.VOCAL, notes=[Note(start_ticks=1440, duration_ticks=240, pitch=67)]))
    before_tracks = len(collision_project.tracks)
    before_notes = len(collision_target.notes)
    with pytest.raises(ValueError, match="overlaps existing"):
        place_imported_vocal_midi_project(collision_project, imported, target_track_id=collision_target.id, start_ticks=960)
    assert len(collision_project.tracks) == before_tracks
    assert len(collision_target.notes) == before_notes
    assert not collision_target.vocal_clips


def test_import_vocal_midi_endpoint_persists_split_and_rejects_bad_target(tmp_path, monkeypatch):
    path = write_overlap_midi(tmp_path / "overlap.mid")
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="API destination", ppq=480)
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    midi_track = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    store.save(project)

    with path.open("rb") as handle:
        response = client.post(
            f"/api/projects/{project.id}/import-vocal-midi",
            files={"file": ("overlap.mid", handle, "audio/midi")},
            data={"track_id": vocal.id, "start_ticks": "960", "split_polyphony": "true"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["vocal_tracks_imported"] == 2
    assert payload["vocal_notes_imported"] == 2
    saved = store.get(project.id)
    assert [track.name for track in saved.tracks[:3]] == ["Lead", "Choir voice 2", "Keys"]
    assert [(note.start_ticks, note.pitch) for note in saved.tracks[0].notes] == [(1440, 60)]
    assert [(note.start_ticks, note.pitch) for note in saved.tracks[1].notes] == [(1680, 64)]

    with path.open("rb") as handle:
        bad_target = client.post(
            f"/api/projects/{project.id}/import-vocal-midi",
            files={"file": ("overlap.mid", handle, "audio/midi")},
            data={"track_id": midi_track.id, "start_ticks": "960", "split_polyphony": "true"},
        )
    assert bad_target.status_code == 422
    assert "vocal track or empty arrangement canvas" in bad_target.text

    bad_suffix = client.post(
        f"/api/projects/{project.id}/import-vocal-midi",
        files={"file": ("overlap.txt", b"not midi", "text/plain")},
        data={"start_ticks": "960"},
    )
    assert bad_suffix.status_code == 400


def test_lyricless_overlap_normal_import_remains_valid_without_false_melisma(tmp_path):
    path = write_overlap_midi(tmp_path / "overlap.mid")
    imported = import_midi(path)
    project = Project(title="Lyricless destination", ppq=480)

    result = place_imported_vocal_midi_project(project, imported, start_ticks=0)

    assert result["vocal_notes_imported"] == 2
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in project.tracks[0].notes] == [(480, 240, ""), (720, 720, "")]


def test_overlap_with_sung_antecedent_still_uses_melisma(tmp_path):
    path = write_overlap_midi(tmp_path / "overlap.mid", lyric="la")
    imported = import_midi(path)
    assert [(note.duration_ticks, note.lyric) for note in imported.tracks[0].notes] == [(240, "la"), (720, "-")]


def test_final_tick_pitchbend_is_contained_in_new_import_shell(tmp_path):
    path = tmp_path / "end-bend.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    track.append(mido.Message("note_on", note=60, velocity=100, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, time=480))
    track.append(mido.Message("pitchwheel", channel=0, pitch=0, time=0))
    mid.tracks.append(track)
    mid.save(path)
    imported = import_midi(path)
    project = Project(title="Bend destination", ppq=480)

    result = place_imported_vocal_midi_project(project, imported, start_ticks=120)

    assert result["vocal_notes_imported"] == 1
    clip = project.tracks[0].vocal_clips[0]
    assert clip.start_ticks == 120
    assert clip.end_ticks > 600
    assert [point.ticks for point in clip.automation.pitch_cents] == [600]


def test_import_vocal_midi_endpoint_rejects_malformed_file_as_422(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="API malformed destination", ppq=480)
    store.save(project)

    malformed = client.post(
        f"/api/projects/{project.id}/import-vocal-midi",
        files={"file": ("bad.mid", b"not a midi file", "audio/midi")},
        data={"start_ticks": "0"},
    )
    assert malformed.status_code == 422
    assert "invalid MIDI file" in malformed.text


def test_empty_canvas_english_lyric_import_infers_supported_language(tmp_path, monkeypatch):
    path = write_overlap_midi(tmp_path / "english-overlap.mid", lyric="la")
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="Empty canvas destination", ppq=480)
    store.save(project)

    with path.open("rb") as handle:
        response = client.post(
            f"/api/projects/{project.id}/import-vocal-midi",
            files={"file": ("english-overlap.mid", handle, "audio/midi")},
            data={"start_ticks": "0"},
        )
    assert response.status_code == 200, response.text
    saved = store.get(project.id)
    assert len(saved.tracks) == 1
    assert saved.tracks[0].language == "en"
    assert saved.tracks[0].notes[0].language == "en"
    assert [(note.lyric, note.language) for note in saved.tracks[0].notes] == [("la", "en"), ("-", None)]


def test_valid_midi_placement_error_is_not_mislabeled_invalid(tmp_path, monkeypatch):
    path = write_overlap_midi(tmp_path / "overlap.mid")
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="Occupied destination", ppq=480)
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL, notes=[Note(start_ticks=480, duration_ticks=240, pitch=67)]))
    store.save(project)

    with path.open("rb") as handle:
        response = client.post(
            f"/api/projects/{project.id}/import-vocal-midi",
            files={"file": ("overlap.mid", handle, "audio/midi")},
            data={"track_id": vocal.id, "start_ticks": "0"},
        )
    assert response.status_code == 422
    assert "overlaps existing" in response.text
    assert "invalid MIDI file" not in response.text


def write_japanese_midi(path: Path) -> Path:
    def vlq(value: int) -> bytes:
        parts = [value & 0x7F]
        value >>= 7
        while value:
            parts.insert(0, 0x80 | (value & 0x7F))
            value >>= 7
        return bytes(parts)

    lyric = "あ".encode()
    events = (
        b"\x00\xff\x05" + vlq(len(lyric)) + lyric
        + b"\x00\x90\x3c\x64"
        + vlq(480) + b"\x80\x3c\x40"
        + b"\x00\xff\x2f\x00"
    )
    path.write_bytes(b"MThd" + (6).to_bytes(4, "big") + (0).to_bytes(2, "big") + (1).to_bytes(2, "big") + (480).to_bytes(2, "big") + b"MTrk" + len(events).to_bytes(4, "big") + events)
    return path


def test_japanese_midi_imports_as_japanese_vocal_and_general_midi_is_not_blocked(tmp_path, monkeypatch):
    path = write_japanese_midi(tmp_path / "japanese.mid")
    general = import_midi(path, general_midi=True)
    assert len(general.tracks) == 1
    assert general.tracks[0].type == TrackType.MIDI

    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    project = Project(title="Japanese destination", ppq=480)
    store.save(project)
    with path.open("rb") as handle:
        response = client.post(
            f"/api/projects/{project.id}/import-vocal-midi",
            files={"file": ("japanese.mid", handle, "audio/midi")},
            data={"start_ticks": "0"},
        )
    assert response.status_code == 200, response.text
    imported = [t for t in response.json()["tracks"] if any(n["lyric"] == "あ" for n in t["notes"])]
    assert [t["language"] for t in imported] == ["ja"]


def test_import_vocal_midi_cli_and_mcp_atoms(tmp_path, monkeypatch):
    path = write_overlap_midi(tmp_path / "overlap.mid")

    cli_data = tmp_path / "cli-data"
    cli_store = ProjectStore(cli_data / "projects")
    cli_project = Project(title="CLI destination", ppq=480)
    cli_target = cli_project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    cli_store.save(cli_project)
    env = dict(__import__("os").environ)
    env["BDF_STUDIO_DATA_DIR"] = str(cli_data)
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-vocal-midi", cli_project.id, str(path), "--track", cli_target.id, "--start-ticks", "960", "--split-polyphony"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8",
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_payload = json.loads(cli.stdout)
    assert cli_payload["vocal_tracks_imported"] == 2
    saved_cli = ProjectStore(cli_data / "projects").get(cli_project.id)
    assert len(saved_cli.tracks) == 2
    assert saved_cli.tracks[0].notes[0].start_ticks == 1440
    assert saved_cli.tracks[1].notes[0].start_ticks == 1680

    mcp_store = ProjectStore(tmp_path / "mcp-data" / "projects")
    monkeypatch.setattr(mcp_module, "store", mcp_store)
    mcp_project = Project(title="MCP destination", ppq=480)
    mcp_store.save(mcp_project)
    mcp_payload = json.loads(mcp_module.import_vocal_midi_into_project(mcp_project.id, str(path), start_ticks=960, split_polyphony=True))
    assert mcp_payload["vocal_tracks_imported"] == 2
    saved_mcp = mcp_store.get(mcp_project.id)
    assert [track.name for track in saved_mcp.tracks] == ["Choir voice 1", "Choir voice 2"]
    assert saved_mcp.tracks[0].notes[0].start_ticks == 1440
    assert saved_mcp.tracks[1].notes[0].start_ticks == 1680
