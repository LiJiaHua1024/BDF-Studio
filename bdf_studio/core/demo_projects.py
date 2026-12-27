"""Musicality-first built-in studio demo project shared by API and GPU scripts."""
from __future__ import annotations

from bdf_studio.core.models import (
    CompressorSettings,
    DeEsserSettings,
    EffectInstance,
    EQ3Band,
    EQ3Settings,
    Note,
    Project,
    ReverbSettings,
    TempoPoint,
    Track,
    TrackType,
    VocalClip,
)

PPQ = 480
BAR = PPQ * 4
INTRO_BARS = 1
CLIP_BARS = 4
CLIP_TICKS = BAR * CLIP_BARS
NUM_CLIPS = 6
SONG_END_TICKS = BAR * (INTRO_BARS + CLIP_BARS * NUM_CLIPS)

STUDIO_DEMO_TITLE = "BDF Studio Demo：晚风与星海"
STUDIO_DEMO_BGM_CAPTION = (
    "warm intimate mandarin pop ballad studio accompaniment in F major, "
    "soft felt acoustic grand piano chords, gentle fingerpicked acoustic guitar, "
    "warm round electric bass, subtle brushed drums with soft rounded attacks entering gradually in chorus, "
    "no hard downbeat snare or cymbal transients at four-bar section boundaries, "
    "lush legato string ensemble swelling gently in chorus, clean airy studio mix "
    "leaving open midrange pocket for solo female lead vocal, no competing lead piano melody"
)

ClipNoteSpec = tuple[int, int, int, str]

STUDIO_DEMO_CLIP_SPECS: list[tuple[str, list[ClipNoteSpec]]] = [
    (
        "Verse 1A",
        [
            (0, 240, 60, "晚"),
            (240, 240, 65, "风"),
            (480, 240, 67, "轻"),
            (720, 240, 69, "轻"),
            (960, 480, 67, "吹"),
            (1440, 240, 65, "过"),
            (1680, 240, 64, "窗"),
            (1920, 480, 67, "台"),
            (2400, 480, 64, "-"),
            (3840, 240, 62, "微"),
            (4080, 240, 65, "光"),
            (4320, 240, 69, "落"),
            (4560, 240, 67, "在"),
            (4800, 480, 65, "沉"),
            (5280, 240, 62, "默"),
            (5520, 240, 64, "人"),
            (5760, 480, 64, "海"),
            (6240, 480, 60, "-"),
        ],
    ),
    (
        "Verse 1B",
        [
            (0, 240, 62, "我"),
            (240, 240, 65, "把"),
            (480, 240, 67, "思"),
            (720, 240, 65, "念"),
            (960, 480, 65, "唱"),
            (1440, 240, 62, "给"),
            (1680, 240, 60, "晚"),
            (1920, 480, 67, "风"),
            (2400, 480, 65, "-"),
            (3840, 240, 62, "陪"),
            (4080, 240, 64, "你"),
            (4320, 240, 65, "走"),
            (4560, 240, 67, "过"),
            (4800, 480, 65, "漫"),
            (5280, 240, 64, "长"),
            (5520, 240, 65, "时"),
            (5760, 960, 67, "光"),
        ],
    ),
    (
        "Pre-Chorus",
        [
            (0, 240, 65, "就"),
            (240, 240, 67, "算"),
            (480, 240, 69, "黑"),
            (720, 240, 67, "夜"),
            (960, 480, 65, "偶"),
            (1440, 240, 67, "尔"),
            (1680, 240, 69, "太"),
            (1920, 480, 67, "长"),
            (2400, 480, 69, "-"),
            (3840, 240, 65, "还"),
            (4080, 240, 67, "有"),
            (4320, 240, 69, "这"),
            (4560, 240, 67, "首"),
            (4800, 480, 69, "歌"),
            (5280, 240, 67, "在"),
            (5520, 240, 69, "身"),
            (5760, 480, 70, "旁"),
            (6240, 480, 67, "-"),
        ],
    ),
    (
        "Chorus 1",
        [
            (0, 480, 72, "星"),
            (480, 240, 69, "海"),
            (720, 240, 67, "为"),
            (960, 480, 69, "你"),
            (1440, 240, 72, "轻"),
            (1680, 240, 70, "轻"),
            (1920, 480, 69, "闪"),
            (2400, 720, 67, "烁"),
            (3840, 240, 65, "你"),
            (4080, 240, 67, "的"),
            (4320, 480, 69, "名"),
            (4800, 480, 65, "字"),
            (5280, 240, 67, "温"),
            (5520, 240, 69, "柔"),
            (5760, 480, 69, "清"),
            (6240, 240, 67, "澈"),
            (6480, 480, 64, "-"),
        ],
    ),
    (
        "Chorus 2",
        [
            (0, 480, 70, "穿"),
            (480, 240, 69, "过"),
            (720, 240, 67, "人"),
            (960, 480, 65, "海"),
            (1440, 240, 67, "依"),
            (1680, 240, 69, "然"),
            (1920, 480, 69, "炙"),
            (2400, 240, 67, "热"),
            (2640, 480, 65, "-"),
            (3840, 240, 62, "把"),
            (4080, 240, 67, "梦"),
            (4320, 480, 67, "唱"),
            (4800, 240, 65, "成"),
            (5040, 240, 67, "一"),
            (5280, 480, 69, "路"),
            (5760, 480, 67, "星"),
            (6240, 240, 69, "河"),
            (6480, 480, 67, "-"),
        ],
    ),
    (
        "Outro",
        [
            (0, 240, 65, "无"),
            (240, 240, 67, "论"),
            (480, 480, 69, "明"),
            (960, 480, 67, "天"),
            (1440, 240, 65, "走"),
            (1680, 240, 67, "到"),
            (1920, 480, 69, "哪"),
            (2400, 480, 67, "里"),
            (3840, 240, 65, "微"),
            (4080, 240, 67, "光"),
            (4320, 480, 69, "终"),
            (4800, 240, 67, "会"),
            (5040, 240, 65, "照"),
            (5280, 480, 62, "亮"),
            (5760, 480, 64, "银"),
            (6240, 360, 67, "河"),
            (6600, 840, 65, "-"),
        ],
    ),
]

