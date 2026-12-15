import pytest
from pydantic import ValidationError

from bdf_studio.core.midi_clips import (
    create_midi_clip,
    create_midi_track,
    delete_midi_clip,
    duplicate_midi_clip,
    midi_crossfade_gain_at,
    midi_crossfade_intervals,
    replace_midi_clip_notes,
    split_midi_clip,
    update_midi_clip,
    visible_midi_notes,
)
from bdf_studio.core.models import Project, TrackType


def test_midi_clip_core_operations_validate_and_roll_back():
    project = Project(title="midi clips")
    track = create_midi_track(project, "General MIDI")
    assert track.type == TrackType.MIDI
    clip = create_midi_clip(project, track.id, 480)
    assert clip.duration_ticks == project.bar_ticks_at(480)

    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100},
        {"start_ticks": 0, "duration_ticks": 240, "pitch": 64, "velocity": 90},
        {"start_ticks": 1800, "duration_ticks": 480, "pitch": 67, "velocity": 80},
    ])
    assert len(clip.notes) == 3
    assert project.duration_ticks() >= clip.end_ticks

    with pytest.raises(ValueError, match="duration"):
        update_midi_clip(project, clip.id, {"duration_ticks": 0})
    assert clip.duration_ticks == project.bar_ticks_at(480)
    update_midi_clip(project, clip.id, {"start_ticks": 960, "duration_ticks": 1920, "name": "Keys", "disabled": True})
    assert clip.start_ticks == 960 and clip.name == "Keys" and clip.disabled is True

    # Overlapping General MIDI notes are valid; visibility only cuts the sustained note
    # at the visible clip boundary without deleting re-extension data.
    update_midi_clip(project, clip.id, {"duration_ticks": 2000, "disabled": False})
    update_midi_clip(project, clip.id, {"fade_in_ticks": 240, "fade_out_ticks": 480})
    assert (clip.fade_in_ticks, clip.fade_out_ticks) == (240, 480)
    with pytest.raises(ValueError, match="fade-in plus fade-out"):
        update_midi_clip(project, clip.id, {"fade_in_ticks": 1600})
    assert clip.fade_in_ticks == 240
    visible = visible_midi_notes(clip)
    assert len(visible) == 3
    sustained = next(note for note in visible if note.pitch == 67)
    assert sustained.start_ticks == 1800
    assert sustained.duration_ticks == 200
    assert next(note for note in clip.notes if note.pitch == 67).duration_ticks == 480

    before = len(clip.notes)
    with pytest.raises(ValidationError):
        replace_midi_clip_notes(project, clip.id, [{"start_ticks": 0, "duration_ticks": 1, "pitch": 200}])
    assert len(clip.notes) == before
    assert delete_midi_clip(project, clip.id) is True
    assert not track.midi_clips


def test_midi_clip_split_and_duplicate_preserve_boundary_notes():
    project = Project(title="midi split", ppq=480)
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 480, 1920)
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 240, "duration_ticks": 960, "pitch": 60, "velocity": 100},
        {"start_ticks": 720, "duration_ticks": 240, "pitch": 64, "velocity": 90},
    ])
    update_midi_clip(project, clip.id, {"fade_in_ticks": 240, "fade_out_ticks": 480})
    left, right = split_midi_clip(project, clip.id, 960)
    assert left.duration_ticks == 480
    assert right.start_ticks == 960 and right.duration_ticks == 1440
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in left.notes] == [(240, 240, 60)]
    assert sorted((n.start_ticks, n.duration_ticks, n.pitch) for n in right.notes) == [(0, 720, 60), (240, 240, 64)]
    assert len({n.id for n in left.notes + right.notes}) == 3
    assert (left.fade_in_ticks, left.fade_out_ticks) == (240, 0)
    assert (right.fade_in_ticks, right.fade_out_ticks) == (0, 480)
    duplicate = duplicate_midi_clip(project, right.id)
    assert duplicate.start_ticks == right.end_ticks
    assert duplicate.duration_ticks == right.duration_ticks
    assert duplicate.id != right.id
    assert all(note.id not in {item.id for item in right.notes} for note in duplicate.notes)
    with pytest.raises(ValueError, match="inside"):
        split_midi_clip(project, left.id, 480)


