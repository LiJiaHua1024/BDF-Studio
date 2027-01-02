"""End-to-end tests for the 3-tool MCP progressive-disclosure gateway, catalog quality, and hierarchical CLI."""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import socket
import subprocess
import sys
import time
from typing import get_args

import pytest

from bdf_studio import cli as cli_module
from bdf_studio import mcp_server
from bdf_studio.engines.processes import popen_kwargs, terminate_process_tree
from bdf_studio.mcp_catalog import DOMAIN_BY_ID, get_catalog, search_catalog
from bdf_studio.mcp_catalog.schema import UnitKind
from bdf_studio.mcp_gateway import (
    GatewayError,
    _coerce_scalar_for_annotation,
    bdf_call_impl,
    bdf_help_impl,
    normalize_tool_arguments,
    project_fields,
)


def test_catalog_completeness_and_prompt_guide_quality_invariants() -> None:
    """Every legacy MCP tool must be cataloged with clean descriptions, full param specs, and bilingual search."""
    legacy_mcp = mcp_server.build_mcp_server(legacy_tools=True)
    default_mcp = mcp_server.build_mcp_server(legacy_tools=False)

    legacy_tools = legacy_mcp._tool_manager.list_tools()
    default_tools = default_mcp._tool_manager.list_tools()

    # Default mode exposes strictly 3 compact meta-tools
    assert {t.name for t in default_tools} == {"bdf_help", "bdf_call", "musical_convert"}
    default_bytes = len(
        json.dumps(
            [{"name": t.name, "description": t.description, "inputSchema": t.parameters} for t in default_tools],
            ensure_ascii=False,
        ).encode("utf-8")
    )
    legacy_bytes = len(
        json.dumps(
            [{"name": t.name, "description": t.description, "inputSchema": t.parameters} for t in legacy_tools],
            ensure_ascii=False,
        ).encode("utf-8")
    )
    assert default_bytes < 12000, f"default 3-tool schema too large: {default_bytes} bytes"
    assert default_bytes / legacy_bytes < 0.10, "default gateway must cut schema footprint by >90%"

    # Even legacy mode gets non-empty descriptions enriched from catalog
    assert all((t.description or "").strip() for t in legacy_tools)

    catalog = get_catalog()
    legacy_names = {t.name for t in legacy_tools}
    assert set(catalog) == legacy_names

    valid_units = set(get_args(UnitKind))
    seen_domain_action: set[tuple[str, str]] = set()
    forbidden_re = re.compile(
        r"parity|not implied|truthful|documented ace|no cloud download|no ace cloud",
        re.IGNORECASE,
    )

    for name, entry in catalog.items():
        assert entry.name == name
        assert entry.domain in DOMAIN_BY_ID
        da = (entry.domain, entry.action)
        assert da not in seen_domain_action, f"duplicate CLI (domain, action): {da}"
        seen_domain_action.add(da)
        assert 1 <= len(entry.summary) <= 105, f"{name}: summary length {len(entry.summary)}"
        assert entry.when_to_use.strip(), f"{name}: empty when_to_use"
        assert len(entry.keywords) >= 4, f"{name}: insufficient keywords"

        fn = getattr(mcp_server, name)
        sig = inspect.signature(fn)
        assert set(entry.params) == set(sig.parameters), f"{name}: param mismatch"
        for pname, pspec in entry.params.items():
            assert pspec.description.strip(), f"{name}.{pname}: empty description"
            if pspec.unit is not None:
                assert pspec.unit in valid_units, f"{name}.{pname}: invalid unit {pspec.unit}"
        for alias, target in entry.aliases.items():
            if not target.startswith("__"):
                assert target in sig.parameters, f"{name}: invalid alias {alias} -> {target}"

        blob = " ".join(
            [entry.summary, entry.when_to_use, entry.when_not_to_use, entry.pitfalls, entry.returns]
            + [p.description for p in entry.params.values()]
        )
        assert not forbidden_re.search(blob), f"{name}: forbidden QA disclaimer text in catalog"

    # Bilingual Chinese search recall check
    for zh_query, expected in [
        ("写音符", "batch_add_notes"),
        ("变速", "set_tempo_map"),
        ("拍号", "set_signature_map"),
        ("和弦", "edit_chord_track"),
        ("人声渲染", "render_vocal"),
        ("伴奏", "vocal2bgm"),
        ("分轨", "separate_stems"),
        ("导出", "export_project"),
        ("换算", "musical_convert"),
        ("混音总线", "create_bus"),
        ("和声", "create_harmony"),
        ("重绘", "repaint"),
    ]:
        hits = [e.name for e in search_catalog(zh_query, limit=5)]
        assert expected in hits, f"Chinese query {zh_query!r} missed {expected!r}: {hits}"


