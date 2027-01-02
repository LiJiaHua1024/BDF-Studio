from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import types
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.cli as cli
import bdf_studio.core.audio_editing as audio_editing_mod
import bdf_studio.importers.audio as audio_importer
import bdf_studio.mcp_server as mcp_server
import bdf_studio.server.app as server_app
from bdf_studio.core.editing import validate_project
from bdf_studio.core.fx_library import apply_chain_to_project, chain_for_target
from bdf_studio.core.models import (
    AudioClip,
    BusTrack,
    Note,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
)
from bdf_studio.core.phonemes import PhonemeError
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import (
    delete_pool_entry,
    load_pool_index,
    pool_root,
    record_pool_entry,
    rename_pool_entry,
)
from bdf_studio.engines.soulx import _english_override_tokens, _english_words
from bdf_studio.importers.svp import import_svp
from bdf_studio.server.render_service import RenderService


def _write_wav(path: Path, seconds: float = 0.4, sr: int = 24000) -> Path:
    samples = int(round(seconds * sr))
    t = np.arange(samples, dtype=np.float32) / sr
    sf.write(path, 0.1 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")
    return path


def _extract_iss_section(iss_text: str, section_name: str) -> str:
    header = f"[{section_name}]"
    lines = iss_text.splitlines()
    collecting = False
    collected: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if stripped.lower() == header.lower():
                collecting = True
                continue
            if collecting:
                break
        if collecting:
            collected.append(line)
    assert collecting, f"Missing section {header} in bdf-studio.iss"
    return "\n".join(collected)


def test_windows_inno_script_encoding_process_hook_and_legacy_bridge():
    windows_dir = Path(__file__).resolve().parent.parent / "src-tauri" / "windows"
    iss_raw = (windows_dir / "bdf-studio.iss").read_bytes()
    assert iss_raw.startswith(b"\xef\xbb\xbf"), "bdf-studio.iss must keep UTF-8 BOM so ISCC reads Chinese text on en-US runners"
    iss = iss_raw.decode("utf-8-sig")
    assert "stop-processes.ps1" in iss
    ps1_raw = (windows_dir / "stop-processes.ps1").read_bytes()
    assert ps1_raw.isascii()
    ps1_text = ps1_raw.decode("ascii")
    assert "Get-BdfProcess -Snapshot $procs" in ps1_text
    assert "if ($targets.Count -gt 0)" in ps1_text
    assert "Compression=lzma2/normal" in iss
    assert "SolidCompression=yes" in iss

    # Keep the pre-install helper at chunk 0 with solidbreak on the next entry so
    # ExtractTemporaryFile never seeks through the full solid runtime stream.
    files_lines = [
        line.strip() for line in _extract_iss_section(iss, "Files").splitlines()
        if line.strip().lower().startswith("source:")
    ]
    assert len(files_lines) >= 4
    assert files_lines[0] == 'Source: "stop-processes.ps1"; Flags: dontcopy noencryption'
    assert "{#MyMainExe}" in files_lines[1] and "solidbreak" in files_lines[1].lower()
    assert "{#MyRuntimeDir}" in files_lines[2]
    assert files_lines[3] == 'Source: "stop-processes.ps1"; DestDir: "{app}\\resources"; Flags: ignoreversion'

    # Process cleanup skips PowerShell when no matching app/runtime process exists and pumps
    # Windows messages during interactive waits instead of freezing the wizard UI thread.
    assert "HasPotentiallyRunningBdfProcess" in iss
    assert "ExecHiddenWithPump" in iss
    assert "ShellExecuteExW" in iss
    assert "WaitForSingleObject" in iss
    assert "PeekMessageW" in iss
    assert "TranslateMessage(var lpMsg: TWndMsg)" in iss
    assert "DispatchMessageW(var lpMsg: TWndMsg)" in iss
    assert "WAIT_OBJECT_0" in iss
    assert "Pos('~', Root) > 0" in iss
    assert "IsBlockingHelperRunning" in iss
    assert "procedure CancelButtonClick(" in iss

    assert "HasCmdSwitch('/P') and HasCmdSwitch('/UPDATE')" in iss
    assert "ShouldAutoStartAfterUpdate" in iss
    assert "ShouldShowInteractiveLaunchCheckbox" in iss
    assert "((CurPageID = wpSelectTasks) or (CurPageID = wpReady))" in iss
    assert "WizardSelectTasks('!desktopicon')" in iss
    assert "DirExistsWarning=no" in iss
    assert "ClearEnvironmentVariableW('BDF_INSTALL_DIR', 0)" in iss
    assert "ClearEnvironmentVariableW('BDF_NSIS_INSTDIR', 0)" in iss
    assert not (windows_dir / "hooks.nsh").exists(), "obsolete NSIS hooks.nsh should stay removed"


def test_windows_inno_cleanup_removes_runtime_cache_and_legacy_nsis_keys():
    windows_dir = Path(__file__).resolve().parent.parent / "src-tauri" / "windows"
    iss = (windows_dir / "bdf-studio.iss").read_text(encoding="utf-8-sig")

    # Upgrade cleanup replaces blocking [InstallDelete] DelTree with atomic same-volume rename
    # of only {app}\resources\runtime followed by message-pumping deletion in ssPostInstall, while
    # preserving rollback on cancel and never recursively deleting {app} or traversing reparse points.
    install_delete_present = any(
        line.strip().lower() == "[installdelete]" for line in iss.splitlines()
    )
    assert not install_delete_present, "Blocking [InstallDelete] section should stay replaced by rename+pump cleanup"
    assert "STAGED_RUNTIME_PREFIX = '.bdf-runtime-old-';" in iss
    assert "procedure StageOldRuntimeForCleanup(" in iss
    assert "RuntimeDir := AddBackslash(ResourcesDir) + 'runtime';" in iss
    assert "RenameFile(RuntimeDir, Candidate)" in iss
    assert "FILE_ATTRIBUTE_REPARSE_POINT" in iss
    assert "StageOldRuntimeForCleanup(ExpandConstant('{app}'), not WizardSilent);" in iss
    assert "DelTreeWithPump(StagedOldRuntimeDir, not WizardSilent)" in iss
    assert "procedure DeinitializeSetup();" in iss
    assert "CleanupStagedOldRuntimes(ExpandConstant('{app}\\resources'), not UninstallSilent);" in iss

    # Runtime bytecode caches (__pycache__/*.nbc/*.nbi) appear after install and must be cleared
    # cleanly on uninstall, while never recursively deleting {app} itself.
    uninstall_delete = _extract_iss_section(iss, "UninstallDelete")
    recursive_uninstall = [
        line.strip() for line in uninstall_delete.splitlines()
        if line.strip().lower().startswith("type: filesandordirs")
    ]
    assert recursive_uninstall == ['Type: filesandordirs; Name: "{app}\\resources\\runtime"']
    assert 'Type: dirifempty; Name: "{app}\\resources"' in uninstall_delete
    assert 'Type: dirifempty; Name: "{app}"' in uninstall_delete

    # File associations use uninsdeletekeyifempty and backup/restore third-party defaults in [Code].
    registry_sec = _extract_iss_section(iss, "Registry")
    for ext in (".bdfproj", ".ustx", ".svp"):
        assert f'Subkey: "Software\\Classes\\{ext}"; Flags: uninsdeletekeyifempty' in registry_sec
        assert f'Subkey: "Software\\Classes\\{ext}\\OpenWithProgids"' in registry_sec
    assert "ASSOC_BACKUP_VALUE = 'BDFStudio_backup'" in iss
    assert "procedure AssociateExtension(" in iss
    assert "procedure UnassociateExtension(" in iss

    # Legacy NSIS cleanup is gated on matching the legacy install directory so switching directories
    # interactively never orphans the legacy NSIS uninstall entry.
    assert "LEGACY_NSIS_UNINST_KEY = 'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\BDF Studio'" in iss
    assert "LEGACY_NSIS_PRODUCT_KEY = 'Software\\bdf\\BDF Studio'" in iss
    assert "MatchesLegacyDir := (LegacyDir <> '') and SamePath(LegacyDir, AppDir);" in iss
    assert "if MatchesLegacyDir or MatchesUninstDir then" in iss
    assert "Pos('unins000.exe', LowerCase(OldUninstCmd)) = 0" in iss
    assert "RegDeleteKeyIncludingSubkeys(HKCU, LEGACY_NSIS_PRODUCT_KEY)" in iss
    assert "RegDeleteKeyIfEmpty(HKCU, LEGACY_NSIS_MANU_KEY)" in iss


def test_inno_builder_rejects_old_iscc_handles_empty_env_and_prerelease_versions(tmp_path, monkeypatch):
    from scripts import build_windows_inno_installer as builder

    assert builder._to_numeric_version("0.1.3") == "0.1.3.0"
    assert builder._to_numeric_version("0.1.3-beta.1") == "0.1.3.0"
    assert builder._to_numeric_version("0.1.3-rc.1") == "0.1.3.0"

    pf86 = tmp_path / "pf86"
    pf64 = tmp_path / "pf64"
    old_inno = pf86 / "Inno Setup 6" / "ISCC.exe"
    new_inno = pf64 / "Inno Setup 7" / "ISCC.exe"
    rel_trap = tmp_path / "Programs" / "Inno Setup 7" / "ISCC.exe"
    for p in (old_inno, new_inno, rel_trap):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"MZ")

    versions = {
        old_inno: (6, 4, 0),
        new_inno: (7, 1, 1),
        rel_trap: (7, 1, 1),
        Path("Programs") / "Inno Setup 7" / "ISCC.exe": (7, 1, 1),
    }
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(builder, "_probe_iscc_version", lambda p: versions.get(p))
    monkeypatch.setenv("ProgramFiles(x86)", str(pf86))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "missing"))
    monkeypatch.setenv("LOCALAPPDATA", "")
    monkeypatch.delenv("ISCC_PATH", raising=False)
    monkeypatch.setattr(builder.shutil, "which", lambda _name: None)

    # Empty LOCALAPPDATA must not match relative Programs\Inno Setup 7, and 6.4.0 must be skipped.
    assert builder._find_iscc() is None

    # Adding 7.1.1 under ProgramFiles should be discovered cleanly.
    monkeypatch.setenv("ProgramFiles", str(pf64))
    assert builder._find_iscc() == new_inno

    # Strict inno_dir_only mode (used by CI --ensure-inno-setup --inno-dir) must ignore system ISCC.
    empty_tool_dir = tmp_path / "ci-inno-7"
    empty_tool_dir.mkdir()
    assert builder._find_iscc(empty_tool_dir, min_version=(7, 0, 0), inno_dir_only=True) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows installer script")
