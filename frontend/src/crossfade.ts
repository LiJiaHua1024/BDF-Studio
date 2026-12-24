import type { AudioClip, MidiClip, Track } from './types'

export interface CrossfadeInterval {
  startTicks: number
  endTicks: number
  role: 'outgoing' | 'incoming'
  otherClipId: string
  touchesClipEnd?: boolean
}

function orderedClips(track: Track) {
  return [...track.clips].filter(clip => !clip.disabled).sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
}

export function crossfadeIntervals(track: Track, clip: AudioClip): CrossfadeInterval[] {
  if (clip.disabled || !clip.duration_ticks || clip.duration_ticks <= 0) return []
  const ordered = orderedClips(track)
  const positions = new Map(ordered.map((item, index) => [item.id, index]))
  const clipStart = clip.start_ticks
  const clipEnd = clip.start_ticks + clip.duration_ticks
  const intervals: CrossfadeInterval[] = []
  for (const other of ordered) {
    if (other.id === clip.id || !other.duration_ticks || other.duration_ticks <= 0) continue
    const start = Math.max(clipStart, other.start_ticks)
    const end = Math.min(clipEnd, other.start_ticks + other.duration_ticks)
    if (end <= start) continue
    intervals.push({
      startTicks: start,
      endTicks: end,
      role: (positions.get(clip.id) || 0) < (positions.get(other.id) || 0) ? 'outgoing' : 'incoming',
      otherClipId: other.id,
      touchesClipEnd: end >= clipEnd,
    })
  }
  return intervals
}

export function crossfadeGainFromIntervals(intervals: CrossfadeInterval[], positionTicks: number): number {
  if (!intervals.length) return 1
  let gain = 1
  for (const interval of intervals) {
    if (interval.role === 'outgoing' && interval.touchesClipEnd && positionTicks > interval.endTicks) {
      return 0
    }
    if (positionTicks < interval.startTicks || positionTicks > interval.endTicks) continue
    const progress = Math.max(0, Math.min(1, (positionTicks - interval.startTicks) / Math.max(1e-9, interval.endTicks - interval.startTicks)))
    gain *= interval.role === 'outgoing' ? Math.cos(progress * Math.PI / 2) : Math.sin(progress * Math.PI / 2)
  }
  return gain
}

export function crossfadeGainAt(track: Track, clip: AudioClip, positionTicks: number): number {
  return crossfadeGainFromIntervals(crossfadeIntervals(track, clip), positionTicks)
}

function orderedMidiClips(track: Track) {
  return [...(track.midi_clips || [])].filter(clip => !clip.disabled).sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
}

export function midiCrossfadeIntervals(track: Track, clip: MidiClip): CrossfadeInterval[] {
  if (clip.disabled || clip.duration_ticks <= 0) return []
  const ordered = orderedMidiClips(track)
  const positions = new Map(ordered.map((item, index) => [item.id, index]))
  const clipStart = clip.start_ticks
  const clipEnd = clip.start_ticks + clip.duration_ticks
  const intervals: CrossfadeInterval[] = []
  for (const other of ordered) {
    if (other.id === clip.id) continue
    const start = Math.max(clipStart, other.start_ticks)
    const end = Math.min(clipEnd, other.start_ticks + other.duration_ticks)
    if (end <= start) continue
    intervals.push({
      startTicks: start,
      endTicks: end,
      role: (positions.get(clip.id) || 0) < (positions.get(other.id) || 0) ? 'outgoing' : 'incoming',
      otherClipId: other.id,
    })
  }
  return intervals
}

export function midiCrossfadeGainAt(track: Track, clip: MidiClip, positionTicks: number): number {
  let gain = 1
  for (const interval of midiCrossfadeIntervals(track, clip)) {
    if (positionTicks < interval.startTicks || positionTicks > interval.endTicks) continue
    const progress = Math.max(0, Math.min(1, (positionTicks - interval.startTicks) / Math.max(1e-9, interval.endTicks - interval.startTicks)))
    gain *= interval.role === 'outgoing' ? Math.cos(progress * Math.PI / 2) : Math.sin(progress * Math.PI / 2)
  }
  return gain
}
