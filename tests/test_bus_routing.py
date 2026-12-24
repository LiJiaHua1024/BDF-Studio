import json
import zipfile

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.editing import create_bus, delete_bus, update_bus, update_track
from bdf_studio.core.models import (
    AudioClip,
    BusTrack,
    EffectInstance,
    EQ3Band,
    EQ3Settings,
    Project,
    ReverbSettings,
    SendRoute,
    Track,
    TrackType,
)
from bdf_studio.core.routing import bus_topology, validate_project_routing
from bdf_studio.exporters.master import export_master_wav, export_stems_zip


def sine(path, frequency=440, sr=24000, seconds=1.0, amplitude=0.1):
    t = np.arange(int(sr * seconds)) / sr
    data = (np.sin(2 * np.pi * frequency * t) * amplitude).astype(np.float32)
    sf.write(path, np.column_stack([data, data]), sr)


def fixture_project(tmp_path, sr=24000, volume=1.0):
    source = tmp_path / "tone.wav"
    sine(source, sr=sr)
    project = Project(title="Routing", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.AUDIO, volume=volume))
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    return project, track


def capture_master(project, output_path, monkeypatch, sample_rate):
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


def test_bus_schema_defaults_and_roundtrip_are_backward_compatible(tmp_path):
    project = Project(title="Legacy shape")
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    assert project.buses == []
    assert track.output_target == "master"
    assert track.sends == []

    bus = BusTrack(name="Reverb", sends=[SendRoute(target_bus_id="bus_other", level=0.25)])
    assert bus.type == "bus"
    assert bus.output_target == "master"
    assert bus.volume == 1.0
    assert bus.sends[0].level == 0.25

    project.buses.append(BusTrack(name="Bus 1"))
    restored = Project.load_json(project.dump_json())
    assert restored.buses[0].type == "bus"
    assert restored.buses[0].output_target == "master"
    assert restored.tracks[0].output_target == "master"

    with pytest.raises(ValueError, match="send level"):
        SendRoute(target_bus_id="bus_x", level=2.5)
    with pytest.raises(ValueError, match="send id"):
        SendRoute(id="", target_bus_id="bus_x")
    with pytest.raises(ValueError, match="at most 96"):
        BusTrack(name="x" * 97)
    with pytest.raises(ValueError, match=r"within \[0, 2\]"):
        BusTrack(name="Bad", volume=2.5)


def test_routing_validation_rejects_missing_duplicate_self_and_active_cycles():
    project = Project(title="Invalid routing")
    track = project.add_track(Track(name="Lead"))
    bus_a = create_bus(project, "A")
    bus_b = create_bus(project, "B")

    track.output_target = "missing_bus"
    with pytest.raises(ValueError, match="missing bus"):
        validate_project_routing(project)
    track.output_target = "master"

    track.sends = [SendRoute(target_bus_id=bus_a.id), SendRoute(target_bus_id=bus_a.id)]
    with pytest.raises(ValueError, match="duplicate sends"):
        validate_project_routing(project)
    track.sends = []

    bus_a.output_target = bus_a.id
    with pytest.raises(ValueError, match="itself"):
        validate_project_routing(project)
    bus_a.output_target = bus_b.id

    # A zero-valued send is disabled and may exist as a parked editing state;
    # raising it into an active edge must atomically reject the resulting cycle.
    update_bus(project, bus_b.id, {"sends": [{"target_bus_id": bus_a.id, "level": 0.0}]})
    assert project.bus(bus_b.id).sends[0].level == 0.0
    with pytest.raises(ValueError, match="cycle detected"):
        update_bus(project, bus_b.id, {"sends": [{"target_bus_id": bus_a.id, "level": 0.2}]})
    assert project.bus(bus_b.id).sends[0].level == 0.0

    update_bus(project, bus_b.id, {"sends": []})
    assert [bus.id for bus in bus_topology(project)] == [bus_a.id, bus_b.id]

    # Direct in-place mutation bypasses Pydantic construction validators, so the
    # durable routing validation itself remains the final finite-range boundary.
    object.__setattr__(bus_a, "volume", 2.5)
    with pytest.raises(ValueError, match="volume must be finite"):
        validate_project_routing(project)
    object.__setattr__(bus_a, "volume", 1.0)
    object.__setattr__(bus_a, "pan", -1.5)
    with pytest.raises(ValueError, match="pan must be finite"):
        validate_project_routing(project)
    object.__setattr__(bus_a, "pan", 0.0)
    track.sends = [SendRoute(target_bus_id=bus_a.id, level=0.5)]
    object.__setattr__(track.sends[0], "level", 2.5)
    with pytest.raises(ValueError, match="send level"):
        validate_project_routing(project)
    track.sends = []


