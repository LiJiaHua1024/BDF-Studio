// Resolve `auto` scene choices into concrete render settings.

import type { MvScene, MvTimeline } from './types'
import { mvGeometry } from './types'
import type { Palette } from './color'
import { customPalette, paletteFromCover, presetPalette } from './color'
import { pick } from './rng'

export const SANS_STACK = '"Noto Sans SC","Noto Sans CJK SC","Source Han Sans SC","PingFang SC","Microsoft YaHei","Noto Sans JP","Yu Gothic",system-ui,sans-serif'
export const SERIF_STACK = '"Noto Serif SC","Noto Serif CJK SC","Source Han Serif SC","Songti SC","Noto Serif JP","Yu Mincho",SimSun,serif'

export type BgKind = 'cover_blur' | 'fluid' | 'stardust' | 'rain' | 'grid' | 'media'
export const BG_MODE: Record<BgKind, number> = { cover_blur: 0, fluid: 1, stardust: 2, rain: 3, grid: 4, media: 5 }

export interface ResolvedScene {
  scene: MvScene
  width: number
  height: number
  bg: BgKind
  lyrics: 'scroll' | 'focus' | 'subtitle' | 'kinetic'
  viz: 'none' | 'bars' | 'wave' | 'ring' | 'melody'
  palette: Palette
  stack: string
  serif: boolean
  finish: { grain: number; vignette: number; lift: number }
  motion: number
  ceil: number
  title: string
  artist: string
}

const FINISH = {
  clean: { grain: 0.004, vignette: 0.16, lift: 0 },
  film: { grain: 0.014, vignette: 0.32, lift: 0.015 },
  soft: { grain: 0.008, vignette: 0.22, lift: 0.008 },
}

export function resolveScene(scene: MvScene, tl: MvTimeline, opts: { hasCover: boolean; hasMedia: boolean }): ResolvedScene {
  const { width, height } = mvGeometry(scene)
  const seed = scene.seed
  const a = scene.archetype
  const coverPalette = paletteFromCover(tl.palette)
  const defaults = {
    cover_lyrics: { bg: 'cover_blur', lyrics: 'scroll', viz: 'none', palettes: ['dusk', 'ocean', 'sakura', 'forest'], serif: false, finish: 'soft', ceil: 0.22 },
    portrait: { bg: 'cover_blur', lyrics: 'focus', viz: 'none', palettes: ['dusk', 'sakura', 'ocean'], serif: false, finish: 'soft', ceil: 0.24 },
    kinetic: { bg: 'grid', lyrics: 'kinetic', viz: 'none', palettes: ['paper', 'paper', 'mono', 'ember', 'ocean', 'sakura'], serif: false, finish: 'clean', ceil: 0.32 },
    cinema: { bg: opts.hasMedia || opts.hasCover ? 'media' : pick(seed, 'cbg', ['fluid', 'rain', 'stardust']), lyrics: 'subtitle', viz: 'none', palettes: ['mono', 'dusk', 'ocean'], serif: true, finish: 'film', ceil: opts.hasMedia || opts.hasCover ? 0.56 : 0.22 },
    vinyl: { bg: 'cover_blur', lyrics: 'focus', viz: 'none', palettes: ['ember', 'dusk', 'forest'], serif: true, finish: 'film', ceil: 0.22 },
    visualizer: { bg: 'stardust', lyrics: 'subtitle', viz: 'ring', palettes: ['ocean', 'dusk', 'mono'], serif: false, finish: 'clean', ceil: 0.24 },
  }[a] as { bg: BgKind; lyrics: ResolvedScene['lyrics']; viz: ResolvedScene['viz']; palettes: string[]; serif: boolean; finish: keyof typeof FINISH; ceil: number }

  let palette: Palette
  const fallback = presetPalette(pick(seed, 'pal', defaults.palettes))
  if (scene.palette === 'custom') palette = customPalette(scene.colors, fallback)
  else if (scene.palette === 'cover') palette = coverPalette ?? fallback
  else if (scene.palette !== 'auto') palette = presetPalette(scene.palette)
  else if (a === 'kinetic') palette = opts.hasCover && coverPalette ? pick(seed, 'kpal', [coverPalette, fallback]) : fallback
  else palette = coverPalette ?? fallback

  let bg: BgKind = scene.background === 'auto' ? defaults.bg : (scene.background as BgKind)
  if (bg === 'media' && !opts.hasMedia && !(a === 'cinema' && opts.hasCover)) bg = defaults.bg === 'media' ? 'fluid' : defaults.bg
  if (palette.light && (bg === 'cover_blur' || bg === 'stardust' || bg === 'rain')) bg = 'grid'

  const serif = scene.font === 'serif' || (scene.font === 'auto' && defaults.serif)
  let stack = serif ? SERIF_STACK : SANS_STACK
  if (scene.font === 'custom' && scene.font_family.trim()) stack = `"${scene.font_family.replace(/"/g, '')}",${stack}`

  const finish = FINISH[scene.finish === 'auto' ? defaults.finish : scene.finish]
  const motion = { calm: 0.35, groove: 0.7, stage: 1 }[scene.intensity] ?? 0.7

  return {
    scene,
    width,
    height,
    bg,
    lyrics: scene.lyrics === 'auto' ? defaults.lyrics : scene.lyrics,
    viz: scene.visualizer === 'auto' ? defaults.viz : scene.visualizer,
    palette,
    stack,
    serif,
    finish,
    motion,
    ceil: defaults.ceil,
    title: (scene.title ?? tl.title ?? '').trim(),
    artist: (scene.artist ?? tl.artist ?? '').trim(),
  }
}
