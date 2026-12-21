"""Wave 41 Helium QA regression tests."""
from __future__ import annotations

from pathlib import Path

import yaml

from bdf_studio.core.phonemes import phonemes_for_text
from bdf_studio.importers.ustx import import_ustx


def _write_ustx(tmp_path: Path, name: str, notes: list[dict], comment: str = "") -> Path:
    data = {
        "ustx_version": "0.10",
        "name": name,
        "resolution": 480,
        "tempos": [{"position": 0, "bpm": 120.0}],
        "time_signatures": [{"bar_position": 0, "beat_per_bar": 4, "beat_unit": 4}],
        "tracks": [{"track_name": "Lead", "track_color": "Blue", "mute": False, "solo": False, "volume": 0.0, "pan": 0.0}],
        "voice_parts": [{"track_no": 0, "position": 0, "name": "Part 1", "comment": comment, "notes": notes, "curves": []}],
        "wave_parts": [],
    }
    path = tmp_path / f"{name}.ustx"
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def test_w41_ustx_import_infers_mixed_language_and_merges_english_overrides(tmp_path: Path):
    ustx = _write_ustx(
        tmp_path,
        "mixed_zh_en",
        [
            {"position": 0, "duration": 480, "tone": 60, "lyric": "你"},
            {
                "position": 480,
                "duration": 480,
                "tone": 62,
                "lyric": "love",
                "phoneme_overrides": [{"index": 1, "phoneme": "ah", "offset": 20}],
            },
        ],
    )
    project = import_ustx(ustx)
    track = project.tracks[0]
    assert track.language == "mixed"
    for note in track.notes:
        tokens = phonemes_for_text(note.lyric, track.language)
        assert tokens

    en_note = track.notes[1]
    assert len(en_note.phonemes) >= 2
    assert en_note.phonemes[0].symbol == "l"
    assert en_note.phonemes[1].symbol == "ah"
    assert en_note.phonemes[1].locked is True


def test_w41_ustx_import_preserves_ja_en_zh_detection(tmp_path: Path):
    ja_proj = import_ustx(_write_ustx(tmp_path, "ja", [{"position": 0, "duration": 480, "tone": 60, "lyric": "あ"}]))
    en_proj = import_ustx(_write_ustx(tmp_path, "en", [{"position": 0, "duration": 480, "tone": 60, "lyric": "love"}]))
    zh_proj = import_ustx(_write_ustx(tmp_path, "zh", [{"position": 0, "duration": 480, "tone": 60, "lyric": "你"}]))
    assert ja_proj.tracks[0].language == "ja"
    assert en_proj.tracks[0].language == "en"
    assert zh_proj.tracks[0].language == "zh"
