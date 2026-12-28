// Arch window: the artwork seen through a tall arched doorway, with nested doorways around it
// that breathe with the music. Built for vertical video. Same continuity rule as looks.ts.

import { hexToRgb, mixOklch, rgba, rgbToOklch, tone } from './color'
import { fontString } from './lyrics'
import { drawArt, label, smooth, type LookEnv } from './looks'
import { paintCredit, paintLyric, stage, type Block } from './kit'

interface Door {
  cx: number
  w: number
  top: number
  bottom: number
  text: { x: number; align: 'left' | 'center'; y: number; width: number; height: number; size: number }
  nextY: number | null
  credit: { x: number; y: number; size: number; align: 'left' | 'center' }
}

function door(env: LookEnv): Door {
  const { W, H, r } = env
  const u = Math.min(W, H) / 1080
  const comp = r.variant.index % 3
  if (H / W > 1.2) {
    // Lyrics stay between 10% and 75% of the height, clear of short-video captions.
    const above = comp === 1
    return {
      cx: W / 2, w: W * 0.6, top: H * (above ? 0.385 : 0.16), bottom: H * (above ? 0.8 : 0.58),
      // Narrow on purpose: a full line breaks into two rows of very large characters.
      text: { x: W / 2, align: 'center', y: H * (above ? 0.205 : 0.668), width: W * 0.68, height: H * 0.14, size: 132 * u },
      nextY: H * (above ? 0.3 : 0.753),
      credit: { x: W / 2, y: H * (above ? 0.855 : 0.062), size: 52 * u, align: 'center' },
    }
  }
  if (W / H <= 1.2) {
    return {
      cx: W / 2, w: W * 0.46, top: H * 0.16, bottom: H * 0.69,
      text: { x: W / 2, align: 'center', y: H * 0.81, width: W * 0.84, height: H * 0.16, size: 92 * u },
      nextY: H * 0.95, credit: { x: W / 2, y: H * 0.062, size: 42 * u, align: 'center' },
    }
  }
  if (comp === 2) {
    return {
      cx: W / 2, w: W * 0.25, top: H * 0.17, bottom: H * 0.72,
      text: { x: W / 2, align: 'center', y: H * 0.83, width: W * 0.8, height: H * 0.14, size: 96 * u },
      nextY: H * 0.955, credit: { x: W / 2, y: H * 0.064, size: 42 * u, align: 'center' },
    }
  }
  const mirrored = comp === 1
  const tx = mirrored ? W * 0.08 : W * 0.54
  return {
    cx: W * (mirrored ? 0.73 : 0.27), w: W * 0.3, top: H * 0.13, bottom: H * 1.01,
    text: { x: tx, align: 'left', y: H * 0.57, width: W * 0.39, height: H * 0.36, size: 150 * u },
    nextY: null, credit: { x: tx, y: H * 0.19, size: 76 * u, align: 'left' },
  }
}

/** A step from the field toward the accent. */
function step(base: string, accent: string, amount: number): string {
  if (amount >= 1) return accent
  const [l1, c1, h1] = rgbToOklch(hexToRgb(base))
  const [l2, c2, h2] = rgbToOklch(hexToRgb(accent))
  const turn = Math.atan2(Math.sin(h2 - h1), Math.cos(h2 - h1))
  const halfway = ((((h1 + turn / 2) * 180) / Math.PI) % 360 + 360) % 360
  // A wide hue jump through yellow-green goes muddy (red to teal turns olive): shade the field instead.
  if (Math.abs(turn) > 1.6 && halfway > 60 && halfway < 170) return tone(base, { l: l1 + (l2 - l1) * amount, c: c1 + (Math.min(c1, c2) - c1) * amount })
  return mixOklch(base, accent, amount)
}

export function paintArch(env: LookEnv) {
  const { ctx, W, H, r, t, art, clock, pulse } = env
  const { base, ink, accent } = r.palette
  const u = Math.min(W, H) / 1080
  const plan = door(env)
  const { cx, w, top, bottom } = plan
  const k = w / (H / W > 1.2 ? 820 : 700)

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)
  const shape = (width: number, crown: number) => {
    ctx.beginPath()
    ctx.moveTo(cx - width / 2, bottom)
    ctx.lineTo(cx - width / 2, crown + width / 2)
    ctx.arc(cx, crown + width / 2, width / 2, Math.PI, 0)
    ctx.lineTo(cx + width / 2, bottom)
    ctx.closePath()
  }
  // Nested doorways step toward the accent and swell with low, mid and high.
  const energy = [smooth(t, at => clock.low(at)), smooth(t, at => clock.rms(at)), smooth(t, at => clock.high(at)), 0.5]
  const steps: [number, number][] = [[300, 0.14], [214, 0.3], [128, 0.52], [52, 1]]
  steps.forEach(([grow, amount], i) => {
    const g = grow * k * (0.86 + 0.3 * energy[i] + 0.05 * pulse)
    shape(w + g, top - g * 0.5)
    ctx.fillStyle = step(base, accent, amount)
    ctx.fill()
  })
  shape(w + 18 * u, top - 9 * u)
  ctx.fillStyle = ink
  ctx.fill()
  ctx.save()
  shape(w, top)
  ctx.clip()
  drawArt(ctx, art, { x: cx - w / 2, y: top, w, h: bottom - top }, { zoom: 1.05 + 0.03 * Math.sin(t * 0.07) + 0.008 * pulse, fx: 0.5 + 0.05 * Math.sin(t * 0.041) })
  ctx.restore()

  const { entries, layers, credit } = stage(env, 0.3)
  paintCredit(env, plan.credit.x, plan.credit.y, plan.credit.size, ink, credit, { align: plan.credit.align, maxWidth: plan.text.width })
  const text = plan.text
  const block: Block = { x: text.x, align: text.align, y: text.y, anchor: 'middle', width: text.width, height: text.height, size: text.size, spacing: 0.06 }
  for (const layer of layers) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    ctx.save()
    ctx.globalAlpha = layer.alpha
    const drawn = paintLyric(env, entry.line, block, entry.at, ink, rgba(ink, 0.25), entry.card)
    const next = entries[layer.index + 1]
    if (next && !next.card) label(ctx, next.line.text, text.x, plan.nextY ?? drawn.bottom + 76 * u, fontString(700, 36 * u, r.stack), rgba(ink, 0.56), { align: text.align, spacing: 8 * u, maxWidth: text.width })
    ctx.restore()
  }
}
