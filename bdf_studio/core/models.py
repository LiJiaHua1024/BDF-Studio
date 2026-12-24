from __future__ import annotations

import json
import math
import re
import time
import uuid
from collections.abc import Iterable
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PPQ = 480
MIN_PITCH = 41  # F2, lower guard for malformed MIDI input only
MAX_PITCH = 84  # C6, upper guard for malformed MIDI input only


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def optional_hex_color(value: str | None) -> str | None:
    if value is None:
        return None
    color = str(value).strip().lower()
    if not re.fullmatch(r"#[0-9a-f]{6}", color):
        raise ValueError("clip color must be a #RRGGBB hex color")
    return color


class TrackType(str, Enum):
    VOCAL = "vocal"
    ACCOMPANIMENT = "accompaniment"
    AUDIO = "audio"
    MIDI = "midi"
    AI_INSTRUMENT = "ai_instrument"


class RenderMode(str, Enum):
    SVS_SCORE = "svs_score"
    SVS_MELODY = "svs_melody"
    SVC = "svc"
    SEPARATE = "separate"
    VOCAL2BGM = "vocal2bgm"
    REPAINT = "repaint"
    TEXT2MUSIC = "text2music"
    INSTRUMENT_LAYER = "instrument_layer"
    ADD_LAYER = "add_layer"
    INSTRUMENT_RENDER = "instrument_render"
    EXTRACT_STEM = "extract_stem"
    COVER = "cover"
    MUSIC_ENHANCE = "music_enhance"
    SOUND_GENERATE = "sound_generate"
    SPEECH_GENERATE = "speech_generate"


class Phoneme(BaseModel):
    symbol: str
    start_ms: float = 0.0
    duration_ms: float = 0.0
    is_vowel: bool = False
    locked: bool = False

    @field_validator("start_ms", "duration_ms")
    @classmethod
    def phoneme_times_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"phoneme {info.field_name} must be finite")
        return out


class PitchPoint(BaseModel):
    offset_ms: float
    cents: float

    @field_validator("offset_ms", "cents", mode="before")
    @classmethod
    def pitch_point_not_bool(cls, value: Any, info) -> Any:
        if isinstance(value, bool):
            raise ValueError(f"pitch point {info.field_name} must be numeric, not bool")
        return value

    @field_validator("offset_ms", "cents")
    @classmethod
    def pitch_point_fields_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError("pitch point values must be finite")
        if info.field_name == "cents" and not -600.0 <= out <= 600.0:
            raise ValueError("pitch point cents must be within ±600 cents")
        return out


class Vibrato(BaseModel):
    start_ratio: float = 0.55
    depth_cents: float = 35.0
    frequency_hz: float = Field(default=5.4, gt=0.0, le=200.0)
    phase: float = 0.0
    attack_ratio: float = 0.0
    release_ratio: float = 0.0

    @field_validator("start_ratio", "depth_cents", "frequency_hz", "phase", "attack_ratio", "release_ratio")
    @classmethod
    def vibrato_fields_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"vibrato {info.field_name} must be finite")
        if info.field_name == "frequency_hz" and out <= 0.0:
            raise ValueError("vibrato frequency_hz must be finite and positive")
        return out


class Note(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("note"))
    start_ticks: int
    duration_ticks: int
    pitch: int
    lyric: str = ""
    # Alternate MusicXML lyric verses preserved without changing the selected active lyric.
    lyric_verses: dict[str, str] = Field(default_factory=dict)
    # Optional ACE-style per-note language override; null inherits the track language.
    language: str | None = None
    velocity: int = Field(default=90, ge=0, le=127)
    phonemes: list[Phoneme] = Field(default_factory=list)
    pitch_curve: list[PitchPoint] = Field(default_factory=list)
    pitch_snap_first: bool = True
    pitch_modulation: float = 1.0
    vibrato: Vibrato | None = None
    techniques: list[str] = Field(default_factory=list)
    # Durable vocal-clip membership. Null exists only for legacy/in-flight projects;
    # save/load integrity migration assigns a real clip deterministically.
    clip_id: str | None = None

    @field_validator("start_ticks", "duration_ticks", "pitch", "velocity", mode="before")
    @classmethod
    def note_ints_not_bool(cls, value: Any, info) -> Any:
        if isinstance(value, bool):
            raise ValueError(f"note {info.field_name} must be an integer, not bool")
        return value

    @field_validator("start_ticks")
    @classmethod
    def nonnegative_start_ticks(cls, value: int) -> int:
        if value < 0:
            raise ValueError("note start_ticks must be nonnegative")
        return value

    @field_validator("pitch_modulation", mode="before")
    @classmethod
    def pitch_modulation_not_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("note pitch_modulation must be numeric, not bool")
        return value

    @field_validator("pitch_modulation")
    @classmethod
    def pitch_modulation_finite(cls, value: float) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError("note pitch_modulation must be finite")
        return out

    @field_validator("duration_ticks")
    @classmethod
    def positive_duration(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("note duration must be positive")
        return value

    @field_validator("pitch")
    @classmethod
    def pitch_not_clamped(cls, value: int) -> int:
        if not 0 <= value <= 127:
            raise ValueError("MIDI pitch must be in [0, 127]")
        return value

    @property
    def end_ticks(self) -> int:
        return self.start_ticks + self.duration_ticks


def effective_note_language(note: Note, track: Track) -> str:
    return str(note.language or track.language)


class EnvelopePoint(BaseModel):
    ticks: int
    value: float
    curve: str = "linear"
    # Only pitch_cents uses these. `voiced=None` means default voiced behavior.
    # `absolute_pitch` is an explicit MIDI-space reference for strokes authored outside
    # a written note; legacy relative points leave it null and remain note-relative.
    voiced: bool | None = None
    absolute_pitch: float | None = None

    @field_validator("value")
    @classmethod
    def value_is_finite(cls, value: float) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError("envelope point value must be finite")
        return out

    @field_validator("absolute_pitch")
    @classmethod
    def absolute_pitch_is_finite(cls, value: float | None) -> float | None:
        if value is None:
            return None
        out = float(value)
        if not math.isfinite(out):
            raise ValueError("envelope point absolute_pitch must be finite")
        return out


CLIP_VOCAL_CONTROL_LANES = ("pitch_cents", "dynamic", "air", "falsetto", "tension", "energy", "gender")


class VocalAutomation(BaseModel):
    """Continuous vocal performance automation lanes.

    Values are normalized [0, 1] (0.5 neutral) except pitch_cents (cents),
    volume (linear gain [0, 2]), and pan ([-1, 1]). Empty lanes keep auto mode.
    """

    pitch_cents: list[EnvelopePoint] = Field(default_factory=list)
    dynamic: list[EnvelopePoint] = Field(default_factory=list)
    air: list[EnvelopePoint] = Field(default_factory=list)
    falsetto: list[EnvelopePoint] = Field(default_factory=list)
    tension: list[EnvelopePoint] = Field(default_factory=list)
    energy: list[EnvelopePoint] = Field(default_factory=list)
    gender: list[EnvelopePoint] = Field(default_factory=list)
    volume: list[EnvelopePoint] = Field(default_factory=list)
    pan: list[EnvelopePoint] = Field(default_factory=list)

    @field_validator("dynamic", "air", "falsetto", "tension", "energy", "gender")
    @classmethod
    def expression_points_are_unit_normalized(cls, points: list[EnvelopePoint], info) -> list[EnvelopePoint]:
        for point in points:
            if not math.isfinite(float(point.value)) or not 0.0 <= float(point.value) <= 1.0:
                raise ValueError(f"{info.field_name} automation values must be finite and normalized in [0, 1]")
        return points

    @field_validator("volume")
    @classmethod
    def volume_points_are_track_gain(cls, points: list[EnvelopePoint]) -> list[EnvelopePoint]:
        for point in points:
            if not math.isfinite(float(point.value)) or not 0.0 <= float(point.value) <= 2.0:
                raise ValueError("volume automation values must be finite linear gain in [0, 2]")
        return points

    @field_validator("pan")
    @classmethod
    def pan_points_are_normalized(cls, points: list[EnvelopePoint]) -> list[EnvelopePoint]:
        for point in points:
            if not math.isfinite(float(point.value)) or not -1.0 <= float(point.value) <= 1.0:
                raise ValueError("pan automation values must be finite and normalized in [-1, 1]")
        return points


class EQ3Band(BaseModel):
    frequency_hz: float = Field(gt=0.0)
    gain_db: float = 0.0
    q: float = Field(default=0.707, gt=0.0)

    @field_validator("frequency_hz")
    @classmethod
    def frequency_in_audio_range(cls, value: float) -> float:
        if not 20.0 <= float(value) <= 20000.0:
            raise ValueError("EQ3 frequency must be within 20–20000 Hz")
        return float(value)

    @field_validator("gain_db")
    @classmethod
    def gain_in_safe_range(cls, value: float) -> float:
        if not -24.0 <= float(value) <= 24.0:
            raise ValueError("EQ3 gain must be within ±24 dB")
        return float(value)

    @field_validator("q")
    @classmethod
    def q_in_stable_range(cls, value: float) -> float:
        if not 0.1 <= float(value) <= 18.0:
            raise ValueError("EQ3 Q must be within 0.1–18")
        return float(value)


class EQ3Settings(BaseModel):
    low: EQ3Band = Field(default_factory=lambda: EQ3Band(frequency_hz=200.0, gain_db=0.0, q=0.707))
    mid: EQ3Band = Field(default_factory=lambda: EQ3Band(frequency_hz=1000.0, gain_db=0.0, q=0.9))
    high: EQ3Band = Field(default_factory=lambda: EQ3Band(frequency_hz=6000.0, gain_db=0.0, q=0.707))


class CompressorSettings(BaseModel):
    threshold_db: float = -18.0
    ratio: float = 3.0
    attack_ms: float = 12.0
    release_ms: float = 180.0
    makeup_db: float = 0.0
    # ACE documents no knee control. Keep a fixed moderate knee so playback/export
    # behavior is explicit instead of pretending proprietary internal curves are known.
    knee_db: float = 12.0

    @field_validator("threshold_db")
    @classmethod
    def threshold_in_range(cls, value: float) -> float:
        if not -60.0 <= float(value) <= 0.0:
            raise ValueError("compressor threshold must be within -60–0 dB")
        return float(value)

    @field_validator("ratio")
    @classmethod
    def ratio_in_range(cls, value: float) -> float:
        if not 1.0 <= float(value) <= 20.0:
            raise ValueError("compressor ratio must be within 1–20:1")
        return float(value)

    @field_validator("attack_ms")
    @classmethod
    def attack_in_range(cls, value: float) -> float:
        if not 0.1 <= float(value) <= 250.0:
            raise ValueError("compressor attack must be within 0.1–250 ms")
        return float(value)

    @field_validator("release_ms")
    @classmethod
    def release_in_range(cls, value: float) -> float:
        if not 10.0 <= float(value) <= 1000.0:
            raise ValueError("compressor release must be within 10–1000 ms")
        return float(value)

    @field_validator("makeup_db")
    @classmethod
    def makeup_in_range(cls, value: float) -> float:
        if not 0.0 <= float(value) <= 24.0:
            raise ValueError("compressor makeup gain must be within 0–24 dB")
        return float(value)

    @field_validator("knee_db")
    @classmethod
    def knee_in_range(cls, value: float) -> float:
        if not 0.0 <= float(value) <= 40.0:
            raise ValueError("compressor knee must be within 0–40 dB")
        return float(value)


class LimiterSettings(BaseModel):
    gain_db: float = 0.0
    ceiling_db: float = -0.3
    attack_ms: float = 1.0
    release_ms: float = 100.0

    @field_validator("gain_db")
    @classmethod
    def limiter_gain_in_range(cls, value: float) -> float:
        if not 0.0 <= float(value) <= 24.0:
            raise ValueError("limiter gain must be within 0–24 dB")
        return float(value)

    @field_validator("ceiling_db")
    @classmethod
    def limiter_ceiling_in_range(cls, value: float) -> float:
        if not -12.0 <= float(value) <= 0.0:
            raise ValueError("limiter ceiling must be within -12–0 dB")
        return float(value)

    @field_validator("attack_ms")
    @classmethod
    def limiter_attack_in_range(cls, value: float) -> float:
        if not 0.1 <= float(value) <= 30.0:
            raise ValueError("limiter attack must be within 0.1–30 ms")
        return float(value)

    @field_validator("release_ms")
    @classmethod
    def limiter_release_in_range(cls, value: float) -> float:
        if not 10.0 <= float(value) <= 1000.0:
            raise ValueError("limiter release must be within 10–1000 ms")
        return float(value)


class VocalEQSettings(BaseModel):
    preset: Literal["choir", "backing", "lead", "bright"] = "lead"


class DeEsserSettings(BaseModel):
    threshold_db: float = -30.0
    frequency_hz: float = 6000.0
    listen: bool = False

    @field_validator("threshold_db")
    @classmethod
    def deesser_threshold_in_range(cls, value: float) -> float:
        if not -60.0 <= float(value) <= 0.0:
            raise ValueError("de-esser threshold must be within -60–0 dB")
        return float(value)

    @field_validator("frequency_hz")
    @classmethod
    def deesser_frequency_in_range(cls, value: float) -> float:
        if not 2000.0 <= float(value) <= 12000.0:
            raise ValueError("de-esser crossover must be within 2000–12000 Hz")
        return float(value)


class ReverbSettings(BaseModel):
    preset: Literal["room", "hall", "church", "cinematic"] = "room"
    wet_percent: float = 20.0

    @field_validator("wet_percent")
    @classmethod
    def wet_in_range(cls, value: float) -> float:
        if not 0.0 <= float(value) <= 100.0:
            raise ValueError("reverb dry/wet must be within 0–100%")
        return float(value)


class SendRoute(BaseModel):
    """A post-fader stereo send from a source track or bus into a mixer bus."""

    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("send"))
    target_bus_id: str
    level: float = 0.0

    @field_validator("id")
    @classmethod
    def id_is_present(cls, value: str) -> str:
        send_id = str(value).strip()
        if not send_id:
            raise ValueError("send id must not be empty")
        if len(send_id) > 128:
            raise ValueError("send id is too long")
        return send_id

    @field_validator("target_bus_id")
    @classmethod
    def target_is_present(cls, value: str) -> str:
        target = str(value).strip()
        if not target:
            raise ValueError("send target bus id must not be empty")
        if len(target) > 128:
            raise ValueError("send target bus id is too long")
        return target

    @field_validator("level")
    @classmethod
    def level_is_bounded(cls, value: float) -> float:
        level = float(value)
        if not math.isfinite(level) or not 0.0 <= level <= 2.0:
            raise ValueError("send level must be finite and within [0, 2]")
        return level


