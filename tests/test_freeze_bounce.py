import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.bounce import bounce_track_in_place
from bdf_studio.core.editing import update_track
from bdf_studio.core.freeze import frozen_track_is_fresh
from bdf_studio.core.freeze_ops import freeze_track, unfreeze_track
from bdf_studio.core.models import (
    AudioClip,
    BusTrack,
    EffectInstance,
    EnvelopePoint,
    MidiClip,
    MidiNote,
    Note,
    Project,
    SendRoute,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.exporters.master import export_master_wav, export_stems_zip


def midi_project(note_pitch=69):
    project = Project(title="Freeze bounce", bpm=120)
    track = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    track.midi_clips.append(MidiClip(
        start_ticks=0,
        duration_ticks=960,
        notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=note_pitch, velocity=104)],
    ))
    return project, track


def capture_master(project, output_path, monkeypatch, sample_rate=48000):
    captured = {}

    def capture(samples, path, rate):
        captured["samples"] = samples.copy()
        return path

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(project, output_path, sample_rate=sample_rate)
    return captured["samples"]


def steady_rms(samples):
    midpoint = len(samples) // 2
    return float(np.sqrt(np.mean(samples[midpoint:] ** 2)))


def test_freeze_schema_is_additive_and_roundtrips():
    project = Project(title="legacy")
    track = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    assert track.frozen is None
    restored = Project.load_json(project.dump_json())
    assert restored.tracks[0].frozen is None


def test_freeze_bakes_effects_once_and_mixer_remains_live(tmp_path, monkeypatch):
    project, track = midi_project()
    track.effects.append(EffectInstance(type="little_reverb"))
    track.volume = 0.5
    bus = BusTrack(name="Frozen Send", volume=0.65)
    project.buses.append(bus)
    track.sends.append(SendRoute(target_bus_id=bus.id, level=0.4))
    before = capture_master(project, tmp_path / "before.wav", monkeypatch)

    frozen_track, clip, output = freeze_track(project, track.id, tmp_path)
    assert output.exists()
    assert sf.info(str(output)).subtype == "PCM_24"
    assert clip.id == frozen_track.frozen.audio_clip_id
    assert frozen_track.frozen.sample_rate == 48000
    assert frozen_track_is_fresh(project, frozen_track)

    after = capture_master(project, tmp_path / "after.wav", monkeypatch)
    assert len(after) == len(before)
    assert np.allclose(after, before, atol=3e-5)

    # The fader was not baked: changing it after freeze still scales the cached PCM once.
    update_track(project, track.id, {"volume": 0.25})
    quieter = capture_master(project, tmp_path / "quieter.wav", monkeypatch)
    assert steady_rms(quieter) == pytest.approx(steady_rms(after) * 0.5, rel=0.03)


def test_dry_mono_midi_freeze_preserves_center_pan_level_in_master_export(tmp_path, monkeypatch):
    from bdf_studio.engines.fluidsynth import FluidSynthUnavailable

    def unavailable(*_args, **_kwargs):
        raise FluidSynthUnavailable("forced fallback")

    monkeypatch.setattr("bdf_studio.engines.fluidsynth.render_midi_clip", unavailable)
    project, track = midi_project()
    before = capture_master(project, tmp_path / "mono-before.wav", monkeypatch)
    freeze_track(project, track.id, tmp_path / "freeze-cache")
    after = capture_master(project, tmp_path / "mono-after.wav", monkeypatch)
    assert np.allclose(before, after, atol=3e-5)


def test_frozen_track_stem_export_matches_pre_freeze_live_source(tmp_path):
    project, track = midi_project()
    export_stems_zip(project, tmp_path / "before-stems.zip")
    freeze_track(project, track.id, tmp_path / "freeze-cache")
    export_stems_zip(project, tmp_path / "after-stems.zip")

    def first_stem(path):
        with zipfile.ZipFile(path) as archive:
            name = next(item for item in archive.namelist() if item.endswith(".wav"))
            target = tmp_path / f"extract-{path.stem}.wav"
            target.write_bytes(archive.read(name))
            return sf.read(target, always_2d=True)[0]

    assert np.allclose(first_stem(tmp_path / "before-stems.zip"), first_stem(tmp_path / "after-stems.zip"), atol=3e-5)


