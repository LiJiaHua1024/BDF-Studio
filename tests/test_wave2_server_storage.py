from __future__ import annotations

import importlib.util
import io
import json
import shutil
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio import desktop as desktop_mod
from bdf_studio.core import fx_library
from bdf_studio.core import handoff as handoff_mod
from bdf_studio.core import open_catalog as catalog_mod
from bdf_studio.core import runtime_diagnostics as diag_mod
from bdf_studio.core import service_discovery as discovery_mod
from bdf_studio.core.handoff import (
    HandoffService,
    export_handoff_package,
    prepare_clip_handoff,
    prepare_stems_handoff,
)
from bdf_studio.core.instrument_library import InstrumentLibrary
from bdf_studio.core.models import (
    AudioClip,
    EffectInstance,
    ExternalPluginSettings,
    MidiClip,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    UnisonVoice,
    VocalClip,
)
from bdf_studio.core.open_catalog import CatalogInstaller
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sample_library import LocalSampleLibrary, SampleInUseError
from bdf_studio.core.templates import TEMPLATE_ASSET_URI_PREFIX, LocalTemplateLibrary
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.core.voice_operations import delete_voice_with_project_cleanup, scan_voice_usage
from bdf_studio.server import app as server_app

ROOT = Path(__file__).resolve().parents[1]


