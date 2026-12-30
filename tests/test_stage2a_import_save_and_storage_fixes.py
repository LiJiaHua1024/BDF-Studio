"""Stage 2A regression tests: third-party import->PUT invariant parity & sanitized 507 storage errors."""
from __future__ import annotations

import errno
import io
import json
import zipfile
from pathlib import Path
from unittest import mock

import mido
import pytest
import yaml
from fastapi.testclient import TestClient

from bdf_studio.core.models import Note, Phoneme, Project, Track, TrackType
from bdf_studio.core.phonemes import PhonemeError, english_tokens, phonemes_for_text
from bdf_studio.engines.soulx import _english_words
from tests.browser_utils import loopback_auth_headers


def _make_isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    projects_dir = data_dir / "projects"
    uploads_dir = data_dir / "uploads"
    exports_dir = data_dir / "exports"
    renders_dir = data_dir / "renders"
    for d in (projects_dir, uploads_dir, exports_dir, renders_dir):
        d.mkdir(parents=True, exist_ok=True)

    import bdf_studio.server.app as app_mod

    isolated_store = type(app_mod.store)(projects_dir)
    monkeypatch.setattr(app_mod, "DATA", data_dir)
    monkeypatch.setattr(app_mod, "UPLOADS", uploads_dir)
    monkeypatch.setattr(app_mod, "EXPORTS", exports_dir)
    monkeypatch.setattr(app_mod, "RENDERS", renders_dir)
    monkeypatch.setattr(app_mod, "store", isolated_store)
    return app_mod, TestClient(app_mod.app, raise_server_exceptions=False), loopback_auth_headers()


def test_ustx_positive_and_romaji_phoneme_overrides_rebase_to_beat_anchor_and_put_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _app_mod, client, headers = _make_isolated_client(tmp_path, monkeypatch)

    zh_ustx = {
        "ustx_version": "0.10",
        "name": "Synthetic ZH Positive Offsets",
        "tempos": [{"position": 0, "bpm": 120.0}],
        "time_signatures": [{"bar_position": 0, "beat_per_bar": 4, "beat_unit": 4}],
        "tracks": [
            {
                "track_name": "main",
                "track_color": "Blue",
                "singer": "DemoV1",
                "phonemizer": "OpenUtau.Core.DiffSinger.DiffSingerChinesePhonemizer",
                "mute": False,
                "solo": False,
                "volume": 0.0,
                "pan": 0.0,
            }
        ],
        "voice_parts": [
            {
                "track_no": 0,
                "position": 0,
                "name": "main",
                "notes": [
                    {
                        "position": 0,
                        "duration": 270,
                        "tone": 60,
                        "lyric": "否",
                        "phoneme_overrides": [{"index": 0, "offset": 54}],
                    },
                    {
                        "position": 480,
                        "duration": 180,
                        "tone": 62,
                        "lyric": "的",
                        "phoneme_overrides": [
                            {"index": 1, "phoneme": "zh/i"},
                            {"index": 0, "offset": 26},
                        ],
                    },
                    {
                        "position": 960,
                        "duration": 240,
                        "tone": 64,
                        "lyric": "晨",
                        "phoneme_overrides": [{"index": 0, "phoneme": "t", "offset": 15}],
                    },
                ],
                "curves": [],
            }
        ],
        "wave_parts": [],
    }
    zh_bytes = yaml.safe_dump(zh_ustx, allow_unicode=True, sort_keys=False).encode("utf-8")
    resp = client.post("/api/import/ustx", files={"file": ("zh_pos.ustx", zh_bytes)}, headers=headers)
    assert resp.status_code == 200, resp.text
    project = resp.json()
    assert project["tracks"][0]["language"] == "zh"
    for note in project["tracks"][0]["notes"]:
        first_vowel = next(p for p in note["phonemes"] if p["is_vowel"])
        assert abs(first_vowel["start_ms"]) <= 0.01
    project["title"] = "Synthetic ZH Positive Offsets (edited)"
    put_resp = client.put(f"/api/projects/{project['id']}", json=project, headers=headers)
    assert put_resp.status_code == 200, put_resp.text

    jp_ustx = {
        "ustx_version": "0.10",
        "name": "Synthetic JP Romaji",
        "tempos": [{"position": 0, "bpm": 170.0}],
        "time_signatures": [{"bar_position": 0, "beat_per_bar": 4, "beat_unit": 4}],
        "tracks": [
            {
                "track_name": "main",
                "track_color": "Blue",
                "singer": "JP_DS",
                "phonemizer": "OpenUtau.Core.DiffSinger.DiffSingerJapanesePhonemizer",
                "mute": False,
                "solo": False,
                "volume": 0.0,
                "pan": 0.0,
            }
        ],
        "voice_parts": [
            {
                "track_no": 0,
                "position": 0,
                "name": "main",
                "notes": [
                    {"position": 0, "duration": 240, "tone": 60, "lyric": "sho", "phoneme_overrides": [{"index": 0, "offset": 77}]},
                    {"position": 240, "duration": 60, "tone": 62, "lyric": "pu", "phoneme_overrides": [{"index": 0, "offset": 55}]},
                    {"position": 480, "duration": 240, "tone": 64, "lyric": "te", "phoneme_overrides": [{"index": 0, "phoneme": "ja/d"}]},
                    {"position": 720, "duration": 240, "tone": 65, "lyric": "ha", "phoneme_overrides": [{"index": 0, "offset": -47}]},
                ],
                "curves": [],
            }
        ],
        "wave_parts": [],
    }
    jp_bytes = yaml.safe_dump(jp_ustx, allow_unicode=True, sort_keys=False).encode("utf-8")
    resp_jp = client.post("/api/import/ustx", files={"file": ("jp_romaji.ustx", jp_bytes)}, headers=headers)
    assert resp_jp.status_code == 200, resp_jp.text
    jp_proj = resp_jp.json()
    assert jp_proj["tracks"][0]["language"] == "ja"
    jp_proj["title"] = "Synthetic JP Romaji (edited)"
    put_jp = client.put(f"/api/projects/{jp_proj['id']}", json=jp_proj, headers=headers)
    assert put_jp.status_code == 200, put_jp.text


