// Looks built on circles: lyrics riding the rim of a record (vinyl) and breathing rings
// around the artwork (visualizer). Same continuity rule as looks.ts.

import type { MvLine } from './types'
import { mixOklch, rgba } from './color'
import { bandAt, paintBars, paintMelody, paintWave } from './layers'
import { clamp, easeInOutCubic, easeOutCubic, rand, smoothstep } from './rng'
import { fontString, wipeStyle, type Glyph } from './lyrics'
import { activeEntry, cardness, crossfade, drawArt, fitLine, label, progress, scratchCanvas, smooth, songEntries, style, type Entry, type LookEnv, type Rect } from './looks'

// ---------------------------------------------------------------- record

interface Disc {
  cx: number
  cy: number
  r: number
  /** The disc hangs from the top edge and the lyric smiles underneath it. */
  top: boolean
}

function discFor(env: LookEnv): Disc {
  const { W, H, r } = env
  const comp = r.variant.index % 3
  if (H / W > 1.2) {
    if (comp === 2) return { cx: W * 0.47, cy: H * 0.4 - W * 0.86, r: W * 0.86, top: true }
    return { cx: W * (comp === 1 ? 0.62 : 0.47), cy: H * 0.86, r: W * (comp === 1 ? 0.88 : 0.82), top: false }
  }
  if (comp === 2) return { cx: W * 0.5, cy: -H * 0.24, r: H * 0.78, top: true }
  if (comp === 1) return { cx: W * 0.64, cy: H * 1.2, r: H * 0.85, top: false }
  return { cx: W * 0.5, cy: H * 1.25, r: H * 0.82, top: false }
}

let grooves: { key: string; canvas: OffscreenCanvas } | null = null

/** Black vinyl with grooves and a fixed sheen; only the label turns. */
function discFace(radius: number, label: number, seed: number): OffscreenCanvas {
  const key = `${Math.round(radius)}|${Math.round(label)}|${seed}`
  if (grooves?.key === key) return grooves.canvas
  const size = Math.ceil(radius * 2)
  const canvas = new OffscreenCanvas(size, size)
  const g = canvas.getContext('2d')!
  const c = size / 2
  g.fillStyle = '#121016'
  g.beginPath()
  g.arc(c, c, radius, 0, Math.PI * 2)
  g.fill()
  const step = Math.max(2, radius * 0.0047)
  for (let at = label + radius * 0.03, i = 0; at < radius * 0.98; at += step, i++) {
    g.strokeStyle = `rgba(255,255,255,${(0.02 + rand(seed, `gr${i}`) * 0.05).toFixed(3)})`
    g.lineWidth = Math.max(0.8, radius * 0.0014)
    g.beginPath()
    g.arc(c, c, at, 0, Math.PI * 2)
    g.stroke()
  }
  for (const k of [0.32, 0.58, 0.83]) {
    g.strokeStyle = 'rgba(0,0,0,0.9)'
    g.lineWidth = radius * 0.012
    g.beginPath()
    g.arc(c, c, label + (radius - label) * k, 0, Math.PI * 2)
    g.stroke()
  }
  const sheen = g.createConicGradient(-2.2, c, c)
  for (const [at, alpha] of [[0, 0], [0.06, 0.2], [0.14, 0], [0.5, 0], [0.57, 0.16], [0.65, 0], [1, 0]]) sheen.addColorStop(at, `rgba(255,224,212,${alpha})`)
  g.fillStyle = sheen
  g.beginPath()
  g.arc(c, c, radius - 4, 0, Math.PI * 2)
  g.arc(c, c, label, 0, Math.PI * 2, true)
  g.fill()
  grooves = { key, canvas }
  return canvas
}

interface ArcText {
  rows: { glyphs: Glyph[]; radius: number }[]
  size: number
}

