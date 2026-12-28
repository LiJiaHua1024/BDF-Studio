"""Lyric line segmentation, beat grid and audio analysis for the MV timeline."""
import base64

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from bdf_studio.core.editing import set_signature_map
from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.mv_timeline import (
    ENERGY_RATE,
    SPECTRUM_BANDS,
    SPECTRUM_RATE,
    analyze_audio,
    build_beats,
    build_lyric_lines,
    build_mv_timeline,
    build_sections,
    extract_palette,
)

# 120 BPM at 480 PPQ: 960 ticks per second, a beat is 0.5 s, line-break rest is 0.3 s.
BEAT = 480


def vocal_project(*tracks_notes, bpm=120.0):
    """Build a project from per-track lists of (start_ticks, duration_ticks, lyric)."""
    project = Project(title="MV Timeline", bpm=bpm)
    for index, notes in enumerate(tracks_notes):
        track = Track(name=f"Vocal {index + 1}", type=TrackType.VOCAL)
        for start, duration, lyric in notes:
            track.add_note(Note(start_ticks=start, duration_ticks=duration, pitch=60 + index, lyric=lyric))
        project.add_track(track)
    return project


def sequential(lyrics, step=BEAT, start=0):
    return [(start + i * step, step, lyric) for i, lyric in enumerate(lyrics)]


def texts(lines):
    return [line["text"] for line in lines]


def test_melisma_extends_previous_word_and_orphan_melisma_is_dropped():
    project = vocal_project([
        (0, BEAT, "你"), (BEAT, BEAT, "-"), (2 * BEAT, BEAT, "好"),
        (6 * BEAT, BEAT, "-"),  # orphan after a rest: nothing to extend
    ])
    lines = build_lyric_lines(project)
    assert texts(lines) == ["你好"]
    first, second = lines[0]["words"]
    assert (first["text"], first["start"], first["end"]) == ("你", 0.0, 1.0)
    assert (second["text"], second["start"], second["end"]) == ("好", 1.0, 1.5)
    assert lines[0]["start"] == 0.0 and lines[0]["end"] == 1.5


@pytest.mark.parametrize("rest", ["AP", "SP", "br", "ap", "Sp", "R", "_", ""])
def test_rest_tokens_are_skipped(rest):
    short = BEAT // 2  # 0.25 s rest stays below the 0.3 s line-break gap
    project = vocal_project([(0, short, "你"), (short, short, rest), (2 * short, short, "好")])
    lines = build_lyric_lines(project)
    assert texts(lines) == ["你好"]
    assert [w["text"] for w in lines[0]["words"]] == ["你", "好"]


def test_long_rest_splits_lines():
    project = vocal_project(sequential("天空") + sequential("海洋", start=4 * BEAT))
    lines = build_lyric_lines(project)
    assert texts(lines) == ["天空", "海洋"]
    assert lines[1]["start"] == pytest.approx(2.0)
    assert [line["index"] for line in lines] == [0, 1]


def test_line_end_punctuation_splits_without_a_rest():
    project = vocal_project(sequential(["你", "好，", "再", "见"]))
    assert texts(build_lyric_lines(project)) == ["你好，", "再见"]


def test_single_character_line_folds_into_previous_neighbour():
    # 天空 | 0.5 s rest | 啊 | 2 s rest | 大海
    notes = sequential("天空") + [(3 * BEAT, BEAT, "啊")] + sequential("大海", start=8 * BEAT)
    assert texts(build_lyric_lines(vocal_project(notes))) == ["天空啊", "大海"]


def test_leading_single_character_line_folds_into_next_neighbour():
    # 我 | 0.5 s rest | 爱你
    notes = [(0, BEAT, "我")] + sequential("爱你", start=2 * BEAT)
    assert texts(build_lyric_lines(vocal_project(notes))) == ["我爱你"]


def test_isolated_single_character_line_is_not_folded():
    notes = sequential("天空") + [(6 * BEAT, BEAT, "啊")]  # 2 s rest is too long to fold
    assert texts(build_lyric_lines(vocal_project(notes))) == ["天空", "啊"]


