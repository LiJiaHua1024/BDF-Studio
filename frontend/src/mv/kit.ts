// Pieces shared by the object looks: which lines are on screen, lyric blocks that wipe
// syllable by syllable, and the small credit that gives way to the title cards.

import type { MvLine } from './types'
import { rgba } from './color'
import { clamp, easeOutCubic } from './rng'
import { fontString, wipeStyle } from './lyrics'
import { activeEntry, cardness, crossfade, fitLine, label, progress, songEntries, type Entry, type LookEnv } from './looks'

export interface Stage {
  entries: Entry[]
  current: number
  layers: { index: number; alpha: number }[]
  /** 0 while a title card holds the screen: the small credit fades out then. */
  credit: number
}

export function stage(env: LookEnv, lead = 0.3): Stage {
  const entries = songEntries(env, lead)
  if (!entries.length) return { entries, current: 0, layers: [], credit: 1 }
  const current = activeEntry(entries, env.t)
  const layers = crossfade(env.t, entries.map(e => e.at), current)
  return { entries, current, layers, credit: 1 - cardness(entries, layers) }
}

export interface Block {
  /** Left edge, centre or right edge of the block, following `align`. */
  x: number
  align: 'left' | 'center' | 'right'
  /** Top, middle or bottom of the block, following `anchor`. */
  y: number
  anchor: 'top' | 'middle' | 'bottom'
  width: number
  height: number
  size: number
  weight?: number
  rows?: number
  rowGap?: number
  spacing?: number
}

/**
 * Draw a line with its karaoke wipe. Characters are uncovered by a rising mask when the line
 * arrives and never move, so their edges stay steady.
 */
export function paintLyric(env: LookEnv, line: MvLine, b: Block, born: number, sung: string, unsung: string, card = false): { top: number; bottom: number } {
  const { ctx, r, t } = env
  const weight = b.weight ?? 900
  // A short title stays on one row; a long one may wrap rather than shrink to a caption.
  const rows = card && Array.from(line.text).length <= 8 ? 1 : b.rows ?? 2
  const layout = fitLine(env, line, b.size * r.scene.lyric_scale, b.width, b.height, weight, rows, b.rowGap ?? 1.2, b.spacing ?? 0.02)
  const size = layout.size
  const top = b.anchor === 'top' ? b.y : b.anchor === 'middle' ? b.y - layout.height / 2 : b.y - layout.height
  ctx.save()
  ctx.font = fontString(weight, size, r.stack)
  ctx.textAlign = 'left'
  ctx.textBaseline = 'alphabetic'
  // The whole line is uncovered within a quarter second of starting, however many letters it has.
  const count = layout.rows.reduce((sum, row) => sum + row.glyphs.length, 0)
  const stagger = Math.min(0.022, 0.24 / Math.max(1, count))
  let i = 0
  layout.rows.forEach((row, ri) => {
    const rx = Math.round(b.align === 'center' ? b.x - row.width / 2 : b.align === 'right' ? b.x - row.width : b.x)
    const y = Math.round(top + size * 0.92 + ri * layout.rowHeight)
    for (const g of row.glyphs) {
      if (g.space) continue
      const k = easeOutCubic(clamp((t - born - 0.08 - i++ * stagger) / 0.4))
      if (k <= 0) continue
      ctx.save()
      ctx.beginPath()
      ctx.rect(rx + g.x - size * 0.1, y + size * 0.3 - size * 1.4 * k, g.w + size * 0.2, size * 1.4 * k)
      ctx.clip()
      ctx.fillStyle = wipeStyle(ctx, rx + g.x - size * 0.04, rx + g.x + g.w + size * 0.04, progress(t, g), sung, unsung, 'x')
      ctx.fillText(g.ch, rx + g.x, y)
      ctx.restore()
    }
  })
  ctx.restore()
  return { top, bottom: top + layout.height }
}

/** Title over artist, faded out while a title card already shows them. */
export function paintCredit(env: LookEnv, x: number, y: number, size: number, color: string, alpha: number, opts: { align?: CanvasTextAlign; maxWidth?: number } = {}) {
  const { ctx, r } = env
  if (!r.scene.show_title || !r.title || alpha <= 0.01) return
  ctx.save()
  ctx.globalAlpha = alpha
  label(ctx, r.title, x, y, fontString(900, size, r.stack), color, { align: opts.align, spacing: size * 0.1, maxWidth: opts.maxWidth })
  label(ctx, r.artist, x, y + size * 0.82, fontString(700, size * 0.4, r.stack), rgba(color, 0.68), { align: opts.align, spacing: size * 0.13, maxWidth: opts.maxWidth })
  ctx.restore()
}