def test_general_midi_clip_export_preserves_polyphony_and_visibility(tmp_path):
    import mido

    from bdf_studio.exporters.midi_lrc import export_midi

    project = Project(title="midi export", ppq=480)
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 480, 960)
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100},
        {"start_ticks": 0, "duration_ticks": 480, "pitch": 64, "velocity": 90},
        {"start_ticks": 720, "duration_ticks": 480, "pitch": 67, "velocity": 80},
    ])
    out = export_midi(project, tmp_path / "out.mid")
    mid = mido.MidiFile(str(out))
    exported = next(item for item in mid.tracks if any(getattr(msg, "name", "") == "Keys" for msg in item))
    absolute = 0
    events = []
    for msg in exported:
        absolute += msg.time
        if msg.type in {"note_on", "note_off", "program_change"}:
            events.append((absolute, msg.type, getattr(msg, "note", None), getattr(msg, "velocity", getattr(msg, "program", None))))
    assert (0, "program_change", None, 0) in events
    assert (480, "note_on", 60, 100) in events
    assert (480, "note_on", 64, 90) in events
    # Sustained pitch 67 starts at 480+720 and is cut at the visible clip end 1440.
    assert (1200, "note_on", 67, 80) in events
    assert (1440, "note_off", 67, 0) in events


