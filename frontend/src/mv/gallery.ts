// Gallery: the artwork hangs framed on a wall the colour of the cover, with its museum label
// and the lyric set beside it like exhibition text. Same continuity rule as looks.ts.

import { rgba, shade } from './color'
import { fontString } from './lyrics'
import { drawArt, label, smooth, type LookEnv } from './looks'
import { paintLyric, stage, type Block } from './kit'

interface Hang {
  /** The frame: a square, in pixels. */
  x: number
  y: number
  s: number
  floor: number
  /** Where the museum label card hangs, or null where there is no room for it. */
  card: { x: number; y: number } | null
  text: { x: number; align: 'left' | 'center'; y: number; width: number; height: number; size: number }
  /** Whether the previous line is shown above the current one. */
  prev: boolean
}

function hang(env: LookEnv): Hang {
  const { W, H, r } = env
  const u = Math.min(W, H) / 1080
  const comp = r.variant.index % 3
  if (H / W > 1.2) {
    const s = W * 0.82
    const y = H * 0.1
    return { x: (W - s) / 2, y, s, floor: H * 0.86, card: { x: (W - s) / 2, y: y + s + 36 * u }, text: { x: W / 2, align: 'center', y: H * 0.665, width: W * 0.84, height: H * 0.13, size: 112 * u }, prev: false }
  }
  if (W / H <= 1.2 || comp === 2) {
    const wide = W / H > 1.2
    const s = H * (wide ? 0.62 : 0.6)
    const y = H * 0.06
    return { x: (W - s) / 2, y, s, floor: H * 0.95, card: wide ? { x: (W - s) / 2 + s + 40 * u, y: y + s - 84 * u } : null, text: { x: W / 2, align: 'center', y: (y + s + H * 0.9) / 2 + 8 * u, width: W * 0.84, height: H * 0.9 - y - s, size: 92 * u }, prev: false }
  }
  const s = H * 0.73
  const mirrored = comp === 1
  const x = mirrored ? W - W * 0.092 - s : W * 0.092
  const y = H * 0.085
  const tx = mirrored ? W * 0.08 : W * 0.562
  return { x, y, s, floor: H * 0.89, card: { x, y: H * 0.911 }, text: { x: tx, align: 'left', y: H * 0.5, width: W * 0.36, height: H * 0.34, size: 124 * u }, prev: true }
}

export function paintGallery(env: LookEnv) {
  const { ctx, W, H, r, t, art, clock, pulse } = env
  const { base, mid, accent, ink, light } = r.palette
  const u = Math.min(W, H) / 1080
  const plan = hang(env)
  const { x, y, s } = plan
  const paper = shade(base, 0.955, 0, 0.012)

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)
  ctx.fillStyle = mid
  ctx.fillRect(0, plan.floor, W, H - plan.floor)
  ctx.fillStyle = 'rgba(0,0,0,0.16)'
  ctx.fillRect(0, plan.floor - 5 * u, W, 6 * u)

  // A picture light from above, swelling gently with the music.
  const glow = (light ? 0.34 : 0.24) + 0.14 * smooth(t, at => clock.rms(at)) + 0.04 * pulse
  const cx = x + s / 2
  const lamp = ctx.createRadialGradient(cx, -H * 0.02, 30 * u, cx, y + s * 0.4, s * 1.06)
  lamp.addColorStop(0, `rgba(255,248,232,${glow.toFixed(3)})`)
  lamp.addColorStop(0.55, `rgba(255,248,232,${(glow * 0.27).toFixed(3)})`)
  lamp.addColorStop(1, 'rgba(255,248,232,0)')
  ctx.fillStyle = lamp
  ctx.fillRect(0, 0, W, plan.floor)

  ctx.save()
  ctx.shadowColor = `rgba(10,6,14,${light ? 0.3 : 0.48})`
  ctx.shadowBlur = 90 * u
  ctx.shadowOffsetY = 44 * u
  ctx.shadowOffsetX = 10 * u
  ctx.fillStyle = shade(light ? ink : base, 0.17, 0, 0.035)
  ctx.fillRect(x, y, s, s)
  ctx.restore()
  const frame = s * 0.028
  const mat = s * 0.088
  ctx.fillStyle = paper
  ctx.fillRect(x + frame, y + frame, s - frame * 2, s - frame * 2)
  const inner = { x: x + frame + mat, y: y + frame + mat, w: s - (frame + mat) * 2, h: s - (frame + mat) * 2 }
  ctx.save()
  ctx.shadowColor = 'rgba(0,0,0,0.24)'
  ctx.shadowBlur = 14 * u
  ctx.shadowOffsetY = 4 * u
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(inner.x - 3 * u, inner.y - 3 * u, inner.w + 6 * u, inner.h + 6 * u)
  ctx.restore()
  const walk = Math.min(1, t / Math.max(1, clock.tl.duration))
  drawArt(ctx, art, inner, { zoom: 1.02 + 0.12 * walk + 0.004 * pulse, fx: 0.5 + 0.05 * Math.sin(t * 0.05), fy: 0.5 + 0.04 * Math.sin(t * 0.037) })

  if (plan.card && r.scene.show_title && r.title) {
    const { x: lx, y: ly } = plan.card
    const w = Math.min(440 * u, W - lx - 30 * u)
    ctx.save()
    ctx.shadowColor = 'rgba(0,0,0,0.24)'
    ctx.shadowBlur = 18 * u
    ctx.shadowOffsetY = 6 * u
    ctx.fillStyle = paper
    ctx.fillRect(lx, ly, w, (r.artist ? 84 : 56) * u)
    ctx.restore()
    label(ctx, r.title, lx + 22 * u, ly + 37 * u, fontString(700, 29 * u, r.stack), '#24201c', { spacing: 4 * u, maxWidth: w - 44 * u })
    label(ctx, r.artist, lx + 22 * u, ly + 69 * u, fontString(400, 21 * u, r.stack), '#6b635a', { spacing: u, maxWidth: w - 44 * u })
  }

  const { entries, layers } = stage(env, 0.3)
  const text = plan.text
  const block: Block = { x: text.x, align: text.align, y: text.y, anchor: 'middle', width: text.width, height: text.height, size: text.size, weight: 900, spacing: 0.05 }
  const small = fontString(500, 36 * u, r.stack)
  for (const layer of layers) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    ctx.save()
    ctx.globalAlpha = layer.alpha
    const drawn = paintLyric(env, entry.line, block, entry.at, ink, rgba(ink, 0.26), entry.card)
    const prev = entries[layer.index - 1]
    if (plan.prev) {
      ctx.fillStyle = accent
      ctx.fillRect(text.x, drawn.top - (prev && !prev.card ? 128 : 56) * u, 86 * u, 4 * u)
      if (prev && !prev.card) label(ctx, prev.line.text, text.x, drawn.top - 44 * u, small, rgba(ink, 0.5), { spacing: 5 * u, maxWidth: text.width })
    }
    const next = entries[layer.index + 1]
    if (next && !next.card) label(ctx, next.line.text, text.x, drawn.bottom + 66 * u, small, rgba(ink, 0.5), { align: text.align, spacing: 5 * u, maxWidth: text.width })
    ctx.restore()
  }
}
