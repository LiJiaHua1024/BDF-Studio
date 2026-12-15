import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.cli import json_payload
from bdf_studio.core.editing import set_automation_lane
from bdf_studio.core.models import AudioClip, Project, Track, TrackType, VideoClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import pool_root, record_pool_entry, resolve_pool_audio


def run_cli_raw(tmp_path, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=env,
        encoding="utf-8",
        capture_output=True,
    )


def run_cli(tmp_path, *args):
    result = run_cli_raw(tmp_path, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_cli_agent_editing_commands_roundtrip(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI edit")
    track_id = project["tracks"][0]["id"]
    notes = run_cli(
        tmp_path,
        "batch-add-notes",
        project["id"],
        track_id,
        json.dumps([
            {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你"},
            {"start_ticks": 480, "duration_ticks": 480, "pitch": 62, "lyric": "好"},
        ]),
    )
    assert len(notes) == 2
    updated = run_cli(tmp_path, "update-note", project["id"], track_id, notes[1]["id"], json.dumps({"pitch": 64}))
    assert updated["pitch"] == 64
    lane = run_cli(tmp_path, "set-expression", project["id"], track_id, "dynamic", json.dumps([{"ticks": 0, "value": 0.5}]))
    assert lane[0]["value"] == 0.5
    # Replacing the whole lane must also replace points previously migrated into
    # clip-local ownership, or the next effective render would contain stale points.
    lane = run_cli(tmp_path, "set-expression", project["id"], track_id, "dynamic", json.dumps([{"ticks": 0, "value": 0.7}]))
    assert lane[0]["value"] == 0.7
    lane = run_cli(tmp_path, "set-expression", project["id"], track_id, "dynamic", json.dumps([{"ticks": 0, "value": 0.5}]))
    assert lane[0]["value"] == 0.5
    breath = run_cli(tmp_path, "upsert-breath", project["id"], track_id, json.dumps({"start_ticks": 960, "duration_ticks": 120, "intensity": 1.5, "timbre": "soft"}))
    assert breath["timbre"] == "soft"

    media = tmp_path / "cli_clip.wav"
    sf.write(media, np.zeros(2400, dtype=np.float32), 24000)
    clip = run_cli(tmp_path, "upsert-clip", project["id"], track_id, json.dumps({"path": str(media), "start_ticks": 0, "duration_ticks": 480}))
    assert clip["path"] == str(media)
    tempo = run_cli(tmp_path, "set-tempo", project["id"], "--bpm", "130", "--points-json", json.dumps([{"ticks": 960, "bpm": 65}]))
    assert tempo["bpm"] == 130
    voice = run_cli(tmp_path, "assign-voice", project["id"], track_id, "voice_cli", "--reference-voice", str(media))
    assert voice["reference_voice_path"] == str(media)

    stored = ProjectStore(tmp_path / "projects").get(project["id"])
    stored_track = stored.track(track_id)
    assert stored_track.notes[1].pitch == 64
    effective_dynamic = stored_track.active_vocal_automation().dynamic
    assert [point.value for point in effective_dynamic] == [0.5]
    assert stored_track.breaths[0].intensity == 1.5
    assert stored_track.clips[0].label == ""
    assert stored.tempo_map[0].bpm == 65
    assert stored_track.voice_id == "voice_cli"


def test_long_inline_json_is_not_mistaken_for_a_path():
    raw = json.dumps([{"ticks": index * 480, "value": 0.5} for index in range(500)])
    assert len(raw) > 4096
    payload = json_payload(raw)
    assert len(payload) == 500 and payload[-1]["ticks"] == 499 * 480


def test_cli_media_sample_save_insert_and_occupied_video_lane_error(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("CLI media samples")
    audio_path = tmp_path / "sample_source.wav"
    sf.write(str(audio_path), (np.ones((24000, 1)) * 0.1).astype(np.float32), 24000)
    video_path = tmp_path / "sample_source.mp4"
    video_path.write_bytes(b"\x00" * 4096)
    audio_track = Track(name="bed", type=TrackType.AUDIO)
    audio_track.clips.append(AudioClip(path=str(audio_path), start_ticks=960, duration_ticks=1920, offset_ticks=240, label="bed"))
    project.tracks.append(audio_track)
    project.video_track.clip = VideoClip(path=str(video_path), start_ticks=0, duration_ticks=3840, duration_seconds=8.0, width=1920, height=1080, has_audio=True, label="intro")
    store.save(project)
    source_clip = audio_track.clips[0]

    audio_sample = run_cli(
        tmp_path,
        "save-audio-sample",
        project.id,
        source_clip.id,
        "--name",
        "percussive slice",
        "--tags",
        "drums,loop",
        "--start-ticks",
        "1440",
        "--end-ticks",
        "1920",
    )
    assert audio_sample["kind"] == "audio"
    assert audio_sample["duration_ticks"] == 480

    inserted_audio = run_cli(tmp_path, "insert-audio-sample", project.id, audio_sample["id"], "--start-ticks", "4800")
    assert inserted_audio["kind"] == "audio"
    assert inserted_audio["clip"]["start_ticks"] == 4800
    assert inserted_audio["clip"]["duration_ticks"] == 480
    assert inserted_audio["clip"]["offset_ticks"] == 720
    assert inserted_audio["track"]["type"] == "audio"
    stored = ProjectStore(tmp_path / "projects").get(project.id)
    inserted_track = next(track for track in stored.tracks if track.id == inserted_audio["track"]["id"])
    assert inserted_track.clips[-1].start_ticks == 4800

    video_sample = run_cli(tmp_path, "save-video-sample", project.id, "--name", "intro template", "--tags", "video")
    assert video_sample["kind"] == "video"
    assert video_sample["duration_seconds"] == pytest.approx(8.0)
    target = run_cli(tmp_path, "create-project", "--title", "video target")
    inserted_video = run_cli(tmp_path, "insert-video-sample", target["id"], video_sample["id"], "--start-ticks", "960")
    assert inserted_video["kind"] == "video"
    assert inserted_video["clip"]["start_ticks"] == 960
    assert inserted_video["clip"]["width"] == 1920

    occupied = run_cli_raw(tmp_path, "insert-video-sample", target["id"], video_sample["id"], "--start-ticks", "0")
    assert occupied.returncode == 2
    error = json.loads(occupied.stdout)
    assert error["type"] == "ValueError"
    assert "already holds a clip" in error["error"]
    stored_target = ProjectStore(tmp_path / "projects").get(target["id"])
    assert stored_target.video_track.clip is not None
    assert stored_target.video_track.clip.start_ticks == 960


def test_cli_sound_pool_list_rename_place_delete_without_regeneration(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("CLI sound pool")
    source = tmp_path / "generated_texture.wav"
    sf.write(str(source), (np.ones((12000, 1)) * 0.1).astype(np.float32), 24000)
    entry = record_pool_entry(tmp_path, project.id, source, {"prompt": "metal texture", "loop_ready": False})
    pool_audio = resolve_pool_audio(pool_root(tmp_path, project.id), entry["id"])

    listing = run_cli(tmp_path, "list-sound-pool", project.id)
    assert [item["id"] for item in listing["entries"]] == [entry["id"]]
    renamed = run_cli(tmp_path, "rename-sound-pool-entry", project.id, entry["id"], "--name", "renamed texture")
    assert renamed["entry"]["name"] == "renamed texture"

    placed = run_cli(tmp_path, "place-sound-pool-entry", project.id, entry["id"], "--start-ticks", "960")
    assert placed["entry"]["id"] == entry["id"]
    assert placed["clips"][0]["start_ticks"] == 960
    placed_path = Path(placed["clips"][0]["path"])
    assert placed_path.exists()
    assert placed_path != pool_audio
    assert placed_path.parent == tmp_path / "uploads"
    assert placed["clips"][0]["duration_ticks"] == 480
    stored = ProjectStore(tmp_path / "projects").get(project.id)
    assert stored.tracks[-1].clips[0].start_ticks == 960

    deleted = run_cli(tmp_path, "delete-sound-pool-entry", project.id, entry["id"])
    assert deleted["deleted"] is True
    assert run_cli(tmp_path, "list-sound-pool", project.id)["entries"] == []
    assert not pool_audio.exists()
    assert placed_path.exists(), "deleting pool history must not orphan the copied arrangement media"


def test_cli_mixer_bus_lifecycle_routing_validation_and_cleanup(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI buses")
    track_id = project["tracks"][0]["id"]

    bus_a = run_cli(tmp_path, "create-bus", project["id"], "--name", "Reverb", "--color", "#3aa98f")
    bus_b = run_cli(tmp_path, "create-bus", project["id"], "--name", "Downstream")
    assert bus_a["type"] == "bus"
    assert bus_a["name"] == "Reverb"
    assert bus_b["id"] != bus_a["id"]

    routed = run_cli(tmp_path, "update-track", project["id"], track_id, json.dumps({"output_target": bus_a["id"], "sends": []}))
    assert routed["output_target"] == bus_a["id"]
    nested = run_cli(
        tmp_path,
        "update-bus",
        project["id"],
        bus_a["id"],
        json.dumps({"output_target": bus_b["id"], "volume": 0.7, "pan": -0.2}),
    )
    assert nested["output_target"] == bus_b["id"]
    assert nested["volume"] == pytest.approx(0.7)

    cyclic = run_cli_raw(tmp_path, "update-bus", project["id"], bus_b["id"], json.dumps({"output_target": bus_a["id"]}))
    assert cyclic.returncode == 2
    error = json.loads(cyclic.stdout)
    assert error["type"] == "ValueError"
    assert "cycle" in error["error"]
    stored = ProjectStore(tmp_path / "projects").get(project["id"])
    assert stored.bus(bus_b["id"]).output_target == "master"

    deleted = run_cli(tmp_path, "delete-bus", project["id"], bus_a["id"])
    assert deleted["deleted"] is True
    assert [bus["id"] for bus in deleted["project"]["buses"]] == [bus_b["id"]]
    assert deleted["project"]["tracks"][0]["output_target"] == "master"
    stored = ProjectStore(tmp_path / "projects").get(project["id"])
    assert [bus.id for bus in stored.buses] == [bus_b["id"]]
    assert stored.track(track_id).output_target == "master"


def test_cli_project_duplicate_and_delete_roundtrip(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "Project ops")
    duplicate = run_cli(tmp_path, "duplicate-project", project["id"], "--title", "Project ops copy")
    assert duplicate["id"] != project["id"]
    assert duplicate["title"] == "Project ops copy"
    deleted = run_cli(tmp_path, "delete-project", duplicate["id"])
    assert deleted["deleted"] is True
    store = ProjectStore(tmp_path / "projects")
    assert not store.path_for(duplicate["id"]).exists()
    assert store.path_for(project["id"]).exists()


def test_cli_project_organization_and_duplicate_unpinned(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "Organize CLI")
    organized = run_cli(tmp_path, "organize-project", project["id"], "--pinned", "true", "--tags", "lead, lead, draft", "--folders", "songs, songs, demos")
    assert organized["metadata"]["pinned"] is True
    assert organized["metadata"]["tags"] == ["lead", "draft"]
    assert organized["metadata"]["folders"] == ["songs", "demos"]
    listing = ProjectStore(tmp_path / "projects").list()
    assert listing[0]["id"] == project["id"]
    assert listing[0]["pinned"] is True
    assert listing[0]["tags"] == ["lead", "draft"]
    assert listing[0]["folders"] == ["songs", "demos"]
    duplicate = run_cli(tmp_path, "duplicate-project", project["id"])
    assert duplicate["metadata"]["tags"] == ["lead", "draft"]
    assert duplicate["metadata"]["folders"] == ["songs", "demos"]
    assert duplicate["metadata"]["pinned"] is False


def test_cli_split_note_outputs_continuation(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI split")
    track_id = project["tracks"][0]["id"]
    notes = run_cli(tmp_path, "batch-add-notes", project["id"], track_id, '[{"start_ticks":0,"duration_ticks":480,"pitch":60,"lyric":"你"}]')
    payload = run_cli(tmp_path, "split-note", project["id"], track_id, notes[0]["id"], "240")
    assert payload["first"]["duration_ticks"] == 240
    assert payload["second"]["start_ticks"] == 240
    assert payload["second"]["lyric"] == "-"
    assert "continuation" in payload["second"]["techniques"]




def test_cli_insert_melisma_outputs_atomic_note_sequence(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI melisma")
    track_id = project["tracks"][0]["id"]
    notes = run_cli(tmp_path, "batch-add-notes", project["id"], track_id, '[{"start_ticks":0,"duration_ticks":960,"pitch":60,"lyric":"你"}]')
    payload = run_cli(tmp_path, "insert-melisma", project["id"], track_id, notes[0]["id"], "240", "240", "65")
    assert (payload["melisma"]["start_ticks"], payload["melisma"]["duration_ticks"], payload["melisma"]["pitch"], payload["melisma"]["lyric"]) == (240, 240, 65, "-")
    assert [(note["start_ticks"], note["duration_ticks"], note["pitch"], note["lyric"]) for note in payload["notes"]] == [
        (0, 240, 60, "你"),
        (240, 240, 65, "-"),
        (480, 480, 60, "-"),
    ]


def test_cli_ripple_delete_range_persists_cross_track_edit(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI ripple")
    track_id = project["tracks"][0]["id"]
    run_cli(tmp_path, "batch-add-notes", project["id"], track_id, json.dumps([
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 60, "lyric": "你"},
        {"start_ticks": 1440, "duration_ticks": 480, "pitch": 62, "lyric": "好"},
    ]))
    media = tmp_path / "ripple_clip.wav"
    sf.write(media, np.zeros(24000, dtype=np.float32), 24000)
    run_cli(tmp_path, "upsert-clip", project["id"], track_id, json.dumps({"path": str(media), "start_ticks": 0, "duration_ticks": 1920, "offset_ticks": 0}))

    result = run_cli(tmp_path, "ripple-delete-range", project["id"], "480", "960")
    assert result["ripple_ticks"] == 480
    stored = ProjectStore(tmp_path / "projects").get(project["id"])
    track = stored.track(track_id)
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [(0, 480, "你"), (960, 480, "好")]
    assert [(clip.start_ticks, clip.duration_ticks, clip.offset_ticks) for clip in track.clips] == [(0, 480, 0), (480, 960, 960)]


def test_mix_automation_lane_validation_and_ranges():
    project = Project(bpm=120)
    track = Track(name="Mix", type="vocal", language="zh")
    project.add_track(track)

    volume = set_automation_lane(project, track.id, "volume", [{"ticks": 480, "value": 1.2}])
    pan = set_automation_lane(project, track.id, "pan", [{"ticks": 480, "value": -0.75}])
    assert volume[0].value == pytest.approx(1.2)
    assert pan[0].value == pytest.approx(-0.75)
    with pytest.raises(ValueError, match="pan values"):
        set_automation_lane(project, track.id, "pan", [{"ticks": 480, "value": -1.01}])
    with pytest.raises(ValueError, match="volume values"):
        set_automation_lane(project, track.id, "volume", [{"ticks": 480, "value": 2.01}])
    from bdf_studio.core.models import VocalAutomation
    for lane, invalid in (("volume", 2.01), ("volume", float("nan")), ("pan", 1.01), ("pan", float("inf"))):
        with pytest.raises(ValueError, match=lane):
            VocalAutomation.model_validate({lane: [{"ticks": 0, "value": invalid, "curve": "linear"}]})
