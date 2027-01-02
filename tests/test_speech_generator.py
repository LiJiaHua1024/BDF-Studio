import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from bdf_studio.core.audio import read_audio, true_peak_db
from bdf_studio.core.models import RenderMode
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.speech import CURATED_PIPER_VOICES, parse_speech_script
from bdf_studio.server.render_service import RenderService

ROOT = Path(__file__).resolve().parent.parent


def make_service(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("speech-generator-test")
    project.bpm = 120
    store.save(project)
    return store, RenderService(store, tmp_path / "renders"), project


def test_speech_script_parser_and_validation():
    segments = parse_speech_script(
        "Opening words. @en_US-ryan-medium A second speaker answers. @zh_CN-huayan-medium 你好，世界。",
        "en_US-lessac-medium",
    )
    assert [(item.voice, item.text) for item in segments] == [
        ("en_US-lessac-medium", "Opening words."),
        ("en_US-ryan-medium", "A second speaker answers."),
        ("zh_CN-huayan-medium", "你好，世界。"),
    ]
    assert len(CURATED_PIPER_VOICES) >= 6
    with pytest.raises(ValueError, match="unknown speech speaker mention"):
        parse_speech_script("@en_US-missing-medium hello", "en_US-lessac-medium")
    with pytest.raises(ValueError, match="unsupported Piper speech voice"):
        parse_speech_script("hello", "missing")
    with pytest.raises(ValueError, match="at most 3000"):
        parse_speech_script("x" * 3001, "en_US-lessac-medium")
    crowded = " @".join(f"{voice} text" for voice in sorted(CURATED_PIPER_VOICES)[:5])
    with pytest.raises(ValueError, match="at most 4 distinct"):
        parse_speech_script("@" + crowded, "en_US-lessac-medium")


def test_piper_true_peak_ceiling_rewrites_only_hot_pcm(tmp_path):
    import soundfile as sf

    from bdf_studio.engines.speech import apply_true_peak_ceiling

    hot = tmp_path / "hot.wav"
    sf.write(str(hot), np.ones((4410, 1), dtype=np.float32), 44100, subtype="PCM_24")
    apply_true_peak_ceiling(hot)
    audio, sr = read_audio(hot)
    assert sr == 44100
    assert true_peak_db(audio, sr) <= -0.9

    quiet = tmp_path / "quiet.wav"
    sf.write(str(quiet), np.full((4410, 1), 0.2, dtype=np.float32), 44100, subtype="PCM_24")
    before = quiet.read_bytes()
    apply_true_peak_ceiling(quiet)
    assert quiet.read_bytes() == before


def test_speech_generator_fixture_integration_validation_and_recovery(tmp_path, monkeypatch):
    store, service, project = make_service(tmp_path, monkeypatch)
    script = "@en_US-lessac-medium Hello there. @zh_CN-huayan-medium 你好世界。"
    job = service.create_job(
        project.id,
        RenderMode.SPEECH_GENERATE,
        caption=script,
        arrangement_start_ticks=960,
        speech_voice="en_US-lessac-medium",
        speech_speed=1.2,
        speech_pitch=2.0,
        speech_loudness=0.8,
    )
    assert job.mode == RenderMode.SPEECH_GENERATE
    assert job.speech_voices == ["en_US-lessac-medium", "zh_CN-huayan-medium"]
    assert job.engine == "explicit CI speech fixture"
    assert job.arrangement_start_ticks == 960
    assert service._can_recover(job)
    result = asyncio.run(service.run_music_generation(job.id, None, script))
    assert result.status == "completed", result.error
    audio, sr = read_audio(Path(result.output_path))
    assert len(audio) / sr > 0.5
    assert float(np.max(np.abs(audio))) > 0.01
    updated = store.get(project.id)
    track = next(track for track in updated.tracks if track.created_by_job_id == job.id)
    assert track.name == "Speech Generator"
    assert track.type == "audio"
    clip = track.clips[0]
    assert clip.label == "Generated speech"
    assert clip.start_ticks == 960
    assert clip.duration_ticks and clip.duration_ticks > 240

    fast = service.create_job(project.id, RenderMode.SPEECH_GENERATE, caption="Speed comparison text", arrangement_start_ticks=0, speech_voice="en_US-lessac-medium", speech_speed=2.0)
    slow = service.create_job(project.id, RenderMode.SPEECH_GENERATE, caption="Speed comparison text", arrangement_start_ticks=0, speech_voice="en_US-lessac-medium", speech_speed=0.5)
    fast_result = asyncio.run(service.run_music_generation(fast.id, None, fast.caption))
    slow_result = asyncio.run(service.run_music_generation(slow.id, None, slow.caption))
    fast_audio, fast_sr = read_audio(Path(fast_result.output_path))
    slow_audio, slow_sr = read_audio(Path(slow_result.output_path))
    assert len(slow_audio) / slow_sr > (len(fast_audio) / fast_sr) * 1.4

    for kwargs, match in [
        ({"caption": " "}, "non-empty script"),
        ({"caption": "hello", "arrangement_start_ticks": None}, "arrangement_start_ticks"),
        ({"caption": "hello", "arrangement_start_ticks": -1}, "nonnegative"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "speech_speed": 2.1}, "speed"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "speech_pitch": 13}, "pitch"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "speech_loudness": 0.4}, "loudness"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "source_audio": "x.wav"}, "does not accept"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "reference_voice": "voice"}, "does not accept"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "start_s": 0.0}, "not a time-selection duration"),
        ({"caption": "hello", "arrangement_start_ticks": 0, "duration_seconds": 2.0}, "not a time-selection duration"),
    ]:
        merged = {"arrangement_start_ticks": 0, "speech_voice": "en_US-lessac-medium", **kwargs}
        with pytest.raises(ValueError, match=match):
            service.create_job(project.id, RenderMode.SPEECH_GENERATE, **merged)
    with pytest.raises(ValueError, match="speech voice/speed/pitch/loudness"):
        service.create_job(project.id, RenderMode.TEXT2MUSIC, caption="music", duration_seconds=2.0, speech_speed=1.2)


