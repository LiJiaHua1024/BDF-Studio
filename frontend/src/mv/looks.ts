// The poster look (kinetic) and the pieces every look shares: artwork cropping, labels, the
// song's entries and the cover-derived colour schemes.
//
// Continuity rule: every value drawn here is a continuous function of `t`. Nothing may
// switch on or off at a syllable, line or beat boundary; it has to wipe, fade or slide.

import type { MvLine } from './types'
import type { MusicClock } from './music'
import type { ResolvedScene } from './scene'
import { hexToRgb, mixOklch, rgba, rgbToOklch, tone, type Palette } from './color'
import { clamp, easeInOutCubic, easeOutCubic, lerp, pick, rand, smoothstep } from './rng'
import { activeLine, fontString, switchTimes, wipeStyle, type Glyph, type LineLayout, type LyricTypesetter, type TextStyle } from './lyrics'

type C2D = OffscreenCanvasRenderingContext2D

export interface LookArt {
  src: CanvasImageSource
  w: number
  h: number
}

export interface LookEnv {
  ctx: C2D
  W: number
  H: number
  r: ResolvedScene
  clock: MusicClock
  ts: LyricTypesetter
  t: number
  /** The big picture: the uploaded background image or video, else the cover. */
  art: LookArt
  cover: LookArt
  /** Beat pulse, already ramped so it never pops. */
  pulse: number
  /** Average luminance of the big picture, for keeping art-filled letters legible. */
  artLum: number
}

export interface Rect { x: number; y: number; w: number; h: number }

/** Draw `art` covering `rect`, keeping image point (fx, fy) as close to (ax, ay) of the rect as the crop allows. */
export function drawArt(ctx: C2D, art: LookArt, rect: Rect, opts: { fx?: number; fy?: number; ax?: number; ay?: number; zoom?: number } = {}) {
  if (rect.w <= 0 || rect.h <= 0) return
  const s = Math.max(rect.w / art.w, rect.h / art.h) * (opts.zoom ?? 1)
  const dw = art.w * s
  const dh = art.h * s
  const dx = clamp(rect.x + rect.w * (opts.ax ?? 0.5) - dw * (opts.fx ?? 0.5), rect.x + rect.w - dw, rect.x)
  const dy = clamp(rect.y + rect.h * (opts.ay ?? 0.5) - dh * (opts.fy ?? 0.5), rect.y + rect.h - dh, rect.y)
  ctx.save()
  ctx.beginPath()
  ctx.rect(rect.x, rect.y, rect.w, rect.h)
  ctx.clip()
  ctx.imageSmoothingQuality = 'high'
  ctx.drawImage(art.src, dx, dy, dw, dh)
  ctx.restore()
}

export function label(ctx: C2D, str: string, x: number, y: number, font: string, color: string, opts: { align?: CanvasTextAlign; spacing?: number; maxWidth?: number } = {}) {
  if (!str) return
  ctx.save()
  ctx.font = font
  ctx.fillStyle = color
  ctx.textAlign = opts.align ?? 'left'
  ctx.textBaseline = 'alphabetic'
  ctx.letterSpacing = `${opts.spacing ?? 0}px`
  // Too long: shrink the whole label. fillText's maxWidth would squeeze the letterforms instead.
  const k = opts.maxWidth ? Math.min(1, opts.maxWidth / Math.max(1, ctx.measureText(str).width)) : 1
  ctx.translate(x, y)
  ctx.scale(k, k)
  ctx.fillText(str, 0, 0)
  ctx.restore()
}

/** Largest size at or below `size` whose rendered width fits `maxWidth`. */
export function fitSize(ctx: C2D, str: string, weight: number, size: number, stack: string, maxWidth: number, spacingEm = 0): number {
  ctx.save()
  ctx.font = fontString(weight, size, stack)
  const width = ctx.measureText(str).width + Array.from(str).length * size * spacingEm
  ctx.restore()
  return width > maxWidth ? size * (maxWidth / width) : size
}