PluginParameterScalar = float | int | bool | str


class ExternalPluginParameterMetadata(BaseModel):
    """Serializable public parameter metadata discovered from a native plugin."""

    name: str
    label: str = ""
    units: str = ""
    minimum: float | None = None
    maximum: float | None = None
    default_value: PluginParameterScalar | None = None
    default_raw_value: float | None = None
    step_size: float | None = None
    discrete: bool = False
    boolean: bool = False
    type: Literal["number", "boolean", "string"] = "number"
    options: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def parameter_name_is_bounded(cls, value: str) -> str:
        name = str(value).strip()
        if not name or len(name) > 128:
            raise ValueError("plugin parameter names must be 1-128 characters")
        return name

    @field_validator("label", "units")
    @classmethod
    def metadata_strings_are_bounded(cls, value: str) -> str:
        if len(str(value)) > 128:
            raise ValueError("plugin parameter metadata strings must be at most 128 characters")
        return str(value)

    @field_validator("minimum", "maximum", "default_raw_value", "step_size")
    @classmethod
    def numeric_metadata_is_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(float(value)):
            raise ValueError("plugin parameter numeric metadata must be finite")
        return value

    @field_validator("default_value")
    @classmethod
    def default_value_is_finite(cls, value: PluginParameterScalar | None) -> PluginParameterScalar | None:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
            raise ValueError("plugin parameter defaults must be finite")
        if isinstance(value, str) and len(value) > 256:
            raise ValueError("plugin parameter default strings must be at most 256 characters")
        return value

    @field_validator("options")
    @classmethod
    def options_are_bounded(cls, value: list[str]) -> list[str]:
        if len(value) > 128:
            raise ValueError("plugin parameter discrete options are limited to 128 entries")
        if any(len(str(item)) > 256 for item in value):
            raise ValueError("plugin parameter option strings must be at most 256 characters")
        return [str(item) for item in value]

    @model_validator(mode="after")
    def numeric_range_is_coherent(self):
        if self.minimum is not None and self.maximum is not None and float(self.minimum) > float(self.maximum):
            raise ValueError("plugin parameter minimum must not exceed maximum")
        if self.step_size is not None and float(self.step_size) < 0:
            raise ValueError("plugin parameter step size must be nonnegative")
        return self


class ExternalPluginSettings(BaseModel):
    """Durable static snapshot for one native effect-plugin insert.

    The path is intentionally persisted even when the plugin is temporarily absent so
    projects can be opened and inspected honestly; loading/producing audio validates
    existence at render time rather than silently dropping the insert.
    """

    path: str
    format: Literal["vst3", "audio_unit"]
    name: str
    plugin_name: str = ""
    kind: Literal["effect", "instrument", "unknown"] = "effect"
    vendor: str = ""
    category: str = ""
    version: str = ""
    parameters: dict[str, PluginParameterScalar] = Field(default_factory=dict)
    parameter_metadata: list[ExternalPluginParameterMetadata] = Field(default_factory=list)

    @field_validator("path")
    @classmethod
    def plugin_path_is_filesystem_path(cls, value: str) -> str:
        path = str(value).strip()
        if not path or len(path) > 1024 or "\x00" in path or "://" in path:
            raise ValueError("plugin path must be a bounded local filesystem path")
        return path

    @field_validator("name")
    @classmethod
    def plugin_name_is_present(cls, value: str) -> str:
        name = str(value).strip()
        if not name or len(name) > 256:
            raise ValueError("plugin name must be 1-256 characters")
        return name

    @field_validator("plugin_name", "vendor", "category", "version")
    @classmethod
    def identity_strings_are_bounded(cls, value: str) -> str:
        if len(str(value)) > 256:
            raise ValueError("plugin identity strings must be at most 256 characters")
        return str(value)

    @field_validator("parameters")
    @classmethod
    def parameter_snapshot_is_bounded(cls, value: dict[str, PluginParameterScalar]) -> dict[str, PluginParameterScalar]:
        if len(value) > 512:
            raise ValueError("plugin parameter snapshots are limited to 512 entries")
        for key, item in value.items():
            if not str(key).strip() or len(str(key)) > 128:
                raise ValueError("plugin parameter snapshot keys must be 1-128 characters")
            if isinstance(item, (int, float)) and not isinstance(item, bool) and not math.isfinite(float(item)):
                raise ValueError("plugin parameter snapshot values must be finite")
            if isinstance(item, str) and len(item) > 256:
                raise ValueError("plugin parameter snapshot strings must be at most 256 characters")
        return value

    @field_validator("parameter_metadata")
    @classmethod
    def parameter_metadata_is_bounded(cls, value: list[ExternalPluginParameterMetadata]) -> list[ExternalPluginParameterMetadata]:
        if len(value) > 512:
            raise ValueError("plugin parameter metadata is limited to 512 entries")
        names = [item.name for item in value]
        if len(names) != len(set(names)):
            raise ValueError("plugin parameter metadata names must be unique")
        return value

    @model_validator(mode="after")
    def parameter_snapshot_matches_declared_metadata(self):
        metadata = {item.name: item for item in self.parameter_metadata}
        for name, value in self.parameters.items():
            parameter = metadata.get(name)
            if parameter is None:
                continue
            if parameter.boolean or parameter.type == "boolean":
                if not isinstance(value, bool):
                    raise ValueError(f"plugin parameter {name} must be boolean")
            elif parameter.type == "string" or (parameter.options and isinstance(value, str)):
                if not isinstance(value, str):
                    raise ValueError(f"plugin parameter {name} must be a string option")
                if parameter.options and value not in parameter.options:
                    raise ValueError(f"plugin parameter {name} must be one of its discrete options")
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"plugin parameter {name} must be numeric")
                if not math.isfinite(float(value)):
                    raise ValueError(f"plugin parameter {name} must be finite")
                if parameter.minimum is not None and float(value) < parameter.minimum - 1e-9:
                    raise ValueError(f"plugin parameter {name} is below its valid range")
                if parameter.maximum is not None and float(value) > parameter.maximum + 1e-9:
                    raise ValueError(f"plugin parameter {name} is above its valid range")
                if parameter.discrete and parameter.options:
                    numeric_options = []
                    options_are_numeric = True
                    for option in parameter.options:
                        try:
                            numeric_options.append(float(option))
                        except (TypeError, ValueError):
                            options_are_numeric = False
                            break
                    if options_are_numeric and numeric_options and not any(abs(float(value) - option) <= 1e-9 for option in numeric_options):
                        raise ValueError(f"plugin parameter {name} must be one of its discrete numeric options")
        return self


