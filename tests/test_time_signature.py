import json
import zipfile

import mido
import pytest
import yaml
from pydantic import ValidationError

from bdf_studio.core.models import Project, TimeSignature
from bdf_studio.exporters.midi_lrc import export_midi
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.exporters.vpr import export_vpr


def test_time_signature_schema_rejects_invalid_denominator_and_range():
    with pytest.raises(ValidationError):
        TimeSignature(numerator=6, denominator=5)
    with pytest.raises(ValidationError):
        TimeSignature(numerator=0, denominator=4)
    assert TimeSignature(numerator=6, denominator=8).denominator == 8


def test_time_signature_serializes_to_all_project_formats(tmp_path):
    project = Project(title="Meter", time_signature=TimeSignature(numerator=6, denominator=8))

    midi_path = export_midi(project, tmp_path / "meter.mid")
    meta = [msg for track in mido.MidiFile(midi_path).tracks for msg in track if msg.type == "time_signature"]
    assert meta and meta[0].numerator == 6 and meta[0].denominator == 8

    ustx = yaml.safe_load(export_ustx(project, tmp_path / "meter.ustx").read_text(encoding="utf-8"))
    assert ustx["time_signatures"][0]["beat_per_bar"] == 6
    assert ustx["time_signatures"][0]["beat_unit"] == 8

    svp = json.loads(export_svp(project, tmp_path / "meter.svp").read_text(encoding="utf-8"))
    assert svp["time"]["meter"][0]["numerator"] == 6
    assert svp["time"]["meter"][0]["denominator"] == 8

    with zipfile.ZipFile(export_vpr(project, tmp_path / "meter.vpr")) as archive:
        vpr = json.loads(archive.read("Project/sequence.json").decode("utf-8"))
    event = vpr["masterTrack"]["timeSig"]["events"][0]
    assert event["numer"] == 6 and event["denom"] == 8


def test_sectioned_signature_measure_math_validation_and_serialization(tmp_path):
    from bdf_studio.core.editing import set_signature_map
    from bdf_studio.core.models import TimeSignaturePoint
    from bdf_studio.importers.ustx import import_ustx

    project = Project(title="Sectioned Meter")
    points = set_signature_map(
        project,
        None,
        [
            {"bar": 2, "numerator": 3, "denominator": 4},
            {"bar": 4, "numerator": 6, "denominator": 8},
        ],
    )
    assert [point.bar for point in points] == [2, 4]
    assert [project.ticks_for_bar(bar) for bar in range(6)] == [0, 1920, 3840, 5280, 6720, 8160]
    assert project.bar_at_tick(3839) == 1
    assert project.bar_at_tick(3840) == 2
    assert project.signature_at_tick(4000).numerator == 3
    assert project.signature_at_tick(7000).denominator == 8
    assert project.measure_position(4000) == (3, 1, 2)
    with pytest.raises(ValueError, match="greater than zero"):
        set_signature_map(project, None, [{"bar": 0, "numerator": 5, "denominator": 4}])
    with pytest.raises(ValidationError):
        TimeSignaturePoint(bar=2, numerator=4, denominator=5)

    midi_path = export_midi(project, tmp_path / "sectioned.mid")
    track = mido.MidiFile(midi_path).tracks[0]
    positions = []
    absolute = 0
    for msg in track:
        absolute += msg.time
        if msg.type == "time_signature":
            positions.append((absolute, msg.numerator, msg.denominator))
    assert positions == [(0, 4, 4), (3840, 3, 4), (6720, 6, 8)]

    ustx_path = export_ustx(project, tmp_path / "sectioned.ustx")
    ustx = yaml.safe_load(ustx_path.read_text(encoding="utf-8"))
    assert [(item["bar_position"], item["beat_per_bar"], item["beat_unit"]) for item in ustx["time_signatures"]] == [(0, 4, 4), (2, 3, 4), (4, 6, 8)]
    imported = import_ustx(ustx_path)
    assert [(point.bar, point.numerator, point.denominator) for point in imported.signature_map] == [(2, 3, 4), (4, 6, 8)]

    svp = json.loads(export_svp(project, tmp_path / "sectioned.svp").read_text(encoding="utf-8"))
    assert [(item["index"], item["numerator"], item["denominator"]) for item in svp["time"]["meter"]] == [(0, 4, 4), (2, 3, 4), (4, 6, 8)]

    with zipfile.ZipFile(export_vpr(project, tmp_path / "sectioned.vpr")) as archive:
        vpr = json.loads(archive.read("Project/sequence.json").decode("utf-8"))
    assert [(item["bar"], item["numer"], item["denom"]) for item in vpr["masterTrack"]["timeSig"]["events"]] == [(0, 4, 4), (2, 3, 4), (4, 6, 8)]