export function style(env: LookEnv, weight: number, letterSpacing = 0): TextStyle {
  return { stack: env.r.stack, weight, ink: env.r.palette.ink, accent: env.r.palette.accent, dimAlpha: 0.5, shadow: false, letterSpacing }
}

/** Big layout of a line that also respects the available height. */
export function fitLine(env: LookEnv, line: MvLine, size: number, w: number, h: number, weight: number, maxRows: number, rowGap: number, spacing: number): LineLayout {
  let s = size
  let layout = env.ts.layout(line, s, w, style(env, weight, spacing), maxRows, rowGap)
  for (let i = 0; i < 10 && layout.height > h; i++) {
    s *= 0.9
    layout = env.ts.layout(line, s, w, style(env, weight, spacing), maxRows, rowGap)
  }
  return layout
}

export function progress(t: number, g: { start: number; end: number }): number {
  return clamp((t - g.start) / Math.max(0.05, g.end - g.start))
}

/** Alpha of the outgoing and incoming line around a switch: the old one is nearly gone before the new one shows. */
export function crossfade(t: number, times: number[], index: number) {
  const enter = (i: number) => (i < 0 ? 1 : smoothstep(0, 0.24, t - times[i] - 0.14))
  const layers: { index: number; alpha: number }[] = []
  if (index >= 0) {
    const out = 1 - smoothstep(0, 0.17, t - times[index])
    if (out > 0) layers.push({ index: index - 1, alpha: out * enter(index - 1) })
  }
  layers.push({ index, alpha: enter(index) })
  return layers
}

const scratches = new Map<string, OffscreenCanvas>()

/** A reusable off-screen layer, cleared and reset on every call. */
export function scratchCanvas(key: string, width: number, height: number): { canvas: OffscreenCanvas; ctx: C2D } {
  let canvas = scratches.get(key)
  const w = Math.max(1, Math.ceil(width))
  const h = Math.max(1, Math.ceil(height))
  if (!canvas) scratches.set(key, (canvas = new OffscreenCanvas(w, h)))
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w
    canvas.height = h
  }
  const ctx = canvas.getContext('2d')!
  ctx.setTransform(1, 0, 0, 1, 0, 0)
  ctx.globalAlpha = 1
  ctx.globalCompositeOperation = 'source-over'
  ctx.clearRect(0, 0, w, h)
  return { canvas, ctx }
}

/** One screen of the song: a lead line, or a title card before and after them. */
export interface Entry {
  line: MvLine
  at: number
  card: boolean
}

function tokenizeTitleWords(title: string) {
  const tokens: { text: string; start: number; end: number; pitch: number; space: boolean }[] = []
  let buffer = ''
  let pendingSpace = false
  const flush = () => {
    if (!buffer) return
    tokens.push({ text: buffer, start: -10, end: -9, pitch: 60, space: pendingSpace && tokens.length > 0 })
    buffer = ''
    pendingSpace = false
  }
  for (const ch of Array.from(title)) {
    if (/\s/.test(ch)) {
      flush()
      if (tokens.length > 0) pendingSpace = true
    } else if (isWide(ch)) {
      flush()
      tokens.push({ text: ch, start: -10, end: -9, pitch: 60, space: pendingSpace && tokens.length > 0 })
      pendingSpace = false
    } else {
      buffer += ch
    }
  }
  flush()
  return tokens
}

function titleLine(title: string, index: number): MvLine {
  // Timed in the past so its characters count as sung.
  const words = tokenizeTitleWords(title)
  return { start: -10, end: -9, text: title, words, track: '__title', role: 'lead', index }
}

export function songEntries(env: LookEnv, lead: number): Entry[] {
  const lines = env.clock.leadLines
  const times = switchTimes(lines, lead)
  const title = env.r.scene.show_title ? env.r.title : ''
  const out: Entry[] = []
  // The opening screen is dated before zero so the very first frame shows it in full.
  if (title) out.push({ line: titleLine(title, -1), at: -1, card: true })
  lines.forEach((line, i) => out.push({ line, at: !title && i === 0 ? -1 : times[i], card: false }))
  const last = lines[lines.length - 1]
  if (title && last && last.end + 3 < env.clock.tl.duration) out.push({ line: titleLine(title, -2), at: last.end + 1.8, card: true })
  return out
}

