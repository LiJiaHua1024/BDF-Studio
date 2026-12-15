import json
import zipfile

from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.exporters.vpr import export_vpr
from tests.test_interop import sample_project


def test_vpr_uses_real_vocaloid5_sequence_schema(tmp_path):
    path = export_vpr(sample_project(), tmp_path / "song.vpr")
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo("Project/sequence.json")
        assert info.compress_type == zipfile.ZIP_STORED
        data = json.loads(archive.read("Project/sequence.json"))

    master = data["masterTrack"]
    assert master["samplingRate"] in {44100, 48000, 96000}
    assert master["loop"]["isEnabled"] is False
    assert {"pos", "value"} <= set(master["tempo"]["events"][0])
    assert "posTick" not in master["tempo"]["events"][0]
    assert {"bar", "numer", "denom"} <= set(master["timeSig"]["events"][0])
    assert "posTick" not in master["timeSig"]["events"][0]

    track = next(item for item in data["tracks"] if item.get("parts"))
    assert track["type"] == 0
    assert isinstance(track["volume"], dict) and isinstance(track["panpot"], dict)
    assert {"isFolded", "height", "events"} <= set(track["volume"])
    assert {"isFolded", "height", "events"} <= set(track["panpot"])
    assert isinstance(track["isMuted"], bool) and isinstance(track["isSoloMode"], bool)

    part = track["parts"][0]
    assert {"pos", "duration", "styleName", "voice", "notes"} <= set(part)
    assert part["voice"]["compID"].startswith("B") and len(part["voice"]["compID"]) == 16
    note = part["notes"][0]
    assert {"pos", "duration", "number", "velocity", "lyric", "phoneme", "isProtected", "exp", "singingSkill", "vibrato"} <= set(note)
    assert "noteNum" not in note and "posTick" not in note and "durTick" not in note
    assert note["phoneme"] == ""
    assert note["exp"]["opening"] == 127
    assert note["singingSkill"]["weight"] == {"pre": 64, "post": 64}


def test_vpr_mixer_values_use_vocaloid_ranges(tmp_path):
    project = Project(title="Mixer vpr")
    track = project.add_track(Track(type=TrackType.VOCAL, name="Voice"))
    track.volume = 2.0
    track.pan = 1.0
    track.mute = True
    track.solo = True
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="ah"))

    path = export_vpr(project, tmp_path / "mixer.vpr")
    with zipfile.ZipFile(path) as archive:
        data = json.loads(archive.read("Project/sequence.json"))
    exported = next(item for item in data["tracks"] if item.get("parts"))
    assert exported["volume"]["events"][0] == {"pos": 0, "value": 60}
    assert exported["panpot"]["events"][0] == {"pos": 0, "value": 64}
    assert exported["isMuted"] is True and exported["isSoloMode"] is True
