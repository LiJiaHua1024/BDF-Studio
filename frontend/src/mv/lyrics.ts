// Lyric typesetting and the four lyric display styles.

import type { MvLine } from './types'
import { MusicClock } from './music'
import { clamp, easeInOutCubic, easeOutBack, easeOutCubic, lerp, pick, rand, smoothstep } from './rng'
import { rgba } from './color'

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
    const key = `${line.index}|${line.track}|${size.toFixed(2)}|${maxWidth.toFixed(1)}|${style.weight}|${style.stack}|${maxRows}|${style.letterSpacing}`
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

export type Align = 'left' | 'center' | 'right'

/** Paint a laid-out line. `sung` overrides timing: 0 none, 1 all, undefined = karaoke by time. */
export function paintLine(
  ctx: OffscreenCanvasRenderingContext2D,
  layout: LineLayout,
  x: number,
  top: number,
  align: Align,
  t: number,
  style: TextStyle,
  opts: { alpha: number; scale?: number; sung?: number; karaoke?: boolean; lift?: boolean; originX?: number; originY?: number; revealOnly?: boolean },
) {
  const scale = opts.scale ?? 1
  const size = layout.size
  ctx.save()
  const ox = opts.originX ?? x
  const oy = opts.originY ?? top
  ctx.translate(ox, oy)
  ctx.scale(scale, scale)
  ctx.translate(-ox, -oy)
  ctx.font = fontString(style.weight, size, style.stack)
  ctx.textBaseline = 'alphabetic'
  if (style.shadow) {
    ctx.shadowColor = 'rgba(0,0,0,0.34)'
    ctx.shadowBlur = size * 0.32
    ctx.shadowOffsetY = size * 0.05
  }
  layout.rows.forEach((row, ri) => {
    const rx = align === 'left' ? x : align === 'center' ? x - row.width / 2 : x - row.width
    const baseline = top + size * 0.95 + ri * layout.rowHeight
    for (const g of row.glyphs) {
      if (g.space) continue
      const p = opts.sung !== undefined ? opts.sung : MusicClock.wordProgress(t, g.start, g.end)
      const gx = rx + g.x
      const gy = baseline
      if (opts.revealOnly) {
        ctx.fillStyle = rgba(style.ink, opts.alpha * lerp(style.dimAlpha, 1, easeOutCubic(p)))
      } else if (opts.sung !== undefined) {
        // Inactive list lines already carry their own pastAlpha/futureAlpha; do not double-dim.
        ctx.fillStyle = rgba(style.ink, opts.alpha)
      } else if (p <= 0) {
        ctx.fillStyle = rgba(style.ink, opts.alpha * style.dimAlpha)
      } else if (p >= 1) {
        ctx.fillStyle = rgba(style.ink, opts.alpha)
      } else {
        const grad = ctx.createLinearGradient(gx, 0, gx + g.w, 0)
        const soft = 0.22
        grad.addColorStop(0, rgba(style.ink, opts.alpha))
        grad.addColorStop(clamp(p - soft / 2), rgba(style.ink, opts.alpha))
        grad.addColorStop(clamp(p + soft / 2), rgba(style.ink, opts.alpha * style.dimAlpha))
        grad.addColorStop(1, rgba(style.ink, opts.alpha * style.dimAlpha))
        ctx.fillStyle = grad
      }
      ctx.fillText(g.ch, gx, gy)
    }
  })
  ctx.restore()
}

export interface ListParams {
  x: number
  y: number
  w: number
  h: number
  align: Align
  size: number
  anchor: number // 0..1 of h where the active line top sits
  gap: number // in units of size
  pastAlpha: number
  futureAlpha: number
  inactiveScale: number
  visiblePast: number
  visibleFuture: number
  maxRows: number
  lead: number // seconds before a line starts that the list begins moving
  moveTime: number
}

