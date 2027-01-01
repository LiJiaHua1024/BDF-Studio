import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const entry = read('../src/mv/exportEntry.ts')
const exporter = read('../../bdf_studio/exporters/mv_video.py')

test('avcCodec returns H.264 profile candidates in priority order', () => {
  assert.match(entry, /function avcCodec\(width: number, height: number, fps: number\): string\[\]/)
  const candidates = ['avc1.6400${level}', 'avc1.4d40${level}', 'avc1.42e0${level}', 'avc1.4200${level}']
  const positions = candidates.map(codec => entry.indexOf(codec))
  for (const [index, position] of positions.entries()) assert.ok(position >= 0, candidates[index])
  assert.deepEqual([...positions].sort((a, b) => a - b), positions)
  for (const level of ["'28'", "'2a'", "'33'", "'34'"]) assert.ok(entry.includes(level), level)
})

test('pickEncoderConfig probes profiles, tolerates missing WebCodecs and honors forceFrameFallback', () => {
  assert.match(entry, /async function pickEncoderConfig\(spec: JobSpec\): Promise<VideoEncoderConfig \| null>/)
  assert.match(entry, /if \(spec\.forceFrameFallback === true\) return null/)
  assert.match(entry, /if \(typeof VideoEncoder === 'undefined'\) return null/)
  assert.match(entry, /VideoEncoder\.isConfigSupported\(config\)/)
  for (const mode of ["'prefer-hardware'", "'no-preference'", "'prefer-software'"]) assert.ok(entry.includes(mode), mode)
  assert.ok(entry.includes("avc: { format: 'annexb' }"))
  assert.ok(entry.includes('await post(`chunk/${seq++}`, all)'))
})

test('Tier 2 streams PNG frames to the job server and reports png_frames', () => {
  assert.match(entry, /if \(!config\) \{/)
  assert.ok(entry.includes("await post(`frame/${i}`, blob, 'image/png')"))
  assert.ok(entry.includes('i % 15 === 0'))
  assert.ok(entry.includes("encoding: 'png_frames'"))
  assert.match(entry, /await post\('done', JSON\.stringify\(\{ frames: total, encoding: 'png_frames', ms: performance\.now\(\) - started \}\)/)
  assert.ok(entry.includes("await post(`still/${i}`, blob, 'image/png')"), 'stills path preserved')
})

test('python exporter accepts frame uploads and muxes both tiers to H.264 + AAC', () => {
  assert.ok(exporter.includes('frames: dict[int, Path] = field(default_factory=dict)'))
  assert.ok(exporter.includes('elif rest.startswith("frame/"):'))
  assert.ok(exporter.includes('out = job.workdir / f"frame_{index:06d}.png"'))
  assert.ok(exporter.includes('"frame_*.png"'))
  assert.ok(exporter.includes('BDF_STUDIO_MV_FORCE_FRAME_FALLBACK'))
  assert.ok(exporter.includes('"forceFrameFallback": _force_frame_fallback_from_env()'))
  assert.ok(exporter.includes('if job.chunks:') && exporter.includes('elif job.frames:'))
  assert.ok(exporter.includes('"-c:v", "copy"'), 'Tier 1 stream-copy path preserved')
  assert.ok(exporter.includes('"-framerate", str(scene.fps), "-i", str(work / "frame_%06d.png")'))
  assert.ok(exporter.includes('"-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "18"'))
  assert.ok(exporter.includes('raise MvRenderError("MV renderer produced no video data")'))
})
