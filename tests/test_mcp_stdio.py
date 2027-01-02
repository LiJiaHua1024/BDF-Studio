import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import AudioClip, Track, TrackType, VideoClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import pool_root, record_pool_entry, resolve_pool_audio


@pytest.mark.asyncio
async def test_mcp_stdio_create_project_and_add_note(tmp_path, monkeypatch):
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
            assert {"create_project", "add_note", "export_project", "import_audio_project", "duplicate_project", "delete_project", "cancel_render_job", "add_layer_candidates", "commit_add_layer_candidate"}.issubset(names)
            created = await session.call_tool("create_project", {"title": "MCP Smoke"})
            project = json.loads(created.content[0].text)
            track_id = project["tracks"][0]["id"]
            note = await session.call_tool(
                "add_note",
                {
                    "project_id": project["id"],
                    "track_id": track_id,
                    "start_ticks": 0,
                    "duration_ticks": 480,
                    "pitch": 60,
                    "lyric": "你",
                },
            )
            payload = json.loads(note.content[0].text)
            assert payload["phonemes"][0]["start_ms"] < 0
            assert payload["phonemes"][1]["start_ms"] == 0

            batch = await session.call_tool(
                "batch_add_notes",
                {
                    "project_id": project["id"],
                    "track_id": track_id,
                    "notes": [{"start_ticks": 480, "duration_ticks": 480, "pitch": 62, "lyric": "好"}],
                },
            )
            batch_notes = json.loads(batch.content[0].text)
            assert len(batch_notes) == 1
            updated = await session.call_tool(
                "update_note",
                {"project_id": project["id"], "track_id": track_id, "note_id": batch_notes[0]["id"], "patch": {"pitch": 64}},
            )
            assert json.loads(updated.content[0].text)["pitch"] == 64
            lane = await session.call_tool(
                "set_expression_lane",
                {"project_id": project["id"], "track_id": track_id, "lane": "dynamic", "points": [{"ticks": 0, "value": 0.5}, {"ticks": 960, "value": 1.0}]},
            )
            assert len(json.loads(lane.content[0].text)) == 2
            breath = await session.call_tool(
                "upsert_breath",
                {"project_id": project["id"], "track_id": track_id, "breath": {"start_ticks": 960, "duration_ticks": 120, "intensity": 1.4, "timbre": "strong"}},
            )
            breath_payload = json.loads(breath.content[0].text)
            assert breath_payload["intensity"] == 1.4

            media = tmp_path / "agent_clip.wav"
            sf.write(media, np.zeros(2400, dtype=np.float32), 24000)
            clip = await session.call_tool(
                "upsert_audio_clip",
                {"project_id": project["id"], "track_id": track_id, "clip": {"path": str(media), "start_ticks": 0, "duration_ticks": 480, "label": "agent take"}},
            )
            assert json.loads(clip.content[0].text)["label"] == "agent take"
            tempo = await session.call_tool(
                "set_tempo_map",
                {"project_id": project["id"], "bpm": 130, "points": [{"ticks": 960, "bpm": 65}]},
            )
            assert json.loads(tempo.content[0].text)["tempo_map"][0]["bpm"] == 65
            voice = await session.call_tool(
                "assign_voice",
                {"project_id": project["id"], "track_id": track_id, "voice_id": "voice_test", "reference_voice_path": str(media)},
            )
            assert json.loads(voice.content[0].text)["reference_voice_path"] == str(media)
            fetched = await session.call_tool("get_project", {"project_id": project["id"]})
            fetched_project = json.loads(fetched.content[0].text)
            fetched_track = fetched_project["tracks"][0]
            dynamic_points = list(fetched_track["automation"]["dynamic"])
            for vocal_clip in fetched_track.get("vocal_clips") or []:
                dynamic_points.extend((vocal_clip.get("automation") or {}).get("dynamic") or [])
            assert [point["value"] for point in sorted(dynamic_points, key=lambda point: point["ticks"])] == [0.5, 1.0]
            assert fetched_track["breaths"][0]["timbre"] == "strong"
            assert fetched_track["clips"][0]["path"] == str(media)
            assert fetched_project["bpm"] == 130
            assert fetched_project["tempo_map"][0]["ticks"] == 960
            duplicate = await session.call_tool("duplicate_project", {"project_id": project["id"], "title": "MCP Smoke Copy"})
            duplicate_project = json.loads(duplicate.content[0].text)
            assert duplicate_project["id"] != project["id"]
            assert duplicate_project["title"] == "MCP Smoke Copy"
            deleted = await session.call_tool("delete_project", {"project_id": duplicate_project["id"]})
            assert json.loads(deleted.content[0].text)["deleted"] is True