class EffectInstance(BaseModel):
    id: str = Field(default_factory=lambda: new_id("fx"))
    type: Literal["eq3", "vocal_compressor", "studio_reverb", "vocal_deesser", "vocal_eq", "master_limiter", "external_plugin"] = "eq3"
    active: bool = True
    bypassed: bool = False
    eq3: EQ3Settings | None = None
    vocal_compressor: CompressorSettings | None = None
    studio_reverb: ReverbSettings | None = None
    vocal_deesser: DeEsserSettings | None = None
    vocal_eq: VocalEQSettings | None = None
    master_limiter: LimiterSettings | None = None
    external_plugin: ExternalPluginSettings | None = None

    @model_validator(mode="after")
    def settings_match_type(self):
        if self.type == "eq3" and self.eq3 is None:
            self.eq3 = EQ3Settings()
        if self.type == "vocal_compressor" and self.vocal_compressor is None:
            self.vocal_compressor = CompressorSettings()
        if self.type == "studio_reverb" and self.studio_reverb is None:
            self.studio_reverb = ReverbSettings()
        if self.type == "vocal_deesser" and self.vocal_deesser is None:
            self.vocal_deesser = DeEsserSettings()
        if self.type == "vocal_eq" and self.vocal_eq is None:
            self.vocal_eq = VocalEQSettings()
        if self.type == "master_limiter" and self.master_limiter is None:
            self.master_limiter = LimiterSettings()
        if self.type == "external_plugin":
            if self.external_plugin is None:
                raise ValueError("external_plugin effects require external plugin settings")
            if self.external_plugin.kind != "effect":
                raise ValueError("only effect plugins can be mounted in audio insert chains; instrument plugins require separate MIDI routing")
        elif self.external_plugin is not None:
            raise ValueError("external plugin settings require the external_plugin effect type")
        return self


class Breath(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("br"))
    start_ticks: int
    duration_ticks: int = 120
    intensity: float = Field(default=1.0, ge=0.0, le=2.0)
    timbre: Literal["soft", "natural", "strong"] = "natural"

    @field_validator("start_ticks", "duration_ticks", mode="before")
    @classmethod
    def breath_ints_not_bool(cls, value: Any, info) -> Any:
        if isinstance(value, bool):
            raise ValueError(f"breath {info.field_name} must be an integer, not bool")
        return value

    @field_validator("start_ticks")
    @classmethod
    def breath_start_nonnegative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("breath start_ticks must be nonnegative")
        return value

    @field_validator("duration_ticks")
    @classmethod
    def breath_duration_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("breath duration_ticks must be positive")
        return value


class TimedLyric(BaseModel):
    text: str
    start: float = Field(ge=0)
    end: float = Field(gt=0)

    @field_validator("start", "end")
    @classmethod
    def timed_lyric_times_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"timed lyric {info.field_name} must be finite")
        return out

    @model_validator(mode="after")
    def timed_lyric_ordered(self) -> TimedLyric:
        if self.end < self.start:
            raise ValueError("timed lyric end must be greater than or equal to start")
        return self


class WarpMarker(BaseModel):
    id: str = Field(default_factory=lambda: new_id("warp"))
    # Seconds relative to the unwarped input crop and rendered output clip start.
    # Values outside the active crop/range may be negative after Set-as-clip-start;
    # they are preserved for editing continuity but ignored by playback rendering.
    source_seconds: float
    target_seconds: float
    # Musical output-graph position relative to the uncropped warped graph origin.
    # Seconds are a runtime/rendering representation; ticks are the durable musical reference.
    target_ticks: float | None = None

    @field_validator("source_seconds", "target_seconds")
    @classmethod
    def warp_marker_seconds_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"warp marker {info.field_name} must be finite")
        return out

    @field_validator("target_ticks")
    @classmethod
    def warp_marker_target_ticks_finite(cls, value: float | None) -> float | None:
        if value is None:
            return None
        out = float(value)
        if not math.isfinite(out):
            raise ValueError("warp marker target_ticks must be finite")
        return out


class AudioClip(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("clip"))
    path: str
    start_ticks: int = 0
    duration_ticks: int | None = None
    offset_ticks: int = Field(default=0, ge=0)
    fade_in_ticks: int = Field(default=0, ge=0)
    fade_out_ticks: int = Field(default=0, ge=0)
    gain_db: float = 0.0
    disabled: bool = False
    label: str = ""
    color: str | None = None
    transcribed_lyrics: list[TimedLyric] = Field(default_factory=list)
    analyzed_bpm: float | None = None
    beat_times: list[float] = Field(default_factory=list)
    downbeat_times: list[float] = Field(default_factory=list)
    processing_history: list[dict] = Field(default_factory=list)
    warp_active: bool = False
    warp_mode: str = "crisp"
    # Positive values slide the unwarped source later inside fixed clip bounds by
    # extracting an earlier zero-padded source window before marker warping.
    warp_slide_seconds: float = 0.0
    # Musical output-graph position of that slide. Seconds are runtime geometry;
    # ticks let the slide follow project tempo like other warp targets.
    warp_slide_ticks: float | None = None
    warp_markers: list[WarpMarker] = Field(default_factory=list)
    # Snapshot of the unwarped clip reference used to re-render proxy audio truthfully.
    warp_source: dict | None = None
    created_by_job_id: str | None = None
    updated_by_job_id: str | None = None

    @field_validator("start_ticks", "duration_ticks", "offset_ticks", "fade_in_ticks", "fade_out_ticks", mode="before")
    @classmethod
    def audio_clip_ints_not_bool(cls, value: Any, info) -> Any:
        if isinstance(value, bool):
            raise ValueError(f"audio clip {info.field_name} must be an integer, not bool")
        return value

    @field_validator("start_ticks")
    @classmethod
    def audio_clip_start_nonnegative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("audio clip start_ticks must be nonnegative")
        return value

    @field_validator("duration_ticks")
    @classmethod
    def audio_clip_duration_positive(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("audio clip duration_ticks must be positive")
        return value

    @field_validator("gain_db", "warp_slide_seconds")
    @classmethod
    def audio_clip_float_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"audio clip {info.field_name} must be finite")
        return out

    @field_validator("analyzed_bpm", "warp_slide_ticks")
    @classmethod
    def audio_clip_optional_float_finite(cls, value: float | None, info) -> float | None:
        if value is None:
            return None
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"audio clip {info.field_name} must be finite")
        return out

    @field_validator("beat_times", "downbeat_times")
    @classmethod
    def audio_clip_times_finite(cls, value: list[float], info) -> list[float]:
        out: list[float] = []
        for item in value:
            num = float(item)
            if not math.isfinite(num):
                raise ValueError(f"audio clip {info.field_name} values must be finite")
            out.append(num)
        return out

    @field_validator("color")
    @classmethod
    def valid_audio_clip_color(cls, value: str | None) -> str | None:
        return optional_hex_color(value)


MidiArticulation = Literal["smart", "general", "legato", "glissando", "pizzicato", "tremolo", "scoop", "arp-fall", "mute"]


class MidiNote(BaseModel):
    """A General MIDI note stored in clip-local ticks.

    Unlike vocal Note, this deliberately carries no lyrics/phonemes/vocal expression.
    AI-instrument tracks may use the bounded BDF Studio articulation subset; General MIDI
    conversion resets it because ACE documents instrument-specific payload loss.
    """

    id: str = Field(default_factory=lambda: new_id("midinote"))
    start_ticks: int = Field(ge=0)
    duration_ticks: int = Field(gt=0)
    pitch: int = Field(ge=0, le=127)
    velocity: int = Field(default=90, ge=1, le=127)
    articulation: MidiArticulation = "smart"

    @property
    def end_ticks(self) -> int:
        return self.start_ticks + self.duration_ticks


class MidiControlPoint(BaseModel):
    """A clip-local controller anchor.

    Keys are `pitch_bend`, `cc<0-127>`, or the AI-instrument `vibrato`/`brightness`/`volume`/`attack`
    expression-control lanes. Pitch-bend values use the standard signed 14-bit range;
    CC and expression-control values use 0–127. MIDI anchors are linearly interpolated
    in the editor and exported as discrete MIDI events; vibrato/brightness/volume/attack
    are project-local performance conditioning and are never exported as MIDI controllers.
    """

    id: str = Field(default_factory=lambda: new_id("midicc"))
    tick: int = Field(ge=0)
    value: int


