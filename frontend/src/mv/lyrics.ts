// Lyric typesetting, karaoke wipes and line timing shared by the looks.

import type { MvLine } from './types'
import { clamp } from './rng'

export interface Glyph {
  ch: string
  x: number
  w: number
  start: number
  end: number
  wordIndex: number
  space: boolean
}

export interface Row {
  glyphs: Glyph[]
  width: number
}

export interface LineLayout {
  rows: Row[]
  size: number
  rowHeight: number
  width: number
  height: number
}

export interface TextStyle {
  stack: string
  weight: number
  ink: string
  accent: string
  dimAlpha: number
  shadow: boolean
  letterSpacing: number // em
}

const NO_BREAK_BEFORE = new Set('，。！？、；：」』）】》〉…—,.!?;:)]}’”~ーぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ')
const NO_BREAK_AFTER = new Set('「『（【《〈([{‘“')

const isWide = (ch: string) => /[\u2e80-\u9fff\u3000-\u30ff\uac00-\ud7af\uff00-\uffef]/.test(ch)

export function fontString(weight: number, size: number, stack: string) {
  return `${weight} ${Math.max(1, Math.round(size * 10) / 10)}px ${stack}`
}

function glyphsFor(ctx: OffscreenCanvasRenderingContext2D, line: MvLine, spacingPx: number): Glyph[] {
  const out: Glyph[] = []
  line.words.forEach((word, wi) => {
    if (word.space && out.length) {
      out.push({ ch: ' ', x: 0, w: ctx.measureText(' ').width + spacingPx, start: word.start, end: word.start, wordIndex: wi, space: true })
    }
    const chars = Array.from(word.text)
    const span = Math.max(0.02, word.end - word.start)
    // Latin words reveal across the whole word; CJK tokens are usually one char.
    chars.forEach((ch, ci) => {
      const a = word.start + (span * ci) / chars.length
      const b = word.start + (span * (ci + 1)) / chars.length
      out.push({ ch, x: 0, w: ctx.measureText(ch).width + spacingPx, start: a, end: b, wordIndex: wi, space: false })
    })
  })
  return out
}

function breakAllowed(glyphs: Glyph[], i: number): boolean {
  // break between glyphs[i-1] and glyphs[i]
  const prev = glyphs[i - 1]
  const next = glyphs[i]
  if (!prev || !next) return false
  if (NO_BREAK_BEFORE.has(next.ch) || NO_BREAK_AFTER.has(prev.ch)) return false
  if (next.space || prev.space) return true
  if (isWide(prev.ch) || isWide(next.ch)) return true
  return false // inside a latin word
}

function rowOf(glyphs: Glyph[]): Row {
  let trimmed = glyphs
  while (trimmed.length && trimmed[0].space) trimmed = trimmed.slice(1)
  while (trimmed.length && trimmed[trimmed.length - 1].space) trimmed = trimmed.slice(0, -1)
  let x = 0
  const placed = trimmed.map(g => {
    const c = { ...g, x }
    x += g.w
    return c
  })
  return { glyphs: placed, width: x }
}

function splitRows(glyphs: Glyph[], maxWidth: number, maxRows: number): Row[] | null {
  const total = rowOf(glyphs)
  if (total.width <= maxWidth) return [total]
  if (maxRows < 2) return null
  const candidates: number[] = []
  for (let i = 1; i < glyphs.length; i++) if (breakAllowed(glyphs, i)) candidates.push(i)
  let best: Row[] | null = null
  let bestCost = Infinity
  for (const i of candidates) {
    const a = rowOf(glyphs.slice(0, i))
    const b = rowOf(glyphs.slice(i))
    if (a.width > maxWidth || b.width > maxWidth) continue
    const shortRow = Math.min(a.glyphs.filter(g => !g.space).length, b.glyphs.filter(g => !g.space).length)
    let cost = Math.abs(a.width - b.width)
    if (shortRow < 2) cost += maxWidth * 2
    if (/[，。！？、,.!?]/.test(glyphs[i - 1].ch)) cost -= maxWidth * 0.15
    if (/[のがをにはでとてへな]/.test(glyphs[i - 1].ch)) cost -= maxWidth * 0.12
    if (glyphs[i - 1].space || glyphs[i].space) cost -= maxWidth * 0.05
    // prefer the first row slightly longer, which reads more naturally
    if (b.width > a.width) cost += (b.width - a.width) * 0.15
    if (cost < bestCost) {
      bestCost = cost
      best = [a, b]
    }
  }
  if (best) return best
  if (maxRows < 3) return null
  // greedy three rows
  const rows: Row[] = []
  let startIdx = 0
  let acc = 0
  let lastBreak = -1
  for (let i = 0; i < glyphs.length; i++) {
    if (i > startIdx && breakAllowed(glyphs, i)) lastBreak = i
    acc += glyphs[i].w
    if (acc > maxWidth && lastBreak > startIdx) {
      rows.push(rowOf(glyphs.slice(startIdx, lastBreak)))
      startIdx = lastBreak
      acc = glyphs.slice(startIdx, i + 1).reduce((s, g) => s + g.w, 0)
    }
  }
  rows.push(rowOf(glyphs.slice(startIdx)))
  return rows.length <= 3 && rows.every(r => r.width <= maxWidth * 1.02) ? rows : null
}