def test_update_track_and_delete_bus_are_atomic_and_cleanup_references():
    project = Project(title="Cleanup")
    track = project.add_track(Track(name="Lead"))
    bus = create_bus(project, "Reverb")
    update_track(project, track.id, {"output_target": bus.id, "sends": [{"target_bus_id": bus.id, "level": 0.4}]})
    assert project.track(track.id).output_target == bus.id

    with pytest.raises(ValueError, match="missing bus"):
        update_track(project, track.id, {"output_target": "missing_bus"})
    assert project.track(track.id).output_target == bus.id
    assert project.track(track.id).sends[0].target_bus_id == bus.id

    assert delete_bus(project, bus.id) is True
    assert project.buses == []
    assert project.track(track.id).output_target == "master"
    assert project.track(track.id).sends == []
    validate_project_routing(project)


def test_direct_bus_preserves_flat_signal_and_send_is_post_fader_additive(tmp_path, monkeypatch):
    sr = 24000
    project, track = fixture_project(tmp_path, sr=sr, volume=0.5)
    flat = capture_master(project, tmp_path / "flat.wav", monkeypatch, sr)

    bus = create_bus(project, "Parallel")
    update_track(project, track.id, {"output_target": bus.id})
    direct = capture_master(project, tmp_path / "direct-bus.wav", monkeypatch, sr)
    assert np.allclose(direct, flat, atol=2e-5)

    update_track(project, track.id, {"output_target": "master", "sends": [{"target_bus_id": bus.id, "level": 0.5}]})
    sent = capture_master(project, tmp_path / "send.wav", monkeypatch, sr)
    # Identical in-phase copies sum linearly: direct post-fader signal plus a 50% send.
    assert steady_rms(sent) == pytest.approx(steady_rms(flat) * 1.5, rel=0.01)

    update_track(project, track.id, {"sends": [{"target_bus_id": bus.id, "level": 0.0}]})
    zeroed = capture_master(project, tmp_path / "zero-send.wav", monkeypatch, sr)
    assert np.allclose(zeroed, flat, atol=2e-5)


def test_nested_bus_topology_mute_and_bus_insert_processing(tmp_path, monkeypatch):
    sr = 24000
    project, track = fixture_project(tmp_path, sr=sr)
    upstream = create_bus(project, "Upstream")
    downstream = create_bus(project, "Downstream")
    update_bus(project, upstream.id, {"output_target": downstream.id, "volume": 0.5})
    update_track(project, track.id, {"output_target": upstream.id})

    routed = capture_master(project, tmp_path / "nested.wav", monkeypatch, sr)
    flat_project, _flat_track = fixture_project(tmp_path, sr=sr)
    flat = capture_master(flat_project, tmp_path / "nested-flat.wav", monkeypatch, sr)
    assert steady_rms(routed) == pytest.approx(steady_rms(flat) * 0.5, rel=0.015)

    update_bus(project, downstream.id, {"mute": True})
    muted = capture_master(project, tmp_path / "muted.wav", monkeypatch, sr)
    assert len(muted) == 0 or float(np.max(np.abs(muted))) < 1e-6
    update_bus(project, downstream.id, {"mute": False})

    boost = EffectInstance(eq3=EQ3Settings(mid=EQ3Band(frequency_hz=440, gain_db=12.0, q=1.0)))
    project.bus(downstream.id).effects = [boost]
    effected = capture_master(project, tmp_path / "bus-eq.wav", monkeypatch, sr)
    assert steady_rms(effected) > steady_rms(routed) * 2.2


