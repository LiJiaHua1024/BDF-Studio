"""Regression tests for Track assignment validation and finite exporter gain/pan guards (EXP-44)."""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from bdf_studio.core.models import (
    BusTrack,
    Note,
    Project,
    SendRoute,
    Track,
    TrackType,
)
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.exporters.vpr import export_vpr


@pytest.mark.parametrize(
    "bad_volume",
    [math.nan, math.inf, -math.inf, -0.01, 2.01],
)
def test_track_and_bus_reject_invalid_volume_assignment(bad_volume: float) -> None:
    track = Track(name="Lead", type=TrackType.VOCAL)
    with pytest.raises(ValidationError):
        track.volume = bad_volume
    assert track.volume == pytest.approx(0.8)

    bus = BusTrack(name="Vox Bus")
    with pytest.raises(ValidationError):
        bus.volume = bad_volume
    assert bus.volume == pytest.approx(1.0)

    send = SendRoute(target_bus_id=bus.id, level=0.5)
    with pytest.raises(ValidationError):
        send.level = bad_volume
    assert send.level == pytest.approx(0.5)


@pytest.mark.parametrize(
    "bad_pan",
    [math.nan, math.inf, -math.inf, -1.01, 1.01],
)
def test_track_and_bus_reject_invalid_pan_assignment(bad_pan: float) -> None:
    track = Track(name="Lead", type=TrackType.VOCAL)
    with pytest.raises(ValidationError):
        track.pan = bad_pan
    assert track.pan == pytest.approx(0.0)

    bus = BusTrack(name="Vox Bus")
    with pytest.raises(ValidationError):
        bus.pan = bad_pan
    assert bus.pan == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("field", "nonfinite_val"),
    [
        ("volume", math.nan),
        ("volume", math.inf),
        ("pan", math.nan),
        ("pan", -math.inf),
    ],
)
def test_exporters_reject_model_constructed_nonfinite_track_mixer_values(
    tmp_path: Path,
    field: str,
    nonfinite_val: float,
) -> None:
    base_track = Track(
        name="Bypassed",
        type=TrackType.VOCAL,
        notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="啊")],
    )
    corrupted_data = base_track.model_dump()
    corrupted_data[field] = nonfinite_val
    corrupted_track = Track.model_construct(**corrupted_data)
    # Restore sub-models needed by exporters after model_construct dict dump
    corrupted_track = Track.model_construct(
        **{
            **base_track.__dict__,
            field: nonfinite_val,
        }
    )
    project = Project.model_construct(
        **{
            **Project(title="Corrupt Export Guard").__dict__,
            "tracks": [corrupted_track],
        }
    )

    svp_out = tmp_path / "corrupt.svp"
    ustx_out = tmp_path / "corrupt.ustx"
    vpr_out = tmp_path / "corrupt.vpr"

    with pytest.raises(ValueError, match="finite"):
        export_svp(project, svp_out)
    assert not svp_out.exists()

    with pytest.raises(ValueError, match="finite"):
        export_ustx(project, ustx_out)
    assert not ustx_out.exists()

    with pytest.raises(ValueError, match="finite"):
        export_vpr(project, vpr_out)
    assert not vpr_out.exists()
