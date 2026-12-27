"""MV scene validation, patch merging, legacy karaoke mapping and output geometry."""
import pytest

from bdf_studio.core.models import Project
from bdf_studio.core.mv_scene import (
    MV_ARCHETYPES,
    MvScene,
    _legacy_scene,
    mv_output_geometry,
    patch_project_mv_scene,
    project_mv_scene,
    validate_mv_scene_patch,
)


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"archetype": "karaoke"}, "archetype"),
        ({"colors": ["#12345"]}, "colors"),
        ({"colors": ["red"]}, "colors"),
        ({"colors": ["#zzzzzz"]}, "colors"),
        ({"colors": ["#111111"] * 5}, "colors"),
        ({"version": 2}, "version"),
        ({"title": "line\nbreak"}, "title"),
        ({"artist": "tab\there"}, "artist"),
        ({"font_family": "Noto\x00Sans"}, "font_family"),
        ({"cover": "C:/art/\x07cover.png"}, "cover"),
        ({"aspect": "4:3"}, "aspect"),
        ({"fps": 29}, "fps"),
        ({"lyric_scale": 2.0}, "lyric_scale"),
        ({"unknown_field": 1}, "unknown_field"),
    ],
)
def test_validate_mv_scene_patch_rejects_invalid_values(patch, field):
    with pytest.raises(ValueError, match="invalid MV scene") as info:
        validate_mv_scene_patch(patch)
    assert field in str(info.value)


def test_validate_mv_scene_patch_rejects_non_object():
    with pytest.raises(ValueError, match="must be an object"):
        validate_mv_scene_patch(["archetype", "vinyl"])  # type: ignore[arg-type]


def test_validate_mv_scene_patch_normalizes_values():
    scene = validate_mv_scene_patch({
        "colors": ["#AABBCC", "#00ff7F"],
        "title": "  Night Song  ",
        "cover": "   ",
        "background_media": "  clips/bg.mp4 ",
    })
    assert scene.colors == ["#aabbcc", "#00ff7f"]
    assert scene.title == "Night Song"
    assert scene.cover is None
    assert scene.background_media == "clips/bg.mp4"


def test_validate_mv_scene_patch_merges_onto_base_without_mutating_it():
    base = MvScene(archetype="vinyl", seed=9, intensity="calm")
    merged = validate_mv_scene_patch({"intensity": "stage"}, base)
    assert (merged.archetype, merged.seed, merged.intensity) == ("vinyl", 9, "stage")
    assert base.intensity == "calm"


def test_patch_project_mv_scene_merges_successive_patches_and_ignores_failed_ones():
    project = Project(title="MV patch")
    patch_project_mv_scene(project, {"archetype": "kinetic", "seed": 5})
    scene = patch_project_mv_scene(project, {"aspect": "1:1"})
    assert (scene.archetype, scene.seed, scene.aspect) == ("kinetic", 5, "1:1")
    assert project.metadata["mv"] == scene.model_dump()

    stored = dict(project.metadata["mv"])
    with pytest.raises(ValueError):
        patch_project_mv_scene(project, {"seed": -1})
    assert project.metadata["mv"] == stored


def test_project_mv_scene_defaults_and_invalid_stored_scene_fallback():
    project = Project(title="MV default")
    assert project_mv_scene(project) == MvScene()
    project.metadata = {"mv": {"archetype": "not-a-style"}}
    assert project_mv_scene(project) == MvScene()


@pytest.mark.parametrize(
    ("template", "aspect_ratio", "archetype", "aspect"),
    [
        ("minimal-focus", None, "cinema", "16:9"),
        ("minimal-lyric-card", None, "cinema", "16:9"),
        ("broadcast-clean", None, "cinema", "16:9"),
        ("vinyl-spectrum", None, "vinyl", "16:9"),
        ("vertical-karaoke", None, "portrait", "9:16"),
        ("live-stage-pulse", None, "kinetic", "16:9"),
        ("custom", None, "cover_lyrics", "16:9"),
        ("vinyl-spectrum", "9:16", "vinyl", "9:16"),
    ],
)
def test_legacy_karaoke_style_maps_to_closest_scene(template, aspect_ratio, archetype, aspect):
    raw = {"scene_template": template, "show_title": False}
    if aspect_ratio:
        raw["aspect_ratio"] = aspect_ratio
    scene = _legacy_scene(raw)
    assert (scene.archetype, scene.aspect, scene.show_title) == (archetype, aspect, False)


def test_legacy_mapping_ignores_non_bool_show_title():
    assert _legacy_scene({"show_title": "false"}).show_title is True


def test_legacy_karaoke_style_is_read_once_and_dropped_on_patch():
    project = Project(title="Legacy")
    project.metadata = {"karaoke_style": {"scene_template": "vertical-karaoke", "font_size": 72}, "other": 1}
    scene = project_mv_scene(project)
    assert (scene.archetype, scene.aspect) == ("portrait", "9:16")
    assert "karaoke_style" in project.metadata  # reading does not rewrite metadata

    patched = patch_project_mv_scene(project, {"seed": 3})
    assert (patched.archetype, patched.aspect, patched.seed) == ("portrait", "9:16", 3)
    assert "karaoke_style" not in project.metadata
    assert project.metadata["other"] == 1
    assert project.metadata["mv"]["archetype"] == "portrait"


def test_stored_mv_scene_wins_over_legacy_karaoke_style():
    project = Project(title="Both")
    project.metadata = {"mv": {"archetype": "vinyl"}, "karaoke_style": {"scene_template": "vertical-karaoke"}}
    assert project_mv_scene(project).archetype == "vinyl"


EXPECTED_GEOMETRY = {
    ("16:9", "720p"): (1280, 720),
    ("16:9", "1080p"): (1920, 1080),
    ("16:9", "1440p"): (2560, 1440),
    ("16:9", "2160p"): (3840, 2160),
    ("9:16", "720p"): (720, 1280),
    ("9:16", "1080p"): (1080, 1920),
    ("9:16", "1440p"): (1440, 2560),
    ("9:16", "2160p"): (2160, 3840),
    ("1:1", "720p"): (720, 720),
    ("1:1", "1080p"): (1080, 1080),
    ("1:1", "1440p"): (1440, 1440),
    ("1:1", "2160p"): (2160, 2160),
}


@pytest.mark.parametrize(("aspect", "resolution"), sorted(EXPECTED_GEOMETRY))
def test_mv_output_geometry_is_even_and_matches_aspect(aspect, resolution):
    width, height = mv_output_geometry(MvScene(aspect=aspect, resolution=resolution))
    assert (width, height) == EXPECTED_GEOMETRY[(aspect, resolution)]
    assert width % 2 == 0 and height % 2 == 0
    assert min(width, height) == int(resolution[:-1])


def test_every_archetype_is_a_valid_scene():
    for archetype in MV_ARCHETYPES:
        assert MvScene(archetype=archetype).archetype == archetype
