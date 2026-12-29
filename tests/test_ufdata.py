import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.models import EnvelopePoint, Note, Project, TempoPoint, Track, TrackType
from bdf_studio.core.pitch import pitch_envelope_state
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.exporters.ufdata import export_ufdata
from bdf_studio.importers.ufdata import import_ufdata

SAMPLE = {
    "formatVersion": 1,
    "project": {
        "name": "UF sample",
        "tracks": [
            {"name": "Lead", "notes": [
                {"key": 60, "tickOn": 0, "tickOff": 480, "lyric": "Hel", "phoneme": "hh eh l"},
                {"key": 62, "tickOn": 480, "tickOff": 960, "lyric": "lo", "phoneme": "l ow"},
            ], "pitch": {"ticks": [0, 240, 480], "values": [0.2, 0.4, -0.1], "isAbsolute": False}},
            {"name": "Harmony", "notes": [{"key": 64, "tickOn": 0, "tickOff": 480, "lyric": "ah", "phoneme": "aa"}]},
        ],
        "timeSignatures": [
            {"measurePosition": 0, "numerator": 4, "denominator": 4},
            {"measurePosition": 2, "numerator": 3, "denominator": 4},
        ],
        "tempos": [{"tickPosition": 0, "bpm": 96}, {"tickPosition": 1920, "bpm": 120}],
        "measurePrefix": 0,
    },
}


def write_sample(tmp_path: Path) -> Path:
    path = tmp_path / "sample.ufdata"
    path.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return path


def test_ufdata_import_notes_phonemes_tempo_signatures_and_step_pitch(tmp_path):
    project = import_ufdata(write_sample(tmp_path))
    assert project.title == "UF sample"
    assert project.bpm == 96
    assert [(point.ticks, point.bpm) for point in project.tempo_map] == [(0, 96), (1920, 120)]
    assert [(point.bar, point.numerator, point.denominator) for point in project.signature_map] == [(2, 3, 4)]
    lead = project.tracks[0]
    assert lead.language == "en"
    assert [(n.start_ticks, n.duration_ticks, n.pitch, n.lyric, [p.symbol for p in n.phonemes]) for n in lead.notes] == [
        (0, 480, 60, "Hel", ["hh", "eh", "l"]),
        (480, 480, 62, "lo", ["l", "ow"]),
    ]
    assert [(p.ticks, p.value, p.curve, p.absolute_pitch) for p in lead.automation.pitch_cents] == [
        (0, 20.0, "step", None), (240, 40.0, "step", None), (480, -10.0, "step", None),
    ]
    assert pitch_envelope_state(lead.automation.pitch_cents, 239, 60)[0] == pytest.approx(20.0)
    assert pitch_envelope_state(lead.automation.pitch_cents, 240, 60)[0] == pytest.approx(40.0)
    assert pitch_envelope_state(lead.automation.pitch_cents, 479, 60)[0] == pytest.approx(40.0)
    assert pitch_envelope_state(lead.automation.pitch_cents, 480, 60)[0] == pytest.approx(-10.0)


def test_ufdata_absolute_pitch_overlap_and_validation(tmp_path):
    payload = json.loads(json.dumps(SAMPLE))
    lead = payload["project"]["tracks"][0]
    lead["pitch"] = {"ticks": [0, 240, 480], "values": [60.5, None, 61.0], "isAbsolute": True}
    lead["notes"].append({"key": 65, "tickOn": 240, "tickOff": 720, "lyric": "over", "phoneme": None})
    path = tmp_path / "absolute.ufdata"
    path.write_text(json.dumps(payload), encoding="utf-8")
    track = import_ufdata(path).tracks[0]
    assert [(p.ticks, p.absolute_pitch) for p in track.automation.pitch_cents] == [(0, 60.5), (240, None), (480, 61.0)]
    assert [(n.start_ticks, n.duration_ticks, n.lyric) for n in track.notes] == [
        (0, 240, "Hel"),
        (240, 240, "over"),
        (480, 480, "lo"),
    ]
    assert all(left.end_ticks <= right.start_ticks for left, right in zip(track.notes, track.notes[1:], strict=False))

    bad = json.loads(json.dumps(SAMPLE))
    bad["formatVersion"] = 2
    bad_path = tmp_path / "bad.ufdata"
    bad_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(RuntimeError, match="formatVersion 1"):
        import_ufdata(bad_path)
    bad = json.loads(json.dumps(SAMPLE))
    bad["project"]["tracks"][0]["pitch"] = {"ticks": [0], "values": [None], "isAbsolute": False}
    bad_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(RuntimeError, match="null values"):
        import_ufdata(bad_path)


