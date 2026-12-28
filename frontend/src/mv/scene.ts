// Resolve `auto` scene choices into concrete render settings.

import type { MvScene, MvTimeline } from './types'
import { mvGeometry } from './types'
import type { Palette } from './color'
import { customPalette, isGreyArt, neutralPalette, pickDuo, presetPalette } from './color'
import { lookScheme } from './looks'
import { pick } from './rng'

export const SANS_STACK = '"Noto Sans SC","Noto Sans CJK SC","Source Han Sans SC","PingFang SC","Microsoft YaHei","Noto Sans JP","Yu Gothic",system-ui,sans-serif'
export const SERIF_STACK = '"Noto Serif SC","Noto Serif CJK SC","Source Han Serif SC","Songti SC","Noto Serif JP","Yu Mincho",SimSun,serif'

export interface ResolvedScene {
  scene: MvScene
  width: number
  height: number
  /** Composition choice stepped through by "New variation". */
  variant: { index: number; flip: boolean }
  viz: 'none' | 'bars' | 'wave' | 'ring' | 'melody'
  palette: Palette
  /** Second scheme of the same cover, for choruses and full-colour poster cards. */
  altPalette: Palette
  /** Dark scheme for the generated sleeve, so it stays distinct from the bright fields. */
  artPalette: Palette
  stack: string
  finish: { grain: number; vignette: number; lift: number }
  motion: number
  title: string
  artist: string
}

const FINISH = {
  clean: { grain: 0.004, vignette: 0.16, lift: 0 },
  film: { grain: 0.014, vignette: 0.32, lift: 0.015 },
  soft: { grain: 0.008, vignette: 0.22, lift: 0.008 },
  flat: { grain: 0.007, vignette: 0, lift: 0 },
}

// `scheme` is where a look starts in the cover-derived colour schemes, so looks differ by default.
const DEFAULTS: Record<MvScene['archetype'], { palettes: string[]; serif: boolean; scheme: number }> = {
  cover_lyrics: { palettes: ['dusk', 'ocean', 'sakura', 'forest'], serif: false, scheme: 0 },
  portrait: { palettes: ['dusk', 'sakura', 'ocean'], serif: false, scheme: 0 },
  kinetic: { palettes: ['dusk', 'ember', 'ocean', 'sakura'], serif: false, scheme: 0 },
  score: { palettes: ['dusk', 'ocean', 'sakura'], serif: false, scheme: 0 },
  cinema: { palettes: ['dusk', 'ocean', 'forest'], serif: true, scheme: 0 },
  vinyl: { palettes: ['ember', 'dusk', 'forest'], serif: false, scheme: 0 },
  visualizer: { palettes: ['ocean', 'dusk', 'mono'], serif: false, scheme: 1 },
  cassette: { palettes: ['ember', 'ocean', 'sakura'], serif: false, scheme: 0 },
}

export function resolveScene(scene: MvScene, tl: MvTimeline, opts: { hasCover: boolean }): ResolvedScene {
  const { width, height } = mvGeometry(scene)
  const seed = scene.seed
  const a = scene.archetype
  const defaults = DEFAULTS[a]

  const fallback = presetPalette(pick(seed, 'pal', defaults.palettes))
  const fixed = scene.palette !== 'auto' && scene.palette !== 'cover'
  let palette: Palette
  if (scene.palette === 'custom') palette = customPalette(scene.colors, fallback)
  else if (fixed) palette = presetPalette(scene.palette)
  else palette = fallback

  // The default seed, 1, is each look's first composition and colour scheme.
  const index = (seed + 5) % 6
  // Each step of "New variation" changes the composition and the colour scheme together.
  const scheme = defaults.scheme + index + Math.floor(index / 3)
  const duo = pickDuo(opts.hasCover ? tl.palette : [], { vivid: fallback.accent, second: fallback.mid })
  const grey = !fixed && opts.hasCover && isGreyArt(tl.palette)
  const lookIndex = a === 'kinetic' || a === 'score' ? index : scheme
  if (grey) palette = neutralPalette(a === 'score' && index % 3 !== 2 ? 1 : lookIndex)
  else if (!fixed) palette = lookScheme(a === 'score' ? 'score' : a === 'cinema' ? 'gallery' : 'poster', lookIndex, duo.vivid, duo.second)
  const altPalette: Palette = a === 'kinetic' && !fixed
    ? grey ? neutralPalette(index + 1) : lookScheme('poster', index + 1, duo.vivid, duo.second)
    : { ...palette, base: palette.ink, ink: palette.base, light: !palette.light }

  const serif = scene.font === 'serif' || (scene.font === 'auto' && defaults.serif)
  let stack = serif ? SERIF_STACK : SANS_STACK
  if (scene.font === 'custom' && scene.font_family.trim()) stack = `"${scene.font_family.replace(/"/g, '')}",${stack}`

  return {
    scene,
    width,
    height,
    variant: { index, flip: fixed ? index % 2 === 1 : index >= 3 },
    viz: scene.visualizer === 'auto' ? (a === 'visualizer' ? 'ring' : 'none') : scene.visualizer,
    palette,
    altPalette,
    artPalette: fixed ? palette : fallback,
    stack,
    finish: FINISH[scene.finish === 'auto' ? 'flat' : scene.finish],
    motion: { calm: 0.35, groove: 0.7, stage: 1 }[scene.intensity] ?? 0.7,
    title: (scene.title ?? tl.title ?? '').trim(),
    artist: (scene.artist ?? tl.artist ?? '').trim(),
  }
}