/** Fit a line on one or two arcs outside the record. */
function fitArc(env: LookEnv, line: MvLine, disc: Disc, sizeMax: number, ceiling: number): ArcText {
  const { W, H } = env
  const halfWidth = Math.min(disc.cx, W - disc.cx) - W * 0.02
  let size = sizeMax
  for (let attempt = 0; ; attempt++) {
    const gap = size * 0.2
    const outer = disc.r + gap + size
    const maxAngle = Math.min(2.3, 2 * Math.asin(clamp(halfWidth / outer, 0.05, 1)))
    const max = maxAngle * (disc.r + gap + size * 0.5)
    const layout = env.ts.layout(line, size, max, style(env, 900, 0.03), attempt > 2 ? 2 : 1, 1.15)
    const rows = layout.rows
    size = layout.size
    const radii = rows.map((_, i) => disc.r + size * 0.2 + size * 0.5 + (disc.top ? i : rows.length - 1 - i) * size * 1.14)
    const reach = Math.max(...radii) + size * 0.55
    const fits = disc.top ? disc.cy + reach <= H * 0.9 : disc.cy - reach >= ceiling
    if ((fits && rows.every(row => row.width <= max)) || attempt >= 10) return { rows: rows.map((row, i) => ({ glyphs: row.glyphs, radius: radii[i] })), size }
    size *= 0.9
  }
}

/** Draw text centred on the arc; `turn` rotates the whole run around the record. */
function paintArc(env: LookEnv, disc: Disc, glyphs: Glyph[], radius: number, size: number, weight: number, turn: number, fill: (g: OffscreenCanvasRenderingContext2D, glyph: Glyph, from: number, to: number) => string | CanvasGradient) {
  const { ctx, r } = env
  const total = glyphs.reduce((sum, g) => sum + g.w, 0)
  const side = Math.ceil(size * 1.6)
  // Glyphs go through a bitmap so they turn smoothly instead of snapping to pixel rows.
  const sheet = scratchCanvas('arc-glyph', side, side)
  const g = sheet.ctx
  const centre = disc.top ? Math.PI / 2 : -Math.PI / 2
  const dir = disc.top ? -1 : 1
  let run = -total / 2
  for (const glyph of glyphs) {
    const angle = centre + dir * ((run + glyph.w / 2) / radius) + turn * dir
    run += glyph.w
    if (glyph.space) continue
    g.clearRect(0, 0, side, side)
    g.font = fontString(weight, size, r.stack)
    g.textAlign = 'center'
    g.textBaseline = 'middle'
    g.fillStyle = fill(g, glyph, side / 2 - glyph.w / 2 - size * 0.04, side / 2 + glyph.w / 2 + size * 0.04)
    g.fillText(glyph.ch, side / 2, side / 2)
    ctx.save()
    ctx.translate(disc.cx + Math.cos(angle) * radius, disc.cy + Math.sin(angle) * radius)
    ctx.rotate(angle + (disc.top ? -Math.PI / 2 : Math.PI / 2))
    ctx.drawImage(sheet.canvas, -side / 2, -side / 2)
    ctx.restore()
  }
}

