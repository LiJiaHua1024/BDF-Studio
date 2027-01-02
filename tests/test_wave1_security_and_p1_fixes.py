from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from bdf_studio.core import editing
from bdf_studio.core.desktop_state import load_desktop_state
from bdf_studio.core.freeze import FrozenTrackLockError, freeze_source_hash
from bdf_studio.core.handoff import _validate_handoff_root_policy
from bdf_studio.core.models import (
    AudioClip,
    BusTrack,
    EffectInstance,
    EnvelopePoint,
    FrozenTrackState,
    InstrumentUnisonLayer,
    MidiClip,
    MidiNote,
    Note,
    Phoneme,
    PitchPoint,
    Project,
    Track,
    TrackType,
    UnisonVoice,
    VocalClip,
)
from bdf_studio.core.phonemes import mandarin_tokens
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.diffsinger import DiffSingerEngine
from bdf_studio.engines.diffsinger_phonemes import DsPhonemeResources, ResolvedNotePhonemes
from bdf_studio.engines.fluidsynth import _soundfont_candidates
from bdf_studio.importers.ufdata import import_ufdata
from bdf_studio.server import app as server_app
from bdf_studio.server.bootstrap_manager import BootstrapInstallManager
from bdf_studio.server.events import EventBus

ROOT = Path(__file__).resolve().parent.parent