def test_send_is_post_pan_and_bus_pan_follows_stereo_panner_law(tmp_path, monkeypatch):
    sr = 24000
    project, track = fixture_project(tmp_path, sr=sr, volume=1.0)
    center = capture_master(project, tmp_path / "pan-center.wav", monkeypatch, sr)

    update_track(project, track.id, {"pan": 1.0})
    track_panned = capture_master(project, tmp_path / "track-panned.wav", monkeypatch, sr)
    center_right_rms = steady_rms(center[:, 1])
    panned_right_rms = steady_rms(track_panned[:, 1])
    assert float(np.max(np.abs(track_panned[:, 0]))) < 1e-5
    assert panned_right_rms == pytest.approx(center_right_rms * 2.0, rel=0.02)

    bus = create_bus(project, "Post pan send")
    update_track(project, track.id, {"sends": [{"target_bus_id": bus.id, "level": 0.5}]})
    sent = capture_master(project, tmp_path / "post-pan-send.wav", monkeypatch, sr)
    assert float(np.max(np.abs(sent[:, 0]))) < 1e-5
    assert steady_rms(sent[:, 1]) == pytest.approx(panned_right_rms * 1.5, rel=0.02)

    # A bus uses the same stereo-panner law after its insert chain. Routing a
    # center track through a hard-right bus therefore matches hard-right track panning.
    update_track(project, track.id, {"pan": 0.0, "output_target": bus.id, "sends": []})
    update_bus(project, bus.id, {"pan": 1.0})
    bus_panned = capture_master(project, tmp_path / "bus-panned.wav", monkeypatch, sr)
    assert np.allclose(bus_panned, track_panned, atol=2e-5)