/** How much of the frame is a title card right now (0..1), for fading credits in and out. */
export function cardness(entries: Entry[], layers: { index: number; alpha: number }[]): number {
  return clamp(layers.reduce((sum, layer) => sum + (entries[layer.index]?.card ? layer.alpha : 0), 0))
}

/** Index of the entry on screen at `t`. */
export function activeEntry(entries: Entry[], t: number): number {
  let index = 0
  while (index + 1 < entries.length && entries[index + 1].at <= t) index++
  return index
}

// ---------------------------------------------------------------- poster

type Kind = 'rows' | 'columns' | 'hero' | 'split' | 'giant'
type Align = 'left' | 'center' | 'right'

/** One poster composition; rectangles are fractions of the frame. */
interface Comp {
  id: string
  kind: Kind
  art: Rect
  text: Rect
  align: Align
  meta: { x: number; y: number; align: Align }
  wipe: 'left' | 'right' | 'up' | 'down'
}

const box = (x: number, y: number, w: number, h: number): Rect => ({ x, y, w, h })

const WIDE: Comp[] = [
  { id: 'side', kind: 'rows', art: box(0.74, 0, 0.26, 1), text: box(0.05, 0.2, 0.63, 0.62), align: 'left', meta: { x: 0.052, y: 0.1, align: 'left' }, wipe: 'left' },
  { id: 'columns', kind: 'columns', art: box(0, 0, 0.44, 1), text: box(0.5, 0.11, 0.43, 0.8), align: 'right', meta: { x: 0.49, y: 0.075, align: 'left' }, wipe: 'right' },
  { id: 'band', kind: 'rows', art: box(0, 0, 1, 0.44), text: box(0.05, 0.5, 0.9, 0.38), align: 'center', meta: { x: 0.5, y: 0.945, align: 'center' }, wipe: 'up' },
  { id: 'hero', kind: 'hero', art: box(0.68, 0.09, 0.27, 0.48), text: box(0.055, 0.06, 0.9, 0.88), align: 'left', meta: { x: 0.95, y: 0.92, align: 'right' }, wipe: 'down' },
  { id: 'giant', kind: 'giant', art: box(1, 0, 0, 1), text: box(0.05, 0.12, 0.9, 0.74), align: 'center', meta: { x: 0.5, y: 0.93, align: 'center' }, wipe: 'up' },
  { id: 'split', kind: 'split', art: box(0.34, 0, 0.32, 1), text: box(0.05, 0.08, 0.9, 0.79), align: 'center', meta: { x: 0.04, y: 0.955, align: 'left' }, wipe: 'down' },
  { id: 'floor', kind: 'rows', art: box(0, 0.6, 1, 0.4), text: box(0.05, 0.1, 0.9, 0.44), align: 'right', meta: { x: 0.05, y: 0.09, align: 'left' }, wipe: 'right' },
]

const NARROW: Comp[] = [
  { id: 'side', kind: 'rows', art: box(0, 0, 1, 0.46), text: box(0.07, 0.52, 0.79, 0.23), align: 'left', meta: { x: 0.07, y: 0.495, align: 'left' }, wipe: 'up' },
  { id: 'columns', kind: 'columns', art: box(0, 0, 1, 0.34), text: box(0.08, 0.39, 0.77, 0.37), align: 'right', meta: { x: 0.07, y: 0.37, align: 'left' }, wipe: 'right' },
  { id: 'floor', kind: 'rows', art: box(0, 0.58, 1, 0.42), text: box(0.07, 0.14, 0.79, 0.36), align: 'left', meta: { x: 0.07, y: 0.11, align: 'left' }, wipe: 'down' },
  { id: 'giant', kind: 'giant', art: box(0, 1, 1, 0), text: box(0.07, 0.2, 0.79, 0.52), align: 'center', meta: { x: 0.47, y: 0.13, align: 'center' }, wipe: 'up' },
  { id: 'hero', kind: 'hero', art: box(0, 0, 1, 0.3), text: box(0.07, 0.34, 0.79, 0.42), align: 'left', meta: { x: 0.07, y: 0.33, align: 'left' }, wipe: 'left' },
]