DEMO_LYRIC_PHRASES: list[str] = [
    phrase
    for _name, notes in STUDIO_DEMO_CLIP_SPECS
    for phrase in (
        "".join(lyric for offset, _dur, _pitch, lyric in notes if offset < BAR * 2 and lyric != "-"),
        "".join(lyric for offset, _dur, _pitch, lyric in notes if offset >= BAR * 2 and lyric != "-"),
    )
]
DEMO_LYRICS = "".join(DEMO_LYRIC_PHRASES)


def studio_vocal_effects() -> list[EffectInstance]:
    """Return balanced lead-vocal mix processing matching commercial Mandarin ballads."""
    return [
        EffectInstance(
            type="eq3",
            eq3=EQ3Settings(
                low=EQ3Band(frequency_hz=120.0, gain_db=-2.5, q=0.707),
                mid=EQ3Band(frequency_hz=2600.0, gain_db=1.0, q=0.9),
                high=EQ3Band(frequency_hz=8500.0, gain_db=1.2, q=0.707),
            ),
        ),
        EffectInstance(
            type="vocal_deesser",
            vocal_deesser=DeEsserSettings(frequency_hz=6200.0, threshold_db=-24.0),
        ),
        EffectInstance(
            type="vocal_compressor",
            vocal_compressor=CompressorSettings(
                threshold_db=-20.0,
                ratio=2.6,
                attack_ms=14.0,
                release_ms=160.0,
                makeup_db=2.5,
                knee_db=12.0,
            ),
        ),
        EffectInstance(
            type="studio_reverb",
            studio_reverb=ReverbSettings(preset="hall", wet_percent=12.0),
        ),
    ]


def studio_bgm_effects() -> list[EffectInstance]:
    """Return gentle vocal-pocket EQ so lush chorus strings/guitar sit cleanly behind lead vocals."""
    return [
        EffectInstance(
            type="eq3",
            eq3=EQ3Settings(
                low=EQ3Band(frequency_hz=80.0, gain_db=0.0, q=0.707),
                mid=EQ3Band(frequency_hz=2400.0, gain_db=-2.0, q=0.9),
                high=EQ3Band(frequency_hz=9000.0, gain_db=-0.5, q=0.707),
            ),
        ),
    ]


def build_studio_demo_project(
    project_id: str | None = None,
    reference_voice_path: str | None = None,
) -> Project:
    """Create the musicality-first F-major Mandarin ballad demo using natural score control."""
    vocal_start = BAR * INTRO_BARS
    chorus1_start = vocal_start + CLIP_TICKS * 3
    outro_slow_tick = vocal_start + CLIP_TICKS * 5 + BAR * 2
    project_kwargs: dict[str, object] = {
        "title": STUDIO_DEMO_TITLE,
        "bpm": 78.0,
        "tempo_map": [
            TempoPoint(ticks=0, bpm=78.0),
            TempoPoint(ticks=chorus1_start, bpm=80.0),
            TempoPoint(ticks=outro_slow_tick, bpm=72.0),
        ],
        "room_size": "studio_8",
        "metadata": {
            "key_signature": {
                "root": 5,
                "scale": "major",
            },
            "karaoke_style": {
                "background_theme": "midnight",
                "background_effect": "aurora",
                "background_motion": True,
                "visualizer": "spectrum",
                "visualizer_position": "bottom",
                "visualizer_height": 150,
                "visualizer_opacity": 0.58,
                "font_size": 68,
                "lyric_position": "bottom",
            }
        },
    }
    if project_id is not None:
        project_kwargs["id"] = project_id
    project = Project(**project_kwargs)

    vocal = Track(
        name="主唱人声",
        type=TrackType.VOCAL,
        language="zh",
        reference_voice_path=reference_voice_path,
        unison_enabled=False,
        vocal_control_mode="auto",
        volume=0.86,
        room_x=0.0,
        room_distance=0.0,
        effects=studio_vocal_effects(),
    )

    for clip_index, (clip_name, clip_notes) in enumerate(STUDIO_DEMO_CLIP_SPECS):
        clip_start = vocal_start + clip_index * CLIP_TICKS
        clip = VocalClip(name=clip_name, start_ticks=clip_start, duration_ticks=CLIP_TICKS)
        vocal.vocal_clips.append(clip)
        for offset, duration, pitch, lyric in clip_notes:
            vocal.notes.append(
                Note(
                    start_ticks=clip_start + offset,
                    duration_ticks=duration,
                    pitch=pitch,
                    lyric=lyric,
                    clip_id=clip.id,
                )
            )
    vocal.notes.sort(key=lambda item: (item.start_ticks, item.pitch))
    project.tracks.append(vocal)
    return project


def balance_studio_demo_mix(project: Project, bgm_job_id: str) -> Project:
    """Seat the vocal2bgm accompaniment warmly beneath the lead vocal."""
    for track in project.tracks:
        if track.created_by_job_id == bgm_job_id or any(clip.created_by_job_id == bgm_job_id for clip in track.clips):
            track.volume = 0.56
            track.mute = False
            track.effects = studio_bgm_effects()
    project.touch()
    return project