def test_midi_clip_api_cli_and_mcp_atoms(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("MIDI clip atoms")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/midi-tracks", json={"name": "Keys"})
    assert response.status_code == 200, response.text
    track = response.json()["track"]
    assert track["type"] == "midi"
    response = client.post(f"/api/projects/{project.id}/midi-clips", json={"track_id": track["id"], "start_ticks": 480, "duration_ticks": 960, "name": "Riff"})
    assert response.status_code == 200, response.text
    clip = response.json()["clip"]
    response = client.put(f"/api/projects/{project.id}/midi-clips/{clip['id']}/notes", json={"notes": [
        {"start_ticks": 0, "duration_ticks": 240, "pitch": 60, "velocity": 100},
        {"start_ticks": 0, "duration_ticks": 240, "pitch": 64, "velocity": 96},
    ]})
    assert response.status_code == 200, response.text
    assert len(response.json()["clip"]["notes"]) == 2
    response = client.patch(f"/api/projects/{project.id}/midi-clips/{clip['id']}", json={"start_ticks": 960, "name": "Moved riff"})
    assert response.status_code == 200, response.text
    assert response.json()["clip"]["start_ticks"] == 960
    response = client.patch(f"/api/projects/{project.id}/midi-clips/{clip['id']}", json={"fade_in_ticks": 240, "fade_out_ticks": 240})
    assert response.status_code == 200, response.text
    assert (response.json()["clip"]["fade_in_ticks"], response.json()["clip"]["fade_out_ticks"]) == (240, 240)
    bad = client.patch(f"/api/projects/{project.id}/midi-clips/{clip['id']}", json={"duration_ticks": 0})
    assert bad.status_code == 422
    split_response = client.post(f"/api/projects/{project.id}/midi-clips/{clip['id']}/split", json={"split_ticks": 1440})
    assert split_response.status_code == 200, split_response.text
    split_response.json()["second"]
    duplicate_response = client.post(f"/api/projects/{project.id}/midi-clips/{clip['id']}/duplicate")
    assert duplicate_response.status_code == 200, duplicate_response.text
    assert duplicate_response.json()["clip"]["start_ticks"] == 1440

    cli.cmd_midi_clip(SimpleNamespace(project=project.id, operation="update", track="", clip=clip["id"], start_ticks=0, split_ticks=None, duration_ticks=0, name="", patch_json=json.dumps({"disabled": True}), notes_json="[]"))
    assert store.get(project.id).tracks[-1].midi_clips[0].disabled is True
    payload = json.loads(mcp.edit_midi_clip(project.id, "update", clip["id"], patch={"disabled": False}))
    assert payload["disabled"] is False
    payload = json.loads(mcp.create_midi_clip_tool(project.id, track["id"], start_ticks=1920, duration_ticks=480, name="Second"))
    assert payload["start_ticks"] == 1920
    cli.cmd_midi_clip(SimpleNamespace(project=project.id, operation="split", track="", clip=payload["id"], start_ticks=0, split_ticks=2160, duration_ticks=0, name="", patch_json="{}", notes_json="[]"))
    split_parts = [item for item in store.get(project.id).tracks[-1].midi_clips if item.start_ticks in {1920, 2160}]
    assert len(split_parts) == 2
    duplicate_payload = json.loads(mcp.edit_midi_clip(project.id, "duplicate", split_parts[0].id))
    assert duplicate_payload["start_ticks"] == split_parts[0].end_ticks
    assert duplicate_payload["id"] != split_parts[0].id
    payload = json.loads(mcp.edit_midi_clip(project.id, "delete", split_parts[0].id))
    assert payload["deleted"] is True
    assert all(item.id != split_parts[0].id for item in store.get(project.id).tracks[-1].midi_clips)


def test_midi_crossfade_math_and_export_fade_envelope(tmp_path):
    import numpy as np

    from bdf_studio.core.audio import read_audio
    from bdf_studio.exporters.master import (
        _apply_midi_automatic_crossfades,
        _apply_midi_clip_fades,
        _project_master_mix,
        export_master_wav,
    )

    project = Project(title="midi fades", ppq=480)
    track = create_midi_track(project, "Keys")
    first = create_midi_clip(project, track.id, 0, 1920, "First")
    second = create_midi_clip(project, track.id, 960, 1920, "Second")
    intervals = midi_crossfade_intervals(track, first)
    assert [(item.start_ticks, item.end_ticks, item.role) for item in intervals] == [(960, 1920, "outgoing")]
    assert midi_crossfade_gain_at(track, first, 960) == pytest.approx(1.0)
    assert midi_crossfade_gain_at(track, first, 1440) == pytest.approx(2 ** -0.5, abs=1e-3)
    assert midi_crossfade_gain_at(track, second, 1440) == pytest.approx(2 ** -0.5, abs=1e-3)

    constant = np.ones((4800, 1), dtype=np.float32)
    faded = _apply_midi_automatic_crossfades(constant, project, track, first, 2400)
    assert float(faded[0, 0]) == pytest.approx(1.0)
    assert float(faded[1200, 0]) == pytest.approx(1.0)
    assert float(faded[2400, 0]) == pytest.approx(1.0)
    assert float(faded[3600, 0]) == pytest.approx(2 ** -0.5, abs=0.02)
    assert float(faded[4799, 0]) < 0.01

    first.fade_out_ticks = 480
    constant_tail = np.ones((4968, 1), dtype=np.float32)
    manual = _apply_midi_clip_fades(constant_tail, project, first, 2400)
    clip_end_sample = int(2.0 * 2400)
    assert float(manual[int(1.5 * 2400), 0]) == pytest.approx(1.0, abs=0.02)
    assert float(manual[int(1.75 * 2400), 0]) == pytest.approx(0.5, abs=0.03)
    assert float(manual[clip_end_sample - 1, 0]) < 0.01
    assert float(manual[clip_end_sample + 24, 0]) == pytest.approx(0.0)
    first.fade_out_ticks = 0

    replace_midi_clip_notes(project, first.id, [{"start_ticks": 0, "duration_ticks": 1920, "pitch": 60, "velocity": 110}])
    track.midi_clips = [first]
    sr = 24000
    plain_premaster = _project_master_mix(project, sr)
    early = slice(int(0.08 * sr), int(0.30 * sr))
    middle = slice(int(1.0 * sr), int(1.35 * sr))
    plain_early_peak = float(np.max(np.abs(plain_premaster[early])))
    plain_middle_peak = float(np.max(np.abs(plain_premaster[middle])))

    update_midi_clip(project, first.id, {"fade_in_ticks": 480, "fade_out_ticks": 480})
    faded_premaster = _project_master_mix(project, sr)
    faded_path = export_master_wav(project, tmp_path / "faded.wav", sample_rate=sr)
    faded, _ = read_audio(faded_path)

    # Master export loudness normalization is intentionally input-dependent, so
    # absolute peaks of two separately normalized masters are not a meaningful
    # fade-envelope comparison. Compare the pre-master mix directly, then verify
    # the normalized export still contains the same early/middle envelope ratio.
    assert float(np.max(np.abs(faded_premaster[early]))) < plain_early_peak * 0.45
    assert float(np.max(np.abs(faded_premaster[middle]))) > plain_middle_peak * 0.65
    premaster_ratio = float(np.max(np.abs(faded_premaster[early]))) / float(np.max(np.abs(faded_premaster[middle])))
    exported_ratio = float(np.max(np.abs(faded[early]))) / float(np.max(np.abs(faded[middle])))
    assert exported_ratio == pytest.approx(premaster_ratio, abs=0.03)


def test_general_midi_import_preserves_polyphony_and_vocal_default_unchanged(tmp_path):
    import mido

    from bdf_studio.importers.midi import import_midi

    path = tmp_path / "poly.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    track.append(mido.Message("note_on", note=60, velocity=100, time=0))
    track.append(mido.Message("note_on", note=64, velocity=96, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, time=480))
    track.append(mido.Message("note_off", note=64, velocity=0, time=0))
    mid.tracks.append(track)
    mid.save(path)

    general = import_midi(path, general_midi=True)
    midi_track = general.tracks[0]
    assert midi_track.type.value == "midi"
    assert len(midi_track.midi_clips) == 1
    assert sorted(note.pitch for note in midi_track.midi_clips[0].notes) == [60, 64]
    assert len(midi_track.notes) == 0

    vocal = import_midi(path)
    assert vocal.tracks[0].type.value == "vocal"
    assert vocal.tracks[0].notes
    assert not vocal.tracks[0].midi_clips


def test_general_midi_notes_are_audible_in_master_and_stem_exports(tmp_path):
    import json
    import zipfile

    import numpy as np

    from bdf_studio.core.audio import read_audio
    from bdf_studio.exporters.master import export_master_wav, export_stems_zip

    project = Project(title="MIDI audio export", ppq=480)
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 480, 1920)
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 60, "velocity": 110},
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 64, "velocity": 100},
        {"start_ticks": 960, "duration_ticks": 720, "pitch": 67, "velocity": 90},
    ])

    master = export_master_wav(project, tmp_path / "master.wav", sample_rate=24000)
    audio, sr = read_audio(master)
    assert sr == 24000
    assert len(audio) > 24000
    assert float(np.max(np.abs(audio))) > 0.01
    first_half_second = audio[: int(0.45 * sr)]
    attack_region = audio[int(0.52 * sr): int(1.2 * sr)]
    assert float(np.max(np.abs(first_half_second))) < 1e-5
    assert float(np.max(np.abs(attack_region))) > 0.01

    stems = export_stems_zip(project, tmp_path / "stems.zip", sample_rate=24000)
    with zipfile.ZipFile(stems) as archive:
        manifest = json.loads(archive.read("stems_manifest.json"))
        assert len(manifest["tracks"]) == 1
        assert manifest["tracks"][0]["type"] == "midi"
        assert manifest["tracks"][0]["peak"] > 0.01
        stem_name = manifest["tracks"][0]["file"]
        extracted = tmp_path / stem_name
        extracted.write_bytes(archive.read(stem_name))
    stem_audio, _ = read_audio(extracted)
    assert float(np.max(np.abs(stem_audio))) > 0.01

    clip.disabled = True
    silent = export_master_wav(project, tmp_path / "silent.wav", sample_rate=24000)
    silent_audio, _ = read_audio(silent)
    assert len(silent_audio) == 0 or float(np.max(np.abs(silent_audio))) < 1e-7