const SQUARE: Comp[] = [
  { id: 'side', kind: 'rows', art: box(0, 0, 1, 0.4), text: box(0.07, 0.5, 0.86, 0.4), align: 'left', meta: { x: 0.07, y: 0.47, align: 'left' }, wipe: 'up' },
  { id: 'columns', kind: 'columns', art: box(0, 0, 1, 0.3), text: box(0.08, 0.37, 0.84, 0.57), align: 'right', meta: { x: 0.07, y: 0.355, align: 'left' }, wipe: 'right' },
  { id: 'floor', kind: 'rows', art: box(0, 0.64, 1, 0.36), text: box(0.07, 0.17, 0.86, 0.4), align: 'left', meta: { x: 0.07, y: 0.08, align: 'left' }, wipe: 'down' },
  { id: 'giant', kind: 'giant', art: box(0, 1, 1, 0), text: box(0.07, 0.14, 0.86, 0.72), align: 'center', meta: { x: 0.5, y: 0.94, align: 'center' }, wipe: 'up' },
  { id: 'hero', kind: 'hero', art: box(0, 0, 1, 0.28), text: box(0.07, 0.35, 0.86, 0.58), align: 'left', meta: { x: 0.07, y: 0.335, align: 'left' }, wipe: 'left' },
]

/** Compositions drawn for the frame's shape. */
function compsFor(W: number, H: number): Comp[] {
  return W / H > 1.2 ? WIDE : H / W > 1.2 ? NARROW : SQUARE
}

export const isWide = (ch: string) => /[\u2e80-\u9fff\u3000-\u30ff\uac00-\ud7af\uff00-\uffef]/.test(ch)

function eligible(comp: Comp, line: MvLine): boolean {
  const chars = Array.from(line.text.replace(/\s/g, ''))
  const cjk = chars.filter(isWide).length >= chars.length * 0.8
  if (comp.kind === 'columns') return cjk && chars.length >= 3 && chars.length <= 12
  if (comp.kind === 'split') return cjk && chars.length >= 4 && chars.length <= 12
  if (comp.kind === 'hero') return line.words.length >= 4
  if (comp.kind === 'giant') return chars.length <= 10
  return true
}

/** A different composition for every line, never repeating either of the last two. */
function sequence(lines: MvLine[], comps: Comp[], seed: number): Comp[] {
  const out: Comp[] = []
  lines.forEach((line, i) => {
    if (i === 0) {
      out.push(comps[0])
      return
    }
    const recent = [out[i - 1], out[i - 2]]
    let options = comps.filter(c => !recent.includes(c) && eligible(c, line))
    if (!options.length) options = comps.filter(c => c !== out[i - 1] && eligible(c, line))
    out.push(pick(seed, `poster${i}`, options.length ? options : [comps[0]]))
  })
  return out
}

interface Placed { g: Glyph; x: number; y: number; size: number; axis: 'x' | 'y' }

function glyphsOf(env: LookEnv, line: MvLine, size: number): Glyph[] {
  return env.ts.layout(line, size, 1e7, style(env, 900, 0), 1).rows[0].glyphs.filter(g => !g.space)
}

/** A vertical column of glyphs centred on `cx`, starting at `top`. */
function column(glyphs: Glyph[], cx: number, top: number, size: number): Placed[] {
  return glyphs.map((g, i) => ({ g, x: cx - g.w / 2, y: top + i * size * 1.02 + size * 0.88, size, axis: 'y' as const }))
}