def _write_wav(path: Path, seconds: float = 0.25, sr: int = 22050, freq: float = 440.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(max(16, int(round(sr * seconds)))) / float(sr)
    sf.write(str(path), 0.2 * np.sin(2.0 * np.pi * freq * t), sr, subtype="PCM_16")
    return path


def test_cand_security_05_remote_plugin_scan_and_mount_guarded(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    proj = store.create("Plugin Guard")
    client = TestClient(server_app.app)

    monkeypatch.delenv("BDF_STUDIO_ALLOW_REMOTE_PLUGINS", raising=False)
    server_app.set_runtime_security(api_token=None, remote_mode=False)
    try:
        local_scan = client.post("/api/plugins/scan", json={"paths": [str(tmp_path)]})
        assert local_scan.status_code != 403

        server_app.set_runtime_security(api_token=None, remote_mode=True)
        blocked_scan = client.post("/api/plugins/scan", json={"paths": []})
        assert blocked_scan.status_code == 403

        blocked_mount = client.post(
            f"/api/projects/{proj.id}/external-plugin-effects",
            json={"path": str(tmp_path / "demo.vst3"), "owner": "master"},
        )
        assert blocked_mount.status_code == 403

        monkeypatch.setenv("BDF_STUDIO_ALLOW_REMOTE_PLUGINS", "1")
        allowed_scan = client.post("/api/plugins/scan", json={"paths": [str(tmp_path)]})
        assert allowed_scan.status_code != 403
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_cand_misc_03_bounded_streaming_uploads_and_cleanup(tmp_path: Path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "UPLOADS", uploads)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "voice_library", VoiceLibrary(tmp_path / "voices"))
    monkeypatch.setattr(
        server_app,
        "template_library",
        LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances", projects_root=store.root),
    )

    assert server_app._max_upload_bytes("score") == 50 * 1024 * 1024
    assert server_app._max_upload_bytes("media") == 512 * 1024 * 1024

    monkeypatch.setenv("BDF_STUDIO_MAX_UPLOAD_MB", "1")
    assert server_app._max_upload_bytes("score") == 1024 * 1024
    assert server_app._max_upload_bytes("media") == 1024 * 1024

    proj = store.create("Upload Bounds")
    oversized = b"X" * (1024 * 1024 + 512)
    client = TestClient(server_app.app)

    assert client.post("/api/upload", files={"file": ("big.bin", oversized, "application/octet-stream")}).status_code == 413
    assert client.post("/api/voices", files={"file": ("big.wav", oversized, "audio/wav")}).status_code == 413
    assert client.post("/api/import/midi", files={"file": ("big.mid", oversized, "audio/midi")}).status_code == 413
    assert (
        client.post(
            "/api/templates/import",
            files={"file": ("big.openace-template.zip", oversized, "application/zip")},
        ).status_code
        == 413
    )
    assert (
        client.post(
            "/api/diffsinger/import-archive",
            files={"file": ("big.zip", oversized, "application/zip")},
            data={"kind": "auto"},
        ).status_code
        == 413
    )
    assert (
        client.post(
            f"/api/projects/{proj.id}/video-track/import",
            files={"file": ("big.mp4", oversized, "video/mp4")},
        ).status_code
        == 413
    )
    assert (
        client.post(
            f"/api/projects/{proj.id}/clips/import",
            files={"file": ("big.wav", oversized, "audio/wav")},
        ).status_code
        == 413
    )
    half_plus = b"Y" * (600 * 1024)
    assert (
        client.post(
            f"/api/projects/{proj.id}/import-score-files",
            files=[
                ("files", ("a.mid", half_plus, "audio/midi")),
                ("files", ("b.mid", half_plus, "audio/midi")),
            ],
        ).status_code
        == 413
    )
    assert list(uploads.iterdir()) == []


def test_cand_misc_04_and_childsec_07_ustx_zip_limits_and_orphan_cleanup(tmp_path: Path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "UPLOADS", uploads)
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    # Zip-slip traversal
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../escape.ustx", "name: slip\n")
    with slip_zip.open("rb") as handle:
        res_slip = client.post("/api/import/ustx", files={"file": ("slip.zip", handle, "application/zip")})
    assert res_slip.status_code == 422

    # Member count cap
    monkeypatch.setattr(server_app, "MAX_USTX_PACKAGE_MEMBERS", 3)
    many_zip = tmp_path / "many.zip"
    with zipfile.ZipFile(many_zip, "w") as zf:
        zf.writestr("song.ustx", "name: many\n")
        for idx in range(4):
            zf.writestr(f"extra_{idx}.txt", "x")
    with many_zip.open("rb") as handle:
        res_many = client.post("/api/import/ustx", files={"file": ("many.zip", handle, "application/zip")})
    assert res_many.status_code == 422

    # Uncompressed size cap
    monkeypatch.setattr(server_app, "MAX_USTX_PACKAGE_MEMBERS", 1024)
    monkeypatch.setattr(server_app, "MAX_USTX_PACKAGE_UNCOMPRESSED_BYTES", 512)
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("song.ustx", "name: bomb\n")
        zf.writestr("big.bin", b"A" * 4096)
    with bomb_zip.open("rb") as handle:
        res_bomb = client.post("/api/import/ustx", files={"file": ("bomb.zip", handle, "application/zip")})
    assert res_bomb.status_code == 413

    # CHILDSEC-07: invalid USTX payload after valid extraction must clean up uploads/ustx_packages
    monkeypatch.setattr(server_app, "MAX_USTX_PACKAGE_UNCOMPRESSED_BYTES", 10 * 1024 * 1024)
    bad_ustx_zip = tmp_path / "bad_ustx.zip"
    with zipfile.ZipFile(bad_ustx_zip, "w") as zf:
        zf.writestr("broken.ustx", "tracks: 123\n")
        zf.writestr("audio.wav", b"RIFF0000WAVE")
    with bad_ustx_zip.open("rb") as handle:
        res_bad = client.post("/api/import/ustx", files={"file": ("bad_ustx.zip", handle, "application/zip")})
    assert res_bad.status_code == 422
    ustx_pkgs = uploads / "ustx_packages"
    assert not ustx_pkgs.exists() or list(ustx_pkgs.iterdir()) == []


def test_cp2_01_sample_delete_blocked_when_referenced_by_project(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    samples_dir = tmp_path / "samples"
    sample_lib = LocalSampleLibrary(samples_dir, projects_dir=store.root)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "sample_library", sample_lib)

    source_wav = _write_wav(tmp_path / "source.wav", seconds=0.5)
    src_proj = Project(title="Source")
    src_track = Track(name="Audio", type=TrackType.AUDIO, clips=[AudioClip(path=str(source_wav), start_ticks=0, duration_ticks=480)])
    src_proj.tracks.append(src_track)
    saved_meta = sample_lib.save_audio_sample(src_proj, src_track.clips[0].id, "Beat Loop")

    consumer = store.create("Consumer")
    sample_lib.insert_audio_sample(consumer, saved_meta["id"], 0)
    store.save(consumer)

    with pytest.raises(SampleInUseError):
        sample_lib.delete_sample(saved_meta["id"])
    with pytest.raises(ValueError):
        sample_lib.delete_sample(saved_meta["id"], projects=[consumer])

    client = TestClient(server_app.app)
    conflict = client.delete(f"/api/samples/{saved_meta['id']}")
    assert conflict.status_code == 409
    assert sample_lib.resolve_media_file(saved_meta["id"]).is_file()

    store.delete(consumer.id)
    ok = client.delete(f"/api/samples/{saved_meta['id']}")
    assert ok.status_code == 200
    assert not (samples_dir / saved_meta["id"]).exists()


def test_cp2_02_voice_usage_and_cleanup_handle_unison_voices(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects")
    vlib = VoiceLibrary(tmp_path / "voices")
    wav_a = _write_wav(tmp_path / "va.wav", seconds=2.2, freq=220.0)
    wav_b = _write_wav(tmp_path / "vb.wav", seconds=2.2, freq=330.0)
    with wav_a.open("rb") as h:
        voice_a = vlib.create("va.wav", h)
    with wav_b.open("rb") as h:
        voice_b = vlib.create("vb.wav", h)

    proj = store.create("Unison Voice Guard")
    track = proj.tracks[0]
    track.voice_id = voice_b.id
    track.reference_voice_path = voice_b.path
    track.unison_enabled = True
    track.unison_voices = [
        UnisonVoice(voice_id=voice_a.id, reference_voice_path=voice_a.path, gain=0.9),
    ]
    store.save(proj)

    usages = scan_voice_usage(store, voice_a)
    assert len(usages) == 1
    with pytest.raises(RuntimeError, match="in use"):
        delete_voice_with_project_cleanup(store, vlib, voice_a.id, unassign=False)
    assert vlib.get(voice_a.id).id == voice_a.id

    res = delete_voice_with_project_cleanup(store, vlib, voice_a.id, unassign=True)
    assert res["unassigned"] == 1
    reloaded = store.get(proj.id)
    assert reloaded.tracks[0].unison_voices == []
    assert reloaded.tracks[0].unison_enabled is False
    with pytest.raises(KeyError):
        vlib.get(voice_a.id)


def test_cp2_03_and_cp2_04_templates_plugins_nonmedia_strings_and_assets_dir(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects")
    lib = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances", projects_root=store.root)

    clip_wav = _write_wav(tmp_path / "clip.wav")
    proj = Project(title="/RootTitle")
    vocal_track = Track(name="/Vocal", type=TrackType.VOCAL)
    vclip = VocalClip(name="/Chorus", start_ticks=0, duration_ticks=480)
    vocal_track.vocal_clips.append(vclip)
    vocal_track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="/la", clip_id=vclip.id))
    proj.tracks.append(vocal_track)
    track = Track(name="/Lead/Vocal", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(clip_wav), start_ticks=0, duration_ticks=480, label="/Take1"))
    track.effects.append(
        EffectInstance(
            type="external_plugin",
            external_plugin=ExternalPluginSettings(
                path="/Library/Audio/Plug-Ins/VST3/MyGain.vst3",
                format="vst3",
                name="/MyGain",
                plugin_name="MyGain",
                category="/FX/Dynamics",
                parameters={"mode": "/fast", "gain": 1.0},
            ),
        )
    )
    proj.tracks.append(track)
    proj.metadata["job_provenance"] = {"secret_path": str(tmp_path / "host_secret.txt")}

    meta = lib.save_template(proj, "Plugin Template")
    inst = lib.instantiate(meta["id"], store, "Instantiated")
    assert inst.tracks[0].name == "/Vocal"
    assert inst.tracks[0].vocal_clips[0].name == "/Chorus"
    assert inst.tracks[0].notes[0].lyric == "/la"
    assert inst.tracks[1].name == "/Lead/Vocal"
    assert inst.tracks[1].clips[0].label == "/Take1"
    ext = inst.tracks[1].effects[0].external_plugin
    assert ext is not None
    assert ext.path == "/Library/Audio/Plug-Ins/VST3/MyGain.vst3"
    assert ext.name == "/MyGain"
    assert ext.category == "/FX/Dynamics"
    assert ext.parameters["mode"] == "/fast"
    assert inst.metadata["job_provenance"]["secret_path"] == ""

    pkg = tmp_path / "plugin.openace-template.zip"
    lib.export_template(meta["id"], pkg)

    # CP2-04: add an explicit assets/ directory entry into the exported zip and import it
    with_dir_pkg = tmp_path / "with_assets_dir.openace-template.zip"
    with zipfile.ZipFile(pkg) as zin, zipfile.ZipFile(with_dir_pkg, "w") as zout:
        zout.writestr("assets/", b"")
        for info in zin.infolist():
            zout.writestr(info.filename, zin.read(info.filename))

    importer = LocalTemplateLibrary(tmp_path / "imp_templates", tmp_path / "imp_instances")
    imported = importer.import_template(with_dir_pkg)
    assert imported["imported_from_package"] is True
    assert imported["asset_count"] == meta["asset_count"]

    # Sanity check: portable package still rejects unknown asset URIs
    stored_project = json.loads(
        (tmp_path / "templates" / meta["id"] / "project.openace.json").read_text(encoding="utf-8")
    )
    assert any(TEMPLATE_ASSET_URI_PREFIX in c["path"] for c in stored_project["tracks"][1]["clips"])