class MidiClip(BaseModel):
    """A non-source/General MIDI clip.

    Notes are clip-local. If a clip is shortened, notes beyond the visible end remain
    in project data so re-extension can restore them; playback/export uses the visible
    intersection and cuts sustained notes at the clip boundary as an explicit BDF Studio
    interpretation because ACE does not document exact MIDI trim edge behavior.
    """

    id: str = Field(default_factory=lambda: new_id("midiclip"))
    name: str = "MIDI Clip"
    start_ticks: int = Field(ge=0)
    duration_ticks: int = Field(gt=0)
    notes: list[MidiNote] = Field(default_factory=list)
    controller_curves: dict[str, list[MidiControlPoint]] = Field(default_factory=dict)
    disabled: bool = False
    color: str | None = None
    fade_in_ticks: int = Field(default=0, ge=0)
    fade_out_ticks: int = Field(default=0, ge=0)

    @field_validator("color")
    @classmethod
    def valid_midi_clip_color(cls, value: str | None) -> str | None:
        return optional_hex_color(value)

    @model_validator(mode="after")
    def valid_controller_curves(self):
        for key, points in self.controller_curves.items():
            if key == "pitch_bend":
                low, high = -8192, 8191
            elif key in {"vibrato", "brightness", "volume", "attack"} or re.fullmatch(r"cc(?:[0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])", key or ""):
                low, high = 0, 127
            else:
                raise ValueError(f"unsupported MIDI controller curve key: {key}")
            for point in points:
                if point.value < low or point.value > high:
                    raise ValueError(f"{key} value {point.value} outside {low}..{high}")
            points.sort(key=lambda item: (item.tick, item.id))
        return self

    @property
    def end_ticks(self) -> int:
        return self.start_ticks + self.duration_ticks


class VocalClip(BaseModel):
    """Durable vocal MIDI clip boundary.

    Notes stay in absolute arrangement ticks for compatibility; `Note.clip_id` is
    the durable membership link. ACE does not document overlap/trim semantics, so
    this first integrity rule is explicit: non-empty clips expand to contain member
    notes, while empty user-created clips keep their length.
    """

    id: str = Field(default_factory=lambda: new_id("vocalclip"))
    name: str = "Vocal Clip"
    start_ticks: int = Field(ge=0)
    duration_ticks: int = Field(gt=0)
    disabled: bool = False
    color: str | None = None
    render_path: str | None = None
    render_revision: int = 0
    render_fingerprint: str | None = None
    render_preroll_seconds: float = Field(default=0.0, ge=0.0)
    # Vocal Control points owned by this durable clip. Ticks are absolute arrangement
    # ticks for compatibility with the existing track-global editor/render model.
    automation: VocalAutomation = Field(default_factory=VocalAutomation)

    @field_validator("color")
    @classmethod
    def valid_vocal_clip_color(cls, value: str | None) -> str | None:
        return optional_hex_color(value)

    @field_validator("render_preroll_seconds")
    @classmethod
    def valid_render_preroll_seconds(cls, value: float) -> float:
        preroll = float(value)
        if not math.isfinite(preroll):
            raise ValueError("render_preroll_seconds must be finite")
        return preroll

    @property
    def end_ticks(self) -> int:
        return self.start_ticks + self.duration_ticks


class UnisonVoice(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("unisonvoice"))
    voice_id: str = "zero-shot-reference"
    reference_voice_path: str | None = None
    gain: float = Field(default=1.0, ge=0.0, le=2.0, allow_inf_nan=False)


class InstrumentUnisonLayer(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("instrumentlayer"))
    instrument_name: str = "violin"
    gain: float = Field(default=1.0, ge=0.0, le=2.0, allow_inf_nan=False)


class FrozenTrackState(BaseModel):
    """Durable lightweight-render state for a frozen source track.

    The original score/clips remain in the normal track fields. `source_hash`
    locks those baked inputs while mixer/routing fields stay live; `context_hash`
    detects tempo/room-context changes that make the PCM cache stale.
    """

    audio_path: str
    audio_clip_id: str
    sample_rate: int = Field(default=48000, gt=0)
    duration_ticks: int = Field(gt=0)
    source_hash: str
    context_hash: str
    frozen_at: float = Field(default_factory=time.time)
    baked: list[str] = Field(default_factory=lambda: ["source_render", "room_effect", "insert_effects"])
    not_baked: list[str] = Field(default_factory=lambda: [
        "track_mute",
        "track_solo",
        "track_volume",
        "track_pan",
        "track_volume_pan_automation",
        "send_bus_master_processing",
    ])

    @field_validator("frozen_at")
    @classmethod
    def valid_frozen_at(cls, value: float) -> float:
        ts = float(value)
        if not math.isfinite(ts):
            raise ValueError("frozen_at must be finite")
        return ts


class Track(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("track"))
    name: str
    type: TrackType = TrackType.VOCAL
    color: str = "#7c5cff"
    voice_id: str = "zero-shot-reference"
    reference_voice_path: str | None = None
    unison_enabled: bool = False
    unison_offset_ms: float = Field(default=12.0, ge=0.0, le=50.0, allow_inf_nan=False)
    unison_spread: float = Field(default=0.5, ge=0.0, le=1.0, allow_inf_nan=False)
    unison_voices: list[UnisonVoice] = Field(default_factory=list)
    openutau_singer: str = ""
    openutau_phonemizer: str = ""
    language: str = "zh"
    notes: list[Note] = Field(default_factory=list)
    clips: list[AudioClip] = Field(default_factory=list)
    midi_clips: list[MidiClip] = Field(default_factory=list)
    vocal_clips: list[VocalClip] = Field(default_factory=list)
    automation: VocalAutomation = Field(default_factory=VocalAutomation)
    breaths: list[Breath] = Field(default_factory=list)
    mute: bool = False
    solo: bool = False
    volume: float = Field(default=0.8, ge=0.0, le=2.0, allow_inf_nan=False)
    pan: float = Field(default=0.0, ge=-1.0, le=1.0, allow_inf_nan=False)
    # Post-fader direct output target: exactly "master" or one Project.buses id.
    # Sends are additive post-insert/post-fader/post-pan stereo taps.
    output_target: str = "master"
    sends: list[SendRoute] = Field(default_factory=list)
    effects: list[EffectInstance] = Field(default_factory=list)
    midi_channel: int | None = Field(default=None, ge=0, le=15)
    midi_program: int | None = Field(default=None, ge=0, le=127)
    midi_input_device_id: str | None = None
    midi_input_device_name: str | None = None
    midi_input_channel: int | None = Field(default=None, ge=0, le=15)
    midi_input_mode: Literal["monophonic", "polyphonic"] = "monophonic"
    midi_monitor_enabled: bool = True
    instrument_name: str = ""
    instrument_backend: str = ""
    instrument_unison_enabled: bool = False
    instrument_unison_offset_ms: float = Field(default=12.0, ge=0.0, le=50.0, allow_inf_nan=False)
    instrument_unison_spread: float = Field(default=0.5, ge=0.0, le=1.0, allow_inf_nan=False)
    instrument_unison_layers: list[InstrumentUnisonLayer] = Field(default_factory=list)
    # ACE Room Effect marker position. Distance is normalized upward from the
    # dashed microphone line: 0 is close/dry, 1 is the farthest back wall.
    room_x: float = Field(default=0.0, ge=-1.0, le=1.0, allow_inf_nan=False)
    room_distance: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    created_by_job_id: str | None = None
    render_path: str | None = None
    render_revision: int = 0
    render_fingerprint: str | None = None
    vocal_render_mode: Literal["clip_local", "whole_track"] | None = None
    vocal_control_mode: Literal["auto", "score", "melody"] = "auto"
    vocal_pitch_shift: int = Field(default=0, ge=-12, le=12)
    vocal_auto_shift: bool = False
    vocal_engine: Literal["auto", "soulx", "diffsinger"] = "auto"
    diffsinger_voicebank_id: str = ""
    diffsinger_vocoder_id: str = ""
    diffsinger_speaker_mix: dict[str, float] = Field(default_factory=dict)
    diffsinger_steps: int = Field(default=20, ge=1, le=200)
    diffsinger_depth: float = Field(default=1.0, ge=0.0, le=1.0, allow_inf_nan=False)
    diffsinger_language: str = ""
    frozen: FrozenTrackState | None = None

    @field_validator("diffsinger_speaker_mix")
    @classmethod
    def valid_diffsinger_speaker_mix(cls, value: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for spk_name, weight in (value or {}).items():
            w = float(weight)
            if not math.isfinite(w) or w < 0.0:
                raise ValueError("diffsinger_speaker_mix weights must be finite and non-negative")
            key = str(spk_name).strip()
            if key:
                cleaned[key] = w
        return cleaned

    @model_validator(mode="after")
    def unison_invariants(self, info):
        if getattr(info, "field_name", None) is not None:
            return self
        if self.unison_enabled and not 1 <= len(self.unison_voices) <= 8:
            raise ValueError("enabled vocal unison requires 1-8 voices")
        if self.instrument_unison_enabled and not 1 <= len(self.instrument_unison_layers) <= 8:
            raise ValueError("enabled instrument unison requires 1-8 layers")
        return self

    def sorted_notes(self) -> list[Note]:
        return sorted(self.notes, key=lambda n: (n.start_ticks, n.pitch))

    def active_vocal_notes(self) -> list[Note]:
        """Notes in non-deactivated durable vocal clips; legacy orphan notes stay active."""
        disabled = {clip.id for clip in self.vocal_clips or [] if clip.disabled}
        return sorted((note for note in self.notes if note.clip_id not in disabled), key=lambda n: (n.start_ticks, n.pitch))

    def active_breaths(self):
        """Breaths whose start is outside deactivated vocal-clip spans (explicit BDF Studio interpretation)."""
        disabled_spans = [(int(clip.start_ticks), int(clip.start_ticks) + int(clip.duration_ticks)) for clip in self.vocal_clips or [] if clip.disabled]
        return [breath for breath in self.breaths if not any(start <= int(breath.start_ticks) < end for start, end in disabled_spans)]

    def active_vocal_lane(self, lane: str, *, copy_points: bool = False) -> list[EnvelopePoint]:
        """Return effective sounding points for a single Vocal Control lane without copying unused lanes."""
        base_points: list[EnvelopePoint] = getattr(self.automation, lane)
        clips = [c for c in (self.vocal_clips or ()) if not c.disabled]
        if not clips:
            if copy_points:
                return sorted((p.model_copy(deep=True) for p in base_points), key=lambda point: point.ticks)
            return sorted(base_points, key=lambda point: point.ticks) if len(base_points) > 1 else list(base_points)

        clips.sort(key=lambda item: (item.start_ticks, item.id))
        by_tick: dict[int, EnvelopePoint] = (
            {int(point.ticks): point.model_copy(deep=True) for point in base_points}
            if copy_points
            else {int(point.ticks): point for point in base_points}
        )
        for clip in clips:
            clip_start = int(clip.start_ticks)
            clip_end = clip_start + int(clip.duration_ticks)
            for point in getattr(clip.automation, lane):
                t = int(point.ticks)
                if clip_start <= t <= clip_end:
                    by_tick[t] = point.model_copy(deep=True) if copy_points else point
        return sorted(by_tick.values(), key=lambda point: point.ticks)

    def active_vocal_automation(self, *, copy_points: bool = True) -> VocalAutomation:
        """Effective sounding Vocal Control lanes.

        Track-level lanes are legacy/orphan ownership. Clip-owned points sound only
        while their owning clip is active and the point remains inside that clip's
        current shell; this explicit boundary avoids hidden automation leaking into
        neighboring clips after resize/split.
        """
        # Copy only non-clip lanes up front instead of deepcopying all 7 lanes twice.
        lane_set = set(CLIP_VOCAL_CONTROL_LANES)
        init_kwargs: dict[str, object] = {}
        for field_name in VocalAutomation.model_fields:
            if field_name in lane_set:
                init_kwargs[field_name] = self.active_vocal_lane(field_name, copy_points=copy_points)
            else:
                raw_val = getattr(self.automation, field_name)
                if copy_points and isinstance(raw_val, list):
                    init_kwargs[field_name] = [item.model_copy(deep=True) if hasattr(item, "model_copy") else item for item in raw_val]
                else:
                    init_kwargs[field_name] = list(raw_val) if isinstance(raw_val, list) else raw_val
        return VocalAutomation.model_construct(**init_kwargs)

    @field_validator("output_target")
    @classmethod
    def output_target_is_present(cls, value: str) -> str:
        target = str(value).strip()
        if not target:
            raise ValueError("track output target must not be empty")
        if len(target) > 128:
            raise ValueError("track output target is too long")
        return target

    def add_note(self, note: Note) -> Note:
        self.notes.append(note)
        self.notes.sort(key=lambda n: (n.start_ticks, n.pitch))
        return note

    def delete_note(self, note_id: str) -> bool:
        before = len(self.notes)
        self.notes = [n for n in self.notes if n.id != note_id]
        return len(self.notes) != before

    def note(self, note_id: str) -> Note:
        for note in self.notes:
            if note.id == note_id:
                return note
        raise KeyError(f"note not found: {note_id}")


class BusTrack(BaseModel):
    """A mixer-only summing bus in the project routing DAG.

    Buses deliberately do not carry arrangement clips, notes, instruments, input
    monitoring, or room-effect state. They are processing/routing nodes only.
    """

    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("bus"))
    type: Literal["bus"] = "bus"
    name: str = "Bus"
    color: str = "#3aa98f"
    mute: bool = False
    volume: float = 1.0
    pan: float = 0.0
    effects: list[EffectInstance] = Field(default_factory=list)
    output_target: str = "master"
    sends: list[SendRoute] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def name_is_present(cls, value: str) -> str:
        name = str(value).strip()
        if not name:
            raise ValueError("bus name must not be empty")
        if len(name) > 96:
            raise ValueError("bus name must be at most 96 characters")
        return name

    @field_validator("color")
    @classmethod
    def valid_bus_color(cls, value: str) -> str:
        color = str(value).strip().lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", color):
            raise ValueError("bus color must be a #RRGGBB hex color")
        return color

    @field_validator("volume")
    @classmethod
    def volume_is_bounded(cls, value: float) -> float:
        volume = float(value)
        if not math.isfinite(volume) or not 0.0 <= volume <= 2.0:
            raise ValueError("bus volume must be finite and within [0, 2]")
        return volume

    @field_validator("pan")
    @classmethod
    def pan_is_bounded(cls, value: float) -> float:
        pan = float(value)
        if not math.isfinite(pan) or not -1.0 <= pan <= 1.0:
            raise ValueError("bus pan must be finite and within [-1, 1]")
        return pan

    @field_validator("output_target")
    @classmethod
    def output_target_is_present(cls, value: str) -> str:
        target = str(value).strip()
        if not target:
            raise ValueError("bus output target must not be empty")
        if len(target) > 128:
            raise ValueError("bus output target is too long")
        return target