function placeLine(env: LookEnv, comp: Comp, line: MvLine, area: Rect, align: Align, tall: boolean): { glyphs: Placed[]; box: Rect } {
  const { r } = env
  const ls = r.scene.lyric_scale
  const u = Math.min(env.W, env.H) / 1080
  const anchor = (width: number) => (align === 'left' ? area.x : align === 'right' ? area.x + area.w - width : area.x + (area.w - width) / 2)

  if (comp.kind === 'columns' || comp.kind === 'split') {
    const probe = glyphsOf(env, line, 100)
    const perCol = comp.kind === 'split' || probe.length > 6 ? Math.ceil(probe.length / 2) : probe.length
    if (comp.kind === 'split') {
      // Read right to left: the first half stands on the right of the art, the rest on the left.
      const side = env.W * 0.25
      const size = Math.min((side * 0.82) * ls, area.h / (perCol * 1.04))
      const glyphs = glyphsOf(env, line, size)
      const head = glyphs.slice(0, perCol)
      const tail = glyphs.slice(perCol)
      const height = perCol * size * 1.02
      return {
        glyphs: [...column(head, env.W * 0.83, area.y, size), ...column(tail, env.W * 0.17, area.y + area.h - tail.length * size * 1.02, size)],
        box: { x: area.x, y: area.y, w: area.w, h: height },
      }
    }
    const cols = Math.ceil(probe.length / perCol)
    const size = Math.min(area.w / (cols * 1.14), area.h / (perCol * 1.02 + (cols - 1) * 0.34), (tall ? 270 : 330) * u * ls)
    const glyphs = glyphsOf(env, line, size)
    const width = cols * size * 1.14
    const height = (perCol * 1.02 + (cols - 1) * 0.34) * size
    const x0 = anchor(width)
    const y0 = area.y + (area.h - height) / 2
    const placed: Placed[] = []
    for (let c = 0; c < cols; c++) {
      const cx = x0 + width - (c + 0.5) * size * 1.14
      placed.push(...column(glyphs.slice(c * perCol, (c + 1) * perCol), cx, y0 + c * size * 0.34, size))
    }
    return { glyphs: placed, box: { x: x0, y: y0, w: width, h: height } }
  }

  if (comp.kind === 'hero') {
    const cjk = Array.from(line.text).filter(isWide).length >= Array.from(line.text).length * 0.6
    const headWords = cjk ? 2 : 1
    const head: MvLine = { ...line, index: line.index + 200000, words: line.words.slice(0, headWords) }
    const tail: MvLine = { ...line, index: line.index + 300000, words: line.words.slice(headWords) }
    const headW = area.w * (tall ? 1 : 0.66)
    const probe = glyphsOf(env, head, 100)
    const probeWidth = probe.reduce((sum, g) => sum + g.w, 0) || 100
    const size = Math.min((100 * headW) / probeWidth, area.h * (tall ? 0.56 : 0.62)) * Math.min(1, ls)
    const big = glyphsOf(env, head, size)
    const small = fitLine(env, tail, size * 0.36, area.w * (tall ? 1 : 0.94), area.h * 0.3, 900, 1, 1.1, 0)
    const height = size * 1.04 + small.height
    const y0 = area.y + (area.h - height) / 2
    let x = area.x
    const placed: Placed[] = big.map(g => {
      const out: Placed = { g, x, y: y0 + size * 0.88, size, axis: 'x' }
      x += g.w
      return out
    })
    for (const row of small.rows) {
      for (const g of row.glyphs) if (!g.space) placed.push({ g, x: area.x + size * 0.03 + g.x, y: y0 + size * 1.04 + small.size * 0.92, size: small.size, axis: 'x' })
    }
    return { glyphs: placed, box: { x: area.x, y: y0, w: area.w, h: height } }
  }

  const giant = comp.kind === 'giant'
  const size = (giant ? (tall ? 250 : 420) : tall ? 190 : 290) * u * ls
  // Two rows: a third row tends to split a word in half.
  const layout = fitLine(env, line, size, area.w, area.h, 900, 2, 1.08, -0.02)
  const y0 = area.y + (area.h - layout.height) / 2
  const placed: Placed[] = []
  layout.rows.forEach((row, ri) => {
    const x0 = anchor(row.width)
    for (const g of row.glyphs) if (!g.space) placed.push({ g, x: x0 + g.x, y: y0 + layout.size * 0.9 + ri * layout.rowHeight, size: layout.size, axis: 'x' })
  })
  return { glyphs: placed, box: { x: anchor(layout.width), y: y0, w: layout.width, h: layout.height } }
}

