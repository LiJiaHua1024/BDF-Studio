import json
from pathlib import Path

import pytest

from bdf_studio.core.models import (
    Breath,
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.partial_clips import split_vocal_clip_at
from bdf_studio.core.sample_library import LocalSampleLibrary


def midi_project():
    project = Project(title="MIDI Range Source")
    track = Track(name="MIDI", type=TrackType.MIDI)
    clip = MidiClip(
        name="Range riff",
        start_ticks=0,
        duration_ticks=960,
        notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=60), MidiNote(start_ticks=480, duration_ticks=480, pitch=64)],
        controller_curves={"cc1": [MidiControlPoint(tick=0, value=0), MidiControlPoint(tick=960, value=96)]},
    )
    track.midi_clips.append(clip)
    project.tracks.append(track)
    return project, track, clip


def vocal_project():
    project = Project(title="Vocal Range Source")
    track = Track(name="Vocal", type=TrackType.VOCAL)
    clip = VocalClip(name="Range hook", start_ticks=960, duration_ticks=960)
    clip.automation.dynamic.extend([EnvelopePoint(ticks=1200, value=0.4), EnvelopePoint(ticks=1600, value=0.8)])
    track.vocal_clips.append(clip)
    track.notes.extend([
        Note(start_ticks=960, duration_ticks=480, pitch=60, lyric="你", clip_id=clip.id),
        Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好", clip_id=clip.id),
    ])
    track.breaths.append(Breath(start_ticks=1200, duration_ticks=120, intensity=1.1))
    ensure_track_vocal_clip_integrity(track, project.ppq)
    project.tracks.append(track)
    return project, track, clip


def test_midi_arrangement_range_sample_preserves_cut_notes_and_controllers(tmp_path):
    project, track, clip = midi_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    meta = library.save_arrangement_sample(project, track.id, 240, 720, "Middle riff", tags=["range"])
    assert meta["kind"] == "midi_arrangement"
    assert meta["duration_ticks"] == 480
    assert meta["note_count"] == 2
    assert meta["arrangement_clip_count"] == 1

    target_project = Project(title="Target")
    target = Track(name="Target", type=TrackType.MIDI)
    target_project.tracks.append(target)
    result = library.insert_sample(target_project, meta["id"], target.id, 1920)
    assert result["midi_clips_inserted"] == 1
    inserted = result["clips"][0]
    assert inserted["start_ticks"] == 1920
    assert inserted["duration_ticks"] == 480
    assert [(note["start_ticks"], note["duration_ticks"], note["pitch"]) for note in inserted["notes"]] == [(0, 240, 60), (240, 240, 64)]
    assert [(point["tick"], point["value"]) for point in inserted["controller_curves"]["cc1"]] == [(0, 24), (480, 72)]


def test_vocal_arrangement_range_sample_preserves_split_notes_automation_breath(tmp_path):
    project, track, clip = vocal_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    meta = library.save_arrangement_sample(project, track.id, 1200, 1680, "Middle hook", tags=["range"])
    assert meta["kind"] == "vocal_arrangement"
    assert meta["note_count"] == 2
    assert meta["breath_count"] == 1

    target_project = Project(title="Target")
    target = Track(name="Target", type=TrackType.VOCAL)
    target_project.tracks.append(target)
    result = library.insert_sample(target_project, meta["id"], target.id, 2400)
    assert result["vocal_clips_inserted"] == 1
    assert result["vocal_notes_pasted"] == 2
    pasted_clip = target.vocal_clips[0]
    assert (pasted_clip.start_ticks, pasted_clip.duration_ticks) == (2400, 480)
    assert [(point.ticks, point.value) for point in pasted_clip.automation.dynamic] == [(2400, 0.4), (2800, 0.8), (2880, 0.8)]
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in target.notes] == [(2400, 240, "-"), (2640, 240, "好")]
    assert [(breath.start_ticks, breath.intensity) for breath in target.breaths] == [(2400, 1.1)]


def test_vocal_arrangement_insert_is_atomic_across_multiple_clip_pieces(tmp_path):
    project, track, first = vocal_project()
    second = VocalClip(name="Second", start_ticks=1920, duration_ticks=480)
    track.vocal_clips.append(second)
    track.notes.append(Note(start_ticks=1920, duration_ticks=480, pitch=65, lyric="呀", clip_id=second.id))
    ensure_track_vocal_clip_integrity(track, project.ppq)
    library = LocalSampleLibrary(tmp_path / "samples")
    meta = library.save_arrangement_sample(project, track.id, 1440, 2160, "Two pieces")
    assert meta["arrangement_clip_count"] == 2
    assert meta["note_count"] == 2

    target_project = Project(title="Target")
    target = Track(name="Target", type=TrackType.VOCAL)
    blocker = VocalClip(name="Blocker", start_ticks=2880, duration_ticks=480)
    target.vocal_clips.append(blocker)
    target.notes.append(Note(start_ticks=2880, duration_ticks=240, pitch=60, clip_id=blocker.id))
    ensure_track_vocal_clip_integrity(target, target_project.ppq)
    target_project.tracks.append(target)
    before = target_project.model_dump(mode="json")
    with pytest.raises(ValueError, match="overlaps"):
        library.insert_sample(target_project, meta["id"], target.id, 2400)
    after = target_project.model_dump(mode="json")
    after["updated_at"] = before["updated_at"]
    assert after == before


