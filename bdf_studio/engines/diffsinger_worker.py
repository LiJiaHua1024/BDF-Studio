"""Isolated warm DiffSinger ONNX worker running inside the persistent engine environment."""
from __future__ import annotations

import atexit
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import threading
import weakref
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.engine_env import (
    engine_python_executable,
    engine_subprocess_env,
    is_isolated_engine_python,
    probe_engine_env,
)
from bdf_studio.core.models import Project, Track
from bdf_studio.core.platform_utils import env_get, strip_windows_verbatim_prefix
from bdf_studio.engines.processes import (
    CancellationToken,
    JobCancelled,
    popen_kwargs,
    terminate_process_tree,
)

logger = logging.getLogger(__name__)

DEFAULT_DIFFSINGER_IDLE_TIMEOUT_S = 300.0
_MAX_PROTOCOL_LINE_BYTES = 16 * 1024 * 1024


class DiffSingerWorkerProtocolError(RuntimeError):
    """Raised when the isolated DiffSinger worker exits unexpectedly or emits invalid JSON."""


def should_use_diffsinger_worker(*, force_cpu: bool = False) -> bool:
    """Route DiffSinger inference to the isolated engine-env worker when it provides CUDA/ROCm ORT."""
    if force_cpu or env_get("BDF_STUDIO_DIFFSINGER_CPU") == "1":
        return False
    pref = str(env_get("BDF_STUDIO_DIFFSINGER_PROVIDER", "auto") or "auto").strip().lower()
    if pref in {"cpu", "dml", "directml"}:
        return False
    if not is_isolated_engine_python():
        return False
    info = probe_engine_env()
    ort_info = info.get("onnxruntime") or {}
    if ort_info.get("package_conflict"):
        return False
    providers = set(ort_info.get("providers") or [])
    if pref == "cuda":
        return "CUDAExecutionProvider" in providers
    if pref == "rocm":
        return "ROCMExecutionProvider" in providers
    return "CUDAExecutionProvider" in providers or "ROCMExecutionProvider" in providers


