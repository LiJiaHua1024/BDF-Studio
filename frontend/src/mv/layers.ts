// Decorative and structural layers drawn on the 2D foreground canvas.

import type { MusicClock } from './music'
import type { Palette } from './color'
import { mixHex, rgba, tone } from './color'
import { clamp, easeInOutCubic, easeOutCubic, lerp, rand } from './rng'
import { fontString } from './lyrics'

type C2D = OffscreenCanvasRenderingContext2D

export function makeCanvas(w: number, h: number): OffscreenCanvas {
  return new OffscreenCanvas(Math.max(1, Math.round(w)), Math.max(1, Math.round(h)))
}

/** Minimal generated sleeve used when the creator has not supplied cover art (no text: the title is set beside it). */
export function generatedCover(size: number, palette: Palette, seed: number, _title: string, _artist: string, _stack: string): OffscreenCanvas {
  const cv = makeCanvas(size, size)
  const ctx = cv.getContext('2d')!
  const light = palette.light
  const ang = rand(seed, 'gang') * Math.PI * 2
  const g = ctx.createLinearGradient(size / 2 - Math.cos(ang) * size * 0.7, size / 2 - Math.sin(ang) * size * 0.7, size / 2 + Math.cos(ang) * size * 0.7, size / 2 + Math.sin(ang) * size * 0.7)
  g.addColorStop(0, light ? palette.base : tone(palette.mid, { l: 0.5, minC: 0.05 }))
  g.addColorStop(0.55, light ? palette.mid : tone(palette.mid, { l: 0.3 }))
  g.addColorStop(1, light ? palette.mid : tone(palette.base, { l: 0.16 }))
  ctx.fillStyle = g
  ctx.fillRect(0, 0, size, size)
  // soft horizon band
  const bandY = size * (0.55 + 0.2 * rand(seed, 'gband'))
  const bg = ctx.createLinearGradient(0, bandY - size * 0.2, 0, bandY + size * 0.2)
  bg.addColorStop(0, rgba(palette.accent, 0))
  bg.addColorStop(0.5, rgba(palette.accent, light ? 0.35 : 0.28))
  bg.addColorStop(1, rgba(palette.accent, 0))
  ctx.fillStyle = bg
  ctx.fillRect(0, bandY - size * 0.2, size, size * 0.4)
  const cx = size * (0.3 + 0.4 * rand(seed, 'gcx'))
  const cy = size * (0.26 + 0.18 * rand(seed, 'gcy'))
  const r = size * (0.14 + 0.08 * rand(seed, 'gr'))
  const sun = ctx.createRadialGradient(cx - r * 0.3, cy - r * 0.3, r * 0.1, cx, cy, r)
  sun.addColorStop(0, tone(palette.accent, { l: 0.92 }))
  sun.addColorStop(1, palette.accent)
  ctx.fillStyle = sun
  ctx.beginPath()
  ctx.arc(cx, cy, r, 0, Math.PI * 2)
  ctx.fill()
  // ground plane with thin horizontal lines
  ctx.fillStyle = rgba(light ? palette.ink : palette.base, light ? 0.85 : 0.55)
  ctx.fillRect(0, bandY + size * 0.08, size, size)
  ctx.strokeStyle = rgba(palette.accent, light ? 0.5 : 0.35)
  ctx.lineWidth = Math.max(1, size * 0.002)
  for (let i = 1; i < 9; i++) {
    const y = bandY + size * 0.08 + Math.pow(i / 9, 1.8) * (size - bandY)
    ctx.beginPath()
    ctx.moveTo(0, y)
    ctx.lineTo(size, y)
    ctx.stroke()
  }
  // fine grain
  const img = ctx.getImageData(0, 0, size, size)
  let s = seed >>> 0
  for (let i = 0; i < img.data.length; i += 4) {
    s = (s * 1664525 + 1013904223) >>> 0
    const n = ((s >>> 24) - 128) * 0.06
    img.data[i] += n
    img.data[i + 1] += n
    img.data[i + 2] += n
  }
  ctx.putImageData(img, 0, 0)
  return cv
}

