import pytest
from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core import editing
from bdf_studio.core.demo_projects import (
    BAR,
    CLIP_TICKS,
    DEMO_LYRICS,
    NUM_CLIPS,
    STUDIO_DEMO_BGM_CAPTION,
    balance_studio_demo_mix,
    build_studio_demo_project,
)
from bdf_studio.core.models import AudioClip, Note, Project, Track, TrackType
from bdf_studio.core.mv_scene import MvScene, project_mv_scene
from bdf_studio.core.mv_timeline import build_lyric_lines
from bdf_studio.core.phonemes import phonemes_for_text
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.timing import validate_absolute_beat_anchor
from bdf_studio.core.vocal_rendering import build_vocal_clip_render_plan
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.engines.soulx import resolve_soulx_control_mode
from bdf_studio.exporters.midi_lrc import export_lrc


def test_studio_demo_project_is_valid_f_major_score_controlled_ballad():
    project = build_studio_demo_project("demo-check", reference_voice_path="/tmp/zh_prompt.mp3")
    editing.validate_project(project)
    app_module.validate_project_editing_invariants(project)

    vocal = project.tracks[0]
    assert vocal.name == "主唱人声"
    assert "SoulX" not in vocal.name
    assert project.metadata.get("key_signature") == {"root": 5, "scale": "major"}
    assert len(vocal.vocal_clips) == NUM_CLIPS
    assert [clip.start_ticks for clip in vocal.vocal_clips] == [
        BAR + CLIP_TICKS * index for index in range(NUM_CLIPS)
    ]
    assert all(clip.duration_ticks == CLIP_TICKS for clip in vocal.vocal_clips)
    assert vocal.unison_enabled is False
    assert vocal.room_distance == 0.0
    assert vocal.vocal_control_mode == "auto"

    specs = build_vocal_clip_render_plan(project, vocal)
    assert len(specs) == NUM_CLIPS
    assert all(resolve_soulx_control_mode(spec.track) == "score" for spec in specs)

    anchors = validate_absolute_beat_anchor(vocal.notes, project.ppq, project.bpm, project=project)
    assert len(anchors) == len(vocal.notes) == 105
    assert all(60 <= note.pitch <= 72 for note in vocal.notes)
    assert len(DEMO_LYRICS) == 96
    assert "-" not in DEMO_LYRICS
    for ch in DEMO_LYRICS:
        assert phonemes_for_text(ch, "zh")


def test_studio_demo_bgm_prompt_constrains_boundary_percussion():
    assert "soft rounded attacks" in STUDIO_DEMO_BGM_CAPTION
    assert "no hard downbeat" in STUDIO_DEMO_BGM_CAPTION
    assert "four-bar section boundaries" in STUDIO_DEMO_BGM_CAPTION


def test_update_track_validates_vocal_control_mode():
    project = Project(bpm=120)
    track = build_studio_demo_project().tracks[0]
    project.add_track(track)

    updated = editing.update_track(project, track.id, {"vocal_control_mode": "SCORE"})
    assert updated.vocal_control_mode == "score"
    updated = editing.update_track(project, track.id, {"vocal_control_mode": "melody"})
    assert updated.vocal_control_mode == "melody"
    with pytest.raises(ValueError, match="vocal_control_mode"):
        editing.update_track(project, track.id, {"vocal_control_mode": "robot"})


def test_studio_demo_endpoint_persists_project_and_assigns_default_studio_voice(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "store", ProjectStore(tmp_path / "projects"))
    monkeypatch.setattr(app_module, "voice_library", VoiceLibrary(tmp_path / "voices"))
    client = TestClient(app_module.app)

    response = client.post("/api/projects/studio-demo")
    assert response.status_code == 200, response.text
    payload = response.json()
    saved = Project.model_validate(payload)
    assert len(saved.tracks) == 1
    vocal = saved.tracks[0]
    assert len(vocal.vocal_clips) == NUM_CLIPS
    assert len(vocal.notes) == 105
    if app_module.voice_library.list():
        assert vocal.voice_id == "premade-studio-female-en"
        assert vocal.reference_voice_path


