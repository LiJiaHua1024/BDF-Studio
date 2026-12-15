"""Persistent resident GPU worker and host lifecycle manager for SoulX-Singer."""
from __future__ import annotations

import atexit
import gc
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.platform_utils import env_get, utf8_subprocess_env

from .base import EngineUnavailable
from .processes import CancellationToken, JobCancelled, popen_kwargs, terminate_process_tree

DEFAULT_SOULX_IDLE_TIMEOUT_S = 300.0
DEFAULT_SOULX_REQUEST_TIMEOUT_S = 900.0
# A worker response is not the end of the host render: output adoption/diagnostics can
# still take seconds. If that host work crashes before the engine marks it complete,
# use this bounded grace period rather than either premature eviction or no timeout.
POST_REQUEST_GRACE_S = 30.0
WORKER_BACKEND_ENV = "BDF_STUDIO_SOULX_WORKER_BACKEND"
MOCK_DELAY_ENV = "BDF_STUDIO_SOULX_MOCK_DELAY_S"


class SoulXWorkerProtocolError(RuntimeError):
    """Raised when the resident SoulX worker crashes or cannot handle the protocol."""


class _ProtocolFallbackError(RuntimeError):
    """Raised when the real worker cannot import or invoke upstream entrypoints."""


def _emit_protocol(stream, payload: dict[str, Any]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _release_torch_cache() -> None:
    gc.collect()
    try:
        import torch  # type: ignore

        if torch.cuda.is_available() and torch.cuda.is_initialized():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass


def _mock_duration_and_pitch(payload: dict[str, Any], op: str) -> tuple[float, int]:
    pitch_shift = int(payload.get("pitch_shift") or 0)
    if op == "render_score":
        target_path = Path(str(payload["target_metadata_path"]))
        meta = json.loads(target_path.read_text(encoding="utf-8"))
        end_ms = 1000
        base_pitch = 60
        if isinstance(meta, list) and meta:
            time_span = meta[-1].get("time") or [0, 1000]
            end_ms = max(100, int(time_span[1]))
            pitches = [int(x) for x in str(meta[0].get("note_pitch") or "").split() if int(x) > 0]
            if pitches:
                base_pitch = pitches[0]
        return end_ms / 1000.0, base_pitch + pitch_shift

    target_wav = Path(str(payload["target_wav_path"]))
    info = sf.info(str(target_wav))
    return max(0.1, info.frames / float(info.samplerate)), 60 + pitch_shift


def _run_mock_op(payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    op = str(payload.get("op") or "")
    delay = float(env_get(MOCK_DELAY_ENV, "0") or 0.0)
    if delay > 0.0:
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    mode = "svs" if op == "render_score" else "svc"
    model_path = str(payload.get("model_path") or "")
    config_path = str(payload.get("config_path") or "")
    device = str(payload.get("device") or "cpu")
    warm_hit = (
        cache.get("mode") == mode
        and cache.get("model_path") == model_path
        and cache.get("config_path") == config_path
        and cache.get("device") == device
    )
    if not warm_hit:
        cache.update(
            {
                "mode": mode,
                "model_path": model_path,
                "config_path": config_path,
                "device": device,
                "model": f"mock-{mode}",
            }
        )

    duration_s, midi_pitch = _mock_duration_and_pitch(payload, op)
    sr = 24000
    frames = max(240, int(round(duration_s * sr)))
    freq = 440.0 * (2.0 ** ((max(24, min(96, midi_pitch)) - 69) / 12.0))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    audio = (0.18 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)
    save_dir = Path(str(payload["save_dir"]))
    save_dir.mkdir(parents=True, exist_ok=True)
    generated = save_dir / "generated.wav"
    sf.write(str(generated), audio, sr)
    return {
        "ok": True,
        "output_path": str(generated),
        "warm_hit": warm_hit,
        "mode": mode,
        "pid": os.getpid(),
    }


def _ensure_real_model(payload: dict[str, Any], op: str, cache: dict[str, Any]):
    repo = Path(str(payload["repo"])).resolve()
    mode = "svs" if op == "render_score" else "svc"
    model_path = str(payload["model_path"])
    config_path = str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml")
    device = str(payload.get("device") or "cuda")

    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    if Path.cwd().resolve() != repo and repo.is_dir():
        os.chdir(repo)

    warm_hit = (
        cache.get("mode") == mode
        and cache.get("model_path") == model_path
        and cache.get("config_path") == config_path
        and cache.get("device") == device
        and cache.get("model") is not None
    )
    module_name = "cli.inference" if mode == "svs" else "cli.inference_svc"
    try:
        mod = __import__(module_name, fromlist=["build_model", "process", "load_config"])
        load_config = mod.load_config
        build_model = mod.build_model
        _ = mod.process
    except (ImportError, AttributeError) as exc:
        raise _ProtocolFallbackError(f"incompatible upstream entrypoint {module_name}: {exc}") from exc

    if not warm_hit:
        cache["model"] = None
        cache["config"] = None
        _release_torch_cache()
        config = load_config(config_path)
        model = build_model(
            model_path=model_path,
            config=config,
            device=device,
            use_fp16=False,
        )
        cache.update(
            {
                "mode": mode,
                "model_path": model_path,
                "config_path": config_path,
                "device": device,
                "config": config,
                "model": model,
            }
        )
    return mod, cache["config"], cache["model"], warm_hit


def _run_real_op(payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    op = str(payload.get("op") or "")
    mod, config, model, warm_hit = _ensure_real_model(payload, op, cache)
    save_dir = Path(str(payload["save_dir"]))
    save_dir.mkdir(parents=True, exist_ok=True)
    if op == "render_score":
        args = SimpleNamespace(
            device=str(payload.get("device") or "cuda"),
            model_path=str(payload["model_path"]),
            config=str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml"),
            prompt_wav_path=str(payload["prompt_wav_path"]),
            prompt_metadata_path=str(payload["prompt_metadata_path"]),
            target_metadata_path=str(payload["target_metadata_path"]),
            phoneset_path=str(payload.get("phoneset_path") or "soulxsinger/utils/phoneme/phone_set.json"),
            save_dir=str(save_dir),
            pitch_shift=int(payload.get("pitch_shift") or 0),
            auto_shift=bool(payload.get("auto_shift", False)),
            control=str(payload.get("control") or "score"),
            use_fp16=False,
        )
    else:
        args = SimpleNamespace(
            device=str(payload.get("device") or "cuda"),
            model_path=str(payload["model_path"]),
            config=str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml"),
            prompt_wav_path=str(payload["prompt_wav_path"]),
            target_wav_path=str(payload["target_wav_path"]),
            prompt_f0_path=str(payload["prompt_f0_path"]),
            target_f0_path=str(payload["target_f0_path"]),
            save_dir=str(save_dir),
            pitch_shift=int(payload.get("pitch_shift") or 0),
            auto_shift=bool(payload.get("auto_shift", False)),
            use_fp16=False,
        )

    mod.process(args, config, model)
    generated = save_dir / "generated.wav"
    if not generated.exists():
        raise RuntimeError(f"SoulX worker finished without writing {generated}")
    return {
        "ok": True,
        "output_path": str(generated),
        "warm_hit": warm_hit,
        "mode": cache.get("mode"),
        "pid": os.getpid(),
    }


def _worker_main() -> int:
    protocol_out = sys.stdout
    sys.stdout = sys.stderr
    backend = (env_get(WORKER_BACKEND_ENV, "real") or "real").strip().lower() or "real"
    cache: dict[str, Any] = {
        "mode": None,
        "model_path": None,
        "config_path": None,
        "device": None,
        "config": None,
        "model": None,
    }

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("worker request must be a JSON object")
            op = str(payload.get("op") or "").strip()
            if op == "ping":
                _emit_protocol(
                    protocol_out,
                    {"ok": True, "op": "ping", "pid": os.getpid(), "loaded_mode": cache.get("mode")},
                )
                continue
            if op == "shutdown":
                cache["model"] = None
                cache["config"] = None
                cache["mode"] = None
                _release_torch_cache()
                _emit_protocol(protocol_out, {"ok": True, "op": "shutdown", "pid": os.getpid()})
                break
            if op not in {"render_score", "convert_voice"}:
                raise ValueError(f"unsupported worker op: {op!r}")
            if backend == "mock":
                reply = _run_mock_op(payload, cache)
            else:
                reply = _run_real_op(payload, cache)
            _emit_protocol(protocol_out, reply)
        except _ProtocolFallbackError as exc:
            _emit_protocol(protocol_out, {"ok": False, "error": str(exc), "protocol_fallback": True})
        except Exception as exc:
            _emit_protocol(protocol_out, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


class SoulXWorkerManager:
    """Host-side lifecycle manager for one persistent resident SoulX worker subprocess."""

    def __init__(
        self,
        repo: Path,
        device: str = "cuda",
        *,
        idle_timeout_s: float | None = None,
        on_start: Callable[[], None] | None = None,
    ):
        self.repo = Path(repo).resolve()
        self.device = device
        self._on_start = on_start
        if idle_timeout_s is None:
            raw_idle = env_get("BDF_STUDIO_SOULX_IDLE_TIMEOUT_S")
            self.idle_timeout_s = float(raw_idle) if raw_idle is not None else DEFAULT_SOULX_IDLE_TIMEOUT_S
        else:
            self.idle_timeout_s = float(idle_timeout_s)
        self._state_lock = threading.RLock()
        self._request_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._current_mode: str | None = None
        self._model_path: str | None = None
        self._renders_completed: int = 0
        self._warm_hits: int = 0
        self._last_used_at: float | None = None
        self._idle_timer: threading.Timer | None = None
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None

        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: (mgr := ref()) is not None and mgr.unload())

    @property
    def current_mode(self) -> str | None:
        with self._state_lock:
            if self._proc is None or self._proc.poll() is not None:
                return None
            return self._current_mode

    def is_alive(self) -> bool:
        with self._state_lock:
            return self._proc is not None and self._proc.poll() is None

    def _cancel_idle_timer_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_timer_locked(self, delay_s: float | None = None) -> None:
        self._cancel_idle_timer_locked()
        if self.idle_timeout_s <= 0:
            return
        timer = threading.Timer(self.idle_timeout_s if delay_s is None else delay_s, self.unload)
        timer.daemon = True
        timer.start()
        self._idle_timer = timer

    def _spawn_locked(self) -> subprocess.Popen:
        if self._on_start is not None:
            self._on_start()
        openace_root = str(Path(__file__).resolve().parents[2])
        env = utf8_subprocess_env()
        extra_paths = [str(self.repo), openace_root]
        existing = env.get("PYTHONPATH", "")
        if existing:
            extra_paths.append(existing)
        env["PYTHONPATH"] = os.pathsep.join(extra_paths)

        cmd = [sys.executable, "-m", "bdf_studio.engines.soulx_worker"]
        cwd = str(self.repo) if self.repo.is_dir() else None
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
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
        self._current_mode = None
        self._model_path = None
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
                return self._spawn_locked()
            return self._proc

    def request(
        self,
        payload: dict[str, Any],
        *,
        cancellation: CancellationToken | None = None,
        timeout_s: float = DEFAULT_SOULX_REQUEST_TIMEOUT_S,
    ) -> dict[str, Any]:
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("SoulX worker render cancelled")

        op = str(payload.get("op") or "")
        requested_mode = "svs" if op == "render_score" else "svc" if op == "convert_voice" else None
        line_text = json.dumps(payload, ensure_ascii=False) + "\n"

        with self._request_lock:
            proc = self._ensure_process()
            if proc.stdin is None or proc.stdout is None:
                self.unload()
                raise SoulXWorkerProtocolError("SoulX worker pipes are unavailable")

            with self._state_lock:
                self._current_mode = requested_mode
                if payload.get("model_path"):
                    self._model_path = str(payload["model_path"])

            result_queue: queue.Queue[tuple[str | None, BaseException | None]] = queue.Queue(maxsize=1)

            def _read_reply() -> None:
                try:
                    assert proc.stdout is not None
                    reply_line = proc.stdout.readline()
                    result_queue.put((reply_line, None))
                except BaseException as exc:
                    result_queue.put((None, exc))

            try:
                proc.stdin.write(line_text)
                proc.stdin.flush()
            except Exception as exc:
                self.unload()
                raise SoulXWorkerProtocolError(f"failed writing request to SoulX worker: {exc}") from exc

            reader = threading.Thread(target=_read_reply, daemon=True)
            reader.start()

            deadline = time.monotonic() + float(timeout_s)
            raw_reply: str | None = None
            while True:
                if cancellation is not None and cancellation.cancelled:
                    self._kill_for_cancellation(proc)
                    raise JobCancelled("SoulX worker render cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._kill_for_cancellation(proc)
                    raise SoulXWorkerProtocolError(f"SoulX worker timed out after {timeout_s:.0f}s")
                try:
                    reply_line, read_exc = result_queue.get(timeout=min(0.05, remaining))
                    if read_exc is not None:
                        self.unload()
                        raise SoulXWorkerProtocolError(f"SoulX worker read failed: {read_exc}") from read_exc
                    raw_reply = reply_line
                    break
                except queue.Empty:
                    if proc.poll() is not None and result_queue.empty():
                        # Wait briefly for EOF from reader
                        try:
                            reply_line, _ = result_queue.get(timeout=0.1)
                            raw_reply = reply_line
                            break
                        except queue.Empty:
                            raw_reply = ""
                            break

            if not raw_reply or not raw_reply.strip():
                stderr_tail = self._drain_stderr_tail(proc)
                self.unload()
                raise SoulXWorkerProtocolError(f"SoulX worker exited unexpectedly: {stderr_tail}")

            try:
                response = json.loads(raw_reply)
            except ValueError as exc:
                stderr_tail = self._drain_stderr_tail(proc)
                self.unload()
                raise SoulXWorkerProtocolError(f"SoulX worker returned malformed JSON: {exc}; {stderr_tail}") from exc

            if not isinstance(response, dict):
                self.unload()
                raise SoulXWorkerProtocolError("SoulX worker returned non-object response")

            if not response.get("ok"):
                if response.get("protocol_fallback"):
                    self.unload()
                    raise SoulXWorkerProtocolError(
                        str(response.get("error") or "SoulX worker protocol fallback requested")
                    )
                with self._state_lock:
                    self._schedule_idle_timer_locked(delay_s=max(self.idle_timeout_s, POST_REQUEST_GRACE_S))
                raise EngineUnavailable(str(response.get("error") or "SoulX worker inference failed"))

            with self._state_lock:
                self._renders_completed += 1
                if response.get("warm_hit"):
                    self._warm_hits += 1
                self._last_used_at = time.time()
                if response.get("mode"):
                    self._current_mode = str(response["mode"])
                self._schedule_idle_timer_locked(delay_s=max(self.idle_timeout_s, POST_REQUEST_GRACE_S))
            return response

    def _drain_stderr_tail(self, proc: subprocess.Popen) -> str:
        thread = self._stderr_thread
        if thread is not None and proc.poll() is not None:
            thread.join(timeout=0.1)
        return "\n".join(self._stderr_tail)[-2000:]

    @staticmethod
    def _close_process_pipes(proc: subprocess.Popen) -> None:
        for stream_name in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass

    def _kill_for_cancellation(self, proc: subprocess.Popen) -> None:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            if self._proc is proc:
                self._proc = None
                self._current_mode = None
                self._model_path = None
        try:
            terminate_process_tree(proc)
        finally:
            self._close_process_pipes(proc)

    def unload(self) -> bool:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            proc = self._proc
            self._proc = None
            self._current_mode = None
            self._model_path = None
        if proc is None:
            return False
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(json.dumps({"op": "shutdown"}) + "\n")
                    proc.stdin.flush()
                proc.wait(timeout=3.0)
            except Exception:
                pass
        if proc.poll() is None:
            terminate_process_tree(proc)
        self._close_process_pipes(proc)
        return True

    def finish_activity(self) -> None:
        """Mark host-side output adoption complete and start the normal idle clock."""
        with self._state_lock:
            if self._proc is None or self._proc.poll() is not None:
                return
            self._last_used_at = time.time()
            self._schedule_idle_timer_locked()

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            alive = self._proc is not None and self._proc.poll() is None
            return {
                "alive": alive,
                "pid": self._proc.pid if alive and self._proc is not None else None,
                "mode": self._current_mode if alive else None,
                "model_path": self._model_path if alive else None,
                "renders_completed": self._renders_completed,
                "warm_hits": self._warm_hits,
                "idle_timeout_s": self.idle_timeout_s,
                "last_used_at": self._last_used_at,
                "device": self.device,
            }


if __name__ == "__main__":
    raise SystemExit(_worker_main())