def test_svp_multilingual_database_default_does_not_override_chinese_or_latin_lyrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _app_mod, client, headers = _make_isolated_client(tmp_path, monkeypatch)

    svp_payload = {
        "version": 153,
        "time": {
            "meter": [{"index": 0, "numerator": 4, "denominator": 4}],
            "tempo": [{"position": 0, "bpm": 106.0}],
        },
        "library": [
            {
                "uuid": "grp-zh-1",
                "name": "Chorus",
                "parameters": {},
                "notes": [
                    {"onset": 0, "duration": 705600000, "lyrics": "走", "pitch": 60, "attributes": {}},
                    {"onset": 705600000, "duration": 705600000, "lyrics": "四", "pitch": 62, "attributes": {}},
                    {"onset": 1411200000, "duration": 705600000, "lyrics": "-", "pitch": 64, "attributes": {}},
                    {"onset": 2116800000, "duration": 705600000, "lyrics": "长", "pitch": 65, "attributes": {}},
                ],
            }
        ],
        "tracks": [
            {
                "name": "Lead",
                "mainGroup": {"uuid": "main-empty", "name": "main", "notes": [], "parameters": {}},
                "mainRef": {
                    "groupID": "main-empty",
                    "database": {
                        "name": "AVER AI 2",
                        "language": "japanese",
                        "phoneset": "romaji",
                        "languageOverride": "",
                        "phonesetOverride": "",
                    },
                },
                "groups": [{"groupID": "grp-zh-1", "blickOffset": 0, "pitchOffset": 0}],
            },
            {
                "name": "Explicit JA Kanji Override",
                "mainGroup": {
                    "uuid": "grp-ja-ov",
                    "name": "ja",
                    "notes": [{"onset": 0, "duration": 705600000, "lyrics": "桜", "pitch": 60, "attributes": {}}],
                    "parameters": {},
                },
                "mainRef": {
                    "groupID": "grp-ja-ov",
                    "database": {"name": "AVER AI 2", "language": "mandarin", "languageOverride": "japanese"},
                },
                "groups": [],
            },
        ],
    }
    raw_bytes = json.dumps(svp_payload, ensure_ascii=False).encode("utf-8")
    resp = client.post("/api/import/svp", files={"file": ("zousifang_synth.svp", raw_bytes)}, headers=headers)
    assert resp.status_code == 200, resp.text
    project = resp.json()
    assert project["tracks"][0]["language"] == "zh"
    assert project["tracks"][1]["language"] == "ja"
    project["title"] = "Edited SVP Title"
    put_resp = client.put(f"/api/projects/{project['id']}", json=project, headers=headers)
    assert put_resp.status_code == 200, put_resp.text


