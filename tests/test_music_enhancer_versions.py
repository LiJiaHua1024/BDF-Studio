import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
import bdf_studio.server.render_service as render_service_module
from bdf_studio.core.enhance_replace import (
    validate_replacement_snapshot,
)
from bdf_studio.core.keydetect import chromatogram, estimate_key_from_chroma, valid_user_keyscale
from bdf_studio.core.models import (
    AudioClip,
    ChordClip,
    ChordEvent,
    MidiClip,
    MidiNote,
    Note,
    RenderJobStatus,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.fixture import FixtureMusicEngine
from bdf_studio.server.render_service import RenderService

SR = 48000


def note_hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def synth_progression(chords: list[tuple[int, ...]], chord_seconds: float = 1.0, sample_rate: int = SR) -> np.ndarray:
    """Synthesize a harmonically rich chord progression in a known key."""
    parts = []
    for chord in chords:
        t = np.arange(int(chord_seconds * sample_rate)) / sample_rate
        out = np.zeros_like(t)
        for midi in chord:
            for harmonic, amplitude in ((1, 1.0), (2, 0.3), (3, 0.12)):
                out += amplitude * np.sin(2 * np.pi * note_hz(midi) * harmonic * t)
        parts.append(out / max(1, len(chord)))
    return (np.concatenate(parts) * 0.2).astype(np.float32)


def write_wav(path: Path, samples: np.ndarray, sample_rate: int = SR) -> None:
    sf.write(str(path), np.asarray(samples, dtype=np.float32), sample_rate)


def c_major_progression() -> np.ndarray:
    # I-IV-V-I in C major with bass roots, looped twice for an 8-second fixture.
    return synth_progression([(48, 60, 64, 67), (53, 65, 69, 72), (55, 67, 71, 74), (48, 60, 64, 67)] * 2)


def make_project(store: ProjectStore, tmp_path: Path, seconds: float = 8.0) -> tuple:
    project = store.create("enhancer-test")
    source = tmp_path / f"{project.id}-source.wav"
    t = np.arange(int(seconds * SR)) / SR
    write_wav(source, 0.2 * np.sin(2 * np.pi * 220 * t))
    audio = project.add_track(Track(name="Bed", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(seconds))
    audio.clips.append(clip)
    store.save(project)
    return project, audio, clip


class RecordingCoverEngine(FixtureMusicEngine):
    def __init__(self):
        self.cover_calls = []

    def cover_generate(self, source_audio: Path, output_path: Path, caption: str, cover_strength: float, lyrics: str = "", cover_noise_strength: float = 0.0, bpm: int | None = None, keyscale: str = "", cancellation=None, progress=None) -> Path:
        self.cover_calls.append({"bpm": bpm, "keyscale": keyscale, "noise_strength": cover_noise_strength, "strength": cover_strength, "caption": caption})
        return super().cover_generate(source_audio, output_path, caption, cover_strength, lyrics, cover_noise_strength, bpm=bpm, keyscale=keyscale, cancellation=cancellation, progress=progress)


def make_keyed_project(store: ProjectStore, tmp_path: Path) -> tuple:
    """Project whose selection mixture is a clear C-major progression."""
    project = store.create("keyed-enhancer")
    source = tmp_path / f"{project.id}-prog.wav"
    write_wav(source, c_major_progression())
    audio = project.add_track(Track(name="Prog", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(8.0))
    audio.clips.append(clip)
    store.save(project)
    return project, audio, clip


def test_chroma_key_detection_known_keys_and_rejections():
    # C major / G major / A minor progressions resolve to their true keys.
    c_est = estimate_key_from_chroma(chromatogram(c_major_progression(), SR))
    assert c_est.keyscale == "C major"
    assert c_est.confidence >= 0.6
    g = synth_progression([(43, 55, 59, 62), (48, 60, 64, 67), (50, 62, 66, 69), (43, 55, 59, 62)])
    assert estimate_key_from_chroma(chromatogram(g, SR)).keyscale == "G major"
    amin = synth_progression([(45, 57, 60, 64), (53, 65, 69, 72), (52, 64, 68, 71), (45, 57, 60, 64)])
    assert estimate_key_from_chroma(chromatogram(amin, SR)).keyscale == "A minor"
    # Noise and dense chromatic content honestly yield no key.
    rng = np.random.RandomState(0)
    noise = rng.randn(SR * 4).astype(np.float32) * 0.2
    assert estimate_key_from_chroma(chromatogram(noise, SR)).keyscale == ""
    dense_t = np.arange(int(4.0 * SR)) / SR
    dense = sum(0.05 * np.sin(2 * np.pi * note_hz(48 + i) * dense_t) for i in range(12))
    assert estimate_key_from_chroma(chromatogram(dense.astype(np.float32), SR)).keyscale == ""


def test_key_override_normalization_and_validation():
    assert valid_user_keyscale("") == ""
    assert valid_user_keyscale("c  MAJOR ") == "C major"
    assert valid_user_keyscale("f# minor") == "F# minor"
    assert valid_user_keyscale("B♭ major") == "Bb major"
    with pytest.raises(ValueError, match="major or minor"):
        valid_user_keyscale("C dorian")
    with pytest.raises(ValueError, match="A–G"):
        valid_user_keyscale("H major")
    with pytest.raises(ValueError, match="look like"):
        valid_user_keyscale("Cmajor")


def test_enhancement_injects_project_bpm_and_detected_key_without_mutation(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_keyed_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingCoverEngine()
    service.music_engine = recorder

    job = service.create_music_enhancement_job(project.id, 3.5, 5.5, "polished pop production", consistency=0.6)
    assert job.enhance_bpm == 120
    assert job.enhance_key == "C major"
    assert job.enhance_key_source == "detected"
    assert job.enhance_key_confidence >= 0.5
    assert job.enhance_source_snapshot["audio_clip_ids"]

    before = store.get(project.id)
    before_tracks = len(before.tracks)
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    assert result.status == RenderJobStatus.COMPLETED
    assert "uncommitted enhancement" in result.message
    assert recorder.cover_calls[0]["bpm"] == 120
    assert recorder.cover_calls[0]["keyscale"] == "C major"
    assert recorder.cover_calls[0]["noise_strength"] == pytest.approx(0.6)
    after = store.get(project.id)
    assert len(after.tracks) == before_tracks
    assert not any(clip.created_by_job_id == job.id for track in after.tracks for clip in track.clips)


def test_enhancement_key_override_and_low_confidence_omission(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_keyed_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")

    overridden = service.create_music_enhancement_job(project.id, 3.5, 5.5, "style", key_override="eb major")
    assert overridden.enhance_key == "Eb major"
    assert overridden.enhance_key_source == "user"
    assert overridden.enhance_key_confidence == 1.0

    with pytest.raises(ValueError, match="major or minor"):
        service.create_music_enhancement_job(project.id, 3.5, 5.5, "style", key_override="C dorian")

    # A pure sine mixture has no confident tonal centre: no key is injected.
    service2 = RenderService(store, tmp_path / "renders2")
    project2, _t2, _c2 = make_project(store, tmp_path)
    sparse = service2.create_music_enhancement_job(project2.id, 1.0, 3.0, "style")
    assert sparse.enhance_key == ""
    assert sparse.enhance_key_source == ""
    assert sparse.enhance_bpm == 120


def test_enhancement_tempo_map_bpm_at_selection_start(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_project(store, tmp_path, seconds=12.0)
    from bdf_studio.core.models import TempoPoint
    # Tempo change to 90 BPM at 4 seconds.
    project.tempo_map = [TempoPoint(), TempoPoint(ticks=project.seconds_to_ticks(4.0), bpm=90.0)]
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    early = service.create_music_enhancement_job(project.id, 1.0, 2.0, "style")
    late = service.create_music_enhancement_job(project.id, 5.0, 6.0, "style")
    assert early.enhance_bpm == 120
    assert late.enhance_bpm == 90


def test_new_track_commit_exact_idempotent_and_recreatable(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_music_enhancement_job(project.id, 2.0, 4.0, "style")
    asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))

    committed = service.commit_enhancement(job.id, "new_track")
    assert committed["already_committed"] is False
    track = committed["track"]
    clip = committed["clip"]
    assert track.name == "Music Enhancer"
    assert track.type == TrackType.AUDIO
    assert track.created_by_job_id == job.id
    assert clip.created_by_job_id == job.id
    assert clip.start_ticks == project.seconds_to_ticks(2.0)
    info = sf.info(job.output_path)
    expected_seconds = info.frames / info.samplerate
    assert clip.duration_ticks == project.seconds_to_ticks_from(clip.start_ticks, expected_seconds)

    again = service.commit_enhancement(job.id, "new_track")
    assert again["already_committed"] is True
    assert again["clip"].id == clip.id
    track_count = len(store.get(project.id).tracks)

    # A different placement mode on an already-placed version rejects loudly instead of
    # silently pretending the requested operation happened.
    with pytest.raises(ValueError, match="already placed as a comparison track"):
        service.commit_enhancement(job.id, "replace")
    assert len(store.get(project.id).tracks) == track_count

    # Deleting the clip (undo semantics) makes an explicit recommit recreate it exactly once.
    mutated = store.get(project.id)
    for candidate in mutated.tracks:
        candidate.clips = [item for item in candidate.clips if item.id != clip.id]
    store.save(mutated)
    recreated = service.commit_enhancement(job.id, "new_track")
    assert recreated["already_committed"] is False
    assert recreated["clip"].id != clip.id
    assert len(store.get(project.id).tracks) == track_count + 1

    with pytest.raises(ValueError, match="new_track or replace"):
        service.commit_enhancement(job.id, "sideways")


def test_replace_commit_splits_and_deletes_exact_contributors(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, audio, audio_clip = make_project(store, tmp_path)

    # Muted track content never contributes and must survive replacement untouched.
    muted_source = tmp_path / "muted.wav"
    write_wav(muted_source, np.zeros(SR, dtype=np.float32) + 0.1)
    muted = project.add_track(Track(name="Muted", type=TrackType.AUDIO))
    muted.mute = True
    muted_clip = AudioClip(path=str(muted_source), start_ticks=0, duration_ticks=project.seconds_to_ticks(8.0))
    muted.clips.append(muted_clip)

    vocal = project.tracks[0]
    vocal.language = "en"
    inside = Note(start_ticks=project.seconds_to_ticks(2.5), duration_ticks=project.seconds_to_ticks(1.0), pitch=60, lyric="in")
    outside = Note(start_ticks=project.seconds_to_ticks(5.0), duration_ticks=project.seconds_to_ticks(1.0), pitch=62, lyric="out")
    vocal.add_note(inside)
    vocal.add_note(outside)

    project.chord_track.clips.append(ChordClip(start_ticks=0, duration_ticks=project.seconds_to_ticks(8.0), chords=[
        ChordEvent(start_ticks=project.seconds_to_ticks(2.2), duration_ticks=project.seconds_to_ticks(1.0), root=0, quality="major"),
        ChordEvent(start_ticks=project.seconds_to_ticks(3.5), duration_ticks=project.seconds_to_ticks(1.5), root=7, quality="major"),
    ]))

    midi = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    midi_clip = MidiClip(name="Keys clip", start_ticks=0, duration_ticks=project.seconds_to_ticks(8.0), notes=[
        MidiNote(start_ticks=project.seconds_to_ticks(2.5), duration_ticks=project.seconds_to_ticks(1.0), pitch=60),
        MidiNote(start_ticks=project.seconds_to_ticks(5.0), duration_ticks=project.seconds_to_ticks(1.0), pitch=64),
    ])
    midi.midi_clips.append(midi_clip)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    job = service.create_music_enhancement_job(project.id, 2.0, 4.0, "style")
    asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    snapshot = job.enhance_source_snapshot
    assert audio_clip.id in snapshot["audio_clip_ids"]
    assert muted_clip.id not in snapshot["audio_clip_ids"]
    assert inside.id in snapshot["vocal_notes"][vocal.id]
    assert outside.id not in snapshot["vocal_notes"].get(vocal.id, [])
    assert midi_clip.id in snapshot["midi_clip_ids"]

    committed = service.commit_enhancement(job.id, "replace")
    counts = committed["replacement"]
    assert counts["audio_clips_cut"] == 1
    assert counts["vocal_notes_removed"] == 1
    assert counts["chord_events_cut"] == 2
    assert counts["midi_clips_cut"] == 1

    after = store.get(project.id)
    audio_after = next(track for track in after.tracks if track.id == audio.id)
    # Original 0–8 s clip is split into [0,2) and [4,8) pieces exactly.
    pieces = sorted((piece.start_ticks, piece.duration_ticks) for piece in audio_after.clips)
    assert pieces == [
        (0, project.seconds_to_ticks(2.0)),
        (project.seconds_to_ticks(4.0), project.seconds_to_ticks(4.0)),
    ]
    muted_after = next(track for track in after.tracks if track.id == muted.id)
    assert len(muted_after.clips) == 1
    assert muted_after.clips[0].duration_ticks == project.seconds_to_ticks(8.0)
    vocal_after = next(track for track in after.tracks if track.id == vocal.id)
    assert [note.lyric for note in vocal_after.notes] == ["out"]
    midi_after = next(track for track in after.tracks if track.id == midi.id)
    midi_pieces = sorted((piece.start_ticks, piece.duration_ticks) for piece in midi_after.midi_clips)
    assert midi_pieces == [
        (0, project.seconds_to_ticks(2.0)),
        (project.seconds_to_ticks(4.0), project.seconds_to_ticks(4.0)),
    ]
    # The in-range note is removed; the after-range note survives in the trailing piece.
    surviving = sorted(note.pitch for piece in midi_after.midi_clips for note in piece.notes)
    assert surviving == [64]
    events = sorted(after.chord_track.clips[0].chords, key=lambda event: event.start_ticks)
    # Fully-inside event gone; boundary-crossing event trimmed to start exactly at range end.
    assert len(events) == 1
    assert events[0].start_ticks == project.seconds_to_ticks(4.0) - 0
    assert events[0].duration_ticks == project.seconds_to_ticks(1.0)
    # Enhanced mixture clip sits at the exact selection start on a fresh track.
    placed = committed["clip"]
    assert placed.start_ticks == project.seconds_to_ticks(2.0)
    assert committed["track"].created_by_job_id == job.id

    # Idempotent recommit must not double-delete or duplicate lanes.
    again = service.commit_enhancement(job.id, "replace")
    assert again["already_committed"] is True
    audio_twice = next(track for track in store.get(project.id).tracks if track.id == audio.id)
    assert len(audio_twice.clips) == 2


def test_replace_commit_rejects_drift_video_and_looped_chords(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, audio, audio_clip = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_music_enhancement_job(project.id, 2.0, 4.0, "style")
    asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))

    # Arrangement drift after generation rejects loudly without mutation.
    drifted = store.get(project.id)
    drifted_audio = next(track for track in drifted.tracks if track.id == audio.id)
    extra = tmp_path / "extra.wav"
    write_wav(extra, np.zeros(SR, dtype=np.float32) + 0.1)
    drifted_audio.clips.append(AudioClip(path=str(extra), start_ticks=project.seconds_to_ticks(2.5), duration_ticks=project.seconds_to_ticks(1.0)))
    store.save(drifted)
    before = store.get(project.id).model_dump(mode="json")
    with pytest.raises(ValueError, match="changed since this enhancement"):
        service.commit_enhancement(job.id, "replace")
    after = store.get(project.id).model_dump(mode="json")
    assert before["tracks"] == after["tracks"]

    # Video audio in the snapshot rejects with an actionable message.
    snapshot = dict(job.enhance_source_snapshot)
    snapshot["video_audio"] = True
    with pytest.raises(ValueError, match="video audio"):
        validate_replacement_snapshot(store.get(project.id), snapshot)

    # Looped chord intersections reject rather than fabricating per-cycle semantics.
    snapshot2 = dict(job.enhance_source_snapshot)
    snapshot2["chord_looped_clip_ids"] = ["chordclip_x"]
    with pytest.raises(ValueError, match="looped chord"):
        validate_replacement_snapshot(store.get(project.id), snapshot2)

    # Frozen tracks reject with unfreeze guidance.
    snapshot3 = dict(job.enhance_source_snapshot)
    snapshot3["frozen_track_ids"] = ["track_x"]
    with pytest.raises(ValueError, match="unfreeze"):
        validate_replacement_snapshot(store.get(project.id), snapshot3)


def test_analysis_preview_matches_generation_conditioning(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_keyed_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    preview = service.analyze_music_enhancement_selection(project.id, 3.5, 5.5)
    assert preview["bpm"] == 120
    assert preview["key"] == "C major"
    assert preview["key_source"] == "detected"
    # Preview is read-only: no durable probe file remains and no job is created.
    probe_dir = tmp_path / "renders" / project.id / "music_enhance_inputs"
    if probe_dir.exists():
        assert not list(probe_dir.glob("probe-*.wav"))
    assert not service.jobs
    with pytest.raises(ValueError, match="finite nonnegative"):
        service.analyze_music_enhancement_selection(project.id, -1.0, 0.0)


def test_enhancement_selection_limit_and_snapshot_content(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    with pytest.raises(ValueError, match="600-second"):
        service.create_music_enhancement_job(project.id, 0.0, 601.0, "style")
    assert not service.jobs


def test_enhancement_job_persists_conditioning_and_snapshot_across_service_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_music_enhancement_job(project.id, 2.0, 4.0, "style", key_override="F# minor")

    # Simulate a backend restart mid-run: the durable job row must carry every
    # enhancement-specific field needed for recovery and later commit validation.
    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    reloaded = RenderService(store, tmp_path / "renders")
    recovered_job = reloaded.jobs[job.id]
    assert recovered_job.mode == "music_enhance"
    assert recovered_job.enhance_key == "F# minor"
    assert recovered_job.enhance_key_source == "user"
    assert recovered_job.enhance_bpm == 120
    assert recovered_job.enhance_source_snapshot["audio_clip_ids"]
    assert recovered_job.enhance_source_snapshot["range_start_ticks"] == project.seconds_to_ticks(2.0)
    assert recovered_job.arrangement_start_ticks == project.seconds_to_ticks(2.0)
    assert reloaded._can_recover(recovered_job)
    recovered = reloaded.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    result = asyncio.run(reloaded.recovery_coro(recovered[0]))
    assert result.status == RenderJobStatus.COMPLETED
    assert "uncommitted enhancement" in result.message
    assert not any(clip.created_by_job_id == job.id for track in store.get(project.id).tracks for clip in track.clips)

    # The recovered service can still commit the version with full snapshot validation.
    committed = reloaded.commit_enhancement(job.id, "replace")
    assert committed["replacement"]["audio_clips_cut"] == 1
    bed = next(track for track in store.get(project.id).tracks if track.id == _track.id)
    assert sorted((piece.start_ticks, piece.duration_ticks) for piece in bed.clips) == [
        (0, project.seconds_to_ticks(2.0)),
        (project.seconds_to_ticks(4.0), project.seconds_to_ticks(4.0)),
    ]


def test_enhancement_api_analysis_commit_and_mcp_cli_parity(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(app_module, "render_service", service)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(render_service_module, "render_service", service, raising=False)
    monkeypatch.setattr(service, "enqueue_job", lambda _job_id: None)
    client = TestClient(app_module.app)
    project, _track, _clip = make_project(store, tmp_path)

    analyze = client.post(f"/api/projects/{project.id}/render/music-enhance/analyze", json={"start_s": 1.0, "end_s": 2.0})
    assert analyze.status_code == 200, analyze.text
    assert analyze.json()["bpm"] == 120

    create = client.post(
        f"/api/projects/{project.id}/render/music-enhance",
        json={"start_s": 1.0, "end_s": 2.0, "caption": "api style", "cover_strength": 0.5, "key_override": "D minor"},
    )
    assert create.status_code == 200, create.text
    job = create.json()
    assert job["enhance_key"] == "D minor"
    assert job["enhance_key_source"] == "user"
    # TestClient does not keep the endpoint event loop alive between requests long
    # enough to drain the production FIFO (covered elsewhere); execute the durable
    # job directly so this test focuses on API validation/commit parity.
    result = asyncio.run(service.run_music_generation(job["id"], job["source_audio"], job["caption"]))
    assert result.status == RenderJobStatus.COMPLETED

    missing = client.post(f"/api/projects/{project.id}/render/music-enhance/job_missing/commit", json={"placement": "new_track"})
    assert missing.status_code == 404

    commit = client.post(f"/api/projects/{project.id}/render/music-enhance/{job['id']}/commit", json={"placement": "new_track"})
    assert commit.status_code == 200, commit.text
    assert commit.json()["clip"]["created_by_job_id"] == job["id"]
    again = client.post(f"/api/projects/{project.id}/render/music-enhance/{job['id']}/commit", json={"placement": "new_track"})
    assert again.status_code == 200
    assert again.json()["already_committed"] is True

    # CLI create+commit round trip through subprocess parity.
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "music-enhance", project.id, "--start", "1.0", "--end", "2.0", "--caption", "cli style", "--key", "G major"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_job = json.loads(cli.stdout)
    assert cli_job["mode"] == "music_enhance"
    assert cli_job["enhance_key"] == "G major"
    assert cli_job["enhance_bpm"] == 120
    assert "uncommitted enhancement" in cli_job["message"]
    cli_project = store.get(project.id)
    assert not any(clip.created_by_job_id == cli_job["id"] for track in cli_project.tracks for clip in track.clips)

    commit = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "commit-enhancement", cli_job["id"], "--placement", "new_track"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert commit.returncode == 0, commit.stderr + commit.stdout
    committed = json.loads(commit.stdout)
    assert committed["clip"]["created_by_job_id"] == cli_job["id"]
    assert committed["clip"]["start_ticks"] == project.seconds_to_ticks(1.0)


def test_enhancement_mcp_atoms(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(mcp_module, "render_service", service)
    monkeypatch.setattr(mcp_module, "store", store)
    monkeypatch.setattr(mcp_module, "notify_web", lambda project: None)
    project, _track, _clip = make_project(store, tmp_path)

    result = json.loads(asyncio.run(mcp_module.music_enhance(project.id, 1.0, 2.0, "mcp style", consistency=0.7, key_override="A minor")))
    assert result["mode"] == "music_enhance"
    assert result["enhance_key"] == "A minor"
    assert "uncommitted enhancement" in result["message"]
    committed = json.loads(asyncio.run(mcp_module.commit_enhancement(result["id"], "new_track")))
    assert committed["clip"]["created_by_job_id"] == result["id"]
    replace_job = json.loads(asyncio.run(mcp_module.music_enhance(project.id, 1.0, 2.0, "mcp replace")))
    replaced = json.loads(asyncio.run(mcp_module.commit_enhancement(replace_job["id"], "replace")))
    assert replaced["replacement"]["audio_clips_cut"] >= 1


def test_music_enhancement_analysis_cli_agent_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_keyed_project(store, tmp_path)
    before = (tmp_path / "projects" / f"{project.id}.bdfproj").read_bytes()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "analyze-music-enhancement", project.id, "--start", "3.5", "--end", "5.5"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    payload = json.loads(cli.stdout)
    assert payload["bpm"] == 120
    assert payload["key"] == "C major"
    assert payload["key_source"] == "detected"
    assert payload["key_confidence"] >= 0.6
    assert not list((tmp_path / "renders" / project.id / "music_enhance_inputs").glob("probe-*.wav")) if (tmp_path / "renders" / project.id / "music_enhance_inputs").exists() else True
    assert (tmp_path / "projects" / f"{project.id}.bdfproj").read_bytes() == before


@pytest.mark.asyncio
async def test_music_enhancement_analysis_mcp_agent_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    store = ProjectStore(tmp_path / "projects")
    project, _track, _clip = make_keyed_project(store, tmp_path)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "analyze_music_enhancement" in {tool.name for tool in tools.tools}
            result = await session.call_tool("analyze_music_enhancement", {"project_id": project.id, "start_s": 3.5, "end_s": 5.5})
            assert not result.isError, result.content[0].text
            payload = json.loads(result.content[0].text)
            assert payload["bpm"] == 120
            assert payload["key"] == "C major"
            assert payload["key_source"] == "detected"
            assert payload["key_confidence"] >= 0.6
            jobs = await session.call_tool("list_render_jobs", {})
            assert json.loads(jobs.content[0].text) == []


def test_apply_enhancement_replacement_prunes_tiny_slivers_only_when_mostly_replaced(tmp_path):
    from bdf_studio.core.enhance_replace import (
        apply_enhancement_replacement,
        snapshot_contributing_sources,
    )
    from bdf_studio.core.models import Project

    audio_path = tmp_path / "clip.wav"
    write_wav(audio_path, synth_progression([(60, 64, 67)] * 4, chord_seconds=0.5))

    # Case 1: >=90% replaced (ticks 48..1920 of 0..1920) leaves a 48-tick (<96) orphan sliver -> pruned.
    proj_major = Project(title="PruneSliver", bpm=120)
    track_major = proj_major.add_track(Track(name="Bed", type=TrackType.AUDIO))
    clip_major = AudioClip(path=str(audio_path), start_ticks=0, duration_ticks=1920)
    track_major.clips.append(clip_major)
    snap_major = snapshot_contributing_sources(proj_major, 48, 1920)
    apply_enhancement_replacement(proj_major, snap_major)
    assert track_major.clips == []

    # Case 2: ~50% replaced (ticks 80..1040 of 0..1920) -> 80-tick and 880-tick pieces are preserved.
    proj_partial = Project(title="KeepPartial", bpm=120)
    track_partial = proj_partial.add_track(Track(name="Bed", type=TrackType.AUDIO))
    clip_partial = AudioClip(path=str(audio_path), start_ticks=0, duration_ticks=1920)
    track_partial.clips.append(clip_partial)
    snap_partial = snapshot_contributing_sources(proj_partial, 80, 1040)
    apply_enhancement_replacement(proj_partial, snap_partial)
    assert [c.duration_ticks for c in track_partial.clips] == [80, 880]
