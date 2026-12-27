// MV renderer: one deterministic frame function shared by live preview and export.

import type { MvAssetUrls, MvScene, MvTimeline } from './types'
import { MusicClock } from './music'
import { GlPipeline } from './gl'
import { hexToRgb, rgba } from './color'
import { BG_MODE, resolveScene, type ResolvedScene } from './scene'
import { clamp, easeInOutCubic, easeOutCubic, smoothstep } from './rng'
import { LyricTypesetter, fontString, paintKinetic, paintList, paintSubtitle, type ListParams, type TextStyle } from './lyrics'
import {
  CoverCard,
  Vinyl,
  blurredCover,
  generatedCover,
  paintBars,
  paintBlocks,
  paintLetterbox,
  paintMelody,
  paintRing,
  paintTitle,
  paintWave,
} from './layers'

type C2D = OffscreenCanvasRenderingContext2D

async function loadBitmap(url: string, fetcher: (url: string) => Promise<Response>): Promise<ImageBitmap> {
  const res = await fetcher(url)
  if (!res.ok) throw new Error(`asset ${url} failed: ${res.status}`)
  return createImageBitmap(await res.blob())
}

async function loadVideo(url: string, fetcher: (url: string) => Promise<Response>): Promise<HTMLVideoElement> {
  const v = document.createElement('video')
  v.muted = true
  v.playsInline = true
  v.preload = 'auto'
  v.loop = true
  const res = await fetcher(url)
  if (!res.ok) throw new Error(`background video failed to load: ${res.status}`)
  v.src = URL.createObjectURL(await res.blob())
  await new Promise<void>((resolve, reject) => {
    v.onloadeddata = () => resolve()
    v.onerror = () => reject(new Error(`background video failed to load: ${url}`))
  })
  return v
}

export class MvRenderer {
  readonly canvas: HTMLCanvasElement | OffscreenCanvas
  readonly width: number
  readonly height: number
  private gl: GlPipeline
  private fg: OffscreenCanvas
  private ctx: C2D
  private ts: LyricTypesetter
  private clock: MusicClock | null = null
  private r: ResolvedScene | null = null
  private card: CoverCard | null = null
  private vinyl: Vinyl | null = null
  private video: HTMLVideoElement | null = null
  private mediaAspect = 16 / 9
  private loadToken = 0

  constructor(canvas: HTMLCanvasElement | OffscreenCanvas, width: number, height: number) {
    this.canvas = canvas
    this.width = width
    this.height = height
    canvas.width = width
    canvas.height = height
    this.gl = new GlPipeline(canvas, width, height)
    this.fg = new OffscreenCanvas(width, height)
    this.ctx = this.fg.getContext('2d')!
    this.ts = new LyricTypesetter(this.ctx)
  }

  get resolved(): ResolvedScene | null {
    return this.r
  }

  get ready(): boolean {
    return !!this.r
  }

  async load(scene: MvScene, tl: MvTimeline, assets: MvAssetUrls = {}, fetcher: (url: string) => Promise<Response> = url => fetch(url)): Promise<void> {
    const token = ++this.loadToken
    const clock = new MusicClock(tl)
    let cover: ImageBitmap | null = null
    if (assets.cover) {
      try {
        cover = await loadBitmap(assets.cover, fetcher)
      } catch {
        cover = null
      }
    }
    let mediaImage: ImageBitmap | null = null
    let video: HTMLVideoElement | null = null
    if (assets.background) {
      try {
        if (assets.backgroundKind === 'video') video = await loadVideo(assets.background, fetcher)
        else mediaImage = await loadBitmap(assets.background, fetcher)
      } catch {
        mediaImage = null
        video = null
      }
    }
    const r = resolveScene(scene, tl, { hasCover: !!cover, hasMedia: !!(mediaImage || video) })
    const weights = [400, 500, 600, 650, 700, 800]
    await Promise.all(weights.map(w => document.fonts.load(fontString(w, 48, r.stack), tl.lines[0]?.text || '歌词')).map(p => p.catch(() => null)))
    if (token !== this.loadToken) return
    const coverSrc: CanvasImageSource = cover ?? generatedCover(1024, r.palette, scene.seed, r.title || ' ', r.artist, r.stack)
    const iw = cover ? cover.width : 1024
    const ih = cover ? cover.height : 1024
    this.card = new CoverCard(coverSrc, iw, ih)
    this.vinyl = new Vinyl(this.card)
    this.gl.setCover(blurredCover(coverSrc, iw, ih))
    this.video?.pause()
    this.video = video
    if (video) {
      this.mediaAspect = video.videoWidth / Math.max(1, video.videoHeight)
      this.gl.setMedia(video)
    } else if (mediaImage) {
      this.mediaAspect = mediaImage.width / Math.max(1, mediaImage.height)
      this.gl.setMedia(mediaImage)
    } else if (cover && r.bg === 'media') {
      this.mediaAspect = cover.width / Math.max(1, cover.height)
      this.gl.setMedia(cover)
    } else this.gl.setMedia(null)
    this.ts = new LyricTypesetter(this.ctx)
    this.clock = clock
    this.r = r
  }