/** Vertical lyric list (scroll and focus styles). */
export function paintList(
  ctx: OffscreenCanvasRenderingContext2D,
  ts: LyricTypesetter,
  clock: MusicClock,
  t: number,
  style: TextStyle,
  p: ListParams,
) {
  const lines = clock.leadLines
  if (!lines.length) return
  const layouts = lines.map(l => ts.layout(l, p.size, p.w, style, p.maxRows))
  const c = clock.lineIndex(t, p.lead)
  let s: number
  if (c < 0) s = -0.6
  else {
    const k = easeInOutCubic((t - (lines[c].start - p.lead)) / p.moveTime)
    s = c === 0 ? lerp(-0.6, 0, k) : c - 1 + k
  }
  // cumulative offsets
  const offsets: number[] = []
  let acc = 0
  layouts.forEach((l, i) => {
    offsets.push(acc)
    acc += l.height + p.size * p.gap
  })
  const offsetAt = (f: number) => {
    if (f <= 0) return f * (layouts[0].height + p.size * p.gap)
    const i = Math.min(layouts.length - 1, Math.floor(f))
    const frac = f - i
    const next = i + 1 < layouts.length ? offsets[i + 1] : offsets[i] + layouts[i].height + p.size * p.gap
    return offsets[i] + (next - offsets[i]) * frac
  }
  const anchorY = p.y + p.h * p.anchor
  const scroll = offsetAt(s)
  const activeIdx = c
  for (let i = Math.max(0, Math.floor(s - p.visiblePast - 1)); i < Math.min(lines.length, Math.ceil(s + p.visibleFuture + 1)); i++) {
    const line = lines[i]
    const layout = layouts[i]
    const top = anchorY + offsets[i] - scroll
    const d = i - s // >0 future, <0 past
    const activeness = clamp(1 - Math.abs(d))
    const fadeOut = i === activeIdx ? 1 - smoothstep(line.end + 1.4, line.end + 2.4, t) * 0.55 : 1
    let alpha: number
    if (d >= 0) alpha = lerp(p.futureAlpha, 1, activeness) * (1 - smoothstep(p.visibleFuture - 0.6, p.visibleFuture + 0.4, d))
    else alpha = lerp(p.pastAlpha, 1, activeness) * (1 - smoothstep(p.visiblePast - 0.6, p.visiblePast + 0.4, -d))
    alpha *= fadeOut
    // fade strictly inside [p.y, p.y + p.h] so past lines never bleed into title/artist above
    alpha *= smoothstep(p.y, p.y + p.size * 0.65, top) * (1 - smoothstep(p.y + p.h - p.size * 1.1, p.y + p.h, top + layout.height))
    if (alpha <= 0.01) continue
    const scale = lerp(p.inactiveScale, 1, activeness)
    const ox = p.align === 'left' ? p.x : p.align === 'center' ? p.x + p.w / 2 : p.x + p.w
    const isActive = i === activeIdx
    paintLine(ctx, layout, ox, top, p.align, t, style, {
      alpha,
      scale,
      originX: ox,
      originY: top + layout.height / 2,
      sung: isActive ? undefined : i < activeIdx ? 1 : 0,
      lift: isActive,
    })
    if (isActive) {
      const harmony = clock.harmonyLines.find(h => h.start < line.end && line.start < h.end)
      if (harmony) {
        const hl = ts.layout(harmony, p.size * 0.6, p.w, { ...style, weight: Math.max(400, style.weight - 200) }, 2)
        paintLine(ctx, hl, ox, top + layout.height + p.size * 0.18, p.align, t, { ...style, weight: Math.max(400, style.weight - 200) }, { alpha: alpha * 0.8 })
      }
    }
  }
}

export interface SubtitleParams {
  x: number
  baseline: number // y of the top of the block's last row region
  w: number
  size: number
  align: Align
  maxRows: number
  anchorBottom: boolean
}

/** Single centred line that fades in and out (cinema / visualizer). */
export function paintSubtitle(
  ctx: OffscreenCanvasRenderingContext2D,
  ts: LyricTypesetter,
  clock: MusicClock,
  t: number,
  style: TextStyle,
  p: SubtitleParams,
) {
  const lines = clock.leadLines
  const c = clock.lineIndex(t, 0.25)
  for (const i of [c - 1, c]) {
    if (i < 0 || i >= lines.length) continue
    const line = lines[i]
    const next = lines[i + 1]
    const fadeInStart = line.start - 0.25
    const outStart = next ? Math.min(line.end + 0.9, next.start - 0.25) : line.end + 1.2
    const aIn = easeOutCubic((t - fadeInStart) / 0.35)
    const aOut = 1 - easeInOutCubic((t - outStart) / 0.3)
    const alpha = clamp(Math.min(aIn, aOut))
    if (alpha <= 0.01) continue
    const layout = ts.layout(line, p.size, p.w, style, p.maxRows)
    const top = p.anchorBottom ? p.baseline - layout.height : p.baseline
    const rise = (1 - aIn) * p.size * 0.18
    paintLine(ctx, layout, p.x, top + rise, p.align, t, style, { alpha, revealOnly: true })
  }
}

export interface KineticParams {
  W: number
  H: number
  portrait: boolean
  seed: number
  motion: number
  safe: { x: number; y: number; w: number; h: number }
}

type KineticVariant = 'center' | 'stack' | 'vertical' | 'split'

