import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import RenderMode
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server.render_service import RenderService, postprocess_generated_sound

ROOT = Path(__file__).resolve().parent.parent


def make_service(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("sound-generator-test")
    project.bpm = 120
    store.save(project)
    return store, RenderService(store, tmp_path / "renders"), project


def test_sound_generator_text_selection_integration_and_validation(tmp_path, monkeypatch):
    store, service, project = make_service(tmp_path, monkeypatch)
    job = service.create_job(
        project.id,
        RenderMode.SOUND_GENERATE,
        caption="heavy rain on cobblestone",
        start_s=1.0,
        end_s=3.5,
        sound_pitch_shift=0.0,
        sound_loudness=1.0,
    )
    assert job.arrangement_start_ticks == 960
    assert job.duration_seconds == pytest.approx(2.5)
    result = asyncio.run(service.run_music_generation(job.id, None, job.caption, 1.0, 3.5))
    assert result.status == "completed"
    assert result.mode == "sound_generate"
    audio, sr = read_audio(Path(result.output_path))
    assert len(audio) / sr == pytest.approx(2.5, abs=0.02)
    updated = store.get(project.id)
    track = next(track for track in updated.tracks if track.created_by_job_id == job.id)
    assert track.name == "Sound Generator"
    assert track.type == "audio"
    clip = track.clips[0]
    assert clip.start_ticks == 960
    assert clip.duration_ticks == 2400
    assert clip.label == "Generated sound"

    for start, end, match in [
        (-0.1, 2.0, "nonnegative"),
        (0.0, 0.5, "between 1 and 120"),
        (0.0, 121.0, "between 1 and 120"),
    ]:
        with pytest.raises(ValueError, match=match):
            service.create_job(project.id, RenderMode.SOUND_GENERATE, caption="rain", start_s=start, end_s=end)
    with pytest.raises(ValueError, match="non-empty prompt"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, caption=" ", start_s=0.0, end_s=2.0)
    with pytest.raises(ValueError, match="at most 1000"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, caption="x" * 1001, start_s=0.0, end_s=2.0)
    with pytest.raises(ValueError, match="pitch shift"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, caption="rain", start_s=0.0, end_s=2.0, sound_pitch_shift=13)
    with pytest.raises(ValueError, match="loudness"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, caption="rain", start_s=0.0, end_s=2.0, sound_loudness=2.1)
    with pytest.raises(ValueError, match="lyrics apply"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, caption="rain", lyrics="not supported", start_s=0.0, end_s=2.0)


def test_sound_generator_reference_and_cli(tmp_path, monkeypatch):
    store, service, project = make_service(tmp_path, monkeypatch)
    sr = 24000
    t = np.arange(int(sr * 1.2)) / sr
    reference = tmp_path / "texture.wav"
    sf.write(str(reference), (0.1 * np.sin(2 * np.pi * 180 * t)).astype(np.float32), sr)
    job = service.create_job(
        project.id,
        RenderMode.SOUND_GENERATE,
        source_audio=str(reference),
        caption="use the texture as a metallic ambience",
        start_s=2.0,
        end_s=5.0,
        sound_pitch_shift=0.0,
        sound_loudness=1.0,
    )
    assert job.source_end_s == pytest.approx(1.2)
    assert "sound_inputs" in job.source_audio
    assert job.source_audio != str(reference)
    # Mutating the user-writable original after validation must not change the durable job input.
    sf.write(str(reference), np.zeros(int(sr * 31.0), dtype=np.float32), sr)
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption, 2.0, 5.0))
    assert result.status == "completed"
    audio, output_sr = read_audio(Path(result.output_path))
    assert len(audio) / output_sr == pytest.approx(3.0, abs=0.03)
    clip = next(clip for track in store.get(project.id).tracks for clip in track.clips if clip.created_by_job_id == job.id)
    assert clip.start_ticks == 1920
    assert clip.duration_ticks == pytest.approx(2880, abs=20)

    oversized = tmp_path / "oversized.wav"
    sf.write(str(oversized), np.zeros(int(sr * 30.2), dtype=np.float32), sr)
    with pytest.raises(ValueError, match="at most 30 seconds"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, source_audio=str(oversized), caption="too long", start_s=0.0, end_s=2.0)
    with pytest.raises(ValueError, match="does not exist"):
        service.create_job(project.id, RenderMode.SOUND_GENERATE, source_audio=str(tmp_path / "missing.wav"), caption="missing", start_s=0.0, end_s=2.0)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "sound-generate", project.id,
            "--start", "0.5", "--end", "2.0", "--prompt", "cold wind through trees",
            "--pitch", "2", "--loudness", "0.75",
        ],
        cwd=ROOT,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    payload = json.loads(cli.stdout)
    assert payload["mode"] == "sound_generate"
    assert payload["sound_pitch_shift"] == pytest.approx(2.0)
    assert payload["sound_loudness"] == pytest.approx(0.75)
    cli_clip = next(clip for track in store.get(project.id).tracks for clip in track.clips if clip.created_by_job_id == payload["id"])
    assert cli_clip.start_ticks == 480