@pytest.mark.asyncio
async def test_mcp_stdio_mixer_bus_lifecycle_and_truthful_cycle_error(tmp_path):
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
            assert {"create_bus", "update_bus", "delete_bus"}.issubset(names)

            created = await session.call_tool("create_project", {"title": "MCP buses"})
            project = json.loads(created.content[0].text)
            track_id = project["tracks"][0]["id"]
            first = await session.call_tool("create_bus", {"project_id": project["id"], "name": "Reverb", "color": "#3aa98f"})
            bus_a = json.loads(first.content[0].text)
            second = await session.call_tool("create_bus", {"project_id": project["id"], "name": "Downstream"})
            bus_b = json.loads(second.content[0].text)
            assert bus_a["type"] == "bus"
            assert bus_b["id"] != bus_a["id"]

            routed = await session.call_tool(
                "update_track",
                {"project_id": project["id"], "track_id": track_id, "patch": {"output_target": bus_a["id"], "sends": []}},
            )
            assert json.loads(routed.content[0].text)["output_target"] == bus_a["id"]
            nested = await session.call_tool(
                "update_bus",
                {"project_id": project["id"], "bus_id": bus_a["id"], "patch": {"output_target": bus_b["id"], "volume": 0.7, "pan": -0.2}},
            )
            nested_payload = json.loads(nested.content[0].text)
            assert nested_payload["output_target"] == bus_b["id"]
            assert nested_payload["volume"] == pytest.approx(0.7)

            cyclic = await session.call_tool(
                "update_bus",
                {"project_id": project["id"], "bus_id": bus_b["id"], "patch": {"output_target": bus_a["id"]}},
            )
            assert cyclic.isError is True
            assert "cycle" in cyclic.content[0].text.lower()
            fetched = await session.call_tool("get_project", {"project_id": project["id"]})
            fetched_project = json.loads(fetched.content[0].text)
            assert next(bus for bus in fetched_project["buses"] if bus["id"] == bus_b["id"])["output_target"] == "master"

            deleted = await session.call_tool("delete_bus", {"project_id": project["id"], "bus_id": bus_a["id"]})
            deleted_payload = json.loads(deleted.content[0].text)
            assert deleted_payload["deleted"] is True
            assert [bus["id"] for bus in deleted_payload["project"]["buses"]] == [bus_b["id"]]
            assert deleted_payload["project"]["tracks"][0]["output_target"] == "master"


