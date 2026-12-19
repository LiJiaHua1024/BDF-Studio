import asyncio
import json
import math
import os
import shutil
import time
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

import mido
import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.handoff import (
    HandoffService,
    _validate_handoff_root_policy,
    export_handoff_package,
    prepare_clip_handoff,
    prepare_stems_handoff,
)
from bdf_studio.core.models import (
    AudioClip,
    MidiClip,
    MidiNote,
    Note,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
    VocalClip,
)


def write_tone(path: Path, sr=24000, seconds=1.0, amplitude=0.2):
    t = np.arange(int(sr * seconds)) / sr
    data = (np.sin(2 * np.pi * 440 * t) * amplitude).astype(np.float32)
    sf.write(path, np.column_stack([data, data]), sr, subtype="PCM_24")
    return path


def test_handoff_settings_validate_paths_and_roundtrip_atomically(tmp_path):
    service = HandoffService(tmp_path / "data")
    handoff = tmp_path / "daw handoff"
    handoff.mkdir()
    updated = service.update_settings({"enabled": True, "directory": str(handoff), "watch_enabled": True})
    assert updated["enabled"] is True
    assert updated["watch_enabled"] is True
    assert Path(updated["directory"]) == handoff.resolve()
    reloaded = HandoffService(tmp_path / "data").settings()
    assert reloaded["directory"] == str(handoff.resolve())
    assert not list((tmp_path / "data").glob("*.tmp"))

    for bad in ["relative/out", "https://example.invalid/out", str(tmp_path / "missing"), "\0bad"]:
        with pytest.raises(ValueError):
            service.update_settings({"directory": bad})
    file_path = tmp_path / "file.wav"
    write_tone(file_path, seconds=0.05)
    with pytest.raises(ValueError, match="directory"):
        service.update_settings({"directory": str(file_path)})
    with pytest.raises(ValueError, match="too broad|system-critical|home"):
        service.update_settings({"directory": str(Path.home())})
    home_parent = Path.home().resolve().parent
    if home_parent != home_parent.anchor and home_parent.exists():
        with pytest.raises(ValueError, match="home"):
            service.update_settings({"directory": str(home_parent)})
    with pytest.raises(ValueError, match="enabled requires"):
        HandoffService(tmp_path / "empty-data").update_settings({"enabled": True})


def test_handoff_package_contains_real_wav_midi_lrc_manifest_and_no_temp_residue(tmp_path):
    sr = 24000
    source = write_tone(tmp_path / "source.wav", sr=sr, seconds=0.5, amplitude=0.12)
    project = Project(title="Handoff Song", bpm=120)
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    accompaniment.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=480))
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vocal.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你好"))

    target = tmp_path / "handoff"
    target.mkdir()
    result = export_handoff_package(project, target)
    package_dir = Path(result["primary_path"])
    assert package_dir.is_dir()
    roles = {item["role"]: item for item in result["files"]}
    assert {"master_wav", "project_midi", "lyrics_lrc", "manifest"} == set(roles)
    wav_data, wav_sr = sf.read(roles["master_wav"]["path"], always_2d=True)
    assert wav_sr == 48000
    assert len(wav_data) > 1000
    assert float(np.max(np.abs(wav_data))) > 0.01

    midi = mido.MidiFile(roles["project_midi"]["path"])
    assert midi.ticks_per_beat == project.ppq
    assert any(message.type == "note_on" and getattr(message, "note", None) == 60 for track in midi.tracks for message in track)
    lrc = Path(roles["lyrics_lrc"]["path"]).read_text(encoding="utf-8")
    assert "[00:00.00]你好" in lrc
    manifest = json.loads(Path(roles["manifest"]["path"]).read_text(encoding="utf-8"))
    assert manifest["package_version"] == 1
    assert manifest["project_id"] == project.id
    assert manifest["truth_boundary"]
    for item in result["files"]:
        if item["role"] == "manifest":
            continue
        payload = Path(item["path"]).read_bytes()
        import hashlib
        assert hashlib.sha256(payload).hexdigest() == item["sha256"]
    assert not list(target.rglob("*.tmp"))