@pytest.mark.asyncio
async def test_mcp_stdio_default_3_tool_gateway_pipeline_units_and_self_healing(tmp_path) -> None:
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    # Default invocation with NO --legacy-tools flag!
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bdf_studio.mcp_server", "--transport", "stdio"],
        env=env,
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # 1. Verify default list_tools exposes strictly 3 compact tools
            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == {"bdf_help", "bdf_call", "musical_convert"}
            for t in tools.tools:
                assert t.inputSchema.get("additionalProperties") is False
                for pdef in (t.inputSchema.get("properties") or {}).values():
                    assert pdef.get("description"), f"top-level param missing description on {t.name}"

            # 2. Progressive discovery via bdf_help
            overview = json.loads((await session.call_tool("bdf_help", {})).content[0].text)
            assert overview["total_tools"] >= 212
            assert len(overview["domains"]) == 12

            dom_list = json.loads((await session.call_tool("bdf_help", {"topic": "vocal_notes"})).content[0].text)
            assert any(t["name"] == "batch_add_notes" for t in dom_list["tools"])

            detail = json.loads(
                (await session.call_tool("bdf_help", {"topic": "batch_add_notes,edit_chord_track"})).content[0].text
            )
            assert [t["name"] for t in detail["tools"]] == ["batch_add_notes", "edit_chord_track"]
            assert detail["tools"][0]["params"]["notes"]["unit"] == "notes_seq"
            assert detail["tools"][1]["aliases"]["chord"] == "__chord__"

            zh_search = json.loads((await session.call_tool("bdf_help", {"query": "和弦"})).content[0].text)
            assert any(m["name"] == "edit_chord_track" for m in zh_search["matches"])

            # 3. Single-turn declarative multi-step pipeline with unified musical units + $ref + select!
            pipeline_res = await session.call_tool(
                "bdf_call",
                {
                    "steps": [
                        {
                            "tool": "create_project",
                            "args": {"title": "Gateway Symphony"},
                            "as": "proj",
                            "select": ["id", "tracks[].id"],
                        },
                        {
                            "tool": "set_tempo_map",
                            "args": {
                                "project_id": "$proj.id",
                                "bpm": 120,
                                "points": [{"at": "2:1", "bpm": 60, "curve": "step"}],
                            },
                        },
                        {
                            "tool": "set_signature_map",
                            "args": {
                                "project_id": "$proj.id",
                                "time_signature": "3/4",
                                "points": [{"at": "3:1", "time_signature": "4/4"}],
                            },
                        },
                        {
                            "tool": "batch_add_notes",
                            "args": {
                                "project_id": "$proj.id",
                                "track_id": "$proj.tracks[0].id",
                                "notes": [
                                    {"start": "1:1", "duration": "1/4", "pitch": "C4", "lyric": "你"},
                                    {"rest": "1/8"},
                                    {"duration": "1/4.", "pitch": "F#4", "lyric": "好"},
                                    {"start": "2:1", "duration": "1/2", "pitch": "A4", "lyric": "呀"},
                                ],
                            },
                            "as": "notes",
                        },
                        {
                            "tool": "create_chord_clip",
                            "args": {"project_id": "$proj.id", "start": "1:1"},
                            "as": "cclip",
                        },
                        {
                            "tool": "edit_chord_track",
                            "args": {
                                "project_id": "$proj.id",
                                "operation": "update",
                                "clip_id": "$cclip.id",
                                "chord_id": "$cclip.chords[0].id",
                                "chord": "F#m7/C#",
                            },
                        },
                        {
                            "tool": "validate_project",
                            "args": {"project_id": "$proj.id"},
                        },
                        {
                            "tool": "get_project_summary",
                            "args": {"project_id": "$proj.id"},
                        },
                    ]
                },
            )
            assert not pipeline_res.isError, pipeline_res.content[0].text
            pipe_data = json.loads(pipeline_res.content[0].text)
            assert pipe_data["ok"] is True
            assert pipe_data["step_count"] == 8

            # Verify exact tick/MIDI math & human-unit annotations
            proj_id = pipe_data["steps"][0]["result"]["id"]
            added_notes = pipe_data["steps"][3]["result"]
            # Bar 1 is 3/4 (1440 ticks), so bar 2 beat 1 == 1440 ticks!
            assert [(n["start_ticks"], n["duration_ticks"], n["pitch"]) for n in added_notes] == [
                (0, 480, 60),
                (720, 720, 66),
                (1440, 960, 69),
            ]
            assert added_notes[1]["pitch_name"] == "F#4"
            assert added_notes[2]["bar_beat"] == "2:1"

            summary = pipe_data["steps"][7]["result"]
            assert summary["time_signature"] == "3/4"
            assert summary["chord_clips"][0]["chords"][0] == "F#m7/C#"

            # 4. Direct musical_convert tool using project's exact tempo & variable meters
            conv_res = await session.call_tool(
                "musical_convert",
                {
                    "project_id": proj_id,
                    "positions": ["1:1", "2:1", "3:1", "4:1"],
                    "pitches": ["F#4", 60],
                    "include_ruler": True,
                    "bar_count": 4,
                },
            )
            assert not conv_res.isError
            conv = json.loads(conv_res.content[0].text)
            # Bar 1 (3/4=1440), Bar 2 (3/4=1440 -> 2880), Bar 3 (4/4=1920 -> 4800)
            assert [pos["ticks"] for pos in conv["positions"]] == [0, 1440, 2880, 4800]
            assert [b["time_signature"] for b in conv["ruler"]["bars"]] == ["3/4", "3/4", "4/4", "4/4"]

            # 5. Field projection (`select`) trims large get_project responses
            slim = json.loads(
                (
                    await session.call_tool(
                        "bdf_call",
                        {
                            "tool": "get_project",
                            "args": {"project_id": proj_id},
                            "select": ["id", "bpm", "tracks[].id", "tracks[].name"],
                        },
                    )
                ).content[0].text
            )
            assert set(slim.keys()) == {"id", "bpm", "tracks"}
            assert slim["tracks"][0]["name"]

            # 6. Self-healing errors: unknown tool, unknown arg, invalid enum, invalid unit
            bad_tool = await session.call_tool("bdf_call", {"tool": "add_notee", "args": {}})
            assert bad_tool.isError
            bad_tool_err = json.loads(bad_tool.content[0].text)
            assert bad_tool_err["ok"] is False
            assert bad_tool_err["did_you_mean"]

            bad_arg = await session.call_tool(
                "bdf_call", {"tool": "add_note", "args": {"project_id": proj_id, "track_id": "t", "start_tcks": "1:1"}}
            )
            assert bad_arg.isError
            bad_arg_err = json.loads(bad_arg.content[0].text)
            assert "start_ticks" in bad_arg_err["did_you_mean"]["start_tcks"]
            assert "example" in bad_arg_err["hint"]

            bad_enum = await session.call_tool(
                "bdf_call",
                {"tool": "set_room_size", "args": {"project_id": proj_id, "room_size": "studio_99"}},
            )
            assert bad_enum.isError
            bad_enum_err = json.loads(bad_enum.content[0].text)
            assert "studio_8" in bad_enum_err["hint"]["allowed_values"]