/**
 * Hollow until sung. A sung glyph is the plain font fill, so dense characters keep their
 * counters; the outline belongs to the unsung part and wipes away with it. Both fills are
 * gradients at every progress value, so nothing changes weight from one frame to the next.
 */
function posterGlyph(ctx: C2D, p: Placed, stack: string, value: number, palette: Palette) {
  const { g, x, y, size, axis } = p
  const wipe = (sung: string, unsung: string) =>
    axis === 'x'
      ? wipeStyle(ctx, x - size * 0.06, x + g.w + size * 0.06, value, sung, unsung, 'x')
      : wipeStyle(ctx, y - size * 0.94, y + size * 0.18, value, sung, unsung, 'y')
  ctx.font = fontString(900, size, stack)
  ctx.lineJoin = 'round'
  ctx.lineWidth = Math.max(2, size * 0.022)
  ctx.strokeStyle = wipe(rgba(palette.ink, 0), palette.ink)
  ctx.strokeText(g.ch, x, y)
  ctx.fillStyle = wipe(palette.ink, palette.base)
  ctx.fillText(g.ch, x, y)
}

function posterScene(env: LookEnv, index: number, times: number[], comps: Comp[]) {
  const { ctx, W, H, r, t, art, clock } = env
  const lines = clock.leadLines
  const line = index >= 0 ? lines[index] : null
  const u = Math.min(W, H) / 1080
  const wide = W / H > 1.2
  const tall = !wide
  const comp = index >= 0 ? comps[index] : compsFor(W, H)[0]
  const chorus = !!line && clock.section(line.start + 0.01)?.kind === 'chorus'
  const palette = (comp.kind === 'giant') !== chorus ? r.altPalette : r.palette
  const { base, ink, accent } = palette
  const flip = r.variant.flip
  const mirror = (b: Rect): Rect => ({ x: (flip ? 1 - b.x - b.w : b.x) * W, y: b.y * H, w: b.w * W, h: b.h * H })
  const side = (a: Align): Align => (!flip || a === 'center' ? a : a === 'left' ? 'right' : 'left')

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)
  const zoom = 1.07 + 0.05 * Math.sin(t * 0.11 + index * 1.7)
  const artRect = mirror(comp.art)
  drawArt(ctx, art, artRect, { fy: 0.56, fx: 0.5 + 0.03 * Math.sin(t * 0.07 + index), zoom })

  const small = fontString(700, 42 * u, r.stack)
  if (r.scene.show_title) {
    const meta = [r.title, r.artist].filter(Boolean).join('　')
    const mx = (flip ? 1 - comp.meta.x : comp.meta.x) * W
    label(ctx, meta, mx, comp.meta.y * H, fontString(800, 30 * u, r.stack), ink, { align: side(comp.meta.align), spacing: 6 * u, maxWidth: W * 0.42 })
  }

  const area = mirror(comp.text)
  const align = side(comp.align)
  if (!line) {
    // Intro: the song title is the poster.
    if (!r.title || !r.scene.show_title) return
    const head: MvLine = { start: 0, end: 0, text: r.title, words: [{ text: r.title, start: 0, end: 0, pitch: 60, space: false }], track: '__title', role: 'lead', index: -1 }
    const size = (wide ? 250 : 170) * u
    const oneRow = fitSize(ctx, r.title, 900, size, r.stack, area.w * 0.96, -0.02)
    const rows = oneRow < size * 0.45 ? 2 : 1
    const layout = fitLine(env, head, rows === 1 ? oneRow : size, area.w, area.h, 900, rows, 1.1, -0.02)
    const top = area.y + (area.h - layout.height) / 2
    ctx.save()
    ctx.textBaseline = 'alphabetic'
    ctx.textAlign = 'left'
    layout.rows.forEach((row, ri) => {
      for (const g of row.glyphs) if (!g.space) posterGlyph(ctx, { g, x: area.x + g.x, y: top + layout.size * 0.9 + ri * layout.rowHeight, size: layout.size, axis: 'x' }, r.stack, 1, palette)
    })
    ctx.restore()
    label(ctx, r.artist, area.x, top + layout.height + 64 * u, small, rgba(ink, 0.7), { spacing: 4 * u })
    return
  }

  const placed = placeLine(env, comp, line, area, align, tall)
  const born = times[index]
  ctx.save()
  ctx.textBaseline = 'alphabetic'
  ctx.textAlign = 'left'
  // Glyphs are uncovered by a rising mask and never move: moving text snaps to whole pixels.
  placed.glyphs.forEach((p, i) => {
    const k = easeOutCubic(clamp((t - born - 0.05 - i * 0.03) / 0.4))
    if (k <= 0) return
    const bottom = p.y + p.size * 0.3
    ctx.save()
    ctx.beginPath()
    ctx.rect(p.x - p.size * 0.2, bottom - p.size * 1.5 * k, p.g.w + p.size * 0.4, p.size * 1.5 * k)
    ctx.clip()
    posterGlyph(ctx, p, r.stack, progress(t, p.g), palette)
    ctx.restore()
  })
  ctx.restore()

  const next = lines[index + 1]
  if (comp.id === 'side' || comp.id === 'floor' || comp.id === 'band') {
    const y = placed.box.y + placed.box.h + 66 * u
    if (next && y < H * 0.92 && (comp.id === 'side')) {
      const x = placed.box.x + 14 * u
      ctx.fillStyle = accent
      ctx.fillRect(x, y - 19 * u, 80 * u, 9 * u)
      label(ctx, next.text, x + 104 * u, y, small, rgba(ink, 0.6), { spacing: 4 * u, maxWidth: area.w - 104 * u })
    } else {
      const prev = lines[index - 1]
      // Skip it where it would run into the title credit above the lyric.
      const clear = wide || comp.meta.y > 0.6 || placed.box.y - 26 * u > comp.meta.y * H + 56 * u
      if (prev && clear) {
        const x = align === 'left' ? placed.box.x + 14 * u : align === 'right' ? placed.box.x + placed.box.w : placed.box.x + placed.box.w / 2
        label(ctx, prev.text, x, placed.box.y - 26 * u, small, rgba(ink, 0.55), { align, spacing: 4 * u, maxWidth: area.w })
      }
    }
  }
}

