import pytest

from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import Note, Project, Track, VocalClip


def project_with_notes(first_duration=480, second_start=480):
    project = Project(title="overlap")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=first_duration, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=second_start, duration_ticks=480, pitch=62, lyric="好"))
    return project


def test_validate_project_rejects_overlapping_vocal_notes():
    with pytest.raises(ValueError, match="may not overlap"):
        validate_project(project_with_notes(first_duration=480, second_start=240))


def test_validate_project_allows_exactly_adjacent_vocal_notes():
    validate_project(project_with_notes(first_duration=480, second_start=480))



def test_legacy_vocal_notes_migrate_to_durable_clips(tmp_path):
    project = project_with_notes(first_duration=240, second_start=240)
    project.tracks[0].add_note(Note(start_ticks=3000, duration_ticks=240, pitch=64, lyric="呀"))
    path = tmp_path / "legacy.openace.json"

    project.save(path)
    loaded = Project.load(path)

    track = loaded.tracks[0]
    assert len(track.vocal_clips) == 2
    assert all(note.clip_id for note in track.notes)
    first, second = track.vocal_clips
    assert (first.start_ticks, first.duration_ticks) == (0, 720)
    assert (second.start_ticks, second.duration_ticks) == (3000, 240)
    assert {note.clip_id for note in track.notes[:2]} == {first.id}
    assert track.notes[2].clip_id == second.id


def test_empty_vocal_clip_persists_and_member_expands_clip(tmp_path):
    project = Project(title="vocal clips")
    track = project.add_track(Track(name="Lead"))
    clip = VocalClip(start_ticks=960, duration_ticks=480)
    track.vocal_clips.append(clip)
    track.add_note(Note(start_ticks=960, duration_ticks=720, pitch=60, lyric="你", clip_id=clip.id))
    path = tmp_path / "clips.openace.json"

    project.save(path)
    loaded = Project.load(path)

    assert len(loaded.tracks[0].vocal_clips) == 1
    assert loaded.tracks[0].vocal_clips[0].id == clip.id
    assert loaded.tracks[0].vocal_clips[0].duration_ticks == 720
    assert loaded.tracks[0].notes[0].clip_id == clip.id