@pytest.mark.asyncio
async def test_gateway_cross_unit_translation_for_seconds_and_mixed_unit_tools(tmp_path, monkeypatch) -> None:
    """Verify pos_seconds / dur_seconds / pos_ticks tools all accept 1-based bar:beat & musical durations."""
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    proj = json.loads(await bdf_call_impl(tool="create_project", args={"title": "Cross Unit"}))
    pid = proj["id"]
    await bdf_call_impl(
        tool="set_tempo_map",
        args={"project_id": pid, "bpm": 120, "points": [{"at": "2:1", "bpm": 60}]},
    )

    from bdf_studio.mcp_gateway import normalize_tool_arguments

    catalog = get_catalog()
    # repaint uses start_s/end_s (seconds) -> accepts 1-based bar:beat across 120->60 BPM tempo change!
    norm_repaint, _ = normalize_tool_arguments(
        catalog["repaint"],
        {"project_id": pid, "source_audio": "x.wav", "start": "2:1", "end": "3:1"},
    )
    assert norm_repaint["start_s"] == pytest.approx(2.0, abs=1e-6)
    assert norm_repaint["end_s"] == pytest.approx(6.0, abs=1e-6)

    # text2music mixes arrangement_start_ticks (ticks) + duration_seconds (seconds) -> both accept musical units!
    norm_t2m, _ = normalize_tool_arguments(
        catalog["text2music"],
        {"project_id": pid, "caption": "piano", "start": "2:1", "duration": "1 bar"},
    )
    assert norm_t2m["arrangement_start_ticks"] == 1920
    assert norm_t2m["duration_seconds"] == pytest.approx(4.0, abs=1e-6)  # 1 bar at 60 BPM = 4.0s!

    # add_track language alias normalization works without false enum rejection
    norm_trk, _ = normalize_tool_arguments(
        catalog["add_track"],
        {"project_id": pid, "name": "Mandarin Lead", "language": "mandarin"},
    )
    assert norm_trk["language"] == "zh"

    # export_project preserves -1 full-song sentinel while accepting bar:beat for bounded exports
    norm_exp_full, _ = normalize_tool_arguments(
        catalog["export_project"],
        {"project_id": pid, "fmt": "wav", "output_path": str(tmp_path / "out.wav"), "start_ticks": -1, "end_ticks": -1},
    )
    assert norm_exp_full["start_ticks"] == -1
    assert norm_exp_full["end_ticks"] == -1
    norm_exp_range, _ = normalize_tool_arguments(
        catalog["export_project"],
        {"project_id": pid, "fmt": "wav", "output_path": str(tmp_path / "out.wav"), "start": "1:1", "end": "2:1"},
    )
    assert norm_exp_range["start_ticks"] == 0
    assert norm_exp_range["end_ticks"] == 1920