export class LyricTypesetter {
  private cache = new Map<string, LineLayout>()
  constructor(private ctx: OffscreenCanvasRenderingContext2D) {}

  layout(line: MvLine, size: number, maxWidth: number, style: TextStyle, maxRows = 2, rowGap = 1.28): LineLayout {
    const key = `${line.index}|${line.track}|${size.toFixed(2)}|${maxWidth.toFixed(1)}|${style.weight}|${style.stack}|${maxRows}|${style.letterSpacing}|${rowGap}`
    const hit = this.cache.get(key)
    if (hit) return hit
    const ctx = this.ctx
    let s = size
    let rows: Row[] | null = null
    for (let attempt = 0; attempt < 8 && !rows; attempt++) {
      ctx.font = fontString(style.weight, s, style.stack)
      rows = splitRows(glyphsFor(ctx, line, style.letterSpacing * s), maxWidth, maxRows)
      if (!rows) s *= 0.92
    }
    if (!rows) {
      ctx.font = fontString(style.weight, s, style.stack)
      rows = splitRows(glyphsFor(ctx, line, style.letterSpacing * s), maxWidth * 1.5, 3) ?? [rowOf(glyphsFor(ctx, line, 0))]
    }
    const rowHeight = s * rowGap
    const out: LineLayout = {
      rows,
      size: s,
      rowHeight,
      width: Math.max(...rows.map(r => r.width)),
      height: rowHeight * (rows.length - 1) + s * 1.12,
    }
    this.cache.set(key, out)
    return out
  }
}

const SOFT = 0.08

/**
 * Fill for a sung/unsung wipe across [from, to]. It is continuous in `p`: all `unsung` at 0,
 * all `sung` at 1, and drawn with a single fill so edges never change weight.
 */
export function wipeStyle(ctx: OffscreenCanvasRenderingContext2D, from: number, to: number, p: number, sung: string, unsung: string, axis: 'x' | 'y'): CanvasGradient {
  // Always a gradient, even at 0 and 1: the canvas rasterises gradient-filled text with a
  // different weight from solid-filled text, so switching styles makes glyphs visibly jump.
  const at = clamp(p) * (1 + SOFT) - SOFT / 2
  const a = from + (to - from) * (at - SOFT / 2)
  const b = from + (to - from) * (at + SOFT / 2)
  const g = axis === 'x' ? ctx.createLinearGradient(a, 0, b, 0) : ctx.createLinearGradient(0, a, 0, b)
  g.addColorStop(0, sung)
  g.addColorStop(1, unsung)
  return g
}

/** When each line takes the stage: `lead` seconds early, but never before the previous one ends. */
export function switchTimes(lines: MvLine[], lead: number): number[] {
  return lines.map((line, i) => (i === 0 ? Math.max(0, line.start - lead) : clamp(line.start - lead, Math.min(lines[i - 1].end, line.start), line.start)))
}

/** Index of the last line whose switch time has passed, -1 before the first. */
export function activeLine(times: number[], t: number): number {
  let index = -1
  while (index + 1 < times.length && times[index + 1] <= t) index++
  return index
}