def test_freeze_lock_validation_allows_mixer_and_rejects_source_mutation(tmp_path):
    project, track = midi_project()
    freeze_track(project, track.id, tmp_path)
    path = tmp_path / "project.json"
    project.save(path)

    track.volume = 0.2
    track.pan = -0.4
    track.automation.volume.append(EnvelopePoint(ticks=0, value=0.4))
    project.save(path)

    track.midi_clips[0].notes[0].pitch += 1
    with pytest.raises(ValueError, match="frozen"):
        project.save(path)
    track.midi_clips[0].notes[0].pitch -= 1
    project.save(path)

    track.effects.append(EffectInstance(type="little_reverb"))
    with pytest.raises(ValueError, match="frozen"):
        project.save(path)


def test_freeze_tempo_context_stale_and_unfreeze_restores_editing(tmp_path):
    project, track = midi_project()
    frozen_track, clip, _output = freeze_track(project, track.id, tmp_path)
    assert frozen_track_is_fresh(project, frozen_track)
    project.bpm = 90
    assert not frozen_track_is_fresh(project, frozen_track)
    project.bpm = 120
    assert frozen_track_is_fresh(project, frozen_track)
    project.room_size = "church_30"
    assert not frozen_track_is_fresh(project, frozen_track)

    restored = unfreeze_track(project, track.id)
    assert restored.frozen is None
    assert all(item.id != clip.id for item in restored.clips)
    assert len(restored.midi_clips) == 1
    path = tmp_path / "project.json"
    restored.midi_clips[0].notes[0].pitch += 2
    project.save(path)


def test_stale_freeze_export_falls_back_to_exact_live_source_path(tmp_path, monkeypatch):
    project, track = midi_project()
    freeze_track(project, track.id, tmp_path)
    project.bpm = 90
    assert not frozen_track_is_fresh(project, track)

    stale = capture_master(project, tmp_path / "stale.wav", monkeypatch)
    unfreeze_track(project, track.id)
    live = capture_master(project, tmp_path / "live.wav", monkeypatch)
    assert np.allclose(stale, live, atol=3e-5)


def test_unreadable_freeze_cache_export_falls_back_to_live_source(tmp_path, monkeypatch):
    project, track = midi_project()
    _frozen, clip, output = freeze_track(project, track.id, tmp_path)
    output.write_bytes(b"not a valid wav")

    frozen_path = capture_master(project, tmp_path / "corrupt-cache.wav", monkeypatch)
    unfreeze_track(project, track.id)
    live = capture_master(project, tmp_path / "live-corrupt.wav", monkeypatch)
    assert np.allclose(frozen_path, live, atol=3e-5)
    assert clip.path == str(output)


def test_vocal_freeze_and_bounce_require_fresh_neural_render(tmp_path):
    project = Project(title="Neural readiness", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=69, lyric="la"))

    with pytest.raises(ValueError, match="render the current vocal track before freezing"):
        freeze_track(project, track.id, tmp_path)
    with pytest.raises(ValueError, match="render the current vocal track before freezing"):
        bounce_track_in_place(project, track.id, tmp_path)


def test_vocal_selected_clip_and_ai_track_freeze_with_fresh_neural_renders(tmp_path):
    from bdf_studio.core.render_fingerprint import (
        instrument_render_input_hash,
        vocal_render_input_hash,
    )

    sample_rate = 48000
    t = np.arange(sample_rate, dtype=np.float32) / sample_rate
    render_samples = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)

    vocal_project = Project(title="Vocal freeze", bpm=120)
    vocal_track = vocal_project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vocal_clip = VocalClip(start_ticks=0, duration_ticks=960)
    vocal_track.vocal_clips.append(vocal_clip)
    vocal_track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=69, lyric="la", clip_id=vocal_clip.id))
    vocal_render = tmp_path / "vocal-render.wav"
    sf.write(vocal_render, render_samples, sample_rate)
    vocal_track.render_path = str(vocal_render)
    vocal_track.render_fingerprint = vocal_render_input_hash(vocal_project, vocal_track)

    frozen_vocal, _cache_clip, freeze_output = freeze_track(vocal_project, vocal_track.id, tmp_path / "vocal-freeze")
    assert freeze_output.exists()
    assert frozen_track_is_fresh(vocal_project, frozen_vocal)
    unfreeze_track(vocal_project, vocal_track.id)
    _source, _destination, bounced_clip, bounce_output = bounce_track_in_place(
        vocal_project,
        vocal_track.id,
        tmp_path / "vocal-bounce",
        clip_id=vocal_clip.id,
        destination="replace",
    )
    assert bounce_output.exists()
    assert bounced_clip.duration_ticks == 960
    assert vocal_track.notes == []
    assert vocal_track.vocal_clips == []

    ai_project = Project(title="AI freeze", bpm=120)
    ai_track = ai_project.add_track(Track(name="Violin", type=TrackType.AI_INSTRUMENT, instrument_name="violin", instrument_backend="midi-ddsp"))
    ai_track.midi_clips.append(MidiClip(start_ticks=0, duration_ticks=960, notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=69, velocity=100)]))
    ai_render = tmp_path / "ai-render.wav"
    sf.write(ai_render, render_samples, sample_rate)
    ai_track.render_path = str(ai_render)
    ai_track.render_fingerprint = instrument_render_input_hash(ai_project, ai_track)

    frozen_ai, _ai_cache_clip, ai_freeze_output = freeze_track(ai_project, ai_track.id, tmp_path / "ai-freeze")
    assert ai_freeze_output.exists()
    assert frozen_track_is_fresh(ai_project, frozen_ai)


