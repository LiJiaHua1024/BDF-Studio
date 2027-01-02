"""Typed catalog metadata schema driving both bdf-mcp progressive disclosure and bdf-tool CLI."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

UnitKind = Literal[
    "pos_ticks",
    "pos_seconds",
    "pos_seconds_list",
    "dur_ticks",
    "dur_ticks_zero",
    "dur_seconds",
    "delta_ticks",
    "pitch_midi",
    "pitch_class",
    "chord_symbol",
    "time_signature",
    "notes_seq",
    "note_patch",
    "tempo_points",
    "signature_points",
    "breath_obj",
    "audio_clip_obj",
    "midi_notes",
    "expression_points",
    "json_str",
]


@dataclass(frozen=True)
class DomainSpec:
    id: str
    title: str
    zh_title: str
    summary: str
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParamSpec:
    name: str
    description: str
    unit: UnitKind | None = None
    enum: tuple[str, ...] = ()
    fields: dict[str, str] = field(default_factory=dict)
    example: Any = None


@dataclass(frozen=True)
class ToolCatalogEntry:
    name: str
    domain: str
    action: str
    summary: str
    when_to_use: str
    when_not_to_use: str = ""
    keywords: tuple[str, ...] = ()
    params: dict[str, ParamSpec] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    example: dict[str, Any] = field(default_factory=dict)
    returns: str = ""
    pitfalls: str = ""
    destructive: bool = False
    long_running: bool = False


DOMAINS: tuple[DomainSpec, ...] = (
    DomainSpec(
        id="project",
        title="Project, Timeline & Templates",
        zh_title="工程、变速拍号与模板",
        summary="Create/inspect/manage projects, BPM tempo maps, time signatures, playback loops, master gain, room size, and song templates.",
        keywords=("project", "tempo", "bpm", "signature", "meter", "loop", "template", "master", "room", "工程", "项目", "变速", "拍号", "模板", "循环", "母带", "混响空间", "标尺", "换算"),
    ),
    DomainSpec(
        id="tracks",
        title="Tracks & Arrangement Editing",
        zh_title="轨道与编曲区间编辑",
        summary="Add/update/reorder/freeze/bounce tracks, color clips, and move/duplicate/paste/ripple-delete multi-track arrangement ranges.",
        keywords=("track", "arrangement", "freeze", "bounce", "ripple", "color", "reorder", "轨道", "编曲", "冻结", "并轨", "波纹删除", "区间"),
    ),
    DomainSpec(
        id="vocal_notes",
        title="Vocal Notes, Lyrics, Phonemes & Expressions",
        zh_title="人声音符、歌词、音素与表现力",
        summary="Write/edit/split/merge/transpose vocal notes, melismas, expression lanes, breaths, manual pronunciation/phonemes, and vocal clips.",
        keywords=("note", "lyric", "melody", "phoneme", "pronunciation", "breath", "expression", "pitch", "melisma", "transpose", "vocal clip", "音符", "歌词", "旋律", "音素", "发音", "气口", "呼吸", "表现力", "音高", "转花", "移调"),
    ),
    DomainSpec(
        id="vocal_synth",
        title="Vocal Synthesis, Voices, DiffSinger, Harmony & Unison",
        zh_title="人声合成、音色库、DiffSinger、和声与齐唱",
        summary="Render vocals, inspect F0, run SVC voice conversion, manage reference voices, DiffSinger voicebanks/pitch/phoneme prediction, harmony, doubles, and vocal unison.",
        keywords=("render", "vocal", "voice", "diffsinger", "soulx", "svc", "f0", "harmony", "double", "unison", "voicebank", "人声", "渲染", "合成", "音色", "声库", "和声", "叠唱", "齐唱", "转声"),
    ),
    DomainSpec(
        id="midi_chord",
        title="MIDI, Chord Track, AI Instruments & SoundFonts",
        zh_title="MIDI、和弦轨、AI乐器与音源",
        summary="Edit global chord progressions, General MIDI tracks/clips/controllers, MIDI-DDSP AI instruments, instrument unison, and GM SoundFonts.",
        keywords=("midi", "chord", "progression", "instrument", "soundfont", "sf2", "fluidsynth", "和弦", "伴奏", "乐器", "音源", "钢琴卷帘"),
    ),
    DomainSpec(
        id="audio",
        title="Audio Clips, Warp & Stem Separation",
        zh_title="音频片段、弹性变速与分轨",
        summary="Insert/edit/process/consolidate audio clips, warp timing/BPM, extract vocal MIDI from audio, separate stems (Demucs), and slice audio ranges.",
        keywords=("audio", "clip", "warp", "bpm", "stem", "demucs", "separate", "vocal to midi", "normalize", "reverse", "音频", "片段", "变速", "变调", "分轨", "扒谱", "人声转midi"),
    ),
    DomainSpec(
        id="mix_fx",
        title="Mixer Buses, Built-in FX & VST3/AU Plugins",
        zh_title="混音总线、内置效果器与VST插件",
        summary="Create/route mixer buses, insert/configure built-in FX and FX chains, and scan/mount/automate native VST3/AU plugins.",
        keywords=("bus", "mixer", "fx", "effect", "eq", "compressor", "reverb", "deesser", "limiter", "vst", "vst3", "au", "plugin", "混音", "总线", "效果器", "效果链", "插件", "均衡", "压缩", "混响"),
    ),
    DomainSpec(
        id="ai_music",
        title="AI Music Generation, Accompaniment, Repaint & SFX",
        zh_title="AI伴奏、续写、重绘、音效与Flash成曲",
        summary="Generate accompaniment (Vocal2BGM), add instrument layers, extract stems, cover, repaint, text2music, enhance mix, generate SFX/sound pool, and drive ACE Music Flash.",
        keywords=("bgm", "accompaniment", "vocal2bgm", "layer", "repaint", "cover", "text2music", "enhance", "sfx", "sound", "flash", "acestep", "伴奏", "重绘", "翻唱", "增强", "音效", "生成音乐"),
    ),
    DomainSpec(
        id="speech_video",
        title="Speech TTS, Video Track, Scoring & Lyric MV",
        zh_title="口播配音、视频轨、配乐与歌词MV",
        summary="Parse/edit/render Piper speech storyboards, edit the video track, score video with AI music, style/preview lyric MV frames, and export video.",
        keywords=("speech", "tts", "piper", "storyboard", "video", "mv", "lyric video", "scoring", "口播", "配音", "分镜", "视频", "配乐", "歌词视频"),
    ),
    DomainSpec(
        id="library",
        title="Local Sample Library & Media Bin",
        zh_title="本地采样库与媒体素材库",
        summary="Save/search/insert/delete local editable MIDI/vocal/audio/video samples, manage uploaded media files, tags/folders, and smart collections.",
        keywords=("sample", "media", "library", "collection", "tag", "folder", "采样", "样本", "素材", "媒体库", "智能集合"),
    ),
    DomainSpec(
        id="io_handoff",
        title="Import, Export & DAW Handoff",
        zh_title="导入、导出与外部DAW交接",
        summary="Export WAV/MP3/FLAC/OGG/stems/MIDI/LRC/USTX/SVP/VPR/UFDATA/ABC, import audio/MIDI/MusicXML/UFDATA/SVP projects or batches, and manage DAW handoff packages.",
        keywords=("export", "import", "wav", "mp3", "flac", "stems", "ustx", "svp", "vpr", "ufdata", "musicxml", "abc", "handoff", "导出", "导入", "分轨导出", "交接"),
    ),
    DomainSpec(
        id="system",
        title="Render Jobs & Runtime Diagnostics",
        zh_title="渲染队列与运行环境诊断",
        summary="Inspect or cancel background render jobs and query GPU, VRAM, memory, FFmpeg, and local engine readiness diagnostics.",
        keywords=("job", "queue", "cancel", "diagnostics", "gpu", "vram", "ffmpeg", "status", "任务", "队列", "取消", "诊断", "显卡", "环境"),
    ),
)

DOMAIN_BY_ID: dict[str, DomainSpec] = {d.id: d for d in DOMAINS}
