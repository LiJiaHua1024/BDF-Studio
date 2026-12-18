/** Synchronized A/B comparison playback for Music Enhancer versions.
 *
 * Both the immutable source-selection mixture (A) and the enhanced output (B)
 * are already post-master full mixtures, so they play straight to the output at
 * unity gain — applying the master chain again would double-process mastering
 * that is already baked in. Both buffers are scheduled from the same audio-clock
 * start and loop over their shared length, so the two sides remain
 * sample-synchronized indefinitely; the A/B toggle only crossfades a short
 * clickless gain ramp and therefore always compares the same musical position.
 */

import { authedFetch } from './api'

export type ABSide = 'A' | 'B'

interface ScheduledSources {
  sourceA: AudioBufferSourceNode
  sourceB: AudioBufferSourceNode
  gainA: GainNode
  gainB: GainNode
  startedAt: number
  offsetSeconds: number
}

const CROSSFADE_SECONDS = 0.02

export class EnhancerABPlayer {
  private context: AudioContext | null = null
  private bufferA: AudioBuffer | null = null
  private bufferB: AudioBuffer | null = null
  private scheduled: ScheduledSources | null = null
  private playing = false
  private side: ABSide = 'B'
  private pausedOffset = 0

  readonly loopDuration: number

  private constructor(loopDuration: number) {
    this.loopDuration = loopDuration
  }

  static async load(context: AudioContext, urlA: string, urlB: string): Promise<EnhancerABPlayer> {
    const [responseA, responseB] = await Promise.all([authedFetch(urlA), authedFetch(urlB)])
    if (!responseA.ok) throw new Error(`source mixture audio unavailable (${responseA.status})`)
    if (!responseB.ok) throw new Error(`enhanced audio unavailable (${responseB.status})`)
    const [rawA, rawB] = await Promise.all([responseA.arrayBuffer(), responseB.arrayBuffer()])
    const [bufferA, bufferB] = await Promise.all([context.decodeAudioData(rawA.slice(0)), context.decodeAudioData(rawB.slice(0))])
    const loopDuration = Math.min(bufferA.duration, bufferB.duration)
    if (!Number.isFinite(loopDuration) || loopDuration <= 0) throw new Error('enhancement audio has no measurable duration')
    const player = new EnhancerABPlayer(loopDuration)
    player.context = context
    player.bufferA = bufferA
    player.bufferB = bufferB
    return player
  }

  private schedule(offsetSeconds: number): void {
    const context = this.context
    const bufferA = this.bufferA
    const bufferB = this.bufferB
    if (!context || !bufferA || !bufferB) return
    this.teardownSources()
    const gainA = context.createGain()
    const gainB = context.createGain()
    gainA.gain.value = this.side === 'A' ? 1 : 0
    gainB.gain.value = this.side === 'B' ? 1 : 0
    gainA.connect(context.destination)
    gainB.connect(context.destination)
    const sourceA = context.createBufferSource()
    sourceA.buffer = bufferA
    sourceA.loop = true
    sourceA.loopStart = 0
    sourceA.loopEnd = this.loopDuration
    sourceA.connect(gainA)
    const sourceB = context.createBufferSource()
    sourceB.buffer = bufferB
    sourceB.loop = true
    sourceB.loopStart = 0
    sourceB.loopEnd = this.loopDuration
    sourceB.connect(gainB)
    const startAt = context.currentTime + 0.03
    const offset = offsetSeconds % this.loopDuration
    sourceA.start(startAt, offset)
    sourceB.start(startAt, offset)
    this.scheduled = { sourceA, sourceB, gainA, gainB, startedAt: startAt, offsetSeconds: offset }
  }

  private teardownSources(): void {
    const scheduled = this.scheduled
    if (!scheduled) return
    for (const source of [scheduled.sourceA, scheduled.sourceB]) {
      try { source.stop() } catch { /* already stopped */ }
      source.disconnect()
    }
    scheduled.gainA.disconnect()
    scheduled.gainB.disconnect()
    this.scheduled = null
  }

  get isPlaying(): boolean {
    return this.playing
  }

  get activeSide(): ABSide {
    return this.side
  }

  positionSeconds(): number {
    const context = this.context
    if (!context) return 0
    if (!this.playing || !this.scheduled) return this.pausedOffset % this.loopDuration
    const elapsed = context.currentTime - this.scheduled.startedAt
    if (elapsed < 0) return this.scheduled.offsetSeconds % this.loopDuration
    return (this.scheduled.offsetSeconds + elapsed) % this.loopDuration
  }

  play(offsetSeconds?: number): void {
    if (!this.context) return
    if (this.context.state === 'suspended') void this.context.resume()
    const offset = typeof offsetSeconds === 'number' ? offsetSeconds : this.pausedOffset
    this.schedule(offset)
    this.playing = true
  }

  pause(): void {
    if (!this.playing) return
    this.pausedOffset = this.positionSeconds()
    this.teardownSources()
    this.playing = false
  }

  stop(): void {
    this.teardownSources()
    this.playing = false
    this.pausedOffset = 0
  }

  seek(seconds: number): void {
    const clamped = Math.max(0, Math.min(this.loopDuration - 1e-3, seconds))
    this.pausedOffset = clamped
    if (this.playing) {
      this.schedule(clamped)
    }
  }

  setSide(side: ABSide): void {
    if (side === this.side) return
    this.side = side
    const context = this.context
    const scheduled = this.scheduled
    if (!context || !scheduled) return
    // Clickless equal-power-ish crossfade; both sources keep running so the
    // musical position never moves during a switch.
    const now = context.currentTime
    const targetA = side === 'A' ? 1 : 0
    const targetB = side === 'B' ? 1 : 0
    const interruptGain = (param: AudioParam) => {
      const currentValue = param.value
      const hold = (param as AudioParam & { cancelAndHoldAtTime?: (atTime: number) => void }).cancelAndHoldAtTime
      if (typeof hold === 'function') {
        hold.call(param, now)
        return
      }
      param.cancelScheduledValues(now)
      param.setValueAtTime(currentValue, now)
    }
    interruptGain(scheduled.gainA.gain)
    interruptGain(scheduled.gainB.gain)
    scheduled.gainA.gain.linearRampToValueAtTime(targetA, now + CROSSFADE_SECONDS)
    scheduled.gainB.gain.linearRampToValueAtTime(targetB, now + CROSSFADE_SECONDS)
  }

  dispose(): void {
    this.stop()
    this.bufferA = null
    this.bufferB = null
    this.context = null
  }
}
