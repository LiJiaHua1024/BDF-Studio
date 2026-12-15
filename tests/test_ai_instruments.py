import asyncio
from pathlib import Path

import numpy as np
import pytest

from bdf_studio.core.audio import read_audio
from bdf_studio.core.instrument_unison import (
    add_instrument_unison_layer,
    configure_instrument_unison,
    duplicate_instrument_unison_layer,
    reorder_instrument_unison_layer,
    update_instrument_unison_layer,
)
from bdf_studio.core.instruments import (
    AI_INSTRUMENTS,
    create_ai_instrument_track,
    has_overlapping_ai_instrument_notes,
    validate_instrument_name,
)
from bdf_studio.core.midi_clips import create_midi_clip, replace_midi_clip_notes
from bdf_studio.core.models import Project, RenderMode, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.midi_ddsp import MidiDDSPEngine
from bdf_studio.exporters.midi_lrc import export_midi
from bdf_studio.server.render_service import RenderService


def _fake_midi_ddsp(tmp_path):
    script = tmp_path / "midi_ddsp_synthesize.py"
    log_path = tmp_path / "programs.log"
    notes_log_path = tmp_path / "track_notes.log"
    script.write_text(f"""import sys
from pathlib import Path
import numpy as np
import soundfile as sf
import mido
args=sys.argv
midi=Path(args[args.index('--midi_path')+1])
out=Path(args[args.index('--output_dir')+1])/'instrument'
out.mkdir(parents=True,exist_ok=True)
mid=mido.MidiFile(str(midi))
programs=[msg.program for item in mid.tracks for msg in item if msg.type=='program_change']
note_counts=[str(sum(1 for msg in item if msg.type=='note_on' and msg.velocity>0)) for item in mid.tracks if any(msg.type=='note_on' for msg in item)]
Path({str(log_path)!r}).open('a').write(','.join(str(item) for item in programs)+'\\n')
Path({str(notes_log_path)!r}).open('a').write('|'.join(note_counts)+'\\n')
t=np.arange(16000,dtype=np.float32)/16000.0
audio=(np.sin(2*np.pi*220*t)*0.1).astype(np.float32)
sf.write(str(out/'mix.wav'),audio,16000)
""", encoding="utf-8")
    return script


def _project_with_instrument():
    project = Project(title="AI instruments", ppq=480)
    track = create_ai_instrument_track(project, "violin", "Solo violin")
    clip = create_midi_clip(project, track.id, 480, 1920)
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 69, "velocity": 100},
        {"start_ticks": 960, "duration_ticks": 960, "pitch": 72, "velocity": 96},
    ])
    return project, track


def test_ai_instrument_catalog_validation_and_midi_program_export(tmp_path):
    assert validate_instrument_name(" Double-Bass ") == "double bass"
    with pytest.raises(ValueError, match="unsupported"):
        validate_instrument_name("ace proprietary piano")
    project, track = _project_with_instrument()
    assert track.type == TrackType.AI_INSTRUMENT
    assert track.instrument_backend == "midi-ddsp"
    assert track.midi_program == AI_INSTRUMENTS["violin"]["program"]
    out = export_midi(project, tmp_path / "instrument.mid")
    import mido
    mid = mido.MidiFile(str(out))
    exported = next(item for item in mid.tracks if any(getattr(msg, "name", "") == "Solo violin" for msg in item))
    program = next(msg.program for msg in exported if msg.type == "program_change")
    assert program == AI_INSTRUMENTS["violin"]["program"]


def test_midi_ddsp_adapter_fails_closed_when_missing_and_renders_with_test_executable(tmp_path):
    missing = MidiDDSPEngine(str(tmp_path / "missing"))
    project, track = _project_with_instrument()
    with pytest.raises(EngineUnavailable, match="unavailable"):
        missing.render_track(project, track, tmp_path / "missing.wav")

    engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    out = engine.render_track(project, track, tmp_path / "instrument.wav")
    audio, sr = read_audio(out)
    assert sr == 16000
    assert len(audio) == 16000
    assert float(np.max(np.abs(audio))) > 0.05