def test_p1_1_and_p1_4_cors_origin_and_api_token_enforcement(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    proj = store.create("Security Test")

    client = TestClient(server_app.app)

    # Disallowed external Origin never gets CORS allow-origin/credentials and is blocked with 403
    evil_preflight = client.options(
        "/api/projects",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert evil_preflight.headers.get("access-control-allow-origin") != "https://evil.example"
    assert evil_preflight.headers.get("access-control-allow-origin") != "*"
    assert evil_preflight.headers.get("access-control-allow-credentials") != "true"

    evil_post = client.post(
        "/api/projects",
        json={"title": "CSRF Attack"},
        headers={"Origin": "https://evil.example"},
    )
    assert evil_post.status_code == 403

    loopback_res = client.get(
        "/api/projects",
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert loopback_res.status_code == 200
    assert loopback_res.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
    assert loopback_res.headers.get("access-control-allow-credentials") != "true"

    # Loopback vs non-loopback host classification
    assert server_app._is_loopback_host("127.0.0.1") is True
    assert server_app._is_loopback_host("localhost") is True
    assert server_app._is_loopback_host("::1") is True
    assert server_app._is_loopback_host("0.0.0.0") is False
    assert server_app._is_loopback_host("192.168.1.25") is False

    # Configured API token blocks unauthenticated /api calls and allows Bearer/Header/Cookie/?token=
    monkeypatch.setenv("BDF_STUDIO_API_TOKEN", "secret-token-123")
    server_app.set_runtime_security(api_token="secret-token-123", remote_mode=True)
    try:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/projects").status_code == 401
        assert client.get(f"/api/projects/{proj.id}", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get(f"/api/projects/{proj.id}", headers={"Authorization": "Bearer secret-token-123"}).status_code == 200
        assert client.get(f"/api/projects/{proj.id}", headers={"X-BDF-Studio-Token": "secret-token-123"}).status_code == 200
        assert client.get(f"/api/projects/{proj.id}?token=secret-token-123").status_code == 200

        bad_sess = client.post("/api/auth/session", json={"token": "wrong"})
        assert bad_sess.status_code == 401

        good_sess = client.post("/api/auth/session", json={"token": "secret-token-123"})
        assert good_sess.status_code == 200
        assert "bdf_studio_token=" in good_sess.headers.get("set-cookie", "")
        assert client.get(f"/api/projects/{proj.id}", cookies=good_sess.cookies).status_code == 200
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_p1_2_handoff_rejects_hidden_credential_dirs_symlinks_and_non_media_files(tmp_path: Path, monkeypatch):
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    with pytest.raises(ValueError, match="hidden or credential directory"):
        _validate_handoff_root_policy(ssh_dir.resolve(), Path.home().resolve(), is_windows=False, is_darwin=False)

    client = TestClient(server_app.app)
    res = client.put("/api/handoff/settings", json={"directory": str(ssh_dir), "enabled": True})
    assert res.status_code == 422

    # Valid handoff directory allows approved media extensions, rejects extensionless keys & symlinks
    valid_dir = tmp_path / "daw_handoff"
    valid_dir.mkdir()
    wav_file = valid_dir / "stem.wav"
    wav_file.write_bytes(b"RIFF")
    key_file = valid_dir / "id_rsa"
    key_file.write_text("SECRET", encoding="utf-8")
    pem_file = valid_dir / "secret.pem"
    pem_file.write_text("SECRET", encoding="utf-8")

    monkeypatch.setattr(server_app.handoff_service, "configured_directory", lambda: valid_dir.resolve())
    assert server_app.handoff_service.validate_file_in_directory(wav_file) == wav_file.resolve()
    with pytest.raises(ValueError, match="not permitted"):
        server_app.handoff_service.validate_file_in_directory(key_file)
    with pytest.raises(ValueError, match="not permitted"):
        server_app.handoff_service.validate_file_in_directory(pem_file)

    link_wav = valid_dir / "linked.wav"
    try:
        link_wav.symlink_to(wav_file)
    except (OSError, NotImplementedError):
        pass
    else:
        with pytest.raises(ValueError, match="symlink"):
            server_app.handoff_service.validate_file_in_directory(link_wav)

    # Remote mode restricts handoff directory outside DATA
    monkeypatch.setattr(server_app, "DATA", tmp_path / "server_data")
    (tmp_path / "server_data").mkdir()
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    server_app.set_runtime_security(api_token=None, remote_mode=True)
    try:
        blocked = client.put("/api/handoff/settings", json={"directory": str(outside), "enabled": True})
        assert blocked.status_code == 422
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_p1_3_bootstrap_installer_url_allowlist_and_remote_guard(tmp_path: Path, monkeypatch):
    manager = BootstrapInstallManager(tmp_path, EventBus(), command_builder=lambda **_kw: ["echo", "ok"])
    for bad_pypi in (
        "http://attacker.example/simple",
        "https://attacker.example/simple",
        "https://pypi.org@attacker.example/simple",
        "https://pypi.org/simple?next=evil",
    ):
        with pytest.raises(ValueError, match="untrusted pypi_mirror URL"):
            manager.start(profile="vocal", install_deps=True, pypi_mirror=bad_pypi)

    with pytest.raises(ValueError, match="untrusted hf_endpoint URL"):
        manager.start(profile="vocal", install_deps=True, hf_endpoint="https://evil.example/hf")

    res = manager.start(
        profile="vocal",
        install_deps=False,
        hf_endpoint="https://hf-mirror.com",
        pypi_mirror="https://pypi.tuna.tsinghua.edu.cn/simple",
    )
    assert res["status"] == "running"
    manager.cancel()

    client = TestClient(server_app.app)
    server_app.set_runtime_security(api_token=None, remote_mode=True)
    try:
        blocked = client.post("/api/system/install/start", json={"profile": "vocal", "install_deps": False})
        assert blocked.status_code == 403
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_p1_5_tauri_desktop_file_endpoints_authenticate_with_env_token(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(server_app, "_desktop_window_manager", None)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "EXPORTS", exports)
    monkeypatch.setenv("BDF_STUDIO_DESKTOP_SHELL", "tauri")
    monkeypatch.setenv("BDF_STUDIO_DESKTOP_TOKEN", "tauri-test-token-123")

    proj = store.create("Tauri Export")
    proj.tracks[0].notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    store.save(proj)
    out_mid = tmp_path / "out.mid"
    client = TestClient(server_app.app)

    no_hdr = client.post(
        "/api/desktop/export",
        json={"project_id": proj.id, "fmt": "mid", "target_path": str(out_mid)},
    )
    assert no_hdr.status_code == 403

    bad_hdr = client.post(
        "/api/desktop/export",
        json={"project_id": proj.id, "fmt": "mid", "target_path": str(out_mid)},
        headers={server_app.DESKTOP_FILE_TOKEN_HEADER: "wrong"},
    )
    assert bad_hdr.status_code == 403

    good = client.post(
        "/api/desktop/export",
        json={"project_id": proj.id, "fmt": "mid", "target_path": str(out_mid)},
        headers={server_app.DESKTOP_FILE_TOKEN_HEADER: "tauri-test-token-123"},
    )
    assert good.status_code == 200, good.text
    assert out_mid.read_bytes().startswith(b"MThd")

    caps = client.get("/api/desktop/capabilities").json()
    assert caps["desktop_mode"] is True and caps["backend"] == "tauri"


def test_p1_6_ufdata_nan_rejected_without_corrupting_existing_project(tmp_path: Path, monkeypatch):
    with pytest.raises(ValidationError):
        EnvelopePoint(ticks=0, value=float("nan"))
    with pytest.raises(ValidationError):
        PitchPoint(offset_ms=0.0, cents=float("inf"))

    nan_ufdata = tmp_path / "bad.ufdata"
    nan_ufdata.write_text(
        json.dumps(
            {
                "formatVersion": 1,
                "project": {
                    "name": "NaN Probe",
                    "tracks": [
                        {
                            "name": "Lead",
                            "notes": [{"key": 60, "tickOn": 0, "tickOff": 480, "lyric": "la"}],
                            "pitch": {"ticks": [0], "values": [float("nan")], "isAbsolute": False},
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="non-finite"):
        import_ufdata(nan_ufdata)

    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    proj = store.create("Original Valid")
    proj.tracks[0].notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    store.save(proj)
    before_bytes = store.path_for(proj.id).read_bytes()

    client = TestClient(server_app.app)
    res = client.post(
        f"/api/projects/{proj.id}/import-vocal-ufdata",
        files={"file": ("bad.ufdata", nan_ufdata.read_bytes(), "application/json")},
    )
    assert res.status_code == 422
    assert store.path_for(proj.id).read_bytes() == before_bytes
    assert store.get(proj.id).title == "Original Valid"


def test_p1_7_mandarin_jqx_u_syllables_map_to_palatal_y():
    cases = {
        "居": ["tɕ", "y"],
        "去": ["tɕʰ", "y"],
        "虚": ["ɕ", "y"],
        "军": ["tɕ", "yn"],
        "群": ["tɕʰ", "yn"],
        "全": ["tɕʰ", "yɛn"],
        "选": ["ɕ", "yɛn"],
        "决": ["tɕ", "yɛ"],
        "女": ["n", "y"],
    }
    for lyric, expected in cases.items():
        assert [t.symbol for t in mandarin_tokens(lyric)] == expected


def test_infra_desktop_packaging_release_powershell_and_corrupt_state(tmp_path: Path):
    stage_text = (ROOT / "scripts" / "stage_tauri_windows_runtime.py").read_text(encoding="utf-8")
    assert '"pyproject.toml"' in stage_text

    release_text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    publish_section = release_text.split("\n  publish:", 1)[1]
    assert "actions/checkout@v7" in publish_section
    assert "REPO: ${{ github.repository }}" in publish_section
    assert '--repo "${REPO}"' in publish_section

    ps1_text = (ROOT / "start.ps1").read_text(encoding="utf-8")
    assert "$PyLauncher = @(Resolve-Python310)" in ps1_text

    bad_state = tmp_path / "desktop_state.json"
    bad_state.write_bytes(b"\xff\xfe\xfd{invalid")
    loaded = load_desktop_state(bad_state)
    assert loaded["restore_subwindows"] is True and isinstance(loaded["main"], dict)


def test_eng_01_and_engine_local_03_t0_consonant_and_default_soundfont(monkeypatch):
    engine = DiffSingerEngine.__new__(DiffSingerEngine)
    resources = DsPhonemeResources(
        phoneme_to_id={"SP": 0, "AP": 1, "k": 2, "a": 3},
        language_to_id={"zh": 0},
    )
    resolved = [
        ResolvedNotePhonemes(
            note_index=0,
            note_id="n1",
            start_ms=0.0,
            end_ms=500.0,
            midi=60,
            phonemes=["k", "a"],
            is_vowel=[False, True],
            is_glide=[False, False],
        )
    ]
    segments, origin_ms, _notes = engine._build_initial_layout(resolved, resources, frame_ms=5.0)
    non_pad = [seg for seg in segments if not seg.is_rest]
    assert origin_ms < 0.0
    assert non_pad[0].phoneme == "k"
    assert non_pad[0].start_ms >= 0.0

    monkeypatch.delenv("BDF_STUDIO_DATA_DIR", raising=False)
    monkeypatch.delenv("BDF_STUDIO_DATA_DIR", raising=False)
    candidates = _soundfont_candidates()
    assert any(path.parent == ROOT / "data" / "soundfonts" for path in candidates)


def test_salvage_01_to_07_editing_validation_and_export_isolation(tmp_path: Path, monkeypatch):
    # SALVAGE-01 & SALVAGE-02: duplicate_track regenerates IDs and safely unfreezes frozen tracks
    proj = Project(title="Salvage", bpm=120, ppq=480)
    src = proj.add_track(Track(name="Src", type=TrackType.VOCAL, language="zh"))
    vc = VocalClip(name="V1", start_ticks=0, duration_ticks=960)
    src.vocal_clips = [vc]
    src.notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=vc.id)]
    src.midi_clips = [MidiClip(name="M1", start_ticks=0, duration_ticks=960, notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=60)])]
    src.effects = [EffectInstance(type="eq3")]
    src.unison_voices = [UnisonVoice(voice_id="zero-shot-reference")]
    src.instrument_unison_layers = [InstrumentUnisonLayer()]
    audio_clip = AudioClip(name="FrozenClip", path=str(tmp_path / "frozen.wav"), start_ticks=0, duration_ticks=960)
    src.clips = [audio_clip]
    editing.validate_project(proj)
    src.frozen = FrozenTrackState(
        audio_path=audio_clip.path,
        audio_clip_id=audio_clip.id,
        sample_rate=48000,
        duration_ticks=960,
        source_hash=freeze_source_hash(src),
        context_hash="b",
    )

    dup = editing.duplicate_track(proj, src.id)
    assert dup.id != src.id
    assert dup.frozen is None
    assert dup.clips == []
    assert dup.vocal_clips[0].id != src.vocal_clips[0].id
    assert dup.notes[0].clip_id == dup.vocal_clips[0].id
    assert dup.midi_clips[0].id != src.midi_clips[0].id
    assert dup.midi_clips[0].notes[0].id != src.midi_clips[0].notes[0].id
    assert dup.effects[0].id != src.effects[0].id
    assert dup.unison_voices[0].id != src.unison_voices[0].id
    assert dup.instrument_unison_layers[0].id != src.instrument_unison_layers[0].id

    # If validate_project fails during duplicate_track, project.tracks rolls back cleanly without orphan copy
    bad_proj = Project(title="Rollback", bpm=120, ppq=480)
    bad_src = bad_proj.add_track(Track(name="Frozen", type=TrackType.VOCAL))
    bad_src.notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")]
    bad_src.frozen = FrozenTrackState(
        audio_path=str(tmp_path / "frozen.wav"),
        audio_clip_id="clip_missing",
        sample_rate=48000,
        duration_ticks=480,
        source_hash="tampered-hash",
        context_hash="b",
    )
    with pytest.raises(FrozenTrackLockError):
        editing.duplicate_track(bad_proj, bad_src.id)
    assert [t.name for t in bad_proj.tracks] == ["Frozen"]

    # SALVAGE-03: update_note duration change clears unlocked derived phonemes or rescales locked phonemes
    unlocked_track = proj.add_track(Track(name="PhonemeReset", type=TrackType.VOCAL))
    n_unlocked = unlocked_track.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=60,
            lyric="你",
            phonemes=[Phoneme(symbol="n", start_ms=-45.0, duration_ms=45.0, is_vowel=False, locked=False), Phoneme(symbol="i", start_ms=0.0, duration_ms=500.0, is_vowel=True, locked=False)],
        )
    )
    updated_unlocked = editing.update_note(proj, unlocked_track.id, n_unlocked.id, {"duration_ticks": 960})
    assert updated_unlocked.phonemes[-1].start_ms + updated_unlocked.phonemes[-1].duration_ms == pytest.approx(1000.0)

    locked_track = proj.add_track(Track(name="PhonemeLocked", type=TrackType.VOCAL))
    n_locked = locked_track.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=60,
            lyric="你",
            phonemes=[
                Phoneme(symbol="n", start_ms=-45.0, duration_ms=45.0, is_vowel=False, locked=True),
                Phoneme(symbol="i", start_ms=0.0, duration_ms=500.0, is_vowel=True, locked=True),
            ],
        )
    )
    updated_locked = editing.update_note(proj, locked_track.id, n_locked.id, {"duration_ticks": 960})
    assert updated_locked.phonemes[0].start_ms == pytest.approx(-45.0)
    assert updated_locked.phonemes[0].duration_ms == pytest.approx(45.0)
    assert updated_locked.phonemes[1].duration_ms == pytest.approx(1000.0)

    # SALVAGE-04: merge_notes on two continuation '-' notes preserves '-' and continuation technique
    cont_track = proj.add_track(Track(name="Cont", type=TrackType.VOCAL))
    cont_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="啊"))
    c1 = cont_track.add_note(Note(start_ticks=480, duration_ticks=240, pitch=62, lyric="-", techniques=["continuation"]))
    c2 = cont_track.add_note(Note(start_ticks=720, duration_ticks=240, pitch=64, lyric="-", techniques=["continuation"]))
    merged_cont = editing.merge_notes(proj, cont_track.id, [c1.id, c2.id])
    assert merged_cont.lyric == "-"
    assert "continuation" in merged_cont.techniques

    # SALVAGE-05 & SALVAGE-06: deleted project PUT -> 404; invalid note/track/bus/controller -> 422
    store = ProjectStore(tmp_path / "api_projects")
    exports = tmp_path / "api_exports"
    exports.mkdir()
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "EXPORTS", exports)
    p1 = store.create("Shared Title")
    p1.tracks[0].notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="风"))
    midi_track = p1.add_track(Track(name="Keys", type=TrackType.MIDI))
    midi_clip = MidiClip(name="M", start_ticks=0, duration_ticks=480)
    midi_track.midi_clips = [midi_clip]
    bus = p1.add_bus(BusTrack(name="Bus1"))
    store.save(p1)
    p1_payload = store.get(p1.id).model_dump(mode="json")

    client = TestClient(server_app.app)
    assert client.post(f"/api/projects/{p1.id}/tracks/{p1.tracks[0].id}/notes", json={"start_ticks": 0, "duration_ticks": 0, "pitch": 200}).status_code == 422
    assert client.patch(f"/api/projects/{p1.id}/tracks/{p1.tracks[0].id}", json={"volume": None}).status_code == 422
    assert client.patch(f"/api/projects/{p1.id}/tracks/{p1.tracks[0].id}", json={"mute": "false"}).status_code == 422
    assert client.patch(f"/api/projects/{p1.id}/buses/{bus.id}", json={"mute": "false"}).status_code == 422
    assert client.patch(f"/api/projects/{p1.id}/buses/{bus.id}", json={"volume": None}).status_code == 422

    cid = midi_clip.id
    assert client.put(f"/api/projects/{p1.id}/midi-clips/{cid}/controllers/cc11", json={"points": [{"tick": 0, "value": 90}]}).status_code == 200
    assert client.put(f"/api/projects/{p1.id}/midi-clips/{cid}/controllers/cc11", json={"point": []}).status_code == 422
    saved_midi_track = store.get(p1.id).track(midi_track.id)
    assert len(saved_midi_track.midi_clips[0].controller_curves["cc11"]) == 1

    # SALVAGE-07: concurrent/same-title exports write to isolated per-project paths without cross-contamination
    p2 = store.create("Shared Title")
    p2.tracks[0].notes.append(Note(start_ticks=0, duration_ticks=480, pitch=67, lyric="雨"))
    store.save(p2)

    def _get_abc(pid: str):
        return client.get(f"/api/projects/{pid}/export/abc")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_get_abc, p1.id)
        f2 = pool.submit(_get_abc, p2.id)
        r1, r2 = f1.result(), f2.result()
    assert r1.status_code == 200 and r2.status_code == 200
    assert "C4" in r1.text and "G4" not in r1.text
    assert "G4" in r2.text and "C4" not in r2.text
    lrc1 = client.get(f"/api/projects/{p1.id}/export/lrc")
    lrc2 = client.get(f"/api/projects/{p2.id}/export/lrc")
    assert lrc1.status_code == 200 and lrc2.status_code == 200
    assert "风" in lrc1.text and "雨" not in lrc1.text
    assert "雨" in lrc2.text and "风" not in lrc2.text
    assert (exports / p1.id / "Shared Title.abc").is_file()
    assert (exports / p2.id / "Shared Title.abc").is_file()

    # Delete then stale PUT -> 404 (no resurrection)
    assert client.delete(f"/api/projects/{p1.id}").status_code == 200
    assert client.put(f"/api/projects/{p1.id}", json=p1_payload).status_code == 404
    assert client.get(f"/api/projects/{p1.id}").status_code == 404