export function paintPoster(env: LookEnv) {
  const { ctx, W, H, r, t, clock } = env
  const lines = clock.leadLines
  const comps = sequence(lines, compsFor(W, H), r.scene.seed)
  const times = switchTimes(lines, 0.35)
  const index = activeLine(times, t)
  if (index < 0) {
    posterScene(env, -1, times, comps)
    return
  }
  // Each new line wipes its own composition over the previous one.
  const span = Math.min(0.46, (times[index + 1] ?? Infinity) - times[index])
  const k = easeInOutCubic(clamp((t - times[index]) / Math.max(0.05, span)))
  if (k >= 1) {
    posterScene(env, index, times, comps)
    return
  }
  posterScene(env, index - 1, times, comps)
  const comp = comps[index]
  const horizontal = comp.wipe === 'left' || comp.wipe === 'right'
  const edge = comp.wipe === 'left' ? W * k : comp.wipe === 'right' ? W * (1 - k) : comp.wipe === 'down' ? H * k : H * (1 - k)
  ctx.save()
  ctx.beginPath()
  if (comp.wipe === 'left') ctx.rect(0, 0, edge, H)
  else if (comp.wipe === 'right') ctx.rect(edge, 0, W - edge, H)
  else if (comp.wipe === 'down') ctx.rect(0, 0, W, edge)
  else ctx.rect(0, edge, W, H - edge)
  ctx.clip()
  posterScene(env, index, times, comps)
  ctx.restore()
  const bar = (Math.min(W, H) / 1080) * 44 * Math.sin(Math.PI * k)
  ctx.fillStyle = r.palette.accent
  if (horizontal) ctx.fillRect(edge - bar / 2, 0, bar, H)
  else ctx.fillRect(0, edge - bar / 2, W, bar)
}