def test_midi_ddsp_partitions_polyphonic_overlap_into_monophonic_voice_lanes(tmp_path):
    project, track = _project_with_instrument()
    clip = track.midi_clips[0]
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 69, "velocity": 100},
        {"start_ticks": 480, "duration_ticks": 960, "pitch": 72, "velocity": 96},
        {"start_ticks": 960, "duration_ticks": 480, "pitch": 76, "velocity": 92},
    ])
    assert has_overlapping_ai_instrument_notes(project, track)
    from bdf_studio.core.instruments import ai_instrument_note_lanes
    lanes = ai_instrument_note_lanes(project, track)
    assert len(lanes) == 2
    for lane in lanes:
        ordered = sorted(lane, key=lambda event: event["start"])
        assert all(left["end"] <= right["start"] for left, right in zip(ordered, ordered[1:], strict=False))

    engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    out = engine.render_track(project, track, tmp_path / "overlap.wav")
    audio, sr = read_audio(out)
    assert sr == 16000 and len(audio) == 16000
    assert float(np.max(np.abs(audio))) > 0.05
    assert (tmp_path / "programs.log").read_text(encoding="utf-8").strip().splitlines()[-1] == "40,40"
    # One subprocess invocation carries two independent monophonic parts rather
    # than silently merging or dropping the overlapping user notes.
    assert (tmp_path / "track_notes.log").read_text(encoding="utf-8").strip().splitlines()[-1] == "2|1"

    store = ProjectStore(tmp_path / "projects")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    service.instrument_engine = engine
    job = service.create_job(project.id, RenderMode.INSTRUMENT_RENDER, track.id)
    assert job.mode == RenderMode.INSTRUMENT_RENDER


def test_instrument_unison_editing_validation_and_service_mixes_independent_layers(tmp_path):
    project, track = _project_with_instrument()
    configure_instrument_unison(project, track.id, enabled=True, offset_ms=20, spread=0.8)
    assert len(track.instrument_unison_layers) == 1
    assert track.instrument_unison_layers[0].instrument_name == "violin"
    added = add_instrument_unison_layer(project, track.id, "cello", gain=0.5)
    assert added.instrument_name == "cello"
    update_instrument_unison_layer(project, track.id, added.id, {"instrument_name": "flute", "gain": 0.7})
    duplicate = duplicate_instrument_unison_layer(project, track.id, added.id)
    assert duplicate.instrument_name == "flute"
    reorder_instrument_unison_layer(project, track.id, duplicate.id, -1)
    with pytest.raises(ValueError, match="unsupported"):
        update_instrument_unison_layer(project, track.id, added.id, {"instrument_name": "ace proprietary violin"})

    store = ProjectStore(tmp_path / "projects")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    service.instrument_engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    job = service.create_job(project.id, RenderMode.INSTRUMENT_RENDER, track.id)
    finished = asyncio.run(service.run_instrument_render(job.id))
    assert finished.status.value == "completed", finished.error
    audio, sr = read_audio(finished.output_path)
    assert sr == 16000
    assert audio.ndim == 2 and audio.shape[1] == 2
    assert float(np.max(np.abs(audio))) > 0.05
    assert len(list((Path(finished.output_path).parent).glob("instrument_unison_layer_*.wav"))) == 3
    assert (tmp_path / "programs.log").read_text(encoding="utf-8").strip().splitlines()[-3:] == ["40", "73", "73"]
    from bdf_studio.core.render_fingerprint import instrument_render_input_hash
    before = instrument_render_input_hash(project, track)
    configure_instrument_unison(project, track.id, spread=0.9)
    assert instrument_render_input_hash(project, track) != before