def test_arrangement_sample_rejects_empty_audio_and_multitrack_scope(tmp_path):
    project, track, clip = midi_project()
    audio = Track(name="Audio", type=TrackType.AUDIO)
    project.tracks.append(audio)
    library = LocalSampleLibrary(tmp_path / "samples")
    with pytest.raises(ValueError, match="positive"):
        library.save_arrangement_sample(project, track.id, 480, 480, "bad")
    with pytest.raises(ValueError, match="no editable MIDI"):
        library.save_arrangement_sample(project, track.id, 960, 1200, "empty")
    with pytest.raises(ValueError, match="audio/video"):
        library.save_arrangement_sample(project, audio.id, 0, 480, "audio")


def test_vocal_arrangement_sample_interpolates_clip_automation_boundaries(tmp_path):
    project, track, clip = vocal_project()
    clip.automation.dynamic.clear()
    clip.automation.dynamic.extend([EnvelopePoint(ticks=960, value=0.0), EnvelopePoint(ticks=1920, value=1.0)])
    library = LocalSampleLibrary(tmp_path / "samples")
    meta = library.save_arrangement_sample(project, track.id, 1200, 1680, "Interpolated")
    captured = library._read(meta["id"])["payload"]["clips"][0]["payload"]["clip"]["automation"]["dynamic"]
    assert [(point["ticks"], round(point["value"], 6)) for point in captured] == [(0, 0.25), (480, 0.75)]

    target_project = Project(title="Target")
    target = Track(name="Target", type=TrackType.VOCAL)
    target_project.tracks.append(target)
    library.insert_sample(target_project, meta["id"], target.id, 2400)
    assert [(point.ticks, round(point.value, 6)) for point in target.active_vocal_automation().dynamic] == [(2400, 0.25), (2880, 0.75)]


def test_arrangement_sample_corrupt_payloads_reject_loudly(tmp_path):
    project, track, clip = vocal_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    meta = library.save_arrangement_sample(project, track.id, 1200, 1680, "corruption probe")
    path = library._sample_path(meta["id"])
    valid = path.read_text(encoding="utf-8")

    target_project = Project(title="Target")
    target = Track(name="Target", type=TrackType.VOCAL)
    target_project.tracks.append(target)
    before = target_project.model_dump(mode="json")
    for corrupt in (
        [],
        {**json.loads(valid), "payload": {"range_ticks": True, "clips": []}},
    ):
        path.write_text(json.dumps(corrupt), encoding="utf-8")
        with pytest.raises(ValueError):
            library.insert_sample(target_project, meta["id"], target.id, 2400)
        after = target_project.model_dump(mode="json")
        after["updated_at"] = before["updated_at"]
        assert after == before

    corrupted = json.loads(valid)
    corrupted["payload"]["clips"][0]["payload"]["notes"] = 123
    path.write_text(json.dumps(corrupted), encoding="utf-8")
    with pytest.raises(ValueError, match="malformed"):
        library.insert_sample(target_project, meta["id"], target.id, 2400)
    after = target_project.model_dump(mode="json")
    after["updated_at"] = before["updated_at"]
    assert after == before


def test_arrangement_sample_rejects_boolean_ticks_and_preserves_shell_membership(tmp_path):
    project, track, clip = midi_project()
    library = LocalSampleLibrary(tmp_path / "samples")
    with pytest.raises(ValueError, match="integer"):
        library.save_arrangement_sample(project, track.id, False, True, "boolean")

    vocal, vocal_track, vocal_clip = vocal_project()
    vocal_track.notes[-1].clip_id = None
    meta = library.save_arrangement_sample(vocal, vocal_track.id, 960, 1920, "exact shell")
    assert meta["note_count"] == 2


def test_vocal_split_boundary_preserves_pitch_voicing_and_absolute_pitch_metadata(tmp_path):
    project, track, clip = vocal_project()
    clip.automation.pitch_cents.clear()
    clip.automation.pitch_cents.extend([
        EnvelopePoint(ticks=960, value=0.0, absolute_pitch=60.0, voiced=True),
        EnvelopePoint(ticks=1440, value=100.0, absolute_pitch=61.0, voiced=False),
        EnvelopePoint(ticks=1920, value=200.0, absolute_pitch=62.0, voiced=True),
    ])
    split_vocal_clip_at(project, track.id, clip.id, 1440)
    for piece in track.vocal_clips:
        boundary = next(point for point in piece.automation.pitch_cents if point.ticks == 1440)
        assert boundary.absolute_pitch == 61.0
        assert boundary.voiced is False
        assert boundary.value == 100.0