def test_windows_installer_script_stops_only_bdf_processes(tmp_path):
    script = Path(__file__).resolve().parent.parent / "src-tauri" / "windows" / "stop-processes.ps1"
    install_dir = tmp_path / "BDF \u5b89\u88c5 dir"
    executables = {
        "shell": install_dir / "bdf-studio.exe",
        "sidecar": install_dir / "resources" / "runtime" / "python" / "python.exe",
        "unrelated_in_install_dir": install_dir / "tools" / "unrelated.exe",
        "outside": tmp_path / "outside" / "python.exe",
    }
    ping = Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE"
    processes = {}
    try:
        for name, exe in executables.items():
            exe.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ping, exe)
            processes[name] = subprocess.Popen(
                [str(exe), "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            env={**os.environ, "BDF_INSTALL_DIR": str(install_dir)},
            capture_output=True,
            timeout=90,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        processes["shell"].wait(timeout=10)
        processes["sidecar"].wait(timeout=10)
        assert processes["unrelated_in_install_dir"].poll() is None
        assert processes["outside"].poll() is None
    finally:
        for proc in processes.values():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def test_soulx_english_g2p_fallback_supports_tion_schwa_nasal():
    phoneset = {
        "en_AA0",
        "en_AH0",
        "en_EH0",
        "en_IY0",
        "en_M",
        "en_N",
        "en_OW0",
        "en_S",
        "en_SH",
        "en_Z",
    }
    tokens = _english_override_tokens(["ʃ", "ən"], phoneset)
    assert tokens == ["en_SH-AH0-N"]
    words = _english_words("emotion's", phoneset)
    assert words


def test_svp_import_normalizes_extreme_preonset_ratios_and_survives_http_edit(
    tmp_path: Path, monkeypatch
):
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    store = ProjectStore(projects_dir)
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    svp_payload = {
        "version": 135,
        "time": {
            "meter": [{"index": 0, "numerator": 4, "denominator": 4}],
            "tempo": [{"position": 0, "bpm": 120.0}],
        },
        "library": [],
        "tracks": [
            {
                "name": "Lead",
                "mainRef": {"groupID": "grp-main", "blickOffset": 0, "isInstrumental": False},
                "mainGroup": {
                    "uuid": "grp-main",
                    "name": "Main",
                    "notes": [
                        {
                            "onset": 0,
                            "duration": 352800000,  # ~240ms: very short 5% pre-vowel (< 35ms raw)
                            "pitch": 60,
                            "lyrics": "是",
                            "phonemes": "sh i",
                            "attributes": {"dur": [0.05, 0.95]},
                        },
                        {
                            "onset": 705600000,
                            "duration": 705600000,  # ~500ms: long 40% pre-vowel (> 90ms raw)
                            "pitch": 62,
                            "lyrics": "是",
                            "phonemes": "sh i",
                            "attributes": {"dur": [0.4, 0.6]},
                        },
                    ],
                    "parameters": {},
                },
                "groups": [],
                "mixer": {"gainDecibel": 0.0, "pan": 0.0, "mute": False, "solo": False},
            }
        ],
    }
    raw_bytes = json.dumps(svp_payload).encode("utf-8")
    svp_file = tmp_path / "extremes.svp"
    svp_file.write_bytes(raw_bytes)

    imported = import_svp(svp_file)
    validate_project(imported)
    notes = imported.vocal_tracks()[0].notes
    for note in notes:
        vowels = [p for p in note.phonemes if p.is_vowel]
        assert vowels and abs(vowels[0].start_ms) <= 0.75
        pre = [p for p in note.phonemes if not p.is_vowel and p.start_ms < 0]
        assert pre and 35.0 <= abs(min(p.start_ms for p in pre)) <= 95.0

    up = client.post("/api/import/svp", files={"file": ("extremes.svp", raw_bytes, "application/octet-stream")})
    assert up.status_code == 200
    proj = up.json()
    saved_res = client.put(f"/api/projects/{proj['id']}", json=proj)
    assert saved_res.status_code == 200


def test_fx_library_supports_bus_targets(tmp_path: Path):
    project = Project(title="Bus Chain")
    bus = project.add_bus(BusTrack(name="Vocal Bus"))
    additions = apply_chain_to_project(project, bus.id, "bdf_vocal_cleanup", tmp_path)
    assert len(additions) >= 1
    assert chain_for_target(project, bus.id) == bus.effects
    assert len(chain_for_target(project, bus.id)) == len(additions)
    with pytest.raises(KeyError):
        chain_for_target(project, "missing-target-id")


def test_mcp_cancel_render_job_forwards_foreign_jobs_before_local_cancel(
    tmp_path: Path, monkeypatch
):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("MCP Cancel")
    renders = tmp_path / "renders"
    service = RenderService(store, renders)
    foreign_job = RenderJob(
        project_id=project.id,
        mode=RenderMode.TEXT2MUSIC,
        status=RenderJobStatus.QUEUED,
        message="queued on server",
    )
    service.jobs[foreign_job.id] = foreign_job
    monkeypatch.setattr(mcp_server, "store", store)
    monkeypatch.setattr(mcp_server, "render_service", service)
    monkeypatch.setattr(mcp_server, "loopback_server_base_url", lambda: "http://127.0.0.1:8765")

    called: list[str] = []

    class _FakeResp:
        def __init__(self, payload: dict):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return json.dumps(self._payload).encode("utf-8")

    def _fake_urlopen(req, timeout=1.0):
        called.append(req.full_url)
        return _FakeResp({"id": foreign_job.id, "status": "canceled", "via": "server"})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    out = json.loads(mcp_server.cancel_render_job(foreign_job.id))
    assert out["via"] == "server"
    assert called == [f"http://127.0.0.1:8765/api/jobs/{foreign_job.id}/cancel"]
    assert foreign_job.id not in service._cancel_tokens

    running_job = RenderJob(
        project_id=project.id,
        mode=RenderMode.SVS_SCORE,
        status=RenderJobStatus.RUNNING,
        message="running on server",
    )
    service.jobs[running_job.id] = running_job
    service._persist_jobs()

    def _unreachable(_req, timeout=1.0):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _unreachable)
    with pytest.raises(RuntimeError, match="owned by another live process"):
        mcp_server.cancel_render_job(running_job.id)


def test_sound_pool_concurrent_writes_preserve_index_entries(tmp_path: Path):
    project_id = "proj_pool_lock"
    root = pool_root(tmp_path, project_id)
    seed_src = _write_wav(tmp_path / "seed.wav")
    seed = record_pool_entry(tmp_path, project_id, seed_src, {"name": "seed", "prompt": "seed"})
    delete_src = _write_wav(tmp_path / "to_delete.wav")
    to_delete = record_pool_entry(tmp_path, project_id, delete_src, {"name": "del", "prompt": "del"})

    errors: list[BaseException] = []
    barrier = threading.Barrier(6)

    def _worker_add(idx: int):
        try:
            src = _write_wav(tmp_path / f"add_{idx}.wav")
            barrier.wait(timeout=5.0)
            record_pool_entry(tmp_path, project_id, src, {"name": f"take-{idx}", "prompt": "synth"})
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _worker_rename():
        try:
            barrier.wait(timeout=5.0)
            rename_pool_entry(root, seed["id"], "seed renamed")
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _worker_delete():
        try:
            barrier.wait(timeout=5.0)
            delete_pool_entry(root, to_delete["id"])
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker_add, args=(i,)) for i in range(4)]
    threads.append(threading.Thread(target=_worker_rename))
    threads.append(threading.Thread(target=_worker_delete))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)

    assert errors == []
    entries = load_pool_index(root)
    names = {entry["name"] for entry in entries}
    assert len(entries) == 5
    assert "seed renamed" in names
    assert to_delete["id"] not in {entry["id"] for entry in entries}
    for i in range(4):
        assert f"take-{i}" in names