def test_hierarchical_cli_progressive_disclosure_and_legacy_flat_compat(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli_module, "DATA", tmp_path)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)

    # 1. Top-level --help is compact (~12 domains, not 174 flat commands)
    cli_module.main(["--help"])
    top_help = capsys.readouterr().out
    assert "Domains (212 operations across 12 domains):" in top_help
    assert "vocal_notes" in top_help
    assert len(top_help.splitlines()) < 45

    # 2. Domain --help lists actions cleanly
    cli_module.main(["vocal_notes", "--help"])
    dom_help = capsys.readouterr().out
    assert "notes-batch-add" in dom_help

    # 3. Action --help outputs exact JSON schema & examples
    cli_module.main(["vocal_notes", "notes-batch-add", "--help"])
    act_help = json.loads(capsys.readouterr().out)
    assert act_help["tools"][0]["name"] == "batch_add_notes"

    # 4. Hierarchical execution with unified musical units + --select
    cli_module.main(["project", "create", "--title", "CLI Song", "--select", "id,tracks[].id"])
    created = json.loads(capsys.readouterr().out)
    pid = created["id"]
    tid = created["tracks"][0]["id"]

    cli_module.main([
        "vocal_notes",
        "notes-batch-add",
        "--project-id",
        pid,
        "--track-id",
        tid,
        "--notes",
        json.dumps([
            {"start": "1:1", "duration": "1/4", "pitch": "C4", "lyric": "你"},
            {"duration": "1/4", "pitch": "E4", "lyric": "好"},
        ]),
    ])
    notes = json.loads(capsys.readouterr().out)
    assert [n["pitch_name"] for n in notes] == ["C4", "E4"]
    assert [n["start_ticks"] for n in notes] == [0, 480]

    # 5. CLI convert subcommand
    cli_module.main(["convert", "--project-id", pid, "--positions", "1:1,2:1", "--pitches", "F#4"])
    conv = json.loads(capsys.readouterr().out)
    assert conv["positions"][1]["ticks"] == 1920
    assert conv["pitches"][0]["midi"] == 66

    # 6. Legacy flat command still works untouched!
    cli_module.main(["add-note", pid, tid, "--start", "960", "--duration", "480", "--pitch", "67", "--lyric", "啊"])
    legacy_note = json.loads(capsys.readouterr().out)
    assert legacy_note["pitch"] == 67 and legacy_note["start_ticks"] == 960

    # 7. bdf_help_impl works cleanly in Python too
    assert json.loads(bdf_help_impl(query="导出"))["match_count"] > 0