/** Heavily blurred, low-resolution copy for the cover-driven background. */
export function blurredCover(src: CanvasImageSource, iw: number, ih: number): OffscreenCanvas {
  const size = 192
  const cv = makeCanvas(size, size)
  const ctx = cv.getContext('2d')!
  ctx.filter = 'blur(14px) saturate(1.3)'
  const s = Math.max(size / iw, size / ih) * 1.25
  ctx.drawImage(src, (size - iw * s) / 2, (size - ih * s) / 2, iw * s, ih * s)
  return cv
}

/** Rounded cover card with a soft drop shadow, cached per pixel size. */
export class CoverCard {
  private cache = new Map<string, { canvas: OffscreenCanvas; pad: number }>()
  constructor(private src: CanvasImageSource, private iw: number, private ih: number) {}

  private build(size: number, radius: number, shadow: number) {
    const key = `${Math.round(size)}|${radius.toFixed(3)}|${shadow.toFixed(3)}`
    const hit = this.cache.get(key)
    if (hit) return hit
    const pad = Math.ceil(size * shadow * 2.2)
    const cv = makeCanvas(size + pad * 2, size + pad * 2)
    const ctx = cv.getContext('2d')!
    const r = size * radius
    if (shadow > 0) {
      ctx.save()
      ctx.shadowColor = 'rgba(0,0,0,0.45)'
      ctx.shadowBlur = size * shadow
      ctx.shadowOffsetY = size * shadow * 0.35
      ctx.fillStyle = '#000'
      ctx.beginPath()
      ctx.roundRect(pad, pad, size, size, r)
      ctx.fill()
      ctx.restore()
    }
    ctx.save()
    ctx.beginPath()
    ctx.roundRect(pad, pad, size, size, r)
    ctx.clip()
    const s = Math.max(size / this.iw, size / this.ih)
    ctx.drawImage(this.src, pad + (size - this.iw * s) / 2, pad + (size - this.ih * s) / 2, this.iw * s, this.ih * s)
    ctx.restore()
    // hairline edge so dark art separates from dark backgrounds
    ctx.strokeStyle = 'rgba(255,255,255,0.08)'
    ctx.lineWidth = Math.max(1, size * 0.002)
    ctx.beginPath()
    ctx.roundRect(pad + 0.5, pad + 0.5, size - 1, size - 1, r)
    ctx.stroke()
    const out = { canvas: cv, pad }
    this.cache.set(key, out)
    return out
  }

  draw(ctx: C2D, x: number, y: number, size: number, opts: { radius?: number; shadow?: number; scale?: number; alpha?: number } = {}) {
    const { canvas, pad } = this.build(size, opts.radius ?? 0.018, opts.shadow ?? 0.06)
    const sc = opts.scale ?? 1
    ctx.save()
    ctx.globalAlpha = opts.alpha ?? 1
    ctx.translate(x + size / 2, y + size / 2)
    ctx.scale(sc, sc)
    ctx.drawImage(canvas, -size / 2 - pad, -size / 2 - pad)
    ctx.restore()
  }

  circle(size: number): OffscreenCanvas {
    const key = `circle|${Math.round(size)}`
    const hit = this.cache.get(key)
    if (hit) return hit.canvas
    const cv = makeCanvas(size, size)
    const ctx = cv.getContext('2d')!
    ctx.beginPath()
    ctx.arc(size / 2, size / 2, size / 2, 0, Math.PI * 2)
    ctx.clip()
    const s = Math.max(size / this.iw, size / this.ih)
    ctx.drawImage(this.src, (size - this.iw * s) / 2, (size - this.ih * s) / 2, this.iw * s, this.ih * s)
    this.cache.set(key, { canvas: cv, pad: 0 })
    return cv
  }
}

/** Vinyl record with fixed specular sheen and a rotating label. */
export class Vinyl {
  private base: OffscreenCanvas | null = null
  private sheen: OffscreenCanvas | null = null
  private size = 0
  constructor(private card: CoverCard) {}

