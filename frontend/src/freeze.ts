import type { Project, Track } from './types'
import { canonicalJson, fnv1a64 } from './renderFingerprint'
import { normalizedSignatureMap, normalizedTempoMap } from './tempo'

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
    if (item === undefined) continue
    if (!RENDER_BOOKKEEPING_KEYS.has(key)) output[key] = stripRenderBookkeeping(item)
  }
  return output
}

export function freezeSourcePayload(track: Track): Record<string, any> {
  const payload: Record<string, any> = {}
  for (const [key, value] of Object.entries(track as Record<string, any>)) {
    if (value === undefined || LIVE_TRACK_KEYS.has(key) || RENDER_BOOKKEEPING_KEYS.has(key)) continue
    if (key === 'automation' && value && typeof value === 'object') {
      const strippedAuto = stripRenderBookkeeping(value)
      strippedAuto.volume = []
      strippedAuto.pan = []
      payload[key] = strippedAuto
    } else {
      payload[key] = stripRenderBookkeeping(value)
    }
  }
  return payload
}

const sourceHashCache = new WeakMap<object, string>()
const contextHashCache = new WeakMap<object, string>()

/**
 * Clone a project for an immutable state update while preserving frozen track
 * WeakMap cache identities for untouched or live-mixer-only frozen tracks (fe-arrange-03).
 */
export function cloneProjectForUpdate(
  current: Project,
  mutator: (draft: Project) => void,
): Project {
  const frozenOrigins = new Map<string, Track>()
  for (const track of current.tracks || []) {
    if (track.frozen) frozenOrigins.set(track.id, track)
  }
  if (!frozenOrigins.size) {
    const draft = JSON.parse(JSON.stringify(current)) as Project
    mutator(draft)
    return draft
  }

  // Deep-clone non-frozen project fields, and install copy-on-write proxies for frozen tracks.
  const shallowDraft = JSON.parse(JSON.stringify({ ...current, tracks: [] })) as Project
  const trackMeta = new Map<string, {
    origin: Track
    cloned: Track | null
    liveOnlyOverlay: Record<string, any> | null
    sourceTouched: boolean
  }>()

  const proxyTracks: Track[] = (current.tracks || []).map(orig => {
    if (!orig.frozen) return JSON.parse(JSON.stringify(orig)) as Track
    const meta = {
      origin: orig,
      cloned: null as Track | null,
      liveOnlyOverlay: null as Record<string, any> | null,
      sourceTouched: false,
    }
    trackMeta.set(orig.id, meta)
    const ensureCloned = () => {
      if (!meta.cloned) {
        meta.cloned = JSON.parse(JSON.stringify(orig)) as Track
        if (meta.liveOnlyOverlay) {
          Object.assign(meta.cloned, meta.liveOnlyOverlay)
          meta.liveOnlyOverlay = null
        }
        meta.sourceTouched = true
      }
      return meta.cloned
    }
    return new Proxy(orig, {
      get(target, prop, receiver) {
        if (meta.cloned) return Reflect.get(meta.cloned, prop, meta.cloned)
        if (typeof prop === 'string' && meta.liveOnlyOverlay && prop in meta.liveOnlyOverlay) {
          return meta.liveOnlyOverlay[prop]
        }
        const value = Reflect.get(target, prop, receiver)
        // If caller reads a nested mutable object/array (notes/clips/effects/automation)
        // on a non-live key, clone lazily so mutations cannot corrupt `current`.
        if (
          typeof prop === 'string'
          && !LIVE_TRACK_KEYS.has(prop)
          && value !== null
          && typeof value === 'object'
        ) {
          return Reflect.get(ensureCloned(), prop)
        }
        return value
      },
      set(_target, prop, value) {
        if (meta.cloned) {
          return Reflect.set(meta.cloned, prop, value, meta.cloned)
        }
        if (typeof prop === 'string' && LIVE_TRACK_KEYS.has(prop)) {
          if (!meta.liveOnlyOverlay) meta.liveOnlyOverlay = {}
          meta.liveOnlyOverlay[prop] = value
          return true
        }
        const cloned = ensureCloned()
        return Reflect.set(cloned, prop, value, cloned)
      },
      deleteProperty(_target, prop) {
        const cloned = ensureCloned()
        return Reflect.deleteProperty(cloned, prop)
      },
      ownKeys(target) {
        return Reflect.ownKeys(meta.cloned || target)
      },
      getOwnPropertyDescriptor(target, prop) {
        return Reflect.getOwnPropertyDescriptor(meta.cloned || target, prop)
      },
    })
  })
  shallowDraft.tracks = proxyTracks
  mutator(shallowDraft)

  // Unwrap proxies back to plain Track objects and propagate cached source hashes when untouched.
  shallowDraft.tracks = (shallowDraft.tracks || []).map(track => {
    const meta = trackMeta.get(track.id)
    if (!meta) return track
    if (meta.cloned) return meta.cloned
    if (!meta.liveOnlyOverlay) {
      // Completely untouched frozen track: reuse exact original reference (O(1) WeakMap hit!).
      return meta.origin
    }
    // Only LIVE_TRACK_KEYS (e.g. volume/pan/mute/solo) changed: shallow-merge and carry over cached hash!
    const merged = { ...meta.origin, ...meta.liveOnlyOverlay } as Track
    const originHash = sourceHashCache.get(meta.origin)
    if (originHash) sourceHashCache.set(merged, originHash)
    return merged
  })

  // If tempo/signature/bpm/ppq/room_size did not change, carry over the contextHashCache entry too.
  const prevCtxHash = contextHashCache.get(current)
  if (
    prevCtxHash
    && shallowDraft.bpm === current.bpm
    && shallowDraft.ppq === current.ppq
    && shallowDraft.room_size === current.room_size
    && JSON.stringify(shallowDraft.tempo_map || []) === JSON.stringify(current.tempo_map || [])
    && JSON.stringify(shallowDraft.time_signature || null) === JSON.stringify(current.time_signature || null)
    && JSON.stringify(shallowDraft.signature_map || []) === JSON.stringify(current.signature_map || [])
  ) {
    contextHashCache.set(shallowDraft, prevCtxHash)
  }
  return shallowDraft
}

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
  const payload: Record<string, any> = {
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
  if (project.time_signature !== undefined || project.signature_map !== undefined) {
    payload.signature_map = normalizedSignatureMap(project).map(point => ({
      bar: Math.trunc(point.bar),
      numerator: Math.trunc(point.numerator),
      denominator: Math.trunc(point.denominator),
    }))
  }
  return payload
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