def test_bus_reverb_preserves_tail_beyond_source_export(tmp_path, monkeypatch):
    sr = 24000
    project, track = fixture_project(tmp_path, sr=sr)
    bus = create_bus(project, "Tail bus")
    update_track(project, track.id, {"output_target": bus.id})
    dry = capture_master(project, tmp_path / "bus-dry.wav", monkeypatch, sr)
    project.bus(bus.id).effects = [EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(wet_percent=100.0))]
    wet = capture_master(project, tmp_path / "bus-wet.wav", monkeypatch, sr)
    assert len(wet) > len(dry) + sr // 10
    assert float(np.max(np.abs(wet[len(dry) + sr // 100:]))) > 1e-5


def test_unused_or_zero_level_routing_configuration_does_not_change_flat_export(tmp_path, monkeypatch):
    sr = 24000
    project, track = fixture_project(tmp_path, sr=sr)
    flat = capture_master(project, tmp_path / "compat-flat.wav", monkeypatch, sr)
    bus = create_bus(project, "Unused")
    update_bus(project, bus.id, {"volume": 0.2})
    update_track(project, track.id, {"sends": [{"target_bus_id": bus.id, "level": 0.0}]})
    unchanged = capture_master(project, tmp_path / "compat-unused.wav", monkeypatch, sr)
    assert np.allclose(unchanged, flat, atol=2e-5)


def test_stem_export_remains_pre_bus_and_manifest_is_truthful(tmp_path, monkeypatch):
    sr = 24000
    project, track = fixture_project(tmp_path, sr=sr)
    bus = create_bus(project, "Print bus")
    update_bus(project, bus.id, {"volume": 0.1})
    update_track(project, track.id, {"output_target": bus.id})

    output = tmp_path / "stems.zip"
    export_stems_zip(project, output, sample_rate=sr)
    with zipfile.ZipFile(output) as archive:
        manifest = json.loads(archive.read("stems_manifest.json"))
        archive.extract("01_Lead.wav", tmp_path)
    assert "pre-bus" in manifest["processing"]
    assert "send, bus, and master processing" in manifest["processing"]
    stem, stem_sr = sf.read(tmp_path / "01_Lead.wav", always_2d=True)
    assert stem_sr == sr
    assert steady_rms(stem) == pytest.approx(0.1 / np.sqrt(2), rel=0.04)


def test_bus_http_api_validation_effects_and_delete_cleanup(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("HTTP routing")
    track = project.tracks[0]
    client = TestClient(app_module.app)

    created = client.post(f"/api/projects/{project.id}/buses", json={"name": "Reverb"})
    assert created.status_code == 200, created.text
    bus = created.json()
    assert bus["type"] == "bus"

    long_name = client.patch(f"/api/projects/{project.id}/buses/{bus['id']}", json={"name": "x" * 97})
    assert long_name.status_code == 422
    assert store.get(project.id).bus(bus["id"]).name == "Reverb"

    patched_track = client.patch(
        f"/api/projects/{project.id}/tracks/{track.id}",
        json={"output_target": bus["id"], "sends": [{"target_bus_id": bus["id"], "level": 0.25}]},
    )
    assert patched_track.status_code == 200, patched_track.text
    assert patched_track.json()["output_target"] == bus["id"]

    invalid = client.patch(f"/api/projects/{project.id}/tracks/{track.id}", json={"output_target": "missing_bus"})
    assert invalid.status_code == 422
    assert store.get(project.id).track(track.id).output_target == bus["id"]

    whole_project = store.get(project.id).model_dump(mode="json")
    whole_project["tracks"][0]["output_target"] = "missing_whole_save_bus"
    invalid_save = client.put(f"/api/projects/{project.id}", json=whole_project)
    assert invalid_save.status_code == 422
    assert store.get(project.id).track(track.id).output_target == bus["id"]

    effect = client.post(f"/api/projects/{project.id}/buses/{bus['id']}/effects", json={"type": "studio_reverb"})
    assert effect.status_code == 200, effect.text
    patched_effect = client.patch(
        f"/api/projects/{project.id}/buses/{bus['id']}/effects/{effect.json()['id']}",
        json={"reverb": {"preset": "hall", "wet_percent": 35}},
    )
    assert patched_effect.status_code == 200, patched_effect.text
    assert patched_effect.json()["studio_reverb"]["wet_percent"] == 35
    deleted_effect = client.delete(f"/api/projects/{project.id}/buses/{bus['id']}/effects/{effect.json()['id']}")
    assert deleted_effect.status_code == 200, deleted_effect.text
    assert store.get(project.id).bus(bus["id"]).effects == []
    readded_effect = client.post(f"/api/projects/{project.id}/buses/{bus['id']}/effects", json={"type": "studio_reverb"})
    assert readded_effect.status_code == 200, readded_effect.text

    second = client.post(f"/api/projects/{project.id}/buses", json={"name": "Downstream"})
    assert second.status_code == 200
    first_to_second = client.patch(f"/api/projects/{project.id}/buses/{bus['id']}", json={"output_target": second.json()["id"]})
    assert first_to_second.status_code == 200
    cyclic = client.patch(f"/api/projects/{project.id}/buses/{second.json()['id']}", json={"output_target": bus["id"]})
    assert cyclic.status_code == 422
    assert store.get(project.id).bus(second.json()["id"]).output_target == "master"

    deleted = client.delete(f"/api/projects/{project.id}/buses/{bus['id']}")
    assert deleted.status_code == 200, deleted.text
    saved = store.get(project.id)
    assert all(item.id != bus["id"] for item in saved.buses)
    assert saved.track(track.id).output_target == "master"
    assert saved.track(track.id).sends == []