def _json_safe(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


class DiffSingerWorkerManager:
    """Manage a lazy, idle-timed DiffSinger ONNX worker subprocess."""

    def __init__(
        self,
        *,
        voicebanks_dir: Path,
        vocoders_dir: Path,
        idle_timeout_s: float = DEFAULT_DIFFSINGER_IDLE_TIMEOUT_S,
        on_start=None,
    ) -> None:
        self.voicebanks_dir = Path(voicebanks_dir)
        self.vocoders_dir = Path(vocoders_dir)
        self._on_start = on_start
        parsed = float(idle_timeout_s)
        if not math.isfinite(parsed):
            raise ValueError("idle_timeout_s must be finite")
        self.idle_timeout_s = parsed
        self._state_lock = threading.RLock()
        self._request_lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._idle_timer: threading.Timer | None = None
        self._idle_generation = 0
        self._in_flight = 0
        self._last_status: dict[str, Any] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None

        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: (mgr := ref()) is not None and mgr.unload())

    def is_alive(self) -> bool:
        with self._state_lock:
            return self._proc is not None and self._proc.poll() is None

    def _cancel_idle_timer_locked(self) -> None:
        self._idle_generation += 1
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_timer_locked(self) -> None:
        self._cancel_idle_timer_locked()
        if self.idle_timeout_s <= 0:
            return
        gen = self._idle_generation
        timer = threading.Timer(self.idle_timeout_s, self._on_idle_timeout, args=(gen,))
        timer.daemon = True
        timer.start()
        self._idle_timer = timer

    def _on_idle_timeout(self, expected_gen: int) -> None:
        if not self._request_lock.acquire(blocking=False):
            return
        try:
            with self._state_lock:
                if self._in_flight > 0 or expected_gen != self._idle_generation:
                    return
            self._unload_locked()
        finally:
            self._request_lock.release()

    @staticmethod
    def _close_pipes(proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        for stream_name in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass

    def _unload_locked(self) -> int:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            proc = self._proc
            self._proc = None
            self._last_status = None
        if proc is None:
            return 0
        was_alive = proc.poll() is None
        if was_alive:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.wait(timeout=3.0)
            except Exception:
                terminate_process_tree(proc)
        self._close_pipes(proc)
        return 1 if was_alive else 0

    def unload(self) -> int:
        with self._request_lock:
            return self._unload_locked()

    def clear_caches(self) -> None:
        if not self.is_alive():
            return
        try:
            self.request({"cmd": "clear_caches"}, timeout_s=15.0)
        except Exception:
            pass

    def _spawn_locked(self) -> subprocess.Popen:
        if self._on_start is not None:
            self._on_start()
        env = engine_subprocess_env(include_cache_dirs=True)
        env["BDF_STUDIO_DIFFSINGER_DIR"] = strip_windows_verbatim_prefix(str(self.voicebanks_dir))
        env["BDF_STUDIO_DIFFSINGER_VOCODER_DIR"] = strip_windows_verbatim_prefix(str(self.vocoders_dir))
        cmd = [engine_python_executable(), "-m", "bdf_studio.engines.diffsinger_worker"]
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs(),
        )
        self._proc = proc
        tail: deque[str] = deque(maxlen=200)
        self._stderr_tail = tail
        self._stderr_thread = self._start_stderr_reader(proc, tail)
        return proc

    @staticmethod
    def _start_stderr_reader(proc: subprocess.Popen, tail: deque[str]) -> threading.Thread | None:
        if proc.stderr is None:
            return None

        def _consume() -> None:
            try:
                assert proc.stderr is not None
                for line in proc.stderr:
                    tail.append(line.rstrip("\r\n"))
            except Exception:
                pass

        thread = threading.Thread(target=_consume, daemon=True)
        thread.start()
        return thread

    def _ensure_process(self) -> subprocess.Popen:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            if self._proc is None or self._proc.poll() is not None:
                if self._proc is not None:
                    self._close_pipes(self._proc)
                    self._proc = None
                return self._spawn_locked()
            return self._proc

    def request(
        self,
        payload: dict[str, Any],
        *,
        cancellation: CancellationToken | None = None,
        progress=None,
        timeout_s: float = 600.0,
    ) -> dict[str, Any]:
        with self._request_lock:
            with self._state_lock:
                self._in_flight += 1
                self._cancel_idle_timer_locked()
            proc: subprocess.Popen | None = None
            watch_stop = threading.Event()
            watcher: threading.Thread | None = None
            timer: threading.Timer | None = None
            timed_out = threading.Event()
            try:
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("cancelled before DiffSinger worker request")
                proc = self._ensure_process()
                assert proc.stdin is not None and proc.stdout is not None

                def _kill_proc() -> None:
                    if proc is not None and proc.poll() is None:
                        terminate_process_tree(proc)

                if cancellation is not None:
                    def _watch_cancel() -> None:
                        while not watch_stop.wait(0.05):
                            if cancellation.cancelled:
                                _kill_proc()
                                return

                    watcher = threading.Thread(target=_watch_cancel, daemon=True)
                    watcher.start()

                def _on_timeout() -> None:
                    timed_out.set()
                    _kill_proc()

                if timeout_s > 0:
                    timer = threading.Timer(timeout_s, _on_timeout)
                    timer.daemon = True
                    timer.start()

                encoded = json.dumps(payload, ensure_ascii=False)
                proc.stdin.write(encoded + "\n")
                proc.stdin.flush()

                while True:
                    line = proc.stdout.readline(_MAX_PROTOCOL_LINE_BYTES)
                    if not line:
                        if cancellation is not None and cancellation.cancelled:
                            raise JobCancelled("DiffSinger worker request cancelled")
                        if timed_out.is_set():
                            raise TimeoutError("DiffSinger worker request timed out")
                        tail = "\n".join(list(self._stderr_tail)[-10:]).strip()
                        raise DiffSingerWorkerProtocolError(
                            f"DiffSinger worker exited unexpectedly{f': {tail}' if tail else ''}"
                        )
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise DiffSingerWorkerProtocolError(f"Invalid JSON from DiffSinger worker: {exc}") from exc
                    if not isinstance(msg, dict):
                        raise DiffSingerWorkerProtocolError("DiffSinger worker emitted non-object JSON")
                    if msg.get("event") == "progress":
                        if progress is not None:
                            progress(float(msg.get("progress", 0.0)), str(msg.get("message", "")))
                        continue
                    if not msg.get("ok"):
                        err_type = str(msg.get("error_type") or "RuntimeError")
                        err_msg = str(msg.get("error") or "DiffSinger worker error")
                        if err_type == "ValueError":
                            raise ValueError(err_msg)
                        if err_type == "KeyError":
                            raise KeyError(err_msg)
                        if err_type == "JobCancelled":
                            raise JobCancelled(err_msg)
                        raise RuntimeError(err_msg)
                    return dict(msg.get("result") or {})
            except BaseException as exc:
                should_kill = (
                    (cancellation is not None and cancellation.cancelled)
                    or timed_out.is_set()
                    or isinstance(exc, (DiffSingerWorkerProtocolError, OSError, TimeoutError, JobCancelled))
                )
                if proc is not None and should_kill:
                    if proc.poll() is None:
                        terminate_process_tree(proc)
                    self._close_pipes(proc)
                    with self._state_lock:
                        if self._proc is proc:
                            self._proc = None
                            self._last_status = None
                raise
            finally:
                watch_stop.set()
                if timer is not None:
                    timer.cancel()
                if watcher is not None:
                    watcher.join(timeout=0.5)
                with self._state_lock:
                    self._in_flight = max(0, self._in_flight - 1)
                    if self._in_flight == 0 and self._proc is not None and self._proc.poll() is None:
                        self._schedule_idle_timer_locked()

    def status(self) -> dict[str, Any] | None:
        if not self.is_alive():
            return None
        if not self._request_lock.acquire(blocking=False):
            with self._state_lock:
                return dict(self._last_status) if self._last_status is not None else None
        try:
            res = self.request({"cmd": "status"}, timeout_s=5.0)
            with self._state_lock:
                self._last_status = dict(res)
            return res
        except Exception:
            with self._state_lock:
                return dict(self._last_status) if self._last_status is not None else None
        finally:
            self._request_lock.release()

    def predict_pitch_and_duration(
        self,
        project: Project,
        track: Track,
        *,
        voicebank_id: str = "",
        steps: int = 12,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        payload = {
            "cmd": "predict_pitch_and_duration",
            "project": project.model_dump(mode="json"),
            "track": track.model_dump(mode="json"),
            "voicebank_id": str(voicebank_id or ""),
            "steps": int(steps),
        }
        return self.request(payload, cancellation=cancellation, timeout_s=300.0)

    def synthesize(
        self,
        project: Project,
        track: Track,
        output_path: Path,
        *,
        voicebank_id: str = "",
        vocoder_id: str = "",
        target_sample_rate: int = 44100,
        steps: int | None = None,
        depth: float | None = None,
        cancellation: CancellationToken | None = None,
        progress=None,
        continuation_seed: dict | None = None,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="bdf-ds-worker-") as tmp:
            meta_npz = Path(tmp) / "predicted.npz"
            payload = {
                "cmd": "synthesize",
                "project": project.model_dump(mode="json"),
                "track": track.model_dump(mode="json"),
                "output_path": strip_windows_verbatim_prefix(str(Path(output_path))),
                "meta_npz": strip_windows_verbatim_prefix(str(meta_npz)),
                "voicebank_id": str(voicebank_id or ""),
                "vocoder_id": str(vocoder_id or ""),
                "target_sample_rate": int(target_sample_rate),
                "steps": steps,
                "depth": depth,
                "continuation_seed": _json_safe(continuation_seed) if continuation_seed is not None else None,
            }
            result = self.request(
                payload,
                cancellation=cancellation,
                progress=progress,
                timeout_s=900.0,
            )
            pred_times = np.zeros(0, dtype=np.float32)
            pred_f0 = np.zeros(0, dtype=np.float32)
            pred_midi = np.zeros(0, dtype=np.float32)
            if meta_npz.is_file():
                with np.load(meta_npz, allow_pickle=False) as loaded:
                    pred_times = np.asarray(loaded["predicted_times"], dtype=np.float32)
                    pred_f0 = np.asarray(loaded["predicted_f0_hz"], dtype=np.float32)
                    pred_midi = np.asarray(loaded["predicted_midi"], dtype=np.float32)
            audio = np.zeros(0, dtype=np.float32)
            sr = int(result.get("sample_rate") or target_sample_rate)
            out_wav = Path(output_path)
            if out_wav.is_file():
                raw_audio, read_sr = sf.read(str(out_wav), dtype="float32", always_2d=False)
                audio = np.asarray(raw_audio, dtype=np.float32)
                sr = int(read_sr)
            return {
                **result,
                "audio": audio,
                "sample_rate": sr,
                "predicted_times": pred_times,
                "predicted_f0_hz": pred_f0,
                "predicted_midi": pred_midi,
            }


def _emit(stream, payload: dict[str, Any]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _worker_main() -> int:
    protocol_out = sys.stdout
    sys.stdout = sys.stderr

    from bdf_studio.core.diffsinger_library import DiffSingerLibrary
    from bdf_studio.engines.diffsinger import DiffSingerEngine

    vb_dir = env_get("BDF_STUDIO_DIFFSINGER_DIR", "")
    voc_dir = env_get("BDF_STUDIO_DIFFSINGER_VOCODER_DIR", "")
    lib = DiffSingerLibrary(
        voicebanks_dir=Path(vb_dir) if vb_dir else None,
        vocoders_dir=Path(voc_dir) if voc_dir else None,
    )
    engine = DiffSingerEngine(lib, enable_worker_proxy=False)

    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                cmd = str(req.get("cmd") or "")
                if cmd == "shutdown":
                    engine.shutdown()
                    _emit(protocol_out, {"ok": True, "result": {"shutdown": True}})
                    return 0
                if cmd == "status":
                    _emit(protocol_out, {"ok": True, "result": engine.status()})
                elif cmd == "clear_caches":
                    engine.clear_caches()
                    _emit(protocol_out, {"ok": True, "result": {"cleared": True}})
                elif cmd == "unload":
                    _emit(protocol_out, {"ok": True, "result": {"unloaded": engine.unload()}})
                elif cmd == "predict_pitch_and_duration":
                    project = Project.model_validate(req["project"])
                    track = Track.model_validate(req["track"])
                    res = engine.predict_pitch_and_duration(
                        project,
                        track,
                        voicebank_id=str(req.get("voicebank_id") or ""),
                        steps=int(req.get("steps") or 12),
                    )
                    _emit(protocol_out, {"ok": True, "result": _json_safe(res)})
                elif cmd == "synthesize":
                    project = Project.model_validate(req["project"])
                    track = Track.model_validate(req["track"])

                    def _progress(prog: float, message: str) -> None:
                        _emit(protocol_out, {"event": "progress", "progress": float(prog), "message": str(message)})

                    res = engine.synthesize(
                        project,
                        track,
                        Path(req["output_path"]),
                        voicebank_id=str(req.get("voicebank_id") or ""),
                        vocoder_id=str(req.get("vocoder_id") or ""),
                        target_sample_rate=int(req.get("target_sample_rate") or 44100),
                        steps=req.get("steps"),
                        depth=req.get("depth"),
                        progress=_progress,
                        continuation_seed=req.get("continuation_seed"),
                    )
                    meta_npz = Path(req["meta_npz"])
                    meta_npz.parent.mkdir(parents=True, exist_ok=True)
                    np.savez(
                        meta_npz,
                        predicted_times=np.asarray(res.predicted_times, dtype=np.float32),
                        predicted_f0_hz=np.asarray(res.predicted_f0_hz, dtype=np.float32),
                        predicted_midi=np.asarray(res.predicted_midi, dtype=np.float32),
                    )
                    _emit(
                        protocol_out,
                        {
                            "ok": True,
                            "result": {
                                "sample_rate": int(res.sample_rate),
                                "phoneme_timings": _json_safe(res.phoneme_timings),
                                "expression_mode": str(res.expression_mode),
                                "neural_channels": list(res.neural_channels),
                                "voicebank_id": str(res.voicebank_id),
                                "vocoder_id": str(res.vocoder_id),
                                "stage_timings_ms": _json_safe(res.stage_timings_ms),
                            },
                        },
                    )
                else:
                    raise ValueError(f"Unsupported diffsinger_worker command: {cmd}")
            except Exception as exc:
                _emit(protocol_out, {"ok": False, "error_type": type(exc).__name__, "error": str(exc)})
    finally:
        engine.shutdown()
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    raise SystemExit(_worker_main())