export function paintDisc(env: LookEnv) {
  const { ctx, W, H, r, t, cover, pulse } = env
  const { base, ink } = r.palette
  const u = Math.min(W, H) / 1080
  const tall = H / W > 1.2
  const disc = discFor(env)
  const label0 = disc.r * 0.47

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)
  ctx.save()
  ctx.translate(disc.cx, disc.cy)
  const beat = 1 + 0.006 * pulse
  ctx.scale(beat, beat)
  ctx.shadowColor = 'rgba(30,10,30,0.3)'
  ctx.shadowBlur = disc.r * 0.08
  ctx.drawImage(discFace(disc.r, label0, r.scene.seed), -Math.ceil(disc.r), -Math.ceil(disc.r))
  ctx.shadowColor = 'transparent'
  // A real record turns every 1.8 s, which on a picture this large strobes. One turn in 30 s reads as playing.
  const spin = t < 1.5 ? (t * t) / 3 : t - 0.75 // ease in
  ctx.rotate((spin / 30) * Math.PI * 2)
  ctx.beginPath()
  ctx.arc(0, 0, label0 - 2, 0, Math.PI * 2)
  ctx.clip()
  drawArt(ctx, cover, { x: -label0, y: -label0, w: label0 * 2, h: label0 * 2 })
  ctx.restore()

  const titleBottom = tall ? H * 0.19 : H * 0.21
  if (r.scene.show_title && r.title) {
    const x = tall ? W * 0.07 : 90 * u
    const y = disc.top ? (tall ? H * 0.7 : H - 130 * u) : tall ? H * 0.135 : 134 * u
    label(ctx, r.title, x, y, fontString(900, 68 * u, r.stack), ink, { spacing: 8 * u, maxWidth: W * (disc.top && !tall ? 0.3 : 0.8) })
    label(ctx, r.artist, x + 4 * u, y + 54 * u, fontString(700, 26 * u, r.stack), rgba(ink, 0.7), { spacing: 8 * u, maxWidth: W * 0.4 })
  }

  const entries = songEntries(env, 0.4)
  if (!entries.length) return
  const times = entries.map(e => e.at)
  const current = activeEntry(entries, t)
  const sizeMax = (tall ? W * 0.13 : H * 0.15) * r.scene.lyric_scale
  for (const layer of crossfade(t, times, current)) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    const arc = fitArc(env, entry.line, disc, sizeMax, titleBottom)
    // The next line rides in from the right; the old one rides off to the left.
    const turn = layer.index === current ? (1 - easeOutCubic(clamp((t - entry.at - 0.12) / 0.55))) * 0.55 : -easeInOutCubic((t - entries[current].at) / 0.35) * 0.45
    ctx.save()
    ctx.globalAlpha = layer.alpha
    for (const row of arc.rows) {
      paintArc(env, disc, row.glyphs, row.radius, arc.size, 900, turn, (g, glyph, from, to) => wipeStyle(g, from, to, progress(t, glyph), ink, rgba(ink, 0.24), 'x'))
    }
    paintNeighbours(env, disc, entries, layer.index, arc, turn)
    ctx.restore()
  }
}

/** The line just sung sits further out; the line to come is printed on the record. */
function paintNeighbours(env: LookEnv, disc: Disc, entries: Entry[], index: number, arc: ArcText, turn: number) {
  const { W, H, r } = env
  const { ink } = r.palette
  const u = Math.min(W, H) / 1080
  const size = 48 * u
  const run = (line: MvLine, radius: number, color: string) => {
    const layout = env.ts.layout(line, size, radius * 1.5, style(env, 700, 0.06), 1, 1.2)
    paintArc(env, disc, layout.rows[0].glyphs, radius, layout.size, 700, turn, () => color)
  }
  const outer = Math.max(...arc.rows.map(row => row.radius)) + arc.size * 0.5 + size * 1.1
  const prev = entries[index - 1]
  if (prev && !prev.card) run(prev.line, outer, rgba(ink, 0.42))
  const next = entries[index + 1]
  if (next && !next.card) run(next.line, disc.r * 0.8, 'rgba(255,240,230,0.55)')
}

// ---------------------------------------------------------------- rings

interface RingPlan {
  cx: number
  cy: number
  cover: number
  column: Rect
  align: 'left' | 'center'
}

