// Time-indexed lookups over the music timeline. Every function is pure in `t`
// so preview and export render identical frames.

import type { MvLine, MvSection, MvTimeline } from './types'
import { clamp, smoothstep } from './rng'

function bisect(sorted: number[], t: number): number {
  // index of the last element <= t, or -1
  let lo = 0
  let hi = sorted.length - 1
  let ans = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (sorted[mid] <= t) {
      ans = mid
      lo = mid + 1
    } else hi = mid - 1
  }
  return ans
}

export class MusicClock {
  readonly tl: MvTimeline
  readonly leadLines: MvLine[]
  readonly harmonyLines: MvLine[]
  private leadStarts: number[]
  private spectrum: Uint8Array | null = null
  readonly pitchRange: [number, number]

  constructor(tl: MvTimeline) {
    this.tl = tl
    this.leadLines = tl.lines.filter(l => l.role === 'lead')
    this.harmonyLines = tl.lines.filter(l => l.role !== 'lead')
    this.leadStarts = this.leadLines.map(l => l.start)
    if (tl.spectrum?.data) {
      const bin = atob(tl.spectrum.data)
      const arr = new Uint8Array(bin.length)
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i)
      this.spectrum = arr
    }
    const pitches = this.leadLines.flatMap(l => l.words.map(w => w.pitch))
    this.pitchRange = pitches.length ? [Math.min(...pitches), Math.max(...pitches)] : [57, 72]
  }

  private series(name: 'rms' | 'low' | 'mid' | 'high' | 'onset', t: number): number {
    const e = this.tl.energy
    if (!e) return name === 'rms' ? 0.55 : 0.4
    const arr = e[name]
    if (!arr?.length) return 0
    const x = clamp(t * e.rate, 0, arr.length - 1)
    const i = Math.floor(x)
    const f = x - i
    return arr[i] * (1 - f) + (arr[Math.min(arr.length - 1, i + 1)] ?? 0) * f
  }

  rms(t: number) { return this.series('rms', t) }
  low(t: number) { return this.series('low', t) }
  high(t: number) { return this.series('high', t) }
  onset(t: number) { return this.series('onset', t) }

  /** Slow-moving loudness (about 1.5 s window) for background breathing. */
  level(t: number): number {
    let s = 0
    for (let k = -6; k <= 6; k++) s += this.series('rms', t + k * 0.125)
    return s / 13
  }

  /** Spectrum band value in [0,1], linearly interpolated in time. */
  band(t: number, index: number): number {
    const sp = this.tl.spectrum
    if (!sp || !this.spectrum) return 0
    const frames = Math.floor(this.spectrum.length / sp.bands)
    const x = clamp(t * sp.rate, 0, frames - 1)
    const i = Math.floor(x)
    const f = x - i
    const a = this.spectrum[i * sp.bands + index] / 255
    const b = this.spectrum[Math.min(frames - 1, i + 1) * sp.bands + index] / 255
    return a + (b - a) * f
  }

  get bandCount(): number {
    return this.tl.spectrum?.bands ?? 0
  }

  /** Beat phase in [0,1) and whether the current beat is a downbeat. */
  beat(t: number): { phase: number; index: number; down: boolean; length: number } {
    const beats = this.tl.beats
    const i = bisect(beats, t)
    if (i < 0 || i >= beats.length - 1) {
      const len = 60 / Math.max(30, this.tl.bpm || 120)
      return { phase: ((t % len) + len) % len / len, index: i, down: false, length: len }
    }
    const len = beats[i + 1] - beats[i]
    const down = bisect(this.tl.bars, beats[i] + 1e-4) >= 0 && Math.abs(this.tl.bars[bisect(this.tl.bars, beats[i] + 1e-4)] - beats[i]) < 1e-3
    return { phase: (t - beats[i]) / len, index: i, down, length: len }
  }

  barIndex(t: number): number {
    return bisect(this.tl.bars, t)
  }

  section(t: number): MvSection | null {
    const s = this.tl.sections
    for (let i = s.length - 1; i >= 0; i--) if (s[i].start <= t) return s[i]
    return s[0] ?? null
  }

  /** Section loudness tier smoothed across boundaries (0 quiet .. 1 loud). */
  sectionLevel(t: number): number {
    const s = this.tl.sections
    if (!s.length) return 0.5
    let idx = 0
    for (let i = 0; i < s.length; i++) if (s[i].start <= t) idx = i
    const cur = s[idx]
    const prev = s[idx - 1]
    const k = prev ? smoothstep(0, 1.2, t - cur.start) : 1
    return prev ? prev.level + (cur.level - prev.level) * k : cur.level
  }

  /** Index of the lead line currently active (or most recently finished), -1 before the first. */
  lineIndex(t: number, lead = 0): number {
    return bisect(this.leadStarts, t + lead)
  }

  chordRoot(t: number): number | null {
    const c = this.tl.chords
    for (let i = c.length - 1; i >= 0; i--) if (c[i].start <= t) return t < c[i].end ? c[i].root : null
    return null
  }

  /** Progress of a word in [0,1]. */
  static wordProgress(t: number, start: number, end: number): number {
    if (t <= start) return 0
    if (t >= end) return 1
    return (t - start) / Math.max(0.02, end - start)
  }
}