@pytest.mark.asyncio
async def test_review_regressions_chords_clips_tempo_signatures_steps_and_aliases(tmp_path, monkeypatch) -> None:
    """Regression suite covering every functional, semantic, and validation review item."""
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    catalog = get_catalog()

    # Create base project
    proj = json.loads(await bdf_call_impl(tool="create_project", args={"title": "Review Regressions"}))
    pid = proj["id"]
    zh_track_id = proj["tracks"][0]["id"]

    # --- Item 1: slash chord -> root-position chord clears old bass_pc; chord + root conflict rejected ---
    cclip = json.loads(await bdf_call_impl(tool="create_chord_clip", args={"project_id": pid, "start": "1:1"}))
    cid = cclip["id"]
    ch0_id = cclip["chords"][0]["id"]
    slash = json.loads(
        await bdf_call_impl(
            tool="edit_chord_track",
            args={"project_id": pid, "operation": "update", "clip_id": cid, "chord_id": ch0_id, "chord": "F#m7/C#"},
        )
    )
    assert (slash["root"], slash["quality"], slash["bass_pc"], slash["chord_name"]) == (6, "minor7", 1, "F#m7/C#")

    plain = json.loads(
        await bdf_call_impl(
            tool="edit_chord_track",
            args={"project_id": pid, "operation": "update", "clip_id": cid, "chord_id": ch0_id, "chord": "C"},
        )
    )
    assert (plain["root"], plain["quality"], plain["bass_pc"], plain["chord_name"]) == (0, "major", None, "C")

    with pytest.raises(GatewayError) as exc_chord_conflict:
        await bdf_call_impl(
            tool="edit_chord_track",
            args={"project_id": pid, "operation": "update", "clip_id": cid, "chord_id": ch0_id, "chord": "G7", "root": 0},
        )
    assert "chord" in exc_chord_conflict.value.payload["error"]

    # --- Item 3: catalog examples for vocal note tools succeed verbatim on default zh track ---
    add_ex = dict(catalog["add_note"].example)
    add_ex.update({"project_id": pid, "track_id": zh_track_id})
    added_ex_note = json.loads(await bdf_call_impl(tool="add_note", args=add_ex))
    assert added_ex_note["lyric"] == "你"

    upd_ex = dict(catalog["update_note"].example)
    upd_ex.update({"project_id": pid, "track_id": zh_track_id, "note_id": added_ex_note["id"]})
    updated_ex_note = json.loads(await bdf_call_impl(tool="update_note", args=upd_ex))
    assert updated_ex_note["lyric"] == "好"

    zh_track2 = json.loads(
        await bdf_call_impl(tool="add_track", args={"project_id": pid, "name": "Harmony", "track_type": "vocal"})
    )
    batch_ex = dict(catalog["batch_add_notes"].example)
    batch_ex.update({"project_id": pid, "track_id": zh_track2["id"]})
    batch_ex_notes = json.loads(await bdf_call_impl(tool="batch_add_notes", args=batch_ex))
    assert [n["lyric"] for n in batch_ex_notes] == ["你", "好"]

    # --- Item 2: clip-local MIDI notes & chord clip coordinates at non-zero bar with meter change ---
    await bdf_call_impl(
        tool="set_signature_map",
        args={"project_id": pid, "time_signature": "4/4", "points": [{"at": "3:1", "time_signature": "3/4"}]},
    )
    mtrack = json.loads(await bdf_call_impl(tool="create_midi_track_tool", args={"project_id": pid, "name": "Keys"}))
    mclip = json.loads(
        await bdf_call_impl(
            tool="create_midi_clip_tool",
            args={"project_id": pid, "track_id": mtrack["id"], "start": "3:1", "duration": "2 bars"},
        )
    )
    assert mclip["start_ticks"] == 3840
    mclip_with_notes = json.loads(
        await bdf_call_impl(
            tool="edit_midi_clip",
            args={
                "project_id": pid,
                "operation": "notes",
                "clip_id": mclip["id"],
                "notes": [
                    {"start": "1:1", "duration": "1/4", "pitch": "C4"},
                    {"start": "2:1", "duration": "1/4", "pitch": "E4"},
                ],
            },
        )
    )
    assert mclip_with_notes["bar_beat"] == "3:1"
    assert mclip_with_notes["notes"][0]["start_ticks"] == 0
    assert mclip_with_notes["notes"][0]["bar_beat"] == "3:1"
    # Bar 3 is 3/4 (1440 ticks), so clip-local 2:1 must resolve to 1440 (project 4:1), not 1920!
    assert mclip_with_notes["notes"][1]["start_ticks"] == 1440
    assert mclip_with_notes["notes"][1]["bar_beat"] == "4:1"

    await bdf_call_impl(
        tool="edit_chord_track",
        args={"project_id": pid, "operation": "delete-clip", "clip_id": cid},
    )
    cclip5 = json.loads(await bdf_call_impl(tool="create_chord_clip", args={"project_id": pid, "start": "5:1"}))
    assert cclip5["bar_beat"] == "5:1"
    assert cclip5["chords"][0]["bar_beat"] == "5:1"
    assert cclip5["chords"][1]["bar_beat"] != "2:1"
    ch5_updated = json.loads(
        await bdf_call_impl(
            tool="edit_chord_track",
            args={"project_id": pid, "operation": "update", "clip_id": cclip5["id"], "chord_id": cclip5["chords"][0]["id"], "chord": "Am7"},
        )
    )
    assert ch5_updated["bar_beat"] == "5:1"
    assert ch5_updated["chord_name"] == "Am7"

    # --- Item 4: duration="1s" under tempo change uses patch start_ticks or existing object start_ticks ---
    p_tempo = json.loads(await bdf_call_impl(tool="create_project", args={"title": "Tempo Anchor"}))
    tpid = p_tempo["id"]
    tvid = p_tempo["tracks"][0]["id"]
    await bdf_call_impl(
        tool="set_tempo_map",
        args={"project_id": tpid, "bpm": 120, "points": [{"at": "2:1", "bpm": 60, "curve": "step"}]},
    )
    note_bar2 = json.loads(
        await bdf_call_impl(
            tool="add_note",
            args={"project_id": tpid, "track_id": tvid, "start": "2:1", "duration": "1/4", "pitch": "C4", "lyric": "你"},
        )
    )
    note_bar2_upd = json.loads(
        await bdf_call_impl(
            tool="update_note",
            args={"project_id": tpid, "track_id": tvid, "note_id": note_bar2["id"], "patch": {"duration": "1s"}},
        )
    )
    # At bar 2 (60 BPM), 1s = 480 ticks (not 960 from bar 1's 120 BPM)
    assert note_bar2_upd["duration_ticks"] == 480

    t_mtrack = json.loads(await bdf_call_impl(tool="create_midi_track_tool", args={"project_id": tpid, "name": "Pad"}))
    t_mclip = json.loads(
        await bdf_call_impl(
            tool="create_midi_clip_tool",
            args={"project_id": tpid, "track_id": t_mtrack["id"], "start": "1:1", "duration": "1 bar"},
        )
    )
    t_mclip_upd = json.loads(
        await bdf_call_impl(
            tool="edit_midi_clip",
            args={"project_id": tpid, "operation": "update", "clip_id": t_mclip["id"], "patch": {"start": "2:1", "duration": "1s"}},
        )
    )
    assert t_mclip_upd["start_ticks"] == 1920
    assert t_mclip_upd["duration_ticks"] == 480
    # Updating duration alone on clip already at 2:1 also anchors at 1920
    t_mclip_upd2 = json.loads(
        await bdf_call_impl(
            tool="edit_midi_clip",
            args={"project_id": tpid, "operation": "update", "clip_id": t_mclip["id"], "patch": {"duration": "2s"}},
        )
    )
    assert t_mclip_upd2["duration_ticks"] == 960

    breath_created = json.loads(
        await bdf_call_impl(
            tool="upsert_breath",
            args={"project_id": tpid, "track_id": tvid, "breath": {"start": "2:1", "duration": "1/4"}},
        )
    )
    breath_updated = json.loads(
        await bdf_call_impl(
            tool="upsert_breath",
            args={"project_id": tpid, "track_id": tvid, "breath_id": breath_created["id"], "breath": {"duration": "1s"}},
        )
    )
    assert breath_updated["duration_ticks"] == 480

    audio_trk = json.loads(
        await bdf_call_impl(tool="add_track", args={"project_id": tpid, "name": "Audio", "track_type": "audio"})
    )
    dummy_wav = tmp_path / "dummy.wav"
    dummy_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
    aclip_created = json.loads(
        await bdf_call_impl(
            tool="upsert_audio_clip",
            args={
                "project_id": tpid,
                "track_id": audio_trk["id"],
                "clip": {"path": str(dummy_wav), "start": "2:1", "duration": "1/4"},
            },
        )
    )
    aclip_updated = json.loads(
        await bdf_call_impl(
            tool="upsert_audio_clip",
            args={
                "project_id": tpid,
                "track_id": audio_trk["id"],
                "clip_id": aclip_created["id"],
                "clip": {"duration": "1s"},
            },
        )
    )
    assert aclip_updated["duration_ticks"] == 480

    # --- Item 6: set_signature_map validates full bar:beat and uses new root meter for points ---
    p_sig = json.loads(await bdf_call_impl(tool="create_project", args={"title": "Sig Test"}))
    spid = p_sig["id"]
    for bad_at in ("3:99", "3:abc"):
        with pytest.raises(GatewayError):
            await bdf_call_impl(
                tool="set_signature_map",
                args={"project_id": spid, "points": [{"at": bad_at, "time_signature": "2/4"}]},
            )
    sig_res = json.loads(
        await bdf_call_impl(
            tool="set_signature_map",
            args={
                "project_id": spid,
                "time_signature": "3/4",
                "points": [{"at": "1440t", "time_signature": "5/4"}],
            },
        )
    )
    assert (sig_res["time_signature"]["numerator"], sig_res["time_signature"]["denominator"]) == (3, 4)
    assert any(pt["bar"] == 1 and pt["numerator"] == 5 and pt["denominator"] == 4 for pt in sig_res["signature_map"])

    # --- Item 7: steps literal $$ escaping, unknown step keys, alias rules, empty steps ---
    esc_pipe = json.loads(
        await bdf_call_impl(steps=[{"tool": "create_project", "args": {"title": "$$100"}}])
    )
    assert esc_pipe["steps"][0]["result"]["title"] == "$100"

    with pytest.raises(GatewayError) as exc_dollar:
        await bdf_call_impl(steps=[{"tool": "create_project", "args": {"title": "$100"}}])
    assert "$$" in exc_dollar.value.payload["error"]

    with pytest.raises(GatewayError) as exc_step_key:
        await bdf_call_impl(steps=[{"tool": "create_project", "arguments": {"title": "Real"}}])
    assert "arguments" in exc_step_key.value.payload["error"]
    assert "args" in exc_step_key.value.payload["did_you_mean"]["arguments"]

    for bad_alias in ("1", "prev", "1a"):
        with pytest.raises(GatewayError):
            await bdf_call_impl(steps=[{"tool": "create_project", "as": bad_alias}])

    with pytest.raises(GatewayError):
        await bdf_call_impl(tool="create_project", steps=[])
    with pytest.raises(GatewayError):
        await bdf_call_impl(steps=[])

    # --- Item 8: alias conflicts, bool rejection, and float -1.0 export sentinel ---
    with pytest.raises(GatewayError):
        normalize_tool_arguments(
            catalog["set_expression_lane"],
            {"project_id": pid, "track_id": zh_track_id, "lane": "energy", "points": [{"at": "1:1", "start": "2:1", "value": 0.5}]},
        )
    for bad_patch in (
        {"at": "1:2", "split_ticks": 480},
        {"start": "1:2", "start_ticks": 480},
        {"duration": "1/4", "duration_ticks": 480},
    ):
        with pytest.raises(GatewayError):
            normalize_tool_arguments(
                catalog["edit_midi_clip"],
                {"project_id": pid, "operation": "update", "clip_id": mclip["id"], "patch": bad_patch},
            )
    with pytest.raises(GatewayError):
        normalize_tool_arguments(
            catalog["update_note"],
            {"project_id": pid, "track_id": zh_track_id, "note_id": added_ex_note["id"], "patch": {"start_ticks": True}},
        )
    norm_exp_float, _ = normalize_tool_arguments(
        catalog["export_project"],
        {"project_id": pid, "fmt": "wav", "output_path": str(tmp_path / "f.wav"), "start_ticks": -1.0, "end_ticks": -1.0},
    )
    assert norm_exp_float["start_ticks"] == -1 and norm_exp_float["end_ticks"] == -1

    # --- Item 10: nested array select produces recursive nested structure ---
    sample = {"tracks": [{"id": "t1", "name": "Lead", "notes": [{"pitch": 60, "lyric": "a"}, {"pitch": 62, "lyric": "b"}]}]}
    assert project_fields(sample, ["tracks[].id", "tracks[].notes[].pitch"]) == {
        "tracks": [{"id": "t1", "notes": [{"pitch": 60}, {"pitch": 62}]}]
    }

    # --- Low-impact: batch_add_notes start alias in help & strict scalar coercion ---
    batch_help = json.loads(bdf_help_impl(topic="batch_add_notes"))
    assert "start" in (batch_help["tools"][0].get("aliases") or {})
    assert _coerce_scalar_for_annotation("123", "Literal['int_mode']", "mode") == "123"
    assert _coerce_scalar_for_annotation("123", "list[int]", "items") == "123"
    assert _coerce_scalar_for_annotation("123", "int | None", "count") == 123