  /** Seek frame-dependent media (background video) before an exact render. */
  async prepare(t: number): Promise<void> {
    const v = this.video
    if (!v || !v.duration || !isFinite(v.duration)) return
    const target = t % v.duration
    if (Math.abs(v.currentTime - target) < 1 / 120) return
    await new Promise<void>(resolve => {
      const done = () => {
        v.removeEventListener('seeked', done)
        resolve()
      }
      v.addEventListener('seeked', done)
      v.currentTime = target
    })
  }

  /** Keep a playing background video loosely synced during live preview. */
  syncPreviewVideo(t: number, playing: boolean) {
    const v = this.video
    if (!v || !v.duration) return
    const target = t % v.duration
    if (Math.abs(v.currentTime - target) > 0.3) v.currentTime = target
    if (playing && v.paused) void v.play().catch(() => undefined)
    if (!playing && !v.paused) v.pause()
  }

  render(t: number, frame = Math.round(t * 30)): void {
    const r = this.r
    const clock = this.clock
    if (!r || !clock) return
    const ctx = this.ctx
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.clearRect(0, 0, this.width, this.height)
    ctx.globalAlpha = 1
    ctx.textAlign = 'left'
    const beat = clock.beat(t)
    const sectionLevel = clock.sectionLevel(t)
    const pulse = Math.pow(1 - beat.phase, 3) * (beat.down ? 1 : 0.5) * r.motion * smoothstep(0.35, 0.85, sectionLevel)
    const env = { t, beat, pulse, sectionLevel, level: clock.level(t) }
    switch (r.scene.archetype) {
      case 'portrait':
        this.composePortrait(ctx, r, clock, env)
        break
      case 'kinetic':
        this.composeKinetic(ctx, r, clock, env)
        break
      case 'cinema':
        this.composeCinema(ctx, r, clock, env)
        break
      case 'vinyl':
        this.composeVinyl(ctx, r, clock, env)
        break
      case 'visualizer':
        this.composeVisualizer(ctx, r, clock, env)
        break
      default:
        this.composeCoverLyrics(ctx, r, clock, env)
    }
    if (this.video) this.gl.setMedia(this.video)
    const p = r.palette
    this.gl.draw(
      {
        mode: BG_MODE[r.bg],
        time: t,
        seed: (r.scene.seed % 997) * 0.37,
        motion: r.motion,
        level: env.level,
        pulse,
        light: p.light,
        base: hexToRgb(p.base),
        mid: hexToRgb(p.mid),
        accent: hexToRgb(p.accent),
        ceil: r.ceil,
        mediaAspect: this.mediaAspect,
      },
      this.fg,
      { frame, grain: r.finish.grain, vignette: p.light ? r.finish.vignette * 0.4 : r.finish.vignette, lift: r.finish.lift, base: hexToRgb(p.base), light: p.light },
    )
  }

  dispose() {
    this.gl.dispose()
    this.video?.pause()
    this.video = null
  }