def test_instrument_unison_api_cli_and_mcp_atoms(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Instrument unison atoms")
    stored = store.get(project.id)
    track = create_ai_instrument_track(stored, "violin", "Solo violin")
    store.save(stored)
    from bdf_studio.core.instrument_library import InstrumentLibrary
    instrument_library = InstrumentLibrary(tmp_path / "instruments")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "instrument_library", instrument_library)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "DATA", tmp_path)
    client = TestClient(app_module.app)

    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison", json={"enabled": True, "offset_ms": 18, "spread": 0.7})
    assert response.status_code == 200, response.text
    layer = response.json()["track"]["instrument_unison_layers"][0]
    assert layer["instrument_name"] == "violin"
    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison/layers", json={"instrument_name": "cello", "gain": 0.6})
    assert response.status_code == 200, response.text
    cello = response.json()["layer"]
    response = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison/layers/{cello['id']}", json={"instrument_name": "flute", "gain": 0.7})
    assert response.status_code == 200, response.text
    assert response.json()["layer"]["instrument_name"] == "flute"

    cli.cmd_instrument_unison(SimpleNamespace(project=project.id, operation="duplicate", track=track.id, layer=cello["id"], enabled=None, offset_ms=None, spread=None, instrument=None, gain=1.0, direction=1, patch_json="{}"))
    stored_track = store.get(project.id).track(track.id)
    assert len(stored_track.instrument_unison_layers) == 3
    payload = json.loads(mcp.edit_instrument_unison(project.id, "reorder", track.id, layer_id=stored_track.instrument_unison_layers[-1].id, direction=-1))
    assert payload["reordered"] is True
    payload = json.loads(mcp.edit_instrument_unison(project.id, "delete", track.id, layer_id=stored_track.instrument_unison_layers[-1].id))
    assert payload["deleted"] is True
    assert len(store.get(project.id).track(track.id).instrument_unison_layers) == 2
    bad = client.post(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison/layers", json={"instrument_name": "ace proprietary violin"})
    assert bad.status_code == 422

    saved = client.post(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison/presets", json={"name": "Open strings", "tags": ["strings", "local"]})
    assert saved.status_code == 200, saved.text
    preset = saved.json()
    assert preset["storage_scope"] == "local-openace"
    assert [layer["instrument_name"] for layer in preset["layers"]] == ["violin", "flute"]
    renamed = client.patch(f"/api/instrument-unison-presets/{preset['id']}", json={"name": "Open strings renamed", "tags": ["orchestral"]})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Open strings renamed"
    disabled = client.post(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison", json={"enabled": False})
    assert disabled.status_code == 200
    applied = client.post(f"/api/projects/{project.id}/tracks/{track.id}/instrument-unison/apply-preset", json={"preset_id": preset["id"]})
    assert applied.status_code == 200, applied.text
    applied_track = applied.json()["track"]
    assert applied_track["instrument_unison_enabled"] is True
    assert [layer["instrument_name"] for layer in applied_track["instrument_unison_layers"]] == ["violin", "flute"]

    cli.cmd_instrument_unison_preset(SimpleNamespace(operation="list", project_id="", track="", preset_id="", name=None, tags=None))
    mcp_payload = json.loads(mcp.apply_instrument_unison_preset_to_track(project.id, track.id, preset["id"]))
    assert mcp_payload["track"]["instrument_unison_enabled"] is True
    deleted = client.delete(f"/api/instrument-unison-presets/{preset['id']}")
    assert deleted.status_code == 200
    assert client.get("/api/instrument-unison-presets").json() == []


def test_instrument_render_service_adopts_fresh_output_and_api_truthfully_reports_availability(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Instrument service")
    service = RenderService(store, tmp_path / "renders")
    service.instrument_engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    stored = store.get(project.id)
    track = create_ai_instrument_track(stored, "cello", "Cello")
    clip = create_midi_clip(stored, track.id, 0, 960)
    replace_midi_clip_notes(stored, clip.id, [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100}])
    store.save(stored)

    job = service.create_job(project.id, RenderMode.INSTRUMENT_RENDER, track.id)
    finished = asyncio.run(service.run_instrument_render(job.id))
    assert finished.status.value == "completed"
    audio, sr = read_audio(finished.output_path)
    assert sr == 16000 and len(audio) == 16000
    adopted = store.get(project.id).track(track.id)
    assert adopted.render_path == finished.output_path
    assert adopted.render_fingerprint

    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    monkeypatch.setattr(app_module, "store", store)
    original_service = app_module.render_service
    class MissingService:
        instrument_engine = MidiDDSPEngine(str(tmp_path / "missing"))
    monkeypatch.setattr(app_module, "render_service", MissingService())
    client = TestClient(app_module.app)
    catalog = client.get("/api/instruments")
    assert catalog.status_code == 200
    assert catalog.json()["available"] is False
    assert "not ACE Studio proprietary" in catalog.json()["truth_boundary"]
    response = client.post(f"/api/projects/{project.id}/ai-instrument-tracks", json={"instrument_name": "flute", "name": "Flute"})
    assert response.status_code == 200, response.text
    assert response.json()["track"]["type"] == "ai_instrument"
    bad = client.post(f"/api/projects/{project.id}/ai-instrument-tracks", json={"instrument_name": "ace proprietary violin"})
    assert bad.status_code == 422
    monkeypatch.setattr(app_module, "render_service", original_service)


def test_bounded_ai_instrument_articulations_transform_exported_performance(tmp_path):
    import mido

    from bdf_studio.core.instruments import ai_instrument_performance_segments
    from bdf_studio.core.midi_clips import create_midi_track, move_midi_clip
    from bdf_studio.core.models import MidiControlPoint, MidiNote

    project, track = _project_with_instrument()
    clip = track.midi_clips[0]
    clip.duration_ticks = 3840
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100, "articulation": "legato"},
        {"start_ticks": 960, "duration_ticks": 960, "pitch": 62, "velocity": 100, "articulation": "pizzicato"},
        {"start_ticks": 1920, "duration_ticks": 960, "pitch": 64, "velocity": 100, "articulation": "tremolo"},
        {"start_ticks": 2880, "duration_ticks": 960, "pitch": 65, "velocity": 100, "articulation": "mute"},
    ])
    segments = ai_instrument_performance_segments(project, track)
    assert len(segments[(clip.id, 0)]) == 1
    assert segments[(clip.id, 0)][0].duration_ticks == 960
    assert 180 <= segments[(clip.id, 1)][0].duration_ticks <= 225
    assert len(segments[(clip.id, 2)]) == 8
    assert max(note.duration_ticks for note in segments[(clip.id, 2)]) < 110
    assert segments[(clip.id, 3)][0].velocity == 46
    assert segments[(clip.id, 3)][0].duration_ticks < 960

    out = export_midi(project, tmp_path / "articulated.mid")
    mid = mido.MidiFile(str(out))
    exported = next(item for item in mid.tracks if any(getattr(msg, "name", "") == "Solo violin" for msg in item))
    absolute = []
    tick = 0
    for message in exported:
        tick += message.time
        if message.type in {"note_on", "note_off"}:
            absolute.append((tick, message.type, message.note, message.velocity))
    tremolo_ons = [item for item in absolute if item[1] == "note_on" and item[2] == 64 and item[3] > 0]
    assert len(tremolo_ons) == 8
    mute_on = next(item for item in absolute if item[1] == "note_on" and item[2] == 65 and item[3] > 0)
    assert mute_on[3] == 46
    pizzicato_on = next(item for item in absolute if item[1] == "note_on" and item[2] == 62 and item[3] > 0)
    pizzicato_off = next(item for item in absolute if item[0] >= pizzicato_on[0] and item[2] == 62 and (item[1] == "note_off" or item[3] == 0))
    assert 180 <= pizzicato_off[0] - pizzicato_on[0] <= 225

    clip.controller_curves["vibrato"] = [MidiControlPoint(tick=0, value=127)]
    clip.controller_curves["brightness"] = [MidiControlPoint(tick=0, value=64)]
    clip.controller_curves["volume"] = [MidiControlPoint(tick=0, value=96)]
    clip.controller_curves["attack"] = [MidiControlPoint(tick=0, value=32)]
    midi_track = create_midi_track(project, "General MIDI")
    moved, converted = move_midi_clip(project, clip.id, midi_track.id, clip.start_ticks)
    assert converted
    assert all(note.articulation == "smart" for note in moved.notes)
    assert "vibrato" not in moved.controller_curves
    assert "brightness" not in moved.controller_curves
    assert "volume" not in moved.controller_curves
    assert "attack" not in moved.controller_curves

    # Mixed arrangement-range paste into General MIDI uses the same documented
    # type-specific payload loss rather than leaving hidden dead AI-only data.
    project, track = _project_with_instrument()
    source_clip = track.midi_clips[0]
    source_clip.notes[0].articulation = "pizzicato"
    source_clip.controller_curves["vibrato"] = [MidiControlPoint(tick=0, value=127)]
    source_clip.controller_curves["brightness"] = [MidiControlPoint(tick=0, value=64)]
    source_clip.controller_curves["volume"] = [MidiControlPoint(tick=0, value=96)]
    source_clip.controller_curves["attack"] = [MidiControlPoint(tick=0, value=32)]
    general = create_midi_track(project, "Range target")
    from bdf_studio.core.partial_clips import paste_arrangement_time_range
    paste_arrangement_time_range(project, [], [{"track_id": general.id, "clip": source_clip, "relative_start": 0}], [], 0)
    pasted = project.track(general.id).midi_clips[0]
    assert all(note.articulation == "smart" for note in pasted.notes)
    assert "vibrato" not in pasted.controller_curves
    assert "brightness" not in pasted.controller_curves
    assert "volume" not in pasted.controller_curves
    assert "attack" not in pasted.controller_curves

    with pytest.raises(ValueError):
        MidiNote(start_ticks=0, duration_ticks=480, pitch=60, articulation="growl")


