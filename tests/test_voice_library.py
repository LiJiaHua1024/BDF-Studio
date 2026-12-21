import io
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.voice_library import PREMADE_VOICE_LICENSE, VoiceLibrary


def custom_voice_items(library):
    return [voice for voice in library.list() if voice.origin == "custom"]


def wav_bytes(seconds=0.5, sr=24000):
    buffer = io.BytesIO()
    t = np.arange(int(seconds * sr)) / sr
    sf.write(buffer, 0.1 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")
    buffer.seek(0)
    return buffer


def test_voice_library_create_list_rename_delete_persists(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    voice = library.create("My Singer!.wav", wav_bytes())
    assert voice.duration_seconds == pytest.approx(0.5, rel=0.02)
    assert voice.sample_rate == 24000
    assert voice.channels == 1
    assert voice.size_bytes > 1000
    assert "My_Singer_" in voice.path or "My_Singer" in voice.path

    reloaded = VoiceLibrary(tmp_path / "voices")
    assert [item.id for item in custom_voice_items(reloaded)] == [voice.id]
    renamed = reloaded.rename(voice.id, "Lead reference")
    assert renamed.name == "Lead reference"
    assert VoiceLibrary(tmp_path / "voices").get(voice.id).name == "Lead reference"

    deleted = reloaded.delete(voice.id)
    assert deleted.id == voice.id
    assert custom_voice_items(reloaded) == []
    assert not (tmp_path / "voices" / (voice.id + "_My_Singer_.wav")).exists()


def test_voice_library_rejects_non_audio_and_too_short_files(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    with pytest.raises(ValueError, match="unsupported"):
        library.create("notes.txt", io.BytesIO(b"not audio"))
    with pytest.raises(ValueError, match="readable audio"):
        library.create("broken.wav", io.BytesIO(b"not audio"))
    with pytest.raises(ValueError, match="too short"):
        library.create("tiny.wav", wav_bytes(seconds=0.01))
    assert custom_voice_items(library) == []
    assert list((tmp_path / "voices").glob("*.wav")) == []


def test_voice_library_quality_metrics_and_warnings_are_truthful(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    clean = library.create("clean.wav", wav_bytes(seconds=3.0))
    assert clean.peak_level == pytest.approx(0.1, abs=0.01)
    assert clean.clipping_ratio == 0
    assert clean.silence_ratio < 0.05
    assert clean.voiced_seconds == pytest.approx(3.0, abs=0.05)
    assert clean.quality_warnings == []

    clipped_buffer = io.BytesIO()
    t = np.arange(24000 * 3) / 24000
    sf.write(clipped_buffer, np.sign(np.sin(2 * np.pi * 220 * t)), 24000, format="WAV", subtype="PCM_16")
    clipped_buffer.seek(0)
    clipped = library.create("clipped.wav", clipped_buffer)
    assert clipped.peak_level >= 0.999
    assert clipped.clipping_ratio > 0.001
    assert any("clipped" in warning for warning in clipped.quality_warnings)

    short = library.create("short.wav", wav_bytes(seconds=0.5))
    assert any("shorter than 2s" in warning for warning in short.quality_warnings)


def test_voice_library_trimmed_copy_preserves_source_and_reanalyzes(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    source = library.create("source.wav", wav_bytes(seconds=3.0))
    trimmed = library.create_trimmed_copy(source.id, 1.0, 2.5)
    assert trimmed.id != source.id
    assert trimmed.source_voice_id == source.id
    assert trimmed.trim_start_seconds == pytest.approx(1.0)
    assert trimmed.trim_end_seconds == pytest.approx(2.5)
    assert trimmed.duration_seconds == pytest.approx(1.5, abs=0.02)
    assert trimmed.sample_rate == source.sample_rate
    assert trimmed.channels == source.channels
    assert Path(trimmed.path).exists() and Path(source.path).exists()
    data, sr = sf.read(trimmed.path)
    assert sr == source.sample_rate
    assert len(data) == pytest.approx(1.5 * source.sample_rate, abs=2)
    assert [item.id for item in custom_voice_items(library)][:2] == [trimmed.id, source.id]


def test_voice_library_trim_rejects_invalid_ranges(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    source = library.create("source.wav", wav_bytes(seconds=1.0))
    for start, end in [(-0.1, 0.5), (0.5, 0.5), (0.9, 1.2)]:
        with pytest.raises(ValueError):
            library.create_trimmed_copy(source.id, start, end)
    assert len(custom_voice_items(library)) == 1


def test_voice_delete_cleanup_rejects_or_unassigns_project_references(tmp_path):
    from bdf_studio.core.models import Project, Track
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.core.voice_operations import delete_voice_with_project_cleanup

    store = ProjectStore(tmp_path / "projects")
    library = VoiceLibrary(tmp_path / "voices")
    voice = library.create("source.wav", wav_bytes(seconds=1.0))
    project = Project(title="Uses voice")
    track = project.add_track(Track(name="Lead", voice_id=voice.id, reference_voice_path=voice.path))
    store.save(project)

    with pytest.raises(RuntimeError, match="voice is in use"):
        delete_voice_with_project_cleanup(store, library, voice.id)
    assert library.get(voice.id).id == voice.id

    published = []
    result = delete_voice_with_project_cleanup(store, library, voice.id, unassign=True, publish_project=published.append)
    assert result["unassigned"] == 1
    assert result["deleted"]["id"] == voice.id
    reloaded = store.get(project.id)
    assert reloaded.track(track.id).voice_id == ""
    assert reloaded.track(track.id).reference_voice_path is None
    assert [item.id for item in published] == [project.id]
    assert custom_voice_items(library) == []


def test_bundled_open_demo_voices_are_truthful_and_immutable(tmp_path):
    from bdf_studio.core.models import Track, TrackType
    from bdf_studio.engines.soulx import _reference_language_for_track
    from bdf_studio.server.render_service import RenderService

    library = VoiceLibrary(tmp_path / "voices")
    premade = [voice for voice in library.list() if voice.origin == "premade-open-demo"]
    assert [voice.id for voice in premade] == ["premade-studio-female-en", "premade-studio-male-en"]
    assert all(Path(voice.path).exists() for voice in premade)
    assert all(Path(voice.path).suffix == ".wav" for voice in premade)
    assert all(voice.license_label == PREMADE_VOICE_LICENSE and "CC BY 4.0" in voice.license_label for voice in premade)
    assert {voice.native_language for voice in premade} == {"en"}
    assert library.get("premade-studio-female-en").name == "Studio Vocal · Female (Clear)"
    assert library.get("premade-studio-male-en").name == "Studio Vocal · Male (Warm)"

    for voice in premade:
        assert voice.sample_rate == 44100
        assert voice.channels == 1
        assert voice.quality_warnings == []
        assert voice.clipping_ratio == 0.0
        assert voice.peak_level <= 0.90
        assert -20.5 <= voice.rms_dbfs <= -16.0
        assert voice.voiced_seconds >= 8.0
        for lang in ("zh", "yue", "mixed", "en"):
            track = Track(name="Lead", type=TrackType.VOCAL, language=lang, voice_id=voice.id)
            assert _reference_language_for_track(track, Path(voice.path)) == "English"

    for legacy_id in ("premade-soulx-demo-zh", "premade-soulx-demo-en"):
        legacy_track = Track(name="Legacy", type=TrackType.VOCAL, language="zh", voice_id=legacy_id)
        resolved = RenderService._resolve_single_vocal_reference(legacy_track)
        assert resolved.voice_id == "premade-studio-female-en"
        assert resolved.reference_voice_path and Path(resolved.reference_voice_path).exists()

    with pytest.raises(ValueError, match="cannot be renamed"):
        library.rename("premade-studio-female-en", "renamed")
    with pytest.raises(ValueError, match="cannot be deleted"):
        library.delete("premade-studio-male-en")
    assert len([voice for voice in library.list() if voice.origin == "premade-open-demo"]) == 2


def test_bundled_open_demo_voice_can_be_trimmed_into_custom_copy(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    source = library.get("premade-studio-male-en")
    trimmed = library.create_trimmed_copy(source.id, 1.0, 2.5)
    assert trimmed.origin == "custom"
    assert trimmed.source_voice_id == source.id
    assert trimmed.license_label == source.license_label
    assert trimmed.native_language == source.native_language
    assert Path(trimmed.path).resolve().parent == (tmp_path / "voices").resolve()
    assert Path(trimmed.path).exists() and Path(source.path).exists()
    assert library.get(trimmed.id).duration_seconds == pytest.approx(1.5, abs=0.03)


def test_voice_library_likes_recents_are_persistent_validated_and_pruned(tmp_path):
    library = VoiceLibrary(tmp_path / "voices")
    custom = library.create("source.wav", wav_bytes(seconds=1.0))
    premade_id = "premade-studio-female-en"

    library.set_voice_like(custom.id, True)
    library.set_voice_like(premade_id, True)
    library.record_voice_use(premade_id)
    library.record_voice_use(custom.id)
    library.record_voice_use(premade_id)

    payload = library.library_payload()
    assert payload["likes"] == [custom.id, premade_id]
    assert [item["voice_id"] for item in payload["recent"]][:2] == [premade_id, custom.id]
    assert payload["recent"][0]["at"] >= payload["recent"][1]["at"]
    assert "Local BDF Studio voice-library state only" in payload["truth"]

    reloaded = VoiceLibrary(tmp_path / "voices")
    assert reloaded.load_library_state()["likes"] == [custom.id, premade_id]
    reloaded.set_voice_like(custom.id, False)
    assert reloaded.load_library_state()["likes"] == [premade_id]
    with pytest.raises(KeyError):
        reloaded.set_voice_like("missing", True)
    with pytest.raises(KeyError):
        reloaded.record_voice_use("missing")

    reloaded.delete(custom.id)
    pruned = reloaded.load_library_state()
    assert custom.id not in pruned["likes"]
    assert all(item["voice_id"] != custom.id for item in pruned["recent"])


def test_voice_api_serves_bundled_demo_and_keeps_it_immutable(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    monkeypatch.setattr(app_module, "voice_library", VoiceLibrary(tmp_path / "voices"))
    client = TestClient(app_module.app)
    listed = client.get("/api/voices")
    assert listed.status_code == 200
    premade = [item for item in listed.json() if item["origin"] == "premade-open-demo"]
    assert len(premade) == 2
    assert all("CC BY 4.0" in item["license_label"] for item in premade)

    audio = client.get("/api/voices/premade-studio-male-en/audio")
    assert audio.status_code == 200
    assert len(audio.content) > 1000
    assert client.patch("/api/voices/premade-studio-male-en", json={"name": "new"}).status_code == 422
    assert client.delete("/api/voices/premade-studio-male-en").status_code == 422

    trimmed = client.post("/api/voices/premade-studio-male-en/trim", json={"start_seconds": 1.0, "end_seconds": 2.0})
    assert trimmed.status_code == 200
    assert trimmed.json()["origin"] == "custom"
    assert trimmed.json()["source_voice_id"] == "premade-studio-male-en"
    assert trimmed.json()["license_label"] == premade[1]["license_label"]

    library_payload = client.get("/api/voice-library")
    assert library_payload.status_code == 200
    assert len(library_payload.json()["voices"]) == 3
    custom_id = trimmed.json()["id"]
    liked = client.put(f"/api/voice-library/likes/{custom_id}", json={"liked": True})
    assert liked.status_code == 200
    assert liked.json()["likes"] == [custom_id]
    recent = client.post(f"/api/voice-library/recent/{custom_id}")
    assert recent.status_code == 200
    assert recent.json()["recent"][0]["voice_id"] == custom_id
    assert client.put("/api/voice-library/likes/missing", json={"liked": True}).status_code == 404
    assert client.post("/api/voice-library/recent/missing").status_code == 404


def test_cli_and_mcp_voice_library_atoms_use_same_persistent_library(tmp_path, monkeypatch):
    import argparse
    import json

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp

    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(mcp, "DATA", tmp_path)
    monkeypatch.setattr(cli, "notify_voice_library", lambda payload: None)
    monkeypatch.setattr(mcp, "notify_voice_library", lambda payload: None)
    source = tmp_path / "reference.wav"
    t = np.arange(24000) / 24000
    sf.write(source, 0.1 * np.sin(2 * np.pi * 220 * t), 24000)

    imported = json.loads(mcp.import_voice(str(source), "Agent Singer"))
    assert imported["name"] == "Agent Singer"
    assert imported["duration_seconds"] == pytest.approx(1.0, rel=0.02)
    assert json.loads(cli_json(cli.cmd_list_voices, argparse.Namespace()))[0]["id"] == imported["id"]

    trimmed = json.loads(cli_json(cli.cmd_trim_voice, argparse.Namespace(voice=imported["id"], start_seconds=0.2, end_seconds=0.8)))
    assert trimmed["source_voice_id"] == imported["id"]
    assert trimmed["duration_seconds"] == pytest.approx(0.6, abs=0.02)

    renamed = json.loads(mcp.rename_voice(trimmed["id"], "Trimmed agent voice"))
    assert renamed["name"] == "Trimmed agent voice"
    liked = json.loads(mcp.like_voice(imported["id"], True))
    assert liked["likes"] == [imported["id"]]
    cli_liked = json.loads(cli_json(cli.cmd_like_voice, argparse.Namespace(voice="premade-studio-male-en", unlike=False)))
    assert cli_liked["likes"][-1] == "premade-studio-male-en"
    used = json.loads(cli_json(cli.cmd_record_voice_use, argparse.Namespace(voice=imported["id"])))
    assert used["recent"][0]["voice_id"] == imported["id"]
    library_listing = json.loads(cli_json(cli.cmd_list_voice_library, argparse.Namespace()))
    assert imported["id"] in library_listing["likes"]
    assert json.loads(mcp.list_voice_library())["recent"][0]["voice_id"] == imported["id"]

    deleted = json.loads(mcp.delete_voice(trimmed["id"]))
    assert deleted["ok"] is True
    assert len([item for item in json.loads(cli_json(cli.cmd_list_voices, argparse.Namespace())) if item["origin"] == "custom"]) == 1


def cli_json(func, args):
    import contextlib
    import io as std_io
    import json

    buffer = std_io.StringIO()
    with contextlib.redirect_stdout(buffer):
        func(args)
    return json.dumps(json.loads(buffer.getvalue()))


def test_svc_transpose_options_validate_and_persist_in_render_job(tmp_path):
    from bdf_studio.core.models import RenderMode
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.server.render_service import RenderService

    store = ProjectStore(tmp_path / "projects")
    project = store.create("SVC transpose")
    service = RenderService(store, tmp_path / "renders")
    source = tmp_path / "source.wav"
    t = np.arange(24000) / 24000
    sf.write(source, 0.1 * np.sin(2 * np.pi * 220 * t), 24000)

    job = service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(source), pitch_shift=-3)
    assert job.pitch_shift == -3
    assert job.auto_shift is False
    auto = service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(source), auto_shift=True)
    assert auto.pitch_shift == 0
    assert auto.auto_shift is True

    with pytest.raises(ValueError, match="between -24"):
        service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(source), pitch_shift=25)
    with pytest.raises(ValueError, match="either automatic"):
        service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(source), pitch_shift=2, auto_shift=True)
    with pytest.raises(ValueError, match="only to SVC"):
        service.create_job(project.id, RenderMode.SVS_SCORE, track_id=project.tracks[0].id, pitch_shift=99)


def test_fixture_svc_manual_pitch_shift_is_real_measurable_dsp(tmp_path, monkeypatch):
    pytest.importorskip("librosa")
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    from bdf_studio.engines.fixture import FixtureVocalEngine

    source = tmp_path / "source.wav"
    reference = tmp_path / "reference.wav"
    sr = 24000
    t = np.arange(sr) / sr
    sf.write(source, 0.2 * np.sin(2 * np.pi * 220 * t), sr)
    sf.write(reference, 0.2 * np.sin(2 * np.pi * 220 * t), sr)
    out = tmp_path / "converted.wav"
    FixtureVocalEngine().convert_voice(source, reference, out, pitch_shift=2)
    data, out_sr = sf.read(out)
    assert out_sr == sr
    assert len(data) == pytest.approx(sr, rel=0.02)
    spectrum = np.abs(np.fft.rfft(data[:sr]))
    peak_hz = np.fft.rfftfreq(sr, 1 / sr)[int(np.argmax(spectrum))]
    assert peak_hz == pytest.approx(220 * 2 ** (2 / 12), rel=0.035)


def test_project_save_is_atomic_for_concurrent_readers(tmp_path):
    import threading

    from bdf_studio.core.models import Project, Track

    project = Project(title="Atomic persistence")
    project.add_track(Track(name="Lead"))
    path = tmp_path / "atomic.bdfproj"
    project.save(path)
    failures = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                Project.load(path)
            except Exception as exc:
                failures.append(str(exc))
                return

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        for index in range(80):
            project.title = f"Atomic persistence {index}"
            project.save(path)
    finally:
        stop.set()
        for thread in threads:
            thread.join()

    assert failures == []
    assert Project.load(path).title == "Atomic persistence 79"
    assert list(tmp_path.glob("*.tmp")) == []