def ensure_track_vocal_clip_integrity(
    track: Track,
    ppq: int = PPQ,
    *,
    prefer_track_points: bool = False,
) -> None:
    """Assign durable vocal-clip membership and keep clip bounds truthful.

    Legacy projects predate vocal clips and use track-global notes. For migration only,
    contiguous/near-contiguous notes are grouped with the same <=2-beat heuristic that
    the old arrangement pseudo-clip view used. This is a compatibility migration, not
    a claim about ACE's undocumented grouping semantics.
    """
    if track.type != TrackType.VOCAL:
        return
    clips = list(track.vocal_clips or [])
    clip_ids = {clip.id for clip in clips}
    orphans: list[Note] = []
    for note in sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch, item.id)):
        if note.clip_id in clip_ids:
            continue
        # Prefer clips that fully contain the note; fall back to start-containing clip only if
        # expanding it would not collide with any neighboring vocal clip shell.
        fully_containing = [clip for clip in clips if clip.start_ticks <= note.start_ticks and note.end_ticks <= clip.end_ticks]
        if fully_containing:
            note.clip_id = fully_containing[-1].id
            continue
        start_containing = [clip for clip in clips if clip.start_ticks <= note.start_ticks < clip.end_ticks]
        assigned = False
        for candidate in reversed(start_containing):
            cand_start = min(candidate.start_ticks, note.start_ticks)
            cand_end = max(candidate.end_ticks, note.end_ticks)
            if not any(
                other.id != candidate.id and cand_start < other.end_ticks and cand_end > other.start_ticks
                for other in clips
            ):
                note.clip_id = candidate.id
                assigned = True
                break
        if not assigned:
            # If an orphan note overlaps a completely empty clip shell (no member notes and no
            # clip-owned automation), adopt that empty shell if expanding it causes no overlap.
            overlapping_empty = [
                clip
                for clip in clips
                if note.start_ticks < clip.end_ticks
                and note.end_ticks > clip.start_ticks
                and not any(other_note.clip_id == clip.id for other_note in track.notes)
                and not any(getattr(clip.automation, lane) for lane in CLIP_VOCAL_CONTROL_LANES)
            ]
            for candidate in reversed(overlapping_empty):
                cand_start = min(candidate.start_ticks, note.start_ticks)
                cand_end = max(candidate.end_ticks, note.end_ticks)
                if not any(
                    other.id != candidate.id and cand_start < other.end_ticks and cand_end > other.start_ticks
                    for other in clips
                ):
                    note.clip_id = candidate.id
                    assigned = True
                    break
        if not assigned:
            note.clip_id = None
            orphans.append(note)

    groups: list[list[Note]] = []
    for note in orphans:
        if groups:
            previous_end = max(item.end_ticks for item in groups[-1])
            if note.start_ticks - previous_end <= ppq * 2:
                # Do not bridge across an existing vocal clip shell.
                bridged_start = min(item.start_ticks for item in groups[-1])
                bridged_end = max(previous_end, note.end_ticks)
                if not any(bridged_start < existing.end_ticks and bridged_end > existing.start_ticks for existing in clips):
                    groups[-1].append(note)
                    continue
        groups.append([note])
    for group in groups:
        start = min(note.start_ticks for note in group)
        end = max(note.end_ticks for note in group)
        # Never silently mint a vocal clip that overlaps an existing vocal clip shell.
        if any(start < existing.end_ticks and end > existing.start_ticks for existing in clips):
            raise ValueError("orphan vocal notes overlap an existing vocal clip shell")
        clip = VocalClip(name="Vocal Clip", start_ticks=start, duration_ticks=max(1, end - start))
        for note in group:
            note.clip_id = clip.id
        clips.append(clip)

    for clip in clips:
        members = [note for note in track.notes if note.clip_id == clip.id]
        if not members:
            continue
        start = min(clip.start_ticks, min(note.start_ticks for note in members))
        end = max(clip.end_ticks, max(note.end_ticks for note in members))
        if any(other.id != clip.id and start < other.end_ticks and end > other.start_ticks for other in clips):
            raise ValueError("note extends outside its vocal clip into an adjacent vocal clip")
        clip.start_ticks = start
        clip.duration_ticks = max(1, end - start)
    track.vocal_clips = sorted(clips, key=lambda item: (item.start_ticks, item.id))

    # Migrate legacy track-global Vocal Control points into the durable clip whose
    # shell contains each point. Points outside every clip intentionally remain
    # track-level legacy/orphan automation instead of being silently discarded.
    for lane in CLIP_VOCAL_CONTROL_LANES:
        remaining = []
        for point in list(getattr(track.automation, lane)):
            containing = [clip for clip in track.vocal_clips if int(clip.start_ticks) <= int(point.ticks) < int(clip.start_ticks) + int(clip.duration_ticks)]
            if containing:
                target = containing[-1]
                # Clip-local ownership is the newer explicit ownership layer. If a
                # legacy/orphan point lands at the same tick during migration or a
                # later paste, keep the clip-owned point authoritative unless
                # prefer_track_points overrides it from a track-level edit.
                lane_points = getattr(target.automation, lane)
                existing_idx = next((idx for idx, existing in enumerate(lane_points) if existing.ticks == point.ticks), None)
                if existing_idx is None:
                    lane_points.append(point.model_copy(deep=True))
                elif prefer_track_points:
                    lane_points[existing_idx] = point.model_copy(deep=True)
            else:
                remaining.append(point)
        setattr(track.automation, lane, remaining)
        for clip in track.vocal_clips:
            setattr(clip.automation, lane, sorted(getattr(clip.automation, lane), key=lambda point: point.ticks))


