"""Original built-in starter project templates.

The musical skeletons in this module are small deterministic original starter
projects authored for BDF Studio under CC0-1.0.
"""
from __future__ import annotations

from typing import Any

from bdf_studio.core.chords import chord_voicing, validate_chord_track
from bdf_studio.core.models import (
    PPQ,
    ChordClip,
    ChordEvent,
    MidiClip,
    MidiNote,
    Note,
    Project,
    TempoPoint,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.voice_library import premade_voice_profiles

BAR = PPQ * 4
BEAT = PPQ
TEMPLATE_LICENSE = "BDF Studio original starter template (CC0-1.0)"
TEMPLATE_PROVENANCE = "bdf-builtin-original"


def _catalog_entry(
    template_id: str,
    name: str,
    name_zh: str,
    description: str,
    description_zh: str,
    tags: list[str],
    track_count: int,
    duration_bars: int,
    bpm: float,
) -> dict[str, Any]:
    return {
        "id": template_id,
        "name": name,
        "name_zh": name_zh,
        "description": description,
        "description_zh": description_zh,
        "tags": tags,
        "track_count": track_count,
        "duration_bars": duration_bars,
        "bpm": bpm,
        "license_label": TEMPLATE_LICENSE,
        "provenance": TEMPLATE_PROVENANCE,
        "local_only": True,
    }


BUILTIN_PROJECT_TEMPLATE_CATALOG: list[dict[str, Any]] = [
    _catalog_entry(
        "pop-ballad-4x4",
        "Pop Ballad 4/4",
        "流行抒情 4/4",
        "An 8-bar C-major ballad skeleton with guide vocal, piano chords, bass, and a reusable chord track.",
        "8 小节 C 大调抒情骨架，含引导人声、钢琴和声、低音与和弦轨。",
        ["ballad", "vocal", "4/4"],
        3,
        8,
        78.0,
    ),
    _catalog_entry(
        "guofeng-pentatonic",
        "Chinese Pentatonic Arrangement",
        "国风五声编配",
        "An 8-bar A-minor pentatonic sketch with vocal guide, flute-like lead, bass, and chord support.",
        "8 小节 A 小调五声音阶骨架，含人声引导、笛声旋律、低音与和弦。",
        ["pentatonic", "guofeng", "vocal"],
        3,
        8,
        92.0,
    ),
    _catalog_entry(
        "electronic-four-floor",
        "Electronic Four-on-the-Floor",
        "电子四拍",
        "An 8-bar electronic groove with four-on-the-floor drums, synth bass, and chord stabs.",
        "8 小节电子律动，包含四踩鼓组、合成低音与和弦切分。",
        ["electronic", "dance", "124bpm"],
        3,
        8,
        124.0,
    ),
    _catalog_entry(
        "satb-a-cappella",
        "SATB A Cappella",
        "四部清唱和声",
        "A 4-bar SATB a-cappella warm-up with four editable vocal parts and a simple cadence.",
        "4 小节 SATB 清唱练习，包含四个可编辑声部与简洁终止式。",
        ["choir", "satb", "a-cappella"],
        4,
        4,
        72.0,
    ),
]


def builtin_project_template_catalog() -> list[dict[str, Any]]:
    return [dict(item) for item in BUILTIN_PROJECT_TEMPLATE_CATALOG]


def _definition(template_id: str) -> dict[str, Any]:
    for item in BUILTIN_PROJECT_TEMPLATE_CATALOG:
        if item["id"] == template_id:
            return item
    raise KeyError(f"built-in project template not found: {template_id}")


def _is_zh_locale(locale: str | None) -> bool:
    return str(locale or "").strip().lower().startswith("zh")


def _base_project(template_id: str, title: str | None = None, locale: str | None = None) -> Project:
    definition = _definition(template_id)
    default_title = definition["name_zh"] if _is_zh_locale(locale) else definition["name"]
    project = Project(
        title=(title or "").strip() or str(default_title),
        bpm=float(definition["bpm"]),
        tempo_map=[TempoPoint(ticks=0, bpm=float(definition["bpm"]))],
    )
    project.metadata.update({
        "builtin_template_id": template_id,
        "template_provenance": TEMPLATE_PROVENANCE,
        "template_license": TEMPLATE_LICENSE,
        "community_template": False,
    })
    project.chord_track.visible = True
    return project


def _open_demo_voice(language: str = "zh") -> tuple[str, str | None]:
    for voice in premade_voice_profiles():
        if voice.native_language == language:
            return voice.id, voice.path
    return "zero-shot-reference", None


def _vocal_track(name: str, color: str, volume: float = 0.82) -> Track:
    voice_id, reference = _open_demo_voice("zh")
    return Track(
        name=name,
        type=TrackType.VOCAL,
        color=color,
        voice_id=voice_id,
        reference_voice_path=reference,
        language="zh",
        volume=volume,
    )


def _add_vocal_phrase(track: Track, name: str, start_ticks: int, specs: list[tuple[int, int, int, str]]) -> None:
    end = start_ticks + max(offset + duration for offset, duration, _pitch, _lyric in specs)
    clip = VocalClip(name=name, start_ticks=start_ticks, duration_ticks=end - start_ticks)
    track.vocal_clips.append(clip)
    for offset, duration, pitch, lyric in specs:
        track.notes.append(Note(
            start_ticks=start_ticks + offset,
            duration_ticks=duration,
            pitch=pitch,
            lyric=lyric,
            clip_id=clip.id,
        ))
    track.notes.sort(key=lambda note: (note.start_ticks, note.pitch))


def _midi_track(name: str, color: str, program: int, channel: int | None = None, volume: float = 0.78) -> Track:
    return Track(
        name=name,
        type=TrackType.MIDI,
        color=color,
        voice_id="",
        language="",
        midi_program=program,
        midi_channel=channel,
        volume=volume,
    )


def _midi_clip(name: str, start_ticks: int, duration_ticks: int, specs: list[tuple[int, int, int, int]]) -> MidiClip:
    return MidiClip(
        name=name,
        start_ticks=start_ticks,
        duration_ticks=duration_ticks,
        notes=[MidiNote(start_ticks=offset, duration_ticks=duration, pitch=pitch, velocity=velocity) for offset, duration, pitch, velocity in specs],
    )


def _add_chord_progression(project: Project, progression: list[tuple[int, str]], loops: int = 1) -> None:
    chords = [
        ChordEvent(start_ticks=index * BAR, duration_ticks=BAR, root=root, quality=quality)
        for index, (root, quality) in enumerate(progression)
    ]
    project.chord_track.clips.append(ChordClip(start_ticks=0, duration_ticks=BAR * len(progression), chords=chords, loop_count=max(0, loops - 1)))
    validate_chord_track(project)


def _chord_pad_clip(name: str, progression: list[tuple[int, str]], loops: int = 1, velocity: int = 58) -> MidiClip:
    specs: list[tuple[int, int, int, int]] = []
    cycle_bars = len(progression)
    total_bars = cycle_bars * loops
    for bar in range(total_bars):
        root, quality = progression[bar % cycle_bars]
        chord = ChordEvent(start_ticks=0, duration_ticks=BAR, root=root, quality=quality)
        for pitch in chord_voicing(chord):
            if pitch >= 48:
                specs.append((bar * BAR, BAR - 24, pitch, velocity))
    return _midi_clip(name, 0, BAR * total_bars, specs)


def _whole_bar_bass_clip(name: str, roots: list[int], loops: int = 1, octave: int = 2, velocity: int = 76) -> MidiClip:
    specs: list[tuple[int, int, int, int]] = []
    for bar in range(len(roots) * loops):
        root_pc = roots[bar % len(roots)]
        specs.append((bar * BAR, BAR - 36, octave * 12 + root_pc, velocity))
    return _midi_clip(name, 0, BAR * len(roots) * loops, specs)


def _build_pop_ballad(title: str | None = None, locale: str | None = None) -> Project:
    zh = _is_zh_locale(locale)
    project = _base_project("pop-ballad-4x4", title, locale)
    project.metadata["key_signature"] = {"root": 0, "scale": "major"}
    progression = [(0, "major"), (7, "major"), (9, "minor"), (5, "major")]
    _add_chord_progression(project, progression, loops=2)

    vocal = _vocal_track("引导人声" if zh else "Lead Vocal", "#7c5cff", 0.84)
    _add_vocal_phrase(vocal, "主歌引导" if zh else "Verse guide", BAR, [
        (0, BEAT, 64, "星"), (BEAT, BEAT, 67, "光"), (BEAT * 2, BEAT, 69, "落"),
        (BEAT * 3, BEAT, 67, "下"), (BAR, BEAT, 64, "晚"), (BAR + BEAT, BEAT, 62, "风"),
        (BAR + BEAT * 2, BEAT * 2, 60, "轻"), (BAR * 2, BEAT, 62, "把"),
        (BAR * 2 + BEAT, BEAT, 64, "心"), (BAR * 2 + BEAT * 2, BEAT * 2, 67, "事"),
    ])
    _add_vocal_phrase(vocal, "副歌引导" if zh else "Chorus guide", BAR * 5, [
        (0, BEAT, 72, "唱"), (BEAT, BEAT, 71, "给"), (BEAT * 2, BEAT, 69, "明"),
        (BEAT * 3, BEAT, 67, "天"), (BAR, BEAT, 69, "微"), (BAR + BEAT, BEAT, 67, "亮"),
        (BAR + BEAT * 2, BEAT, 64, "的"), (BAR + BEAT * 3, BEAT, 62, "光"),
    ])
    project.tracks.append(vocal)

    piano = _midi_track("钢琴和声" if zh else "Piano Chords", "#5aa7ff", 0, volume=0.68)
    piano.midi_clips.append(_chord_pad_clip("抒情钢琴" if zh else "Ballad piano", progression, loops=2, velocity=56))
    project.tracks.append(piano)

    bass = _midi_track("低音" if zh else "Round Bass", "#2fb996", 33, volume=0.72)
    bass.midi_clips.append(_whole_bar_bass_clip("抒情低音" if zh else "Ballad bass", [0, 7, 9, 5], loops=2, octave=2, velocity=72))
    project.tracks.append(bass)
    return project


def _build_guofeng(title: str | None = None, locale: str | None = None) -> Project:
    zh = _is_zh_locale(locale)
    project = _base_project("guofeng-pentatonic", title, locale)
    project.metadata["key_signature"] = {"root": 9, "scale": "minor_pentatonic"}
    progression = [(9, "minor"), (5, "major"), (0, "major"), (7, "major")]
    _add_chord_progression(project, progression, loops=2)

    vocal = _vocal_track("人声引导" if zh else "Vocal Guide", "#d8a24a", 0.82)
    _add_vocal_phrase(vocal, "五声引导" if zh else "Pentatonic guide", BAR, [
        (0, BEAT, 69, "青"), (BEAT, BEAT, 72, "山"), (BEAT * 2, BEAT, 74, "云"),
        (BEAT * 3, BEAT, 72, "起"), (BAR, BEAT, 76, "月"), (BAR + BEAT, BEAT, 74, "照"),
        (BAR + BEAT * 2, BEAT * 2, 72, "溪"), (BAR * 2, BEAT, 74, "竹"),
        (BAR * 2 + BEAT, BEAT, 72, "影"), (BAR * 2 + BEAT * 2, BEAT * 2, 69, "归"),
    ])
    project.tracks.append(vocal)

    flute = _midi_track("笛声旋律" if zh else "Dizi Lead", "#e0b35c", 75, volume=0.7)
    melody: list[tuple[int, int, int, int]] = []
    contour = [81, 79, 76, 74, 76, 79, 81, 84]
    for bar, pitch in enumerate(contour):
        melody.append((bar * BAR, BEAT * 3, pitch, 66))
        melody.append((bar * BAR + BEAT * 3, BEAT // 2, pitch - 2, 52))
    flute.midi_clips.append(_midi_clip("五声笛声" if zh else "Pentatonic flute", 0, BAR * 8, melody))
    project.tracks.append(flute)

    bass = _midi_track("低音弦" if zh else "Low Strings", "#8f6fd8", 43, volume=0.64)
    bass.midi_clips.append(_whole_bar_bass_clip("五声低音" if zh else "Pentatonic bass", [9, 5, 0, 7], loops=2, octave=2, velocity=66))
    project.tracks.append(bass)
    return project


def _build_electronic(title: str | None = None, locale: str | None = None) -> Project:
    zh = _is_zh_locale(locale)
    project = _base_project("electronic-four-floor", title, locale)
    project.metadata["key_signature"] = {"root": 9, "scale": "minor"}
    progression = [(9, "minor"), (5, "major"), (0, "major"), (7, "major")]
    _add_chord_progression(project, progression, loops=2)

    drums = _midi_track("四踩鼓组" if zh else "Four-floor Drums", "#ff8f5a", 0, channel=9, volume=0.86)
    drum_specs: list[tuple[int, int, int, int]] = []
    for bar in range(8):
        for beat in range(4):
            drum_specs.append((bar * BAR + beat * BEAT, BEAT // 2, 36, 104))
            drum_specs.append((bar * BAR + beat * BEAT, BEAT // 4, 42, 52))
            drum_specs.append((bar * BAR + beat * BEAT + BEAT // 2, BEAT // 4, 42, 42))
        drum_specs.append((bar * BAR + BEAT, BEAT // 3, 38, 88))
        drum_specs.append((bar * BAR + BEAT * 3, BEAT // 3, 38, 88))
    drums.midi_clips.append(_midi_clip("四踩律动" if zh else "Four-floor groove", 0, BAR * 8, drum_specs))
    project.tracks.append(drums)

    bass = _midi_track("合成低音" if zh else "Synth Bass", "#2fb996", 38, volume=0.78)
    bass_specs: list[tuple[int, int, int, int]] = []
    roots = [9, 5, 0, 7]
    for bar in range(8):
        root = 12 * 2 + roots[bar % 4]
        for eighth in range(8):
            pitch = root + (12 if eighth in {3, 6} else 0)
            bass_specs.append((bar * BAR + eighth * BEAT // 2, BEAT // 2 - 12, pitch, 82))
    bass.midi_clips.append(_midi_clip("推进低音" if zh else "Driving synth bass", 0, BAR * 8, bass_specs))
    project.tracks.append(bass)

    chords = _midi_track("和弦切分" if zh else "Chord Stabs", "#5aa7ff", 88, volume=0.66)
    stab_specs: list[tuple[int, int, int, int]] = []
    for bar in range(8):
        root_pc, quality = progression[bar % 4]
        chord = ChordEvent(start_ticks=0, duration_ticks=BAR, root=root_pc, quality=quality)
        for offset in (BEAT, BEAT * 2 + BEAT // 2):
            for pitch in chord_voicing(chord):
                if pitch >= 55:
                    stab_specs.append((bar * BAR + offset, BEAT // 2, pitch, 62))
    chords.midi_clips.append(_midi_clip("反拍和弦" if zh else "Offbeat chord stabs", 0, BAR * 8, stab_specs))
    project.tracks.append(chords)
    return project


def _build_satb(title: str | None = None, locale: str | None = None) -> Project:
    zh = _is_zh_locale(locale)
    project = _base_project("satb-a-cappella", title, locale)
    project.metadata["key_signature"] = {"root": 0, "scale": "major"}
    progression = [(0, "major"), (5, "major"), (7, "dominant7"), (0, "major")]
    _add_chord_progression(project, progression, loops=1)
    parts = [
        ("高音声部" if zh else "Soprano", "#ff8fb3", [72, 72, 71, 72], 0.82),
        ("中音声部" if zh else "Alto", "#d8a24a", [67, 69, 67, 67], 0.78),
        ("次中音声部" if zh else "Tenor", "#5aa7ff", [64, 65, 62, 64], 0.78),
        ("低音声部" if zh else "Bass", "#2fb996", [48, 53, 55, 48], 0.84),
    ]
    for name, color, pitches, volume in parts:
        track = _vocal_track(name, color, volume)
        specs = [(bar * BAR, BAR - 24, pitch, "啊") for bar, pitch in enumerate(pitches)]
        _add_vocal_phrase(track, "四部终止式" if zh else "SATB cadence", 0, specs)
        project.tracks.append(track)
    return project


_BUILDERS = {
    "pop-ballad-4x4": _build_pop_ballad,
    "guofeng-pentatonic": _build_guofeng,
    "electronic-four-floor": _build_electronic,
    "satb-a-cappella": _build_satb,
}


def build_builtin_project_template(template_id: str, title: str | None = None, locale: str | None = None) -> Project:
    """Build an original starter project; locale selects pure zh or en track/clip names."""
    builder = _BUILDERS.get(template_id)
    if builder is None:
        raise KeyError(f"built-in project template not found: {template_id}")
    return builder(title, locale)