def test_cli_review_regressions_edge_flag_values_and_snake_case_actions(tmp_path, monkeypatch, capsys) -> None:
    """Item 5 + snake_case CLI action support."""
    monkeypatch.setattr(cli_module, "DATA", tmp_path)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)

    for literal_title in ("true", "null", "--bad"):
        cli_module.main(["project", "create", "--title", literal_title])
        created = json.loads(capsys.readouterr().out)
        assert created["title"] == literal_title

    # --human-units false (space-separated) must work and suppress human-unit annotations
    cli_module.main(["project", "create", "--title", "Raw Units", "--human-units", "false"])
    raw_proj = json.loads(capsys.readouterr().out)
    cli_module.main([
        "vocal_notes",
        "note-add",
        "--project-id",
        raw_proj["id"],
        "--track-id",
        raw_proj["tracks"][0]["id"],
        "--start",
        "1:1",
        "--duration",
        "1/4",
        "--pitch",
        "C4",
        "--lyric",
        "你",
        "--human-units",
        "false",
    ])
    raw_note = json.loads(capsys.readouterr().out)
    assert raw_note["pitch"] == 60
    assert "pitch_name" not in raw_note
    assert "bar_beat" not in raw_note

    # Snake-case action accepted seamlessly
    cli_module.main(["vocal_notes", "notes_batch_add", "--help"])
    snake_help = json.loads(capsys.readouterr().out)
    assert snake_help["tools"][0]["name"] == "batch_add_notes"

    # Empty argv shows grouped help normally, but falls through when build_parser is monkeypatched
    cli_module.main([])
    assert "Domains (" in capsys.readouterr().out

    called: list[bool] = []

    class _FakeParser:
        def parse_args(self, _argv=None):
            return type("Args", (), {"func": staticmethod(lambda _a: called.append(True))})()

    monkeypatch.setattr(cli_module, "build_parser", lambda: _FakeParser())
    cli_module.main([])
    assert called == [True]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.asyncio