def test_mxl_german_latin_extended_and_curly_apostrophes_import_and_save_while_rejecting_illegal_chars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _app_mod, client, headers = _make_isolated_client(tmp_path, monkeypatch)

    score_xml = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="P1"><part-name>Singstimme</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>1</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
      </attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration><lyric number="1"><text>Hü</text></lyric></note>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>1</duration><lyric number="1"><text>sitz’</text></lyric></note>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>1</duration><lyric number="1"><text>spä</text></lyric></note>
      <note><pitch><step>F</step><octave>4</octave></pitch><duration>1</duration><lyric number="1"><text>blüht,</text></lyric></note>
    </measure>
  </part>
</score-partwise>
"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="UTF-8"?><container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>',
        )
        zf.writestr("score.xml", score_xml.encode("utf-8"))

    resp = client.post("/api/import/musicxml", files={"file": ("lied.mxl", buf.getvalue())}, headers=headers)
    assert resp.status_code == 200, resp.text
    project = resp.json()
    assert project["tracks"][0]["language"] == "en"
    project["title"] = "Lied (edited)"
    put_resp = client.put(f"/api/projects/{project['id']}", json=project, headers=headers)
    assert put_resp.status_code == 200, put_resp.text

    # Downstream tokenizers (core & SoulX) deterministically accept vetted Latin diacritics
    for word in ("Hü", "sitz’", "spä", "Frühlings", "größe", "café", "'Cause", "movin'"):
        toks = english_tokens(word)
        assert any(t.is_vowel for t in toks)
        assert phonemes_for_text(f"你 {word}", "mixed")
    minimal_soulx_phoneset = {
        f"en_{p}"
        for p in (
            "AA0", "AA1", "AE0", "AE1", "AH0", "AH1", "AO0", "AO1", "AW0", "AW1",
            "AY0", "AY1", "EH0", "EH1", "ER0", "ER1", "EY0", "EY1", "IH0", "IH1",
            "IY0", "IY1", "OW0", "OW1", "OY0", "OY1", "UH0", "UH1", "UW0", "UW1",
            "B", "CH", "D", "DH", "F", "G", "HH", "JH", "K", "L", "M", "N", "NG",
            "P", "R", "S", "SH", "T", "TH", "V", "W", "Y", "Z", "ZH",
        )
    }
    assert _english_words("Hü sitz’ spä blüht", minimal_soulx_phoneset)

    # Illegal characters, control chars, quotes, and slashes remain strictly rejected
    for bad in ("bad\\slash", "bad/slash", "<tag>", '"quoted"', "ctrl\x07char", "emoji🎤"):
        with pytest.raises(PhonemeError, match="unsupported character"):
            english_tokens(bad)


def test_kar_midi_strips_line_control_prefixes_and_saves_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _app_mod, client, headers = _make_isolated_client(tmp_path, monkeypatch)

    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("track_name", name="Melody", time=0))
    kar_events = [
        ("\\It's ", 60, 120),
        ("\r\n", 62, 120),
        ("/'Cause ", 64, 120),
        ("thr", 65, 60),
        ("il", 67, 120),
        ("in' ", 65, 120),
        ("ry ", 64, 120),
        ("ny \r\n", 62, 120),
    ]
    for lyric, pitch, dur in kar_events:
        track.append(mido.MetaMessage("lyrics", text=lyric, time=0))
        track.append(mido.Message("note_on", channel=0, note=pitch, velocity=90, time=0))
        track.append(mido.Message("note_off", channel=0, note=pitch, velocity=0, time=dur))
    midi_path = tmp_path / "karaoke.mid"
    mid.save(str(midi_path))

    resp = client.post("/api/import/midi", files={"file": ("karaoke.mid", midi_path.read_bytes())}, headers=headers)
    assert resp.status_code == 200, resp.text
    project = resp.json()
    imported_lyrics = [n["lyric"] for n in project["tracks"][0]["notes"]]
    assert imported_lyrics == ["It's ", "", "'Cause ", "thr", "il", "in' ", "ry ", "ny "]
    project["title"] = "Karaoke Edited"
    put_resp = client.put(f"/api/projects/{project['id']}", json=project, headers=headers)
    assert put_resp.status_code == 200, put_resp.text


