import json
import os
import subprocess
import sys

import pytest

from bdf_studio.core.models import Note, Project, Track
from bdf_studio.core.project_store import ProjectStore


def create_project(data):
    store = ProjectStore(data / "projects")
    project = Project(title="Manual Phoneme Agent")
    track = Track(name="Lead")
    note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hello")
    track.add_note(note)
    project.add_track(track)
    store.save(project)
    return project, track, note


def run_cli_raw(data, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=os.getcwd(),
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )


def run_cli(data, *args):
    result = run_cli_raw(data, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_cli_manual_phonemes_use_project_timing_and_invalid_input_does_not_mutate(tmp_path):
    data = tmp_path / "data"
    project, track, note = create_project(data)

    result = run_cli(data, "apply-manual-phonemes", project.id, track.id, note.id, "--symbols", "h ə l oʊ")
    phonemes = result["note"]["phonemes"]
    assert [item["symbol"] for item in phonemes] == ["h", "ə", "l", "oʊ"]
    assert phonemes[0]["start_ms"] < 0
    assert phonemes[1]["start_ms"] == 0
    assert phonemes[1]["is_vowel"] is True
    persisted = ProjectStore(data / "projects").get(project.id).track(track.id).note(note.id)
    assert [item.symbol for item in persisted.phonemes] == ["h", "ə", "l", "oʊ"]

    before = [item.model_dump(mode="json") for item in persisted.phonemes]
    consonants_only = run_cli_raw(data, "apply-manual-phonemes", project.id, track.id, note.id, "--symbols", "p t")
    assert consonants_only.returncode != 0
    assert "no vowel phoneme" in consonants_only.stderr + consonants_only.stdout
    placeholder = run_cli_raw(data, "apply-manual-phonemes", project.id, track.id, note.id, "--symbols", "la")
    assert placeholder.returncode != 0
    assert "placeholder phoneme" in placeholder.stderr + placeholder.stdout
    after = ProjectStore(data / "projects").get(project.id).track(track.id).note(note.id)
    assert [item.model_dump(mode="json") for item in after.phonemes] == before


@pytest.mark.asyncio
async def test_mcp_manual_phonemes_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track, note = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "apply_manual_phonemes" in {tool.name for tool in tools.tools}
            result = await session.call_tool(
                "apply_manual_phonemes",
                {"project_id": project.id, "track_id": track.id, "note_id": note.id, "symbols": ["m", "u", "n"]},
            )
            payload = json.loads(result.content[0].text)
            assert [item["symbol"] for item in payload["note"]["phonemes"]] == ["m", "u", "n"]
            assert payload["note"]["phonemes"][0]["start_ms"] < 0
            readback = await session.call_tool("get_project", {"project_id": project.id})
            stored = json.loads(readback.content[0].text)
            stored_track = next(item for item in stored["tracks"] if item["id"] == track.id)
            stored_note = next(item for item in stored_track["notes"] if item["id"] == note.id)
            assert [item["symbol"] for item in stored_note["phonemes"]] == ["m", "u", "n"]