def test_ufdata_overlapping_cjk_lyrics_survive_export_and_reimport(tmp_path):
    project = Project(title="overlap")
    track = Track(name="Lead", type=TrackType.VOCAL)
    track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你好"),
        Note(start_ticks=240, duration_ticks=480, pitch=62, lyric="世界"),
        Note(start_ticks=480, duration_ticks=240, pitch=64, lyric="啊"),
    ]
    project.add_track(track)

    notes = import_ufdata(export_ufdata(project, tmp_path / "overlap.ufdata")).tracks[0].notes

    assert [(n.start_ticks, n.duration_ticks, n.lyric) for n in notes] == [
        (0, 240, "你好"),
        (240, 240, "世界"),
        (480, 240, "啊"),
    ]


def test_ufdata_malformed_nested_shapes_fail_as_controlled_runtime_errors(tmp_path):
    mutations = [
        lambda payload: payload.update({"formatVersion": "not-a-number"}),
        lambda payload: payload["project"].update({"tempos": [[]]}),
        lambda payload: payload["project"].update({"tempos": 1}),
        lambda payload: payload["project"].update({"timeSignatures": [[]]}),
        lambda payload: payload["project"]["tracks"][0].update({"notes": [[]]}),
        lambda payload: payload["project"]["tracks"][0].update({"pitch": {"ticks": 0, "values": []}}),
        lambda payload: payload["project"]["tracks"][0].update({"pitch": {"ticks": ["bad"], "values": [0]}}),
    ]
    for index, mutate in enumerate(mutations):
        payload = json.loads(json.dumps(SAMPLE))
        mutate(payload)
        path = tmp_path / f"malformed-{index}.ufdata"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(RuntimeError, match="Ufdata"):
            import_ufdata(path)


def test_ufdata_export_scales_non480_project_ticks_to_fixed_resolution(tmp_path):
    project = Project(title="Scaled UF", ppq=240)
    track = project.add_track(Track(name="Voice", type=TrackType.VOCAL))
    track.notes.append(Note(start_ticks=120, duration_ticks=240, pitch=60, lyric="ah"))
    track.automation.pitch_cents = [EnvelopePoint(ticks=120, value=100, curve="step")]
    project.tempo_map = [TempoPoint(ticks=120, bpm=90.0)]

    out = export_ufdata(project, tmp_path / "scaled.ufdata")
    payload = json.loads(out.read_text(encoding="utf-8"))
    note = payload["project"]["tracks"][0]["notes"][0]
    assert (note["tickOn"], note["tickOff"]) == (240, 720)
    assert payload["project"]["tracks"][0]["pitch"]["ticks"] == [240]
    assert payload["project"]["tempos"][-1]["tickPosition"] == 240

def test_ufdata_export_roundtrip_options_merge_and_linear_pitch_omission(tmp_path):
    project = import_ufdata(write_sample(tmp_path))
    out = export_ufdata(project, tmp_path / "out.ufdata")
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["formatVersion"] == 1
    assert payload["project"]["tracks"][0]["notes"][0]["phoneme"] == "hh eh l"
    assert payload["project"]["tracks"][0]["pitch"]["values"] == [0.2, 0.4, -0.1]
    roundtrip = import_ufdata(out)
    assert roundtrip.tracks[0].automation.pitch_cents == project.tracks[0].automation.pitch_cents

    bare = export_ufdata(project, tmp_path / "bare.ufdata", include_lyrics=False, include_phonemes=False)
    note = json.loads(bare.read_text(encoding="utf-8"))["project"]["tracks"][0]["notes"][0]
    assert note["lyric"] == "" and note["phoneme"] is None

    merged = export_ufdata(project, tmp_path / "merged.ufdata", merge_tracks=True)
    merged_payload = json.loads(merged.read_text(encoding="utf-8"))
    assert len(merged_payload["project"]["tracks"]) == 1
    assert len(merged_payload["project"]["tracks"][0]["notes"]) == 3
    assert "pitch" not in merged_payload["project"]["tracks"][0]

    linear_project = Project(title="linear")
    track = Track(name="Lead", notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="a")])
    track.automation.pitch_cents.append(EnvelopePoint(ticks=0, value=10, curve="linear"))
    linear_project.add_track(track)
    linear = export_ufdata(linear_project, tmp_path / "linear.ufdata")
    assert "pitch" not in json.loads(linear.read_text(encoding="utf-8"))["project"]["tracks"][0]


