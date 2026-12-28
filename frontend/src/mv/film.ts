// Film strip: the song runs past as frames of the artwork, one per line, with the lyric under
// (or over) the strip. Same continuity rule as looks.ts.

import { hexToRgb, luminance, rgba, rgbToOklch, shade } from './color'
import { clamp, easeInOutCubic, lerp, rand } from './rng'
import { fontString } from './lyrics'
import { drawArt, label, scratchCanvas, type LookEnv } from './looks'
import { paintCredit, paintLyric, stage, type Block } from './kit'

export function paintFilm(env: LookEnv) {
  const { ctx, W, H, r, t, art, pulse } = env
  const { base, ink } = r.palette
  const u = Math.min(W, H) / 1080
  const tall = H / W > 1.2
  const wide = W / H > 1.2
  const comp = r.variant.index % 3
  const seed = r.scene.seed
  // On a dark field the strip has to go darker still, and takes a lit edge to stand off it.
  const night = luminance(base) < 0.1
  const dark = luminance(base) < luminance(ink) ? base : ink
  const deep = shade(dark, night ? Math.max(0.08, rgbToOklch(hexToRgb(base))[0] - 0.14) : 0.17, 0, 0.045)
  const cream = shade(night ? ink : base, 0.95, 0, 0.025)
  const print = shade(night ? r.palette.accent : base, 0.84, 0.07, 0.12)

  const frameH = Math.round(wide ? H * 0.4 : tall ? W * 0.62 : H * 0.36)
  const frameW = Math.round(frameH * (wide ? 1.6 : 1.3))
  const margin = Math.round(74 * u)
  const stripH = frameH + margin * 2
  const gap = Math.round(36 * u)
  const cellW = frameW + gap
  const holes = Math.max(1, Math.round(cellW / (58 * u)))
  const pitch = cellW / holes
  // 0: tilted one way, 1: the other, 2: level, with the lyric on top.
  const above = comp === 2
  const tilt = [-3.2, 2.6, 0][comp] * (Math.PI / 180)
  const cy = H * (tall ? (above ? 0.5 : 0.4) : wide ? (above ? 0.6 : 0.495) : above ? 0.58 : 0.44)

  ctx.fillStyle = base
  ctx.fillRect(0, 0, W, H)

  const { entries, current, layers, credit } = stage(env, 0.35)
  // The strip advances one frame per entry; summing eased steps keeps it continuous when lines crowd.
  let s = 0
  for (let i = 1; i <= current; i++) s += easeInOutCubic((t - entries[i].at) / 0.7)

  ctx.save()
  ctx.translate(W / 2, cy)
  ctx.rotate(tilt)
  const reach = Math.hypot(W, H) / 2 + cellW
  ctx.save()
  ctx.shadowColor = 'rgba(10,6,16,0.34)'
  ctx.shadowBlur = 60 * u
  ctx.shadowOffsetY = 28 * u
  ctx.fillStyle = deep
  ctx.fillRect(-reach, -stripH / 2, reach * 2, stripH)
  ctx.restore()
  if (night) {
    ctx.fillStyle = rgba(cream, 0.22)
    for (const edge of [-stripH / 2 - 2 * u, stripH / 2]) ctx.fillRect(-reach, edge, reach * 2, 2 * u)
  }

  const first = Math.floor(s - reach / cellW) - 1
  const last = Math.ceil(s + reach / cellW) + 1
  const holeW = Math.round(28 * u)
  const holeH = Math.round(26 * u)
  for (let k = first; k <= last; k++) {
    const x = (k - s) * cellW - cellW / 2
    if (x > reach || x + cellW < -reach) continue
    // Each cell is drawn upright and still, then placed at its fractional position.
    const cell = scratchCanvas('film-cell', cellW, stripH)
    const g = cell.ctx
    g.fillStyle = base
    for (let h = 0; h < holes; h++) {
      for (const hy of [Math.round(14 * u), stripH - Math.round(14 * u) - holeH]) {
        g.beginPath()
        g.roundRect((h + 0.5) * pitch - holeW / 2, hy, holeW, holeH, 7 * u)
        g.fill()
      }
    }
    const focus = clamp(1 - Math.abs(k - s))
    const entry = entries[k]
    const until = entries[k + 1]?.at ?? env.clock.tl.duration
    const dwell = entry ? clamp((t - entry.at) / Math.max(1, until - entry.at)) : 0
    // A frame arriving at the gate opens up to the whole picture.
    const zoom = lerp(1.2 + rand(seed, `film-z${k}`) * 0.7, 1.0 + 0.08 * dwell + 0.012 * pulse, focus)
    const fx = lerp(0.3 + rand(seed, `film-x${k}`) * 0.4, 0.5, focus)
    const fy = lerp(0.3 + rand(seed, `film-y${k}`) * 0.35, 0.48, focus)
    const rect = { x: gap / 2, y: margin, w: frameW, h: frameH }
    g.save()
    g.beginPath()
    g.roundRect(rect.x, rect.y, rect.w, rect.h, 14 * u)
    g.clip()
    drawArt(g, art, rect, { fx, fy, zoom })
    // Bright art turns grey-brown under a heavy wash, so it gets a lighter one.
    g.fillStyle = rgba(deep, (env.artLum > 0.45 ? 0.34 : 0.52) * (1 - focus))
    g.fillRect(rect.x, rect.y, rect.w, rect.h)
    g.restore()
    if (focus > 0) {
      g.strokeStyle = rgba(cream, focus)
      g.lineWidth = 4 * u
      g.beginPath()
      g.roundRect(rect.x + 3 * u, rect.y + 3 * u, rect.w - 6 * u, rect.h - 6 * u, 11 * u)
      g.stroke()
    }
    const number = ((k % 36) + 36) % 36 + 1
    const small = fontString(800, 15 * u, r.stack)
    const printTop = Math.round(margin - 12 * u)
    const printBottom = Math.round(stripH - margin + 22 * u)
    label(g, `${number} ▸ ${number}A`, gap / 2 + 24 * u, printTop, small, print, { spacing: 3 * u })
    label(g, ((k % 3) + 3) % 3 === 0 ? 'OPENACE 400' : 'SAFETY FILM', gap / 2 + frameW * 0.56, printTop, small, rgba(print, 0.7), { spacing: 4 * u })
    label(g, `${number} ▸ ${number}A`, gap / 2 + frameW * 0.34, printBottom, small, print, { spacing: 3 * u })
    g.fillStyle = rgba(print, 0.8)
    for (let b = 0, bx = gap / 2 + frameW * 0.72; b < 11; b++) {
      const w = (rand(seed, `film-b${k}-${b}`) > 0.5 ? 7 : 3) * u
      g.fillRect(bx, printBottom - 12 * u, w, 13 * u)
      bx += w + 4 * u
    }
    ctx.drawImage(cell.canvas, x, -stripH / 2)
  }
  ctx.restore()

  // Lyric: the space left between the strip and the frame edge.
  const lift = Math.abs(Math.tan(tilt)) * W * 0.3
  let block: Omit<Block, 'x' | 'align'>
  let nextY: number
  if (tall) {
    const top = above ? H * 0.12 : cy + stripH / 2 + lift + H * 0.02
    const bottom = above ? cy - stripH / 2 - H * 0.04 : H * 0.73
    block = { y: (top + bottom) / 2, anchor: 'middle', width: W * 0.86, height: bottom - top, size: 118 * u }
    nextY = above ? bottom + H * 0.022 : H * 0.755
  } else if (above) {
    const top = H * 0.17
    const bottom = cy - stripH / 2 - 62 * u
    block = { y: (top + bottom) / 2, anchor: 'middle', width: W * 0.86, height: bottom - top, size: 96 * u }
    nextY = bottom + 36 * u
  } else {
    const top = cy + stripH / 2 + lift
    const bottom = H - 70 * u
    block = { y: (top + bottom) / 2, anchor: 'middle', width: W * 0.86, height: Math.max(90 * u, bottom - top), size: 92 * u }
    nextY = H - 30 * u
  }
  for (const layer of layers) {
    const entry = entries[layer.index]
    if (!entry || layer.alpha <= 0.001) continue
    ctx.save()
    ctx.globalAlpha = layer.alpha
    paintLyric(env, entry.line, { ...block, x: W / 2, align: 'center', spacing: 0.05 }, entry.at, ink, rgba(ink, 0.26), entry.card)
    const next = entries[layer.index + 1]
    if (next && !next.card) label(ctx, next.line.text, W / 2, nextY, fontString(700, 28 * u, r.stack), rgba(ink, 0.56), { align: 'center', spacing: 7 * u, maxWidth: W * 0.8 })
    ctx.restore()
  }
  paintCredit(env, tall ? W * 0.08 : 92 * u, tall ? (above ? H * 0.82 : H * 0.085) : 140 * u, 62 * u, ink, credit, { maxWidth: W * 0.6 })
}
