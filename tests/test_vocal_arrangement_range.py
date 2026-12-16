import pytest

from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import (
    Breath,
    EnvelopePoint,
    Note,
    Project,
    Track,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.partial_clips import (
    copy_vocal_clip,
    copy_vocal_note_range,
    delete_vocal_clip,
    delete_vocal_note_range,
    duplicate_vocal_clip,
    move_vocal_note_range,
    paste_vocal_clip,
    paste_vocal_note_ranges,
    paste_vocal_notes,
    split_vocal_note_range,
)


def fixture_project():
    project = Project(bpm=120, ppq=480)
    track = project.add_track(Track(name="Lead"))
    first = track.add_note(Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你"))
    second = track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=62, lyric="好"))
    return project, track, first, second


def test_copy_vocal_range_uses_truthful_note_split_semantics_and_zero_base():
    project, track, first, second = fixture_project()

    pieces = copy_vocal_note_range(project, track.id, 240, 1200)

    assert [(piece.start_ticks, piece.duration_ticks, piece.pitch, piece.lyric) for piece in pieces] == [
        (0, 720, 60, "-"),
        (720, 240, 62, "好"),
    ]
    assert pieces[0].id not in {first.id, second.id}
    assert pieces[1].id not in {first.id, second.id}
    assert "continuation" in pieces[0].techniques
    assert pieces[0].phonemes and pieces[1].phonemes
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [(0, 960, "你"), (960, 480, "好")]


def test_split_vocal_range_isolates_boundaries_without_deleting_content():
    project, track, _, _ = fixture_project()

    result = split_vocal_note_range(project, track.id, 240, 1200)

    assert result["vocal_notes_split"] == 2
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [
        (0, 240, "你"),
        (240, 720, "-"),
        (960, 240, "好"),
        (1200, 240, "-"),
    ]
    assert len({note.id for note in track.notes}) == 4
    assert all(left.start_ticks + left.duration_ticks <= right.start_ticks for left, right in zip(track.notes, track.notes[1:], strict=False))


def test_delete_vocal_range_removes_only_selected_half_open_content():
    project, track, _, _ = fixture_project()

    result = delete_vocal_note_range(project, track.id, 240, 1200)

    assert result["vocal_notes_removed"] == 2
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [
        (0, 240, "你"),
        (1200, 240, "-"),
    ]


def test_move_vocal_range_valid_partial_shift_and_collision_rejection():
    project = Project(bpm=120, ppq=480)
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好"))

    result = move_vocal_note_range(project, track.id, 120, 360, 480)

    assert result["vocal_notes_moved"] == 1
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [
        (0, 120, "你"),
        (360, 120, "-"),
        (600, 240, "-"),
        (1440, 480, "好"),
    ]

    project, track, _, _ = fixture_project()
    with pytest.raises(ValueError, match="overlaps unselected notes"):
        move_vocal_note_range(project, track.id, 240, 1200, 240)
    assert [(note.start_ticks, note.duration_ticks) for note in track.notes] == [(0, 960), (960, 480)]


def test_paste_vocal_notes_preserves_relative_gaps_and_rejects_overlap():
    project, track, _, _ = fixture_project()
    pieces = copy_vocal_note_range(project, track.id, 240, 1200)

    pasted = paste_vocal_notes(project, track.id, pieces, 1920)

    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in pasted] == [
        (1920, 720, "-"),
        (2640, 240, "好"),
    ]
    assert all(note.id not in {piece.id for piece in pieces} for note in pasted)
    assert len(track.notes) == 4

    with pytest.raises(ValueError, match="overlaps existing notes"):
        paste_vocal_notes(project, track.id, pieces, 900)
    assert len(track.notes) == 4