function variantFor(line: MvLine, prev: KineticVariant | null, seed: number, portrait: boolean): KineticVariant {
  const cjk = Array.from(line.text).filter(isWide).length
  const chars = Array.from(line.text.replace(/\s/g, '')).length
  const options: KineticVariant[] = ['center', 'stack', 'split']
  if (cjk >= chars * 0.8 && chars <= (portrait ? 10 : 12) && chars >= 3) options.push('vertical')
  const filtered = options.filter(o => o !== prev)
  return pick(seed, `kv${line.index}`, filtered)
}

/** Kinetic typography: per-character entrances, per-line layouts chosen by seed. */
export function paintKinetic(
  ctx: OffscreenCanvasRenderingContext2D,
  ts: LyricTypesetter,
  clock: MusicClock,
  t: number,
  style: TextStyle,
  p: KineticParams,
) {
  const lines = clock.leadLines
  if (!lines.length) return
  const c = clock.lineIndex(t, 0.12)
  const variants: KineticVariant[] = []
  let prev: KineticVariant | null = null
  for (let i = 0; i <= Math.min(lines.length - 1, Math.max(0, c + 1)); i++) {
    prev = variantFor(lines[i], prev, p.seed, p.portrait)
    variants.push(prev)
  }
  for (const i of [c - 1, c]) {
    if (i < 0 || i >= lines.length) continue
    const line = lines[i]
    const next = lines[i + 1]
    const exitStart = next ? Math.min(line.end + 1.5, next.start - 0.32) : line.end + 1.5
    const exitK = easeInOutCubic((t - exitStart) / 0.3)
    if (exitK >= 1 || t < line.start - 0.2) continue
    const variant = variants[i]
    const { safe } = p
    const base = Math.min(safe.w, safe.h)
    const chars = Array.from(line.text.replace(/\s/g, '')).length
    const glyphAnim = (g: Glyph) => clamp((t - (g.start - 0.06)) / 0.26)
    const draw = (gch: string, gx: number, gy: number, size: number, k: number, color: string, extraAlpha = 1, fromX = 0, fromY = 0) => {
      if (k <= 0) return
      const sc = lerp(1.32, 1, easeOutBack(k, 1.6))
      ctx.save()
      ctx.translate(gx + fromX * (1 - easeOutCubic(k)), gy + fromY * (1 - easeOutCubic(k)))
      ctx.scale(sc, sc)
      ctx.globalAlpha = clamp(k * 1.6) * (1 - exitK) * extraAlpha
      ctx.fillStyle = color
      ctx.font = fontString(style.weight, size, style.stack)
      ctx.textBaseline = 'middle'
      ctx.textAlign = 'center'
      ctx.fillText(gch, 0, 0)
      ctx.restore()
    }
    const lastWord = line.words.length - 1
    const colorFor = (g: Glyph) => (g.wordIndex === lastWord && line.words.length > 1 ? style.accent : style.ink)
    const exitShift = -exitK * base * 0.04
    if (variant === 'vertical') {
      const glyphs = ts.layout(line, base * 0.1, 1e6, style, 1).rows[0].glyphs.filter(g => !g.space)
      const perCol = glyphs.length > 7 ? Math.ceil(glyphs.length / 2) : glyphs.length
      const size = Math.min(base * 0.16, (safe.h * 0.86) / perCol / 1.08)
      const colX = p.portrait ? safe.x + safe.w * 0.74 : safe.x + safe.w * 0.78
      const topY = safe.y + (safe.h - perCol * size * 1.08) / 2 + size / 2
      glyphs.forEach((g, gi) => {
        const col = Math.floor(gi / perCol)
        const row = gi % perCol
        draw(g.ch, colX - col * size * 1.35, topY + row * size * 1.08 + exitShift, size, glyphAnim(g), colorFor(g), 1, 0, -size * 0.4)
      })
      // accent rule
      const k = clamp((t - line.start) / Math.max(0.3, line.end - line.start))
      ctx.save()
      ctx.globalAlpha = 1 - exitK
      ctx.fillStyle = style.accent
      ctx.fillRect(colX + size * 0.85, topY - size * 0.5, Math.max(2, size * 0.05), perCol * size * 1.08 * easeOutCubic(k))
      ctx.restore()
      continue
    }
    if (variant === 'stack') {
      const allChars = line.words.map(w => w.text).join('')
      const cjkLine = Array.from(allChars).filter(isWide).length >= Array.from(allChars).length * 0.6
      let headWords = 1
      if (cjkLine) {
        // Prefer a natural pause or even CJK foot (2 or 4 chars) to avoid slicing 2-char words.
        const maxHead = Math.min(4, line.words.length - 2)
        if (maxHead >= 2) {
          let bestIdx = line.words.length >= 7 ? 4 : 2
          let bestGap = 0.08
          for (let wi = 2; wi <= maxHead; wi++) {
            const gap = line.words[wi].start - line.words[wi - 1].end
            if (gap > bestGap) {
              bestGap = gap
              bestIdx = wi
            }
          }
          // For Japanese lines without an internal pause, prefer breaking after a particle (の/が/を/に/は/で/と/て/へ/な).
          if (bestGap <= 0.08 && /[\u3040-\u309f]/.test(allChars)) {
            for (let wi = maxHead; wi >= 2; wi--) {
              if (/[のがをにはでとてへな]/.test(line.words[wi - 1].text)) {
                bestIdx = wi
                break
              }
            }
          }
          headWords = bestIdx
        } else {
          headWords = Math.max(1, line.words.length - 1)
        }
      } else {
        headWords = Math.max(1, Math.min(line.words.length - 1, Math.round(line.words.length / 3)))
      }
      const headLine: MvLine = { ...line, words: line.words.slice(0, Math.max(1, headWords)) }
      const tailLine: MvLine = { ...line, index: line.index + 100000, words: line.words.slice(headLine.words.length) }
      const headSize = Math.min(base * 0.26, (safe.w * 0.9) / Math.max(1, Array.from(headLine.words.map(w => w.text).join('')).length) / 1.05)
      const head = ts.layout(headLine, headSize, safe.w * 0.92, style, 1)
      const tail = tailLine.words.length ? ts.layout(tailLine, Math.min(headSize * 0.48, base * 0.1), safe.w * 0.86, style, 2) : null
      const blockH = head.height + (tail ? tail.height + head.size * 0.2 : 0)
      const x0 = safe.x + safe.w * 0.04
      let y = safe.y + (safe.h - blockH) / 2 + exitShift
      for (const row of head.rows) {
        for (const g of row.glyphs) if (!g.space) draw(g.ch, x0 + g.x + g.w / 2, y + head.size * 0.55, head.size, glyphAnim(g), colorFor(g), 1, -head.size * 0.5, 0)
        y += head.rowHeight
      }
      y += head.size * 0.2 - head.rowHeight + head.size * 1.1
      if (tail) {
        for (const row of tail.rows) {
          for (const g of row.glyphs) if (!g.space) draw(g.ch, x0 + g.x + g.w / 2, y + tail.size * 0.55, tail.size, glyphAnim(g), colorFor(g), 1, -tail.size * 0.4, 0)
          y += tail.rowHeight
        }
      }
      continue
    }
    if (variant === 'split') {
      const size = Math.min(base * 0.16, (safe.w * 1.5) / Math.max(4, chars) / 1.05)
      const layout = ts.layout(line, size, safe.w * 0.7, style, 2)
      const rows = layout.rows
      const midY = safe.y + safe.h / 2 + exitShift
      rows.forEach((row, ri) => {
        const leftAlign = ri === 0
        const rx = leftAlign ? safe.x + safe.w * 0.04 : safe.x + safe.w * 0.96 - row.width
        const ry = rows.length === 1 ? midY : midY + (ri === 0 ? -1 : 1) * layout.size * 0.94
        for (const g of row.glyphs) if (!g.space) draw(g.ch, rx + g.x + g.w / 2, ry, layout.size, glyphAnim(g), colorFor(g), 1, 0, (ri === 0 ? -1 : 1) * layout.size * 0.35)
      })
      const k = easeOutCubic(clamp((t - line.start) / 0.6))
      ctx.save()
      ctx.globalAlpha = 1 - exitK
      ctx.fillStyle = style.accent
      const ruleW = rows.length === 1 ? safe.w * 0.36 * k : Math.min(rows[1].width, safe.w * 0.42) * k
      const ruleY = rows.length === 1 ? midY + layout.size * 0.78 : midY + layout.size * 1.62
      const ruleX = rows.length === 1 ? safe.x + safe.w * 0.04 : safe.x + safe.w * 0.96 - rows[1].width
      ctx.fillRect(ruleX, ruleY - Math.max(1.5, size * 0.03), ruleW, Math.max(3, size * 0.06))
      ctx.restore()
      continue
    }
    // center
    const size = Math.min(base * 0.2, (safe.w * 1.7) / Math.max(4, chars) / 1.05)
    const layout = ts.layout(line, size, safe.w * 0.88, style, 2)
    const blockTop = safe.y + (safe.h - layout.height) / 2 + exitShift
    layout.rows.forEach((row, ri) => {
      const rx = safe.x + (safe.w - row.width) / 2
      const ry = blockTop + layout.size * 0.55 + ri * layout.rowHeight
      for (const g of row.glyphs) if (!g.space) draw(g.ch, rx + g.x + g.w / 2, ry, layout.size, glyphAnim(g), colorFor(g), 1, 0, layout.size * 0.3)
    })
  }
}

export { rand }
