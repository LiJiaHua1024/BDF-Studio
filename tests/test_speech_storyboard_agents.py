import json
import os
import subprocess
import sys

import pytest


def run_cli_raw(tmp_path, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )


def run_cli(tmp_path, *args):
    result = run_cli_raw(tmp_path, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def storyboard_rows():
    return [
        {"voice": "en_US-lessac-medium", "text": "first controlled line", "speed": 1.25, "pitch": 2.0, "pause_after_ms": 240.0},
        {"voice": "zh_CN-huayan-medium", "text": "第二行", "speed": 0.9, "pitch": -1.0, "pause_after_ms": 80.0},
    ]


def test_cli_speech_storyboard_parse_lifecycle_and_exact_rows_generation(tmp_path):
    project = run_cli(tmp_path, "create-project", "--title", "CLI speech storyboard")

    parsed = run_cli(
        tmp_path,
        "parse-speech-storyboard",
        project["id"],
        "--script", "@en_US-lessac-medium first line @zh_CN-huayan-medium 第二行",
    )
    assert [row["voice"] for row in parsed["rows"]] == ["en_US-lessac-medium", "zh_CN-huayan-medium"]
    assert parsed["rows"][0]["pause_after_ms"] == pytest.approx(160.0)

    rows = storyboard_rows()
    saved = run_cli(tmp_path, "set-speech-storyboard", project["id"], "--rows-json", json.dumps(rows, ensure_ascii=False))
    assert saved["rows"] == rows
    loaded = run_cli(tmp_path, "get-speech-storyboard", project["id"])
    assert loaded["rows"] == rows

    generated = run_cli(tmp_path, "speech-generate", project["id"], "--start-ticks", "480", "--rows-json", json.dumps(rows, ensure_ascii=False))
    assert generated["speech_rows"] == rows
    assert generated["arrangement_start_ticks"] == 480
    assert generated["status"] == "completed"

    malformed = run_cli_raw(tmp_path, "set-speech-storyboard", project["id"], "--rows-json", json.dumps([{"voice": "not-a-voice", "text": "bad"}]))
    assert malformed.returncode != 0
    assert "unsupported Piper speech voice" in malformed.stderr + malformed.stdout


@pytest.mark.asyncio
async def test_mcp_speech_storyboard_parse_lifecycle_and_exact_rows_generation(tmp_path):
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
            names = {tool.name for tool in tools.tools}
            assert {"parse_speech_storyboard", "get_speech_storyboard", "set_speech_storyboard"}.issubset(names)

            created = await session.call_tool("create_project", {"title": "MCP speech storyboard"})
            project = json.loads(created.content[0].text)
            parsed = await session.call_tool(
                "parse_speech_storyboard",
                {"project_id": project["id"], "script": "@en_US-lessac-medium first line @zh_CN-huayan-medium 第二行"},
            )
            parsed_rows = json.loads(parsed.content[0].text)["rows"]
            assert [row["voice"] for row in parsed_rows] == ["en_US-lessac-medium", "zh_CN-huayan-medium"]

            rows = storyboard_rows()
            saved = await session.call_tool("set_speech_storyboard", {"project_id": project["id"], "rows": rows})
            assert json.loads(saved.content[0].text)["rows"] == rows
            loaded = await session.call_tool("get_speech_storyboard", {"project_id": project["id"]})
            assert json.loads(loaded.content[0].text)["rows"] == rows

            generated = await session.call_tool(
                "speech_generate",
                {"project_id": project["id"], "arrangement_start_ticks": 480, "speech_rows": rows},
            )
            payload = json.loads(generated.content[0].text)
            assert payload["speech_rows"] == rows
            assert payload["arrangement_start_ticks"] == 480
            assert payload["status"] == "completed"


def test_cli_speech_single_line_preview_writes_exact_independent_wav(tmp_path):
    import soundfile as sf

    project = run_cli(tmp_path, "create-project", "--title", "CLI speech preview")
    normal = tmp_path / "line-normal.wav"
    fast = tmp_path / "line-fast.wav"
    text = "this controlled preview line is long enough to measure speed"
    first = run_cli(
        tmp_path,
        "speech-preview-line",
        project["id"],
        "--text", text,
        "--voice", "en_US-lessac-medium",
        "--speed", "1.0",
        "--pitch", "2.0",
        "--output", str(normal),
    )
    second = run_cli(
        tmp_path,
        "speech-preview-line",
        project["id"],
        "--text", text,
        "--voice", "en_US-lessac-medium",
        "--speed", "2.0",
        "--pitch", "2.0",
        "--output", str(fast),
    )
    assert first["output_path"] == str(normal)
    assert first["job_created"] is False
    assert first["row"]["text"] == text
    normal_audio, normal_sr = sf.read(str(normal))
    fast_audio, fast_sr = sf.read(str(fast))
    assert normal_sr == fast_sr
    assert len(normal_audio) > len(fast_audio) * 1.7
    assert second["duration_seconds"] < first["duration_seconds"]

    invalid_output = tmp_path / "invalid.wav"
    invalid = run_cli_raw(
        tmp_path,
        "speech-preview-line",
        project["id"],
        "--text", text,
        "--voice", "not-a-voice",
        "--output", str(invalid_output),
    )
    assert invalid.returncode != 0
    assert "unsupported Piper speech voice" in invalid.stderr + invalid.stdout
    assert not invalid_output.exists()


@pytest.mark.asyncio
async def test_mcp_speech_single_line_preview_writes_exact_independent_wav(tmp_path):
    pytest.importorskip("mcp")
    import soundfile as sf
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
            assert "preview_speech_line" in {tool.name for tool in tools.tools}
            created = await session.call_tool("create_project", {"title": "MCP speech preview"})
            project = json.loads(created.content[0].text)
            output = tmp_path / "mcp-line.wav"
            result = await session.call_tool(
                "preview_speech_line",
                {
                    "project_id": project["id"],
                    "text": "one independent controlled row for preview",
                    "voice": "en_US-lessac-medium",
                    "speed": 1.5,
                    "pitch": -2.0,
                    "output_path": str(output),
                },
            )
            payload = json.loads(result.content[0].text)
            assert payload["output_path"] == str(output)
            assert payload["job_created"] is False
            assert payload["row"]["pause_after_ms"] == 0.0
            audio, sample_rate = sf.read(str(output))
            assert sample_rate > 0 and len(audio) > 1000


def test_speech_storyboard_persistence_malformed_file_fails_closed(tmp_path):
    from bdf_studio.core.speech_storyboard import (
        load_speech_storyboard_rows,
        save_speech_storyboard_rows,
        speech_storyboard_path,
    )

    data = tmp_path / "data"
    assert load_speech_storyboard_rows(data, "missing-project") == []
    path = speech_storyboard_path(data, "project-a")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"rows": [{"voice": "not-a-voice", "text": "bad"}]}', encoding="utf-8")
    assert load_speech_storyboard_rows(data, "project-a") == []
    rows = storyboard_rows()
    assert save_speech_storyboard_rows(data, "project-a", rows) == rows
    assert load_speech_storyboard_rows(data, "project-a") == rows


def test_empty_storyboard_is_durable_but_not_generatable(tmp_path):
    from bdf_studio.core.models import RenderMode
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.core.speech_storyboard import (
        load_speech_storyboard_rows,
        save_speech_storyboard_rows,
    )
    from bdf_studio.server.render_service import RenderService

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = store.create("empty storyboard")
    assert save_speech_storyboard_rows(data, project.id, []) == []
    assert load_speech_storyboard_rows(data, project.id) == []
    service = RenderService(store, data / "renders")
    before = len(service.jobs)
    with pytest.raises(ValueError, match="at least one row"):
        service.create_job(project.id, RenderMode.SPEECH_GENERATE, caption="", arrangement_start_ticks=0, speech_rows=[])
    assert len(service.jobs) == before, "empty generation input must not create a job"