def test_vocal_range_api_cli_and_mcp_atoms(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Vocal range atoms")
    track = project.tracks[0]
    track.notes = [
        Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你"),
        Note(start_ticks=960, duration_ticks=480, pitch=62, lyric="好"),
    ]
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)

    copied = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-range/copy", json={"start_ticks": 240, "end_ticks": 1200})
    assert copied.status_code == 200, copied.text
    notes = copied.json()["notes"]
    assert [(item["start_ticks"], item["duration_ticks"], item["lyric"]) for item in notes] == [(0, 720, "-"), (720, 240, "好")]

    split = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-range/split", json={"start_ticks": 240, "end_ticks": 1200})
    assert split.status_code == 200, split.text
    assert split.json()["vocal_notes_split"] == 2
    assert len(store.get(project.id).tracks[0].notes) == 4

    paste = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-notes/paste", json={"notes": notes, "start_ticks": 2400})
    assert paste.status_code == 200, paste.text
    assert paste.json()["count"] == 2
    overlap = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-notes/paste", json={"notes": notes, "start_ticks": 480})
    assert overlap.status_code == 422

    cli.cmd_vocal_range(SimpleNamespace(project=project.id, track=track.id, operation="delete", start_ticks=240, end_ticks=1200, delta_ticks=0))
    saved = store.get(project.id)
    assert all(not (note.start_ticks < 1200 and note.start_ticks + note.duration_ticks > 240) for note in saved.tracks[0].notes[:2])
    assert capsys.readouterr().out.strip()

    # Rebuild a simple two-note lane for the MCP copy atom.
    saved.tracks[0].notes = [
        Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你"),
        Note(start_ticks=960, duration_ticks=480, pitch=62, lyric="好"),
    ]
    store.save(saved)
    payload = json.loads(mcp.vocal_range(project.id, track.id, "copy", 240, 1200))
    assert payload["count"] == 2
    paste_payload = json.loads(mcp.paste_vocal_notes_tool(project.id, track.id, json.dumps(payload["notes"]), 2400))
    assert paste_payload["count"] == 2


def test_multi_vocal_range_move_is_group_clamped_and_atomic():
    from bdf_studio.core.partial_clips import move_vocal_note_ranges

    project, track, _, _ = fixture_project()
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    track.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    harmony.notes = [Note(start_ticks=240, duration_ticks=480, pitch=64, lyric="好")]

    result = move_vocal_note_ranges(project, [track.id, harmony.id], 240, 960, -480)
    assert result["delta_ticks"] == -240
    assert result["vocal_tracks_moved"] == 2
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [(240, 480, "你")]
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in harmony.notes] == [(0, 480, "好")]

    project, track, _, _ = fixture_project()
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    track.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    harmony.notes = [
        Note(start_ticks=240, duration_ticks=480, pitch=64, lyric="好"),
        Note(start_ticks=1000, duration_ticks=240, pitch=65, lyric="呀"),
    ]
    before_lead = [note.model_copy(deep=True) for note in track.notes]
    before_harmony = [note.model_copy(deep=True) for note in harmony.notes]
    with pytest.raises(ValueError, match="overlaps unselected notes"):
        move_vocal_note_ranges(project, [track.id, harmony.id], 240, 960, 480)
    assert track.notes == before_lead
    assert harmony.notes == before_harmony


def test_multi_vocal_range_move_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Multi vocal move")
    lead = project.tracks[0]
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    lead.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    harmony.notes = [Note(start_ticks=240, duration_ticks=480, pitch=64, lyric="好")]
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/vocal-ranges/move", json={"track_ids": [lead.id, harmony.id], "start_ticks": 240, "end_ticks": 960, "delta_ticks": -480})
    assert response.status_code == 200, response.text
    assert response.json()["delta_ticks"] == -240
    saved = store.get(project.id)
    assert [(n.start_ticks, n.lyric) for n in saved.tracks[0].notes] == [(240, "你")]
    assert [(n.start_ticks, n.lyric) for n in saved.tracks[1].notes] == [(0, "好")]

    cli.cmd_move_vocal_ranges(SimpleNamespace(project=project.id, track_ids=f"{lead.id},{harmony.id}", start_ticks=0, end_ticks=720, delta_ticks=480))
    assert json.loads(capsys.readouterr().out)["vocal_tracks_moved"] == 2
    saved = store.get(project.id)
    assert [n.start_ticks for n in saved.tracks[0].notes] == [720]
    assert [n.start_ticks for n in saved.tracks[1].notes] == [480]

    payload = json.loads(mcp.move_vocal_ranges_tool(project.id, f"{lead.id},{harmony.id}", 480, 1200, -480))
    assert payload["delta_ticks"] == -480
    saved = store.get(project.id)
    assert [n.start_ticks for n in saved.tracks[0].notes] == [240]
    assert [n.start_ticks for n in saved.tracks[1].notes] == [0]

    bad = client.post(f"/api/projects/{project.id}/vocal-ranges/move", json={"track_ids": [lead.id, lead.id], "start_ticks": 0, "end_ticks": 480, "delta_ticks": 480})
    assert bad.status_code == 422