def test_sync_project_import_rejects_invariant_violating_loader_before_disk_persist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app_mod, client, headers = _make_isolated_client(tmp_path, monkeypatch)

    def _broken_svp_loader(_path: Path, title: str | None = None) -> Project:
        bad_project = Project(title=title or "Broken", ppq=480)
        bad_project.add_track(
            Track(
                name="Broken Track",
                type=TrackType.VOCAL,
                language="en",
                notes=[
                    Note(
                        start_ticks=0,
                        duration_ticks=480,
                        pitch=60,
                        lyric="hello",
                        phonemes=[Phoneme(symbol="ɑ", start_ms=120.0, duration_ms=100.0, is_vowel=True, locked=True)],
                    )
                ],
            )
        )
        return bad_project

    monkeypatch.setattr(app_mod, "import_svp", _broken_svp_loader)
    before_files = list(app_mod.store.root.glob("*.bdfproj"))
    resp = client.post("/api/import/svp", files={"file": ("broken.svp", b"{}")}, headers=headers)
    assert resp.status_code == 422
    assert "first vowel must start at 0ms" in resp.json()["detail"]
    assert list(app_mod.store.root.glob("*.bdfproj")) == before_files


def test_rdep08_enospc_and_readonly_return_sanitized_507_without_corrupting_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app_mod, client, headers = _make_isolated_client(tmp_path, monkeypatch)

    created = client.post("/api/projects", json={"title": "Storage Guard"}, headers=headers)
    assert created.status_code == 200
    pid = created.json()["id"]
    proj_path = app_mod.store.path_for(pid)
    orig_bytes = proj_path.read_bytes()

    edited = created.json()
    edited["title"] = "Modified Under Disk Fault"
    secret_path = str(proj_path)

    with mock.patch("os.fsync", side_effect=OSError(errno.ENOSPC, "No space left on device", secret_path)):
        r_enospc = client.put(f"/api/projects/{pid}", json=edited, headers=headers)
    assert r_enospc.status_code == 507
    assert "disk space" in r_enospc.json()["detail"].lower()
    assert secret_path not in r_enospc.text
    assert "Traceback" not in r_enospc.text
    assert proj_path.read_bytes() == orig_bytes
    assert not [p for p in proj_path.parent.iterdir() if ".tmp" in p.name]

    real_replace = app_mod.os.replace

    def _readonly_replace(src, dst):
        if str(dst).endswith(".bdfproj"):
            raise PermissionError(errno.EACCES, "Permission denied", secret_path)
        return real_replace(src, dst)

    real_rename = app_mod.os.rename

    def _readonly_rename(src, dst):
        if str(dst).endswith(".bdfproj") or str(src).endswith(".bdfproj"):
            raise PermissionError(errno.EROFS, "Read-only file system", secret_path)
        return real_rename(src, dst)

    with mock.patch("os.replace", side_effect=_readonly_replace), mock.patch("os.rename", side_effect=_readonly_rename):
        r_ro = client.put(f"/api/projects/{pid}", json=edited, headers=headers)
    assert r_ro.status_code == 507
    assert "read-only" in r_ro.json()["detail"].lower() or "permission" in r_ro.json()["detail"].lower()
    assert secret_path not in r_ro.text
    assert "Traceback" not in r_ro.text
    assert proj_path.read_bytes() == orig_bytes
    assert not [p for p in proj_path.parent.iterdir() if ".tmp" in p.name]

    # Upload & export also return sanitized 507 on ENOSPC / EACCES
    with mock.patch.object(
        Path,
        "open",
        side_effect=OSError(errno.ENOSPC, "No space left on device", str(app_mod.UPLOADS / "secret.wav")),
    ):
        r_up = client.post("/api/upload", files={"file": ("take.wav", b"RIFF0000WAVE")}, headers=headers)
    assert r_up.status_code == 507
    assert "secret.wav" not in r_up.text

    with mock.patch("os.fsync", side_effect=PermissionError(errno.EROFS, "Read-only file system", str(app_mod.EXPORTS))):
        r_exp = client.get(f"/api/projects/{pid}/export/ustx", headers=headers)
    assert r_exp.status_code == 507
    assert str(app_mod.EXPORTS) not in r_exp.text
