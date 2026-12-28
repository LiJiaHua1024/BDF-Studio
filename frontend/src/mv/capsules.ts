// Melody capsules: every syllable is a capsule placed at its sung pitch, sliding past a
// playhead that a small round cover rides. Same continuity rule as looks.ts.

import { mixOklch, rgba } from './color'
import { clamp, lerp, smoothstep } from './rng'
import { fontString } from './lyrics'
import { drawArt, label, type LookEnv } from './looks'
import { paintCredit, paintLyric, stage, type Block } from './kit'

interface Note {
  text: string
  start: number
  end: number
  pitch: number
  line: number
}

const songs = new WeakMap<object, Note[]>()

function notesOf(env: LookEnv): Note[] {
  let notes = songs.get(env.clock)
  if (!notes) {
    notes = env.clock.leadLines.flatMap((line, i) => line.words.map(w => ({ text: w.text, start: w.start, end: Math.max(w.end, w.start + 0.08), pitch: w.pitch, line: i })))
    songs.set(env.clock, notes)
  }
  return notes
}

// Capsule text slides with the capsule, so it goes through bitmaps to stay steady.
const texts = new Map<string, OffscreenCanvas>()
const TEXT_LIMIT = 160

function textBitmap(env: LookEnv, text: string, size: number, color: string): OffscreenCanvas {
  const font = fontString(900, size, env.r.stack)
  const key = `${text}|${font}|${color}`
  let bitmap = texts.get(key)
  if (bitmap) return bitmap
  env.ctx.save()
  env.ctx.font = font
  const width = env.ctx.measureText(text).width
  env.ctx.restore()
  bitmap = new OffscreenCanvas(Math.ceil(width + size * 0.4), Math.ceil(size * 1.5))
  const g = bitmap.getContext('2d')!
  g.font = font
  g.fillStyle = color
  g.textAlign = 'center'
  g.textBaseline = 'middle'
  g.fillText(text, bitmap.width / 2, bitmap.height / 2)
  texts.set(key, bitmap)
  if (texts.size > TEXT_LIMIT) texts.delete(texts.keys().next().value!)
  return bitmap
}