def test_multi_vocal_paste_is_atomic_and_preserves_lane_specific_destinations():
    project, track, _, _ = fixture_project()
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    track.notes = []
    harmony.notes = [Note(start_ticks=2500, duration_ticks=240, pitch=64, lyric="呀")]
    lead_notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")]
    harmony_notes = [Note(start_ticks=0, duration_ticks=240, pitch=64, lyric="好")]

    before_lead = [note.model_copy(deep=True) for note in track.notes]
    before_harmony = [note.model_copy(deep=True) for note in harmony.notes]
    with pytest.raises(ValueError, match="overlaps existing notes"):
        paste_vocal_note_ranges(project, [
            {"track_id": track.id, "notes": lead_notes, "start_ticks": 1920},
            {"track_id": harmony.id, "notes": harmony_notes, "start_ticks": 2400},
        ])
    assert track.notes == before_lead
    assert harmony.notes == before_harmony

    result = paste_vocal_note_ranges(project, [
        {"track_id": track.id, "notes": lead_notes, "start_ticks": 1920},
        {"track_id": harmony.id, "notes": harmony_notes, "start_ticks": 2880},
    ])
    assert result["vocal_tracks_pasted"] == 2
    assert result["vocal_notes_pasted"] == 2
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [(1920, 480, "你")]
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in harmony.notes] == [(2500, 240, "呀"), (2880, 240, "好")]


def test_multi_vocal_paste_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Multi vocal paste")
    lead = project.tracks[0]
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    lead.notes = []
    harmony.notes = []
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)
    lead_note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你").model_dump(mode="json")
    harmony_note = Note(start_ticks=0, duration_ticks=240, pitch=64, lyric="好").model_dump(mode="json")
    operations = [
        {"track_id": lead.id, "notes": [lead_note], "start_ticks": 480},
        {"track_id": harmony.id, "notes": [harmony_note], "start_ticks": 720},
    ]

    bad = client.post(f"/api/projects/{project.id}/vocal-notes/paste-multi", json={"operations": operations[0]})
    assert bad.status_code == 422
    response = client.post(f"/api/projects/{project.id}/vocal-notes/paste-multi", json={"operations": operations})
    assert response.status_code == 200, response.text
    assert response.json()["vocal_notes_pasted"] == 2
    saved = store.get(project.id)
    assert [note.start_ticks for note in saved.tracks[0].notes] == [480]
    assert [note.start_ticks for note in saved.tracks[1].notes] == [720]

    collision = client.post(f"/api/projects/{project.id}/vocal-notes/paste-multi", json={"operations": operations})
    assert collision.status_code == 422
    saved = store.get(project.id)
    assert len(saved.tracks[0].notes) == 1
    assert len(saved.tracks[1].notes) == 1

    cli.cmd_paste_vocal_ranges(SimpleNamespace(project=project.id, operations_json=json.dumps([
        {"track_id": lead.id, "notes": [lead_note], "start_ticks": 1440},
        {"track_id": harmony.id, "notes": [harmony_note], "start_ticks": 1680},
    ])))
    assert json.loads(capsys.readouterr().out)["vocal_tracks_pasted"] == 2

    payload = json.loads(mcp.paste_vocal_note_ranges_tool(project.id, json.dumps([
        {"track_id": lead.id, "notes": [lead_note], "start_ticks": 2400},
        {"track_id": harmony.id, "notes": [harmony_note], "start_ticks": 2640},
    ])))
    assert payload["vocal_notes_pasted"] == 2
    saved = store.get(project.id)
    assert [note.start_ticks for note in saved.tracks[0].notes] == [480, 1440, 2400]
    assert [note.start_ticks for note in saved.tracks[1].notes] == [720, 1680, 2640]