def test_cp2_05_duplicate_detaches_assets_and_cleanup_respects_references(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    tlib = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances", projects_root=store.root)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "template_library", tlib)

    wav = _write_wav(tmp_path / "stem.wav")
    src = Project(title="Tpl Src")
    src.tracks.append(Track(name="Audio", type=TrackType.AUDIO, clips=[AudioClip(path=str(wav), start_ticks=0, duration_ticks=480)]))
    tpl = tlib.save_template(src, "Shared Check")
    orig = tlib.instantiate(tpl["id"], store, "Original")
    orig_asset = Path(orig.tracks[0].clips[0].path)
    assert orig_asset.is_file()

    client = TestClient(server_app.app)
    dup_resp = client.post(f"/api/projects/{orig.id}/duplicate")
    assert dup_resp.status_code == 200, dup_resp.text
    dup_data = dup_resp.json()
    dup_asset = Path(dup_data["tracks"][0]["clips"][0]["path"])
    assert dup_asset.is_file()
    assert dup_asset != orig_asset

    del_resp = client.delete(f"/api/projects/{orig.id}")
    assert del_resp.status_code == 200
    assert not orig_asset.exists()
    assert dup_asset.is_file()

    # Also test cleanup_instance_assets guard when another saved project still references an asset directly
    orig2 = tlib.instantiate(tpl["id"], store, "Original2")
    orig2_asset = Path(orig2.tracks[0].clips[0].path)
    shared_holder = Project.model_validate(orig2.model_dump())
    shared_holder.id = "project_shared_holder"
    store.save(shared_holder)
    store.delete(orig2.id)
    tlib.cleanup_instance_assets(orig2.id, store=store)
    assert orig2_asset.is_file()


def test_cand_security_07_and_08_uploads_headers_and_internal_routes(tmp_path: Path, monkeypatch):
    upload_dir = Path(server_app.DATA) / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    html_probe = upload_dir / "wave2_probe.html"
    svg_probe = upload_dir / "wave2_probe.svg"
    wav_probe = upload_dir / "wave2_probe.wav"
    html_probe.write_text("<script>alert(1)</script>", encoding="utf-8")
    svg_probe.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    _write_wav(wav_probe, seconds=0.05)
    try:
        client = TestClient(server_app.app)
        for name in ("wave2_probe.html", "wave2_probe.svg"):
            res = client.get(f"/uploads/{name}")
            assert res.status_code == 200
            assert res.headers.get("x-content-type-options") == "nosniff"
            assert res.headers.get("content-security-policy") == "sandbox"
            assert "attachment" in res.headers.get("content-disposition", "")

        wav_res = client.get("/uploads/wave2_probe.wav")
        assert wav_res.status_code == 200
        assert wav_res.headers.get("x-content-type-options") == "nosniff"
        assert wav_res.headers.get("content-security-policy") == "sandbox"
        assert "attachment" not in wav_res.headers.get("content-disposition", "")
    finally:
        html_probe.unlink(missing_ok=True)
        svg_probe.unlink(missing_ok=True)
        wav_probe.unlink(missing_ok=True)

    # CAND-security-08: /api/internal/* restricts non-loopback and remote mode
    monkeypatch.delenv("BDF_STUDIO_ALLOW_REMOTE_INTERNAL", raising=False)
    server_app.set_runtime_security(api_token=None, remote_mode=False)
    local_client = TestClient(server_app.app)
    assert local_client.post("/api/internal/project-deleted", json={"project_id": "p1"}).status_code == 200

    remote_ip_client = TestClient(server_app.app, client=("192.0.2.55", 12345))
    assert remote_ip_client.post("/api/internal/project-deleted", json={"project_id": "p1"}).status_code == 403

    xff_res = local_client.post(
        "/api/internal/project-deleted",
        json={"project_id": "p1"},
        headers={"X-Forwarded-For": "198.51.100.10"},
    )
    assert xff_res.status_code == 403

    server_app.set_runtime_security(api_token=None, remote_mode=True)
    try:
        assert local_client.post("/api/internal/project-deleted", json={"project_id": "p1"}).status_code == 403
        server_app.set_runtime_security(api_token="internal-secret", remote_mode=False)
        assert local_client.post("/api/internal/project-deleted", json={"project_id": "p1"}).status_code == 401
        assert (
            local_client.post(
                "/api/internal/project-deleted",
                json={"project_id": "p1"},
                headers={"Authorization": "Bearer internal-secret"},
            ).status_code
            == 200
        )
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_cand_misc_05_and_childsec_08_malformed_midi_returns_422(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    proj = store.create("Malformed MIDI")
    client = TestClient(server_app.app)

    truncated_midi = b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0MTrk\x00\x00\x00\x20\x00\x90"
    valid_wav = _write_wav(tmp_path / "ok.wav", seconds=0.1).read_bytes()

    assert client.post("/api/import/midi", files={"file": ("bad.mid", truncated_midi, "audio/midi")}).status_code == 422
    assert (
        client.post(
            f"/api/projects/{proj.id}/import-midi-clips",
            files={"file": ("bad.mid", truncated_midi, "audio/midi")},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{proj.id}/import-vocal-midi",
            files={"file": ("bad.mid", truncated_midi, "audio/midi")},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{proj.id}/import-score-files",
            files=[
                ("files", ("a.mid", truncated_midi, "audio/midi")),
                ("files", ("b.mid", truncated_midi, "audio/midi")),
            ],
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{proj.id}/import-arrangement-files",
            files=[
                ("files", ("a.mid", truncated_midi, "audio/midi")),
                ("files", ("ok.wav", valid_wav, "audio/wav")),
            ],
        ).status_code
        == 422
    )

    # Also verify KeyError / EOFError raised directly by import_midi maps to 422, not 404 or 500
    def raise_key_error(*_args, **_kwargs):
        raise KeyError("unknown midi meta")

    monkeypatch.setattr(server_app, "import_midi", raise_key_error)
    assert (
        client.post(
            f"/api/projects/{proj.id}/import-midi-clips",
            files={"file": ("bad.mid", b"MThd", "audio/midi")},
        ).status_code
        == 422
    )


def test_cand_misc_07_concurrent_library_metadata_updates_have_no_lost_writes(tmp_path: Path):
    vlib = VoiceLibrary(tmp_path / "voices")
    ilib = InstrumentLibrary(tmp_path / "instruments")
    fx_root = fx_library.library_root(tmp_path / "fx")
    slib = LocalSampleLibrary(tmp_path / "samples")

    assert hasattr(vlib._lock, "acquire")
    assert hasattr(ilib._lock, "acquire")
    assert hasattr(slib._lock, "acquire")

    proj = Project(title="Sample Concurrent")
    mtrack = Track(name="MIDI", type=TrackType.MIDI)
    clip = MidiClip(name="Riff", start_ticks=0, duration_ticks=480, notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=60)])
    mtrack.midi_clips.append(clip)
    proj.tracks.append(mtrack)

    with ThreadPoolExecutor(max_workers=6) as pool:
        v_futures = [
            pool.submit(
                vlib.save_unison_preset,
                f"Preset {i}",
                ["pop"],
                "zh",
                12.0,
                0.5,
                [{"voice_id": f"v{i}", "gain": 1.0}],
            )
            for i in range(12)
        ]
        i_futures = [
            pool.submit(
                ilib.save_preset,
                f"Inst {i}",
                ["keys"],
                10.0,
                0.4,
                [{"instrument_name": "violin", "gain": 1.0}],
            )
            for i in range(12)
        ]
        fx_futures = [
            pool.submit(fx_library.save_user_chain, fx_root, f"Chain {i}", [{"type": "eq3"}])
            for i in range(12)
        ]
        s_futures = [
            pool.submit(slib.save_midi_sample, proj, clip.id, f"Sample {i}")
            for i in range(12)
        ]
        for fut in v_futures + i_futures + fx_futures + s_futures:
            fut.result()

    assert len(vlib.list_unison_presets()) == 12
    assert len(ilib.list_presets()) == 12
    assert len(fx_library.list_user_chains(fx_root)) == 12
    assert len(slib.list_samples()) == 12


