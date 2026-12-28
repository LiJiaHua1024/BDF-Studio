// Decorative and structural layers drawn on the 2D foreground canvas.

import type { MusicClock } from './music'
import type { Palette } from './color'
import { rgba, tone } from './color'
import { clamp, lerp, rand, smoothstep } from './rng'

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

export function bandAt(clock: MusicClock, t: number, x: number): number {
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
      const yy = py(word.pitch)
      const fade = smoothEdge((x0 - x) / w)
      // Blend into and out of the accent colour; a hard switch reads as a jump.
      const active = smoothstep(word.start - 0.06, word.start + 0.06, t) * (1 - smoothstep(word.end - 0.04, word.end + 0.1, t))
      const done = smoothstep(word.end - 0.04, word.end + 0.1, t)
      const pill = () => {
        ctx.beginPath()
        ctx.roundRect(x0, yy - noteH / 2, Math.max(noteH, x1 - x0 - 2), noteH, noteH / 2)
        ctx.fill()
      }
      ctx.fillStyle = rgba(palette.ink, lerp(0.24, 0.42, done) * fade * (1 - active))
      pill()
      ctx.fillStyle = rgba(palette.accent, active)
      pill()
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
