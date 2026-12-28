"""Durable lyric-video (MV) scene settings.

The scene is the small, user/agent-editable description of how a lyric video should
look. It is stored in ``project.metadata["mv"]``. Everything derived from the music
(lines, beats, energy, palette) lives in :mod:`bdf_studio.core.mv_timeline` and is
never persisted.
"""
from __future__ import annotations

import random
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from bdf_studio.core.models import Project

MV_SCENE_VERSION = 1
MV_METADATA_KEY = "mv"
LEGACY_KARAOKE_KEY = "karaoke_style"

Archetype = Literal["cover_lyrics", "cinema", "vinyl", "kinetic", "portrait", "visualizer", "score", "cassette"]
MV_ARCHETYPES: tuple[str, ...] = ("cover_lyrics", "cinema", "vinyl", "kinetic", "portrait", "visualizer", "score", "cassette")
MV_BACKGROUNDS: tuple[str, ...] = ("auto", "cover_blur", "fluid", "stardust", "rain", "grid", "media")
MV_LYRIC_STYLES: tuple[str, ...] = ("auto", "scroll", "focus", "subtitle", "kinetic")
MV_VISUALIZERS: tuple[str, ...] = ("auto", "none", "bars", "wave", "ring", "melody")
MV_PALETTES: tuple[str, ...] = ("auto", "cover", "dusk", "ocean", "forest", "ember", "sakura", "mono", "paper", "custom")
MV_FONTS: tuple[str, ...] = ("auto", "sans", "serif", "custom")
MV_FINISHES: tuple[str, ...] = ("auto", "clean", "film", "soft")

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class MvScene(BaseModel):
    """Validated MV scene. ``auto`` values resolve per archetype in the renderer.

    ``background`` and ``lyrics`` are accepted for older projects; every look now draws its own.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    version: int = MV_SCENE_VERSION
    archetype: Archetype = "cover_lyrics"
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    resolution: Literal["720p", "1080p", "1440p", "2160p"] = "1080p"
    fps: Literal[24, 25, 30, 60] = 30
    seed: int = Field(default=1, ge=0, le=2_147_483_647)
    intensity: Literal["calm", "groove", "stage"] = "groove"
    background: Literal["auto", "cover_blur", "fluid", "stardust", "rain", "grid", "media"] = "auto"
    lyrics: Literal["auto", "scroll", "focus", "subtitle", "kinetic"] = "auto"
    visualizer: Literal["auto", "none", "bars", "wave", "ring", "melody"] = "auto"
    palette: Literal["auto", "cover", "dusk", "ocean", "forest", "ember", "sakura", "mono", "paper", "custom"] = "auto"
    colors: list[str] = Field(default_factory=list, max_length=4)
    font: Literal["auto", "sans", "serif", "custom"] = "auto"
    font_family: str = Field(default="", max_length=80)
    finish: Literal["auto", "clean", "film", "soft"] = "auto"
    lyric_scale: float = Field(default=1.0, ge=0.7, le=1.4)
    show_title: bool = True
    title: str | None = Field(default=None, max_length=120)
    artist: str | None = Field(default=None, max_length=120)
    cover: str | None = Field(default=None, max_length=4096)
    background_media: str | None = Field(default=None, max_length=4096)

    @field_validator("version")
    @classmethod
    def _version(cls, value: int) -> int:
        if value != MV_SCENE_VERSION:
            raise ValueError(f"unsupported MV scene version {value}; expected {MV_SCENE_VERSION}")
        return value

    @field_validator("colors")
    @classmethod
    def _colors(cls, value: list[str]) -> list[str]:
        out = []
        for item in value:
            if not isinstance(item, str) or not _HEX.match(item):
                raise ValueError("MV colors must be #RRGGBB strings")
            out.append(item.lower())
        return out

    @field_validator("font_family", "title", "artist")
    @classmethod
    def _plain_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ord(ch) < 32 for ch in value):
            raise ValueError("MV text fields must not contain control characters")
        return value.strip()

    @field_validator("cover", "background_media")
    @classmethod
    def _path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if any(ord(ch) < 32 for ch in text):
            raise ValueError("MV asset paths must not contain control characters")
        return text


def default_scene_for(archetype: str = "cover_lyrics", seed: int | None = None) -> MvScene:
    aspect = "9:16" if archetype == "portrait" else "16:9"
    return MvScene(archetype=archetype, aspect=aspect, seed=seed if seed is not None else random.randint(1, 2_147_483_647))


def _legacy_scene(raw: dict[str, Any]) -> MvScene:
    """Map the retired karaoke_style metadata onto the closest new scene."""
    template = str(raw.get("scene_template") or "")
    archetype = {
        "minimal-focus": "cinema",
        "minimal-lyric-card": "cinema",
        "broadcast-clean": "cinema",
        "vinyl-spectrum": "vinyl",
        "vertical-karaoke": "portrait",
        "live-stage-pulse": "kinetic",
    }.get(template, "cover_lyrics")
    aspect = "9:16" if str(raw.get("aspect_ratio")) == "9:16" or archetype == "portrait" else "16:9"
    show_title = raw.get("show_title")
    return MvScene(archetype=archetype, aspect=aspect, show_title=show_title if isinstance(show_title, bool) else True)


def project_mv_scene(project: Project) -> MvScene:
    """Return the stored scene, migrating legacy karaoke metadata on read."""
    metadata = project.metadata or {}
    raw = metadata.get(MV_METADATA_KEY)
    if isinstance(raw, dict):
        try:
            return MvScene.model_validate(raw)
        except ValidationError:
            pass
    legacy = metadata.get(LEGACY_KARAOKE_KEY)
    if isinstance(legacy, dict):
        return _legacy_scene(legacy)
    return MvScene()


def validate_mv_scene_patch(patch: dict[str, Any], base: MvScene | None = None) -> MvScene:
    """Validate a partial scene patch against a base scene without mutating anything."""
    if not isinstance(patch, dict):
        raise ValueError("MV scene patch must be an object")
    merged = (base or MvScene()).model_dump()
    merged.update(patch)
    try:
        return MvScene.model_validate(merged)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors())
        raise ValueError(f"invalid MV scene: {details}") from exc


def patch_project_mv_scene(project: Project, patch: dict[str, Any]) -> MvScene:
    """Merge a validated patch into project metadata and drop the legacy key."""
    scene = validate_mv_scene_patch(patch, project_mv_scene(project))
    metadata = dict(project.metadata or {})
    metadata[MV_METADATA_KEY] = scene.model_dump()
    metadata.pop(LEGACY_KARAOKE_KEY, None)
    project.metadata = metadata
    return scene


def mv_output_geometry(scene: MvScene) -> tuple[int, int]:
    """Even-sized output pixels for the scene aspect and resolution (short side = resolution)."""
    short = {"720p": 720, "1080p": 1080, "1440p": 1440, "2160p": 2160}[scene.resolution]
    if scene.aspect == "16:9":
        return (short * 16 // 9) // 2 * 2, short
    if scene.aspect == "9:16":
        return short, (short * 16 // 9) // 2 * 2
    return short, short