def test_pitch_effect_articulations_are_bounded_stepped_transformations(tmp_path):
    import mido

    from bdf_studio.core.instruments import ai_instrument_performance_segments

    project, track = _project_with_instrument()
    clip = track.midi_clips[0]
    clip.duration_ticks = 3840
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 60, "velocity": 100, "articulation": "general"},
        {"start_ticks": 960, "duration_ticks": 960, "pitch": 63, "velocity": 100, "articulation": "glissando"},
        {"start_ticks": 1920, "duration_ticks": 960, "pitch": 64, "velocity": 100, "articulation": "scoop"},
        {"start_ticks": 2880, "duration_ticks": 960, "pitch": 65, "velocity": 100, "articulation": "arp-fall"},
    ])
    segments = ai_instrument_performance_segments(project, track)

    glissando = segments[(clip.id, 1)]
    assert [note.pitch for note in glissando] == [60, 61, 62, 63]
    assert sum(note.duration_ticks for note in glissando) == 960
    assert all(left.end_ticks <= right.start_ticks for left, right in zip(glissando, glissando[1:], strict=False))
    assert glissando[-1].duration_ticks > glissando[0].duration_ticks * 4

    scoop = segments[(clip.id, 2)]
    assert [note.pitch for note in scoop] == [62, 63, 64]
    assert sum(note.duration_ticks for note in scoop) == 960
    assert scoop[-1].duration_ticks > scoop[0].duration_ticks * 4

    arp_fall = segments[(clip.id, 3)]
    assert [note.pitch for note in arp_fall] == [65, 64, 63, 62]
    assert sum(note.duration_ticks for note in arp_fall) == 960
    assert arp_fall[0].duration_ticks > arp_fall[-1].duration_ticks * 8

    # Notes too short for a truthful stepped onset remain neutral rather than being
    # chopped into meaningless zero-length MIDI noise.
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 96, "pitch": 64, "velocity": 100, "articulation": "scoop"},
    ])
    short = ai_instrument_performance_segments(project, track)[(clip.id, 0)]
    assert len(short) == 1
    assert short[0].pitch == 64
    assert short[0].duration_ticks == 96

    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 960, "pitch": 60, "velocity": 100, "articulation": "general"},
        {"start_ticks": 960, "duration_ticks": 960, "pitch": 63, "velocity": 100, "articulation": "glissando"},
        {"start_ticks": 1920, "duration_ticks": 960, "pitch": 64, "velocity": 100, "articulation": "scoop"},
        {"start_ticks": 2880, "duration_ticks": 960, "pitch": 65, "velocity": 100, "articulation": "arp-fall"},
    ])
    continuous_segments = ai_instrument_performance_segments(project, track, continuous_pitch_effects=True)
    assert [(note.pitch, note.start_ticks, note.duration_ticks) for note in continuous_segments[(clip.id, 1)]] == [(63, 960, 960)]
    assert [(note.pitch, note.start_ticks, note.duration_ticks) for note in continuous_segments[(clip.id, 2)]] == [(64, 1920, 960)]
    assert [note.pitch for note in continuous_segments[(clip.id, 3)]] == [65, 64, 63, 62]

    from bdf_studio.core.instruments import ai_instrument_vibrato_override_parts
    override_notes = ai_instrument_vibrato_override_parts(project, track, continuous_pitch_effects=True)[0]["notes"]
    continuous_specs = [note.get("continuous_pitch") for note in override_notes]
    assert continuous_specs[1] == {"kind": "glissando", "from_pitch": 60, "to_pitch": 63, "transition_seconds": pytest.approx(0.28)}
    assert continuous_specs[2] == {"kind": "scoop", "from_pitch": 62, "to_pitch": 64, "transition_seconds": pytest.approx(0.18)}
    assert all(spec is None for spec in continuous_specs[3:])

    out = export_midi(project, tmp_path / "pitch-effect-articulations.mid")
    exported = next(item for item in mido.MidiFile(str(out)).tracks if any(getattr(msg, "name", "") == "Solo violin" for msg in item))
    note_ons = [msg.note for msg in exported if msg.type == "note_on" and msg.velocity > 0]
    for pitch in (61, 62, 63, 64, 65):
        assert pitch in note_ons
    assert note_ons.count(62) >= 2  # glissando step and arp-fall tail step
    assert note_ons.count(63) >= 3  # written glissando target, scoop step, arp-fall tail