def test_sound_postprocess_loudness_and_pitch_are_real(tmp_path):
    sr = 24000
    t = np.arange(sr) / sr
    source = tmp_path / "sound.wav"
    sf.write(str(source), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr, subtype="PCM_24")

    quiet = tmp_path / "quiet.wav"
    sf.write(str(quiet), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr, subtype="PCM_24")
    postprocess_generated_sound(quiet, 0.0, 0.5)
    original_audio, _ = read_audio(source)
    quiet_audio, _ = read_audio(quiet)
    assert np.sqrt(np.mean(quiet_audio ** 2)) / np.sqrt(np.mean(original_audio ** 2)) == pytest.approx(0.5, abs=0.03)

    for semitones in [-12, -7, -2, 2, 7, 12]:
        exact = tmp_path / f"exact-{semitones}.wav"
        sf.write(str(exact), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr, subtype="PCM_24")
        postprocess_generated_sound(exact, float(semitones), 1.0)
        exact_audio, exact_sr = read_audio(exact)
        assert exact_sr == sr
        assert len(exact_audio) == sr
        tail = exact_audio[-int(sr * 0.02):]
        assert float(np.sqrt(np.mean(np.square(tail)))) > 0.01

    pitched = tmp_path / "pitched.wav"
    sf.write(str(pitched), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr, subtype="PCM_24")
    postprocess_generated_sound(pitched, 12.0, 1.0)
    pitched_audio, pitched_sr = read_audio(pitched)
    assert len(pitched_audio) == sr
    mono = pitched_audio.mean(axis=1)
    spectrum = np.abs(np.fft.rfft(mono))
    frequencies = np.fft.rfftfreq(len(mono), 1.0 / pitched_sr)
    dominant = frequencies[int(np.argmax(spectrum[10:])) + 10]
    assert dominant == pytest.approx(440.0, abs=15.0)


@pytest.mark.asyncio
async def test_sound_generator_mcp_tool(tmp_path):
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
            assert "sound_generate" in {tool.name for tool in tools.tools}
            created = await session.call_tool("create_project", {"title": "MCP Sound"})
            project = json.loads(created.content[0].text)
            generated = await session.call_tool(
                "sound_generate",
                {"project_id": project["id"], "start_s": 0.0, "end_s": 1.5, "prompt": "soft room tone", "pitch": 0, "loudness": 1},
            )
            job = json.loads(generated.content[0].text)
            assert job["mode"] == "sound_generate"
            assert job["status"] == "completed"
            fetched = await session.call_tool("get_project", {"project_id": project["id"]})
            payload = json.loads(fetched.content[0].text)
            clip = next(clip for track in payload["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == job["id"])
            assert clip["start_ticks"] == 0
            assert clip["duration_ticks"] == 1440


def test_sound_loop_ready_cli_agent_roundtrip(tmp_path, monkeypatch):
    store, _service, project = make_service(tmp_path, monkeypatch)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "sound-generate", project.id,
            "--start", "0", "--end", "1.2", "--prompt", "loopable vinyl texture",
            "--loop-ready", "--loop-crossfade-ms", "250",
        ],
        cwd=ROOT,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    payload = json.loads(cli.stdout)
    assert payload["sound_loop_ready"] is True
    assert payload["sound_loop_crossfade_ms"] == pytest.approx(250.0)
    assert payload["sound_loop_beats"] == 3
    assert payload["duration_seconds"] == pytest.approx(1.5)
    audio, sr = read_audio(Path(payload["output_path"]))
    assert len(audio) / sr == pytest.approx(1.5, abs=0.001)
    clip = next(clip for track in store.get(project.id).tracks for clip in track.clips if clip.created_by_job_id == payload["id"])
    assert clip.duration_ticks == 1440


@pytest.mark.asyncio
async def test_sound_loop_ready_mcp_agent_roundtrip(tmp_path):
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
            created = await session.call_tool("create_project", {"title": "MCP Loop Sound"})
            project = json.loads(created.content[0].text)
            generated = await session.call_tool(
                "sound_generate",
                {
                    "project_id": project["id"],
                    "start_s": 0.0,
                    "end_s": 1.2,
                    "prompt": "loopable room tone",
                    "loop_ready": True,
                    "loop_crossfade_ms": 250.0,
                },
            )
            assert not generated.isError, generated.content[0].text
            job = json.loads(generated.content[0].text)
            assert job["sound_loop_ready"] is True
            assert job["sound_loop_crossfade_ms"] == pytest.approx(250.0)
            assert job["sound_loop_beats"] == 3
            assert job["duration_seconds"] == pytest.approx(1.5)
            audio, sr = read_audio(Path(job["output_path"]))
            assert len(audio) / sr == pytest.approx(1.5, abs=0.001)
