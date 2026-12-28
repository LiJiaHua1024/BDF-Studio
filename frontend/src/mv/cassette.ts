// Cassette: a tape with the artwork on its label. The reels turn slowly and the tape moves
// from the left reel to the right one as the song plays. Same continuity rule as looks.ts.

import { luminance, mixHex, rgba, shade } from './color'
import { clamp, lerp } from './rng'
import { fontString } from './lyrics'
import { bandAt } from './layers'
import { drawArt, label, type LookEnv } from './looks'
import { paintLyric, stage, type Block } from './kit'

/** The shell is drawn on a fixed 1140 x 724 board, centred on the origin, then placed. */
const BOARD = { w: 1140, h: 724 }

interface Deck {
  cx: number
  cy: number
  k: number
  tilt: number
  text: { y: number; width: number; height: number; size: number }
  nextY: number
}

function deck(env: LookEnv): Deck {
  const { W, H, r } = env
  const u = Math.min(W, H) / 1080
  const comp = r.variant.index % 3
  const tilt = comp === 1 ? -0.07 : 0
  const below = comp === 2
  if (H / W > 1.2) {
    return { cx: W / 2, cy: H * (below ? 0.34 : 0.49), k: (W * 0.9) / BOARD.w, tilt, text: { y: H * (below ? 0.625 : 0.235), width: W * 0.86, height: H * 0.14, size: 124 * u }, nextY: H * (below ? 0.745 : 0.735) }
  }
  const wide = W / H > 1.2
  const k = Math.min((H * (wide ? 0.67 : 0.56)) / BOARD.h, (W * 0.88) / BOARD.w)
  if (below) return { cx: W / 2, cy: H * 0.415, k, tilt, text: { y: H * 0.858, width: W * 0.86, height: H * 0.15, size: 100 * u }, nextY: H * 0.966 }
  return { cx: W / 2, cy: H * (wide ? 0.566 : 0.575), k, tilt, text: { y: H * 0.137, width: W * 0.86, height: H * 0.17, size: 104 * u }, nextY: H * 0.966 }
}