def test_project_put_rejects_invalid_articulation_with_controlled_422(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Invalid articulation validation")
    stored = store.get(project.id)
    track = create_ai_instrument_track(stored, "violin", "Solo violin")
    clip = create_midi_clip(stored, track.id, 0, 960)
    replace_midi_clip_notes(stored, clip.id, [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100}])
    store.save(stored)
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    payload = client.get(f"/api/projects/{project.id}").json()
    ai_payload = next(item for item in payload["tracks"] if item["type"] == "ai_instrument")
    ai_payload["midi_clips"][0]["notes"][0]["articulation"] = "growl"
    response = client.put(f"/api/projects/{project.id}", json=payload)
    assert response.status_code == 422
    assert "articulation" in str(response.json()["detail"])
    unchanged = client.get(f"/api/projects/{project.id}").json()
    assert next(item for item in unchanged["tracks"] if item["type"] == "ai_instrument")["midi_clips"][0]["notes"][0]["articulation"] == "smart"


def test_stock_midi_ddsp_fallback_fails_loudly_for_authored_vibrato(tmp_path):
    from bdf_studio.core.models import MidiControlPoint

    project, track = _project_with_instrument()
    track.midi_clips[0].controller_curves["vibrato"] = [MidiControlPoint(tick=0, value=96)]
    engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    with pytest.raises(EngineUnavailable, match="stock CLI ignores"):
        engine.render_track(project, track, tmp_path / "vibrato-stock.wav")


