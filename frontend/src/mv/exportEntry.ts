// Headless export page: renders frames with the shared MV renderer, encodes them
// with WebCodecs, and streams the bitstream back to the local job server.

import { MvRenderer } from './renderer'
import type { MvAssetUrls, MvScene, MvTimeline } from './types'

interface JobSpec {
  mode: 'video' | 'stills'
  scene: MvScene
  timeline: MvTimeline
  assets: MvAssetUrls
  width: number
  height: number
  fps: number
  start: number
  duration: number
  times?: number[]
  bitrate: number
}

const job = new URLSearchParams(location.search).get('job') || ''
const base = `/job/${encodeURIComponent(job)}`

async function post(path: string, body: BodyInit, type = 'application/octet-stream') {
  const res = await fetch(`${base}/${path}`, { method: 'POST', body, headers: { 'Content-Type': type } })
  if (!res.ok) throw new Error(`POST ${path} failed: ${res.status}`)
}

function report(error: unknown) {
  const message = error instanceof Error ? `${error.message}\n${error.stack ?? ''}` : String(error)
  void fetch(`${base}/error`, { method: 'POST', body: message, headers: { 'Content-Type': 'text/plain' } })
}

window.addEventListener('error', e => report(e.error ?? e.message))
window.addEventListener('unhandledrejection', e => report(e.reason))

function avcCodec(width: number, height: number, fps: number): string {
  const mbps = (Math.ceil(width / 16) * Math.ceil(height / 16)) * fps
  if (mbps <= 245760) return 'avc1.640028' // level 4.0: 1080p30
  if (mbps <= 522240) return 'avc1.64002a' // level 4.2: 1080p60
  if (mbps <= 983040) return 'avc1.640033' // level 5.1: 1440p60 / 2160p30
  return 'avc1.640034' // level 5.2
}

async function pickEncoderConfig(spec: JobSpec): Promise<VideoEncoderConfig> {
  const codec = avcCodec(spec.width, spec.height, spec.fps)
  for (const hardwareAcceleration of ['prefer-hardware', 'no-preference', 'prefer-software'] as const) {
    const config: VideoEncoderConfig = {
      codec,
      width: spec.width,
      height: spec.height,
      bitrate: spec.bitrate,
      framerate: spec.fps,
      hardwareAcceleration,
      latencyMode: 'quality',
      avc: { format: 'annexb' },
    }
    const support = await VideoEncoder.isConfigSupported(config)
    if (support.supported) return config
  }
  throw new Error(`H.264 encoding is not supported for ${spec.width}x${spec.height}@${spec.fps}`)
}

async function run() {
  const spec: JobSpec = await (await fetch(`${base}/spec`)).json()
  const canvas = document.createElement('canvas')
  document.body.appendChild(canvas)
  const renderer = new MvRenderer(canvas, spec.width, spec.height)
  const resolveAsset = (u?: string | null) => (u && !/^(\/|https?:|blob:|data:)/.test(u) ? `${base}/${u}` : u)
  await renderer.load(spec.scene, spec.timeline, { ...spec.assets, cover: resolveAsset(spec.assets?.cover), background: resolveAsset(spec.assets?.background) })

  if (spec.mode === 'stills') {
    const times = spec.times ?? [spec.start]
    for (let i = 0; i < times.length; i++) {
      await renderer.prepare(times[i])
      renderer.render(times[i])
      const blob: Blob = await new Promise((resolve, reject) => canvas.toBlob(b => (b ? resolve(b) : reject(new Error('toBlob failed'))), 'image/png'))
      await post(`still/${i}`, blob, 'image/png')
    }
    await post('done', JSON.stringify({ frames: times.length }), 'application/json')
    return
  }

  const config = await pickEncoderConfig(spec)
  const pending: Uint8Array[] = []
  let pendingBytes = 0
  let seq = 0
  let encodeError: unknown = null
  const flushChunks = async () => {
    if (!pending.length) return
    const all = new Uint8Array(pendingBytes)
    let off = 0
    for (const c of pending) {
      all.set(c, off)
      off += c.length
    }
    pending.length = 0
    pendingBytes = 0
    await post(`chunk/${seq++}`, all)
  }
  const encoder = new VideoEncoder({
    output: chunk => {
      const buf = new Uint8Array(chunk.byteLength)
      chunk.copyTo(buf)
      pending.push(buf)
      pendingBytes += buf.length
    },
    error: e => {
      encodeError = e
    },
  })
  encoder.configure(config)
  const total = Math.max(1, Math.round(spec.duration * spec.fps))
  const started = performance.now()
  const gop = Math.round(spec.fps * 2)
  for (let i = 0; i < total; i++) {
    if (encodeError) throw encodeError
    const t = spec.start + i / spec.fps
    await renderer.prepare(t)
    renderer.render(t, i)
    const frame = new VideoFrame(canvas, { timestamp: Math.round((i * 1e6) / spec.fps), duration: Math.round(1e6 / spec.fps) })
    encoder.encode(frame, { keyFrame: i % gop === 0 })
    frame.close()
    while (encoder.encodeQueueSize > 6) await new Promise(r => setTimeout(r, 1))
    if (pendingBytes > 4 * 1024 * 1024) await flushChunks()
    if (i % 30 === 0) void fetch(`${base}/progress`, { method: 'POST', body: JSON.stringify({ frame: i, total }), headers: { 'Content-Type': 'application/json' } })
  }
  await encoder.flush()
  encoder.close()
  if (encodeError) throw encodeError
  await flushChunks()
  await post('done', JSON.stringify({ frames: total, chunks: seq, ms: performance.now() - started, codec: config.codec, hardware: config.hardwareAcceleration }), 'application/json')
}

run().catch(report)