def test_cp3_01_and_cp3_05_catalog_https_redirect_and_component_matching(tmp_path: Path, monkeypatch):
    # CP3-01: redirect handler rejects downgrade from HTTPS to HTTP/FTP/file
    handler = catalog_mod._HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://example.com/model.zip")
    for bad_target in ("http://evil.example/model.zip", "ftp://evil.example/model.zip", "file:///etc/passwd"):
        with pytest.raises(ValueError, match="HTTPS"):
            handler.redirect_request(req, io.BytesIO(b""), 302, "Found", {}, bad_target)

    # Verify _default_stream_download uses _HttpsOnlyRedirectHandler via build_opener
    class FakeResp:
        headers = {"Content-Length": "4"}

        def __init__(self, url: str) -> None:
            self._url = url
            self._reads = [b"RIFF", b""]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def geturl(self) -> str:
            return self._url

        def read(self, _n: int) -> bytes:
            return self._reads.pop(0)

    class FakeOpener:
        def __init__(self, *handlers):
            assert any(isinstance(h, catalog_mod._HttpsOnlyRedirectHandler) for h in handlers)

        def open(self, _req, timeout=None):
            return FakeResp("http://downgraded.example/file.zip")

    monkeypatch.setattr(catalog_mod.urllib.request, "build_opener", FakeOpener)
    with pytest.raises(ValueError, match="HTTPS"):
        catalog_mod._default_stream_download("https://example.com/file.zip", tmp_path / "out.zip")

    # CP3-05: parent directory path containing 'chiaki' or partial substring 'machiaki' must NOT match chiaki_v181
    nested_data = tmp_path / "chiaki" / "data"
    from bdf_studio.core.diffsinger_library import DiffSingerLibrary

    lib = DiffSingerLibrary(data_dir=nested_data)
    for bank_name in ("OtherBank", "machiaki"):
        bank_dir = lib.voicebanks_dir / bank_name
        bank_dir.mkdir(parents=True)
        (bank_dir / "dsconfig.yaml").write_text("acoustic: model.onnx\n", encoding="utf-8")
        (bank_dir / "model.onnx").write_bytes(b"ONNX")
        (bank_dir / "phonemes.json").write_text('{"SP": 0}', encoding="utf-8")
        (bank_dir / "character.yaml").write_text(f"name: {bank_name}\n", encoding="utf-8")

    installer = CatalogInstaller(nested_data, diffsinger_library=lib)
    items = {entry["id"]: entry for entry in installer.list_diffsinger_catalog()}
    assert items["chiaki_v181"]["installed"] is False

    chiaki_dir = lib.voicebanks_dir / "Chiaki_v1.8.1"
    chiaki_dir.mkdir(parents=True)
    (chiaki_dir / "dsconfig.yaml").write_text("acoustic: model.onnx\n", encoding="utf-8")
    (chiaki_dir / "model.onnx").write_bytes(b"ONNX")
    (chiaki_dir / "phonemes.json").write_text('{"SP": 0}', encoding="utf-8")
    (chiaki_dir / "character.yaml").write_text("name: Chiaki\n", encoding="utf-8")
    lib.invalidate_cache()
    items_after = {entry["id"]: entry for entry in installer.list_diffsinger_catalog()}
    assert items_after["chiaki_v181"]["installed"] is True