def test_bounce_selected_midi_clip_replace_removes_source_and_writes_finite_pcm(tmp_path):
    project, track = midi_project()
    clip_id = track.midi_clips[0].id
    source_track, destination_track, clip, output = bounce_track_in_place(project, track.id, tmp_path, clip_id=clip_id, destination="replace")
    assert source_track.id == destination_track.id
    assert destination_track.midi_clips == []
    assert len(destination_track.clips) == 1
    assert clip.duration_ticks == 960
    assert output.exists()
    audio, rate = sf.read(output, always_2d=True)
    assert rate == 48000
    assert len(audio) == int(round(project.ticks_to_seconds(960) * 48000))
    assert np.isfinite(audio).all()
    assert np.max(np.abs(audio)) > 1e-4
    assert "track_insert_effects" in clip.processing_history[0]["not_baked"]


def test_bounce_audio_clip_bakes_clip_gain_but_not_track_fader(tmp_path):
    project = Project(title="Audio bounce", bpm=120)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO, volume=0.25))
    source_path = tmp_path / "source.wav"
    t = np.arange(48000, dtype=np.float32) / 48000.0
    samples = (0.4 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    sf.write(source_path, samples, 48000)
    source_clip = AudioClip(path=str(source_path), start_ticks=0, duration_ticks=960, gain_db=-6.0)
    track.clips.append(source_clip)

    _source, _destination, clip, output = bounce_track_in_place(project, track.id, tmp_path, clip_id=source_clip.id, destination="replace")

    bounced, rate = sf.read(output, always_2d=True)
    assert rate == 48000
    assert sf.info(str(output)).channels == 1
    assert len(bounced) == 48000
    source_rms = float(np.sqrt(np.mean(samples ** 2)))
    bounced_rms = float(np.sqrt(np.mean(bounced ** 2)))
    # Clip gain is source-level and prints; the downstream track fader must not.
    assert bounced_rms / source_rms == pytest.approx(10 ** (-6 / 20), rel=0.03)
    assert bounced_rms / source_rms > 0.3
    assert clip.processing_history[0]["not_baked"]


def test_bounce_mono_audio_replace_preserves_center_pan_level_in_master_export(tmp_path, monkeypatch):
    project = Project(title="Mono bounce parity", bpm=120)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    source_path = tmp_path / "mono-source.wav"
    t = np.arange(48000, dtype=np.float32) / 48000.0
    sf.write(source_path, (0.3 * np.sin(2 * np.pi * 330 * t)).astype(np.float32), 48000)
    source_clip = AudioClip(path=str(source_path), start_ticks=0, duration_ticks=960)
    track.clips.append(source_clip)

    before = capture_master(project, tmp_path / "bounce-before.wav", monkeypatch)
    bounce_track_in_place(project, track.id, tmp_path / "bounce-cache", clip_id=source_clip.id, destination="replace")
    after = capture_master(project, tmp_path / "bounce-after.wav", monkeypatch)
    assert np.allclose(before, after, atol=3e-5)


def test_bounce_replace_leaves_insert_effects_live_without_double_printing(tmp_path, monkeypatch):
    project, track = midi_project()
    track.effects.append(EffectInstance(type="little_reverb"))
    before = capture_master(project, tmp_path / "fx-before.wav", monkeypatch)
    bounce_track_in_place(project, track.id, tmp_path / "bounce-cache", destination="replace")
    assert len(track.effects) == 1
    after = capture_master(project, tmp_path / "fx-after.wav", monkeypatch)
    assert np.allclose(before, after, atol=3e-5)


def test_bounce_whole_track_to_new_audio_track_copies_live_mix_chain(tmp_path):
    project, track = midi_project()
    track.volume = 0.35
    track.pan = 0.25
    track.solo = True
    track.effects.append(EffectInstance(type="little_reverb"))
    source_track, destination_track, clip, output = bounce_track_in_place(project, track.id, tmp_path, destination="new_track")
    assert output.exists()
    assert len(project.tracks) == 2
    assert project.tracks[1].id == destination_track.id
    assert destination_track.type == TrackType.AUDIO
    assert len(destination_track.clips) == 1
    assert destination_track.volume == pytest.approx(0.35)
    assert destination_track.pan == pytest.approx(0.25)
    assert destination_track.solo is True
    assert len(destination_track.effects) == 1
    assert destination_track.effects[0].id != track.effects[0].id
    assert source_track.midi_clips == []
    assert clip.start_ticks == 0


def test_bounce_frozen_whole_track_to_new_audio_track_remains_editable(tmp_path):
    project, track = midi_project()
    freeze_track(project, track.id, tmp_path)

    with pytest.raises(ValueError, match="unfreeze the track before bouncing an individual source clip"):
        bounce_track_in_place(project, track.id, tmp_path / "selected-cache", clip_id=track.midi_clips[0].id)

    source_track, destination_track, clip, output = bounce_track_in_place(project, track.id, tmp_path, destination="new_track")

    assert output.exists()
    assert source_track.frozen is None
    assert destination_track.frozen is None
    assert destination_track.type == TrackType.AUDIO
    assert len(destination_track.clips) == 1
    assert Path(clip.path).exists()
    project.save(tmp_path / "bounced.openace.json")


def test_bounce_selected_clip_rejects_overlap(tmp_path):
    project, track = midi_project()
    first = track.midi_clips[0]
    track.midi_clips.append(MidiClip(
        start_ticks=480,
        duration_ticks=480,
        notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=72, velocity=100)],
    ))
    with pytest.raises(ValueError, match="overlaps"):
        bounce_track_in_place(project, track.id, tmp_path, clip_id=first.id)


