// Shared MV types. Mirrors bdf_studio/core/mv_scene.py and mv_timeline.py.

export type MvArchetype = 'cover_lyrics' | 'cinema' | 'vinyl' | 'kinetic' | 'portrait' | 'visualizer' | 'score' | 'cassette'
export type MvAspect = '16:9' | '9:16' | '1:1'
export type MvBackground = 'auto' | 'cover_blur' | 'fluid' | 'stardust' | 'rain' | 'grid' | 'media'
export type MvLyricStyle = 'auto' | 'scroll' | 'focus' | 'subtitle' | 'kinetic'
export type MvVisualizer = 'auto' | 'none' | 'bars' | 'wave' | 'ring' | 'melody'
export type MvPaletteName = 'auto' | 'cover' | 'dusk' | 'ocean' | 'forest' | 'ember' | 'sakura' | 'mono' | 'paper' | 'custom'
export type MvFont = 'auto' | 'sans' | 'serif' | 'custom'
export type MvFinish = 'auto' | 'clean' | 'film' | 'soft'
export type MvIntensity = 'calm' | 'groove' | 'stage'

export interface MvScene {
  version: 1
  archetype: MvArchetype
  aspect: MvAspect
  resolution: '720p' | '1080p' | '1440p' | '2160p'
  fps: 24 | 25 | 30 | 60
  seed: number
  intensity: MvIntensity
  background: MvBackground
  lyrics: MvLyricStyle
  visualizer: MvVisualizer
  palette: MvPaletteName
  colors: string[]
  font: MvFont
  font_family: string
  finish: MvFinish
  lyric_scale: number
  show_title: boolean
  title: string | null
  artist: string | null
  cover: string | null
  background_media: string | null
}

export const MV_ARCHETYPES: MvArchetype[] = ['cover_lyrics', 'portrait', 'kinetic', 'cinema', 'score', 'vinyl', 'visualizer', 'cassette']

export const DEFAULT_MV_SCENE: MvScene = {
  version: 1,
  archetype: 'cover_lyrics',
  aspect: '16:9',
  resolution: '1080p',
  fps: 30,
  seed: 1,
  intensity: 'groove',
  background: 'auto',
  lyrics: 'auto',
  visualizer: 'auto',
  palette: 'auto',
  colors: [],
  font: 'auto',
  font_family: '',
  finish: 'auto',
  lyric_scale: 1,
  show_title: true,
  title: null,
  artist: null,
  cover: null,
  background_media: null,
}

export interface MvWord {
  text: string
  start: number
  end: number
  pitch: number
  space: boolean
}

export interface MvLine {
  start: number
  end: number
  text: string
  words: MvWord[]
  track: string
  role: 'lead' | 'harmony'
  index: number
}

export interface MvEnergy {
  rate: number
  rms: number[]
  low: number[]
  mid: number[]
  high: number[]
  onset: number[]
}

export interface MvSection {
  start: number
  end: number
  level: number
  kind: 'intro' | 'verse' | 'pre' | 'chorus' | 'instrumental' | 'outro'
}

export interface MvChord {
  start: number
  end: number
  name: string
  root: number
}

export interface MvTimeline {
  version: number
  duration: number
  title: string
  artist: string
  bpm: number
  lines: MvLine[]
  beats: number[]
  bars: number[]
  chords: MvChord[]
  energy: MvEnergy | null
  spectrum: { rate: number; bands: number; data: string } | null
  sections: MvSection[]
  palette: string[]
}

export interface MvAssetUrls {
  cover?: string | null
  background?: string | null
  backgroundKind?: 'image' | 'video' | null
}

export function mvGeometry(scene: Pick<MvScene, 'aspect' | 'resolution'>): { width: number; height: number } {
  const short = { '720p': 720, '1080p': 1080, '1440p': 1440, '2160p': 2160 }[scene.resolution] ?? 1080
  const long = Math.floor((short * 16) / 9 / 2) * 2
  if (scene.aspect === '16:9') return { width: long, height: short }
  if (scene.aspect === '9:16') return { width: short, height: long }
  return { width: short, height: short }
}

export function normalizeMvScene(raw: unknown): MvScene {
  const base: MvScene = { ...DEFAULT_MV_SCENE }
  if (!raw || typeof raw !== 'object') return base
  const merged = { ...base, ...(raw as Partial<MvScene>) }
  if (!MV_ARCHETYPES.includes(merged.archetype)) merged.archetype = base.archetype
  if (!Array.isArray(merged.colors)) merged.colors = []
  return merged
}

/** Mirror bdf_studio/core/mv_scene.py::_legacy_scene so preview matches export before server round-trip. */
export function migrateLegacyKaraokeStyle(raw: unknown): MvScene {
  if (!raw || typeof raw !== 'object') return { ...DEFAULT_MV_SCENE }
  const data = raw as Record<string, unknown>
  const template = String(data.scene_template || '')
  const map: Record<string, MvArchetype> = {
    'minimal-focus': 'cinema',
    'minimal-lyric-card': 'cinema',
    'broadcast-clean': 'cinema',
    'vinyl-spectrum': 'vinyl',
    'vertical-karaoke': 'portrait',
    'live-stage-pulse': 'kinetic',
  }
  const archetype: MvArchetype = map[template] ?? 'cover_lyrics'
  const aspect: MvAspect = String(data.aspect_ratio) === '9:16' || archetype === 'portrait' ? '9:16' : '16:9'
  const showTitle = typeof data.show_title === 'boolean' ? data.show_title : true
  return { ...DEFAULT_MV_SCENE, archetype, aspect, show_title: showTitle }
}

export function resolveProjectMvScene(metadata: Record<string, unknown> | undefined | null): MvScene {
  if (metadata?.mv && typeof metadata.mv === 'object') return normalizeMvScene(metadata.mv)
  if (metadata?.karaoke_style && typeof metadata.karaoke_style === 'object') return migrateLegacyKaraokeStyle(metadata.karaoke_style)
  return { ...DEFAULT_MV_SCENE }
}
