import json
from pathlib import Path

import numpy as np
import pytest
import tomllib

from bdf_studio.core.audio import read_audio, write_wav
from bdf_studio.core.editing import add_external_plugin_effect, update_effect
from bdf_studio.core.effects import apply_effect_chain
from bdf_studio.core.models import AudioClip, BusTrack, EffectInstance, Project, Track, TrackType
from bdf_studio.engines import plugins as plugin_host
from bdf_studio.exporters.master import export_master_wav, export_stems_zip


def make_fake_plugin_tree(root: Path) -> Path:
    scan_dir = root / "plugin-scan"
    (scan_dir / "BDF Studio Test Gain.vst3").mkdir(parents=True)
    (scan_dir / "BDF Studio Test Instrument.vst3").mkdir()
    (scan_dir / "Broken.vst3").mkdir()
    return scan_dir


def scan_fixture(scan_dir: Path) -> dict:
    return plugin_host.scan_plugin_directories([scan_dir], timeout_per_plugin=4.0)


def effect_descriptor(scan_dir: Path) -> dict:
    result = scan_fixture(scan_dir)
    return next(item for item in result["plugins"] if item["kind"] == "effect")


def make_project_with_audio(tmp_path: Path) -> Project:
    project = Project(title="Plugin host fixture")
    sr = 24000
    source = tmp_path / "source.wav"
    times = np.arange(sr * 4, dtype=np.float32) / sr
    write_wav(source, (np.sin(2.0 * np.pi * 440.0 * times) * 0.2).astype(np.float32), sr)
    track = Track(name="Audio", type=TrackType.ACCOMPANIMENT)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(4.0), label="source"))
    project.add_track(track)
    return project


def test_plugins_dependency_is_optional_not_base_or_desktop():
    data = tomllib.loads(Path("pyproject.toml").read_text())
    dependencies = data["project"]["dependencies"]
    desktop = data["project"]["optional-dependencies"].get("desktop", [])
    plugins = data["project"]["optional-dependencies"]["plugins"]
    assert any(item.startswith("pedalboard>=") and "<0.10" in item for item in plugins)
    assert not any("pedalboard" in item for item in dependencies)
    assert not any("pedalboard" in item for item in desktop)


def test_missing_pedalboard_capabilities_are_actionable_and_non_crashing(monkeypatch):
    monkeypatch.delenv(plugin_host.FIXTURE_ENV, raising=False)
    monkeypatch.setattr(plugin_host, "_import_host_module", lambda: None)
    capabilities = plugin_host.plugin_capabilities()
    assert capabilities["available"] is False
    assert capabilities["host"] == "pedalboard"
    assert capabilities["fixture"] is False
    assert 'pip install -e ".[plugins]"' in capabilities["install_hint"]
    assert "vst3" in capabilities["formats"]
    assert capabilities["supports_effects"] is True
    assert capabilities["supports_instruments"] is True
    assert capabilities["limitations"]
    scan = plugin_host.scan_plugin_directories([])
    assert scan["plugins"] == []
    assert scan["host"]["available"] is False