export function paintCapsules(env: LookEnv) {
  const { ctx, W, H, r, t, cover, clock, pulse } = env
  const { base, ink, accent } = r.palette
  const u = Math.min(W, H) / 1080
  const tall = H / W > 1.2
  const wide = W / H > 1.2
  const comp = r.variant.index % 3
  const notes = notesOf(env)
  const { entries, layers, credit } = stage(env, 0.35)

  const band = tall ? { top: H * 0.2, bottom: H * 0.565 } : wide ? { top: H * 0.25, bottom: H * 0.79 } : { top: H * 0.24, bottom: H * 0.7 }
  const capH = 116 * u
  const head = W * (tall ? 0.3 : [0.36, 0.5, 0.27][comp])
  // One steady speed for the whole song, set so that a typical short note still holds its character.
  const lengths = notes.map(n => n.end - n.start).sort((a, b) => a - b)
  const typical = lengths[Math.floor(lengths.length * 0.25)] ?? 0.4
  // A narrow frame scrolls slower so that more than one or two syllables are in view.
  const speed = clamp((capH + 10 * u) / Math.max(0.1, typical), 400 * u, 760 * u) * (tall ? 0.72 : 1)
  const [low, high] = clock.pitchRange
  const step = Math.min(46 * u, (band.bottom - band.top - capH * 2.3) / Math.max(6, high - low))
  const centre = (band.top + band.bottom) / 2 + capH * 0.55
  const yOf = (pitch: number) => centre - (pitch - (low + high) / 2) * step

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)
  ctx.fillStyle = rgba(ink, 0.07)
  for (let i = 0; i <= 5; i++) ctx.fillRect(0, Math.round(lerp(band.top + capH, band.bottom, i / 5)), W, Math.max(1, 2 * u))

  const xOf = (time: number) => head + (time - t) * speed
  const visible = notes.filter(n => xOf(n.end) > -capH * 2 && xOf(n.start) < W + capH * 2)

  // The contour ties the syllables of a line together.
  ctx.strokeStyle = rgba(ink, 0.18)
  ctx.lineWidth = 3 * u
  ctx.beginPath()
  visible.forEach((n, i) => {
    const x = xOf((n.start + n.end) / 2)
    if (i && visible[i - 1].line === n.line) ctx.lineTo(x, yOf(n.pitch))
    else ctx.moveTo(x, yOf(n.pitch))
  })
  ctx.stroke()

  // The score steps back while a title card holds the middle of the frame.
  const quiet = 1 - credit
  const idle = mixOklch(base, ink, 0.14)
  for (const n of visible) {
    const x = xOf(n.start) + 4 * u
    const w = Math.max(capH * 0.72, (n.end - n.start) * speed - 8 * u)
    const y = yOf(n.pitch) - capH / 2
    const done = clamp((t - n.start) / (n.end - n.start))
    const capsule = () => {
      ctx.beginPath()
      ctx.roundRect(x, y, w, capH, Math.min(capH, w) / 2)
    }
    // The glow goes underneath, so the capsule and its text are drawn exactly once.
    const singing = smoothstep(n.start, n.start + 0.12, t) * (1 - smoothstep(n.end, n.end + 0.25, t))
    if (singing > 0) {
      ctx.save()
      ctx.globalAlpha = singing * (1 - 0.8 * quiet)
      ctx.shadowColor = rgba(accent, 0.9)
      ctx.shadowBlur = 40 * u
      ctx.fillStyle = idle
      capsule()
      ctx.fill()
      ctx.restore()
    }
    ctx.globalAlpha = 1 - 0.8 * quiet
    capsule()
    ctx.fillStyle = idle
    ctx.fill()
    ctx.font = fontString(900, capH * 0.58, r.stack)
    const fit = (w - 14 * u) / Math.max(1, ctx.measureText(n.text).width)
    // A word too long for its note (English, mostly) sits above the capsule at a readable size.
    const above = fit < 0.72
    const size = capH * 0.58 * (above ? 0.68 : Math.min(1, fit))
    const textY = above ? y - size * 0.62 : y + capH / 2
    const place = (color: string) => {
      const bitmap = textBitmap(env, n.text, size, color)
      ctx.drawImage(bitmap, x + w / 2 - bitmap.width / 2, textY - bitmap.height / 2)
    }
    place(rgba(ink, 0.82))
    if (done > 0) {
      ctx.save()
      capsule()
      ctx.clip()
      ctx.beginPath()
      ctx.rect(x, y, w * done, capH)
      ctx.clip()
      ctx.fillStyle = accent
      ctx.fillRect(x, y, w, capH)
      if (!above) place(base)
      ctx.restore()
      if (above) {
        ctx.globalAlpha = (1 - 0.8 * quiet) * Math.min(1, done * 4)
        place(accent)
      }
    }
  }
  ctx.globalAlpha = 1
  const fade = ctx.createLinearGradient(0, 0, W, 0)
  fade.addColorStop(0, base)
  fade.addColorStop(0.12, rgba(base, 0))
  fade.addColorStop(0.88, rgba(base, 0))
  fade.addColorStop(1, base)
  ctx.fillStyle = fade
  ctx.fillRect(0, band.top - capH, W, band.bottom - band.top + capH * 2)

  // The playhead rider glides between pitches: each new note eases in, and the eased steps add up,
  // so it stays continuous however crowded the notes are.
  let ride = yOf(notes[0]?.pitch ?? 64)
  for (let i = 1; i < notes.length && notes[i].start - 0.1 < t; i++) {
    ride += (yOf(notes[i].pitch) - yOf(notes[i - 1].pitch)) * smoothstep(notes[i].start - 0.1, notes[i].start + 0.16, t)
  }
  const radius = (comp === 2 ? 92 : 82) * u
  const cy = ride - capH / 2 - radius - 30 * u - 6 * u * pulse
  ctx.save()
  ctx.globalAlpha = credit
  ctx.fillStyle = rgba(ink, 0.42)
  ctx.fillRect(head - 2 * u, band.top, 4 * u, band.bottom - band.top)
  ctx.save()
  ctx.shadowColor = 'rgba(0,0,0,0.4)'
  ctx.shadowBlur = 36 * u
  ctx.shadowOffsetY = 14 * u
  ctx.fillStyle = ink
  ctx.beginPath()
  ctx.arc(head, cy, radius, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()
  ctx.save()
  ctx.beginPath()
  ctx.arc(head, cy, radius - 8 * u, 0, Math.PI * 2)
  ctx.clip()
  drawArt(ctx, cover, { x: head - radius, y: cy - radius, w: radius * 2, h: radius * 2 }, { fy: 0.52, zoom: 1.1 })
  ctx.restore()
  ctx.fillStyle = ink
  ctx.beginPath()
  ctx.moveTo(head - 13 * u, cy + radius - 3 * u)
  ctx.lineTo(head + 13 * u, cy + radius - 3 * u)
  ctx.lineTo(head, cy + radius + 14 * u)
  ctx.closePath()
  ctx.fill()
  ctx.restore()

  paintCredit(env, tall ? W * 0.07 : 92 * u, tall ? H * 0.092 : 140 * u, 62 * u, ink, credit, { maxWidth: W * 0.6 })
  const block: Block = { x: W / 2, align: 'center', y: H * (tall ? 0.645 : wide ? 0.868 : 0.8), anchor: 'middle', width: W * 0.84, height: H * (tall ? 0.12 : 0.13), size: (tall ? 108 : 86) * u, spacing: 0.08 }
  const opening: Block = { ...block, y: (band.top + band.bottom) / 2, height: H * 0.2, size: 156 * u }
  for (const layer of layers) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    ctx.save()
    ctx.globalAlpha = layer.alpha
    paintLyric(env, entry.line, entry.card ? opening : block, entry.at, ink, rgba(ink, 0.28), entry.card)
    const next = entries[layer.index + 1]
    if (next && !next.card) label(ctx, next.line.text, W / 2, H * (tall ? 0.74 : 0.957), fontString(700, 28 * u, r.stack), rgba(ink, 0.54), { align: 'center', spacing: 8 * u, maxWidth: W * 0.8 })
    ctx.restore()
  }
}
