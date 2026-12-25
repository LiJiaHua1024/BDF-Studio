import type { EnvelopePoint, Track, VocalAutomation } from './types'

export function emptyVocalAutomation(): VocalAutomation {
  return { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], gender: [], volume: [], pan: [] }
}

export const CLIP_VOCAL_CONTROL_LANES = ["pitch_cents", "dynamic", "air", "falsetto", "tension", "energy", "gender"] as const

export function vocalAutomationTarget(track: Track, clipId?: string): VocalAutomation {
  const clip = clipId ? (track.vocal_clips || []).find(item => item.id === clipId) : undefined
  if (!clip) return track.automation
  if (!clip.automation) clip.automation = emptyVocalAutomation()
  return clip.automation
}

export function vocalAutomationTargetForLane(track: Track, clipId: string | undefined, lane: keyof VocalAutomation): VocalAutomation {
  if (lane === 'volume' || lane === 'pan') return track.automation
  return vocalAutomationTarget(track, clipId)
}

export function vocalClipAutomationBounds(track: Track, clipId: string | undefined, lane: keyof VocalAutomation): { start: number; end: number } | null {
  if (lane === 'volume' || lane === 'pan' || !clipId) return null
  const clip = (track.vocal_clips || []).find(item => item.id === clipId)
  if (!clip) return null
  const start = Number(clip.start_ticks)
  const end = start + Number(clip.duration_ticks)
  return { start, end }
}

function clipContainsAutomationTick(cStart: number, cEnd: number, tick: number, allClipStarts: ReadonlySet<number>): boolean {
  if (tick < cStart) return false
  if (tick < cEnd) return true
  return tick === cEnd && !allClipStarts.has(cEnd)
}

export function vocalAutomationPointsForLane(track: Track, clipId: string | undefined, lane: keyof VocalAutomation): EnvelopePoint[] {
  if (lane === 'volume' || lane === 'pan') return ((track.automation as any)?.[lane] || []) as EnvelopePoint[]
  const allClipStarts = new Set((track.vocal_clips || []).map(item => Number(item.start_ticks)))
  const clip = clipId ? (track.vocal_clips || []).find(item => item.id === clipId) : undefined
  if (clip) {
    const cStart = Number(clip.start_ticks)
    const cEnd = cStart + Number(clip.duration_ticks)
    const byTick = new Map<number, EnvelopePoint>()
    for (const pt of ((track.automation as any)?.[lane] || []) as EnvelopePoint[]) {
      if (clipContainsAutomationTick(cStart, cEnd, pt.ticks, allClipStarts)) byTick.set(pt.ticks, pt)
    }
    for (const pt of ((clip.automation as any)?.[lane] || []) as EnvelopePoint[]) {
      if (clipContainsAutomationTick(cStart, cEnd, pt.ticks, allClipStarts)) byTick.set(pt.ticks, pt)
    }
    return Array.from(byTick.values()).sort((a, b) => a.ticks - b.ticks)
  }
  if (track.type === 'vocal') {
    const byTick = new Map<number, EnvelopePoint>()
    for (const pt of ((track.automation as any)?.[lane] || []) as EnvelopePoint[]) byTick.set(pt.ticks, pt)
    const sortedClips = [...(track.vocal_clips || [])].sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
    for (const vc of sortedClips) {
      if (vc.disabled) continue
      const cStart = Number(vc.start_ticks)
      const cEnd = cStart + Number(vc.duration_ticks)
      for (const pt of ((vc.automation as any)?.[lane] || []) as EnvelopePoint[]) {
        if (clipContainsAutomationTick(cStart, cEnd, pt.ticks, allClipStarts)) byTick.set(pt.ticks, pt)
      }
    }
    return Array.from(byTick.values()).sort((a, b) => a.ticks - b.ticks)
  }
  return ((track.automation as any)?.[lane] || []) as EnvelopePoint[]
}

export function writeVocalAutomationLanePoints(track: Track, clipId: string | undefined, lane: keyof VocalAutomation, points: EnvelopePoint[]): void {
  if (clipId && lane !== 'volume' && lane !== 'pan' && !(track.vocal_clips || []).some(item => item.id === clipId)) {
    return
  }
  const allClipStarts = new Set((track.vocal_clips || []).map(item => Number(item.start_ticks)))
  const bounds = vocalClipAutomationBounds(track, clipId, lane)
  const boundedPoints = bounds
    ? points.filter(pt => clipContainsAutomationTick(bounds.start, bounds.end, pt.ticks, allClipStarts))
    : points
  ;(vocalAutomationTargetForLane(track, clipId, lane) as any)[lane] = boundedPoints
  if (lane === 'volume' || lane === 'pan') return
  const clip = clipId ? (track.vocal_clips || []).find(item => item.id === clipId) : undefined
  if (clip && bounds) {
    const cStart = bounds.start
    const cEnd = bounds.end
    const trackLane = (track.automation as any)?.[lane] as EnvelopePoint[] | undefined
    if (Array.isArray(trackLane) && trackLane.length > 0) {
      ;(track.automation as any)[lane] = trackLane.filter(pt => !clipContainsAutomationTick(cStart, cEnd, pt.ticks, allClipStarts))
    }
    return
  }
  if (track.type === 'vocal') {
    for (const vc of track.vocal_clips || []) {
      if (vc.disabled || !vc.automation) continue
      ;(vc.automation as any)[lane] = []
    }
  }
}