def test_vocal_split_boundary_interpolates_pitch_voicing_and_absolute_pitch_metadata(tmp_path):
    project, track, clip = vocal_project()
    clip.automation.pitch_cents.clear()
    clip.automation.pitch_cents.extend([
        EnvelopePoint(ticks=960, value=0.0, absolute_pitch=60.0, voiced=True),
        EnvelopePoint(ticks=1920, value=200.0, absolute_pitch=62.0, voiced=False),
    ])
    split_vocal_clip_at(project, track.id, clip.id, 1440)
    for piece in track.vocal_clips:
        boundary = next(point for point in piece.automation.pitch_cents if point.ticks == 1440)
        assert boundary.absolute_pitch == pytest.approx(61.0)
        assert boundary.voiced is True
        assert boundary.value == pytest.approx(100.0)


def test_vocal_split_rejects_mixed_absolute_relative_pitch_segment_loudly(tmp_path):
    project, track, clip = vocal_project()
    clip.automation.pitch_cents.clear()
    clip.automation.pitch_cents.extend([
        EnvelopePoint(ticks=960, value=0.0, absolute_pitch=62.0),
        EnvelopePoint(ticks=1920, value=0.0, absolute_pitch=None),
    ])
    # CORE-GAP-02: mixed absolute/relative linear pitch_cents segments split cleanly
    # (matching vocal_rendering._boundary_attrs and score_range) instead of blocking resize/split.
    split_vocal_clip_at(project, track.id, clip.id, 1440)
    assert len(track.vocal_clips) == 2
    for piece in track.vocal_clips:
        boundary = next(point for point in piece.automation.pitch_cents if point.ticks == 1440)
        assert boundary.absolute_pitch is None



def test_vocal_arrangement_sample_rejects_orphan_notes_outside_durable_shells(tmp_path):
    project, track, clip = vocal_project()
    track.notes.append(Note(start_ticks=240, duration_ticks=240, pitch=60, lyric="孤", clip_id=None))
    library = LocalSampleLibrary(tmp_path / "samples")
    with pytest.raises(ValueError, match="outside durable vocal clip shells"):
        library.save_arrangement_sample(project, track.id, 0, 1920, "orphan")



def test_arrangement_sample_api_cli_and_mcp_surface(tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import sys

    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    project, track, _ = midi_project()
    store = ProjectStore(tmp_path / "api-projects")
    store.save(project)
    library = LocalSampleLibrary(tmp_path / "api-samples")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "sample_library", library)
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/samples/arrangement", json={"track_id": track.id, "start_ticks": 240, "end_ticks": 720, "name": "API range", "unknown": 1})
    assert response.status_code == 422
    response = client.post(f"/api/projects/{project.id}/samples/arrangement", json={"track_id": track.id, "start_ticks": False, "end_ticks": True, "name": "bool"})
    assert response.status_code == 422
    response = client.post(f"/api/projects/{project.id}/samples/arrangement", json={"track_id": track.id, "start_ticks": 240, "end_ticks": 720, "name": "API range", "tags": ["api"]})
    assert response.status_code == 200, response.text
    meta = response.json()
    assert meta["kind"] == "midi_arrangement"
    assert meta["note_count"] == 2
    response = client.post(f"/api/projects/{project.id}/samples/{meta['id']}/insert", json={"target_track_id": track.id, "start_ticks": True})
    assert response.status_code == 422

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    cli_store = ProjectStore(tmp_path / "cli-data" / "projects")
    cli_store.save(project)
    root = Path(__file__).resolve().parent.parent
    saved = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "save-arrangement-sample", project.id, track.id, "--start-ticks", "240", "--end-ticks", "720", "--name", "CLI range"], cwd=root, env=env, encoding="utf-8", capture_output=True)
    assert saved.returncode == 0, saved.stderr
    cli_meta = json.loads(saved.stdout)
    assert cli_meta["kind"] == "midi_arrangement"
    listed = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "list-samples", "--query", "CLI range"], cwd=root, env=env, encoding="utf-8", capture_output=True)
    assert listed.returncode == 0 and json.loads(listed.stdout)[0]["id"] == cli_meta["id"]


@pytest.mark.asyncio
async def test_arrangement_sample_mcp_tool_registered(tmp_path):
    pytest.importorskip("mcp")
    import os
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "mcp-data")
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "save_arrangement_sample" in {tool.name for tool in tools.tools}