def test_long_unpunctuated_cjk_line_is_split_into_readable_lines():
    lyrics = (
        "夜色沿着窗台慢慢落下来城市霓虹映亮远方云层微风吹过街角树影轻轻晃动"
        "我们在安静旋律里听见星河缓缓流淌把所有未说完的心事都唱进今夜温柔的光里轻轻唱"
    )
    project = vocal_project(sequential(lyrics, step=120))
    lines = build_lyric_lines(project)
    assert len(lines) >= 5
    assert "".join(texts(lines)) == lyrics
    assert all(len(line["text"]) <= 17 for line in lines)
    assert all(line["end"] - line["start"] <= 7.5 for line in lines)


def test_latin_words_get_spaces_and_hyphenated_syllables_glue():
    project = vocal_project(sequential(["hello", "world", "beau-", "ti-", "ful", "你", "love"]))
    lines = build_lyric_lines(project)
    assert texts(lines) == ["hello worldbeautiful你love"] or texts(lines) == ["hello world beautiful你love"]
    words = {w["text"]: w for w in lines[0]["words"]}
    assert words["hello"]["space"] is False
    assert words["world"]["space"] is True
    assert words["ti"]["space"] is False and words["ful"]["space"] is False
    assert words["love"]["space"] is False  # previous word is CJK


def test_latin_phrase_text_uses_spaces():
    lines = build_lyric_lines(vocal_project(sequential(["I", "can't", "stop"])))
    assert texts(lines) == ["I can't stop"]
    assert [w["space"] for w in lines[0]["words"]] == [False, True, True]


def test_overlapping_second_track_is_harmony_and_non_overlapping_one_is_lead():
    lead = sequential("我们一起唱")  # 0 - 2.5 s
    harmony = sequential("啊啊", start=BEAT)  # overlaps the lead line
    late_singer = sequential("你来唱", start=12 * BEAT)  # 6 s, no lead line overlaps
    project = vocal_project(lead, harmony + late_singer)
    lines = build_lyric_lines(project)
    roles = {line["text"]: line["role"] for line in lines}
    assert roles == {"我们一起唱": "lead", "啊啊": "harmony", "你来唱": "lead"}
    lead_track, harmony_track = project.tracks
    tracks = {line["text"]: line["track"] for line in lines}
    assert tracks["我们一起唱"] == lead_track.id
    assert tracks["啊啊"] == tracks["你来唱"] == harmony_track.id
    # Sorted by start with the lead first, then indexed.
    assert [line["index"] for line in lines] == list(range(len(lines)))
    assert [line["start"] for line in lines] == sorted(line["start"] for line in lines)


def test_muted_tracks_are_ignored_and_solo_wins():
    project = vocal_project(sequential("主唱"), sequential("和声", start=8 * BEAT))
    project.tracks[1].mute = True
    assert texts(build_lyric_lines(project)) == ["主唱"]
    project.tracks[1].mute = False
    project.tracks[1].solo = True
    assert texts(build_lyric_lines(project)) == ["和声"]


def test_project_without_lyrics_has_no_lines():
    assert build_lyric_lines(Project(title="Empty")) == []
    assert build_lyric_lines(vocal_project([(0, BEAT, "AP"), (BEAT, BEAT, "-")])) == []


def test_beats_and_bars_for_four_four():
    project = Project(title="4/4", bpm=120.0)
    beats, bars = build_beats(project, 4.0)
    assert bars == [0.0, 2.0, 4.0]
    assert len(beats) == 12
    assert beats == pytest.approx([i * 0.5 for i in range(12)])


def test_beats_and_bars_for_three_four():
    project = Project(title="3/4", bpm=120.0)
    set_signature_map(project, {"numerator": 3, "denominator": 4}, [])
    beats, bars = build_beats(project, 3.0)
    assert bars == pytest.approx([0.0, 1.5, 3.0])
    assert len(beats) == 9
    assert beats == pytest.approx([i * 0.5 for i in range(9)])


def write_test_wav(path, seconds=1.5, sr=22050):
    """Silence for the first half, then a two-tone chord with a little noise."""
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    signal = np.zeros_like(t)
    loud = t >= seconds / 2
    rng = np.random.default_rng(1)
    signal[loud] = 0.4 * np.sin(2 * np.pi * 110 * t[loud]) + 0.2 * np.sin(2 * np.pi * 3000 * t[loud])
    signal[loud] += 0.02 * rng.standard_normal(int(loud.sum())).astype(np.float32)
    sf.write(str(path), np.column_stack([signal, signal]), sr, subtype="PCM_16")
    return path