export function paintCassette(env: LookEnv) {
  const { ctx, W, H, r, t, art, clock } = env
  const { base, ink, accent } = r.palette
  const u = Math.min(W, H) / 1080
  const plan = deck(env)
  const lightField = luminance(base) > 0.6
  const cream = shade(luminance(base) < 0.1 ? ink : base, 0.945, 0, 0.028)
  const deep = shade(luminance(base) < luminance(ink) ? base : ink, 0.27, 0.045, 0.085)
  // A pale field takes a dark shell, so the tape always stands off it.
  const shell = lightField ? deep : cream
  const mark = lightField ? cream : deep
  const spot = shade(lightField ? accent : base, 0.62, 0.12, 0.17)
  const hole = shade(deep, 0.2, 0, 0.06)

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)

  ctx.save()
  ctx.translate(plan.cx, plan.cy)
  ctx.rotate(plan.tilt)
  ctx.scale(plan.k, plan.k)
  const left = -BOARD.w / 2
  const top = -BOARD.h / 2
  const rounded = (x: number, y: number, w: number, h: number, radius: number, color: string) => {
    ctx.fillStyle = color
    ctx.beginPath()
    ctx.roundRect(x, y, w, h, radius)
    ctx.fill()
  }
  const dot = (x: number, y: number, radius: number, color: string) => {
    ctx.fillStyle = color
    ctx.beginPath()
    ctx.arc(x, y, radius, 0, Math.PI * 2)
    ctx.fill()
  }
  ctx.save()
  ctx.shadowColor = 'rgba(10,6,14,0.34)'
  ctx.shadowBlur = 70 * u
  ctx.shadowOffsetY = 34 * u
  rounded(left, top, BOARD.w, BOARD.h, 46, shell)
  ctx.restore()
  ctx.strokeStyle = rgba(mark, 0.16)
  ctx.lineWidth = 3
  ctx.beginPath()
  ctx.roundRect(left + 14, top + 14, BOARD.w - 28, BOARD.h - 28, 36)
  ctx.stroke()
  for (const [sx, sy] of [[left + 44, top + 44], [-left - 44, top + 44], [left + 44, -top - 44], [-left - 44, -top - 44]]) {
    dot(sx, sy, 15, mixHex(shell, mark, 0.3))
    ctx.strokeStyle = shell
    ctx.lineWidth = 4
    ctx.beginPath()
    ctx.moveTo(sx - 7, sy - 7)
    ctx.lineTo(sx + 7, sy + 7)
    ctx.moveTo(sx + 7, sy - 7)
    ctx.lineTo(sx - 7, sy + 7)
    ctx.stroke()
  }

  const lx = left + 86
  const ly = top + 48
  const lw = BOARD.w - 172
  const lh = 500
  ctx.save()
  ctx.beginPath()
  ctx.roundRect(lx, ly, lw, lh, 22)
  ctx.clip()
  // Drawn past the label: an image's own rectangular clip snaps to whole pixels while the shell
  // swells on the beat, so only the rounded clip may form its edge.
  drawArt(ctx, art, { x: lx - 6, y: ly - 6, w: lw + 12, h: lh + 12 }, { fy: 0.44 })
  ctx.fillStyle = cream
  ctx.fillRect(lx, ly, lw, 108)
  const stripes = [spot, shade(base, 0.72, 0, 0.16), deep]
  stripes.forEach((color, i) => {
    ctx.fillStyle = color
    ctx.fillRect(lx, ly + 108 + i * 11, lw, 11)
  })
  ctx.restore()
  label(ctx, 'A', lx + 30, ly + 82, fontString(900, 76, r.stack), spot)
  if (r.scene.show_title) {
    label(ctx, r.title, lx + 112, ly + 73, fontString(900, 46, r.stack), deep, { spacing: 5, maxWidth: lw * 0.54 })
    label(ctx, r.artist, lx + lw - 30, ly + 70, fontString(700, 24, r.stack), rgba(deep, 0.72), { align: 'right', spacing: 5, maxWidth: lw * 0.26 })
  }

  // Tape window: two reels, the pack passing from left to right over the length of the song.
  const wx = -300
  const wy = ly + 290
  const ww = 600
  const wh = 176
  ctx.save()
  ctx.shadowColor = 'rgba(10,6,14,0.3)'
  ctx.shadowBlur = 24 * u
  ctx.shadowOffsetY = 8 * u
  rounded(wx, wy, ww, wh, wh / 2, hole)
  ctx.restore()
  ctx.save()
  ctx.beginPath()
  ctx.roundRect(wx, wy, ww, wh, wh / 2)
  ctx.clip()
  const played = clamp(t / Math.max(1, clock.tl.duration))
  // One turn of a reel in six seconds: visibly playing, never a blur.
  const turn = (t / 6) * Math.PI * 2
  const mid = wy + wh / 2
  for (const [rx, pack] of [[wx + 100, lerp(98, 62, played)], [wx + ww - 100, lerp(62, 98, played)]]) {
    dot(rx, mid, pack, '#4a352e')
    ctx.strokeStyle = 'rgba(0,0,0,0.26)'
    ctx.lineWidth = 1.5
    for (let ring = 60; ring < pack; ring += 9) {
      ctx.beginPath()
      ctx.arc(rx, mid, ring, 0, Math.PI * 2)
      ctx.stroke()
    }
    dot(rx, mid, 56, cream)
    dot(rx, mid, 34, hole)
    for (let i = 0; i < 6; i++) {
      ctx.save()
      ctx.translate(rx, mid)
      ctx.rotate(turn + (i * Math.PI) / 3)
      ctx.fillStyle = cream
      ctx.fillRect(-5, -35, 10, 15)
      ctx.restore()
    }
  }
  ctx.restore()
  // A small level meter between the reels: the part of the deck that moves with the music.
  ctx.fillStyle = rgba(cream, 0.12)
  ctx.fillRect(-96, wy + 38, 192, 100)
  ctx.fillStyle = rgba(cream, 0.72)
  for (let i = 0; i <= 8; i++) {
    const level = 8 + 62 * Math.pow(bandAt(clock, t, (i / 8) * 0.85), 1.4)
    ctx.fillRect(-82 + i * 20, wy + 124 - level, 6, level)
  }

  ctx.fillStyle = mixHex(shell, mark, 0.1)
  ctx.beginPath()
  ctx.moveTo(left + 250, -top - 14)
  ctx.lineTo(left + 292, -top - 132)
  ctx.lineTo(-left - 292, -top - 132)
  ctx.lineTo(-left - 250, -top - 14)
  ctx.closePath()
  ctx.fill()
  for (const dx of [-190, 190]) dot(dx, -top - 66, 21, hole)
  for (const dx of [-88, 62]) rounded(dx, -top - 80, 28, 28, 6, hole)
  ctx.restore()

  const { entries, layers } = stage(env, 0.3)
  const block: Block = { x: W / 2, align: 'center', y: plan.text.y, anchor: 'middle', width: plan.text.width, height: plan.text.height, size: plan.text.size, spacing: 0.06 }
  for (const layer of layers) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    ctx.save()
    ctx.globalAlpha = layer.alpha
    paintLyric(env, entry.line, block, entry.at, ink, rgba(ink, 0.27), entry.card)
    const next = entries[layer.index + 1]
    if (next && !next.card) label(ctx, next.line.text, W / 2, plan.nextY, fontString(700, 30 * u, r.stack), rgba(ink, 0.62), { align: 'center', spacing: 8 * u, maxWidth: W * 0.8 })
    ctx.restore()
  }
}
