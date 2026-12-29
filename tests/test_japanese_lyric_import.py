import json

import mido
import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.phonemes import ensure_ordered_note_phonemes
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.ufdata import import_ufdata


def _write_ufdata(path, notes):
    payload = {
        "formatVersion": 1,
        "project": {
            "name": "ja",
            "measurePrefix": 0,
            "tempos": [{"tickPosition": 0, "bpm": 120}],
            "timeSignatures": [],
            "tracks": [
                {
                    "name": "Lead",
                    "notes": [
                        {"key": 60, "tickOn": i * 480, "tickOff": (i + 1) * 480, "lyric": lyric, "phoneme": phoneme}
                        for i, (lyric, phoneme) in enumerate(notes)
                    ],
                }
            ],
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _derive_phonemes(project):
    track = project.tracks[0]
    ensure_ordered_note_phonemes(
        track.notes,
        lambda note: note.language or track.language,
        lambda note: project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0,
    )
    return [[phoneme.symbol for phoneme in note.phonemes] for note in track.notes]


def _write_musicxml(path, lyrics):
    notes = "".join(
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration>"
        f"<type>quarter</type><lyric><syllabic>single</syllabic><text>{lyric}</text></lyric></note>"
        for lyric in lyrics
    )
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="3.1">'
        '<part-list><score-part id="P1"><part-name>Vocal</part-name></score-part></part-list>'
        f'<part id="P1"><measure number="1"><attributes><divisions>1</divisions></attributes>{notes}</measure></part>'
        "</score-partwise>",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("encoding", ["utf-8", "cp932"])
def test_japanese_midi_marks_every_syllable_japanese(tmp_path, encoding):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    for lyric in ("さ", "く", "ら", "花"):
        track.append(mido.MetaMessage("lyrics", text=lyric.encode(encoding).decode("latin-1"), time=0))
        track.append(mido.Message("note_on", note=60, velocity=90, time=0))
        track.append(mido.Message("note_off", note=60, velocity=0, time=480))
    mid.tracks.append(track)
    path = tmp_path / "ja.mid"
    mid.save(str(path))

    project = import_midi(path)

    imported = project.tracks[0]
    assert imported.language == "ja"
    assert [(note.lyric, note.language) for note in imported.notes] == [("さ", "ja"), ("く", "ja"), ("ら", "ja"), ("花", "ja")]
    assert _derive_phonemes(project)[:3] == [["s", "a"], ["k", "ɯ"], ["ɾ", "a"]]


def test_japanese_musicxml_imports_as_japanese(tmp_path):
    project = import_musicxml(_write_musicxml(tmp_path / "ja.musicxml", ["さ", "ク", "ら"]))

    assert project.tracks[0].language == "ja"
    assert _derive_phonemes(project) == [["s", "a"], ["k", "ɯ"], ["ɾ", "a"]]


def test_japanese_ufdata_rederives_foreign_phoneme_sets_from_the_kana(tmp_path):
    path = _write_ufdata(tmp_path / "ja.ufdata", [("ら", "4 a"), ("う", "M"), ("ん", "N\\"), ("か", "k a"), ("-", "M")])

    project = import_ufdata(path)

    notes = project.tracks[0].notes
    assert project.tracks[0].language == "ja"
    # Symbols BDF Studio already knows are kept; X-SAMPA ones are dropped in favour of the lyric.
    assert [[p.symbol for p in note.phonemes] for note in notes] == [[], [], [], ["k", "a"], []]
    assert project.metadata["ufdata_import"]["phoneme_notes_rederived"] == 4
    assert _derive_phonemes(project) == [["ɾ", "a"], ["ɯ"], ["ɴ"], ["k", "a"], ["a"]]


def test_japanese_ufdata_without_a_reading_still_fails_closed(tmp_path):
    path = _write_ufdata(tmp_path / "bad.ufdata", [("か", None), ("?", "M")])

    with pytest.raises(RuntimeError, match="unsupported Ufdata phoneme inventory"):
        import_ufdata(path)


@pytest.mark.parametrize(
    ("route", "filename", "writer"),
    [
        ("/api/import/ufdata", "ja.ufdata", lambda path: _write_ufdata(path, [("さ", "s a"), ("く", "k M")])),
        ("/api/import/musicxml", "ja.musicxml", lambda path: _write_musicxml(path, ["さ", "く"])),
    ],
)
def test_japanese_score_upload_is_accepted(tmp_path, monkeypatch, route, filename, writer):
    monkeypatch.setattr(app_module, "store", ProjectStore(tmp_path / "projects"))
    source = writer(tmp_path / filename)

    with source.open("rb") as handle:
        response = TestClient(app_module.app).post(route, files={"file": (filename, handle, "application/octet-stream")})

    assert response.status_code == 200, response.text
    assert [track["language"] for track in response.json()["tracks"] if track["type"] == "vocal"] == ["ja"]