def test_cp3_02_03_04_handoff_symlinks_settings_and_cjk_byte_truncation(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    handoff_dir = tmp_path / "handoff"
    handoff_dir.mkdir()
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("KEEP_ME", encoding="utf-8")

    svc = HandoffService(data_dir, background_watcher=False)
    svc.update_settings({"enabled": True, "directory": str(handoff_dir), "watch_enabled": True})

    # CP3-02: symlink target inside handoff dir cannot overwrite external file
    proj = Project(title="SymlinkProbe")
    wav_src = _write_wav(tmp_path / "master.wav")
    symlink_target = handoff_dir / "SymlinkProbe_master.wav"
    try:
        symlink_target.symlink_to(outside)
    except (OSError, NotImplementedError):
        pass
    else:
        with pytest.raises(ValueError, match="symlink"):
            svc.mirror_export_file(proj, wav_src, "wav")
        assert outside.read_text(encoding="utf-8") == "KEEP_ME"

    # Symlinked package directory inside handoff dir must also be rejected
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    pkg_link = handoff_dir / "SymlinkPkg_handoff"
    try:
        pkg_link.symlink_to(outside_dir)
    except (OSError, NotImplementedError):
        pass
    else:
        pkg_proj = Project(title="SymlinkPkg")
        with pytest.raises(ValueError, match="symlink"):
            export_handoff_package(pkg_proj, handoff_dir)

    # CP3-03: single-field settings updates succeed even after configured directory disappears
    shutil.rmtree(handoff_dir)
    updated_watch = svc.update_settings({"watch_enabled": False})
    assert updated_watch["watch_enabled"] is False
    updated_mirror = svc.update_settings({"auto_mirror_renders": False})
    assert updated_mirror["auto_mirror_renders"] is False
    disabled = svc.update_settings({"enabled": False})
    assert disabled["enabled"] is False
    with pytest.raises(ValueError, match="does not exist"):
        svc.update_settings({"directory": str(handoff_dir)})

    # CP3-04: long CJK project/track/clip names truncate by UTF-8 byte count without ENAMETOOLONG
    cjk_dir = tmp_path / "cjk_handoff"
    cjk_dir.mkdir()
    cjk_proj = Project(title="中文歌曲测试标题" * 16)
    cjk_track = Track(name="主唱人声轨道名称" * 16, type=TrackType.AUDIO)
    clip_wav = _write_wav(tmp_path / "cjk_src.wav", seconds=0.2)
    clip = AudioClip(path=str(clip_wav), start_ticks=0, duration_ticks=480, label="片段标签长名称" * 16)
    cjk_track.clips.append(clip)
    cjk_proj.tracks.append(cjk_track)

    clip_res = prepare_clip_handoff(cjk_proj, cjk_track.id, "audio", clip.id, cjk_dir)
    for item in clip_res["files"]:
        assert len(Path(item["path"]).name.encode("utf-8")) <= 255
        assert Path(item["path"]).is_file()

    def _fake_export_stems_zip(_project, destination: Path) -> Path:
        with zipfile.ZipFile(destination, "w") as zout:
            zout.writestr("stem.wav", b"RIFF")
        return Path(destination)

    monkeypatch.setattr(handoff_mod, "export_master_wav", lambda _proj, dest: _write_wav(Path(dest), seconds=0.05))
    monkeypatch.setattr(handoff_mod, "export_stems_zip", _fake_export_stems_zip)

    pkg_res = export_handoff_package(cjk_proj, cjk_dir)
    assert len(Path(pkg_res["primary_path"]).name.encode("utf-8")) <= 255
    for item in pkg_res["files"]:
        assert len(Path(item["path"]).name.encode("utf-8")) <= 255

    stems_res = prepare_stems_handoff(cjk_proj, cjk_dir)
    assert len(Path(stems_res["primary_path"]).name.encode("utf-8")) <= 255


def test_cp4_01_05_06_runtime_diagnostics_torch_avoidance_vcredist_and_remote_redaction(tmp_path: Path, monkeypatch):
    # CP4-01: collect_runtime_diagnostics must not import torch or call vram_manager.available_gb/status
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.setattr(diag_mod, "find_nvidia_smi", lambda: None)
    monkeypatch.setattr(diag_mod, "query_cuda_visible_nvidia_gpu", lambda: None)
    monkeypatch.setattr(diag_mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(diag_mod, "is_windows", lambda: False)
    monkeypatch.setattr(diag_mod.importlib.util, "find_spec", lambda _name: None)

    def fail_status():
        raise AssertionError("vram_manager.status() must not be called by diagnostics")

    monkeypatch.setattr(diag_mod.vram_manager, "status", fail_status)
    res = diag_mod.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=tmp_path / "data", remote_mode=False)
    assert "torch" not in sys.modules
    assert res["gpu"]["vram_budget_gb"] == diag_mod.vram_manager.budget_gb

    # CP4-05: missing VC++ runtime on Windows degrades overall_status (never ready)
    soulx = tmp_path / "external" / "SoulX-Singer"
    (soulx / "cli").mkdir(parents=True)
    (soulx / "cli" / "inference.py").write_text("# stub\n", encoding="utf-8")
    (soulx / "pretrained_models" / "SoulX-Singer").mkdir(parents=True)
    (soulx / "pretrained_models" / "SoulX-Singer" / "model.pt").write_bytes(b"pt")
    (soulx / "pretrained_models" / "SoulX-Singer" / "model-svc.pt").write_bytes(b"pt")
    acestep = tmp_path / "external" / "ACE-Step-1.5"
    (acestep / "acestep").mkdir(parents=True)
    (acestep / "cli.py").write_text("# stub\n", encoding="utf-8")
    (acestep / "acestep" / "inference.py").write_text("# stub\n", encoding="utf-8")
    for sub in ("acestep-v15-turbo", "acestep-v15-base"):
        d = acestep / "checkpoints" / sub
        d.mkdir(parents=True)
        (d / "model.safetensors").write_bytes(b"st")

    monkeypatch.setattr(diag_mod, "is_windows", lambda: True)
    monkeypatch.setattr(diag_mod, "query_windows_memory_commit", lambda **_kw: {"physical_total_gb": 32.0, "commit_limit_gb": 48.0, "pagefile_headroom_gb": 20.0})
    monkeypatch.setattr(diag_mod.shutil, "which", lambda name: f"C:\\ffmpeg\\{name}.exe")
    monkeypatch.setattr(diag_mod.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="ffmpeg 7.1\nrubberband\nsubtitles\n"))
    monkeypatch.setattr(diag_mod.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(diag_mod, "_collect_windows_vc_redist_status", lambda **_kw: {"status": "missing", "dll_path": r"C:\Windows\System32\vcruntime140_1.dll", "detail": r"Missing C:\Windows\System32\vcruntime140_1.dll", "install_hint": "install vc"})

    win_res = diag_mod.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=tmp_path / "data", remote_mode=False)
    assert win_res["overall_status"] == "degraded"
    assert win_res["vc_redist"]["status"] == "missing"

    # CP4-06: remote mode redacts host paths in diagnostics both directly and via /api/system/diagnostics
    redacted = diag_mod.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=tmp_path / "data", remote_mode=True)
    assert redacted["platform"]["python_executable"] == "[redacted]"
    assert redacted["ffmpeg"]["ffmpeg_path"] == "[redacted]"
    assert redacted["vc_redist"]["dll_path"] == "[redacted]"
    assert all(m["path"] in {"", "[redacted]"} for m in redacted["models"])
    assert not any(str(tmp_path) in str(v) for v in redacted["setup_commands"].values())

    server_app.set_runtime_security(api_token=None, remote_mode=True)
    try:
        client = TestClient(server_app.app)
        api_diag = client.get("/api/system/diagnostics")
        assert api_diag.status_code == 200
        payload = api_diag.json()
        assert payload["platform"]["python_executable"] == "[redacted]"
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_infra_desktop_13_to_17_bootstrap_bat_desktop_and_discovery(tmp_path: Path, monkeypatch):
    # INFRA-DESKTOP-13: bootstrap_models uses unique temp file and cleans up in finally
    spec = importlib.util.spec_from_file_location("bootstrap_wave2", ROOT / "scripts" / "bootstrap_models.py")
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    req = tmp_path / "requirements.txt"
    req.write_text("torch\nflash-attn>=2.5\nnumpy\n", encoding="utf-8")
    temp_dir = tmp_path / "tempdir"
    temp_dir.mkdir()
    monkeypatch.setattr(bootstrap, "is_windows", lambda: True)
    monkeypatch.setattr(bootstrap.tempfile, "gettempdir", lambda: str(temp_dir))
    monkeypatch.setattr(bootstrap, "_cuda_compute_capability", lambda: (7, 5))

    seen_path: list[Path] = []

    def failing_pip_install_packages(packages, _mirror=""):
        seen_path.append(Path(packages[1]))
        assert Path(packages[1]).exists()
        raise RuntimeError("simulated pip failure")

    monkeypatch.setattr(bootstrap, "pip_install_packages", failing_pip_install_packages)
    with pytest.raises(RuntimeError, match="simulated pip failure"):
        bootstrap.pip_install(req)
    assert len(seen_path) == 1
    assert seen_path[0].name != "requirements.no-flash-attn.txt"
    assert not seen_path[0].exists()

    # INFRA-DESKTOP-14: start.bat uses delayed expansion !INSTALL_DEV! inside if block
    bat_text = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert 'if "!INSTALL_DEV!"=="1"' in bat_text

    # INFRA-DESKTOP-15 & 17: ephemeral --port 0 resolution and IPv6 bracket formatting
    port = desktop_mod._resolve_listen_port("127.0.0.1", 0)
    assert 1 <= port <= 65535
    assert desktop_mod._format_base_url("::1", 8787) == "http://[::1]:8787"
    assert desktop_mod._format_base_url("[::1]", 8787) == "http://[::1]:8787"
    assert desktop_mod._format_base_url("127.0.0.1", 8787) == "http://127.0.0.1:8787"

    # INFRA-DESKTOP-12: SoulX ASR fallback patch supports BDF_STUDIO_WHISPER_* with OPENACE_WHISPER_* fallback
    patch_text = (ROOT / "scripts" / "patches" / "soulx_english_asr_fallback.patch").read_text(encoding="utf-8")
    assert "BDF_STUDIO_WHISPER_MODEL" in patch_text
    assert "BDF_STUDIO_WHISPER_DEVICE" in patch_text
    assert "BDF_STUDIO_WHISPER_COMPUTE_TYPE" in patch_text
    assert "OPENACE_WHISPER_MODEL" in patch_text

    # INFRA-DESKTOP-16: non-dict JSON in runtime/server.json does not crash service_discovery
    data_dir = tmp_path / "sd_data"
    server_json = data_dir / "runtime" / "server.json"
    server_json.parent.mkdir(parents=True)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.delenv("OPENACE_PORT", raising=False)
    for bad_json in ("[]", "null", "123", '"string"'):
        server_json.write_text(bad_json, encoding="utf-8")
        assert discovery_mod.loopback_server_base_url() == f"http://127.0.0.1:{discovery_mod.DEFAULT_BDF_STUDIO_PORT}"
        discovery_mod.clear_loopback_discovery()