// ---------------------------------------------------------------- shared by the object looks

/** Energy averaged over a short window: follows the music without jittering. */
export function smooth(t: number, read: (at: number) => number): number {
  let sum = 0
  let weight = 0
  for (let k = -5; k <= 5; k++) {
    const w = 6 - Math.abs(k)
    sum += read(t + k * 0.05) * w
    weight += w
  }
  return sum / weight
}

/** Cover-derived colour schemes; "New variation" steps through them. */
export function lookScheme(kind: 'poster' | 'score' | 'gallery', index: number, vivid: string, second: string): Palette {
  const deep = tone(second, { l: 0.27, minC: 0.07, maxC: 0.1 })
  const warm = tone(vivid, { l: 0.89, minC: 0.05, maxC: 0.09 })
  const paper = tone(vivid, { l: 0.945, c: 0.022 })
  const paperInk = tone(second, { l: 0.28, minC: 0.05, maxC: 0.09 })
  const spot = tone(vivid, { l: 0.64, minC: 0.14, maxC: 0.19 })
  const scheme = ((index % 3) + 3) % 3
  if (kind === 'gallery') {
    // A museum wall: muted and deep in one of the cover's two hues, or pale.
    if (scheme === 2) return { base: tone(vivid, { l: 0.91, minC: 0.015, maxC: 0.03 }), mid: tone(vivid, { l: 0.82, minC: 0.025, maxC: 0.05 }), accent: spot, ink: paperInk, light: true }
    const wall = scheme === 0 ? second : vivid
    return { base: tone(wall, { l: 0.4, minC: 0.05, maxC: 0.08 }), mid: tone(wall, { l: 0.3, minC: 0.04, maxC: 0.07 }), accent: tone(vivid, { l: 0.78, minC: 0.09, maxC: 0.13 }), ink: tone(vivid, { l: 0.95, c: 0.022 }), light: false }
  }
  if (scheme === 2) return { base: paper, mid: kind === 'score' ? tone(vivid, { l: 0.87, minC: 0.05, maxC: 0.08 }) : paper, accent: spot, ink: paperInk, light: true }
  if (kind === 'score') {
    return scheme === 0
      ? { base: tone(second, { l: 0.21, minC: 0.08, maxC: 0.1 }), mid: tone(vivid, { l: 0.66, minC: 0.12, maxC: 0.15 }), accent: tone(vivid, { l: 0.84, minC: 0.09, maxC: 0.13 }), ink: tone(vivid, { l: 0.98, c: 0.008 }), light: false }
      : { base: tone(second, { l: 0.18, minC: 0.04, maxC: 0.06 }), mid: deep, accent: tone(vivid, { l: 0.8, minC: 0.11, maxC: 0.16 }), ink: tone(second, { l: 0.97, c: 0.008 }), light: false }
  }
  if (scheme === 1) return { base: deep, mid: deep, accent: tone(vivid, { l: 0.78, minC: 0.1, maxC: 0.15 }), ink: warm, light: false }
  // Keep the cover's own lightness: a vermilion field wants cream type, a peach field wants dark type.
  const fieldL = clamp(rgbToOklch(hexToRgb(vivid))[0], 0.62, 0.74)
  const field = tone(vivid, { l: fieldL, minC: 0.12, maxC: 0.19 })
  const cream = tone(vivid, { l: 0.96, c: 0.02 })
  const dark = tone(second, { l: 0.26, minC: 0.07, maxC: 0.11 })
  return fieldL < 0.68 ? { base: field, mid: field, accent: dark, ink: cream, light: true } : { base: field, mid: field, accent: cream, ink: dark, light: true }
}