  private build(size: number) {
    if (this.base && this.size === Math.round(size)) return
    this.size = Math.round(size)
    const s = this.size
    const pad = Math.ceil(s * 0.08)
    const base = makeCanvas(s + pad * 2, s + pad * 2)
    const ctx = base.getContext('2d')!
    const c = s / 2 + pad
    ctx.save()
    ctx.shadowColor = 'rgba(0,0,0,0.5)'
    ctx.shadowBlur = s * 0.05
    ctx.shadowOffsetY = s * 0.02
    ctx.fillStyle = '#0b0b0c'
    ctx.beginPath()
    ctx.arc(c, c, s / 2, 0, Math.PI * 2)
    ctx.fill()
    ctx.restore()
    const g = ctx.createRadialGradient(c, c, s * 0.05, c, c, s / 2)
    g.addColorStop(0, '#161618')
    g.addColorStop(1, '#0d0d0e')
    ctx.fillStyle = g
    ctx.beginPath()
    ctx.arc(c, c, s / 2, 0, Math.PI * 2)
    ctx.fill()
    // grooves: fine rings with a few wider gaps between "tracks"
    for (let r = s * 0.19; r < s * 0.49; r += Math.max(1.2, s * 0.0028)) {
      const gapBand = Math.abs(Math.sin(r * 0.045)) > 0.985
      ctx.strokeStyle = gapBand ? 'rgba(0,0,0,0.6)' : `rgba(255,255,255,${0.018 + 0.02 * Math.abs(Math.sin(r * 1.7))})`
      ctx.lineWidth = gapBand ? Math.max(1, s * 0.004) : Math.max(0.6, s * 0.0011)
      ctx.beginPath()
      ctx.arc(c, c, r, 0, Math.PI * 2)
      ctx.stroke()
    }
    ctx.strokeStyle = 'rgba(255,255,255,0.06)'
    ctx.lineWidth = Math.max(1, s * 0.002)
    ctx.beginPath()
    ctx.arc(c, c, s / 2 - 1, 0, Math.PI * 2)
    ctx.stroke()
    this.base = base
    // fixed anisotropic sheen (two opposite wedges)
    const sheen = makeCanvas(s + pad * 2, s + pad * 2)
    const sctx = sheen.getContext('2d')!
    const cg = sctx.createConicGradient(-Math.PI / 4, c, c)
    cg.addColorStop(0, 'rgba(255,255,255,0)')
    cg.addColorStop(0.06, 'rgba(255,255,255,0.11)')
    cg.addColorStop(0.13, 'rgba(255,255,255,0)')
    cg.addColorStop(0.5, 'rgba(255,255,255,0)')
    cg.addColorStop(0.56, 'rgba(255,255,255,0.08)')
    cg.addColorStop(0.63, 'rgba(255,255,255,0)')
    cg.addColorStop(1, 'rgba(255,255,255,0)')
    sctx.fillStyle = cg
    sctx.beginPath()
    sctx.arc(c, c, s / 2, 0, Math.PI * 2)
    sctx.arc(c, c, s * 0.18, 0, Math.PI * 2, true)
    sctx.fill()
    this.sheen = sheen
  }

  draw(ctx: C2D, cx: number, cy: number, size: number, angle: number) {
    this.build(size)
    const pad = Math.ceil(this.size * 0.08)
    const full = this.size + pad * 2
    ctx.drawImage(this.base!, cx - full / 2, cy - full / 2)
    const labelSize = size * 0.34
    ctx.save()
    ctx.translate(cx, cy)
    ctx.rotate(angle)
    ctx.drawImage(this.card.circle(labelSize), -labelSize / 2, -labelSize / 2)
    ctx.restore()
    ctx.drawImage(this.sheen!, cx - full / 2, cy - full / 2)
    ctx.fillStyle = '#0a0a0a'
    ctx.beginPath()
    ctx.arc(cx, cy, size * 0.012, 0, Math.PI * 2)
    ctx.fill()
  }
}

export function paintTitle(
  ctx: C2D,
  x: number,
  y: number,
  title: string,
  artist: string,
  size: number,
  stack: string,
  palette: Palette,
  align: 'left' | 'center' = 'left',
  alpha = 1,
  maxWidth = Infinity,
) {
  ctx.save()
  ctx.globalAlpha = alpha
  ctx.textBaseline = 'alphabetic'
  ctx.textAlign = align
  let s = size
  ctx.font = fontString(650, s, stack)
  while (ctx.measureText(title).width > maxWidth && s > size * 0.6) {
    s *= 0.94
    ctx.font = fontString(650, s, stack)
  }
  ctx.fillStyle = palette.ink
  ctx.fillText(title, x, y + s)
  if (artist) {
    ctx.font = fontString(400, s * 0.74, stack)
    ctx.fillStyle = rgba(palette.ink, 0.62)
    ctx.fillText(artist, x, y + s * 2.15)
  }
  ctx.restore()
}