function ringPlan(env: LookEnv): RingPlan {
  const { W, H, r } = env
  const comp = r.variant.index % 3
  const tall = H / W > 1.2
  if (tall) {
    if (comp === 1) return { cx: W * 0.47, cy: H * 0.57, cover: W * 0.26, column: { x: W * 0.07, y: H * 0.13, w: W * 0.78, h: H * 0.25 }, align: 'left' }
    return { cx: W * 0.47, cy: H * 0.32, cover: W * 0.27, column: { x: W * 0.07, y: H * 0.51, w: W * 0.78, h: H * 0.23 }, align: comp === 2 ? 'center' : 'left' }
  }
  if (W / H <= 1.2) return { cx: W * 0.5, cy: H * 0.33, cover: H * 0.2, column: { x: W * 0.07, y: H * 0.62, w: W * 0.86, h: H * 0.34 }, align: 'center' }
  if (comp === 2) return { cx: W * 0.5, cy: H * 0.45, cover: H * 0.17, column: { x: W * 0.08, y: H * 0.72, w: W * 0.84, h: H * 0.25 }, align: 'center' }
  const mirrored = comp === 1
  return { cx: W * (mirrored ? 0.76 : 0.24), cy: H * 0.57, cover: H * 0.27, column: { x: W * (mirrored ? 0.05 : 0.54), y: H * 0.11, w: W * 0.41, h: H * 0.78 }, align: 'left' }
}

function disc2d(ctx: OffscreenCanvasRenderingContext2D, x: number, y: number, radius: number, color: string) {
  ctx.fillStyle = color
  ctx.beginPath()
  ctx.arc(x, y, radius, 0, Math.PI * 2)
  ctx.fill()
}