  // ---------------------------------------------------------------- helpers

  private get shape(): 'landscape' | 'portrait' | 'square' {
    const ratio = this.width / this.height
    return ratio > 1.2 ? 'landscape' : ratio < 0.83 ? 'portrait' : 'square'
  }

  private textStyle(r: ResolvedScene, weight: number, extra: Partial<TextStyle> = {}): TextStyle {
    return {
      stack: r.stack,
      weight,
      ink: r.palette.ink,
      accent: r.palette.accent,
      dimAlpha: r.palette.light ? 0.48 : 0.48,
      shadow: !r.palette.light,
      letterSpacing: 0,
      ...extra,
    }
  }

  private listParams(base: Partial<ListParams> & Pick<ListParams, 'x' | 'y' | 'w' | 'h' | 'size'>, kind: 'scroll' | 'focus'): ListParams {
    const common = { align: 'left' as const, maxRows: 2, lead: 0.32, moveTime: 0.62 }
    if (kind === 'focus') {
      return { ...common, anchor: 0.2, gap: 0.62, pastAlpha: 0, futureAlpha: 0.58, inactiveScale: 0.82, visiblePast: 0.9, visibleFuture: 1.2, ...base }
    }
    return { ...common, anchor: 0.36, gap: 0.5, pastAlpha: 0.46, futureAlpha: 0.58, inactiveScale: 0.94, visiblePast: 2.5, visibleFuture: 3.5, ...base }
  }

  private paintLyrics(ctx: C2D, r: ResolvedScene, clock: MusicClock, t: number, list: Partial<ListParams> & Pick<ListParams, 'x' | 'y' | 'w' | 'h' | 'size'>, subtitle: { x: number; baseline: number; w: number; size: number }) {
    if (r.lyrics === 'scroll' || r.lyrics === 'focus') {
      paintList(ctx, this.ts, clock, t, this.textStyle(r, 700), this.listParams(list, r.lyrics))
    } else if (r.lyrics === 'subtitle') {
      paintSubtitle(ctx, this.ts, clock, t, this.textStyle(r, r.serif ? 500 : 600), { ...subtitle, align: 'center', maxRows: 2, anchorBottom: true })
    } else {
      const W = this.width
      const H = this.height
      const safe = this.shape === 'portrait' ? { x: W * 0.07, y: H * 0.14, w: W * 0.76, h: H * 0.58 } : { x: W * 0.07, y: H * 0.12, w: W * 0.86, h: H * 0.72 }
      paintKinetic(ctx, this.ts, clock, t, this.textStyle(r, 800, { shadow: false }), { W, H, portrait: this.shape === 'portrait', seed: r.scene.seed, motion: r.motion, safe })
    }
  }

  private paintViz(ctx: C2D, r: ResolvedScene, clock: MusicClock, t: number, rect: { x: number; y: number; w: number; h: number }, ring?: { cx: number; cy: number; r0: number; len: number }) {
    const color = rgba(r.palette.ink, 0.82)
    if (r.viz === 'bars') paintBars(ctx, clock, t, rect.x, rect.y, rect.w, rect.h, color)
    else if (r.viz === 'wave') paintWave(ctx, clock, t, rect.x, rect.y, rect.w, rect.h, r.palette.ink)
    else if (r.viz === 'melody') paintMelody(ctx, clock, t, rect.x, rect.y, rect.w, rect.h, r.palette)
    else if (r.viz === 'ring') {
      const g = ring ?? { cx: rect.x + rect.w / 2, cy: rect.y + rect.h / 2, r0: rect.h * 0.3, len: rect.h * 0.2 }
      paintRing(ctx, clock, t, g.cx, g.cy, g.r0, g.len, rgba(r.palette.ink, 0.85))
    }
  }

  private breathe(r: ResolvedScene, env: { level: number; pulse: number }) {
    return 1 + 0.012 * r.motion * env.level + 0.006 * env.pulse
  }

  // ------------------------------------------------------------- archetypes

