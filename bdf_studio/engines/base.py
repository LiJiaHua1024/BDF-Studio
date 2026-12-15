from __future__ import annotations

from pathlib import Path
from typing import Protocol

from bdf_studio.core.models import Project, Track


class EngineUnavailable(RuntimeError):
    """Raised when a real model runtime or checkpoint is not installed."""


class VocalEngine(Protocol):
    def render_score(self, project: Project, track: Track, output_path: Path, reference_voice: Path | None = None, continuation_seed: dict | None = None) -> Path:
        ...

    def convert_voice(self, source_audio: Path, reference_voice: Path, output_path: Path, pitch_shift: int = 0, auto_shift: bool = False) -> Path:
        ...


class MusicEngine(Protocol):
    def vocal_to_bgm(self, vocal_audio: Path, output_path: Path, caption: str, duration: float, bpm: float, cancellation=None, progress=None, track_classes=None) -> Path:
        ...

    def instrument_layer(self, source_audio: Path, output_path: Path, track_name: str, caption: str, duration: float, bpm: float, lyrics: str = "", custom_instrument: str | None = None, repaint_start_s: float | None = None, repaint_end_s: float | None = None, cancellation=None, progress=None) -> Path:
        raise NotImplementedError

    def extract_stem(self, source_audio: Path, output_path: Path, track_name: str, cancellation=None, progress=None) -> Path:
        raise NotImplementedError

    def cover_generate(self, source_audio: Path, output_path: Path, caption: str, cover_strength: float, lyrics: str = "", cover_noise_strength: float = 0.0, bpm: int | None = None, keyscale: str = "", cancellation=None, progress=None) -> Path:
        raise NotImplementedError

    def repaint(self, source_audio: Path, output_path: Path, start_s: float, end_s: float, caption: str, lyrics: str = "", repaint_strength: float = 0.5, cancellation=None, progress=None) -> Path:
        ...