async def test_mcp_streamable_http_default_3_tool_gateway(tmp_path) -> None:
    """Default 3-tool gateway works over Streamable HTTP transport without --legacy-tools."""
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    port = _free_port()
    stderr_path = tmp_path / "mcp_http_gateway.stderr.log"
    stderr_file = stderr_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.mcp_server", "--transport", "streamable-http", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=stderr_file,
        **popen_kwargs(),
    )
    try:
        deadline = time.time() + 45
        last_error: Exception | None = None
        while time.time() < deadline:
            if proc.poll() is not None:
                stderr_file.flush()
                stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
                raise AssertionError(f"MCP streamable HTTP exited early ({proc.returncode}): {stderr[-1200:]}")
            try:
                async with streamablehttp_client(
                    f"http://127.0.0.1:{port}/mcp",
                    timeout=5.0,
                    sse_read_timeout=10.0,
                ) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        assert {t.name for t in tools.tools} == {"bdf_help", "bdf_call", "musical_convert"}
                        created = json.loads(
                            (
                                await session.call_tool(
                                    "bdf_call",
                                    {"tool": "create_project", "args": {"title": "HTTP Default Gateway"}},
                                )
                            ).content[0].text
                        )
                        assert created["title"] == "HTTP Default Gateway"
                        return
            except Exception as exc:
                last_error = exc
                await asyncio.sleep(0.25)
        terminate_process_tree(proc)
        stderr_file.flush()
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
        raise AssertionError(
            f"MCP streamable HTTP gateway did not become ready within 45s: {last_error}\n{stderr[-1200:]}"
        )
    finally:
        terminate_process_tree(proc)
        if not stderr_file.closed:
            stderr_file.close()