def test_asr_to_midi_importers_and_tools_validate_lyrics_before_saving(
    tmp_path: Path, monkeypatch
):
    projects_dir = tmp_path / "projects"
    uploads_dir = tmp_path / "uploads"
    projects_dir.mkdir()
    uploads_dir.mkdir()
    store = ProjectStore(projects_dir)
    wav = _write_wav(uploads_dir / "asr_take.wav")

    monkeypatch.setattr(
        audio_importer,
        "audio_to_midi_notes",
        lambda path, project: [Note(start_ticks=0, duration_ticks=480, pitch=60)],
    )
    monkeypatch.setattr(
        audio_importer,
        "transcribe_lyric_words",
        lambda path: ([{"text": "bonjour", "start": 0.02, "end": 0.35}], "fr"),
    )
    with pytest.raises(PhonemeError):
        audio_importer.project_from_audio(wav, "French ASR")

    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)
    with wav.open("rb") as handle:
        resp = client.post("/api/import/audio", files={"file": ("asr_take.wav", handle, "audio/wav")})
    assert resp.status_code == 422

    # Also verify CLI and MCP clip-vocal-to-midi reject uneditable extracted vocal tracks.
    project = store.create("Clip Validate")
    audio_track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(wav), start_ticks=0, duration_ticks=960)
    audio_track.clips.append(clip)
    store.save(project)

    def _invalid_extract(target_proj, _clip):
        bad_track = target_proj.add_track(Track(name="Bad Extract", type=TrackType.VOCAL, language="fr"))
        bad_track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="bonjour"))
        return bad_track, {"note_count": 1}

    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(cli, "vocal_midi_track_from_clip", _invalid_extract)
    with pytest.raises(SystemExit):
        cli.cmd_clip_vocal_to_midi(
            types.SimpleNamespace(project=project.id, track=audio_track.id, clip=clip.id)
        )
    assert len(store.get(project.id).tracks) == len(project.tracks)

    monkeypatch.setattr(mcp_server, "store", store)
    monkeypatch.setattr(mcp_server, "UPLOADS", uploads_dir)
    monkeypatch.setattr(mcp_server, "vocal_midi_track_from_clip", _invalid_extract)
    with pytest.raises(PhonemeError):
        asyncio.run(mcp_server.clip_vocal_to_midi(project.id, audio_track.id, clip.id))
    assert len(store.get(project.id).tracks) == len(project.tracks)
    assert audio_editing_mod.vocal_midi_track_from_clip is not None