def ensure_vocal_clip_integrity(project: Project) -> None:
    for track in project.tracks:
        ensure_track_vocal_clip_integrity(track, project.ppq)


class TimeSignature(BaseModel):
    numerator: int = Field(default=4, ge=1, le=32)
    denominator: int = Field(default=4, ge=1, le=32)

    @field_validator("denominator")
    @classmethod
    def denominator_is_power_of_two(cls, value: int) -> int:
        if value & (value - 1):
            raise ValueError("time signature denominator must be a power of two")
        return value


class TimeSignaturePoint(BaseModel):
    """A signature marker addressed by measure index, not absolute ticks.

    Measure addresses remain stable when an earlier marker's length changes;
    absolute tick positions are derived through normalized_signature_map().
    Bar zero is represented canonically by Project.time_signature, so stored
    points are positive-bar section changes.
    """

    bar: int = Field(ge=1)
    numerator: int = Field(ge=1, le=32)
    denominator: int = Field(default=4, ge=1, le=32)

    @field_validator("denominator")
    @classmethod
    def denominator_is_power_of_two(cls, value: int) -> int:
        if value & (value - 1):
            raise ValueError("time signature denominator must be a power of two")
        return value


class TempoPoint(BaseModel):
    ticks: int = Field(default=0, ge=0)
    bpm: float = Field(default=120.0, ge=1.0, le=360.0)
    # `linear` means the tempo ramps into this point across the preceding segment.
    # Step remains the schema default for backward compatibility with pre-curve
    # projects; newly drawn lane points explicitly opt into ACE's linear default.
    curve: str = "step"
    # Optional midpoint tempo of a curved linear transition. ACE does not publish
    # its proprietary interpolation, so BDF Studio uses an explicit quadratic Bezier
    # approximation whose midpoint exactly matches this value.
    curve_mid_bpm: float | None = Field(default=None, ge=1.0, le=360.0)

    @field_validator("curve")
    @classmethod
    def supported_curve(cls, value: str) -> str:
        if value not in {"step", "linear"}:
            raise ValueError("tempo point curve must be 'step' or 'linear'")
        return value


class ChordEvent(BaseModel):
    id: str = Field(default_factory=lambda: new_id("chord"))
    # Musical position relative to the owning chord clip.
    start_ticks: int = Field(ge=0)
    duration_ticks: int = Field(gt=0)
    # Pitch class: C=0 through B=11.
    root: int = Field(ge=0, le=11)
    quality: str = "major"
    # Optional inversion bass pitch class; null means root position.
    bass_pc: int | None = Field(default=None, ge=0, le=11)


class ChordClip(BaseModel):
    id: str = Field(default_factory=lambda: new_id("chordclip"))
    start_ticks: int = Field(ge=0)
    # One progression cycle. Repeated loops use this exact length as documented.
    duration_ticks: int = Field(gt=0)
    chords: list[ChordEvent] = Field(default_factory=list)
    # Number of additional repetitions after the base progression; Loop+ creates 1.
    loop_count: int = Field(default=0, ge=0, le=128)


class ChordTrackState(BaseModel):
    visible: bool = True
    mute: bool = False
    volume: float = Field(default=0.8, ge=0.0, le=2.0)
    clips: list[ChordClip] = Field(default_factory=list)



class VideoClip(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("videoclip"))
    path: str
    start_ticks: int = Field(ge=0)
    offset_ticks: int = Field(default=0, ge=0)
    duration_ticks: int = Field(gt=0)
    fade_in_ticks: int = Field(default=0, ge=0)
    fade_out_ticks: int = Field(default=0, ge=0)
    gain_db: float = Field(default=0.0, ge=-60.0, le=12.0)
    scale: float = Field(default=1.0, ge=0.25, le=4.0)
    offset_x: float = Field(default=0.0, ge=-1.0, le=1.0)
    offset_y: float = Field(default=0.0, ge=-1.0, le=1.0)
    fade_in_ms: int = Field(default=0, ge=0, le=600000)
    fade_out_ms: int = Field(default=0, ge=0, le=600000)
    audio_detached: bool = False
    detached_clip_id: str | None = None
    duration_seconds: float = Field(default=0.0, ge=0.0)
    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    has_audio: bool = False
    label: str = ""

    @field_validator("scale", "offset_x", "offset_y", "duration_seconds")
    @classmethod
    def finite_transform_number(cls, value: float) -> float:
        if not math.isfinite(float(value)):
            raise ValueError("video transform values must be finite")
        return float(value)


class VideoTrackState(BaseModel):
    # ACE does not publish the initial visibility default. BDF Studio keeps the
    # specialized scoring lane hidden until shown or until a video is imported.
    visible: bool = False
    mute: bool = False
    solo: bool = False
    volume: float = Field(default=0.8, ge=0.0, le=2.0)
    clip: VideoClip | None = None


