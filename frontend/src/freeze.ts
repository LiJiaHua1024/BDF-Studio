import type { Project, Track } from './types'
import { canonicalJson, fnv1a64 } from './renderFingerprint'
import { normalizedTempoMap } from './tempo'

const LIVE_TRACK_KEYS = new Set([
  'name',
  'color',
  'mute',
  'solo',
  'volume',
  'pan',
  'output_target',
  'sends',
  'midi_input_device_id',
  'midi_input_device_name',
  'midi_input_channel',
  'midi_input_mode',
  'midi_monitor_enabled',
  'created_by_job_id',
  'render_path',
  'render_revision',
  'render_fingerprint',
  'frozen',
])

const RENDER_BOOKKEEPING_KEYS = new Set([
  'render_path',
  'render_revision',
  'render_fingerprint',
  'render_preroll_seconds',
  'created_by_job_id',
  'updated_by_job_id',
])

function stripRenderBookkeeping(value: any): any {
  if (Array.isArray(value)) return value.map(stripRenderBookkeeping)
  if (!value || typeof value !== 'object') return value
  const output: Record<string, any> = {}
  for (const [key, item] of Object.entries(value)) {
    if (!RENDER_BOOKKEEPING_KEYS.has(key)) output[key] = stripRenderBookkeeping(item)
  }
  return output
}

export function freezeSourcePayload(track: Track): Record<string, any> {
  const payload: Record<string, any> = JSON.parse(JSON.stringify(track))
  for (const key of LIVE_TRACK_KEYS) delete payload[key]
  if (payload.automation && typeof payload.automation === 'object') {
    payload.automation.volume = []
    payload.automation.pan = []
  }
  return stripRenderBookkeeping(payload)
}

const sourceHashCache = new WeakMap<object, string>()
const contextHashCache = new WeakMap<object, string>()

export function freezeSourceHash(track: Track): string {
  // React project state is treated immutably, while arrangement redraws query
  // freshness every animation frame. Cache by object identity so frozen-score
  // locking does not re-serialize large vocal scores for every frame.
  const cached = sourceHashCache.get(track)
  if (cached) return cached
  const hash = fnv1a64(canonicalJson(freezeSourcePayload(track)))
  sourceHashCache.set(track, hash)
  return hash
}

export function freezeContextPayload(project: Project): Record<string, any> {
  return {
    bpm: project.bpm,
    ppq: project.ppq,
    room_size: project.room_size,
    tempo_map: normalizedTempoMap(project).map(point => ({
      ticks: Math.trunc(point.ticks),
      bpm: point.bpm,
      curve: point.curve || 'step',
      curve_mid_bpm: point.curve_mid_bpm ?? null,
    })),
  }
}

export function freezeContextHash(project: Project): string {
  const cached = contextHashCache.get(project)
  if (cached) return cached
  const hash = fnv1a64(canonicalJson(freezeContextPayload(project)))
  contextHashCache.set(project, hash)
  return hash
}

export function frozenAudioClip(track: Track) {
  const state = track.frozen
  if (!state) return null
  return (track.clips || []).find(clip => clip.id === state.audio_clip_id) || null
}

export function frozenTrackIsFresh(project: Project, track: Track): boolean {
  const state = track.frozen
  if (!state) return false
  if (state.context_hash !== freezeContextHash(project)) return false
  if (freezeSourceHash(track) !== state.source_hash) return false
  const clip = frozenAudioClip(track)
  return Boolean(clip && !clip.disabled && clip.path === state.audio_path && Math.trunc(clip.start_ticks) === 0)
}

export function frozenTrackLockViolation(before: Project, after: Project): Track | null {
  for (const nextTrack of after.tracks || []) {
    const state = nextTrack.frozen
    if (!state) continue
    const previousTrack = before.tracks.find(track => track.id === nextTrack.id)
    if (!previousTrack?.frozen) continue
    // A valid frozen baseline already stores exactly this locked-payload hash;
    // using it avoids reserializing the unchanged score twice for every edit.
    if (previousTrack.frozen.source_hash !== freezeSourceHash(nextTrack)) return nextTrack
  }
  return null
}