export function paintRings(env: LookEnv) {
  const { ctx, W, H, r, t, art, clock, pulse } = env
  const { base, ink, accent } = r.palette
  const u = Math.min(W, H) / 1080
  const tall = H / W > 1.2
  const plan = ringPlan(env)
  const { cx, cy, cover, column, align } = plan
  const viz = r.viz

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)
  // Three outer steps breathe with low, mid and high.
  const energy = [smooth(t, at => clock.low(at)), smooth(t, at => clock.rms(at)), smooth(t, at => clock.high(at))]
  const steps: [number, number, number][] = [[4.3, 0.16, energy[0]], [3.4, 0.32, energy[1]], [2.55, 0.56, energy[2]]]
  for (const [k, mix, e] of steps) disc2d(ctx, cx, cy, cover * (k + 0.34 * e + 0.05 * pulse), mixOklch(base, accent, mix))
  disc2d(ctx, cx, cy, cover * (1.78 + 0.05 * pulse), accent)
  disc2d(ctx, cx, cy, cover * 1.13, base)
  disc2d(ctx, cx, cy, cover * 1.06, ink)

  if (viz === 'ring') {
    const count = 84
    ctx.save()
    ctx.strokeStyle = base
    ctx.lineCap = 'round'
    ctx.lineWidth = Math.max(2, cover * 0.042)
    for (let i = 0; i < count; i++) {
      const angle = (i / count) * Math.PI * 2 - Math.PI / 2
      // Mirrored left and right: lows at the top, highs at the bottom.
      const half = Math.abs(((i / count) * 2) % 2 - 1)
      const v = Math.pow(bandAt(clock, t, (1 - half) * 0.88), 1.35)
      const r0 = cover * 1.22
      const r1 = r0 + cover * (0.04 + 0.44 * v)
      ctx.beginPath()
      ctx.moveTo(cx + Math.cos(angle) * r0, cy + Math.sin(angle) * r0)
      ctx.lineTo(cx + Math.cos(angle) * r1, cy + Math.sin(angle) * r1)
      ctx.stroke()
    }
    ctx.restore()
  }
  ctx.save()
  ctx.beginPath()
  ctx.arc(cx, cy, cover, 0, Math.PI * 2)
  ctx.clip()
  drawArt(ctx, art, { x: cx - cover, y: cy - cover, w: cover * 2, h: cover * 2 }, { fy: 0.55, zoom: 1.05 + 0.02 * pulse })
  ctx.restore()

  if (viz !== 'ring' && viz !== 'none') {
    const rect = { x: W * 0.06, y: H * (tall ? 0.755 : 0.9), w: W * (tall ? 0.8 : 0.88), h: H * (tall ? 0.03 : 0.07) }
    if (viz === 'bars') paintBars(ctx, clock, t, rect.x, rect.y, rect.w, rect.h, rgba(ink, 0.8))
    else if (viz === 'wave') paintWave(ctx, clock, t, rect.x, rect.y, rect.w, rect.h, ink)
    else paintMelody(ctx, clock, t, rect.x, rect.y, rect.w, rect.h, r.palette)
  }

  const entries = songEntries(env, 0.3)
  const current = activeEntry(entries, t)
  const centred = align === 'center'
  const x = centred ? column.x + column.w / 2 : column.x
  const stacked = !centred && !tall
  const headRoom = stacked ? 190 * u : 0
  const times = entries.map(e => e.at)
  const layers = crossfade(t, times, current)
  const credit = entries.length ? 1 - cardness(entries, layers) : 0
  if (r.scene.show_title && r.title && credit > 0.01) {
    ctx.save()
    ctx.globalAlpha = credit
    const top = stacked ? column.y + 80 * u : tall ? H * (cy > H * 0.5 ? 0.775 : 0.118) : 96 * u
    label(ctx, r.title, x, top, fontString(900, (stacked ? 84 : 52) * u, r.stack), ink, { align, spacing: 4 * u, maxWidth: column.w })
    label(ctx, r.artist, x, top + (stacked ? 56 : 42) * u, fontString(700, 26 * u, r.stack), rgba(ink, 0.65), { align, spacing: 8 * u, maxWidth: column.w })
    ctx.restore()
  }
  if (!entries.length) return

  const area: Rect = { x: column.x, y: column.y + headRoom, w: column.w, h: column.h - headRoom - 70 * u }
  for (const layer of layers) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    // A short title stays on one row; a long one wraps like a lyric instead of running off the frame.
    const rows = entry.card && Array.from(entry.line.text).length <= 8 ? 1 : 2
    const layout = fitLine(env, entry.line, (tall ? 150 : centred ? 120 : 186) * u * r.scene.lyric_scale, area.w, area.h, 900, rows, 1.18, 0)
    const size = layout.size
    const top = area.y + (area.h - layout.height) / 2
    const born = entry.at
    ctx.save()
    ctx.globalAlpha = layer.alpha
    ctx.textBaseline = 'alphabetic'
    ctx.textAlign = 'left'
    ctx.font = fontString(900, size, r.stack)
    const stagger = Math.min(0.025, 0.26 / Math.max(1, layout.rows.reduce((sum, row) => sum + row.glyphs.length, 0)))
    let i = 0
    layout.rows.forEach((row, ri) => {
      const rx = Math.round(centred ? x - row.width / 2 : x)
      const y = Math.round(top + size * 0.92 + ri * layout.rowHeight)
      for (const g of row.glyphs) {
        if (g.space) continue
        const k = easeOutCubic(clamp((t - born - 0.08 - i++ * stagger) / 0.4))
        ctx.save()
        ctx.beginPath()
        ctx.rect(rx + g.x - size * 0.1, y + size * 0.3 - size * 1.4 * k, g.w + size * 0.2, size * 1.4 * k + 0.001)
        ctx.clip()
        ctx.fillStyle = wipeStyle(ctx, rx + g.x - size * 0.04, rx + g.x + g.w + size * 0.04, progress(t, g), ink, rgba(ink, 0.24), 'x')
        ctx.fillText(g.ch, rx + g.x, y)
        ctx.restore()
      }
    })
    const next = entries[layer.index + 1]
    if (next && !next.card) label(ctx, next.line.text, x, top + layout.height + 66 * u, fontString(700, 44 * u, r.stack), rgba(ink, 0.5 * smoothstep(0, 0.3, t - born)), { align, spacing: 5 * u, maxWidth: area.w })
    ctx.restore()
  }
}