def test_ufdata_api_cli_and_mcp_atoms(tmp_path, monkeypatch):
    source = write_sample(tmp_path)
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    with source.open("rb") as handle:
        response = client.post("/api/import/ufdata", files={"file": ("sample.ufdata", handle, "application/json")})
    assert response.status_code == 200, response.text
    payload = response.json()
    imported_track = payload["tracks"][0]
    pitch_points = list(imported_track["automation"]["pitch_cents"])
    for clip in imported_track.get("vocal_clips") or []:
        pitch_points.extend((clip.get("automation") or {}).get("pitch_cents") or [])
    assert any(point["curve"] == "step" for point in pitch_points)
    roundtrip = client.put(f"/api/projects/{payload['id']}", json=payload)
    assert roundtrip.status_code == 200, roundtrip.text
    exported = client.get(f"/api/projects/{payload['id']}/export/ufdata")
    assert exported.status_code == 200, exported.text
    assert json.loads(exported.content)["project"]["tracks"][0]["notes"][0]["lyric"] == "Hel"
    merged = client.get(f"/api/projects/{payload['id']}/export/ufdata?include_lyrics=false&include_phonemes=false&merge_tracks=true")
    assert merged.status_code == 200, merged.text
    merged_payload = json.loads(merged.content)
    assert len(merged_payload["project"]["tracks"]) == 1
    assert merged_payload["project"]["tracks"][0]["notes"][0]["lyric"] == ""
    assert merged_payload["project"]["tracks"][0]["notes"][0]["phoneme"] is None
    bad = client.post("/api/import/ufdata", files={"file": ("sample.txt", b"x", "text/plain")})
    assert bad.status_code == 400

    env = dict(os.environ)
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    cli = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "import-ufdata", str(source), "--title", "CLI UF"], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_payload = json.loads(cli.stdout)
    assert cli_payload["title"] == "CLI UF"
    export_path = tmp_path / "cli-out.ufdata"
    cli = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "export", cli_payload["id"], "ufdata", str(export_path)], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    assert json.loads(export_path.read_text(encoding="utf-8"))["project"]["name"] == "CLI UF"
    bare_path = tmp_path / "cli-bare.ufdata"
    cli = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "export", cli_payload["id"], "ufdata", str(bare_path), "--ufdata-exclude-lyrics", "--ufdata-exclude-phonemes", "--ufdata-merge-tracks"], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    bare_payload = json.loads(bare_path.read_text(encoding="utf-8"))
    assert len(bare_payload["project"]["tracks"]) == 1
    assert bare_payload["project"]["tracks"][0]["notes"][0]["lyric"] == ""
    assert bare_payload["project"]["tracks"][0]["notes"][0]["phoneme"] is None

    monkeypatch.setattr(mcp_module, "DATA", tmp_path / "mcp-data")
    monkeypatch.setattr(mcp_module.store, "root", tmp_path / "mcp-data" / "projects")
    mcp_payload = json.loads(mcp_module.import_ufdata_project(str(source), "MCP UF"))
    assert mcp_payload["title"] == "MCP UF"
    mcp_out = tmp_path / "mcp-out.ufdata"
    export_result = json.loads(mcp_module.export_project(mcp_payload["id"], "ufdata", str(mcp_out), include_lyrics=False, include_phonemes=False, merge_tracks=True))
    assert export_result["bytes"] > 0 and mcp_out.exists()
    assert len(json.loads(mcp_out.read_text(encoding="utf-8"))["project"]["tracks"]) == 1