def test_balance_studio_demo_mix_lowers_bgm_and_carves_vocal_pocket():
    project = build_studio_demo_project("demo-bgm-balance", reference_voice_path="/tmp/zh_prompt.mp3")
    bgm = Track(
        name="Accompaniment",
        type=TrackType.AUDIO,
        created_by_job_id="job-bgm-1",
        clips=[AudioClip(path="/tmp/bgm.wav", start_ticks=0, duration_ticks=CLIP_TICKS)],
    )
    project.add_track(bgm)

    balance_studio_demo_mix(project, "job-bgm-1")
    editing.validate_project(project)
    app_module.validate_project_editing_invariants(project)

    assert bgm.volume == pytest.approx(0.56)
    assert bgm.mute is False
    assert len(bgm.effects) == 1
    assert bgm.effects[0].type == "eq3"
    assert bgm.effects[0].eq3 is not None
    assert bgm.effects[0].eq3.mid.frequency_hz == pytest.approx(2400.0)
    assert bgm.effects[0].eq3.mid.gain_db == pytest.approx(-2.0)


def test_studio_demo_project_stores_mv_scene_instead_of_karaoke_style():
    project = build_studio_demo_project("demo-mv")
    assert "karaoke_style" not in project.metadata
    stored = MvScene.model_validate(project.metadata["mv"])
    assert project_mv_scene(project) == stored


def test_mv_lines_and_lrc_fold_melisma_hyphens_into_prior_syllable(tmp_path):
    project = Project(title="Melisma Test", bpm=120.0)
    track = Track(name="Vocal")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="-"))
    track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="好"))
    # Orphan '-' after a rest gap and a legitimate hyphenated word:
    track.add_note(Note(start_ticks=2400, duration_ticks=480, pitch=65, lyric="-"))
    track.add_note(Note(start_ticks=2880, duration_ticks=480, pitch=67, lyric="self-made"))
    project.add_track(track)

    lines = build_lyric_lines(project)
    words = [word for line in lines for word in line["words"]]
    assert [word["text"] for word in words] == ["你", "好", "self-made"]
    # The melisma note extends 你 to 1.0 s; the line ends with 好 at 1.5 s.
    assert words[0]["start"] == pytest.approx(0.0)
    assert words[0]["end"] == pytest.approx(1.0)
    assert lines[0]["text"] == "你好"
    assert lines[0]["end"] == pytest.approx(1.5)
    assert any(line["text"].endswith("self-made") for line in lines)

    demo = build_studio_demo_project("demo-lines")
    demo_lines = build_lyric_lines(demo)
    assert len(demo_lines) == 12
    assert all("-" not in line["text"] for line in demo_lines)
    assert all(line["role"] == "lead" for line in demo_lines)
    assert any("窗台" in line["text"] for line in demo_lines)
    assert any("银河" in line["text"] for line in demo_lines)

    lrc = export_lrc(demo, tmp_path / "demo.lrc").read_text(encoding="utf-8")
    assert not any(line.endswith("]-") for line in lrc.splitlines())
    assert "晚" in lrc and "河" in lrc


def test_studio_demo_frontend_wiring_and_release_version_contract():
    import json
    from pathlib import Path

    import tomllib

    import bdf_studio

    root = Path(__file__).resolve().parents[1]
    api_ts = (root / "frontend/src/api.ts").read_text(encoding="utf-8")
    transport_tsx = (root / "frontend/src/components/TransportBar.tsx").read_text(encoding="utf-8")
    shell_zh = (root / "frontend/src/i18n/zhCN/shell.ts").read_text(encoding="utf-8")

    assert "createStudioDemo" in api_ts
    assert "/api/projects/studio-demo" in api_ts
    assert 'data-testid="open-studio-demo-button"' in transport_tsx
    assert "Open Studio Demo" in transport_tsx
    assert "'Open Studio Demo': '打开示例工程'" in shell_zh

    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    package_json = json.loads((root / "frontend/package.json").read_text(encoding="utf-8"))
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert pyproject["project"]["version"] == "0.5.0"
    assert bdf_studio.__version__ == "0.5.0"
    assert package_json["version"] == "0.5.0"
    assert app_module.app.version == "0.5.0"
    assert "## [0.5.0]" in changelog
