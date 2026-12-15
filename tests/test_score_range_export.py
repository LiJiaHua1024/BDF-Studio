import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import mido
import pytest
import yaml
from fastapi.testclient import TestClient

from bdf_studio import mcp_server as mcp_module
from bdf_studio.core.models import (
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    TempoPoint,
    TimeSignaturePoint,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.score_range import slice_project_score_range
from bdf_studio.exporters.midi_lrc import export_lrc, export_midi
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ufdata import export_ufdata
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.exporters.vpr import export_vpr
from bdf_studio.server import app as app_module

ROOT = Path(__file__).resolve().parents[1]


def make_project() -> Project:
    project = Project(
        title="Range Export",
        bpm=120,
        tempo_map=[TempoPoint(ticks=0, bpm=120), TempoPoint(ticks=960, bpm=60)],
        signature_map=[TimeSignaturePoint(bar=1, numerator=3, denominator=4)],
        time_signature=__import__("bdf_studio.core.models", fromlist=["TimeSignature"]).TimeSignature(numerator=2, denominator=4),
    )
    vocal = Track(name="Lead", type=TrackType.VOCAL, notes=[
        Note(start_ticks=240, duration_ticks=480, pitch=60, lyric="你"),
        Note(start_ticks=960, duration_ticks=480, pitch=62, lyric="好"),
        Note(start_ticks=1440, duration_ticks=240, pitch=64, lyric="外"),
    ])
    midi_track = Track(name="MIDI", type=TrackType.MIDI, midi_clips=[MidiClip(
        start_ticks=0,
        duration_ticks=1920,
        notes=[
            MidiNote(start_ticks=0, duration_ticks=960, pitch=64, velocity=90),
            MidiNote(start_ticks=960, duration_ticks=480, pitch=65, velocity=96),
        ],
        controller_curves={"pitch_bend": [MidiControlPoint(tick=0, value=0), MidiControlPoint(tick=960, value=4096)]},
    )])
    project.tracks = [vocal, midi_track]
    return project


def test_score_range_slice_and_exporters_cut_shift_and_preserve_stepped_maps(tmp_path):
    project = make_project()
    sliced = slice_project_score_range(project, 480, 1200)
    assert [(note.start_ticks, note.duration_ticks, note.lyric) for note in sliced.tracks[0].notes] == [(0, 240, "你"), (480, 240, "好")]
    clip = sliced.tracks[1].midi_clips[0]
    assert (clip.start_ticks, clip.duration_ticks) == (0, 720)
    assert [(note.start_ticks, note.duration_ticks) for note in clip.notes] == [(0, 480), (480, 240)]
    assert [(point.tick, point.value) for point in clip.controller_curves["pitch_bend"]][:2] == [(0, 2048), (480, 4096)]
    assert sliced.bpm == 120
    assert [(point.ticks, point.bpm) for point in sliced.tempo_map] == [(0, 120.0), (480, 60.0)]
    assert (sliced.time_signature.numerator, sliced.time_signature.denominator) == (2, 4)
    assert [(point.bar, point.numerator) for point in sliced.signature_map] == [(1, 3)]
    assert sliced.metadata["score_range_export"]["source_start_ticks"] == 480
    vocal_only = slice_project_score_range(project, 480, 1200, track_ids=[project.tracks[0].id])
    assert len(vocal_only.tracks) == 1 and vocal_only.tracks[0].type == TrackType.VOCAL
    assert vocal_only.metadata["score_range_export"]["track_ids"] == [project.tracks[0].id]

    midi_path = export_midi(sliced, tmp_path / "range.mid")
    parsed = mido.MidiFile(midi_path)
    vocal_events = []
    absolute = 0
    for message in parsed.tracks[1]:
        absolute += message.time
        if message.type in {"note_on", "note_off"}:
            vocal_events.append((absolute, message.type, message.note))
    assert vocal_events == [(0, "note_on", 60), (240, "note_off", 60), (480, "note_on", 62), (720, "note_off", 62)]

    ufdata_path = export_ufdata(sliced, tmp_path / "range.ufdata")
    payload = json.loads(ufdata_path.read_text(encoding="utf-8"))
    assert payload["project"]["tracks"][0]["notes"][:2] == [
        {"key": 60, "tickOn": 0, "tickOff": 240, "lyric": "你", "phoneme": None},
        {"key": 62, "tickOn": 480, "tickOff": 720, "lyric": "好", "phoneme": None},
    ]
    assert payload["project"]["tempos"][:2] == [{"tickPosition": 0, "bpm": 120.0}, {"tickPosition": 480, "bpm": 60.0}]
    with pytest.raises(ValueError, match="start_ticks"):
        slice_project_score_range(project, 1200, 480)


def make_disabled_clip_project() -> Project:
    project = Project(title="Disabled Clip Export", bpm=120)
    active_clip = VocalClip(name="Active", start_ticks=0, duration_ticks=480)
    disabled_clip = VocalClip(name="Disabled", start_ticks=480, duration_ticks=480, disabled=True)
    active_clip.automation.pitch_cents = [EnvelopePoint(ticks=120, value=100.0, curve="step")]
    disabled_clip.automation.pitch_cents = [EnvelopePoint(ticks=600, value=-100.0)]
    vocal = Track(name="Lead", type=TrackType.VOCAL, notes=[
        Note(start_ticks=0, duration_ticks=240, pitch=60, lyric="active", clip_id=active_clip.id),
        Note(start_ticks=480, duration_ticks=240, pitch=62, lyric="disabled", clip_id=disabled_clip.id),
    ], vocal_clips=[active_clip, disabled_clip])
    project.tracks = [vocal]
    return project


def test_score_and_lyric_exporters_omit_disabled_vocal_clip_content(tmp_path):
    project = make_disabled_clip_project()

    midi_path = export_midi(project, tmp_path / "score.mid")
    parsed = mido.MidiFile(midi_path)
    note_numbers = [message.note for track in parsed.tracks for message in track if message.type == "note_on"]
    lyrics = [message.text for track in parsed.tracks for message in track if message.type == "lyrics"]
    assert note_numbers == [60]
    assert lyrics == ["active"]

    lrc = export_lrc(project, tmp_path / "score.lrc").read_text(encoding="utf-8")
    assert "active" in lrc and "disabled" not in lrc

    svp = json.loads(export_svp(project, tmp_path / "score.svp").read_text(encoding="utf-8"))
    group = svp["tracks"][0]["mainGroup"]
    assert [note["lyrics"] for note in group["notes"]] == ["active"]
    pitch_points = group["parameters"]["pitchDelta"]["points"]
    assert pitch_points[1::2] == [100.0]
    assert -100.0 not in pitch_points

    with zipfile.ZipFile(export_vpr(project, tmp_path / "score.vpr")) as archive:
        vpr = json.loads(archive.read("Project/sequence.json"))
    assert [note["lyric"] for note in vpr["tracks"][0]["parts"][0]["notes"]] == ["active"]

    ufdata = json.loads(export_ufdata(project, tmp_path / "score.ufdata").read_text(encoding="utf-8"))
    assert [note["lyric"] for note in ufdata["project"]["tracks"][0]["notes"]] == ["active"]
    assert ufdata["project"]["tracks"][0]["pitch"]["values"] == [1.0]

    ustx_text = export_ustx(project, tmp_path / "score.ustx").read_text(encoding="utf-8")
    ustx = yaml.safe_load(ustx_text)
    voice_notes = ustx["voice_parts"][0]["notes"]
    assert [note["lyric"] for note in voice_notes] == ["active"]


def test_score_range_slice_flattens_active_clip_content_and_automation(tmp_path):
    project = make_disabled_clip_project()
    sliced = slice_project_score_range(project, 0, 960)
    vocal = sliced.tracks[0]
    assert [(note.start_ticks, note.lyric, note.clip_id) for note in vocal.notes] == [(0, "active", None)]
    assert vocal.vocal_clips == []
    assert [(point.ticks, point.value) for point in vocal.automation.pitch_cents] == [(0, 100.0), (120, 100.0)]
    assert all(point.value >= 0 for point in vocal.active_vocal_automation().pitch_cents)
    ufdata = json.loads(export_ufdata(sliced, tmp_path / "range.ufdata").read_text(encoding="utf-8"))
    assert [note["lyric"] for note in ufdata["project"]["tracks"][0]["notes"]] == ["active"]


def test_score_range_export_api_cli_and_mcp(tmp_path, monkeypatch):
    project = make_project()
    store = ProjectStore(tmp_path / "api-projects")
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    response = client.get(f"/api/projects/{project.id}/export/ufdata?start_ticks=480&end_ticks=1200")
    assert response.status_code == 200, response.text
    assert json.loads(response.content)["project"]["tracks"][0]["notes"][0]["tickOn"] == 0
    response = client.get(f"/api/projects/{project.id}/export/mid?start_ticks=480&end_ticks=1200")
    assert response.status_code == 200, response.text
    parsed = mido.MidiFile(file=__import__("io").BytesIO(response.content))
    assert len(parsed.tracks) == 3
    bad = client.get(f"/api/projects/{project.id}/export/ufdata?start_ticks=1200&end_ticks=480")
    assert bad.status_code == 422
    filtered = client.get(f"/api/projects/{project.id}/export/ufdata?start_ticks=480&end_ticks=1200&track_ids={project.tracks[0].id}")
    assert filtered.status_code == 200, filtered.text
    assert len(json.loads(filtered.content)["project"]["tracks"]) == 1
    unknown = client.get(f"/api/projects/{project.id}/export/ufdata?start_ticks=480&end_ticks=1200&track_ids=missing")
    assert unknown.status_code == 422
    no_range = client.get(f"/api/projects/{project.id}/export/ufdata?track_ids={project.tracks[0].id}")
    assert no_range.status_code == 422
    wrong_format = client.get(f"/api/projects/{project.id}/export/wav?start_ticks=480&end_ticks=1200&track_ids={project.tracks[0].id}")
    assert wrong_format.status_code == 422

    env = dict(os.environ)
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    cli_store = ProjectStore(tmp_path / "cli-data" / "projects")
    cli_store.save(project)
    cli_out = tmp_path / "cli-range.ufdata"
    cli = subprocess.run([
        sys.executable, "-m", "bdf_studio.cli", "export", project.id, "ufdata", str(cli_out),
        "--start-ticks", "480", "--end-ticks", "1200",
    ], cwd=ROOT, env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    assert json.loads(cli_out.read_text(encoding="utf-8"))["project"]["tracks"][0]["notes"][0]["tickOff"] == 240
    cli_filtered = tmp_path / "cli-filtered.ufdata"
    cli = subprocess.run([
        sys.executable, "-m", "bdf_studio.cli", "export", project.id, "ufdata", str(cli_filtered),
        "--start-ticks", "480", "--end-ticks", "1200", "--track-ids", project.tracks[0].id,
    ], cwd=ROOT, env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    assert len(json.loads(cli_filtered.read_text(encoding="utf-8"))["project"]["tracks"]) == 1
    cli_no_range = subprocess.run([
        sys.executable, "-m", "bdf_studio.cli", "export", project.id, "ufdata", str(tmp_path / "bad.ufdata"), "--track-ids", project.tracks[0].id,
    ], cwd=ROOT, env=env, capture_output=True, encoding="utf-8")
    assert cli_no_range.returncode != 0 and "requires --start-ticks" in cli_no_range.stderr
    cli_unknown = subprocess.run([
        sys.executable, "-m", "bdf_studio.cli", "export", project.id, "ufdata", str(tmp_path / "bad2.ufdata"), "--start-ticks", "480", "--end-ticks", "1200", "--track-ids", "missing",
    ], cwd=ROOT, env=env, capture_output=True, encoding="utf-8")
    assert cli_unknown.returncode != 0 and "unknown score export track ids" in cli_unknown.stderr

    monkeypatch.setattr(mcp_module, "DATA", tmp_path / "mcp-data")
    monkeypatch.setattr(mcp_module.store, "root", tmp_path / "mcp-data" / "projects")
    mcp_module.store.save(project)
    mcp_out = tmp_path / "mcp-range.mid"
    result = json.loads(mcp_module.export_project(project.id, "mid", str(mcp_out), start_ticks=480, end_ticks=1200))
    assert result["bytes"] > 0 and mcp_out.exists()
    assert len(mido.MidiFile(mcp_out).tracks) == 3
    mcp_filtered = tmp_path / "mcp-filtered.mid"
    result = json.loads(mcp_module.export_project(project.id, "mid", str(mcp_filtered), start_ticks=480, end_ticks=1200, track_ids=project.tracks[0].id))
    assert result["bytes"] > 0 and len(mido.MidiFile(mcp_filtered).tracks) == 2
    try:
        mcp_module.export_project(project.id, "mid", str(tmp_path / "bad.mid"), track_ids=project.tracks[0].id)
        raise AssertionError("track_ids without a range must fail")
    except ValueError as exc:
        assert "requires start_ticks" in str(exc)
    try:
        mcp_module.export_project(project.id, "mid", str(tmp_path / "bad2.mid"), start_ticks=480, end_ticks=1200, track_ids="missing")
        raise AssertionError("unknown track_ids must fail")
    except ValueError as exc:
        assert "unknown score export track ids" in str(exc)