def test_midi_clip_paste_type_conversion_and_import_placement(tmp_path):

    import mido

    from bdf_studio.core.instruments import create_ai_instrument_track
    from bdf_studio.core.midi_clips import (
        move_midi_clip,
        paste_midi_clip,
        place_imported_midi_project,
    )
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.importers.midi import import_midi

    store = ProjectStore(tmp_path / "projects")
    project = store.create("MIDI paste import")
    track = create_midi_track(project, "Keys")
    ai_track = create_ai_instrument_track(project, "violin", "Violin")
    clip = create_midi_clip(project, track.id, 480, 960, "Riff")
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100},
        {"start_ticks": 480, "duration_ticks": 480, "pitch": 64, "velocity": 96},
    ])
    update_midi_clip(project, clip.id, {"fade_in_ticks": 120, "fade_out_ticks": 240})
    store.save(project)

    pasted, conversion = paste_midi_clip(project, clip.id, ai_track.id, 1920)
    assert conversion is True
    assert pasted.id != clip.id
    assert pasted.start_ticks == 1920
    assert (pasted.fade_in_ticks, pasted.fade_out_ticks) == (120, 240)
    assert len(pasted.notes) == 2
    assert all(note.id not in {item.id for item in clip.notes} for note in pasted.notes)
    same, conversion = paste_midi_clip(project, clip.id, track.id, 2400)
    assert conversion is False and same.start_ticks == 2400

    # Moving (rather than copying) the source clip onto another MIDI-capable track
    # is the documented ACE type-conversion path and must preserve clip identity.
    moved, conversion = move_midi_clip(project, clip.id, ai_track.id, 4800)
    assert conversion is True
    assert moved.id == clip.id and moved.start_ticks == 4800
    assert all(item.id != clip.id for item in track.midi_clips)
    assert any(item.id == clip.id for item in ai_track.midi_clips)
    moved, conversion = move_midi_clip(project, clip.id, track.id, 480)
    assert conversion is True and moved.start_ticks == 480

    # A 240-PPQ source scales into the 480-PPQ destination at the requested beat.
    path = tmp_path / "place.mid"
    mid = mido.MidiFile(ticks_per_beat=240)
    midi_track = mido.MidiTrack()
    midi_track.append(mido.Message("program_change", program=0, time=0))
    midi_track.append(mido.Message("note_on", note=67, velocity=90, time=0))
    midi_track.append(mido.Message("note_off", note=67, velocity=0, time=240))
    mid.tracks.append(midi_track)
    mid.save(path)
    imported = import_midi(path, general_midi=True)
    result = place_imported_midi_project(project, imported, track.id, 960)
    imported_clip = result["clips"][0]
    assert imported_clip.start_ticks == 960
    assert imported_clip.duration_ticks == 480
    assert [(note.start_ticks, note.duration_ticks, note.pitch) for note in imported_clip.notes] == [(0, 480, 67)]
    assert result["ppq_scaled"] is True and result["tempo_map_imported"] is False

    separate_project = Project(title="separate", ppq=480)
    separate_result = place_imported_midi_project(separate_project, imported, None, 480)
    assert len(separate_result["tracks"]) == 1
    assert separate_result["tracks"][0].type.value == "midi"
    assert separate_result["clips"][0].start_ticks == 480