def test_frozen_track_template_assets_reanchor_hash_on_save_and_instantiate(tmp_path):
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.core.templates import LocalTemplateLibrary

    project, track = midi_project()
    freeze_track(project, track.id, tmp_path / "freeze-cache")
    library = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")

    metadata = library.save_template(project, "Frozen Keys")
    store = ProjectStore(tmp_path / "projects")
    instance = library.instantiate(metadata["id"], store, "Frozen Instance")

    instance_track = instance.track(track.id)
    assert instance_track.frozen is not None
    assert frozen_track_is_fresh(instance, instance_track)
    instance.save(tmp_path / "instance.openace.json")

    package_path = tmp_path / "frozen-keys.openace-template.zip"
    library.export_template(metadata["id"], package_path)
    imported_library = LocalTemplateLibrary(tmp_path / "imported-templates", tmp_path / "imported-instances")
    imported = imported_library.import_template(package_path)
    imported_instance = imported_library.instantiate(imported["id"], ProjectStore(tmp_path / "imported-projects"), "Imported Frozen Instance")
    imported_track = imported_instance.track(track.id)
    assert imported_track.frozen is not None
    assert frozen_track_is_fresh(imported_instance, imported_track)


def test_freeze_bounce_http_api_and_atomic_validation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project, track = midi_project()
    project.title = "HTTP freeze"
    store.save(project)
    client = TestClient(app_module.app)

    frozen = client.post(f"/api/projects/{project.id}/tracks/{track.id}/freeze")
    assert frozen.status_code == 200, frozen.text
    payload = frozen.json()
    assert payload["track"]["frozen"]["audio_clip_id"] == payload["clip"]["id"]
    assert Path(payload["clip"]["path"]).exists()

    refrozen = client.post(f"/api/projects/{project.id}/tracks/{track.id}/freeze")
    assert refrozen.status_code == 200, refrozen.text
    assert refrozen.json()["clip"]["id"] != payload["clip"]["id"]

    vocal_project = Project(title="unrendered vocal")
    vocal_track = vocal_project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vocal_track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=69, lyric="la"))
    store.save(vocal_project)
    unrendered = client.post(f"/api/projects/{vocal_project.id}/tracks/{vocal_track.id}/freeze")
    assert unrendered.status_code == 422
    assert "render the current vocal track before freezing" in unrendered.text

    saved = store.get(project.id)
    saved_payload = saved.model_dump(mode="json")
    saved_payload["tracks"][0]["midi_clips"][0]["notes"][0]["pitch"] += 1
    rejected = client.put(f"/api/projects/{project.id}", json=saved_payload)
    assert rejected.status_code == 422
    assert store.get(project.id).track(track.id).midi_clips[0].notes[0].pitch == 69

    mixer_patch = client.patch(f"/api/projects/{project.id}/tracks/{track.id}", json={"volume": 0.3})
    assert mixer_patch.status_code == 200, mixer_patch.text

    locked_effect = client.post(f"/api/projects/{project.id}/tracks/{track.id}/effects", json={"type": "little_reverb"})
    assert locked_effect.status_code == 422
    assert "frozen" in locked_effect.text
    assert store.get(project.id).track(track.id).effects == []

    unfrozen = client.post(f"/api/projects/{project.id}/tracks/{track.id}/unfreeze")
    assert unfrozen.status_code == 200, unfrozen.text
    assert unfrozen.json()["track"]["frozen"] is None

    clip_id = unfrozen.json()["track"]["midi_clips"][0]["id"]
    bounced = client.post(f"/api/projects/{project.id}/tracks/{track.id}/bounce-in-place", json={"clip_id": clip_id, "destination": "new_track"})
    assert bounced.status_code == 200, bounced.text
    bounce_payload = bounced.json()
    assert bounce_payload["track"]["type"] == "audio"
    assert len(bounce_payload["track"]["clips"]) == 1
    assert len(bounce_payload["project"]["tracks"]) == 2


