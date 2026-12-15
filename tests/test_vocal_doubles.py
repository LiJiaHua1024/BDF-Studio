import json
from types import SimpleNamespace

from bdf_studio.core.editing import create_vocal_doubles
from bdf_studio.core.models import Note, Project, Track
from bdf_studio.core.phonemes import ensure_note_phonemes


def test_vocal_doubles_create_humanized_editable_tracks():
    project = Project(title="Doubles")
    track = project.add_track(Track(name="Lead", language="en"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hi"))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="you"))
    for note in track.notes:
        ensure_note_phonemes(note, "en", 500.0)

    created = create_vocal_doubles(project, track.id, count=2, similarity=85.0, randomize_user_pitch=True, seed=7)

    assert len(created) == 2
    assert project.tracks[1:3] == created
    assert created[0].pan == -0.5
    assert created[1].pan == 0.5
    assert all(not double.clips and not double.render_path for double in created)
    assert all(len(double.notes) == 2 for double in created)
    assert any(
        (copy.start_ticks, copy.duration_ticks) != (source.start_ticks, source.duration_ticks)
        for double in created
        for copy, source in zip(double.notes, track.sorted_notes(), strict=False)
    )
    for double in created:
        ordered = double.sorted_notes()
        for left, right in zip(ordered, ordered[1:], strict=False):
            assert right.start_ticks >= left.start_ticks + left.duration_ticks
        for note in ordered:
            vowels = [phoneme for phoneme in note.phonemes if phoneme.is_vowel]
            assert vowels and abs(vowels[0].start_ms) <= 0.75
            first_vowel_index = next(index for index, phoneme in enumerate(note.phonemes) if phoneme.is_vowel)
            body_total = sum(phoneme.duration_ms for phoneme in note.phonemes[first_vowel_index:])
            expected_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
            assert abs(body_total - expected_ms) < 0.1
    assert any(
        [(phoneme.start_ms, phoneme.duration_ms) for phoneme in copy.phonemes] != [(phoneme.start_ms, phoneme.duration_ms) for phoneme in source.phonemes]
        for double in created
        for copy, source in zip(double.notes, track.sorted_notes(), strict=False)
        if copy.phonemes and source.phonemes
    )


def test_vocal_doubles_similarity_100_is_exact_except_identity_and_pan():
    project = Project(title="Doubles")
    track = project.add_track(Track(name="Lead", language="en"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hi"))
    ensure_note_phonemes(track.notes[0], "en", 500.0)

    created = create_vocal_doubles(project, track.id, count=1, similarity=100.0, seed=3)

    copy = created[0].notes[0]
    source = track.notes[0]
    assert (copy.start_ticks, copy.duration_ticks, copy.pitch, copy.lyric) == (source.start_ticks, source.duration_ticks, source.pitch, source.lyric)
    assert copy.id != source.id
    assert [(phoneme.start_ms, phoneme.duration_ms) for phoneme in copy.phonemes] == [(phoneme.start_ms, phoneme.duration_ms) for phoneme in source.phonemes]


def test_vocal_doubles_reject_invalid_source_and_range():
    project = Project(title="Doubles")
    track = project.add_track(Track(name="Lead"))
    try:
        create_vocal_doubles(project, track.id)
        raise AssertionError("expected empty track rejection")
    except ValueError as exc:
        assert "with notes" in str(exc)
    track.add_note(Note(start_ticks=0, duration_ticks=240, pitch=60, lyric="hi"))
    try:
        create_vocal_doubles(project, track.id, similarity=20)
        raise AssertionError("expected range rejection")
    except ValueError as exc:
        assert "similarity" in str(exc)


def test_vocal_doubles_api_cli_and_mcp_atoms(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = store.create("Doubles atoms")
    track = project.tracks[0]
    track.language = "en"
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hi"))
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)

    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-doubles", json={"count": 1, "similarity": 90, "seed": 11})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["tracks"]) == 1
    assert payload["tracks"][0]["name"].endswith("double 1")
    assert len(store.get(project.id).tracks) == 2
    assert client.post(f"/api/projects/{project.id}/tracks/{track.id}/vocal-doubles", json={"similarity": 20}).status_code == 422

    cli.cmd_vocal_doubles(SimpleNamespace(project=project.id, track=track.id, count=1, similarity=100.0, randomize_user_pitch=False, seed=5))
    assert len(store.get(project.id).tracks) == 3
    mcp_payload = json.loads(mcp.create_vocal_doubles(project.id, track.id, count=1, similarity=95.0, seed=6))
    assert len(mcp_payload["tracks"]) == 1
    assert len(store.get(project.id).tracks) == 4