function bandAt(clock: MusicClock, t: number, x: number): number {
  // x in [0,1] across the band range, interpolated
  const n = clock.bandCount
  if (!n) return 0.25 + 0.2 * Math.sin(t * 3 + x * 9) * Math.sin(t * 1.3 + x * 4)
  const f = clamp(x) * (n - 1)
  const i = Math.floor(f)
  const k = f - i
  return lerp(clock.band(t, i), clock.band(t, Math.min(n - 1, i + 1)), k)
}

export function paintBars(ctx: C2D, clock: MusicClock, t: number, x: number, y: number, w: number, h: number, color: string, count = 56) {
  const gap = w / count
  const bw = gap * 0.46
  ctx.fillStyle = color
  for (let i = 0; i < count; i++) {
    // mirrored around the centre: bass in the middle, highs at the edges
    const fromCenter = Math.abs(i - (count - 1) / 2) / ((count - 1) / 2)
    const v = Math.pow(bandAt(clock, t, fromCenter * 0.92), 1.35)
    const bh = Math.max(bw, v * h)
    ctx.beginPath()
    ctx.roundRect(x + i * gap + (gap - bw) / 2, y + (h - bh) / 2, bw, bh, bw / 2)
    ctx.fill()
  }
}

export function paintWave(ctx: C2D, clock: MusicClock, t: number, x: number, y: number, w: number, h: number, color: string) {
  const n = 64
  const pts: [number, number][] = []
  for (let i = 0; i <= n; i++) {
    const u = i / n
    const fromCenter = Math.abs(u - 0.5) * 2
    const env = Math.sin(Math.PI * u)
    pts.push([x + u * w, Math.pow(bandAt(clock, t, fromCenter * 0.9), 1.2) * env * h * 0.5])
  }
  const path = (sign: number) => {
    ctx.moveTo(pts[0][0], y + h / 2)
    for (let i = 1; i < pts.length - 1; i++) {
      const xc = (pts[i][0] + pts[i + 1][0]) / 2
      const yc = y + h / 2 - sign * (pts[i][1] + pts[i + 1][1]) / 2
      ctx.quadraticCurveTo(pts[i][0], y + h / 2 - sign * pts[i][1], xc, yc)
    }
    ctx.lineTo(pts[pts.length - 1][0], y + h / 2)
  }
  ctx.save()
  ctx.beginPath()
  path(1)
  path(-1)
  ctx.fillStyle = rgba(color, 0.14)
  ctx.fill()
  ctx.beginPath()
  path(1)
  ctx.strokeStyle = rgba(color, 0.85)
  ctx.lineWidth = Math.max(1.5, h * 0.018)
  ctx.lineJoin = 'round'
  ctx.stroke()
  ctx.restore()
}

export function paintRing(ctx: C2D, clock: MusicClock, t: number, cx: number, cy: number, r0: number, len: number, color: string, count = 72) {
  ctx.save()
  ctx.strokeStyle = color
  ctx.lineCap = 'round'
  ctx.lineWidth = Math.max(2, ((Math.PI * 2 * r0) / count) * 0.44)
  for (let i = 0; i < count; i++) {
    const a = (i / count) * Math.PI * 2 - Math.PI / 2
    // Standard Trap Nation / circular visualizer mirroring: left & right halves mirror bass (top) -> mids (sides) -> highs (bottom)
    const half = Math.abs(((i / count) * 2) % 2 - 1)
    const v = Math.pow(bandAt(clock, t, (1 - half) * 0.88), 1.35)
    const l = len * (0.06 + v * 0.94)
    ctx.globalAlpha = 0.48 + 0.52 * v
    ctx.beginPath()
    ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0)
    ctx.lineTo(cx + Math.cos(a) * (r0 + l), cy + Math.sin(a) * (r0 + l))
    ctx.stroke()
  }
  ctx.restore()
}