def test_stock_midi_ddsp_fallback_fails_loudly_for_authored_brightness(tmp_path):
    from bdf_studio.core.models import MidiControlPoint

    project, track = _project_with_instrument()
    track.midi_clips[0].controller_curves["brightness"] = [MidiControlPoint(tick=0, value=96)]
    engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    with pytest.raises(EngineUnavailable, match="stock CLI ignores"):
        engine.render_track(project, track, tmp_path / "brightness-stock.wav")


def test_stock_midi_ddsp_fallback_fails_loudly_for_authored_volume_and_attack(tmp_path):
    from bdf_studio.core.models import MidiControlPoint

    for key in ("volume", "attack"):
        project, track = _project_with_instrument()
        track.midi_clips[0].controller_curves[key] = [MidiControlPoint(tick=0, value=96)]
        fake_dir = tmp_path / f"fake-{key}"
        fake_dir.mkdir()
        engine = MidiDDSPEngine(str(_fake_midi_ddsp(fake_dir)))
        with pytest.raises(EngineUnavailable, match="stock CLI ignores"):
            engine.render_track(project, track, tmp_path / f"{key}-stock.wav")


def test_stock_midi_ddsp_fallback_fails_loudly_for_continuous_pitch(tmp_path):
    project, track = _project_with_instrument()
    clip = track.midi_clips[0]
    clip.notes[0].articulation = "general"
    clip.notes[1].articulation = "glissando"
    engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    with pytest.raises(EngineUnavailable, match="continuous pitch input"):
        engine.render_track(project, track, tmp_path / "continuous-stock.wav")


def test_continuous_pitch_curve_and_q_pitch_row_mapping():
    import numpy as np

    from bdf_studio.engines.midi_ddsp_render import (
        apply_continuous_pitch_overrides,
        continuous_pitch_curve,
    )

    curve = continuous_pitch_curve(31, {"from_pitch": 60, "to_pitch": 63, "transition_seconds": 0.04}, frame_rate=250)
    assert len(curve) == 31
    assert curve[0] == pytest.approx(60.0)
    assert curve[-1] == pytest.approx(63.0)
    assert curve[9] == pytest.approx(63.0)
    assert curve[4] < 63.0
    assert np.all(np.diff(curve) >= -1e-6)

    class FakeFrame:
        def __init__(self, rows):
            self.rows = rows
        def iterrows(self):
            return iter(enumerate(self.rows))

    frame = FakeFrame([
        {"pitch": 0, "onset": 0, "offset": 10},
        {"pitch": 63, "onset": 10, "offset": 40},
        {"pitch": 0, "onset": 40, "offset": 50},
    ])
    q_pitch = np.zeros((1, 50, 1), dtype=np.float32)
    q_pitch[0, 10:41, 0] = 63
    overridden, stats = apply_continuous_pitch_overrides(q_pitch, frame, [{"continuous_pitch": {"kind": "glissando", "from_pitch": 60, "to_pitch": 63, "transition_seconds": 0.04}}])
    assert stats["note_rows"] == 1
    assert stats["applied"] == 1
    assert overridden[0, 10, 0] == pytest.approx(60.0)
    assert overridden[0, 40, 0] == pytest.approx(63.0)
    assert overridden[0, 19, 0] == pytest.approx(63.0)
    assert overridden[0, 15, 0] < 63.0
    assert overridden[0, 9, 0] == 0
    assert overridden[0, 41, 0] == 0