def test_analyze_audio_shapes_ranges_and_spectrum(tmp_path):
    seconds = 1.5
    analysis = analyze_audio(write_test_wav(tmp_path / "tone.wav", seconds))
    assert analysis["duration"] == pytest.approx(seconds)

    energy = analysis["energy"]
    assert energy["rate"] == ENERGY_RATE
    frames = int(np.ceil(seconds * ENERGY_RATE))
    for key in ("rms", "low", "mid", "high", "onset"):
        values = np.asarray(energy[key])
        assert len(values) == frames, key
        assert values.min() >= 0.0 and values.max() <= 1.0, key
    rms = np.asarray(energy["rms"])
    assert rms[frames // 2 + 3:].mean() > rms[: frames // 2 - 3].mean() + 0.5

    spectrum = analysis["spectrum"]
    assert (spectrum["rate"], spectrum["bands"]) == (SPECTRUM_RATE, SPECTRUM_BANDS)
    raw = base64.b64decode(spectrum["data"])
    spec_frames = int(np.ceil(seconds * SPECTRUM_RATE))
    assert len(raw) == spec_frames * SPECTRUM_BANDS
    grid = np.frombuffer(raw, dtype=np.uint8).reshape(spec_frames, SPECTRUM_BANDS)
    assert grid[-5:].mean() > grid[:5].mean()


def test_build_mv_timeline_uses_audio_duration_and_covers_it_with_sections(tmp_path):
    wav = write_test_wav(tmp_path / "master.wav", seconds=6.0)
    project = vocal_project(sequential("天空") + sequential("海洋", start=4 * BEAT))
    timeline = build_mv_timeline(project, master_wav=wav, title="Custom", artist="Singer")
    assert timeline["duration"] == pytest.approx(6.0)
    assert (timeline["title"], timeline["artist"]) == ("Custom", "Singer")
    assert timeline["bpm"] == pytest.approx(120.0)
    assert texts(timeline["lines"]) == ["天空", "海洋"]
    assert timeline["bars"][:3] == [0.0, 2.0, 4.0]
    assert timeline["energy"] is not None and timeline["spectrum"] is not None
    sections = timeline["sections"]
    assert sections[0]["start"] == 0.0
    assert sections[-1]["end"] == pytest.approx(6.0)
    for left, right in zip(sections, sections[1:], strict=False):
        assert left["end"] == right["start"]
    assert timeline["palette"] == []


def test_extract_palette_keeps_a_small_accent_colour(tmp_path):
    # A flat cream sleeve with a red block and a smaller teal one: the teal must not be
    # averaged away, the two-tone looks are built from it.
    cover = tmp_path / "cover.png"
    image = Image.new("RGB", (200, 200), (249, 246, 236))
    image.paste((228, 78, 53), (0, 100, 100, 200))
    image.paste((24, 73, 78), (140, 20, 180, 60))
    image.save(cover)

    palette = extract_palette(cover)

    def near(target):
        return any(sum(abs(int(c[i:i + 2], 16) - t) for i, t in zip((1, 3, 5), target, strict=True)) < 40 for c in palette)

    assert near((228, 78, 53)) and near((24, 73, 78))


def test_build_mv_timeline_without_audio_falls_back_to_project_length():
    project = vocal_project(sequential("天空"))
    timeline = build_mv_timeline(project)
    assert timeline["title"] == project.title
    assert timeline["energy"] is None and timeline["spectrum"] is None
    assert timeline["duration"] >= timeline["lines"][-1]["end"]


def test_build_sections_handles_short_songs():
    assert build_sections([], 1.0, None, []) == [{"start": 0.0, "end": 1.0, "level": 0.5, "kind": "verse"}]
    assert build_sections([0.0], 1.0, None, []) == [{"start": 0.0, "end": 1.0, "level": 0.5, "kind": "intro"}]


def test_rest_mv_timeline_endpoint_returns_scene_timeline_and_assets(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    project = vocal_project(sequential("天空"))
    project.metadata["mv"] = {"archetype": "cinema", "aspect": "1:1"}
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    response = TestClient(app_module.app).get(f"/api/projects/{project.id}/mv/timeline")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) >= {"scene", "timeline", "assets"}
    assert payload["scene"]["archetype"] == "cinema"
    assert texts(payload["timeline"]["lines"]) == ["天空"]
    assert payload["assets"]["cover"] is None