def test_handoff_stems_zip_is_real_archive_and_atomically_named(tmp_path):
    source = write_tone(tmp_path / "stem-source.wav", seconds=0.25, amplitude=0.1)
    project = Project(title="Stem Handoff", bpm=120)
    track = project.add_track(Track(name="Music", type=TrackType.ACCOMPANIMENT))
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=240))
    target = tmp_path / "handoff"
    target.mkdir()
    result = prepare_stems_handoff(project, target)
    output = Path(result["primary_path"])
    assert output.name == "Stem_Handoff_stems.zip"
    with zipfile.ZipFile(output) as archive:
        assert "01_Music.wav" in archive.namelist()
        assert "stems_manifest.json" in archive.namelist()
    assert result["files"][0]["size"] == output.stat().st_size
    assert not list(target.rglob("*.tmp"))


def test_audio_clip_handoff_exports_exact_visible_slice_gain_and_fade_without_mixer_processing(tmp_path):
    sr = 24000
    first_half = np.full((sr // 2, 2), 0.1, dtype=np.float32)
    second_half = np.full((sr // 2, 2), 0.2, dtype=np.float32)
    source = tmp_path / "clip-source.wav"
    sf.write(source, np.concatenate([first_half, second_half]), sr, subtype="PCM_24")
    project = Project(title="Clip Handoff", bpm=120)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO, volume=0.01))
    clip = AudioClip(path=str(source), start_ticks=480, duration_ticks=480, offset_ticks=480, fade_in_ticks=240, fade_out_ticks=240, gain_db=-6.0, label="Slice")
    track.clips.append(clip)
    target = tmp_path / "handoff"
    target.mkdir()

    result = prepare_clip_handoff(project, track.id, "audio", clip.id, target)
    output = Path(result["primary_path"])
    data, out_sr = sf.read(output, always_2d=True)
    assert out_sr == sr
    assert len(data) == sr // 2
    # Only the second half of the source is visible. Clip-edge fades and clip gain
    # are baked, while track volume and insert/master processing intentionally are not.
    gained = 0.2 * (10 ** (-6 / 20))
    assert abs(float(data[0, 0])) < gained * 0.02
    assert float(data[len(data) // 2, 0]) == pytest.approx(gained, rel=0.01)
    assert abs(float(data[-1, 0])) < gained * 0.02
    assert float(np.mean(data[:, 0])) < gained * 0.75
    metadata = json.loads(Path(result["metadata_path"]).read_text(encoding="utf-8"))
    assert metadata["kind"] == "audio_clip"
    assert metadata["includes"]["clip_gain"] is True
    assert metadata["includes"]["track_insert_effects"] is False
    assert metadata["source_clip_id"] == clip.id


def test_audio_clip_handoff_applies_visible_gain_manual_fades_and_overlap_envelope(tmp_path):
    handoff = tmp_path / "handoff"
    handoff.mkdir()
    project = Project(title="Clip Envelope", bpm=120)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    source = tmp_path / "constant.wav"
    constant = np.full((int(24000 * 1.2), 2), 0.8, dtype=np.float32)
    sf.write(source, constant, 24000, subtype="PCM_24")
    clip = AudioClip(
        path=str(source),
        start_ticks=0,
        duration_ticks=960,
        gain_db=20.0 * math.log10(0.5),
        fade_in_ticks=240,
        fade_out_ticks=120,
        label="Envelope Clip",
    )
    overlapping = AudioClip(path=str(source), start_ticks=720, duration_ticks=960, label="Overlapping Clip")
    track.clips.extend([clip, overlapping])

    artifact = prepare_clip_handoff(project, track.id, "audio", clip.id, handoff)
    exported, rate = sf.read(artifact["primary_path"])
    assert rate == 24000 and len(exported) == 24000
    source_data, _ = sf.read(str(source))

    def amp_at(seconds):
        return float(abs(exported[int(round(seconds * rate))][0]))

    def source_at(seconds):
        return float(abs(source_data[int(round(seconds * rate))][0]))

    assert amp_at(0.0) == pytest.approx(0.0, abs=1e-4)
    assert amp_at(0.1) == pytest.approx(source_at(0.1) * 0.5 * (0.1 / 0.25), rel=0.12)
    assert amp_at(0.5) == pytest.approx(source_at(0.5) * 0.5, rel=0.08)
    overlap_gain = math.cos((0.9 - 0.75) / 0.25 * math.pi / 2.0)
    fade_out_gain = 1.0 - ((0.9 - 0.875) / 0.125)
    assert amp_at(0.9) == pytest.approx(source_at(0.9) * 0.5 * overlap_gain * fade_out_gain, rel=0.12)


def test_midi_clip_handoff_exports_real_clip_notes_and_rendered_vocal_requires_existing_render(tmp_path):
    project = Project(title="Score Handoff", bpm=120)
    midi_track = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    clip = MidiClip(name="Hook", start_ticks=480, duration_ticks=480, notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=64, velocity=100)])
    midi_track.midi_clips.append(clip)
    target = tmp_path / "handoff"
    target.mkdir()
    result = prepare_clip_handoff(project, midi_track.id, "midi", clip.id, target)
    midi = mido.MidiFile(result["primary_path"])
    assert len(midi.tracks) == 2
    assert any(message.type == "note_on" and getattr(message, "note", None) == 64 for track in midi.tracks for message in track)
    assert any(getattr(message, "name", "") == "Keys" for track in midi.tracks for message in track)
    assert not any(getattr(message, "name", "") not in {"", "Keys"} for track in midi.tracks for message in track)
    clip.disabled = True
    disabled_result = prepare_clip_handoff(project, midi_track.id, "midi", clip.id, target)
    disabled_midi = mido.MidiFile(disabled_result["primary_path"])
    assert any(message.type == "note_on" and getattr(message, "note", None) == 64 for track in disabled_midi.tracks for message in track)
    clip.disabled = False

    vocal_track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vocal_clip = VocalClip(start_ticks=0, duration_ticks=480)
    vocal_track.vocal_clips.append(vocal_clip)
    with pytest.raises(ValueError, match="render"):
        prepare_clip_handoff(project, vocal_track.id, "vocal", vocal_clip.id, target)
    rendered = write_tone(tmp_path / "rendered-vocal.wav", seconds=0.2, amplitude=0.1)
    vocal_clip.render_path = str(rendered)
    copied = prepare_clip_handoff(project, vocal_track.id, "vocal", vocal_clip.id, target)
    assert Path(copied["primary_path"]).read_bytes() == rendered.read_bytes()
    assert "existing rendered PCM" in copied["truth_boundary"]

    from bdf_studio.core.handoff import prepare_rendered_vocal_track
    with pytest.raises(ValueError, match="no completed render"):
        prepare_rendered_vocal_track(project, vocal_track.id, target)
    vocal_track.render_path = str(rendered)
    track_copy = prepare_rendered_vocal_track(project, vocal_track.id, target)
    assert Path(track_copy["primary_path"]).read_bytes() == rendered.read_bytes()
    assert "does not rerender" in track_copy["truth_boundary"]


def test_video_clip_handoff_copies_source_without_baking_timeline_transforms(tmp_path):
    media = tmp_path / "source-video.mp4"
    media.write_bytes(b"real source media placeholder for copy semantics")
    project = Project(title="Video Handoff", bpm=120)
    from bdf_studio.core.models import VideoClip
    project.video_track.clip = VideoClip(path=str(media), start_ticks=480, duration_ticks=960, scale=1.7, offset_x=0.2, fade_in_ms=500, label="Take")
    target = tmp_path / "handoff"
    target.mkdir()
    result = prepare_clip_handoff(project, "", "video", project.video_track.clip.id, target)
    assert Path(result["primary_path"]).read_bytes() == media.read_bytes()
    assert "not baked" in result["truth_boundary"]
    metadata = json.loads(Path(result["metadata_path"]).read_text(encoding="utf-8"))
    assert metadata["kind"] == "video_clip_source"


def test_hotfolder_scan_baselines_existing_files_and_requires_stable_new_audio(tmp_path):
    handoff = tmp_path / "handoff"
    handoff.mkdir()
    existing = write_tone(handoff / "already-there.wav", seconds=0.05)
    events = []
    service = HandoffService(tmp_path / "data", event_callback=events.append, poll_interval_s=0.01, background_watcher=False)
    # Manual scanning is explicit and works even when background polling is off;
    # the watcher setting controls only automatic repeated scans.
    service.update_settings({"enabled": True, "directory": str(handoff), "watch_enabled": False})
    assert service.scan_once() == []
    assert events == []

    incoming = write_tone(handoff / "external take.wav", seconds=0.05)
    outside = write_tone(tmp_path / "outside-linked.wav", seconds=0.05)
    try:
        (handoff / "linked outside.wav").symlink_to(outside)
    except OSError:
        pass
    assert service.scan_once() == []
    assert events == []
    detected = service.scan_once()
    assert len(detected) == 1
    assert detected[0]["path"] == str(incoming.resolve())
    assert events and events[-1]["type"] == "external_audio"
    assert events[-1]["payload"]["file_name"] == "external take.wav"
    # Already-seen files do not flood later scans; unsupported and hidden temp files are ignored.
    assert service.scan_once() == []
    write_tone(handoff / ".partial.wav", seconds=0.05)
    (handoff / "notes.txt").write_text("not audio", encoding="utf-8")
    outgoing = write_tone(handoff / "openace artifact.wav", seconds=0.05)
    outgoing_stat = outgoing.stat()
    (handoff / "openace artifact.handoff.json").write_text(json.dumps({"output_file": {"file_name": outgoing.name, "size": outgoing_stat.st_size, "mtime_ns": outgoing_stat.st_mtime_ns}}), encoding="utf-8")
    package_dir = handoff / "project_handoff"
    package_dir.mkdir()
    package_master = write_tone(package_dir / "master.wav", seconds=0.05)
    package_stat = package_master.stat()
    (package_dir / "handoff_manifest.json").write_text(json.dumps({"files": [{"file_name": package_master.name, "size": package_stat.st_size, "mtime_ns": package_stat.st_mtime_ns}]}), encoding="utf-8")
    assert service.scan_once() == []
    assert outgoing.exists()

    # The marker suppresses only the exact unmodified OpenACE output. If another
    # DAW overwrites that file, the changed size/mtime is truthfully surfaced
    # after the same stability confirmation as any other external audio.
    with outgoing.open("ab") as handle:
        handle.write(b"external overwrite")
    assert service.scan_once() == []
    overwritten = service.scan_once()
    assert [row["path"] for row in overwritten] == [str(outgoing.resolve())]

    status = service.status()
    assert status["recent_hotfolder"] and status["recent_hotfolder"][0]["path"] == str(incoming.resolve())
    existing.unlink()


def test_render_and_export_mirroring_are_stable_atomic_and_whitelisted(tmp_path):
    handoff = tmp_path / "handoff"
    handoff.mkdir()
    output = write_tone(tmp_path / "vocal-output.wav", seconds=0.1, amplitude=0.1)
    project = Project(title="Mirror Me", bpm=120)
    track = project.add_track(Track(name="Lead Vocal", type=TrackType.VOCAL))
    service = HandoffService(tmp_path / "data", background_watcher=False)
    service.update_settings({"enabled": True, "directory": str(handoff), "auto_mirror_renders": True, "watch_enabled": True})
    assert service.scan_once() == []
    job = RenderJob(project_id=project.id, mode=RenderMode.SVS_SCORE, track_id=track.id, status=RenderJobStatus.COMPLETED, output_path=str(output), progress=1.0)
    mirrored = service.mirror_completed_render(job, project)
    assert mirrored is not None
    target = Path(mirrored["primary_path"])
    assert target.name == "Mirror_Me_Lead_Vocal_latest_vocal.wav"
    assert target.read_bytes() == output.read_bytes()
    # Re-publication of the same completed output is idempotent.
    assert service.mirror_completed_render(job, project) is None

    job.mode = RenderMode.SOUND_GENERATE
    assert service.mirror_completed_render(job, project) is None
    export_source = write_tone(tmp_path / "master-export.wav", seconds=0.1, amplitude=0.1)
    exported = service.mirror_export_file(project, export_source, "wav")
    assert exported is not None
    assert Path(exported["primary_path"]).name == "Mirror_Me_master.wav"
    # Exact unmodified mirrored outputs are recognized as OpenACE-written artifacts,
    # not as newly arriving external audio, even across repeated stability passes.
    assert service.scan_once() == []
    assert service.scan_once() == []
    assert not list(handoff.rglob("*.tmp"))


def test_render_mirror_failure_is_isolated_and_reported_as_handoff_event(tmp_path, monkeypatch):
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    handoff = tmp_path / "handoff"
    handoff.mkdir()
    service = HandoffService(tmp_path / "data")
    service.update_settings({"enabled": True, "directory": str(handoff), "auto_mirror_renders": True})
    monkeypatch.setattr(app_module, "handoff_service", service)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("Mirror Failure")
    track = project.tracks[0]
    track.type = TrackType.VOCAL
    project.save(store.path_for(project.id))
    job = RenderJob(project_id=project.id, mode=RenderMode.SVS_SCORE, track_id=track.id, status=RenderJobStatus.COMPLETED, output_path=str(tmp_path / "missing.wav"), progress=1.0)
    app_module._mirror_completed_render_job(job)
    deadline = time.time() + 3
    while time.time() < deadline and not any(event["type"] == "handoff_error" for event in service.status()["events"]):
        time.sleep(0.02)
    status = service.status()
    errors = [event for event in status["events"] if event["type"] == "handoff_error"]
    assert errors and errors[-1]["payload"]["operation"] == "mirror_render"
    assert not list(handoff.iterdir())

    valid_output = write_tone(tmp_path / "completed.wav", seconds=0.05, amplitude=0.1)
    job.output_path = str(valid_output)
    app_module._mirror_completed_render_job(job)
    deadline = time.time() + 3
    while time.time() < deadline and not list(handoff.glob("*latest_vocal.wav")):
        time.sleep(0.02)
    mirrored = next(handoff.glob("*latest_vocal.wav"))
    assert mirrored.read_bytes() == valid_output.read_bytes()

    export_source = write_tone(tmp_path / "normal-export.wav", seconds=0.05, amplitude=0.1)
    app_module._mirror_export_to_handoff(project.id, "wav", export_source)
    assert (handoff / "Mirror_Failure_master.wav").read_bytes() == export_source.read_bytes()
    app_module._mirror_export_to_handoff(project.id, "wav", tmp_path / "missing-export.wav")
    status = service.status()
    errors = [event for event in status["events"] if event["type"] == "handoff_error"]
    assert any(event["payload"]["operation"] == "mirror_export" for event in errors)


def test_cli_and_mcp_render_mirror_callbacks_emit_truthful_payloads(tmp_path, monkeypatch):
    handoff = tmp_path / "render handoff"
    handoff.mkdir()
    output = write_tone(tmp_path / "agent-render.wav", seconds=0.08, amplitude=0.1)

    import bdf_studio.cli as cli
    monkeypatch.setattr(cli, "DATA", tmp_path / "cli-data")
    cli_store, cli_service = cli.services()
    cli_handoff = cli.handoff_service()
    cli_handoff.update_settings({"enabled": True, "directory": str(handoff), "auto_mirror_renders": True})
    cli_project = cli_store.create("CLI Render Mirror")
    cli_track = cli_project.tracks[0]
    cli_track.type = TrackType.VOCAL
    cli_project.save(cli_store.path_for(cli_project.id))
    cli_job = RenderJob(project_id=cli_project.id, mode=RenderMode.SVS_SCORE, track_id=cli_track.id, status=RenderJobStatus.COMPLETED, output_path=str(output), progress=1.0)
    cli_service.completed_render_output_callback(cli_job)
    cli_payload = cli.render_job_payload(cli_job, cli_service)
    assert cli_payload["handoff_mirror"]["ok"] is True
    cli_mirror = Path(cli_payload["handoff_mirror"]["artifact"]["primary_path"])
    assert cli_mirror.read_bytes() == output.read_bytes()

    import bdf_studio.mcp_server as mcp_server
    from bdf_studio.core.project_store import ProjectStore
    mcp_handoff_service = HandoffService(tmp_path / "mcp-render-data")
    mcp_handoff_service.update_settings({"enabled": True, "directory": str(handoff), "auto_mirror_renders": True})
    monkeypatch.setattr(mcp_server, "handoff_service", mcp_handoff_service)
    mcp_store = ProjectStore(tmp_path / "mcp-render-projects")
    monkeypatch.setattr(mcp_server, "store", mcp_store)
    mcp_server.render_handoff_mirrors.clear()
    mcp_project = mcp_store.create("MCP Render Mirror")
    mcp_track = mcp_project.tracks[0]
    mcp_track.type = TrackType.VOCAL
    mcp_project.save(mcp_store.path_for(mcp_project.id))
    mcp_job = RenderJob(project_id=mcp_project.id, mode=RenderMode.SVC, track_id=mcp_track.id, status=RenderJobStatus.COMPLETED, output_path=str(output), progress=1.0)
    mcp_server._mirror_completed_render_job(mcp_job)
    mcp_payload = asyncio.run(mcp_server.render_job_payload(mcp_job))
    assert mcp_payload["handoff_mirror"]["ok"] is True
    assert Path(mcp_payload["handoff_mirror"]["artifact"]["primary_path"]).read_bytes() == output.read_bytes()


def test_invalid_hotfolder_scan_errors_are_truthful_but_rate_limited(tmp_path):
    service = HandoffService(tmp_path / "data")
    handoff = tmp_path / "handoff"
    handoff.mkdir()
    service.update_settings({"enabled": True, "directory": str(handoff), "watch_enabled": True})
    handoff.rmdir()
    assert service.scan_once() == []
    with pytest.raises(ValueError, match="does not exist"):
        service.scan_once(strict=True)
    assert service.scan_once() == []
    errors = [event for event in service.status()["events"] if event["type"] == "handoff_error" and event["payload"]["operation"] == "scan"]
    assert len(errors) == 1
    assert "does not exist" in errors[0]["payload"]["error"]


def test_handoff_file_containment_rejects_outside_paths(tmp_path):
    handoff = tmp_path / "handoff"
    handoff.mkdir()
    inside = write_tone(handoff / "inside.wav", seconds=0.05)
    outside = write_tone(tmp_path / "outside.wav", seconds=0.05)
    service = HandoffService(tmp_path / "data")
    service.update_settings({"enabled": True, "directory": str(handoff)})
    assert service.validate_file_in_directory(str(inside)) == inside.resolve()
    with pytest.raises(ValueError, match="inside the configured handoff"):
        service.validate_file_in_directory(str(outside))
    with pytest.raises(ValueError):
        service.validate_file_in_directory(str(handoff))


def test_handoff_api_settings_package_clip_and_file_containment(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    service = HandoffService(tmp_path / "data")
    monkeypatch.setattr(app_module, "handoff_service", service)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("API Handoff")
    source = write_tone(tmp_path / "api-source.wav", seconds=0.25, amplitude=0.1)
    track = project.tracks[0]
    track.type = TrackType.AUDIO
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=240, label="API Clip")
    track.clips.append(clip)
    project.save(store.path_for(project.id))
    handoff = tmp_path / "api handoff"
    handoff.mkdir()
    client = TestClient(app_module.app)

    invalid = client.put("/api/handoff/settings", json={"directory": "relative/path"})
    assert invalid.status_code == 422
    configured = client.put("/api/handoff/settings", json={"enabled": True, "directory": str(handoff), "watch_enabled": True})
    assert configured.status_code == 200, configured.text
    assert configured.json()["settings"]["enabled"] is True

    clip_result = client.post("/api/handoff/clip", json={"project_id": project.id, "track_id": track.id, "kind": "audio", "clip_id": clip.id})
    assert clip_result.status_code == 200, clip_result.text
    payload = clip_result.json()
    assert Path(payload["primary_path"]).is_file()
    download = client.get("/api/handoff/file", params={"path": payload["primary_path"]})
    assert download.status_code == 200
    assert len(download.content) > 44
    outside = client.get("/api/handoff/file", params={"path": str(source)})
    assert outside.status_code == 422
    status = client.get("/api/handoff/status")
    assert status.status_code == 200
    assert status.json()["settings"]["directory"] == str(handoff.resolve())
    internal_sync = client.post("/api/internal/handoff-settings-updated")
    assert internal_sync.status_code == 200
    assert internal_sync.json()["status"]["settings"]["directory"] == str(handoff.resolve())
    shutil.rmtree(handoff)
    missing_scan = client.post("/api/handoff/scan")
    assert missing_scan.status_code == 422
    assert "does not exist" in missing_scan.text


def test_desktop_folder_dialog_uses_pywebview_folder_mode(monkeypatch):
    from bdf_studio.desktop import DesktopWindowManager

    manager = DesktopWindowManager.__new__(DesktopWindowManager)
    calls = []

    class Window:
        def create_file_dialog(self, dialog_type, **kwargs):
            calls.append((dialog_type, kwargs))
            return ["/tmp/handoff"]

    with monkeypatch.context() as patch:
        patch.setattr("bdf_studio.desktop._invoke_file_dialog_on_gui_thread", lambda *args, **kwargs: (False, None))
        result = DesktopWindowManager.open_folder_dialog(manager, {}, window=Window())
    assert result["ok"] is True and result["path"] == "/tmp/handoff"
    assert calls and calls[0][0] == 20


def test_handoff_cli_configure_status_scan_and_clip_atom(tmp_path):
    data = tmp_path / "cli-data"
    handoff = tmp_path / "cli handoff"
    handoff.mkdir()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    import subprocess
    import sys

    def run(*args):
        completed = subprocess.run([sys.executable, "-m", "bdf_studio.cli", *args], cwd=Path(__file__).resolve().parent.parent, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert completed.returncode == 0, completed.stderr + completed.stdout
        return json.loads(completed.stdout)

    configured = run("handoff", "configure", "--path", str(handoff), "--enable", "--watch")
    assert configured["settings"]["enabled"] is True
    status = run("handoff", "status")
    assert status["settings"]["directory"] == str(handoff.resolve())

    baseline = run("handoff", "scan")
    assert baseline["detected"] == []
    incoming = write_tone(handoff / "cli incoming.wav", seconds=0.05)
    first = run("handoff", "scan")
    assert first["detected"] == []
    second = run("handoff", "scan")
    assert second["detected"] and second["detected"][0]["path"] == str(incoming.resolve())

    from bdf_studio.core.project_store import ProjectStore
    store = ProjectStore(data / "projects")
    project = store.create("CLI Handoff")
    source = write_tone(tmp_path / "cli-source.wav", seconds=0.5, amplitude=0.1)
    track = project.tracks[0]
    track.type = TrackType.AUDIO
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=480, label="CLI Clip")
    track.clips.append(clip)
    project.save(store.path_for(project.id))
    prepared = run("handoff", "clip", project.id, track.id, "audio", clip.id)
    assert Path(prepared["primary_path"]).is_file()

    export_target = tmp_path / "cli-export.wav"
    exported = run("export", project.id, "wav", str(export_target))
    assert exported["bytes"] == export_target.stat().st_size
    assert exported["handoff_mirror"]["ok"] is True
    mirrored = handoff / "CLI_Handoff_master.wav"
    assert mirrored.read_bytes() == export_target.read_bytes()


def test_handoff_mcp_status_configure_and_clip_atoms(tmp_path, monkeypatch):
    import bdf_studio.mcp_server as mcp_server
    from bdf_studio.core.project_store import ProjectStore

    service = HandoffService(tmp_path / "mcp-data")
    monkeypatch.setattr(mcp_server, "handoff_service", service)
    store = ProjectStore(tmp_path / "mcp-projects")
    monkeypatch.setattr(mcp_server, "store", store)
    handoff = tmp_path / "mcp handoff"
    handoff.mkdir()
    configured = json.loads(mcp_server.configure_handoff(directory=str(handoff), enabled=True, watch_enabled=True))
    assert configured["settings"]["enabled"] is True

    project = store.create("MCP Handoff")
    source = write_tone(tmp_path / "mcp-source.wav", seconds=0.5, amplitude=0.1)
    track = project.tracks[0]
    track.type = TrackType.AUDIO
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=480, label="MCP Clip")
    track.clips.append(clip)
    project.save(store.path_for(project.id))
    payload = json.loads(mcp_server.prepare_handoff_clip(project.id, track.id, "audio", clip.id))
    assert Path(payload["primary_path"]).is_file()
    export_target = tmp_path / "mcp-export.wav"
    mcp_export = json.loads(mcp_server.export_project(project.id, "wav", str(export_target)))
    assert mcp_export["handoff_mirror"]["ok"] is True
    assert (handoff / "MCP_Handoff_master.wav").read_bytes() == export_target.read_bytes()
    status = json.loads(mcp_server.handoff_status())
    assert status["settings"]["directory"] == str(handoff.resolve())


def test_handoff_root_policy_allows_windows_c_subfolders_and_blocks_roots_and_system_dirs():
    win_home = PureWindowsPath(r"C:\Users\Alice")
    for allowed in (
        PureWindowsPath(r"C:\Users\Alice\OpenACE_Handoff"),
        PureWindowsPath(r"C:\Projects\DAW_Handoff"),
        PureWindowsPath(r"D:\Handoff"),
    ):
        _validate_handoff_root_policy(allowed, win_home, is_windows=True, env={})

    for blocked in (
        PureWindowsPath("C:/"),
        PureWindowsPath("D:/"),
        PureWindowsPath(r"C:\Windows"),
        PureWindowsPath(r"C:\Windows\System32"),
        PureWindowsPath(r"C:\Program Files\DAW"),
        PureWindowsPath(r"C:\Program Files (x86)\DAW"),
        PureWindowsPath(r"C:\Users\Alice"),
        PureWindowsPath(r"C:\Users"),
    ):
        with pytest.raises(ValueError, match="filesystem root|system-critical|home"):
            _validate_handoff_root_policy(blocked, win_home, is_windows=True, env={})

    posix_home = PurePosixPath("/home/alice")
    for blocked in (
        PurePosixPath("/"),
        PurePosixPath("/etc/openace"),
        PurePosixPath("/var/log/openace"),
    ):
        with pytest.raises(ValueError, match="filesystem root|system-critical"):
            _validate_handoff_root_policy(blocked, posix_home, is_windows=False, is_darwin=True)

    for allowed in (
        PurePosixPath("/private/var/folders/ab/openace-handoff"),
        PurePosixPath("/var/tmp/openace-handoff"),
    ):
        _validate_handoff_root_policy(allowed, posix_home, is_windows=False, is_darwin=True)