@pytest.mark.asyncio
async def test_mcp_stdio_media_sample_save_insert_and_occupied_video_lane_error(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    store = ProjectStore(tmp_path / "projects")
    project_model = store.create("MCP media samples")
    audio_path = tmp_path / "mcp_sample_source.wav"
    sf.write(str(audio_path), (np.ones((24000, 1)) * 0.1).astype(np.float32), 24000)
    video_path = tmp_path / "mcp_sample_source.mp4"
    video_path.write_bytes(b"\x00" * 4096)
    audio_track = Track(name="bed", type=TrackType.AUDIO)
    audio_track.clips.append(AudioClip(path=str(audio_path), start_ticks=960, duration_ticks=1920, offset_ticks=240, label="bed"))
    project_model.tracks.append(audio_track)
    project_model.video_track.clip = VideoClip(path=str(video_path), start_ticks=0, duration_ticks=3840, duration_seconds=8.0, width=1920, height=1080, has_audio=True, label="intro")
    store.save(project_model)
    source_clip_id = audio_track.clips[0].id

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {"save_audio_sample", "save_video_sample", "insert_audio_sample", "insert_video_sample"}.issubset(names)

            audio_saved = await session.call_tool(
                "save_audio_sample",
                {
                    "project_id": project_model.id,
                    "clip_id": source_clip_id,
                    "name": "percussive slice",
                    "tags": "drums,loop",
                    "start_ticks": 1440,
                    "end_ticks": 1920,
                },
            )
            audio_sample = json.loads(audio_saved.content[0].text)
            assert audio_sample["kind"] == "audio"
            assert audio_sample["duration_ticks"] == 480

            inserted_audio = await session.call_tool(
                "insert_audio_sample",
                {"project_id": project_model.id, "sample_id": audio_sample["id"], "start_ticks": 4800},
            )
            inserted_audio_payload = json.loads(inserted_audio.content[0].text)
            assert inserted_audio_payload["clip"]["start_ticks"] == 4800
            assert inserted_audio_payload["clip"]["duration_ticks"] == 480
            assert inserted_audio_payload["clip"]["offset_ticks"] == 720
            assert inserted_audio_payload["track"]["type"] == "audio"

            video_saved = await session.call_tool(
                "save_video_sample",
                {"project_id": project_model.id, "name": "intro template", "tags": "video"},
            )
            video_sample = json.loads(video_saved.content[0].text)
            assert video_sample["kind"] == "video"
            target_created = await session.call_tool("create_project", {"title": "MCP video target"})
            target_project = json.loads(target_created.content[0].text)
            inserted_video = await session.call_tool(
                "insert_video_sample",
                {"project_id": target_project["id"], "sample_id": video_sample["id"], "start_ticks": 960},
            )
            inserted_video_payload = json.loads(inserted_video.content[0].text)
            assert inserted_video_payload["clip"]["start_ticks"] == 960
            assert inserted_video_payload["clip"]["width"] == 1920

            occupied = await session.call_tool(
                "insert_video_sample",
                {"project_id": target_project["id"], "sample_id": video_sample["id"], "start_ticks": 0},
            )
            assert occupied.isError is True
            assert "already holds a clip" in occupied.content[0].text
            fetched = await session.call_tool("get_project", {"project_id": target_project["id"]})
            fetched_project = json.loads(fetched.content[0].text)
            assert fetched_project["video_track"]["clip"]["start_ticks"] == 960


@pytest.mark.asyncio
async def test_mcp_stdio_sound_pool_list_rename_place_delete_without_regeneration(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    store = ProjectStore(tmp_path / "projects")
    project_model = store.create("MCP sound pool")
    source = tmp_path / "mcp_generated_texture.wav"
    sf.write(str(source), (np.ones((12000, 1)) * 0.1).astype(np.float32), 24000)
    entry = record_pool_entry(tmp_path, project_model.id, source, {"prompt": "metal texture", "loop_ready": False})
    pool_audio = resolve_pool_audio(pool_root(tmp_path, project_model.id), entry["id"])

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {"list_sound_pool", "rename_sound_pool_entry", "delete_sound_pool_entry", "place_sound_pool_entry"}.issubset(names)

            listing = await session.call_tool("list_sound_pool", {"project_id": project_model.id})
            entries = json.loads(listing.content[0].text)["entries"]
            assert [item["id"] for item in entries] == [entry["id"]]
            renamed = await session.call_tool(
                "rename_sound_pool_entry",
                {"project_id": project_model.id, "entry_id": entry["id"], "name": "renamed texture"},
            )
            assert json.loads(renamed.content[0].text)["entry"]["name"] == "renamed texture"

            placed = await session.call_tool(
                "place_sound_pool_entry",
                {"project_id": project_model.id, "entry_id": entry["id"], "arrangement_start_ticks": 960},
            )
            placed_payload = json.loads(placed.content[0].text)
            assert placed_payload["entry"]["id"] == entry["id"]
            assert placed_payload["clips"][0]["start_ticks"] == 960
            placed_path = Path(placed_payload["clips"][0]["path"])
            assert placed_path.exists()
            assert placed_path != pool_audio
            assert placed_path.parent == tmp_path / "uploads"
            assert placed_payload["clips"][0]["duration_ticks"] == 480

            deleted = await session.call_tool("delete_sound_pool_entry", {"project_id": project_model.id, "entry_id": entry["id"]})
            assert json.loads(deleted.content[0].text)["deleted"] is True
            listing_after = await session.call_tool("list_sound_pool", {"project_id": project_model.id})
            assert json.loads(listing_after.content[0].text)["entries"] == []
            assert not pool_audio.exists()
            assert placed_path.exists(), "deleting pool history must not orphan the copied arrangement media"