def test_midi_clip_paste_import_api_cli_mcp(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    import mido
    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.instruments import create_ai_instrument_track
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("MIDI atoms")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/midi-tracks", json={"name": "Keys"})
    track = response.json()["track"]
    response = client.post(f"/api/projects/{project.id}/midi-clips", json={"track_id": track["id"], "start_ticks": 0, "duration_ticks": 960, "name": "Riff"})
    clip = response.json()["clip"]
    client.put(f"/api/projects/{project.id}/midi-clips/{clip['id']}/notes", json={"notes": [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100}]})
    current = store.get(project.id)
    ai_track = create_ai_instrument_track(current, "violin", "Violin")
    store.save(current)

    response = client.post(f"/api/projects/{project.id}/midi-clips/{clip['id']}/paste", json={"target_track_id": ai_track.id, "start_ticks": 960})
    assert response.status_code == 200, response.text
    assert response.json()["type_conversion"] is True
    pasted = response.json()["clip"]
    assert pasted["start_ticks"] == 960 and pasted["id"] != clip["id"]

    response = client.post(f"/api/projects/{project.id}/midi-clips/{pasted['id']}/move", json={"target_track_id": track["id"], "start_ticks": 4800})
    assert response.status_code == 200, response.text
    assert response.json()["type_conversion"] is True
    assert response.json()["clip"]["id"] == pasted["id"]
    assert response.json()["clip"]["start_ticks"] == 4800
    saved_ai = next(item for item in store.get(project.id).tracks if item.id == ai_track.id)
    assert all(item.id != pasted["id"] for item in saved_ai.midi_clips)

    path = tmp_path / "import.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    midi_track = mido.MidiTrack()
    midi_track.append(mido.Message("note_on", note=64, velocity=96, time=0))
    midi_track.append(mido.Message("note_off", note=64, velocity=0, time=480))
    mid.tracks.append(midi_track)
    mid.save(path)
    with path.open("rb") as handle:
        response = client.post(
            f"/api/projects/{project.id}/import-midi-clips",
            files={"file": ("import.mid", handle, "audio/midi")},
            data={"track_id": track["id"], "start_ticks": "1920"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["clips"][0]["start_ticks"] == 1920
    assert response.json()["tempo_map_imported"] is False

    cli.cmd_midi_clip(SimpleNamespace(project=project.id, operation="paste", track=track["id"], clip=clip["id"], start_ticks=2400, split_ticks=None, duration_ticks=0, name="", patch_json="{}", notes_json="[]", path=""))
    cli.cmd_midi_clip(SimpleNamespace(project=project.id, operation="move", track=ai_track.id, clip=pasted["id"], start_ticks=5280, split_ticks=None, duration_ticks=0, name="", patch_json="{}", notes_json="[]", path=""))
    payload = json.loads(mcp.edit_midi_clip(project.id, "move", pasted["id"], target_track_id=track["id"], start_ticks=4800))
    assert payload["clip"]["start_ticks"] == 4800 and payload["type_conversion"] is True
    payload = json.loads(mcp.edit_midi_clip(project.id, "paste", clip["id"], target_track_id=track["id"], start_ticks=2880))
    assert payload["clip"]["start_ticks"] == 2880
    payload = json.loads(mcp.import_midi_clips_tool(project.id, str(path), track["id"], 3360))
    assert payload["clips"][0]["start_ticks"] == 3360
    final_track = next(item for item in store.get(project.id).tracks if item.id == track["id"])
    starts = sorted(item.start_ticks for item in final_track.midi_clips)
    assert {2400, 2880, 3360, 4800}.issubset(set(starts))


def test_midi_controller_curves_validate_split_duplicate_and_partial_copy():
    from bdf_studio.core.midi_clips import replace_midi_clip_controller_curve
    from bdf_studio.core.partial_clips import midi_clip_piece

    project = Project(title="midi controllers", ppq=480)
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 0, 1920)
    replace_midi_clip_controller_curve(project, clip.id, "cc64", [
        {"tick": 0, "value": 0},
        {"tick": 960, "value": 127},
    ])
    replace_midi_clip_controller_curve(project, clip.id, "pitch_bend", [
        {"tick": 0, "value": -8192},
        {"tick": 960, "value": 8191},
    ])
    with pytest.raises(Exception, match="outside"):
        replace_midi_clip_controller_curve(project, clip.id, "cc64", [{"tick": 0, "value": 128}])
    assert [point.value for point in clip.controller_curves["cc64"]] == [0, 127]

    left, right = split_midi_clip(project, clip.id, 480)
    assert [(point.tick, point.value) for point in left.controller_curves["cc64"]] == [(0, 0), (480, 64)]
    assert [(point.tick, point.value) for point in right.controller_curves["cc64"]] == [(0, 64), (480, 127), (1440, 127)]
    duplicate = duplicate_midi_clip(project, right.id)
    assert [(point.tick, point.value) for point in duplicate.controller_curves["cc64"]] == [(0, 64), (480, 127), (1440, 127)]
    assert {point.id for point in duplicate.controller_curves["cc64"]}.isdisjoint({point.id for point in right.controller_curves["cc64"]})

    piece = midi_clip_piece(right, 480, 960)
    assert piece.controller_curves["cc64"][0].tick == 0
    assert piece.controller_curves["cc64"][0].value == 64


def test_midi_controller_import_export_and_agent_atoms(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    import mido
    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore
    from bdf_studio.exporters.midi_lrc import export_midi
    from bdf_studio.importers.midi import import_midi

    source = tmp_path / "controllers.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    mt = mido.MidiTrack()
    mt.append(mido.Message("control_change", channel=0, control=64, value=127, time=0))
    mt.append(mido.Message("pitchwheel", channel=0, pitch=4096, time=0))
    mt.append(mido.Message("note_on", channel=0, note=60, velocity=100, time=0))
    mt.append(mido.Message("note_off", channel=0, note=60, velocity=0, time=480))
    mid.tracks.append(mt)
    mid.save(source)
    imported = import_midi(source, general_midi=True)
    clip = imported.tracks[0].midi_clips[0]
    assert clip.controller_curves["cc64"][0].value == 127
    assert clip.controller_curves["pitch_bend"][0].value == 4096

    exported = tmp_path / "exported.mid"
    export_midi(imported, exported)
    roundtrip = mido.MidiFile(exported)
    messages = [msg for track in roundtrip.tracks for msg in track]
    assert any(msg.type == "control_change" and getattr(msg, "control", None) == 64 and msg.value == 127 for msg in messages)
    assert any(msg.type == "pitchwheel" and msg.pitch == 4096 for msg in messages)

    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    store = ProjectStore(tmp_path / "data")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "notify_web", lambda project: None)
    project = Project(title="controller atoms")
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 0, 960)
    store.save(project)
    client = TestClient(app_module.app)
    points = [{"tick": 0, "value": 0}, {"tick": 480, "value": 127}]
    response = client.put(f"/api/projects/{project.id}/midi-clips/{clip.id}/controllers/cc64", json={"points": points})
    assert response.status_code == 200, response.text
    assert response.json()["clip"]["controller_curves"]["cc64"][1]["value"] == 127
    payload = json.loads(mcp.edit_midi_clip(project.id, "controllers", clip.id, controller="pitch_bend", points=[{"tick": 0, "value": -8192}]))
    assert payload["controller_curves"]["pitch_bend"][0]["value"] == -8192
    cli.cmd_midi_clip(SimpleNamespace(project=project.id, operation="controllers", clip=clip.id, controller="cc7", points_json='[{"tick":0,"value":90}]'))
    saved = store.get(project.id)
    saved_clip = next(item for item in saved.tracks[0].midi_clips if item.id == clip.id)
    assert saved_clip.controller_curves["cc7"][0].value == 90


def test_midi_pitch_bend_changes_transparent_export_approximation():
    from bdf_studio.core.midi_clips import replace_midi_clip_controller_curve
    from bdf_studio.exporters.master import _midi_track_buffer

    def render_with_bend(enabled: bool):
        project = Project(title="bend render", ppq=480)
        track = create_midi_track(project, "Keys")
        clip = create_midi_clip(project, track.id, 0, 960)
        replace_midi_clip_notes(project, clip.id, [{"start_ticks": 0, "duration_ticks": 960, "pitch": 69, "velocity": 100}])
        if enabled:
            replace_midi_clip_controller_curve(project, clip.id, "pitch_bend", [{"tick": 0, "value": 0}, {"tick": 480, "value": 8191}])
        rendered = _midi_track_buffer(project, track, 8000, apply_track_mixdown=False)
        assert rendered is not None
        return rendered[0]

    plain = render_with_bend(False)
    bent = render_with_bend(True)
    assert plain.shape == bent.shape
    assert not (plain == bent).all()
