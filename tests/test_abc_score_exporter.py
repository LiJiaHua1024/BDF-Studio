import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bdf_studio import cli, mcp_server
from bdf_studio.core.chords import create_default_chord_clip, update_chord_event
from bdf_studio.core.models import (
    ChordEvent,
    MidiClip,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.exporters.abc_score import (
    chord_to_abc_symbol,
    derive_project_key,
    export_abc_file,
    export_flash_lyrics,
    midi_to_abc_note,
    project_to_abc,
)
from bdf_studio.server import app as server_app


def _sample_score_project() -> Project:
    project = Project(title="Spring Echo", bpm=110, ppq=480)
    lead = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    verse = VocalClip(name="Verse", start_ticks=0, duration_ticks=2400)
    chorus = VocalClip(name="Chorus", start_ticks=2400, duration_ticks=1440)
    lead.vocal_clips = [verse, chorus]

    lead.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="春", clip_id=verse.id),
        Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="风", clip_id=verse.id),
        Note(start_ticks=480, duration_ticks=480, pitch=66, lyric="吹", clip_id=verse.id),
        Note(start_ticks=1440, duration_ticks=960, pitch=64, lyric="醒", clip_id=verse.id),
        Note(start_ticks=2400, duration_ticks=480, pitch=65, lyric="梦", clip_id=chorus.id),
    ]

    clip = create_default_chord_clip(project, 0)
    update_chord_event(project, clip.id, clip.chords[0].id, root=2, quality="minor7", bass_pc=5)

    piano = project.add_track(Track(name="Piano", type=TrackType.MIDI))
    piano.midi_clips = [
        MidiClip(
            name="Pad",
            start_ticks=0,
            duration_ticks=1920,
            notes=[MidiNote(start_ticks=0, duration_ticks=960, pitch=48, velocity=80)],
        )
    ]
    return project


def _isolate_stores(monkeypatch, tmp_path: Path) -> ProjectStore:
    projects_dir = tmp_path / "projects"
    exports_dir = tmp_path / "exports"
    projects_dir.mkdir(parents=True, exist_ok=True)
    exports_dir.mkdir(parents=True, exist_ok=True)
    store = ProjectStore(projects_dir)
    monkeypatch.setattr(server_app, "DATA", tmp_path)
    monkeypatch.setattr(server_app, "EXPORTS", exports_dir)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    monkeypatch.setattr(mcp_server, "store", store)
    return store


def test_abc_exporter_header_chords_ties_and_lyrics(tmp_path: Path):
    project = _sample_score_project()
    payload = project_to_abc(project, include_chords=True, include_ins=True)
    abc = payload["abc"]

    assert "X:1\n" in abc
    assert "T:Spring Echo\n" in abc
    assert "M:4/4\n" in abc
    assert "L:1/16\n" in abc
    assert "Q:1/4=110\n" in abc
    assert 'V: Vocal clef=treble name="Vocal Melody" snm="Vocal"' in abc
    assert 'V: Ins clef=treble name="Ins Melody" snm="Inst."' in abc
    assert "K:" in abc
    assert '"Dm7/F"' in abc
    assert "-\n" in abc or "-|" in abc

    lyrics = export_flash_lyrics(project)
    assert "[Verse]\n" in lyrics
    assert "[Chorus]\n" in lyrics
    assert "风吹" in lyrics
    assert "醒" in lyrics
    assert "梦" in lyrics

    out, file_payload = export_abc_file(project, tmp_path / "song.abc", include_chords=True)
    assert out.exists()
    assert out.read_text(encoding="utf-8") == file_payload["abc"]
    assert b"\r\n" not in out.read_bytes()


def test_abc_key_chord_symbol_and_accidentals():
    minor_proj = Project(bpm=100)
    minor_proj.chord_track.clips = []
    minor_notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=69),
        Note(start_ticks=480, duration_ticks=480, pitch=72),
        Note(start_ticks=960, duration_ticks=960, pitch=76),
        Note(start_ticks=1920, duration_ticks=960, pitch=69),
    ]
    abc_key, flash_ks = derive_project_key(minor_proj, minor_notes)
    assert abc_key == "Am"
    assert flash_ks == "A minor"

    slash = ChordEvent(start_ticks=0, root=10, quality="major7", bass_pc=0, duration_ticks=480)
    assert chord_to_abc_symbol(slash, prefer_flats=True) == "Bbmaj7/C"

    bar_acc: dict[str, int] = {}
    assert midi_to_abc_note(66, bar_acc, key_accidentals={}, prefer_flats=False) == "^F"
    assert midi_to_abc_note(66, bar_acc, key_accidentals={}, prefer_flats=False) == "F"
    assert midi_to_abc_note(65, bar_acc, key_accidentals={}, prefer_flats=False) == "=F"
    assert midi_to_abc_note(72, {}, key_accidentals={}, prefer_flats=False) == "c"
    assert midi_to_abc_note(84, {}, key_accidentals={}, prefer_flats=False) == "c'"
    assert midi_to_abc_note(48, {}, key_accidentals={}, prefer_flats=False) == "C,"


def test_empty_project_abc_export_raises_and_returns_422(tmp_path: Path, monkeypatch):
    _isolate_stores(monkeypatch, tmp_path)
    empty = Project(title="Empty")
    with pytest.raises(ValueError, match="no vocal notes"):
        project_to_abc(empty)

    client = TestClient(server_app.app)
    created = client.post("/api/projects", json={"title": "EmptyTest"}).json()
    pid = created["id"]
    res_post = client.post(f"/api/projects/{pid}/export/abc", json={})
    assert res_post.status_code == 422

    res_get = client.get(f"/api/projects/{pid}/export/abc")
    assert res_get.status_code == 422


def test_abc_rest_cli_and_mcp_roundtrip(tmp_path: Path, monkeypatch, capsys):
    store = _isolate_stores(monkeypatch, tmp_path)
    proj = _sample_score_project()
    store.save(proj)

    client = TestClient(server_app.app)
    post_res = client.post(f"/api/projects/{proj.id}/export/abc", json={"include_chords": True, "include_ins": True})
    assert post_res.status_code == 200
    body = post_res.json()
    assert body["bar_count"] >= 1
    assert "V: Vocal" in body["abc"]

    get_res = client.get(f"/api/projects/{proj.id}/export/abc")
    assert get_res.status_code == 200
    assert "X:1\n" in get_res.text

    cli_out = tmp_path / "cli_score.abc"
    cli.main(["export", proj.id, "abc", str(cli_out)])
    capsys.readouterr()
    assert cli_out.exists()
    assert "T:Spring Echo" in cli_out.read_text(encoding="utf-8")

    cli_out_direct = tmp_path / "cli_direct.abc"
    cli.main(["export-abc", proj.id, str(cli_out_direct), "--include-ins"])
    summary = json.loads(capsys.readouterr().out)
    assert summary["bytes"] > 0
    assert "V: Ins" in cli_out_direct.read_text(encoding="utf-8")

    mcp_json = mcp_server.export_project_abc(proj.id, include_chords=True, include_ins=False)
    mcp_data = json.loads(mcp_json)
    assert "V: Vocal" in mcp_data["abc"]