/** Scrolling melody ribbon drawn from the vocal notes. */
export function paintMelody(ctx: C2D, clock: MusicClock, t: number, x: number, y: number, w: number, h: number, palette: Palette) {
  const past = 3.2
  const future = 5.2
  const span = past + future
  const [lo, hi] = clock.pitchRange
  const range = Math.max(7, hi - lo + 4)
  const noteH = Math.max(3, (h / range) * 0.62)
  const px = (s: number) => x + ((s - t + past) / span) * w
  const py = (pitch: number) => y + h - ((pitch - lo + 2) / range) * h
  ctx.save()
  ctx.beginPath()
  ctx.rect(x, y - noteH, w, h + noteH * 2)
  ctx.clip()
  for (const line of clock.leadLines) {
    if (line.end < t - past || line.start > t + future) continue
    for (const word of line.words) {
      const x0 = px(word.start)
      const x1 = px(word.end)
      if (x1 < x || x0 > x + w) continue
      const active = t >= word.start && t <= word.end
      const done = t > word.end
      const yy = py(word.pitch)
      const fade = smoothEdge((x0 - x) / w)
      ctx.fillStyle = active ? palette.accent : rgba(palette.ink, (done ? 0.42 : 0.24) * fade)
      ctx.beginPath()
      ctx.roundRect(x0, yy - noteH / 2, Math.max(noteH, x1 - x0 - 2), noteH, noteH / 2)
      ctx.fill()
    }
  }
  const nowX = px(t)
  ctx.fillStyle = rgba(palette.ink, 0.22)
  ctx.fillRect(nowX - 0.75, y - noteH, 1.5, h + noteH * 2)
  ctx.restore()
}

function smoothEdge(u: number) {
  return clamp(u / 0.12) * clamp((1 - u) / 0.12)
}

/** Flat colour blocks for kinetic layouts; the arrangement changes on bar lines. */
export function paintBlocks(ctx: C2D, clock: MusicClock, t: number, W: number, H: number, palette: Palette, seed: number, motion: number) {
  const templates: ((u: number) => [number, number, number, number][])[] = [
    () => [[0, 0, 0.32, 1]],
    () => [[0, 0.7, 1, 0.3]],
    () => [[0.62, 0, 0.38, 1], [0, 0.86, 0.62, 0.14]],
    () => [[0, 0, 1, 0.16], [0.7, 0.16, 0.3, 0.84]],
    () => [[0, 0, 0.44, 0.82]],
    () => [],
  ]
  const bar = Math.max(0, clock.barIndex(t))
  const per = motion > 0.85 ? 1 : motion > 0.5 ? 2 : 8
  const slot = Math.floor(bar / per)
  const pickT = (k: number) => templates[Math.floor(rand(seed, `blk${k}`) * templates.length)](0)
  const cur = pickT(slot)
  const prev = pickT(slot - 1)
  const slotStart = clock.tl.bars[slot * per] ?? 0
  const k = easeInOutCubic((t - slotStart) / 0.4)
  const color = palette.light ? tone(palette.mid, { l: 0.86 }) : mixHex(palette.base, palette.mid, 0.24)
  ctx.save()
  ctx.fillStyle = color
  const n = Math.max(cur.length, prev.length)
  for (let i = 0; i < n; i++) {
    const a = prev[i] ?? [prev[0]?.[0] ?? 0.5, prev[0]?.[1] ?? 0.5, 0, 0]
    const b = cur[i] ?? [cur[0]?.[0] ?? 0.5, cur[0]?.[1] ?? 0.5, 0, 0]
    const r = a.map((v, j) => lerp(v, b[j], k))
    if (r[2] * r[3] < 1e-4) continue
    ctx.fillRect(r[0] * W, r[1] * H, r[2] * W, r[3] * H)
  }
  ctx.restore()
}

export function paintLetterbox(ctx: C2D, W: number, H: number, ratio = 2.39) {
  const bar = Math.max(0, (H - W / ratio) / 2)
  if (bar < 2) return 0
  ctx.fillStyle = '#000'
  ctx.fillRect(0, 0, W, bar)
  ctx.fillRect(0, H - bar, W, bar)
  return bar
}

export function interludeDots(ctx: C2D, x: number, y: number, size: number, t: number, color: string, alpha: number) {
  for (let i = 0; i < 3; i++) {
    const ph = (Math.sin(t * 2.4 - i * 0.7) + 1) / 2
    ctx.fillStyle = rgba(color, alpha * (0.35 + 0.65 * ph))
    ctx.beginPath()
    ctx.arc(x + i * size * 0.75, y, size * (0.16 + 0.04 * ph), 0, Math.PI * 2)
    ctx.fill()
  }
}

export { easeOutCubic }
