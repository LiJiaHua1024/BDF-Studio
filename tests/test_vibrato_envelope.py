import pytest
import yaml

from bdf_studio.core.editing import split_note
from bdf_studio.core.models import Note, Project, Track, Vibrato
from bdf_studio.core.pitch import vibrato_envelope
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.ustx import import_ustx


def test_vibrato_attack_release_envelope_shape():
    note = Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        vibrato=Vibrato(start_ratio=0.5, depth_cents=40, frequency_hz=5, attack_ratio=0.5, release_ratio=0.5),
    )
    duration_ms = 1000.0
    assert vibrato_envelope(note, 499, duration_ms) == 0
    assert vibrato_envelope(note, 500, duration_ms) == 0
    assert vibrato_envelope(note, 625, duration_ms) == pytest.approx(0.5)
    assert vibrato_envelope(note, 750, duration_ms) == pytest.approx(1.0)
    assert vibrato_envelope(note, 875, duration_ms) == pytest.approx(0.5)
    assert vibrato_envelope(note, 1000, duration_ms) == 0


def test_vibrato_envelope_roundtrips_ustx_in_out(tmp_path):
    project = Project(name="Envelope", bpm=120)
    track = project.add_track(Track(name="Lead", type="vocal"))
    track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="你",
        vibrato=Vibrato(start_ratio=0.25, depth_cents=40, frequency_hz=4, attack_ratio=0.2, release_ratio=0.3),
    ))
    path = export_ustx(project, tmp_path / "env.ustx")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    vibrato = raw["voice_parts"][0]["notes"][0]["vibrato"]
    assert vibrato["in"] == pytest.approx(20.0)
    assert vibrato["out"] == pytest.approx(30.0)

    imported = import_ustx(path, "imported")
    imported_vibrato = imported.tracks[0].notes[0].vibrato
    assert imported_vibrato is not None
    assert imported_vibrato.attack_ratio == pytest.approx(0.2)
    assert imported_vibrato.release_ratio == pytest.approx(0.3)


def _combined_split_envelope(first, second, split_ms, offset_ms):
    if offset_ms <= split_ms:
        return vibrato_envelope(first, offset_ms, split_ms)
    return vibrato_envelope(second, offset_ms - split_ms, 500.0 - split_ms)


def test_split_inside_vibrato_plateau_preserves_attack_envelope_exactly():
    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    note = track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="你",
        vibrato=Vibrato(start_ratio=0.2, depth_cents=40, frequency_hz=5, attack_ratio=0.2),
    ))
    first, second = split_note(project, track.id, note.id, 240)
    assert first.vibrato is not None and second.vibrato is not None
    assert first.vibrato.release_ratio == 0
    assert second.vibrato.attack_ratio == 0
    # At 120 BPM the 480-tick note is 500ms and the split is at 250ms.
    for offset in [100, 120, 140, 180, 200, 240, 250, 300, 400, 499]:
        expected = vibrato_envelope(note, offset, 500.0)
        actual = _combined_split_envelope(first, second, 250.0, float(offset))
        assert actual == pytest.approx(expected, abs=1e-6)


def test_split_before_vibrato_activation_preserves_envelope_exactly():
    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    note = track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="你",
        vibrato=Vibrato(start_ratio=0.4, depth_cents=40, frequency_hz=5, attack_ratio=0.3, release_ratio=0.2),
    ))
    first, second = split_note(project, track.id, note.id, 96)
    assert first.vibrato is None
    assert second.vibrato is not None
    for offset in [0, 100, 200, 260, 320, 420, 499]:
        expected = vibrato_envelope(note, offset, 500.0)
        actual = _combined_split_envelope(first, second, 100.0, float(offset))
        assert actual == pytest.approx(expected, abs=1e-6)


def test_split_inside_vibrato_attack_or_release_rejects_loudly():
    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    attack_note = track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="你",
        vibrato=Vibrato(start_ratio=0.2, attack_ratio=0.4),
    ))
    with pytest.raises(ValueError, match="attack/release transition"):
        split_note(project, track.id, attack_note.id, 120)
    release_note = track.add_note(Note(
        start_ticks=480,
        duration_ticks=480,
        pitch=60,
        lyric="啊",
        vibrato=Vibrato(start_ratio=0.0, attack_ratio=0.0, release_ratio=0.4),
    ))
    with pytest.raises(ValueError, match="attack/release transition"):
        split_note(project, track.id, release_note.id, 840)


def test_merge_split_plateau_envelope_roundtrip_preserves_attack_release_exactly():
    from bdf_studio.core.editing import merge_notes

    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    original = track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="你",
        vibrato=Vibrato(start_ratio=0.2, depth_cents=40, frequency_hz=5, phase=0.35, attack_ratio=0.2, release_ratio=0.2),
    ))
    first, second = split_note(project, track.id, original.id, 240)
    merged = merge_notes(project, track.id, [first.id, second.id])
    assert merged.vibrato is not None
    assert merged.vibrato.start_ratio == pytest.approx(0.2, abs=0.002)
    assert merged.vibrato.attack_ratio == pytest.approx(0.2, abs=0.002)
    assert merged.vibrato.release_ratio == pytest.approx(0.2, abs=0.002)
    assert merged.vibrato.phase == pytest.approx(0.35, abs=0.001)
    for offset in [100, 130, 179, 180, 250, 419, 420, 460, 499]:
        assert vibrato_envelope(merged, offset, 500.0) == pytest.approx(vibrato_envelope(original, offset, 500.0), abs=1e-6)


def test_merge_split_before_activation_roundtrip_preserves_envelope_exactly():
    from bdf_studio.core.editing import merge_notes

    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    original = track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="你",
        vibrato=Vibrato(start_ratio=0.4, depth_cents=40, frequency_hz=5, phase=0.7, attack_ratio=0.3, release_ratio=0.2),
    ))
    first, second = split_note(project, track.id, original.id, 48)
    merged = merge_notes(project, track.id, [first.id, second.id])
    assert merged.vibrato is not None
    assert merged.vibrato.start_ratio == pytest.approx(0.4, abs=0.002)
    assert merged.vibrato.attack_ratio == pytest.approx(0.3, abs=0.002)
    assert merged.vibrato.release_ratio == pytest.approx(0.2, abs=0.002)
    assert merged.vibrato.phase == pytest.approx(0.7, abs=0.001)
    for offset in [0, 199, 200, 230, 290, 400, 450, 499]:
        assert vibrato_envelope(merged, offset, 500.0) == pytest.approx(vibrato_envelope(original, offset, 500.0), abs=1e-6)


def test_lyricless_vibrato_split_merge_roundtrip():
    from bdf_studio.core.editing import merge_notes

    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    original = track.add_note(Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="",
        vibrato=Vibrato(start_ratio=0.2, depth_cents=40, frequency_hz=5, phase=0.35, attack_ratio=0.2, release_ratio=0.2),
    ))
    first, second = split_note(project, track.id, original.id, 240)
    assert second.lyric == ""
    assert "continuation" in second.techniques
    merged = merge_notes(project, track.id, [first.id, second.id])
    assert merged.lyric == ""
    assert merged.vibrato is not None
    assert merged.vibrato.start_ratio == pytest.approx(0.2, abs=0.002)
    assert merged.vibrato.attack_ratio == pytest.approx(0.2, abs=0.002)
    assert merged.vibrato.release_ratio == pytest.approx(0.2, abs=0.002)
