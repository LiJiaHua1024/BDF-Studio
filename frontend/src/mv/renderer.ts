// MV renderer: one deterministic frame function shared by live preview and export.

import type { MvAssetUrls, MvScene, MvTimeline } from './types'
import { MusicClock } from './music'
import { GlPipeline } from './gl'
import { hexToRgb, luminance, rgbToHex } from './color'
import { resolveScene, type ResolvedScene } from './scene'
import { smoothstep } from './rng'
import { LyricTypesetter, fontString } from './lyrics'
import { generatedCover } from './layers'
import { paintPoster, type LookArt, type LookEnv } from './looks'
import { paintDisc, paintRings } from './circles'
import { paintFilm } from './film'
import { paintArch } from './arch'
import { paintGallery } from './gallery'
import { paintCapsules } from './capsules'
import { paintCassette } from './cassette'

async function loadBitmap(url: string, fetcher: (url: string) => Promise<Response>): Promise<ImageBitmap> {
  const res = await fetcher(url)
  if (!res.ok) throw new Error(`asset ${url} failed: ${res.status}`)
  return createImageBitmap(await res.blob())
}

async function loadVideo(url: string, fetcher: (url: string) => Promise<Response>): Promise<{ video: HTMLVideoElement; objectUrl: string }> {
  const v = document.createElement('video')
  v.muted = true
  v.playsInline = true
  v.preload = 'auto'
  v.loop = true
  const res = await fetcher(url)
  if (!res.ok) throw new Error(`background video failed to load: ${res.status}`)
  const objectUrl = URL.createObjectURL(await res.blob())
  v.src = objectUrl
  try {
    await new Promise<void>((resolve, reject) => {
      v.onloadeddata = () => resolve()
      v.onerror = () => reject(new Error(`background video failed to load: ${url}`))
    })
  } catch (err) {
    v.removeAttribute('src')
    URL.revokeObjectURL(objectUrl)
    throw err
  }
  return { video: v, objectUrl }
}

function averageLuminance(art: LookArt): number {
  const probe = new OffscreenCanvas(1, 1)
  const g = probe.getContext('2d', { willReadFrequently: true })!
  g.drawImage(art.src, 0, 0, 1, 1)
  const [red, green, blue] = g.getImageData(0, 0, 1, 1).data
  return luminance(rgbToHex([red / 255, green / 255, blue / 255]))
}

const PAINTERS: Record<MvScene['archetype'], (env: LookEnv) => void> = {
  cover_lyrics: paintFilm,
  portrait: paintArch,
  kinetic: paintPoster,
  cinema: paintGallery,
  score: paintCapsules,
  vinyl: paintDisc,
  visualizer: paintRings,
  cassette: paintCassette,
}

export class MvRenderer {
  readonly canvas: HTMLCanvasElement | OffscreenCanvas
  readonly width: number
  readonly height: number
  private gl: GlPipeline
  private fg: OffscreenCanvas
  private ctx: OffscreenCanvasRenderingContext2D
  private ts: LyricTypesetter
  private clock: MusicClock | null = null
  private r: ResolvedScene | null = null
  private art: LookArt | null = null
  private cover: LookArt | null = null
  private video: HTMLVideoElement | null = null
  private videoObjectUrl: string | null = null
  private artLum = 0.2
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
    let videoObjectUrl: string | null = null
    if (assets.background) {
      try {
        if (assets.backgroundKind === 'video') {
          const loaded = await loadVideo(assets.background, fetcher)
          video = loaded.video
          videoObjectUrl = loaded.objectUrl
        } else {
          mediaImage = await loadBitmap(assets.background, fetcher)
        }
      } catch {
        mediaImage = null
        video = null
        videoObjectUrl = null
      }
    }
    const r = resolveScene(scene, tl, { hasCover: !!cover })
    const weights = [400, 500, 600, 700, 800, 900]
    const sample = `${tl.lines[0]?.text || '歌词'}${r.title}${r.artist}`
    await Promise.all(weights.map(w => document.fonts.load(fontString(w, 48, r.stack), sample)).map(p => p.catch(() => null)))
    if (token !== this.loadToken) {
      if (video) {
        video.pause()
        video.removeAttribute('src')
        video.load()
      }
      if (videoObjectUrl) URL.revokeObjectURL(videoObjectUrl)
      return
    }
    const coverArt: LookArt = cover
      ? { src: cover, w: cover.width, h: cover.height }
      : { src: generatedCover(1024, r.artPalette, scene.seed, r.title || ' ', r.artist, r.stack), w: 1024, h: 1024 }
    this.cover = coverArt
    this.art = video ? { src: video, w: video.videoWidth, h: video.videoHeight } : mediaImage ? { src: mediaImage, w: mediaImage.width, h: mediaImage.height } : coverArt
    this.artLum = video ? 0.2 : averageLuminance(this.art)
    if (this.video) {
      this.video.pause()
      this.video.removeAttribute('src')
      this.video.load()
    }
    if (this.videoObjectUrl) {
      URL.revokeObjectURL(this.videoObjectUrl)
    }
    this.video = video
    this.videoObjectUrl = videoObjectUrl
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
    // Ramp the attack so a beat swells in instead of popping on a single frame.
    const pulse = Math.pow(1 - beat.phase, 3) * smoothstep(0, 0.16, beat.phase) * 1.3 * (beat.down ? 1 : 0.5) * r.motion * smoothstep(0.35, 0.85, clock.sectionLevel(t))
    PAINTERS[r.scene.archetype]({ ctx, W: this.width, H: this.height, r, clock, ts: this.ts, t, art: this.art!, cover: this.cover!, pulse, artLum: this.artLum })
    const p = r.palette
    this.gl.draw(this.fg, { frame, grain: r.finish.grain, vignette: p.light ? r.finish.vignette * 0.4 : r.finish.vignette, lift: r.finish.lift, base: hexToRgb(p.base), light: p.light })
  }

  dispose() {
    this.loadToken += 1
    this.gl.dispose()
    if (this.video) {
      this.video.pause()
      this.video.removeAttribute('src')
      this.video.load()
      this.video = null
    }
    if (this.videoObjectUrl) {
      URL.revokeObjectURL(this.videoObjectUrl)
      this.videoObjectUrl = null
    }
  }
}