  private composeCoverLyrics(ctx: C2D, r: ResolvedScene, clock: MusicClock, env: { t: number; level: number; pulse: number }) {
    const W = this.width
    const H = this.height
    const t = env.t
    const card = this.card!
    const intro = easeOutCubic(clamp(t / 1.2))
    const sc = this.breathe(r, env)
    const ls = r.scene.lyric_scale
    if (this.shape === 'landscape') {
      const cs = H * 0.5
      const cx = W * 0.085
      const cy = H * 0.5 - cs / 2 - H * 0.04
      card.draw(ctx, cx, cy + (1 - intro) * H * 0.02, cs, { scale: sc, alpha: intro })
      if (r.scene.show_title) paintTitle(ctx, cx, cy + cs + H * 0.035, r.title, r.artist, H * 0.028, r.stack, r.palette, 'left', intro, cs)
      if (r.viz !== 'none') this.paintViz(ctx, r, clock, t, { x: cx, y: cy + cs + H * 0.13, w: cs, h: H * 0.07 })
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.5, y: H * 0.1, w: W * 0.42, h: H * 0.8, size: H * 0.054 * ls }, { x: W * 0.71, baseline: H * 0.82, w: W * 0.42, size: H * 0.046 * ls })
    } else if (this.shape === 'portrait') {
      const cs = W * 0.54
      const cx = W * 0.08
      const cy = H * 0.102
      card.draw(ctx, cx, cy, cs, { scale: sc, alpha: intro })
      if (r.scene.show_title) paintTitle(ctx, cx, cy + cs + W * 0.032, r.title, r.artist, W * 0.04, r.stack, r.palette, 'left', intro, W * 0.74)
      if (r.viz !== 'none') this.paintViz(ctx, r, clock, t, { x: W * 0.08, y: H * 0.71, w: W * 0.74, h: H * 0.04 })
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.08, y: H * 0.505, w: W * 0.74, h: H * 0.245, size: W * 0.06 * ls, anchor: 0.26, visibleFuture: 2.4, visiblePast: 1.4 }, { x: W * 0.45, baseline: H * 0.72, w: W * 0.74, size: W * 0.058 * ls })
    } else {
      const cs = H * 0.34
      const cx = W * 0.08
      const cy = H * 0.08
      card.draw(ctx, cx, cy, cs, { scale: sc, alpha: intro })
      if (r.scene.show_title) paintTitle(ctx, cx + cs + W * 0.05, cy + cs - H * 0.09, r.title, r.artist, H * 0.032, r.stack, r.palette, 'left', intro, W * 0.4)
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.08, y: H * 0.5, w: W * 0.84, h: H * 0.44, size: H * 0.052 * ls, anchor: 0.2 }, { x: W / 2, baseline: H * 0.88, w: W * 0.84, size: H * 0.048 * ls })
    }
  }

  private composePortrait(ctx: C2D, r: ResolvedScene, clock: MusicClock, env: { t: number; level: number; pulse: number }) {
    const W = this.width
    const H = this.height
    const t = env.t
    const card = this.card!
    const intro = easeOutCubic(clamp(t / 1.2))
    const sc = this.breathe(r, env)
    const ls = r.scene.lyric_scale
    if (this.shape === 'portrait') {
      const cs = W * 0.64
      const cx = (W - cs) / 2
      const cy = H * 0.115
      card.draw(ctx, cx, cy + (1 - intro) * W * 0.03, cs, { scale: sc, alpha: intro, radius: 0.03 })
      if (r.scene.show_title) paintTitle(ctx, W / 2, cy + cs + W * 0.045, r.title, r.artist, W * 0.042, r.stack, r.palette, 'center', intro, W * 0.72)
      if (r.viz !== 'none') this.paintViz(ctx, r, clock, t, { x: W * 0.14, y: H * 0.715, w: W * 0.72, h: H * 0.035 })
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.14, y: H * 0.575, w: W * 0.72, h: H * 0.18, size: W * 0.074 * ls, align: 'center', anchor: 0.12 }, { x: W / 2, baseline: H * 0.7, w: W * 0.72, size: W * 0.06 * ls })
    } else if (this.shape === 'landscape') {
      const cs = H * 0.56
      const cx = W * 0.1
      const cy = (H - cs) / 2 - H * 0.03
      card.draw(ctx, cx, cy, cs, { scale: sc, alpha: intro, radius: 0.03 })
      if (r.scene.show_title) paintTitle(ctx, cx, cy + cs + H * 0.035, r.title, r.artist, H * 0.028, r.stack, r.palette, 'left', intro, cs)
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.5, y: H * 0.3, w: W * 0.42, h: H * 0.42, size: H * 0.062 * ls, anchor: 0.3 }, { x: W * 0.71, baseline: H * 0.7, w: W * 0.42, size: H * 0.05 * ls })
    } else {
      const cs = H * 0.44
      const cx = (W - cs) / 2
      const cy = H * 0.07
      card.draw(ctx, cx, cy, cs, { scale: sc, alpha: intro, radius: 0.03 })
      if (r.scene.show_title) paintTitle(ctx, W / 2, cy + cs + H * 0.03, r.title, r.artist, H * 0.03, r.stack, r.palette, 'center', intro, W * 0.8)
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.1, y: H * 0.66, w: W * 0.8, h: H * 0.3, size: H * 0.054 * ls, align: 'center', anchor: 0.12 }, { x: W / 2, baseline: H * 0.9, w: W * 0.8, size: H * 0.05 * ls })
    }
  }

  private composeKinetic(ctx: C2D, r: ResolvedScene, clock: MusicClock, env: { t: number; pulse: number }) {
    const W = this.width
    const H = this.height
    const t = env.t
    paintBlocks(ctx, clock, t, W, H, r.palette, r.scene.seed, r.motion)
    const zoom = 1 + 0.014 * env.pulse
    ctx.save()
    ctx.translate(W / 2, H / 2)
    ctx.scale(zoom, zoom)
    ctx.translate(-W / 2, -H / 2)
    this.paintLyrics(ctx, r, clock, t, { x: 0, y: 0, w: W, h: H, size: H * 0.05 }, { x: W / 2, baseline: H * 0.85, w: W * 0.8, size: H * 0.05 })
    ctx.restore()
    const unit = Math.min(W, H)
    if (r.scene.show_title) {
      ctx.save()
      ctx.font = fontString(700, unit * 0.024, r.stack)
      ctx.fillStyle = r.palette.ink
      ctx.textBaseline = 'top'
      const x = W * 0.07
      const y = this.shape === 'portrait' ? H * 0.105 : H * 0.065
      ctx.fillText(r.title, x, y)
      if (r.artist) {
        ctx.font = fontString(400, unit * 0.02, r.stack)
        ctx.globalAlpha = 0.65
        ctx.fillText(r.artist, x, y + unit * 0.034)
      }
      ctx.restore()
    }
    if (r.viz !== 'none') this.paintViz(ctx, r, clock, t, this.shape === 'portrait' ? { x: W * 0.07, y: H * 0.76, w: W * 0.76, h: H * 0.04 } : { x: W * 0.07, y: H * 0.86, w: W * 0.4, h: H * 0.06 })
  }

  private composeCinema(ctx: C2D, r: ResolvedScene, clock: MusicClock, env: { t: number }) {
    const W = this.width
    const H = this.height
    const t = env.t
    const ls = r.scene.lyric_scale
    const lines = clock.leadLines
    const first = lines[0]?.start ?? Infinity
    let bar = 0
    if (this.shape === 'landscape') bar = paintLetterbox(ctx, W, H, 2.2)
    // Soft bottom gradient scrim so subtitles stay crisp over full-bleed cover/video footage
    if (r.bg === 'media') {
      const scrimTop = this.shape === 'landscape' ? H * 0.54 : H * 0.48
      const scrimBot = this.shape === 'landscape' ? H - bar : H
      const grad = ctx.createLinearGradient(0, scrimTop, 0, scrimBot)
      grad.addColorStop(0, 'rgba(0,0,0,0)')
      grad.addColorStop(0.55, 'rgba(0,0,0,0.42)')
      grad.addColorStop(1, 'rgba(0,0,0,0.78)')
      ctx.fillStyle = grad
      ctx.fillRect(0, scrimTop, W, scrimBot - scrimTop)
    }
    if (r.scene.show_title && first > 3.4) {
      const a = easeOutCubic(clamp((t - 0.4) / 1.2)) * (1 - easeInOutCubic(clamp((t - (first - 1.6)) / 0.9)))
      if (a > 0.01) {
        const unit = Math.min(W, H)
        ctx.save()
        ctx.globalAlpha = a
        ctx.textAlign = 'center'
        ctx.textBaseline = 'middle'
        ctx.fillStyle = r.palette.ink
        let size = unit * 0.075
        ctx.font = fontString(500, size, r.stack)
        while (ctx.measureText(r.title).width > W * 0.8 && size > unit * 0.04) {
          size *= 0.94
          ctx.font = fontString(500, size, r.stack)
        }
        ctx.fillText(r.title, W / 2, H * 0.47)
        ctx.fillStyle = rgba(r.palette.ink, 0.5)
        const ruleW = unit * 0.08 * easeOutCubic(clamp((t - 0.9) / 1.0))
        ctx.fillRect(W / 2 - ruleW / 2, H * 0.47 + size * 0.75, ruleW, Math.max(1, unit * 0.0016))
        if (r.artist) {
          ctx.font = fontString(400, unit * 0.026, r.stack)
          ctx.fillStyle = rgba(r.palette.ink, 0.7)
          ctx.fillText(r.artist, W / 2, H * 0.47 + size * 0.75 + unit * 0.045)
        }
        ctx.restore()
      }
    }
    if (r.viz !== 'none') this.paintViz(ctx, r, clock, t, { x: W * 0.3, y: H - bar - H * 0.2, w: W * 0.4, h: H * 0.03 })
    if (this.shape === 'landscape') {
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.15, y: H * 0.55, w: W * 0.7, h: H * 0.3, size: H * 0.054 * ls }, { x: W / 2, baseline: H - bar - H * 0.075, w: W * 0.72, size: H * 0.054 * ls })
    } else if (this.shape === 'portrait') {
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.12, y: H * 0.5, w: W * 0.74, h: H * 0.22, size: W * 0.07 * ls, align: 'center' }, { x: W * 0.48, baseline: H * 0.71, w: W * 0.74, size: W * 0.07 * ls })
    } else {
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.1, y: H * 0.6, w: W * 0.8, h: H * 0.3, size: H * 0.05 * ls, align: 'center' }, { x: W / 2, baseline: H * 0.88, w: W * 0.8, size: H * 0.05 * ls })
    }
  }

  private composeVinyl(ctx: C2D, r: ResolvedScene, clock: MusicClock, env: { t: number; level: number; pulse: number }) {
    const W = this.width
    const H = this.height
    const t = env.t
    const card = this.card!
    const vinyl = this.vinyl!
    const ls = r.scene.lyric_scale
    const slide = easeInOutCubic(clamp((t - 0.2) / 1.6))
    const spin = t < 1.5 ? (t * t) / 3 : t - 0.75 // ease into 33 1/3 rpm
    const angle = spin * Math.PI * 2 * (100 / 3 / 60)
    const place = (s: number, sx: number, sy: number) => {
      const d = s * 0.95
      const cxFinal = sx + s * 1.04
      const cx = sx + s / 2 + (cxFinal - sx - s / 2) * slide
      const cy = sy + s / 2
      if (r.viz === 'ring') paintRing(ctx, clock, t, cx, cy, d * 0.52, d * 0.09, rgba(r.palette.ink, 0.7))
      vinyl.draw(ctx, cx, cy, d, angle)
      card.draw(ctx, sx, sy, s, { radius: 0.006, shadow: 0.05 })
    }
    if (this.shape === 'landscape') {
      const s = H * 0.5
      const sx = W * 0.07
      const sy = H * 0.5 - s / 2 - H * 0.035
      place(s, sx, sy)
      if (r.scene.show_title) paintTitle(ctx, sx, sy + s + H * 0.035, r.title, r.artist, H * 0.028, r.stack, r.palette, 'left', 1, s)
      if (r.viz !== 'none' && r.viz !== 'ring') this.paintViz(ctx, r, clock, t, { x: W * 0.6, y: H * 0.8, w: W * 0.32, h: H * 0.05 })
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.6, y: H * 0.25, w: W * 0.34, h: H * 0.5, size: H * 0.05 * ls, anchor: 0.3 }, { x: W * 0.77, baseline: H * 0.75, w: W * 0.34, size: H * 0.044 * ls })
    } else if (this.shape === 'portrait') {
      const s = W * 0.49
      const sx = W * 0.08
      const sy = H * 0.12
      place(s, sx, sy)
      if (r.scene.show_title) paintTitle(ctx, sx, sy + s + W * 0.04, r.title, r.artist, W * 0.042, r.stack, r.palette, 'left', 1, W * 0.74)
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.08, y: H * 0.465, w: W * 0.74, h: H * 0.27, size: W * 0.066 * ls }, { x: W * 0.45, baseline: H * 0.72, w: W * 0.74, size: W * 0.058 * ls })
    } else {
      const s = H * 0.42
      const sx = W * 0.08
      const sy = H * 0.09
      place(s, sx, sy)
      this.paintLyrics(ctx, r, clock, t, { x: W * 0.08, y: H * 0.62, w: W * 0.84, h: H * 0.32, size: H * 0.05 * ls, anchor: 0.15 }, { x: W / 2, baseline: H * 0.9, w: W * 0.84, size: H * 0.046 * ls })
    }
  }

  private composeVisualizer(ctx: C2D, r: ResolvedScene, clock: MusicClock, env: { t: number; level: number; pulse: number }) {
    const W = this.width
    const H = this.height
    const t = env.t
    const card = this.card!
    const ls = r.scene.lyric_scale
    const portrait = this.shape === 'portrait'
    const cx = W / 2
    const cy = portrait ? H * 0.34 : H * 0.43
    const rad = portrait ? W * 0.2 : H * 0.155
    const intro = easeOutCubic(clamp(t / 1.4))
    if (r.viz === 'ring' || r.viz === 'none') {
      if (r.viz === 'ring') paintRing(ctx, clock, t, cx, cy, rad * 1.1, (portrait ? W : H) * 0.11 * intro, rgba(r.palette.ink, 0.85))
      const d = rad * 2 * this.breathe(r, env)
      ctx.save()
      ctx.globalAlpha = intro
      ctx.translate(cx, cy)
      ctx.drawImage(card.circle(rad * 2), -d / 2, -d / 2, d, d)
      ctx.restore()
    } else {
      const rect = portrait ? { x: W * 0.08, y: H * 0.22, w: W * 0.84, h: H * 0.26 } : { x: W * 0.12, y: H * 0.26, w: W * 0.76, h: H * 0.32 }
      this.paintViz(ctx, r, clock, t, rect)
    }
    if (r.scene.show_title) {
      const unit = Math.min(W, H)
      paintTitle(ctx, W * 0.07, portrait ? H * 0.105 : H * 0.065, r.title, r.artist, unit * 0.026, r.stack, r.palette, 'left', intro, W * 0.6)
    }
    if (portrait) this.paintLyrics(ctx, r, clock, t, { x: W * 0.1, y: H * 0.55, w: W * 0.7, h: H * 0.2, size: W * 0.058 * ls, align: 'center' }, { x: W * 0.45, baseline: H * 0.7, w: W * 0.7, size: W * 0.054 * ls })
    else this.paintLyrics(ctx, r, clock, t, { x: W * 0.15, y: H * 0.65, w: W * 0.7, h: H * 0.25, size: H * 0.05 * ls, align: 'center', anchor: 0.2 }, { x: W / 2, baseline: H * 0.84, w: W * 0.72, size: H * 0.05 * ls })
  }
}
