import json
from types import SimpleNamespace

import numpy as np
import pytest

from bdf_studio.core.chords import (
    active_chord_at,
    chord_label,
    chord_pitch_classes,
    chord_voicing,
    configure_chord_track,
    create_default_chord_clip,
    duplicate_chord_clip,
    insert_chord_after,
    move_chord_clip,
    render_chord_track_audio,
    resize_chord_clip,
    resize_chord_event,
    set_chord_clip_loops,
    update_chord_event,
)
from bdf_studio.core.models import Project
from bdf_studio.exporters.master import export_master_wav


def test_chord_model_voicing_validation_and_expansion():
    project = Project(title="Chords")
    clip = create_default_chord_clip(project, 0)
    assert len(clip.chords) == 4
    assert clip.duration_ticks == project.ppq * 4 * 4
    assert chord_label(clip.chords[0]) == "C"
    assert chord_pitch_classes(clip.chords[1]) == [0, 4, 9]
    assert chord_voicing(clip.chords[0]) == [48, 52, 55, 60]
    assert active_chord_at(project, 1).id == clip.chords[0].id
    assert active_chord_at(project, clip.duration_ticks + 1) is None

    inserted = insert_chord_after(project, clip.id, clip.chords[-1].id)
    ordered = sorted(clip.chords, key=lambda item: item.start_ticks)
    assert len(ordered) == 5
    assert inserted.start_ticks == ordered[-2].start_ticks + ordered[-2].duration_ticks
    assert inserted.duration_ticks + ordered[-2].duration_ticks == project.ppq * 4
    ordered = sorted(clip.chords, key=lambda item: item.start_ticks)
    clamped = resize_chord_event(project, clip.id, ordered[0].id, ordered[0].duration_ticks + ordered[1].duration_ticks + 1)
    assert clamped.start_ticks + clamped.duration_ticks == ordered[1].start_ticks
    resized = resize_chord_event(project, clip.id, clip.chords[0].id, clip.chords[0].duration_ticks // 2)
    assert resized.duration_ticks == project.ppq * 2
    resize_chord_clip(project, clip.id, clip.duration_ticks + project.ppq * 4)
    set_chord_clip_loops(project, clip.id, 1)
    assert active_chord_at(project, clip.start_ticks + clip.duration_ticks + 1).id == clip.chords[0].id
    updated = update_chord_event(project, clip.id, clip.chords[0].id, root=2, quality="minor7", bass_pc=5)
    assert updated.root == 2 and updated.quality == "minor7" and updated.bass_pc == 5
    configure_chord_track(project, visible=False, mute=True, volume=0.4)
    assert project.chord_track.visible is False and project.chord_track.mute is True and project.chord_track.volume == 0.4
    assert project.duration_ticks() == clip.start_ticks + clip.duration_ticks * 2

    # Arrangement-level move/duplicate preserves the complete looped progression,
    # refreshes chord ids, and refuses overlap without corrupting existing state.
    moved = move_chord_clip(project, clip.id, project.ppq * 4)
    assert moved.id == clip.id and moved.start_ticks == project.ppq * 4
    duplicate = duplicate_chord_clip(project, clip.id)
    expected_start = clip.start_ticks + clip.duration_ticks * (clip.loop_count + 1)
    assert duplicate.start_ticks == expected_start
    assert duplicate.id != clip.id
    assert duplicate.loop_count == clip.loop_count
    assert len(duplicate.chords) == len(clip.chords)
    assert all(copy.id not in {item.id for item in clip.chords} for copy in duplicate.chords)
    original_start = clip.start_ticks
    with pytest.raises(ValueError, match="may not overlap"):
        move_chord_clip(project, clip.id, duplicate.start_ticks - 1)
    assert clip.start_ticks == original_start
    with pytest.raises(ValueError, match="may not overlap"):
        duplicate_chord_clip(project, clip.id, duplicate.start_ticks + 1)
    assert len(project.chord_track.clips) == 2


def test_chord_piano_render_and_master_export_are_real_audio(tmp_path):
    project = Project(title="Chords")
    create_default_chord_clip(project, 0)
    audio = render_chord_track_audio(project, 12000)
    assert audio.ndim == 2 and audio.shape[1] == 2 and len(audio) > 50000
    assert np.max(np.abs(audio)) > 0.2
    assert not np.allclose(audio[:, 0], audio[:, 1], atol=1e-5)
    output = tmp_path / "master.wav"
    result = export_master_wav(project, output, sample_rate=12000)
    assert result == output
    import wave
    with wave.open(str(output), "rb") as wav:
        frames = wav.readframes(wav.getnframes())
        pcm = np.frombuffer(frames, dtype=np.int16)
    assert len(pcm) and np.max(np.abs(pcm.astype(np.float32))) > 1000


def test_chord_track_api_cli_and_mcp_atoms(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Chord atoms")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/chord-track/clips", json={"start_ticks": 0})
    assert response.status_code == 200, response.text
    clip = response.json()["clip"]
    assert len(clip["chords"]) == 4
    chord = clip["chords"][0]
    response = client.patch(f"/api/projects/{project.id}/chord-track/clips/{clip['id']}/chords/{chord['id']}", json={"root": 2, "quality": "minor7", "bass_pc": 5})
    assert response.status_code == 200, response.text
    assert response.json()["chord"]["quality"] == "minor7"
    response = client.patch(f"/api/projects/{project.id}/chord-track/clips/{clip['id']}", json={"loop_count": 1})
    assert response.status_code == 200, response.text
    response = client.patch(f"/api/projects/{project.id}/chord-track", json={"volume": 0.5, "mute": True})
    assert response.status_code == 200, response.text
    saved = store.get(project.id)
    assert saved.chord_track.volume == 0.5 and saved.chord_track.mute is True

    cli.cmd_chord_track(SimpleNamespace(project=project.id, operation="configure", visible=True, mute=False, volume=0.7, start_ticks=0, clip="", chord="", after=None, root=None, quality=None, bass_pc=None, duration_ticks=0, loop_count=0))
    assert store.get(project.id).chord_track.volume == 0.7
    payload = json.loads(mcp.configure_chord_track_tool(project.id, volume=0.6))
    assert payload["volume"] == 0.6
    payload = json.loads(mcp.edit_chord_track(project.id, "loops", clip["id"], loop_count=2))
    assert payload["loop_count"] == 2

    response = client.post(f"/api/projects/{project.id}/chord-track/clips/{clip['id']}/move", json={"start_ticks": 24000})
    assert response.status_code == 200, response.text
    assert response.json()["clip"]["start_ticks"] == 24000
    response = client.post(f"/api/projects/{project.id}/chord-track/clips/{clip['id']}/duplicate", json={})
    assert response.status_code == 200, response.text
    duplicate = response.json()["clip"]
    assert duplicate["id"] != clip["id"]
    assert duplicate["start_ticks"] > 24000
    assert duplicate["chords"][0]["id"] != clip["chords"][0]["id"]

    cli.cmd_chord_track(SimpleNamespace(project=project.id, operation="move", visible=None, mute=None, volume=None, start_ticks=0, clip=clip["id"], chord="", after=None, root=None, quality=None, bass_pc=None, duration_ticks=0, loop_count=0))
    assert next(item for item in store.get(project.id).chord_track.clips if item.id == clip["id"]).start_ticks == 0
    cli.cmd_chord_track(SimpleNamespace(project=project.id, operation="duplicate", visible=None, mute=None, volume=None, start_ticks=80000, clip=clip["id"], chord="", after=None, root=None, quality=None, bass_pc=None, duration_ticks=0, loop_count=0))
    payload = json.loads(mcp.edit_chord_track(project.id, "move", clip["id"], start_ticks=24000))
    assert payload["start_ticks"] == 24000
    payload = json.loads(mcp.edit_chord_track(project.id, "duplicate", clip["id"], start_ticks=120000))
    assert payload["start_ticks"] == 120000
    response = client.delete(f"/api/projects/{project.id}/chord-track/clips/{duplicate['id']}")
    assert response.status_code == 200, response.text
    assert all(item.id != duplicate["id"] for item in store.get(project.id).chord_track.clips)


def test_extended_common_harmony_qualities_are_exact_and_renderable():
    project = Project(title="Extended chords")
    clip = create_default_chord_clip(project, 0)
    chord = clip.chords[0]
    cases = {
        "major6": ([0, 4, 7, 9], "C6", [48, 52, 55, 57]),
        "minor6": ([0, 3, 7, 9], "Cm6", [48, 51, 55, 57]),
        "half_diminished7": ([0, 3, 6, 10], "Cm7♭5", [48, 51, 54, 58]),
        "diminished7": ([0, 3, 6, 9], "Cdim7", [48, 51, 54, 57]),
        "dominant7sus4": ([0, 5, 7, 10], "C7sus4", [48, 53, 55, 58]),
        "add9": ([0, 2, 4, 7], "Cadd9", [48, 52, 55, 62]),
        "minor_add9": ([0, 2, 3, 7], "Cmadd9", [48, 51, 55, 62]),
        "dominant9": ([0, 2, 4, 7, 10], "C9", [48, 52, 55, 58, 62]),
        "major9": ([0, 2, 4, 7, 11], "Cmaj9", [48, 52, 55, 59, 62]),
        "minor9": ([0, 2, 3, 7, 10], "Cm9", [48, 51, 55, 58, 62]),
    }
    for quality, (pcs, label, voicing) in cases.items():
        update_chord_event(project, clip.id, chord.id, root=0, quality=quality, bass_pc=None)
        assert chord_pitch_classes(chord) == pcs
        assert chord_label(chord) == label
        assert chord_voicing(chord) == voicing
    update_chord_event(project, clip.id, chord.id, quality="minor9", bass_pc=10)
    assert chord_label(chord) == "Cm9/A#"
    assert chord_voicing(chord)[0] == 46
    assert len(chord_voicing(chord)) == len(chord_pitch_classes(chord)) + 1
    audio = render_chord_track_audio(project, 12000)
    assert audio.size and float(np.max(np.abs(audio))) > 0.1