def test_vertical_vocal_range_move_cross_track_clamped_and_atomic_collision():
    from bdf_studio.core.partial_clips import move_vocal_note_ranges

    project = Project(bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead"))
    harmony = project.add_track(Track(name="Harmony"))
    lead.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]

    result = move_vocal_note_ranges(project, [lead.id], 0, 960, 120, 5)

    assert result["track_delta"] == 1
    assert result["delta_ticks"] == 120
    assert lead.notes == []
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in harmony.notes] == [(600, 480, "你")]
    assert result["tracks"][0]["target_track_id"] == harmony.id

    project = Project(bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead"))
    harmony = project.add_track(Track(name="Harmony"))
    lead.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    harmony.notes = [Note(start_ticks=500, duration_ticks=240, pitch=64, lyric="好")]
    before_lead = [note.model_copy(deep=True) for note in lead.notes]
    before_harmony = [note.model_copy(deep=True) for note in harmony.notes]
    with pytest.raises(ValueError, match="overlaps existing notes"):
        move_vocal_note_ranges(project, [lead.id], 0, 960, 0, 1)
    assert lead.notes == before_lead
    assert harmony.notes == before_harmony


def test_vertical_vocal_range_move_api_cli_and_mcp(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Vertical vocal move")
    lead = project.tracks[0]
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    lead.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/vocal-ranges/move", json={"track_ids": [lead.id], "start_ticks": 0, "end_ticks": 960, "delta_ticks": 0, "track_delta": 1})
    assert response.status_code == 200, response.text
    assert response.json()["track_delta"] == 1
    saved = store.get(project.id)
    assert saved.tracks[0].notes == []
    assert [note.start_ticks for note in saved.tracks[1].notes] == [480]

    cli.cmd_move_vocal_ranges(SimpleNamespace(project=project.id, track_ids=harmony.id, start_ticks=0, end_ticks=960, delta_ticks=480, track_delta=-5))
    payload = json.loads(capsys.readouterr().out)
    assert payload["track_delta"] == -1
    saved = store.get(project.id)
    assert [note.start_ticks for note in saved.tracks[0].notes] == [960]
    assert saved.tracks[1].notes == []

    payload = json.loads(mcp.move_vocal_ranges_tool(project.id, lead.id, 480, 1440, 0, 1))
    assert payload["track_delta"] == 1
    saved = store.get(project.id)
    assert saved.tracks[0].notes == []
    assert [note.start_ticks for note in saved.tracks[1].notes] == [960]


def test_vertical_multi_vocal_group_move_extracts_all_sources_before_inserting():
    from bdf_studio.core.partial_clips import move_vocal_note_ranges

    project = Project(bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead"))
    harmony = project.add_track(Track(name="Harmony"))
    third = project.add_track(Track(name="Third"))
    lead.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    harmony.notes = [Note(start_ticks=480, duration_ticks=480, pitch=64, lyric="好")]

    result = move_vocal_note_ranges(project, [lead.id, harmony.id], 0, 960, 0, 5)

    assert result["track_delta"] == 1
    assert lead.notes == []
    assert [(note.start_ticks, note.lyric) for note in harmony.notes] == [(480, "你")]
    assert [(note.start_ticks, note.lyric) for note in third.notes] == [(480, "好")]

    project = Project(bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead"))
    harmony = project.add_track(Track(name="Harmony"))
    third = project.add_track(Track(name="Third"))
    lead.notes = [Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="你")]
    harmony.notes = [Note(start_ticks=480, duration_ticks=480, pitch=64, lyric="好")]
    third.notes = [Note(start_ticks=500, duration_ticks=240, pitch=65, lyric="呀")]
    before = [[note.model_copy(deep=True) for note in track.notes] for track in (lead, harmony, third)]
    with pytest.raises(ValueError, match="overlaps existing notes"):
        move_vocal_note_ranges(project, [lead.id, harmony.id], 0, 960, 0, 1)
    assert [[note.model_copy(deep=True) for note in track.notes] for track in (lead, harmony, third)] == before


def test_vocal_copy_paste_assigns_fresh_durable_clip_membership():
    from bdf_studio.core.models import ensure_track_vocal_clip_integrity

    project, track, _, _ = fixture_project()
    ensure_track_vocal_clip_integrity(track, project.ppq)
    source_clip_ids = {clip.id for clip in track.vocal_clips}
    assert source_clip_ids

    pieces = copy_vocal_note_range(project, track.id, 240, 1200)
    assert pieces
    assert all(piece.clip_id is None for piece in pieces)

    pasted = paste_vocal_notes(project, track.id, pieces, 2400)
    assert pasted
    assert all(note.clip_id and note.clip_id not in source_clip_ids for note in pasted)
    pasted_clip_ids = {note.clip_id for note in pasted}
    assert len(pasted_clip_ids) == 1
    pasted_clip = next(clip for clip in track.vocal_clips if clip.id in pasted_clip_ids)
    assert (pasted_clip.start_ticks, pasted_clip.duration_ticks) == (2400, 960)
    ordered = sorted(track.vocal_clips, key=lambda item: item.start_ticks)
    assert all(left.start_ticks + left.duration_ticks <= right.start_ticks for left, right in zip(ordered, ordered[1:], strict=False))


def test_vocal_horizontal_range_move_splits_and_moves_durable_clip_shell():
    from bdf_studio.core.models import ensure_track_vocal_clip_integrity

    project, track, _, _ = fixture_project()
    ensure_track_vocal_clip_integrity(track, project.ppq)
    original_clip = track.vocal_clips[0]

    result = move_vocal_note_range(project, track.id, 240, 1200, 1920)

    assert result["vocal_notes_moved"] == 2
    ordered = sorted(track.vocal_clips, key=lambda item: item.start_ticks)
    assert [(clip.start_ticks, clip.duration_ticks) for clip in ordered] == [
        (0, 240),
        (1200, 240),
        (2160, 960),
    ]
    assert ordered[0].id == original_clip.id
    moving_shell = ordered[2]
    moving_notes = [note for note in track.notes if 2160 <= note.start_ticks < 3120]
    assert moving_notes
    assert {note.clip_id for note in moving_notes} == {moving_shell.id}
    assert all(left.start_ticks + left.duration_ticks <= right.start_ticks for left, right in zip(ordered, ordered[1:], strict=False))


def test_vocal_vertical_range_move_transfers_covered_clip_shell_once():
    from bdf_studio.core.models import ensure_track_vocal_clip_integrity
    from bdf_studio.core.partial_clips import move_vocal_note_ranges

    project = Project(bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead"))
    harmony = Track(name="Harmony")
    project.tracks.append(harmony)
    lead.notes = [Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你")]
    ensure_track_vocal_clip_integrity(lead, project.ppq)
    original_clip = lead.vocal_clips[0]

    result = move_vocal_note_ranges(project, [lead.id], 0, 960, 0, 1)

    assert result["track_delta"] == 1
    assert not lead.vocal_clips
    assert len(harmony.vocal_clips) == 1
    assert harmony.vocal_clips[0].id == original_clip.id
    assert harmony.notes[0].clip_id == original_clip.id
    assert not lead.notes


def test_vocal_delete_range_splits_clip_shell_without_hidden_note_state():
    from bdf_studio.core.models import ensure_track_vocal_clip_integrity

    project, track, _, _ = fixture_project()
    ensure_track_vocal_clip_integrity(track, project.ppq)

    result = delete_vocal_note_range(project, track.id, 240, 1200)

    assert result["vocal_notes_removed"] == 2
    assert [(clip.start_ticks, clip.duration_ticks) for clip in track.vocal_clips] == [(0, 240), (1200, 240)]
    assert len({clip.id for clip in track.vocal_clips}) == 2
    assert {note.clip_id for note in track.notes} == {clip.id for clip in track.vocal_clips}


def test_mixed_arrangement_move_copyback_preserves_vocal_clip_shells():
    from bdf_studio.core.models import ensure_track_vocal_clip_integrity
    from bdf_studio.core.partial_clips import move_arrangement_time_range

    project = Project(bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead"))
    lead.notes = [Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你")]
    ensure_track_vocal_clip_integrity(lead, project.ppq)
    original_clip = lead.vocal_clips[0]

    result = move_arrangement_time_range(project, [], [lead.id], 0, 960, 1920)

    assert result["vocal_notes_moved"] == 1
    assert [(clip.id, clip.start_ticks, clip.duration_ticks) for clip in lead.vocal_clips] == [(original_clip.id, 1920, 960)]
    assert lead.notes[0].clip_id == original_clip.id


def test_split_vocal_clip_at_truthfully_splits_note_and_shell():
    from bdf_studio.core.models import EnvelopePoint, ensure_track_vocal_clip_integrity
    from bdf_studio.core.partial_clips import split_vocal_clip_at

    project = Project(bpm=120, ppq=480)
    track = project.add_track(Track(name="Lead"))
    track.notes = [Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你")]
    ensure_track_vocal_clip_integrity(track, project.ppq)
    clip = track.vocal_clips[0]
    clip.automation.pitch_cents = [EnvelopePoint(ticks=240, value=100), EnvelopePoint(ticks=720, value=-100)]

    result = split_vocal_clip_at(project, track.id, clip.id, 480)

    assert result["vocal_notes_split"] == 1
    assert [(item.start_ticks, item.duration_ticks) for item in track.vocal_clips] == [(0, 480), (480, 480)]
    assert track.vocal_clips[0].id == clip.id
    assert track.vocal_clips[1].id != clip.id
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in track.notes] == [(0, 480, "你"), (480, 480, "-")]
    assert track.notes[0].clip_id == track.vocal_clips[0].id
    assert track.notes[1].clip_id == track.vocal_clips[1].id
    assert [(point.ticks, point.value) for point in track.vocal_clips[0].automation.pitch_cents] == [(240, 100), (480, 0)]
    assert [(point.ticks, point.value) for point in track.vocal_clips[1].automation.pitch_cents] == [(480, 0), (720, -100)]
    with pytest.raises(ValueError, match="inside the clip"):
        split_vocal_clip_at(project, track.id, clip.id, 480)


def test_resize_vocal_clip_destructively_trims_edges_and_rejects_overlap():
    from bdf_studio.core.models import EnvelopePoint, ensure_track_vocal_clip_integrity
    from bdf_studio.core.partial_clips import resize_vocal_clip

    project = Project(bpm=120, ppq=480)
    track = project.add_track(Track(name="Lead"))
    track.notes = [Note(start_ticks=240, duration_ticks=960, pitch=60, lyric="你")]
    ensure_track_vocal_clip_integrity(track, project.ppq)
    clip = track.vocal_clips[0]
    clip.automation.pitch_cents = [EnvelopePoint(ticks=300, value=100), EnvelopePoint(ticks=600, value=-100)]

    result = resize_vocal_clip(project, track.id, clip.id, 480, 960)
    assert result["vocal_notes_trimmed"] == 1
    assert (clip := track.vocal_clips[0]).start_ticks == 480 and clip.duration_ticks == 480
    assert [(n.start_ticks, n.duration_ticks, n.lyric) for n in track.notes] == [(480, 480, "-")]
    assert track.notes[0].clip_id == clip.id
    assert [point.ticks for point in clip.automation.pitch_cents] == [480, 600]
    assert clip.automation.pitch_cents[0].value == pytest.approx(-20.0)

    result = resize_vocal_clip(project, track.id, clip.id, 480, 1440)
    assert (track.vocal_clips[0].start_ticks, track.vocal_clips[0].duration_ticks) == (480, 960)
    assert [point.ticks for point in track.vocal_clips[0].automation.pitch_cents] == [480, 600]
    other = type(clip)(start_ticks=1440, duration_ticks=480)
    track.vocal_clips.append(other)
    with pytest.raises(ValueError, match="overlaps an existing vocal clip"):
        resize_vocal_clip(project, track.id, clip.id, 480, 1500)


def test_vocal_clip_resize_split_api_cli_and_mcp_atoms(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Vocal clip atoms")
    track = project.tracks[0]
    track.notes = [Note(start_ticks=240, duration_ticks=960, pitch=60, lyric="你")]
    store.save(project)
    track = store.get(project.id).tracks[0]
    clip = track.vocal_clips[0]
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-clips/{clip.id}/resize", json={"start_ticks": 480, "end_ticks": 960})
    assert response.status_code == 200, response.text
    assert response.json()["vocal_notes_trimmed"] == 1
    saved = store.get(project.id)
    assert (saved.tracks[0].vocal_clips[0].start_ticks, saved.tracks[0].vocal_clips[0].duration_ticks) == (480, 480)

    cli.cmd_split_vocal_clip(SimpleNamespace(project=project.id, track=track.id, clip=clip.id, split_ticks=720))
    assert json.loads(capsys.readouterr().out)["vocal_notes_split"] == 1
    saved = store.get(project.id)
    assert len(saved.tracks[0].vocal_clips) == 2

    payload = json.loads(mcp.resize_vocal_clip_tool(project.id, track.id, clip.id, 480, 720))
    assert payload["end_ticks"] == 720
    saved = store.get(project.id)
    first = next(item for item in saved.tracks[0].vocal_clips if item.id == clip.id)
    assert (first.start_ticks, first.duration_ticks) == (480, 240)


def test_vocal_clip_disabled_api_cli_mcp_and_render_input(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.core.render_fingerprint import vocal_render_input_hash

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Vocal clip disable")
    track = project.tracks[0]
    track.notes = [Note(start_ticks=240, duration_ticks=480, pitch=60, lyric="你")]
    store.save(project)
    track = store.get(project.id).tracks[0]
    clip = track.vocal_clips[0]
    active_hash = vocal_render_input_hash(project, track)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-clips/{clip.id}/disabled", json={"disabled": True})
    assert response.status_code == 200, response.text
    saved = store.get(project.id)
    assert saved.tracks[0].vocal_clips[0].disabled is True
    assert saved.tracks[0].active_vocal_notes() == []
    assert vocal_render_input_hash(saved, saved.tracks[0]) != active_hash

    cli.cmd_set_vocal_clip_disabled(SimpleNamespace(project=project.id, track=track.id, clip=clip.id, disabled=False))
    assert json.loads(capsys.readouterr().out)["vocal_clip_disabled"] is False
    assert len(store.get(project.id).tracks[0].active_vocal_notes()) == 1

    payload = json.loads(mcp.set_vocal_clip_disabled_tool(project.id, track.id, clip.id, True))
    assert payload["vocal_clip_disabled"] is True
    assert store.get(project.id).tracks[0].active_vocal_notes() == []


def test_whole_vocal_clip_clipboard_preserves_content_and_rejects_overlap():
    project, track, first, second = fixture_project()
    validate_project(project)
    ensure_track_vocal_clip_integrity(track, project.ppq)
    clip = track.vocal_clips[0]
    clip.automation.dynamic.append(EnvelopePoint(ticks=120, value=0.5))
    # Deterministic conflict rule: explicit clip-local ownership wins over a
    # legacy/orphan track point at the same tick rather than creating duplicates.
    track.automation.dynamic.append(EnvelopePoint(ticks=120, value=0.2))
    track.breaths.append(Breath(start_ticks=240, duration_ticks=120, intensity=1.2))
    ensure_track_vocal_clip_integrity(track, project.ppq)
    assert [(point.ticks, point.value) for point in clip.automation.dynamic] == [(120, 0.5)]
    assert track.automation.dynamic == []

    payload = copy_vocal_clip(project, track.id, clip.id)

    assert payload["clip"]["duration_ticks"] == clip.duration_ticks
    assert [(point["ticks"], point["value"]) for point in payload["clip"]["automation"]["dynamic"]] == [(120, 0.5)]
    assert [note["start_ticks"] for note in payload["notes"]] == [0, 960]
    assert [breath["start_ticks"] for breath in payload["breaths"]] == [240]

    result = paste_vocal_clip(project, track.id, payload, 2400)

    pasted_clip = next(item for item in track.vocal_clips if item.id == result["clip_id"])
    assert pasted_clip.id != clip.id
    assert (pasted_clip.start_ticks, pasted_clip.duration_ticks) == (2400, clip.duration_ticks)
    assert [point.ticks for point in pasted_clip.automation.dynamic] == [2520]
    pasted_notes = [note for note in track.notes if note.clip_id == pasted_clip.id]
    assert [(note.start_ticks, note.lyric) for note in pasted_notes] == [(2400, "你"), (3360, "好")]
    assert all(note.id not in {first.id, second.id} for note in pasted_notes)
    assert any(breath.start_ticks == 2640 and breath.intensity == 1.2 for breath in track.breaths)

    with pytest.raises(ValueError, match="overlaps an existing vocal clip"):
        paste_vocal_clip(project, track.id, payload, 500)
    with pytest.raises(ValueError, match="overlaps an existing vocal clip"):
        duplicate_vocal_clip(project, track.id, clip.id, 1000)

    duplicate = duplicate_vocal_clip(project, track.id, clip.id, 4800)
    duplicate_id = duplicate["clip_id"]
    assert duplicate_id in {item.id for item in track.vocal_clips}
    removed = delete_vocal_clip(project, track.id, duplicate_id)
    assert removed["vocal_clip_deleted"] == 1
    assert duplicate_id not in {item.id for item in track.vocal_clips}
    assert not any(note.clip_id == duplicate_id for note in track.notes)


def test_whole_vocal_clip_clipboard_api_cli_mcp_atoms(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Vocal clip clipboard atoms")
    track = project.tracks[0]
    track.notes = [Note(start_ticks=240, duration_ticks=480, pitch=60, lyric="你")]
    store.save(project)
    track = store.get(project.id).tracks[0]
    clip = track.vocal_clips[0]
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    client = TestClient(app_module.app)

    copied = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-clips/{clip.id}/copy", json={})
    assert copied.status_code == 200, copied.text
    clipboard = copied.json()
    pasted = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-clips/paste", json={"clipboard": clipboard, "start_ticks": 2400})
    assert pasted.status_code == 200, pasted.text
    pasted_id = pasted.json()["clip_id"]
    saved = store.get(project.id)
    assert pasted_id in {item.id for item in saved.tracks[0].vocal_clips}
    assert any(note.clip_id == pasted_id and note.start_ticks == 2400 for note in saved.tracks[0].notes)

    cli.cmd_copy_vocal_clip(SimpleNamespace(project=project.id, track=track.id, clip=clip.id))
    cli_clipboard = json.loads(capsys.readouterr().out)
    assert cli_clipboard["clip"]["duration_ticks"] == clip.duration_ticks
    cli.cmd_paste_vocal_clip(SimpleNamespace(project=project.id, track=track.id, clipboard_json=json.dumps(cli_clipboard), start_ticks=3600))
    assert json.loads(capsys.readouterr().out)["vocal_clip_pasted"] == 1

    duplicated = json.loads(mcp.duplicate_vocal_clip_tool(project.id, track.id, clip.id, 4800))
    duplicate_id = duplicated["clip_id"]
    assert duplicated["vocal_clip_duplicated"] == 1
    deleted = json.loads(mcp.delete_vocal_clip_tool(project.id, track.id, duplicate_id))
    assert deleted["vocal_clip_deleted"] == 1
    saved = store.get(project.id)
    assert duplicate_id not in {item.id for item in saved.tracks[0].vocal_clips}