@pytest.mark.asyncio
async def test_freeze_endpoint_publishes_project_and_media_events(tmp_path, monkeypatch):
    import asyncio

    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.server.events import event_bus

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project, track = midi_project()
    store.save(project)
    queue = event_bus.subscribe()
    client = TestClient(app_module.app)
    try:
        response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/freeze")
        assert response.status_code == 200, response.text
        seen = []
        deadline = asyncio.get_running_loop().time() + 2
        while asyncio.get_running_loop().time() < deadline and {"project_updated", "media_library"} - {item["type"] for item in seen}:
            try:
                seen.append(await asyncio.wait_for(queue.get(), timeout=0.5))
            except TimeoutError:
                break
        kinds = {item["type"] for item in seen}
        assert "project_updated" in kinds
        assert "media_library" in kinds
        project_event = next(item for item in seen if item["type"] == "project_updated")
        assert project_event["payload"]["project"]["tracks"][0]["frozen"]["audio_clip_id"]
        media_event = next(item for item in seen if item["type"] == "media_library")
        assert media_event["payload"]["action"] == "created"
        assert media_event["payload"]["media"]["path"].endswith(".wav")
    finally:
        event_bus.unsubscribe(queue)


def test_freeze_and_bounce_cli_mcp_surface(tmp_path):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"

    def cli(*args):
        result = subprocess.run([sys.executable, "-m", "bdf_studio.cli", *args], cwd=os.getcwd(), env=env, encoding="utf-8", capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)

    project = cli("create-project", "--title", "CLI freeze")
    track = cli("midi-clip", project["id"], "create-track", "--name", "Keys")
    clip = cli("midi-clip", project["id"], "create", "--track", track["id"], "--start-ticks", "0", "--duration-ticks", "960")
    cli("midi-clip", project["id"], "notes", "--clip", clip["id"], "--notes-json", json.dumps([{"start_ticks": 0, "duration_ticks": 480, "pitch": 69, "velocity": 100}]))
    frozen = cli("freeze-track", project["id"], track["id"])
    assert frozen["track"]["frozen"]["audio_clip_id"] == frozen["clip"]["id"]
    unfrozen = cli("unfreeze-track", project["id"], track["id"])
    assert unfrozen["track"]["frozen"] is None
    bounced = cli("bounce-in-place", project["id"], track["id"], "--clip", clip["id"], "--destination", "replace")
    assert bounced["track"]["clips"][0]["duration_ticks"] == 960

    import bdf_studio.mcp_server as mcp
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "mcp-projects")
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mcp, "store", store)
        monkeypatch.setattr(mcp, "DATA", tmp_path / "mcp-data")
        mcp_project, mcp_track = midi_project()
        mcp_project.title = "MCP freeze"
        store.save(mcp_project)
        payload = json.loads(mcp.freeze_track_tool(mcp_project.id, mcp_track.id))
        assert payload["track"]["frozen"] is not None
        payload = json.loads(mcp.unfreeze_track_tool(mcp_project.id, mcp_track.id))
        assert payload["track"]["frozen"] is None
        clip_id = payload["track"]["midi_clips"][0]["id"]
        payload = json.loads(mcp.bounce_in_place(mcp_project.id, mcp_track.id, clip_id=clip_id, destination="replace"))
        assert payload["clip"]["duration_ticks"] == 960
    finally:
        monkeypatch.undo()