def test_speech_generator_endpoint_rejects_irrelevant_and_unknown_fields(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "render_service", service)
    client = TestClient(app_module.app)
    project = store.create("speech endpoint validation")
    valid = {
        "caption": "Spoken endpoint validation.",
        "arrangement_start_ticks": 0,
        "speech_voice": "en_US-lessac-medium",
        "speech_speed": 1.0,
        "speech_pitch": 0.0,
        "speech_loudness": 1.0,
    }
    for key, value in [
        ("source_audio", "x.wav"),
        ("reference_voice", "voice"),
        ("duration_seconds", 2.0),
        ("start_s", 0.0),
        ("lyrics", "wrong mode"),
        ("speech_pitchh", 12),
        ("totally_unknown_field", True),
    ]:
        before = len(service.jobs)
        response = client.post(f"/api/projects/{project.id}/render/speech-generate", json={**valid, key: value})
        assert response.status_code == 422, (key, response.text)
        assert len(service.jobs) == before
    response = client.post(f"/api/projects/{project.id}/render/speech-generate", json=valid)
    assert response.status_code == 200, response.text
    assert response.json()["engine"] == "explicit CI speech fixture"


def test_speech_generator_cli_and_mcp(tmp_path, monkeypatch):
    store, service, project = make_service(tmp_path, monkeypatch)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "speech-generate", project.id,
            "--start-ticks", "480", "--script", "A cli spoken line.", "--voice", "en_US-lessac-medium",
            "--speed", "1.25", "--pitch", "2", "--loudness", "0.75",
        ],
        cwd=ROOT,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    payload = json.loads(cli.stdout)
    assert payload["mode"] == "speech_generate"
    assert payload["speech_speed"] == pytest.approx(1.25)
    assert payload["speech_pitch"] == pytest.approx(2.0)
    assert payload["speech_loudness"] == pytest.approx(0.75)
    clip = next(clip for track in store.get(project.id).tracks for clip in track.clips if clip.created_by_job_id == payload["id"])
    assert clip.start_ticks == 480


@pytest.mark.asyncio
async def test_speech_generator_mcp_tool(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "speech_generate" in {tool.name for tool in tools.tools}
            created = await session.call_tool("create_project", {"title": "MCP Speech"})
            project = json.loads(created.content[0].text)
            generated = await session.call_tool(
                "speech_generate",
                {"project_id": project["id"], "arrangement_start_ticks": 960, "script": "Agent speech verification.", "voice": "en_US-lessac-medium", "speed": 1, "pitch": 0, "loudness": 1},
            )
            job = json.loads(generated.content[0].text)
            assert job["mode"] == "speech_generate"
            assert job["status"] == "completed"
            fetched = await session.call_tool("get_project", {"project_id": project["id"]})
            payload = json.loads(fetched.content[0].text)
            clip = next(clip for track in payload["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == job["id"])
            assert clip["start_ticks"] == 960
            assert clip["label"] == "Generated speech"


@pytest.mark.skipif(os.environ.get("BDF_STUDIO_TEST_REAL_PIPER") != "1", reason="real Piper validation downloads open voice weights")
def test_real_piper_multispeaker_when_enabled(tmp_path):
    from bdf_studio.engines.speech import PiperSpeechEngine

    output = tmp_path / "real-speech.wav"
    PiperSpeechEngine(tmp_path / "voices").synthesize(
        output,
        "@en_US-lessac-medium Hello there. @zh_CN-huayan-medium 你好，世界。",
        "en_US-lessac-medium",
        1.0,
    )
    audio, sr = read_audio(output)
    assert sr == 44100
    assert len(audio) / sr > 0.8
    assert float(np.max(np.abs(audio))) > 0.05