def test_safe_scan_discovers_effect_instrument_parameters_and_isolates_failures(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    real_gain = scan_dir / "BDF Studio Test Gain.vst3"
    symlink = scan_dir / "Symlinked Gain.vst3"
    try:
        symlink.symlink_to(real_gain, target_is_directory=True)
    except OSError:
        pass

    result = scan_fixture(scan_dir)
    assert result["host"]["available"] is True
    assert result["host"]["fixture"] is True
    assert result["truncated"] is False
    effects = [item for item in result["plugins"] if item["kind"] == "effect"]
    instruments = [item for item in result["plugins"] if item["kind"] == "instrument"]
    assert len(effects) == 1
    assert len(instruments) == 1
    assert not any("Symlinked" in item["path"] for item in result["plugins"])
    assert any("Broken.vst3" in item["path"] for item in result["errors"])

    descriptor = effects[0]
    assert descriptor["name"] == "BDF Studio Test Gain"
    assert descriptor["format"] == "vst3"
    assert descriptor["vendor"] == "BDF Studio CI Fixture"
    gain = next(item for item in descriptor["parameters"] if item["name"] == "gain")
    assert gain["label"] == "Gain"
    assert gain["units"] == "x"
    assert gain["minimum"] == pytest.approx(0.0)
    assert gain["maximum"] == pytest.approx(2.0)
    assert gain["default_value"] == pytest.approx(0.5)
    assert gain["discrete"] is False
    assert gain["boolean"] is False
    mode = next(item for item in descriptor["parameters"] if item["name"] == "mode")
    assert mode["type"] == "string"
    assert mode["discrete"] is True
    assert mode["options"] == ["low", "high"]
    assert mode["default_value"] == "low"
    enabled = next(item for item in descriptor["parameters"] if item["name"] == "enabled")
    assert enabled["type"] == "boolean"
    assert enabled["boolean"] is True
    assert enabled["default_value"] is True

    instrument = instruments[0]
    assert instrument["name"] == "BDF Studio Test Instrument"


def test_parameter_metadata_accepts_list_style_host_objects():
    parameter = plugin_host._FixtureParameter()

    class ListStylePlugin:
        parameters = [parameter]
        gain = 0.5

    metadata, errors = plugin_host._parameter_metadata(ListStylePlugin())
    assert errors == []
    assert metadata[0]["name"] == "gain"
    assert metadata[0]["label"] == "Gain"
    assert metadata[0]["default_value"] == pytest.approx(0.5)


def test_scan_directory_validation_rejects_unsafe_or_ambiguous_paths(tmp_path):
    home = Path.home().resolve()
    missing = tmp_path / "missing"
    file_path = tmp_path / "file.txt"
    file_path.write_text("not a directory")
    for raw in ["/", "/home", str(home), "relative-plugin-dir", str(missing), str(file_path)]:
        with pytest.raises(ValueError):
            plugin_host.validate_scan_directory(raw)

    capped_root = tmp_path / "capped-scan"
    for index in range(5):
        (capped_root / f"Candidate {index}.vst3").mkdir(parents=True)
    capped = list(plugin_host.iter_plugin_candidates(capped_root, max_candidates=2))
    assert len(capped) == 2


def test_configured_environment_scan_path_is_validated_and_scanned(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    monkeypatch.setenv(plugin_host.PLUGIN_PATHS_ENV, str(scan_dir))
    result = plugin_host.scan_plugin_directories(None)
    assert str(scan_dir.resolve()) in {item["path"] for item in result["directories"]}
    assert any(item["kind"] == "effect" for item in result["plugins"])

    monkeypatch.setenv(plugin_host.PLUGIN_PATHS_ENV, str(Path.cwd().resolve().anchor))
    invalid = plugin_host.scan_plugin_directories(None)
    assert invalid["plugins"] == []
    assert any("overly broad" in item["error"] or "refusing" in item["error"] for item in invalid["errors"])


def test_external_plugin_effect_schema_defaults_roundtrip_and_instrument_intercept(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    result = scan_fixture(scan_dir)
    descriptor = next(item for item in result["plugins"] if item["kind"] == "effect")
    instrument = next(item for item in result["plugins"] if item["kind"] == "instrument")

    project = Project(title="Plugin schema")
    track = Track(name="Audio", type=TrackType.ACCOMPANIMENT)
    project.add_track(track)
    bus = BusTrack(name="Glue")
    project.buses.append(bus)

    track_effect = add_external_plugin_effect(project, descriptor, track.id)
    bus_effect = add_external_plugin_effect(project, descriptor, bus.id)
    master_effect = add_external_plugin_effect(project, descriptor, None)
    assert track_effect.type == "external_plugin"
    assert bus_effect.external_plugin is not None
    assert master_effect.external_plugin is not None
    settings = track_effect.external_plugin
    assert settings is not None
    assert settings.name == "BDF Studio Test Gain"
    assert settings.kind == "effect"
    assert settings.parameters["gain"] == pytest.approx(0.5)
    assert settings.parameter_metadata

    roundtripped = Project.model_validate(project.model_dump(mode="json"))
    assert roundtripped.tracks[0].effects[0].external_plugin is not None
    assert roundtripped.tracks[0].effects[0].external_plugin.parameters["gain"] == pytest.approx(0.5)

    with pytest.raises(ValueError, match="instrument"):
        add_external_plugin_effect(project, instrument, track.id)

    invalid = track_effect.model_dump(mode="json")
    invalid["external_plugin"]["kind"] = "instrument"
    with pytest.raises(ValueError):
        EffectInstance.model_validate(invalid)
    invalid_range = track_effect.model_dump(mode="json")
    invalid_range["external_plugin"]["parameters"]["gain"] = 2.5
    with pytest.raises(Exception, match="range"):
        EffectInstance.model_validate(invalid_range)


def test_plugin_scan_rejects_concurrent_scans_instead_of_multiplying_native_processes(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    assert plugin_host.SCAN_LOCK.acquire(blocking=False)
    try:
        with pytest.raises(ValueError, match="already in progress"):
            scan_fixture(scan_dir)
    finally:
        plugin_host.SCAN_LOCK.release()
    assert scan_fixture(scan_dir)["plugins"]


def test_multi_plugin_bundle_entries_keep_exact_plugin_name(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = tmp_path / "bundle-scan"
    (scan_dir / "BDF Studio Test Bundle.vst3").mkdir(parents=True)
    result = scan_fixture(scan_dir)
    assert len(result["plugins"]) == 2
    assert {item["plugin_name"] for item in result["plugins"]} == {"Bundle Gain", "Bundle Instrument"}
    assert len({item["id"] for item in result["plugins"]}) == 2
    limited = plugin_host.scan_plugin_directories([scan_dir], max_plugins=1)
    assert len(limited["plugins"]) == 1
    assert limited["truncated"] is True
    assert any("safety limit" in item["error"] for item in limited["errors"])
    gain = next(item for item in result["plugins"] if item["kind"] == "effect")
    instrument = next(item for item in result["plugins"] if item["kind"] == "instrument")

    project = Project(title="Bundle plugin host")
    track = Track(name="Audio", type=TrackType.ACCOMPANIMENT)
    project.add_track(track)
    effect = add_external_plugin_effect(project, gain, track.id)
    assert effect.external_plugin is not None
    assert effect.external_plugin.plugin_name == "Bundle Gain"
    with pytest.raises(ValueError, match="instrument"):
        add_external_plugin_effect(project, instrument, track.id)


def test_external_plugin_parameter_updates_are_metadata_aware_and_atomic(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    descriptor = effect_descriptor(scan_dir)
    project = Project(title="Plugin parameter validation")
    track = Track(name="Audio", type=TrackType.ACCOMPANIMENT)
    project.add_track(track)
    effect = add_external_plugin_effect(project, descriptor, track.id)

    updated = update_effect(project, effect.id, {"plugin_parameters": {"gain": 1.25, "mode": "high", "enabled": False}}, track.id)
    assert updated.external_plugin is not None
    assert updated.external_plugin.parameters["gain"] == pytest.approx(1.25)
    assert updated.external_plugin.parameters["mode"] == "high"
    assert updated.external_plugin.parameters["enabled"] is False
    before = updated.model_dump(mode="json")
    for patch, match in [
        ({"plugin_parameters": {"gain": 2.5}}, "range"),
        ({"plugin_parameters": {"gain": float("nan")}}, "finite"),
        ({"plugin_parameters": {"missing": 1.0}}, "unknown"),
        ({"plugin_parameters": {"mode": "invalid-option"}}, "discrete"),
        ({"plugin_parameters": {"enabled": "not-a-bool"}}, "boolean"),
        ({"plugin_parameters": "gain"}, "object"),
    ]:
        with pytest.raises(ValueError, match=match):
            update_effect(project, effect.id, patch, track.id)
        assert project.tracks[0].effects[0].model_dump(mode="json") == before


def test_fixture_external_plugin_processes_real_audio_and_export_invokes_host(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    descriptor = effect_descriptor(scan_dir)
    project = make_project_with_audio(tmp_path)
    track = project.tracks[0]
    effect = add_external_plugin_effect(project, descriptor, track.id)
    update_effect(project, effect.id, {"plugin_parameters": {"gain": 0.25}}, track.id)

    data = np.full((2400, 2), 0.2, dtype=np.float32)
    processed = apply_effect_chain(data, 24000, project.tracks[0].effects, preserve_tail=False)
    assert processed.shape == data.shape
    assert float(np.max(np.abs(processed))) == pytest.approx(0.05, abs=0.002)
    update_effect(project, effect.id, {"plugin_parameters": {"enabled": False}}, track.id)
    bypassed_by_plugin = apply_effect_chain(data, 24000, project.tracks[0].effects, preserve_tail=False)
    assert float(np.max(np.abs(bypassed_by_plugin))) == pytest.approx(0.2, abs=0.002)
    update_effect(project, effect.id, {"plugin_parameters": {"enabled": True, "mode": "high"}}, track.id)
    tailed = apply_effect_chain(data, 24000, project.tracks[0].effects, preserve_tail=True)
    assert len(tailed) > len(data)
    assert float(np.max(np.abs(tailed[len(data):]))) >= 0.09
    update_effect(project, effect.id, {"plugin_parameters": {"mode": "low"}}, track.id)

    calls = []
    real_processor = plugin_host.process_external_plugin_effect

    def spy(effect_instance, audio, sample_rate, *, preserve_tail=False):
        calls.append((len(audio), sample_rate, preserve_tail))
        return real_processor(effect_instance, audio, sample_rate, preserve_tail=preserve_tail)

    monkeypatch.setattr(plugin_host, "process_external_plugin_effect", spy)
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=24000)
    assert output.exists() and output.stat().st_size > 100
    assert calls and calls[0][1] == 24000
    stems = tmp_path / "stems.zip"
    export_stems_zip(project, stems, sample_rate=24000)
    assert stems.exists() and stems.stat().st_size > 100
    assert len(calls) >= 2


def test_external_plugin_nonfinite_or_empty_output_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    descriptor = effect_descriptor(scan_dir)
    project = Project(title="Invalid plugin output")
    track = Track(name="Audio", type=TrackType.ACCOMPANIMENT)
    project.add_track(track)
    add_external_plugin_effect(project, descriptor, track.id)
    data = np.full((128, 2), 0.2, dtype=np.float32)

    def bad_host(mode):
        class BadPlugin:
            is_effect = True
            name = "Invalid output fixture"

            def process(self, input_array, sample_rate: float, reset: bool = True):
                if mode == "nan":
                    return np.full_like(input_array, np.nan, dtype=np.float32)
                return np.empty((input_array.shape[0], 0), dtype=np.float32)

        class BadHost:
            @staticmethod
            def load_plugin(*args, **kwargs):
                return BadPlugin()

        return BadHost

    for mode, match in [("nan", "non-finite"), ("empty", "empty audio")]:
        monkeypatch.setattr(plugin_host, "_import_host_module", lambda mode=mode: bad_host(mode))
        with pytest.raises(plugin_host.PluginHostError, match=match):
            apply_effect_chain(data, 24000, project.tracks[0].effects, preserve_tail=False)


def test_external_plugins_are_invoked_on_track_bus_and_master_export_chains(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    descriptor = effect_descriptor(scan_dir)
    project = make_project_with_audio(tmp_path)
    track = project.tracks[0]
    bus = BusTrack(name="Plugin Bus")
    project.buses.append(bus)
    track.output_target = bus.id

    track_effect = add_external_plugin_effect(project, descriptor, track.id)
    bus_effect = add_external_plugin_effect(project, descriptor, bus.id)
    master_effect = add_external_plugin_effect(project, descriptor, None)
    for effect, owner in [(track_effect, track.id), (bus_effect, bus.id), (master_effect, None)]:
        update_effect(project, effect.id, {"plugin_parameters": {"gain": 0.5}}, owner)

    calls = []
    real_processor = plugin_host.process_external_plugin_effect

    def spy(effect_instance, audio, sample_rate, *, preserve_tail=False):
        calls.append(effect_instance.id)
        return real_processor(effect_instance, audio, sample_rate, preserve_tail=preserve_tail)

    monkeypatch.setattr(plugin_host, "process_external_plugin_effect", spy)
    output = tmp_path / "track-bus-master.wav"
    export_master_wav(project, output, sample_rate=24000)
    assert output.exists()
    assert calls == [track_effect.id, bus_effect.id, master_effect.id]


def test_freeze_renders_external_plugin_and_bounce_keeps_it_editable_downstream(tmp_path, monkeypatch):
    from bdf_studio.core.bounce import bounce_track_in_place
    from bdf_studio.core.freeze_ops import freeze_track

    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    descriptor = effect_descriptor(scan_dir)

    freeze_project = make_project_with_audio(tmp_path / "freeze-src")
    freeze_track_model = freeze_project.tracks[0]
    freeze_track_model.type = TrackType.MIDI
    freeze_effect = add_external_plugin_effect(freeze_project, descriptor, freeze_track_model.id)
    update_effect(freeze_project, freeze_effect.id, {"plugin_parameters": {"gain": 0.25}}, freeze_track_model.id)
    frozen_track, frozen_clip, frozen_path = freeze_track(freeze_project, freeze_track_model.id, tmp_path / "freeze-out", sample_rate=24000)
    assert frozen_track.frozen is not None
    assert frozen_clip.path == str(frozen_path)
    rendered, rendered_sr = read_audio(frozen_path)
    assert rendered_sr == 24000
    freeze_input, _ = read_audio(tmp_path / "freeze-src" / "source.wav")
    freeze_input_peak = float(np.max(np.abs(freeze_input)))
    assert float(np.max(np.abs(rendered))) == pytest.approx(freeze_input_peak * 0.25, rel=0.04)

    bounce_project = make_project_with_audio(tmp_path / "bounce-src")
    bounce_track_model = bounce_project.tracks[0]
    bounce_effect = add_external_plugin_effect(bounce_project, descriptor, bounce_track_model.id)
    update_effect(bounce_project, bounce_effect.id, {"plugin_parameters": {"gain": 0.25}}, bounce_track_model.id)
    _source, destination, _clip, bounce_path = bounce_track_in_place(bounce_project, bounce_track_model.id, tmp_path / "bounce-out", destination="new_track", sample_rate=24000)
    bounced, bounced_sr = read_audio(bounce_path)
    assert bounced_sr == 24000
    # BDF Studio Bounce-in-Place intentionally bakes source audio only and copies the
    # insert chain onto the destination, preserving editability rather than silently
    # double-rendering native effects.
    bounce_input, _ = read_audio(tmp_path / "bounce-src" / "source.wav")
    assert float(np.max(np.abs(bounced))) == pytest.approx(float(np.max(np.abs(bounce_input))), rel=0.04)
    assert destination.effects and destination.effects[0].type == "external_plugin"
    assert destination.effects[0].external_plugin is not None
    assert destination.effects[0].external_plugin.parameters["gain"] == pytest.approx(0.25)


def test_missing_host_or_missing_plugin_export_fails_actionably(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)
    descriptor = effect_descriptor(scan_dir)
    project = make_project_with_audio(tmp_path)
    track = project.tracks[0]
    add_external_plugin_effect(project, descriptor, track.id)

    monkeypatch.delenv(plugin_host.FIXTURE_ENV, raising=False)
    monkeypatch.setattr(plugin_host, "_import_host_module", lambda: None)
    with pytest.raises(plugin_host.PluginHostUnavailableError, match=r"pip install -e"):
        export_master_wav(project, tmp_path / "missing-host.wav", sample_rate=24000)

    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    project.tracks[0].effects[0].external_plugin.path = str(scan_dir / "Does Not Exist.vst3")
    with pytest.raises(plugin_host.PluginHostError, match="plugin"):
        export_master_wav(project, tmp_path / "missing-plugin.wav", sample_rate=24000)


def test_plugin_capabilities_scan_cli_and_mcp(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(plugin_host.FIXTURE_ENV, "1")
    scan_dir = make_fake_plugin_tree(tmp_path)

    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    client = TestClient(app_module.app)
    capabilities = client.get("/api/plugins/capabilities")
    assert capabilities.status_code == 200
    assert capabilities.json()["available"] is True
    scan = client.post("/api/plugins/scan", json={"paths": [str(scan_dir)]})
    assert scan.status_code == 200, scan.text
    assert any(item["kind"] == "effect" for item in scan.json()["plugins"])
    bad_scan = client.post("/api/plugins/scan", json={"paths": ["/"]})
    assert bad_scan.status_code == 422

    from bdf_studio.core.project_store import ProjectStore
    http_store = ProjectStore(tmp_path / "api-projects")
    http_project = Project(title="HTTP plugin host")
    http_store.save(http_project)
    monkeypatch.setattr(app_module, "store", http_store)
    descriptor = effect_descriptor(scan_dir)
    mounted = client.post(f"/api/projects/{http_project.id}/external-plugin-effects", json={
        "path": descriptor["path"],
        "owner": "master",
    })
    assert mounted.status_code == 200, mounted.text
    mounted_effect = mounted.json()
    assert mounted_effect["type"] == "external_plugin"
    current_http_project = http_store.get(http_project.id)
    current_http_project.buses.append(BusTrack(name="Plugin Bus"))
    http_store.save(current_http_project)
    bus_id = current_http_project.buses[0].id
    bus_mount = client.post(f"/api/projects/{http_project.id}/external-plugin-effects", json={
        "path": descriptor["path"],
        "owner": "bus",
        "owner_id": bus_id,
    })
    assert bus_mount.status_code == 200, bus_mount.text
    assert http_store.get(http_project.id).buses[0].effects[0].type == "external_plugin"

    export_project = make_project_with_audio(tmp_path / "http-export-src")
    export_effect = add_external_plugin_effect(export_project, descriptor, export_project.tracks[0].id)
    assert export_effect.type == "external_plugin"
    http_store.save(export_project)
    real_import_host = plugin_host._import_host_module
    plugin_host._import_host_module = lambda: None
    try:
        missing_export = client.get(f"/api/projects/{export_project.id}/export/wav")
    finally:
        plugin_host._import_host_module = real_import_host
    assert missing_export.status_code == 422
    assert 'pip install -e' in missing_export.text

    patched = client.patch(f"/api/projects/{http_project.id}/master-effects/{mounted_effect['id']}", json={
        "plugin_parameters": {"gain": 1.1},
    })
    assert patched.status_code == 200, patched.text
    assert patched.json()["external_plugin"]["parameters"]["gain"] == pytest.approx(1.1)
    instrument = next(item for item in scan_fixture(scan_dir)["plugins"] if item["kind"] == "instrument")
    rejected = client.post(f"/api/projects/{http_project.id}/external-plugin-effects", json={
        "path": instrument["path"],
        "owner": "master",
    })
    assert rejected.status_code == 422
    assert "instrument" in rejected.text.lower()

    from bdf_studio import cli
    project = Project(title="CLI plugin host")
    monkeypatch.setattr(cli, "DATA", tmp_path / "cli-data")
    ProjectStore(cli.DATA / "projects").save(project)
    descriptor = effect_descriptor(scan_dir)

    cli.main(["plugins", "capabilities"])
    cli_capabilities = json.loads(capsys.readouterr().out)
    assert cli_capabilities["available"] is True
    cli.main(["plugins", "scan", "--path", str(scan_dir)])
    cli_scan = json.loads(capsys.readouterr().out)
    assert any(item["kind"] == "instrument" for item in cli_scan["plugins"])
    cli.main(["plugins", "add-effect", project.id, descriptor["path"], "--owner", "master"])
    added = json.loads(capsys.readouterr().out)
    assert added["type"] == "external_plugin"
    cli.main(["plugins", "set-parameter", project.id, added["id"], "gain", "1.4"])
    patched = json.loads(capsys.readouterr().out)
    assert patched["external_plugin"]["parameters"]["gain"] == pytest.approx(1.4)

    import bdf_studio.mcp_server as mcp_module
    monkeypatch.setattr(mcp_module.store, "root", tmp_path / "mcp-projects")
    mcp_project = Project(title="MCP plugin host")
    mcp_module.store.save(mcp_project)
    assert json.loads(mcp_module.external_plugin_capabilities())["available"] is True
    mcp_scan = json.loads(mcp_module.scan_external_plugins(json.dumps([str(scan_dir)])))
    mcp_descriptor = next(item for item in mcp_scan["plugins"] if item["kind"] == "effect")
    mcp_added = json.loads(mcp_module.add_external_plugin_effect(mcp_project.id, mcp_descriptor["path"], owner="master"))
    mcp_patched = json.loads(mcp_module.set_external_plugin_parameter(mcp_project.id, mcp_added["id"], "gain", "0.75"))
    assert mcp_patched["external_plugin"]["parameters"]["gain"] == pytest.approx(0.75)