class Project(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=lambda: new_id("project"))
    schema_version: int = 1
    title: str = "Untitled BDF Studio Project"
    ppq: int = Field(default=PPQ, ge=1, le=96000)
    bpm: float = Field(default=120.0, ge=1.0, le=360.0)
    tempo_map: list[TempoPoint] = Field(default_factory=lambda: [TempoPoint()])
    time_signature: TimeSignature = Field(default_factory=TimeSignature)
    signature_map: list[TimeSignaturePoint] = Field(default_factory=list)
    chord_track: ChordTrackState = Field(default_factory=ChordTrackState)
    video_track: VideoTrackState = Field(default_factory=VideoTrackState)
    tracks: list[Track] = Field(default_factory=list)
    buses: list[BusTrack] = Field(default_factory=list)
    master_effects: list[EffectInstance] = Field(default_factory=list)
    room_size: Literal["studio_8", "choir_16", "church_30"] = "studio_8"
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)
    render_job_awareness: dict[str, float] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("created_at", "updated_at")
    @classmethod
    def project_timestamps_finite(cls, value: float, info) -> float:
        out = float(value)
        if not math.isfinite(out):
            raise ValueError(f"project {info.field_name} must be finite")
        return out

    @field_validator("render_job_awareness")
    @classmethod
    def render_job_awareness_finite(cls, value: dict[str, float]) -> dict[str, float]:
        out: dict[str, float] = {}
        for key, item in value.items():
            num = float(item)
            if not math.isfinite(num):
                raise ValueError("render_job_awareness values must be finite")
            out[key] = num
        return out

    def touch(self) -> None:
        now = time.time()
        self.updated_at = now if now > self.updated_at else self.updated_at + 1e-6

    def add_track(self, track: Track) -> Track:
        self.tracks.append(track)
        self.touch()
        return track

    def track(self, track_id: str) -> Track:
        for track in self.tracks:
            if track.id == track_id:
                return track
        raise KeyError(f"track not found: {track_id}")

    def add_bus(self, bus: BusTrack) -> BusTrack:
        self.buses.append(bus)
        self.touch()
        return bus

    def bus(self, bus_id: str) -> BusTrack:
        for bus in self.buses:
            if bus.id == bus_id:
                return bus
        raise KeyError(f"bus not found: {bus_id}")

    def vocal_tracks(self) -> list[Track]:
        return [track for track in self.tracks if track.type == TrackType.VOCAL]

    def duration_ticks(self) -> int:
        ends = [note.end_ticks for track in self.tracks for note in track.notes]
        for clip in self.chord_track.clips:
            ends.append(clip.start_ticks + clip.duration_ticks * (clip.loop_count + 1))
        if self.video_track.clip is not None:
            ends.append(self.video_track.clip.start_ticks + self.video_track.clip.duration_ticks)
        for track in self.tracks:
            for clip in track.clips:
                if clip.duration_ticks is not None:
                    ends.append(clip.start_ticks + clip.duration_ticks)
            for clip in track.midi_clips:
                ends.append(clip.end_ticks)
            for vclip in track.vocal_clips or []:
                ends.append(vclip.end_ticks)
                for lane_name in CLIP_VOCAL_CONTROL_LANES:
                    for point in getattr(vclip.automation, lane_name):
                        if int(point.ticks) > 0:
                            ends.append(int(point.ticks))
            for breath in track.breaths:
                ends.append(breath.start_ticks + breath.duration_ticks)
            for lane_name in VocalAutomation.model_fields:
                for point in getattr(track.automation, lane_name):
                    if int(point.ticks) > 0:
                        ends.append(int(point.ticks))
        return max(ends, default=self.ppq * 16)

    def beats_to_ticks(self, beats: float) -> int:
        return int(round(beats * self.ppq))

    def ticks_to_beats(self, ticks: float) -> float:
        return ticks / self.ppq

    def normalized_signature_map(self) -> list[TimeSignaturePoint]:
        """Return sorted measure-addressed signature markers including bar zero."""
        initial = TimeSignaturePoint.model_construct(
            bar=0,
            numerator=self.time_signature.numerator,
            denominator=self.time_signature.denominator,
        )
        deduped: dict[int, TimeSignaturePoint] = {}
        for point in self.signature_map or []:
            if point.bar > 0:
                deduped[int(point.bar)] = TimeSignaturePoint(bar=int(point.bar), numerator=point.numerator, denominator=point.denominator)
        return [initial] + [deduped[bar] for bar in sorted(deduped)]

    @staticmethod
    def _signature_bar_ticks(ppq: int, signature: TimeSignaturePoint) -> int:
        return max(1, int(round(ppq * 4 / signature.denominator * signature.numerator)))

    def signature_at_bar(self, bar: int) -> TimeSignaturePoint:
        active = self.normalized_signature_map()[0]
        for point in self.normalized_signature_map()[1:]:
            if bar < point.bar:
                break
            active = point
        return active

    def ticks_for_bar(self, bar: int) -> int:
        """Return the absolute tick at the start of a measure through variable meters."""
        bar = max(0, int(bar))
        points = self.normalized_signature_map()
        elapsed = 0
        current_bar = 0
        current = points[0]
        for point in points[1:]:
            if bar <= point.bar:
                break
            elapsed += (point.bar - current_bar) * self._signature_bar_ticks(self.ppq, current)
            current_bar = point.bar
            current = point
        return int(round(elapsed + (bar - current_bar) * self._signature_bar_ticks(self.ppq, current)))

    def bar_at_tick(self, ticks: float) -> int:
        """Return the zero-based measure containing an absolute musical tick."""
        if ticks <= 0:
            return 0
        points = self.normalized_signature_map()
        elapsed = 0
        current_bar = 0
        current = points[0]
        for point in points[1:]:
            unit = self._signature_bar_ticks(self.ppq, current)
            segment_ticks = (point.bar - current_bar) * unit
            if ticks < elapsed + segment_ticks:
                return int(current_bar + math.floor((ticks - elapsed) / unit))
            elapsed += segment_ticks
            current_bar = point.bar
            current = point
        unit = self._signature_bar_ticks(self.ppq, current)
        return int(current_bar + math.floor((ticks - elapsed) / unit))

    def signature_at_tick(self, ticks: float) -> TimeSignaturePoint:
        return self.signature_at_bar(self.bar_at_tick(ticks))

    def beat_unit_ticks_at(self, ticks: float) -> float:
        signature = self.signature_at_tick(ticks)
        return self.ppq * 4 / signature.denominator

    def bar_ticks_at(self, ticks: float) -> int:
        signature = self.signature_at_tick(ticks)
        return self._signature_bar_ticks(self.ppq, signature)

    def measure_position(self, ticks: float) -> tuple[int, int, int]:
        """Return one-based bar/beat/subdivision position through variable meters."""
        tick = max(0.0, float(ticks))
        bar_index = self.bar_at_tick(tick)
        signature = self.signature_at_bar(bar_index)
        bar_start = self.ticks_for_bar(bar_index)
        unit = self.ppq * 4 / signature.denominator
        within = max(0.0, tick - bar_start)
        beat_index = min(signature.numerator - 1, int(math.floor(within / unit)))
        subdivision = int(math.floor((within - beat_index * unit) / max(1e-9, unit / 4))) + 1
        return bar_index + 1, beat_index + 1, min(4, max(1, subdivision))

    def normalized_tempo_map(self) -> list[TempoPoint]:
        """Return sorted tempo points with a deterministic anchor at tick zero."""
        points = sorted((point for point in (self.tempo_map or []) if point.ticks > 0), key=lambda point: point.ticks)
        deduped: list[TempoPoint] = []
        for point in points:
            bpm = min(360.0, max(1.0, float(point.bpm)))
            if deduped and deduped[-1].ticks == point.ticks:
                deduped[-1] = TempoPoint(ticks=int(point.ticks), bpm=bpm, curve=point.curve, curve_mid_bpm=point.curve_mid_bpm)
            else:
                deduped.append(TempoPoint(ticks=int(point.ticks), bpm=bpm, curve=point.curve, curve_mid_bpm=point.curve_mid_bpm))
        # Project.bpm is the editing surface's canonical tick-zero tempo. Later
        # tempo points automate after that anchor; this preserves existing projects
        # whose default tempo map was not updated when the BPM transport changed.
        return [TempoPoint(ticks=0, bpm=min(360.0, max(1.0, float(self.bpm))))] + deduped

    @staticmethod
    def _raw_curve_bpm_at(start_bpm: float, end_bpm: float, ratio: float, curve_mid_bpm: float) -> float:
        # Quadratic Bezier whose value at ratio 0.5 is exactly curve_mid_bpm.
        control = 2.0 * curve_mid_bpm - 0.5 * (start_bpm + end_bpm)
        control = min(360.0, max(1.0, control))
        curved = (1.0 - ratio) ** 2 * start_bpm + 2.0 * (1.0 - ratio) * ratio * control + ratio ** 2 * end_bpm
        return float(min(360.0, max(1.0, curved)))

    @staticmethod
    def _curve_bpm_at(start_bpm: float, end_bpm: float, ratio: float, curve_mid_bpm: float | None) -> float:
        ratio = max(0.0, min(1.0, ratio))
        linear = start_bpm + (end_bpm - start_bpm) * ratio
        if curve_mid_bpm is None:
            return float(linear)
        # The public curve is the same 64-piece linear approximation that timing
        # integrates, so BPM display/export and seconds conversion cannot diverge.
        pieces = 64
        position = ratio * pieces
        index = min(pieces - 1, int(math.floor(position)))
        local = position - index
        piece_start = Project._raw_curve_bpm_at(start_bpm, end_bpm, index / pieces, curve_mid_bpm)
        piece_end = Project._raw_curve_bpm_at(start_bpm, end_bpm, (index + 1) / pieces, curve_mid_bpm)
        return float(piece_start + (piece_end - piece_start) * local)

    def _linear_piece_seconds(self, tick_span: float, start_bpm: float, end_bpm: float) -> float:
        if tick_span == 0:
            return 0.0
        if abs(end_bpm - start_bpm) < 1e-9:
            return tick_span / self.ppq * 60.0 / start_bpm
        return (60.0 / self.ppq) * tick_span / (end_bpm - start_bpm) * math.log(end_bpm / start_bpm)

    def _segment_shape_seconds(self, start_ticks: float, end_ticks: float, start_bpm: float, end_bpm: float, linear: bool, curve_mid_bpm: float | None = None, start_ratio: float = 0.0, end_ratio: float = 1.0) -> float:
        full_span = end_ticks - start_ticks
        if full_span == 0 or end_ratio <= start_ratio:
            return 0.0
        if not linear:
            return full_span * (end_ratio - start_ratio) / self.ppq * 60.0 / start_bpm
        if curve_mid_bpm is None:
            ratio_span = end_ratio - start_ratio
            piece_start = start_bpm + (end_bpm - start_bpm) * start_ratio
            piece_end = start_bpm + (end_bpm - start_bpm) * end_ratio
            return self._linear_piece_seconds(full_span * ratio_span, piece_start, piece_end)
        # Integrate the explicit quadratic approximation as 64 fixed exactly integrated
        # linear pieces across the full segment. Partial ranges stay aligned to the
        # same global pieces so inversion is piecewise-exact.
        pieces = 64
        total = 0.0
        for index in range(pieces):
            piece_start_ratio = index / pieces
            piece_end_ratio = (index + 1) / pieces
            overlap_start = max(start_ratio, piece_start_ratio)
            overlap_end = min(end_ratio, piece_end_ratio)
            if overlap_end <= overlap_start:
                continue
            boundary_start = self._curve_bpm_at(start_bpm, end_bpm, piece_start_ratio, curve_mid_bpm)
            boundary_end = self._curve_bpm_at(start_bpm, end_bpm, piece_end_ratio, curve_mid_bpm)
            local_start = (overlap_start - piece_start_ratio) * pieces
            local_end = (overlap_end - piece_start_ratio) * pieces
            piece_start_bpm = boundary_start + (boundary_end - boundary_start) * local_start
            piece_end_bpm = boundary_start + (boundary_end - boundary_start) * local_end
            total += self._linear_piece_seconds(full_span * (overlap_end - overlap_start), piece_start_bpm, piece_end_bpm)
        return total

    def _segment_seconds(self, start_ticks: float, end_ticks: float, start_bpm: float, end_bpm: float, linear: bool, curve_mid_bpm: float | None = None) -> float:
        return self._segment_shape_seconds(start_ticks, end_ticks, start_bpm, end_bpm, linear, curve_mid_bpm)

    def _invert_linear_segment(self, seconds: float, start_ticks: float, end_ticks: float, start_bpm: float, end_bpm: float) -> float:
        span = end_ticks - start_ticks
        if abs(end_bpm - start_bpm) < 1e-9:
            return start_ticks + seconds * start_bpm / 60.0 * self.ppq
        # Invert the exact logarithmic integral of reciprocal linear BPM.
        bpm = start_bpm * math.exp(seconds * self.ppq / 60.0 * (end_bpm - start_bpm) / span)
        return start_ticks + span * (bpm - start_bpm) / (end_bpm - start_bpm)

    def _invert_curved_segment(self, seconds: float, start_ticks: float, end_ticks: float, start_bpm: float, end_bpm: float, curve_mid_bpm: float) -> float:
        pieces = 64
        full_span = end_ticks - start_ticks
        elapsed = 0.0
        previous_bpm = self._curve_bpm_at(start_bpm, end_bpm, 0.0, curve_mid_bpm)
        for index in range(1, pieces + 1):
            ratio = index / pieces
            bpm = self._curve_bpm_at(start_bpm, end_bpm, ratio, curve_mid_bpm)
            piece_seconds = self._linear_piece_seconds(full_span / pieces, previous_bpm, bpm)
            if seconds <= elapsed + piece_seconds + 1e-12:
                if abs(bpm - previous_bpm) < 1e-9:
                    offset = (seconds - elapsed) * previous_bpm / 60.0 * self.ppq
                else:
                    local_bpm = previous_bpm * math.exp((seconds - elapsed) * self.ppq / 60.0 * (bpm - previous_bpm) / (full_span / pieces))
                    offset = (full_span / pieces) * (local_bpm - previous_bpm) / (bpm - previous_bpm)
                return start_ticks + full_span * (index - 1) / pieces + offset
            elapsed += piece_seconds
            previous_bpm = bpm
        return end_ticks

    def bpm_at(self, ticks: float) -> float:
        """Return active tempo, linearly interpolating across ramp segments."""
        points = self.normalized_tempo_map()
        if ticks <= points[0].ticks:
            return points[0].bpm
        for index, point in enumerate(points[1:], 1):
            if ticks <= point.ticks:
                previous = points[index - 1]
                if ticks < point.ticks:
                    if point.curve == "linear" and point.ticks > previous.ticks:
                        ratio = (ticks - previous.ticks) / (point.ticks - previous.ticks)
                        return self._curve_bpm_at(previous.bpm, point.bpm, ratio, point.curve_mid_bpm)
                    return float(previous.bpm)
                return float(point.bpm)
        return float(points[-1].bpm)

    def ticks_to_seconds(self, ticks: float) -> float:
        """Convert absolute musical ticks to seconds through step/linear tempo segments."""
        points = self.normalized_tempo_map()
        first = points[0]
        if ticks <= first.ticks:
            return (ticks - first.ticks) / self.ppq * 60.0 / first.bpm
        elapsed = 0.0
        previous = first
        for point in points[1:]:
            if ticks <= point.ticks:
                if point.curve == "linear":
                    ratio = (ticks - previous.ticks) / max(1e-9, point.ticks - previous.ticks)
                    return elapsed + self._segment_shape_seconds(previous.ticks, point.ticks, previous.bpm, point.bpm, True, point.curve_mid_bpm, 0.0, ratio)
                return elapsed + (ticks - previous.ticks) / self.ppq * 60.0 / previous.bpm
            elapsed += self._segment_seconds(previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve == "linear", point.curve_mid_bpm)
            previous = point
        return elapsed + (ticks - previous.ticks) / self.ppq * 60.0 / previous.bpm

    def seconds_to_ticks_float(self, seconds: float) -> float:
        """Invert absolute seconds through step/linear tempo segments without rounding."""
        points = self.normalized_tempo_map()
        first = points[0]
        if seconds <= 0.0:
            return first.ticks + seconds * first.bpm / 60.0 * self.ppq
        elapsed = 0.0
        previous = first
        for point in points[1:]:
            segment_seconds = self._segment_seconds(previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve == "linear", point.curve_mid_bpm)
            if seconds <= elapsed + segment_seconds:
                if point.curve == "linear":
                    if point.curve_mid_bpm is None:
                        return float(self._invert_linear_segment(seconds - elapsed, previous.ticks, point.ticks, previous.bpm, point.bpm))
                    return float(self._invert_curved_segment(seconds - elapsed, previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve_mid_bpm))
                return previous.ticks + (seconds - elapsed) * previous.bpm / 60.0 * self.ppq
            elapsed += segment_seconds
            previous = point
        return previous.ticks + (seconds - elapsed) * previous.bpm / 60.0 * self.ppq

    def seconds_to_ticks(self, seconds: float) -> int:
        return int(round(self.seconds_to_ticks_float(seconds)))

    def seconds_between_ticks(self, start_ticks: float, end_ticks: float) -> float:
        return self.ticks_to_seconds(end_ticks) - self.ticks_to_seconds(start_ticks)

    def tick_duration_seconds(self, start_ticks: float, duration_ticks: float) -> float:
        return self.seconds_between_ticks(start_ticks, start_ticks + duration_ticks)

    def seconds_to_ticks_from(self, start_ticks: float, seconds: float) -> int:
        """Convert a duration in seconds starting at a timeline position into ticks."""
        start_seconds = self.ticks_to_seconds(start_ticks)
        return int(round(self.seconds_to_ticks_float(start_seconds + seconds) - start_ticks))

    def dump_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False, indent=2, allow_nan=False)

    @classmethod
    def load_json(cls, text: str) -> Project:
        from bdf_studio.core.routing import validate_project_routing

        project = cls.model_validate_json(text)
        ensure_vocal_clip_integrity(project)
        validate_project_routing(project)
        return project

    def save(self, path: Path) -> None:
        """Persist project JSON atomically so concurrent readers never see partial writes."""
        import os
        import tempfile

        from bdf_studio.core.routing import validate_project_routing

        ensure_vocal_clip_integrity(self)
        validate_project_routing(self)
        from bdf_studio.core.freeze import validate_frozen_tracks

        validate_frozen_tracks(self)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.dump_json() + "\n"
        temporary_name = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as handle:
                temporary_name = handle.name
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            from bdf_studio.core.platform_utils import atomic_replace

            atomic_replace(Path(temporary_name), path)
        finally:
            if temporary_name and os.path.exists(temporary_name):
                os.unlink(temporary_name)

    @classmethod
    def load(cls, path: Path) -> Project:
        from bdf_studio.core.platform_utils import read_text_shared

        return cls.load_json(read_text_shared(path, encoding="utf-8"))


class RenderJobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


class RenderJob(BaseModel):
    id: str = Field(default_factory=lambda: new_id("job"))
    project_id: str
    track_id: str | None = None
    mode: RenderMode
    status: RenderJobStatus = RenderJobStatus.QUEUED
    progress: float = 0.0
    clip_progress: dict[str, float] = Field(default_factory=dict)
    message: str = "queued"
    output_path: str | None = None
    diagnostic_path: str | None = None
    acoustic_metrics_path: str | None = None
    acoustic_metrics: dict | None = None
    stage_timings_ms: dict[str, float] = Field(default_factory=dict)
    created_at: float = Field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    engine: str | None = None
    fixture: bool = False
    source_audio: str | None = None
    reference_voice: str | None = None
    caption: str = ""
    lyrics: str = ""
    start_s: float | None = None
    end_s: float | None = None
    clip_id: str | None = None
    source_start_s: float | None = None
    source_end_s: float | None = None
    arrangement_start_ticks: int | None = None
    duration_seconds: float | None = None
    music_track_classes: list[str] = Field(default_factory=list)
    music_track: str = ""
    cover_strength: float | None = None
    repaint_strength: float | None = None
    sound_pitch_shift: float = 0.0
    sound_loudness: float = 1.0
    speech_voice: str = ""
    speech_voices: list[str] = Field(default_factory=list)
    speech_rows: list[dict] = Field(default_factory=list)
    speech_speed: float = 1.0
    speech_pitch: float = 0.0
    speech_loudness: float = 1.0
    pitch_shift: int = 0
    auto_shift: bool = False
    custom_instrument: str = ""
    use_full_project_context: bool = False
    candidate_group_id: str = ""
    candidate_index: int = 0
    add_layer_adopted_clip_id: str | None = None
    enhance_key: str = ""
    enhance_key_confidence: float = 0.0
    enhance_key_source: str = ""
    enhance_bpm: int = 0
    enhance_source_snapshot: dict = Field(default_factory=dict)
    enhance_adopted_clip_id: str | None = None
    enhance_placement: str = ""
    sound_loop_ready: bool = False
    sound_loop_crossfade_ms: float = 0.0
    sound_loop_beats: int = 0
    music_backend: Literal["auto", "acestep", "flash"] = "auto"
    auto_extract_vocal_midi: bool = False
    expression_mode: str = ""
    predicted_f0_path: str | None = None

    @field_validator("sound_loop_crossfade_ms")
    @classmethod
    def valid_sound_loop_crossfade_ms(cls, value: float) -> float:
        crossfade = float(value)
        if not math.isfinite(crossfade) or crossfade < 0.0:
            raise ValueError("sound_loop_crossfade_ms must be finite and non-negative")
        return crossfade

    @field_validator(
        "progress",
        "created_at",
        "finished_at",
        "start_s",
        "end_s",
        "source_start_s",
        "source_end_s",
        "duration_seconds",
        "cover_strength",
        "repaint_strength",
        "sound_pitch_shift",
        "sound_loudness",
        "speech_speed",
        "speech_pitch",
        "speech_loudness",
        "enhance_key_confidence",
    )
    @classmethod
    def valid_finite_job_floats(cls, value: float | None) -> float | None:
        if value is None:
            return None
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("render job numeric fields must be finite")
        return num

    @field_validator("clip_progress", "stage_timings_ms")
    @classmethod
    def valid_finite_job_float_maps(cls, value: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for key, item in (value or {}).items():
            num = float(item)
            if not math.isfinite(num):
                raise ValueError("render job numeric fields must be finite")
            cleaned[str(key)] = num
        return cleaned


def project_master_volume(project: Project) -> float:
    raw = (project.metadata or {}).get("master_volume", 1.0)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(value):
        return 1.0
    return max(0.0, min(2.0, value))


def set_project_room_size(project: Project, room_size: str) -> str:
    if room_size not in {"studio_8", "choir_16", "church_30"}:
        raise ValueError("room_size must be studio_8, choir_16, or church_30")
    project.room_size = room_size  # type: ignore[assignment]
    project.touch()
    return room_size


def set_project_master_volume(project: Project, volume: float) -> float:
    value = float(volume)
    if not math.isfinite(value) or value < 0.0 or value > 2.0:
        raise ValueError("master volume must be finite within 0.0–2.0")
    metadata = dict(project.metadata or {})
    metadata["master_volume"] = round(value, 4)
    project.metadata = metadata
    return metadata["master_volume"]


def project_to_yaml(project: Project) -> str:
    return yaml.safe_dump(project.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


def _normalized_media_path_key(value: str | None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    path = Path(text)
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        return str(path.resolve(strict=False))
    except OSError:
        return str(path)


def clear_orphaned_media_render_path(track: Track, candidate_paths: Iterable[str] | None = None) -> bool:
    """Clear stale track.render_path on clip-based media tracks when owning clips are gone or replaced."""
    if track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT} or not track.render_path:
        return False
    render_raw = str(track.render_path).strip()
    render_key = _normalized_media_path_key(render_raw)

    def _matches(path_value: str | None) -> bool:
        raw = str(path_value or "").strip()
        return bool(raw) and (raw == render_raw or _normalized_media_path_key(raw) == render_key)

    if candidate_paths is not None and not any(_matches(path_value) for path_value in candidate_paths):
        return False
    if any(_matches(clip.path) for clip in track.clips):
        return False
    track.render_path = None
    return True