def test_scalar_expression_schema_override_payload_and_driver_row_mapping(tmp_path):
    import json

    from pydantic import ValidationError

    from bdf_studio.core.instruments import ai_instrument_vibrato_override_parts
    from bdf_studio.core.models import MidiClip, MidiControlPoint
    from bdf_studio.engines.midi_ddsp_render import apply_expression_overrides

    clip = MidiClip(start_ticks=0, duration_ticks=960, controller_curves={"vibrato": [{"tick": 0, "value": 0}, {"tick": 480, "value": 127}], "brightness": [{"tick": 0, "value": 0}, {"tick": 480, "value": 127}], "volume": [{"tick": 0, "value": 0}, {"tick": 480, "value": 127}], "attack": [{"tick": 0, "value": 0}, {"tick": 480, "value": 127}]})
    assert clip.controller_curves["vibrato"][1].value == 127
    assert clip.controller_curves["brightness"][1].value == 127
    assert clip.controller_curves["volume"][1].value == 127
    assert clip.controller_curves["attack"][1].value == 127
    with pytest.raises(ValidationError):
        MidiClip(start_ticks=0, duration_ticks=960, controller_curves={"vibrato": [{"tick": 0, "value": 128}]})
    with pytest.raises(ValidationError):
        MidiClip(start_ticks=0, duration_ticks=960, controller_curves={"brightness": [{"tick": 0, "value": 128}]})
    with pytest.raises(ValidationError):
        MidiClip(start_ticks=0, duration_ticks=960, controller_curves={"volume": [{"tick": 0, "value": 128}]})
    with pytest.raises(ValidationError):
        MidiClip(start_ticks=0, duration_ticks=960, controller_curves={"attack": [{"tick": 0, "value": 128}]})
    with pytest.raises(ValidationError):
        MidiClip(start_ticks=0, duration_ticks=960, controller_curves={"split_tones": [{"tick": 0, "value": 127}]})

    project, track = _project_with_instrument()
    stored_clip = track.midi_clips[0]
    stored_clip.controller_curves["vibrato"] = [
        MidiControlPoint(tick=0, value=0),
        MidiControlPoint(tick=960, value=127),
    ]
    stored_clip.controller_curves["brightness"] = [
        MidiControlPoint(tick=0, value=0),
        MidiControlPoint(tick=960, value=127),
    ]
    stored_clip.controller_curves["volume"] = [
        MidiControlPoint(tick=0, value=0),
        MidiControlPoint(tick=960, value=127),
    ]
    stored_clip.controller_curves["attack"] = [
        MidiControlPoint(tick=0, value=0),
        MidiControlPoint(tick=960, value=127),
    ]
    parts = ai_instrument_vibrato_override_parts(project, track)
    assert len(parts) == 1
    assert [round(note["vibrato"], 6) for note in parts[0]["notes"]] == [0.0, 1.0]
    assert [round(note["brightness"], 6) for note in parts[0]["notes"]] == [0.0, 1.0]
    assert [round(note["volume"], 6) for note in parts[0]["notes"]] == [0.0, 1.0]
    assert [round(note["attack"], 6) for note in parts[0]["notes"]] == [0.0, 1.0]
    assert all(note["end_seconds"] > note["start_seconds"] for note in parts[0]["notes"])

    stored_clip.controller_curves.pop("vibrato")
    stored_clip.controller_curves.pop("brightness")
    stored_clip.controller_curves.pop("volume")
    stored_clip.controller_curves.pop("attack")
    assert all("vibrato" not in note for note in ai_instrument_vibrato_override_parts(project, track)[0]["notes"])
    assert all("brightness" not in note for note in ai_instrument_vibrato_override_parts(project, track)[0]["notes"])
    assert all("volume" not in note for note in ai_instrument_vibrato_override_parts(project, track)[0]["notes"])
    assert all("attack" not in note for note in ai_instrument_vibrato_override_parts(project, track)[0]["notes"])

    # Uncontrolled notes remain ordered placeholders so later controlled clips
    # cannot shift onto earlier generated rows in the custom driver.
    later = create_midi_clip(project, track.id, 2880, 960)
    replace_midi_clip_notes(project, later.id, [{"start_ticks": 0, "duration_ticks": 480, "pitch": 67, "velocity": 96}])
    later.controller_curves["vibrato"] = [MidiControlPoint(tick=0, value=127)]
    mixed_specs = ai_instrument_vibrato_override_parts(project, track)[0]["notes"]
    assert len(mixed_specs) == 3
    assert "vibrato" not in mixed_specs[0]
    assert "vibrato" not in mixed_specs[1]
    assert mixed_specs[2]["vibrato"] == pytest.approx(1.0)
    track.midi_clips = [clip for clip in track.midi_clips if clip.id != later.id]

    class _Loc:
        def __init__(self, frame):
            self.frame = frame
        def __setitem__(self, key, value):
            row_index, column = key
            self.frame.rows[row_index][column] = value

    class FakeFrame:
        def __init__(self, rows):
            self.rows = rows
            self.loc = _Loc(self)
        def iterrows(self):
            return iter(enumerate(self.rows))

    frame = FakeFrame([
        {"pitch": 0, "vibrato": 0.4, "brightness": 0.4, "volume": 0.4, "attack": 0.4},
        {"pitch": 69, "vibrato": 0.4, "brightness": 0.4, "volume": 0.4, "attack": 0.4},
        {"pitch": 0, "vibrato": 0.4, "brightness": 0.4, "volume": 0.4, "attack": 0.4},
        {"pitch": 72, "vibrato": 0.4, "brightness": 0.4, "volume": 0.4, "attack": 0.4},
    ])
    stats = apply_expression_overrides(frame, [{"vibrato": 0.0, "brightness": 0.0, "volume": 0.0, "attack": 0.0}, {"vibrato": 1.0, "brightness": 1.0, "volume": 1.0, "attack": 1.0}])
    assert stats == {"note_rows": 2, "override_specs": 2, "applied": 2}
    assert frame.rows[1]["vibrato"] == 0.0
    assert frame.rows[3]["vibrato"] == 1.0
    assert frame.rows[1]["brightness"] == 0.0
    assert frame.rows[3]["brightness"] == 1.0
    assert frame.rows[1]["volume"] == 0.0
    assert frame.rows[3]["volume"] == 1.0
    assert frame.rows[1]["attack"] == 0.0
    assert frame.rows[3]["attack"] == 1.0
    assert frame.rows[0]["vibrato"] == 0.4
    assert frame.rows[0]["brightness"] == 0.4
    assert frame.rows[0]["volume"] == 0.4
    assert frame.rows[0]["attack"] == 0.4

    # A sibling Python next to the upstream launcher selects OpenACE's custom
    # driver and receives the durable expression sidecar. The fake Python copies it
    # before the engine's temporary render directory is removed.
    fake = _fake_midi_ddsp(tmp_path)
    copied = tmp_path / "copied_overrides.json"
    invocation = tmp_path / "driver_invocation.log"
    python = tmp_path / "python.py"
    python.write_text(f"""import json, shutil, sys
from pathlib import Path
import numpy as np
import soundfile as sf
args=sys.argv
Path({str(invocation)!r}).write_text('\\n'.join(args), encoding='utf-8')
overrides=Path(args[args.index('--expression_overrides')+1])
shutil.copyfile(overrides, {str(copied)!r})
out=Path(args[args.index('--output_dir')+1])/'instrument'
out.mkdir(parents=True,exist_ok=True)
t=np.arange(16000,dtype=np.float32)/16000.0
sf.write(str(out/'mix.wav'),(np.sin(2*np.pi*220*t)*0.1).astype(np.float32),16000)
""", encoding="utf-8")
    stored_clip.controller_curves["vibrato"] = [MidiControlPoint(tick=0, value=127)]
    stored_clip.controller_curves["brightness"] = [MidiControlPoint(tick=0, value=64)]
    stored_clip.controller_curves["volume"] = [MidiControlPoint(tick=0, value=96)]
    stored_clip.controller_curves["attack"] = [MidiControlPoint(tick=0, value=32)]
    stored_clip.notes[0].articulation = "general"
    stored_clip.notes[1].articulation = "glissando"
    engine = MidiDDSPEngine(str(fake))
    engine.render_track(project, track, tmp_path / "vibrato.wav")
    payload = json.loads(copied.read_text(encoding="utf-8"))
    assert invocation.read_text(encoding="utf-8").splitlines()[1].endswith("midi_ddsp_render.py")
    assert payload["parts"][0]["notes"]
    assert all(note["vibrato"] == pytest.approx(1.0) for note in payload["parts"][0]["notes"])
    assert all(note["brightness"] == pytest.approx(64.0 / 127.0) for note in payload["parts"][0]["notes"])
    assert all(note["volume"] == pytest.approx(96.0 / 127.0) for note in payload["parts"][0]["notes"])
    assert all(note["attack"] == pytest.approx(32.0 / 127.0) for note in payload["parts"][0]["notes"])
    assert "continuous_pitch" not in payload["parts"][0]["notes"][0]
    assert payload["parts"][0]["notes"][1]["continuous_pitch"]["kind"] == "glissando"
    assert payload["parts"][0]["notes"][1]["continuous_pitch"]["from_pitch"] == 69
    assert payload["parts"][0]["notes"][1]["continuous_pitch"]["to_pitch"] == 72


def test_instrument_render_cancellation_before_integration_save_is_not_adopted(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Instrument cancel boundary")
    service = RenderService(store, tmp_path / "renders")
    service.instrument_engine = MidiDDSPEngine(str(_fake_midi_ddsp(tmp_path)))
    stored = store.get(project.id)
    track = create_ai_instrument_track(stored, "cello", "Cello")
    clip = create_midi_clip(stored, track.id, 0, 960)
    replace_midi_clip_notes(stored, clip.id, [{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 100}])
    store.save(stored)
    job = service.create_job(project.id, RenderMode.INSTRUMENT_RENDER, track.id)

    import bdf_studio.server.render_service as render_service_module

    original_read_audio = render_service_module.read_audio

    def cancel_after_output_decode(*args, **kwargs):
        result = original_read_audio(*args, **kwargs)
        service.cancel_job(job.id)
        return result

    monkeypatch.setattr(render_service_module, "read_audio", cancel_after_output_decode)
    result = asyncio.run(service.run_instrument_render(job.id))

    adopted = store.get(project.id).track(track.id)
    assert result.status.value == "canceled"
    assert not adopted.render_path
    assert not adopted.render_fingerprint
