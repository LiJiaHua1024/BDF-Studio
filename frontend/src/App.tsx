import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'
import { AlertTriangle, Check, Copy, Cpu, Maximize2, Minimize2, X } from 'lucide-react'
import { copyTextToClipboard, isCopyableContextMenuTarget } from './clipboard'
import { api, authedFetch, importAudio, importMidi, importMusicXML, importSvp, importUfdata, importUstx, renderFileUrl } from './api'
import { subscribeServerEvent, subscribeServerEvents, subscribeServerReconnect } from './eventStream'
import { extractSystemUpdateState, parseSystemUpdateEventData, readUseChinaMirrorPref } from './updateEvents'
import { safeStorageGet, safeStorageGetAllowedNumber, safeStorageGetEnum, safeStorageGetFiniteNumber, safeStorageGetInt, safeStorageSet } from './safeStorage'
import ArrangementView from './components/ArrangementView'
import AddLayerPanel from './components/AddLayerPanel'
import FlashScorePanel from './components/FlashScorePanel'
import MusicEnhancerPanel from './components/MusicEnhancerPanel'
import AutomationLane from './components/AutomationLane'
import PianoRoll from './components/PianoRoll'
import GeneralMidiEditor from './components/GeneralMidiEditor'
import ClipTitleInlineEditor from './components/ClipTitleInlineEditor'
import RenderPanel from './components/RenderPanel'
import StudioDock, { type StudioDrawerTab } from './components/StudioDock'
import TrackList from './components/TrackList'
import MixerPanel from './components/MixerPanel'
import TempoLane from './components/TempoLane'
import SignatureLane from './components/SignatureLane'
import ChordLane from './components/ChordLane'
import VideoLane from './components/VideoLane'
import VideoMonitor from './components/VideoMonitor'
import { consumeDismissalPointerEvent, shouldConsumeDismissalTarget } from './hooks/useDismissibleLayer'
import TransportBar from './components/TransportBar'
import { BdfStudioMark } from './components/DesktopWindowChrome'
import FirstRunWelcomeCard from './components/FirstRunWelcomeCard'
import ShortcutHelp from './components/ShortcutHelp'
import UpdateModal from './components/UpdateModal'
import { DawModal, DawSelect, dawConfirm } from './components/daw'
import { crossfadeGainAt, crossfadeIntervals, midiCrossfadeGainAt } from './crossfade'
import { canonicalJson, hasFreshIndependentVocalGenerationMix, hasFreshIndependentVocalRender, vocalClipRenderInputHash, vocalRenderInputHash, vocalRenderIsStale, vocalRenderPathUsableForPlayback } from './renderFingerprint'
import { barForTick, barTicks, beatUnitTicks, secondsBetweenTicks, secondsToTicks, secondsToTicksFrom, signatureAtTick, tickDurationSeconds, ticksForBar, ticksToSeconds } from './tempo'
import { normalizeStoredScaleRoot, projectKeySignature, rootNamesForKey, SCALE_TYPES, setProjectKeySignature } from './scales'
import type { ArrangementScoreSelection, AudioClip, BootstrapInstallState, BusTrack, BuiltinProjectTemplate, DesktopCapabilities, DesktopLocalFile, EffectInstance, HarmonyGenerateOptions, LoudnessReading, MidiNote, Note, Project, RenderJob, RuntimeDiagnostics, SubWindowKind, SystemUpdateCheckState, TimelineState, Track, VoiceProfile } from './types'
import { midiControllerValueAt, projectMasterVolume } from './types'
import { chordTrack, renderChordPlaybackBuffer } from './chords'
import { formatRuntimeMessage, tr, useI18n } from './i18n'
import { videoTrack } from './video'
import { activeVocalGuideNotes, classifyRenderFailure, preferredDefaultVoiceForTrack, trackHasSingableNotes, vocalTrackUsesGuidePreview, type ClassifiedRenderFailure } from './vocalGuidePreview'
import { cloneProjectForUpdate, frozenTrackIsFresh, frozenTrackLockViolation } from './freeze'
import { PlaybackBufferCache } from './playbackBufferCache'
import { beginMidiClockTransport, clockReferenceTicks, correctiveMidiClockSeek, createMidiClockState, midiClockStatusSnapshot, observeMidiClockPulse, resetMidiClockTransport, songPositionTicks, stopMidiClockTransport, type MidiClockStatusSnapshot } from './midiClock'
import { ackDesktopClosePrompt, applyDesktopOrCssZoom, classifyDesktopOpenFileKind, clampUiZoom, createStudioSyncChannel, desktopSessionToken, initDesktopSessionToken, isDesktopWebView, isTauriDesktop, launchDesktopUpdateInstaller, openSubWindow, parseSubWindowParams, registerBeforeDesktopClose, resolveDesktopClose, resolveInitialUiZoom, revealDesktopPath, setDesktopDirtyState, shouldSuppressDesktopShortcut, stepUiZoom, takeInitialDesktopOpenFile, updateNativeTitle, type DesktopOpenFileKind, type StudioSyncChannel } from './desktopBridge'
import { ensureRunningContextWithRebuild, isPlaybackStartStale, withPlaybackTimeout } from './playbackGuard'
import { publishTimelineScroll, setLiveScrollTicks } from './timelineScrollStore'
import { FIRST_RUN_WELCOME_DISMISSED_KEY, isBlankDefaultProject, shouldShowFirstRunTemplateWizard, builtinTemplateName } from './welcomeTemplates'
import { formatChord, isImeComposing, isShortcutCaptureEvent, matchesShortcut, shortcutBindings } from './shortcuts'
import { useShortcutVersion } from './shortcutHooks'
import { MASTER_OUTPUT_TARGET, activeSends, busTopology, planRoutingLatency, routingEdgeKey, routingOutputTarget } from './routing'

const SUBWINDOW_LABEL_KEYS: Record<SubWindowKind, string> = {
  mixer: 'BDF Studio Mixer',
  video: 'BDF Studio Video Monitor',
  setup: 'BDF Studio AI Engine Setup',
  jobs: 'BDF Studio Render Jobs',
}

function normalizeDirtySubwindowKinds(raw?: string[]): SubWindowKind[] {
  if (!Array.isArray(raw)) return []
  const result: SubWindowKind[] = []
  for (const label of raw) {
    const cleaned = String(label || '').trim().toLowerCase().replace(/^sub_/, '')
    if ((cleaned === 'mixer' || cleaned === 'video' || cleaned === 'setup' || cleaned === 'jobs') && !result.includes(cleaned)) {
      result.push(cleaned)
    }
  }
  return result
}

function basenameFromPath(filePath: string): string {
  const parts = filePath.split(/[\\/]/)
  return parts[parts.length - 1] || filePath
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value))
}

function sameJsonValue(a: unknown, b: unknown): boolean {
  return canonicalJson(a) === canonicalJson(b)
}

function hasStringIds(value: unknown): value is Array<{ id: string }> {
  return Array.isArray(value) && value.every(item => item && typeof item === 'object' && typeof (item as { id?: unknown }).id === 'string')
}

function mergeRecordFields(
  baseObj: Record<string, any> | undefined,
  localObj: Record<string, any> | undefined,
  incomingObj: Record<string, any> | undefined,
  prefix: string,
  conflicts: string[],
  options?: {
    maxNumeric?: boolean
    nestedObjectKeys?: Set<string>
    idCollectionKeys?: Set<string>
    nestedIdCollectionObjectKeys?: Set<string>
  },
): Record<string, any> {
  const result: Record<string, any> = {}
  const keys = new Set([
    ...Object.keys(baseObj || {}),
    ...Object.keys(localObj || {}),
    ...Object.keys(incomingObj || {}),
  ])
  for (const key of keys) {
    if (key === 'updated_at') continue
    const bVal = baseObj?.[key]
    const lVal = localObj?.[key]
    const iVal = incomingObj?.[key]
    if (options?.maxNumeric) {
      const mergedMax = Math.max(Number(lVal || 0), Number(iVal || 0))
      if (mergedMax > 0) result[key] = mergedMax
      continue
    }
    if (sameJsonValue(lVal, iVal)) {
      if (lVal !== undefined) result[key] = clone(lVal)
    } else if (sameJsonValue(lVal, bVal)) {
      if (iVal !== undefined) result[key] = clone(iVal)
    } else if (sameJsonValue(iVal, bVal)) {
      if (lVal !== undefined) result[key] = clone(lVal)
    } else if (
      options?.idCollectionKeys?.has(key)
      && (Array.isArray(bVal) || Array.isArray(lVal) || Array.isArray(iVal))
      && (bVal === undefined || hasStringIds(bVal))
      && (lVal === undefined || hasStringIds(lVal))
      && (iVal === undefined || hasStringIds(iVal))
    ) {
      result[key] = mergeIdCollections(
        Array.isArray(bVal) ? bVal : [],
        Array.isArray(lVal) ? lVal : [],
        Array.isArray(iVal) ? iVal : [],
        `${prefix}.${key}`,
        conflicts,
        options.nestedIdCollectionObjectKeys,
      )
    } else if (
      options?.nestedObjectKeys?.has(key)
      && lVal === undefined
      && bVal && typeof bVal === 'object' && !Array.isArray(bVal)
      && iVal && typeof iVal === 'object' && !Array.isArray(iVal)
    ) {
      result[key] = clone(iVal)
    } else if (
      options?.nestedObjectKeys?.has(key)
      && bVal && typeof bVal === 'object' && !Array.isArray(bVal)
      && lVal && typeof lVal === 'object' && !Array.isArray(lVal)
      && iVal && typeof iVal === 'object' && !Array.isArray(iVal)
    ) {
      result[key] = mergeRecordFields(bVal, lVal, iVal, `${prefix}.${key}`, conflicts)
    } else {
      conflicts.push(`${prefix}.${key}`)
      if (lVal !== undefined) result[key] = clone(lVal)
    }
  }
  return result
}

function mergeIdCollections<T extends { id: string }>(
  baseList: T[],
  localList: T[],
  incomingList: T[],
  prefix: string,
  conflicts: string[],
  nestedObjectKeys?: Set<string>,
  idCollectionKeys?: Set<string>,
  nestedIdCollectionObjectKeys?: Set<string>,
): T[] {
  const bMap = new Map(baseList.map(item => [item.id, item]))
  const lMap = new Map(localList.map(item => [item.id, item]))
  const iMap = new Map(incomingList.map(item => [item.id, item]))
  const orderedIds: string[] = []
  const seen = new Set<string>()
  for (const item of incomingList) {
    if (!seen.has(item.id)) { seen.add(item.id); orderedIds.push(item.id) }
  }
  for (const item of localList) {
    if (!seen.has(item.id)) { seen.add(item.id); orderedIds.push(item.id) }
  }
  const merged: T[] = []
  for (const id of orderedIds) {
    const b = bMap.get(id)
    const l = lMap.get(id)
    const i = iMap.get(id)
    if (!b) {
      if (l && i) {
        if (!sameJsonValue(l, i)) conflicts.push(`${prefix}.${id}`)
        merged.push(clone(l))
      } else if (l || i) {
        merged.push(clone((l || i)!))
      }
      continue
    }
    if (l && !i) {
      if (!sameJsonValue(l, b)) {
        conflicts.push(`${prefix}.${id}`)
        merged.push(clone(l))
      }
      continue
    }
    if (!l && i) {
      if (!sameJsonValue(i, b)) {
        conflicts.push(`${prefix}.${id}`)
      }
      continue
    }
    if (l && i) {
      if (sameJsonValue(l, i)) merged.push(clone(l))
      else if (sameJsonValue(l, b)) merged.push(clone(i))
      else if (sameJsonValue(i, b)) merged.push(clone(l))
      else merged.push(mergeRecordFields(b, l, i, `${prefix}.${id}`, conflicts, { nestedObjectKeys, idCollectionKeys, nestedIdCollectionObjectKeys }) as T)
    }
  }
  return merged
}

function mergeCrossWindowProjects(
  base: Project | null,
  local: Project,
  incoming: Project,
): { merged: Project; conflicts: string[] } {
  if (!base || base.id !== incoming.id || local.id !== incoming.id) {
    return { merged: clone(local), conflicts: ['project'] }
  }
  const conflicts: string[] = []
  const merged = clone(local)
  const mergeScalar = <K extends keyof Project>(key: K) => {
    const bVal = base[key]
    const lVal = local[key]
    const iVal = incoming[key]
    if (sameJsonValue(lVal, iVal)) return
    if (sameJsonValue(lVal, bVal)) {
      ;(merged as any)[key] = clone(iVal)
      return
    }
    if (sameJsonValue(iVal, bVal)) return
    conflicts.push(String(key))
  }
  for (const key of ['title', 'bpm', 'ppq', 'tempo_map', 'time_signature', 'signature_map', 'master_effects', 'room_size'] as const) {
    mergeScalar(key)
  }
  merged.metadata = mergeRecordFields(base.metadata, local.metadata, incoming.metadata, 'metadata', conflicts)
  if (base.render_job_awareness || local.render_job_awareness || incoming.render_job_awareness) {
    merged.render_job_awareness = mergeRecordFields(
      base.render_job_awareness,
      local.render_job_awareness,
      incoming.render_job_awareness,
      'render_job_awareness',
      conflicts,
      { maxNumeric: true },
    )
  }
  if (base.chord_track || local.chord_track || incoming.chord_track) {
    merged.chord_track = mergeRecordFields(
      base.chord_track as any,
      local.chord_track as any,
      incoming.chord_track as any,
      'chord_track',
      conflicts,
    ) as any
  }
  if (base.video_track || local.video_track || incoming.video_track) {
    const bClip = base.video_track?.clip
    const lClip = local.video_track?.clip
    const iClip = incoming.video_track?.clip
    if (bClip && lClip && iClip && bClip.id === lClip.id && lClip.id === iClip.id) {
      merged.video_track = mergeRecordFields(
        base.video_track as any,
        local.video_track as any,
        incoming.video_track as any,
        'video_track',
        conflicts,
        { nestedObjectKeys: new Set(['clip']) },
      ) as any
    } else {
      merged.video_track = mergeRecordFields(
        base.video_track as any,
        local.video_track as any,
        incoming.video_track as any,
        'video_track',
        conflicts,
      ) as any
    }
  }
  merged.tracks = mergeIdCollections(
    base.tracks || [],
    local.tracks || [],
    incoming.tracks || [],
    'track',
    conflicts,
    new Set(['automation']),
    new Set(['vocal_clips', 'midi_clips', 'clips', 'notes']),
    new Set(['automation']),
  )
  if (base.buses || local.buses || incoming.buses) {
    merged.buses = mergeIdCollections(
      base.buses || [],
      local.buses || [],
      incoming.buses || [],
      'bus',
      conflicts,
    )
  }
  merged.updated_at = Math.max(Number(local.updated_at || 0), Number(incoming.updated_at || 0))
  return { merged, conflicts }
}


function syncServerNormalizedProjectMetadata(
  local: Project,
  saved: Project,
  options?: { allowStructuralBoundsSync?: boolean },
): { next: Project; changed: boolean } {
  if (!local || !saved || local.id !== saved.id) return { next: local, changed: false }
  const allowBoundsSync = Boolean(options?.allowStructuralBoundsSync)
  let next: Project | null = null
  const ensureMutable = () => {
    if (!next) next = clone(local)
    return next
  }

  const savedTracks = new Map((saved.tracks || []).map(track => [track.id, track]))
  for (let tIndex = 0; tIndex < (local.tracks || []).length; tIndex += 1) {
    const localTrack = local.tracks[tIndex]
    const savedTrack = savedTracks.get(localTrack.id)
    if (!savedTrack) continue

    if (localTrack.type === 'vocal') {
      const localNoteMap = new Map((localTrack.notes || []).map(note => [note.id, note]))
      const localClipIds = new Set((localTrack.vocal_clips || []).map(clip => clip.id))
      const savedClipsToAdopt = (savedTrack.vocal_clips || []).filter(savedClip => {
        if (localClipIds.has(savedClip.id)) return false
        return (savedTrack.notes || []).some(savedNote => {
          if (savedNote.clip_id !== savedClip.id) return false
          const localNote = localNoteMap.get(savedNote.id)
          return Boolean(localNote && (!localNote.clip_id || localNote.clip_id === savedClip.id))
        })
      })

      if (savedClipsToAdopt.length) {
        const targetTrack = ensureMutable().tracks[tIndex]
        const existingIds = new Set((targetTrack.vocal_clips || []).map(clip => clip.id))
        const combined = [...(targetTrack.vocal_clips || [])]
        for (const clip of savedClipsToAdopt) {
          if (!existingIds.has(clip.id)) {
            combined.push(clone(clip))
            existingIds.add(clip.id)
          }
        }
        targetTrack.vocal_clips = combined.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
      }

      const savedClipMap = new Map((savedTrack.vocal_clips || []).map(clip => [clip.id, clip]))
      const currentClips = (next ? next.tracks[tIndex] : localTrack).vocal_clips || []
      for (let cIndex = 0; cIndex < currentClips.length; cIndex += 1) {
        const localClip = currentClips[cIndex]
        const savedClip = savedClipMap.get(localClip.id)
        if (!savedClip) continue
        if (allowBoundsSync) {
          const savedEnd = savedClip.start_ticks + savedClip.duration_ticks
          const localEnd = localClip.start_ticks + localClip.duration_ticks
          if (savedClip.start_ticks < localClip.start_ticks || savedEnd > localEnd) {
            const targetClip = ensureMutable().tracks[tIndex].vocal_clips![cIndex]
            targetClip.start_ticks = savedClip.start_ticks
            targetClip.duration_ticks = savedClip.duration_ticks
          }
        }
        const savedRev = Number(savedClip.render_revision || 0)
        const localRev = Number(localClip.render_revision || 0)
        if (
          (savedRev > localRev || (savedClip.render_path && !localClip.render_path))
          && (
            savedClip.render_path !== localClip.render_path
            || savedRev !== localRev
            || savedClip.render_fingerprint !== localClip.render_fingerprint
          )
        ) {
          const targetClip = ensureMutable().tracks[tIndex].vocal_clips![cIndex]
          targetClip.render_path = savedClip.render_path
          targetClip.render_revision = savedClip.render_revision
          targetClip.render_fingerprint = savedClip.render_fingerprint
          targetClip.render_preroll_seconds = savedClip.render_preroll_seconds
        }
      }

      const finalClipIds = new Set(((next ? next.tracks[tIndex] : localTrack).vocal_clips || []).map(clip => clip.id))
      const newlyAdoptedSingleClipId = localClipIds.size === 0 && savedClipsToAdopt.length === 1
        ? savedClipsToAdopt[0].id
        : null
      const savedNoteMap = new Map((savedTrack.notes || []).map(note => [note.id, note]))
      for (let nIndex = 0; nIndex < (localTrack.notes || []).length; nIndex += 1) {
        const localNote = localTrack.notes[nIndex]
        const savedNote = savedNoteMap.get(localNote.id)
        if (!savedNote) {
          if (!localNote.clip_id && newlyAdoptedSingleClipId && finalClipIds.has(newlyAdoptedSingleClipId)) {
            const targetTrack = ensureMutable().tracks[tIndex]
            targetTrack.notes[nIndex].clip_id = newlyAdoptedSingleClipId
            const targetClip = (targetTrack.vocal_clips || []).find(clip => clip.id === newlyAdoptedSingleClipId)
            if (targetClip) {
              const noteEnd = localNote.start_ticks + localNote.duration_ticks
              const clipEnd = targetClip.start_ticks + targetClip.duration_ticks
              const newStart = Math.min(targetClip.start_ticks, localNote.start_ticks)
              const newEnd = Math.max(clipEnd, noteEnd)
              targetClip.start_ticks = newStart
              targetClip.duration_ticks = Math.max(1, newEnd - newStart)
            }
          }
          continue
        }
        if (!localNote.clip_id && savedNote.clip_id && finalClipIds.has(savedNote.clip_id)) {
          ensureMutable().tracks[tIndex].notes[nIndex].clip_id = savedNote.clip_id
        }
        if (localNote.lyric === savedNote.lyric && !(localNote.phonemes?.length) && savedNote.phonemes?.length) {
          ensureMutable().tracks[tIndex].notes[nIndex].phonemes = clone(savedNote.phonemes)
        }
      }
    }

    const savedTrackRev = Number(savedTrack.render_revision || 0)
    const localTrackRev = Number(localTrack.render_revision || 0)
    if (
      (savedTrackRev > localTrackRev || (savedTrack.render_path && !localTrack.render_path))
      && (
        savedTrack.render_path !== localTrack.render_path
        || savedTrackRev !== localTrackRev
        || savedTrack.render_fingerprint !== localTrack.render_fingerprint
      )
    ) {
      const targetTrack = ensureMutable().tracks[tIndex]
      targetTrack.render_path = savedTrack.render_path
      targetTrack.render_revision = savedTrack.render_revision
      targetTrack.render_fingerprint = savedTrack.render_fingerprint
    }
    if (savedTrack.vocal_render_mode && !localTrack.vocal_render_mode) {
      ensureMutable().tracks[tIndex].vocal_render_mode = savedTrack.vocal_render_mode
    }
  }

  if (!next) return { next: local, changed: false }
  next.updated_at = saved.updated_at
  return { next, changed: true }
}

function emptyVocalAutomationLanes() {
  return { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] }
}

function isMidiCapableTrack(track: Track | null | undefined) {
  return track?.type === 'vocal' || track?.type === 'midi' || track?.type === 'ai_instrument'
}

function isAudioInputTrack(track: Track | null | undefined) {
  return track?.type === 'audio' || track?.type === 'accompaniment'
}

function recordedInstrumentMidiNotes(events: { pitch: number; velocity: number; startTicks: number; endTicks: number }[], originTicks: number): MidiNote[] {
  return events
    .map(event => ({ ...event, startTicks: Math.round(event.startTicks), endTicks: Math.round(event.endTicks) }))
    .filter(event => event.endTicks > event.startTicks)
    .sort((a, b) => a.startTicks - b.startTicks || a.pitch - b.pitch)
    .map(event => {
      const startTicks = Math.max(0, event.startTicks - originTicks)
      const endTicks = Math.max(startTicks + 1, event.endTicks - originTicks)
      return {
        id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
        start_ticks: startTicks,
        duration_ticks: Math.max(1, endTicks - startTicks),
        pitch: event.pitch,
        velocity: event.velocity,
      }
    })
}

function vocalClipIdForRecordedNotes(track: Track, notes: Note[]): { kind: 'merge' | 'new' | 'take'; reason?: 'notes' | 'clip-boundary'; clipId?: string; startTicks?: number; endTicks?: number } {
  const startTicks = Math.min(...notes.map(note => note.start_ticks))
  const endTicks = Math.max(...notes.map(note => note.start_ticks + note.duration_ticks))
  const overlapsExistingNotes = notes.some(note => track.notes.some(existing =>
    note.start_ticks < existing.start_ticks + existing.duration_ticks && note.start_ticks + note.duration_ticks > existing.start_ticks
  ))
  const clips = track.vocal_clips || []
  const intersectsClip = clips.some(clip => startTicks < clip.start_ticks + clip.duration_ticks && endTicks > clip.start_ticks)
  const containingEnabledClip = clips.filter(clip => !clip.disabled && clip.start_ticks <= startTicks && endTicks <= clip.start_ticks + clip.duration_ticks).pop()
  if (!overlapsExistingNotes && containingEnabledClip) return { kind: 'merge', clipId: containingEnabledClip.id }
  if (overlapsExistingNotes || intersectsClip) return { kind: 'take', reason: overlapsExistingNotes ? 'notes' : 'clip-boundary', startTicks, endTicks }
  return { kind: 'new', startTicks, endTicks }
}

function newRecordedVocalClip(startTicks: number, endTicks: number) {
  return {
    id: `vocalclip_${crypto.randomUUID().slice(0, 12)}`,
    name: 'Vocal Clip',
    start_ticks: Math.max(0, Math.round(startTicks)),
    duration_ticks: Math.max(1, Math.round(endTicks - startTicks)),
    disabled: false,
    color: null,
    automation: emptyVocalAutomationLanes(),
  }
}

const decodedPlaybackBuffers = new PlaybackBufferCache()
let sharedPlaybackContext: AudioContext | null = null
let sharedDecodeContext: OfflineAudioContext | null = null

function prewarmPlaybackContext(): AudioContext {
  const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext
  if (!sharedPlaybackContext || sharedPlaybackContext.state === 'closed') sharedPlaybackContext = new AudioContextClass() as AudioContext
  return sharedPlaybackContext
}

function playbackContext(): AudioContext {
  const ctx = prewarmPlaybackContext()
  if (ctx.state === 'suspended') ctx.resume().catch(() => {})
  return ctx
}


async function ensurePlaybackContextRunning(ctx: AudioContext, timeoutMs = 1500): Promise<boolean> {
  if (ctx.state === 'running') return true
  if (ctx.state === 'closed') return false
  const resumed = await Promise.race([
    ctx.resume().then(() => true).catch(() => false),
    new Promise<boolean>(resolve => window.setTimeout(() => resolve(false), timeoutMs)),
  ])
  return resumed && String(ctx.state) === 'running'
}

function closeSharedPlaybackContext() {
  const ctx = sharedPlaybackContext
  sharedPlaybackContext = null
  if (ctx && ctx.state !== 'closed') void ctx.close().catch(() => {})
}

function suspendSharedPlaybackContext() {
  const ctx = sharedPlaybackContext
  if (ctx && ctx.state === 'running') void ctx.suspend().catch(() => {})
}

function playbackDecodeContext(): BaseAudioContext {
  if (!sharedDecodeContext) sharedDecodeContext = new OfflineAudioContext(1, 1, 44100)
  return sharedDecodeContext
}

function decodePlaybackBuffer(ctx: BaseAudioContext, url: string): Promise<AudioBuffer> {
  let cached = decodedPlaybackBuffers.get(url)
  if (!cached) {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
    const raw = authedFetch(url, controller ? { signal: controller.signal } : undefined)
      .then(response => {
        if (!response.ok) throw new Error(`audio fetch failed: ${response.status}`)
        return response.arrayBuffer()
      })
      .then(bytes => ctx.decodeAudioData(bytes))
    cached = withPlaybackTimeout(
      raw,
      15000,
      'audio decode timed out',
      () => {
        try { controller?.abort() } catch {}
      },
    )
    decodedPlaybackBuffers.set(url, cached)
  }
  return cached
}



const VOCAL_EQ_PRESETS = {
  choir: [
    ['lowshelf', 180, 2.2, 0.707],
    ['peaking', 380, 1.2, 0.9],
    ['highshelf', 7800, -1.0, 0.707],
  ],
  backing: [
    ['lowshelf', 180, -1.5, 0.707],
    ['peaking', 2600, -2.2, 0.9],
    ['highshelf', 7600, -3.0, 0.707],
  ],
  lead: [
    ['lowshelf', 150, -0.8, 0.707],
    ['peaking', 2800, 2.4, 0.85],
    ['highshelf', 7200, 1.3, 0.707],
  ],
  bright: [
    ['lowshelf', 170, -1.0, 0.707],
    ['peaking', 4800, 1.2, 0.8],
    ['highshelf', 7000, 3.8, 0.707],
  ],
} as const

const REVERB_PRESETS = {
  room: { duration: 0.45, decay: 5.0, damping: 0.62, seed: 7101 },
  hall: { duration: 1.6, decay: 2.9, damping: 0.48, seed: 7102 },
  church: { duration: 2.8, decay: 2.0, damping: 0.72, seed: 7103 },
  cinematic: { duration: 4.2, decay: 1.45, damping: 0.66, seed: 7104 },
} as const

const reverbImpulseCache = new Map<string, AudioBuffer>()

function seededNoise(seed: number): () => number {
  let state = seed >>> 0
  return () => {
    state = (state + 0x6D2B79F5) >>> 0
    let value = state
    value = Math.imul(value ^ (value >>> 15), value | 1)
    value ^= value + Math.imul(value ^ (value >>> 7), value | 61)
    return (((value ^ (value >>> 14)) >>> 0) / 4294967295) * 2 - 1
  }
}

function reverbImpulse(ctx: BaseAudioContext, preset: keyof typeof REVERB_PRESETS): AudioBuffer {
  const key = `${ctx.sampleRate}:${preset}`
  const cached = reverbImpulseCache.get(key)
  if (cached) return cached
  const config = REVERB_PRESETS[preset]
  const length = Math.max(32, Math.round(config.duration * ctx.sampleRate))
  const buffer = ctx.createBuffer(2, length, ctx.sampleRate)
  let peak = 0
  for (let channel = 0; channel < 2; channel++) {
    const random = seededNoise(config.seed + channel * 97)
    const data = buffer.getChannelData(channel)
    let previous = 0
    for (let index = 0; index < length; index++) {
      const envelope = Math.exp(-config.decay * index / ctx.sampleRate)
      const raw = random() * envelope
      previous = config.damping * previous + (1 - config.damping) * raw
      data[index] = previous
    }
    for (const [delay, gain] of [[0.011, 0.42], [0.023, 0.28], [0.037, 0.18]] as const) {
      const pos = Math.floor(delay * ctx.sampleRate)
      if (pos < length) data[pos] += gain * (channel ? 0.82 : 1)
    }
    for (let index = 0; index < length; index++) peak = Math.max(peak, Math.abs(data[index]))
  }
  if (peak > 0) for (let channel = 0; channel < 2; channel++) {
    const data = buffer.getChannelData(channel)
    for (let index = 0; index < length; index++) data[index] /= peak
  }
  reverbImpulseCache.set(key, buffer)
  return buffer
}

const LIMITER_LOOKAHEAD_MS = 5

function limiterLatencySeconds(sampleRate: number): number {
  const lookaheadSamples = Math.max(1, Math.round(sampleRate * LIMITER_LOOKAHEAD_MS / 1000))
  return lookaheadSamples / sampleRate
}

function effectChainLatencySeconds(effects: EffectInstance[] | undefined, sampleRate: number): number {
  return (effects || []).filter(effect => effect.active && !effect.bypassed && effect.type === 'master_limiter').length * limiterLatencySeconds(sampleRate)
}

function maxTrackEffectLatencySeconds(project: Project | null | undefined, sampleRate: number): number {
  return Math.max(0, ...(project?.tracks || []).map(track => effectChainLatencySeconds(track.effects, sampleRate)))
}

function projectUsesLimiter(project?: Project | null): boolean {
  return Boolean(project && (
    (project.master_effects || []).some(effect => effect.type === 'master_limiter' && effect.active && !effect.bypassed) ||
    project.tracks.some(track => (track.effects || []).some(effect => effect.type === 'master_limiter' && effect.active && !effect.bypassed)) ||
    (project.buses || []).some(bus => (bus.effects || []).some(effect => effect.type === 'master_limiter' && effect.active && !effect.bypassed))
  ))
}

const limiterWorkletLoads = new WeakMap<BaseAudioContext, Promise<void>>()
const loudnessWorkletLoads = new WeakMap<BaseAudioContext, Promise<void>>()

function ensureLimiterWorklet(ctx: BaseAudioContext): Promise<void> {
  let promise = limiterWorkletLoads.get(ctx)
  if (!promise) {
    if (!ctx.audioWorklet) return Promise.reject(new Error('This browser does not expose AudioWorklet'))
    promise = withPlaybackTimeout(
      ctx.audioWorklet.addModule('/limiter-worklet.js'),
      2500,
      'Limiter AudioWorklet timed out while loading',
    )
    limiterWorkletLoads.set(ctx, promise)
    promise.catch(() => limiterWorkletLoads.delete(ctx))
  }
  return promise
}

function ensureLoudnessWorklet(ctx: BaseAudioContext): Promise<void> {
  let promise = loudnessWorkletLoads.get(ctx)
  if (!promise) {
    if (!ctx.audioWorklet) return Promise.reject(new Error('This browser does not expose AudioWorklet'))
    promise = withPlaybackTimeout(
      ctx.audioWorklet.addModule('/loudness-worklet.js'),
      1200,
      'Loudness AudioWorklet timed out while loading',
    )
    loudnessWorkletLoads.set(ctx, promise)
    promise.catch(() => {
      if (loudnessWorkletLoads.get(ctx) === promise) loudnessWorkletLoads.delete(ctx)
    })
  }
  return promise
}

function effectChainTail(ctx: BaseAudioContext, input: AudioNode, effects?: EffectInstance[], nodes?: AudioNode[], meterOwner?: object, compensationDelaySeconds = 0): AudioNode {
  let tail = input
  for (const effect of effects || []) {
    if (!effect.active || effect.bypassed) continue
    if (effect.type === 'eq3' && effect.eq3) {
      const low = ctx.createBiquadFilter()
      low.type = 'lowshelf'
      low.frequency.value = effect.eq3.low.frequency_hz
      low.gain.value = effect.eq3.low.gain_db
      const mid = ctx.createBiquadFilter()
      mid.type = 'peaking'
      mid.frequency.value = effect.eq3.mid.frequency_hz
      mid.Q.value = effect.eq3.mid.q
      mid.gain.value = effect.eq3.mid.gain_db
      const high = ctx.createBiquadFilter()
      high.type = 'highshelf'
      high.frequency.value = effect.eq3.high.frequency_hz
      high.gain.value = effect.eq3.high.gain_db
      const inputAnalyser = ctx.createAnalyser()
      inputAnalyser.fftSize = 2048
      inputAnalyser.smoothingTimeConstant = 0.72
      tail.connect(inputAnalyser)
      tail.connect(low)
      low.connect(mid)
      mid.connect(high)
      nodes?.push(low, mid, high, inputAnalyser)
      if (meterOwner) registerEqSpectrum(effect.id, meterOwner, inputAnalyser)
      tail = high
    } else if (effect.type === 'vocal_compressor' && effect.vocal_compressor) {
      const settings = effect.vocal_compressor
      const compressor = ctx.createDynamicsCompressor()
      compressor.threshold.value = settings.threshold_db
      compressor.ratio.value = settings.ratio
      compressor.attack.value = settings.attack_ms / 1000
      compressor.release.value = settings.release_ms / 1000
      compressor.knee.value = settings.knee_db
      const makeup = ctx.createGain()
      makeup.gain.value = Math.pow(10, settings.makeup_db / 20)
      const inputAnalyser = ctx.createAnalyser()
      inputAnalyser.fftSize = 256
      tail.connect(inputAnalyser)
      tail.connect(compressor)
      compressor.connect(makeup)
      nodes?.push(compressor, makeup, inputAnalyser)
      if (meterOwner) registerCompressorMeter(effect.id, meterOwner, { input: inputAnalyser, compressor })
      tail = makeup
    } else if (effect.type === 'studio_reverb' && effect.studio_reverb) {
      const wetAmount = Math.max(0, Math.min(1, effect.studio_reverb.wet_percent / 100))
      const dry = ctx.createGain()
      dry.gain.value = 1 - wetAmount
      const wet = ctx.createGain()
      wet.gain.value = wetAmount
      const convolver = ctx.createConvolver()
      convolver.buffer = reverbImpulse(ctx, effect.studio_reverb.preset)
      const merge = ctx.createGain()
      tail.connect(dry)
      tail.connect(convolver)
      convolver.connect(wet)
      dry.connect(merge)
      wet.connect(merge)
      nodes?.push(dry, convolver, wet, merge)
      tail = merge
    } else if (effect.type === 'vocal_eq' && effect.vocal_eq) {
      for (const [type, frequency, gain, q] of VOCAL_EQ_PRESETS[effect.vocal_eq.preset]) {
        const filter = ctx.createBiquadFilter()
        filter.type = type
        filter.frequency.value = frequency
        filter.gain.value = gain
        filter.Q.value = q
        tail.connect(filter)
        nodes?.push(filter)
        tail = filter
      }
    } else if (effect.type === 'vocal_deesser' && effect.vocal_deesser) {
      const settings = effect.vocal_deesser
      const low = ctx.createBiquadFilter()
      low.type = 'lowpass'
      low.frequency.value = settings.frequency_hz
      low.Q.value = Math.SQRT1_2
      const high = ctx.createBiquadFilter()
      high.type = 'highpass'
      high.frequency.value = settings.frequency_hz
      high.Q.value = Math.SQRT1_2
      const compressor = ctx.createDynamicsCompressor()
      compressor.threshold.value = settings.threshold_db
      compressor.ratio.value = 6
      compressor.attack.value = 0.002
      compressor.release.value = 0.08
      compressor.knee.value = 6
      const inputAnalyser = ctx.createAnalyser()
      inputAnalyser.fftSize = 256
      const lowGain = ctx.createGain()
      const listenGain = ctx.createGain()
      const compressedGain = ctx.createGain()
      const merge = ctx.createGain()
      lowGain.gain.value = settings.listen ? 0 : 1
      listenGain.gain.value = settings.listen ? 1 : 0
      compressedGain.gain.value = settings.listen ? 0 : 1
      tail.connect(low)
      tail.connect(high)
      high.connect(inputAnalyser)
      low.connect(lowGain).connect(merge)
      high.connect(listenGain).connect(merge)
      high.connect(compressor).connect(compressedGain).connect(merge)
      nodes?.push(low, high, compressor, inputAnalyser, lowGain, listenGain, compressedGain, merge)
      if (meterOwner) registerCompressorMeter(effect.id, meterOwner, { input: inputAnalyser, compressor })
      tail = merge
    } else if (effect.type === 'master_limiter' && effect.master_limiter) {
      const settings = effect.master_limiter
      const limiter = new AudioWorkletNode(ctx, 'bdf-studio-limiter', {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [2],
        processorOptions: {
          gain_db: settings.gain_db,
          ceiling_db: settings.ceiling_db,
          attack_ms: settings.attack_ms,
          release_ms: settings.release_ms,
          lookahead_ms: LIMITER_LOOKAHEAD_MS,
        },
      })
      const outputAnalyser = ctx.createAnalyser()
      outputAnalyser.fftSize = 256
      tail.connect(limiter)
      limiter.connect(outputAnalyser)
      const meterState: LimiterMeterNodes = { output: outputAnalyser, reductionDb: 0 }
      limiter.port.onmessage = event => {
        meterState.reductionDb = Math.max(0, Number(event.data?.reductionDb || 0))
      }
      nodes?.push(limiter, outputAnalyser)
      if (meterOwner) registerLimiterMeter(effect.id, meterOwner, meterState)
      tail = limiter
    }
  }
  if (compensationDelaySeconds > 0.000001) {
    const delay = ctx.createDelay(Math.max(0.05, compensationDelaySeconds + 0.01))
    delay.delayTime.value = compensationDelaySeconds
    tail.connect(delay)
    nodes?.push(delay)
    tail = delay
  }
  return tail
}


const ROOM_SIZE_AUDIO = {
  studio_8: { preset: 'room', meters: 8 },
  choir_16: { preset: 'hall', meters: 16 },
  church_30: { preset: 'church', meters: 30 },
} as const

function roomEffectTail(ctx: BaseAudioContext, input: AudioNode, project: Project, track: Track, nodes?: AudioNode[]): AudioNode {
  if (track.type !== 'vocal') return input
  const distance = Math.max(0, Math.min(1, track.room_distance ?? 0))
  const x = Math.max(-1, Math.min(1, track.room_x ?? 0))
  if (distance <= 1e-9 && Math.abs(x) <= 1e-9) return input
  const room = ROOM_SIZE_AUDIO[project.room_size || 'studio_8']
  const wetAmount = 0.30 * distance
  const dry = ctx.createGain()
  dry.gain.value = 1 - wetAmount
  const wet = ctx.createGain()
  wet.gain.value = wetAmount
  const preDelay = ctx.createDelay(0.12)
  preDelay.delayTime.value = distance * room.meters / 343
  const convolver = ctx.createConvolver()
  convolver.buffer = reverbImpulse(ctx, room.preset)
  const merge = ctx.createGain()
  const distanceGain = ctx.createGain()
  distanceGain.gain.value = Math.pow(10, (-8 * distance) / 20)
  const spatialPan = ctx.createStereoPanner()
  spatialPan.pan.value = x * (1 - 0.35 * distance)
  input.connect(dry)
  input.connect(preDelay)
  preDelay.connect(convolver)
  convolver.connect(wet)
  dry.connect(merge)
  wet.connect(merge)
  merge.connect(distanceGain)
  distanceGain.connect(spatialPan)
  nodes?.push(dry, preDelay, convolver, wet, merge, distanceGain, spatialPan)
  return spatialPan
}

interface AddLayerAuditionPlayback {
  projectId: string
  jobId: string
  path: string
  startTicks: number
  durationSeconds: number
  label: string
}

function playbackAudioSnapshot(project: Project, addLayerAudition: AddLayerAuditionPlayback | null = null): string {
  return JSON.stringify({
    bpm: project.bpm,
    add_layer_audition: addLayerAudition
      ? {
        job_id: addLayerAudition.jobId,
        path: addLayerAudition.path,
        start_ticks: addLayerAudition.startTicks,
        duration_seconds: addLayerAudition.durationSeconds,
      }
      : null,
    time_signature: project.time_signature,
    signature_map: project.signature_map || [],
    tempo_map: project.tempo_map,
    master_effects: project.master_effects || [],
    room_size: project.room_size || 'studio_8',
    chord_track: project.chord_track || null,
    chord_solo_silenced: Boolean(
      project.chord_track?.clips?.length
      && !project.chord_track.mute
      && (project.tracks.some(track => track.solo) || project.video_track?.solo),
    ),
    video_track: project.video_track
      ? {
        mute: Boolean(project.video_track.mute),
        solo: Boolean(project.video_track.solo),
        volume: project.video_track.volume ?? 1,
        clip: project.video_track.clip
          ? {
            id: project.video_track.clip.id,
            path: project.video_track.clip.path,
            start_ticks: project.video_track.clip.start_ticks,
            offset_ticks: project.video_track.clip.offset_ticks || 0,
            duration_ticks: project.video_track.clip.duration_ticks,
            fade_in_ticks: project.video_track.clip.fade_in_ticks || 0,
            fade_out_ticks: project.video_track.clip.fade_out_ticks || 0,
            gain_db: project.video_track.clip.gain_db || 0,
            has_audio: Boolean(project.video_track.clip.has_audio),
            audio_detached: Boolean(project.video_track.clip.audio_detached),
          }
          : null,
      }
      : null,
    buses: (project.buses || []).map(bus => ({
      id: bus.id,
      effects: bus.effects || [],
      output_target: bus.output_target || 'master',
      sends: bus.sends || [],
    })),
    tracks: project.tracks.map(track => ({
      id: track.id,
      frozen: track.frozen ? { audio_clip_id: track.frozen.audio_clip_id, audio_path: track.frozen.audio_path, source_hash: track.frozen.source_hash } : null,
      room_x: track.room_x || 0,
      room_distance: track.room_distance || 0,
      output_target: track.output_target || 'master',
      sends: track.sends || [],
      effects: track.effects || [],
      mix_automation: { volume: track.automation?.volume || [], pan: track.automation?.pan || [] },
      vocal_render_mode: track.vocal_render_mode || null,
      render_fingerprint: track.render_fingerprint || null,
      render_path: track.render_path,
      vocal_clips: (track.vocal_clips || []).map(clip => ({
        id: clip.id,
        start_ticks: clip.start_ticks,
        duration_ticks: clip.duration_ticks,
        disabled: clip.disabled,
        render_path: clip.render_path || null,
        render_revision: clip.render_revision || 0,
        render_fingerprint: clip.render_fingerprint || null,
        render_preroll_seconds: clip.render_preroll_seconds || 0,
      })),
      guide_notes: track.type === 'vocal' && !vocalRenderPathUsableForPlayback(project, track) && !hasFreshIndependentVocalRender(project, track)
        ? activeVocalGuideNotes(track).map(note => ({
          id: note.id,
          start_ticks: note.start_ticks,
          duration_ticks: note.duration_ticks,
          pitch: note.pitch,
          velocity: note.velocity ?? 96,
          clip_id: note.clip_id || null,
        }))
        : undefined,
      clips: (track.clips || []).map(clip => ({
        id: clip.id,
        path: clip.path,
        start_ticks: clip.start_ticks,
        offset_ticks: clip.offset_ticks,
        duration_ticks: clip.duration_ticks,
        fade_in_ticks: clip.fade_in_ticks,
        fade_out_ticks: clip.fade_out_ticks,
        gain_db: clip.gain_db,
        disabled: clip.disabled,
      })),
      midi_clips: (track.midi_clips || []).map(clip => ({
        id: clip.id,
        start_ticks: clip.start_ticks,
        duration_ticks: clip.duration_ticks,
        fade_in_ticks: clip.fade_in_ticks || 0,
        fade_out_ticks: clip.fade_out_ticks || 0,
        disabled: clip.disabled,
        notes: clip.notes || [],
        controller_curves: clip.controller_curves || {},
      })),
    })),
  })
}

interface LiveTrackMixNodes {
  gate: GainNode
  volume: GainNode
  panner: StereoPannerNode
  hasVolumeAuto: boolean
  hasPanAuto: boolean
}

interface LiveBusMixNodes {
  mute: GainNode
  volume: GainNode
  panner: StereoPannerNode
}

interface PlaybackGraph {
  project: Project
  sources: (AudioBufferSourceNode | OscillatorNode)[]
  transitionGains: GainNode[]
  analysers: Record<string, AnalyserNode>
  liveTrackNodes: Record<string, LiveTrackMixNodes>
  liveBusNodes: Record<string, LiveBusMixNodes>
  routingDelayNodes: DelayNode[]
  maxRoutingDelaySeconds: number
  masterAnalyser?: AnalyserNode
  masterSplitter?: ChannelSplitterNode
  masterLeftAnalyser?: AnalyserNode
  masterRightAnalyser?: AnalyserNode
  masterInput?: GainNode
  loudnessFeed?: GainNode
  startTicks: number
  startContextTime: number
  meterOwner?: object
  startGuidePump?: () => void
}

interface PlaybackState {
  startMs: number
  startTicks: number
  startContextTime: number
  raf: number
  guideTimer?: number
  sources: (AudioBufferSourceNode | OscillatorNode)[]
  transitionGains: GainNode[]
  ctx?: AudioContext
  starting?: boolean
  startingSince?: number
  startToken?: object
  generation: number
  analysers: Record<string, AnalyserNode>
  liveTrackNodes?: Record<string, LiveTrackMixNodes>
  liveBusNodes?: Record<string, LiveBusMixNodes>
  routingDelayNodes: DelayNode[]
  maxRoutingDelaySeconds: number
  masterAnalyser?: AnalyserNode
  masterSplitter?: ChannelSplitterNode
  masterLeftAnalyser?: AnalyserNode
  masterRightAnalyser?: AnalyserNode
  masterInput?: GainNode
  loudnessNode?: AudioWorkletNode
  loudnessSink?: GainNode
  loudnessFeed?: GainNode
  loudness: LoudnessReading
  pendingGraph?: PlaybackGraph
  timingProject?: Project
  pendingSeekTicks?: number | null
  lastFailedTeardownGen?: number | null
  meterOwner?: object
}

function tempoMapSignature(project: Project): string {
  return JSON.stringify([project.ppq, project.bpm, (project.tempo_map || []).map(pt => [pt.ticks, pt.bpm, pt.curve || 'step', pt.curve_mid_bpm ?? null])])
}

function emptyLoudnessReading(): LoudnessReading {
  return { available: false, exact48k: false, sampleRate: 0, momentary: -120, shortTerm: -120, integrated: -120, truePeakDb: -120, maxMomentary: -120, maxShortTerm: -120, history: [] }
}

const loudnessResetEpochs = new WeakMap<AudioWorkletNode, number>()

interface CompressorMeterNodes {
  input: AnalyserNode
  compressor: DynamicsCompressorNode
}

interface CompressorMeterReading {
  active: boolean
  inputDb: number
  gainReductionDb: number
}

interface LimiterMeterNodes {
  output: AnalyserNode
  reductionDb: number
}

interface LimiterMeterReading {
  active: boolean
  outputDb: number
  gainReductionDb: number
}

const compressorMeterRegistry = new Map<string, Map<object, CompressorMeterNodes>>()
const limiterMeterRegistry = new Map<string, Map<object, LimiterMeterNodes>>()
const eqSpectrumRegistry = new Map<string, Map<object, AnalyserNode>>()

function registerCompressorMeter(effectId: string, owner: object, nodes: CompressorMeterNodes) {
  let owners = compressorMeterRegistry.get(effectId)
  if (!owners) {
    owners = new Map()
    compressorMeterRegistry.set(effectId, owners)
  }
  owners.set(owner, nodes)
}

function registerLimiterMeter(effectId: string, owner: object, nodes: LimiterMeterNodes) {
  let owners = limiterMeterRegistry.get(effectId)
  if (!owners) {
    owners = new Map()
    limiterMeterRegistry.set(effectId, owners)
  }
  owners.set(owner, nodes)
}

function registerEqSpectrum(effectId: string, owner: object, analyser: AnalyserNode) {
  let owners = eqSpectrumRegistry.get(effectId)
  if (!owners) {
    owners = new Map()
    eqSpectrumRegistry.set(effectId, owners)
  }
  owners.set(owner, analyser)
}

function unregisterCompressorMeters(owner?: object) {
  if (!owner) return
  for (const [effectId, owners] of compressorMeterRegistry.entries()) {
    owners.delete(owner)
    if (!owners.size) compressorMeterRegistry.delete(effectId)
  }
  for (const [effectId, owners] of limiterMeterRegistry.entries()) {
    owners.delete(owner)
    if (!owners.size) limiterMeterRegistry.delete(effectId)
  }
  for (const [effectId, owners] of eqSpectrumRegistry.entries()) {
    owners.delete(owner)
    if (!owners.size) eqSpectrumRegistry.delete(effectId)
  }
}

function analyserPeakLevel(analyser?: AnalyserNode): number {
  if (!analyser) return 0
  if (typeof analyser.getFloatTimeDomainData === 'function') {
    const data = new Float32Array(analyser.fftSize)
    analyser.getFloatTimeDomainData(data)
    let peak = 0
    for (let i = 0; i < data.length; i++) {
      const abs = Math.abs(data[i])
      if (abs > peak) peak = abs
    }
    return peak
  }
  const data = new Uint8Array(analyser.fftSize)
  analyser.getByteTimeDomainData(data)
  let peak = 0
  for (const value of data) peak = Math.max(peak, Math.abs(value - 128) / 128)
  return peak
}

function mixEnvelopeValueAt(points: { ticks: number; value: number }[], ticks: number, fallback: number): number {
  if (!points.length) return fallback
  const ordered = [...points].sort((a, b) => a.ticks - b.ticks)
  if (ticks <= ordered[0].ticks) return ordered[0].value
  if (ticks >= ordered[ordered.length - 1].ticks) return ordered[ordered.length - 1].value
  for (let index = 0; index < ordered.length - 1; index++) {
    const left = ordered[index]
    const right = ordered[index + 1]
    if (ticks >= left.ticks && ticks <= right.ticks) {
      const ratio = (ticks - left.ticks) / Math.max(1e-9, right.ticks - left.ticks)
      return left.value + (right.value - left.value) * ratio
    }
  }
  return fallback
}

function scheduleTrackMixAutomation(
  param: AudioParam,
  ctx: AudioContext,
  project: Project,
  track: Track,
  key: 'volume' | 'pan',
  fallback: number,
  scheduleOffsetSeconds: number,
  baseClock = ctx.currentTime,
) {
  const points = [...(((track.automation as any)?.[key] || []) as { ticks: number; value: number }[])].sort((a, b) => a.ticks - b.ticks)
  param.cancelScheduledValues(baseClock)
  const startTicks = Math.max(0, secondsToTicks(project, scheduleOffsetSeconds))
  const valueAt = (ticks: number) => {
    const raw = mixEnvelopeValueAt(points, ticks, fallback)
    return key === 'pan' ? Math.max(-1, Math.min(1, raw)) : Math.max(0, Math.min(2, raw))
  }
  param.setValueAtTime(valueAt(startTicks), baseClock)
  if (!points.length) return
  const eventTicks = new Set<number>()
  for (let index = 0; index < points.length - 1; index++) {
    const left = Math.max(0, Math.round(points[index].ticks))
    const right = Math.max(0, Math.round(points[index + 1].ticks))
    eventTicks.add(left)
    eventTicks.add(right)
    // Musical-time linear interpolation is not exactly linear in seconds inside tempo ramps.
    // Subdivide long segments enough that AudioParam timelines track ramped tempo truthfully.
    const divisions = Math.min(32, Math.max(1, Math.ceil((right - left) / Math.max(1, project.ppq / 16))))
    for (let step = 1; step < divisions; step++) eventTicks.add(Math.round(left + (right - left) * step / divisions))
  }
  if (points.length) eventTicks.add(Math.max(0, Math.round(points[points.length - 1].ticks)))
  let lastClock = baseClock
  for (const ticks of Array.from(eventTicks).sort((a, b) => a - b)) {
    if (ticks <= startTicks + 0.001) continue
    const clock = baseClock + ticksToSeconds(project, ticks) - scheduleOffsetSeconds
    if (!Number.isFinite(clock) || clock <= baseClock + 0.002 || clock <= lastClock + 0.0005) continue
    param.linearRampToValueAtTime(valueAt(ticks), clock)
    lastClock = clock
  }
}

function isClockStallError(msg: string): boolean {
  return (
    msg === tr('Audio output clock stalled; rebuilding the audio engine once automatically…')
    || msg === tr('Audio output clock stalled again after automatic recovery; playback was stopped instead of pretending transport time was advancing. Press Play to try a new output engine.')
    || msg.startsWith('Audio output clock stalled')
    || msg.startsWith('音频输出时钟停滞')
    || msg.startsWith('自动恢复后音频输出时钟再次停滞')
  )
}

function undoTransactionSignature(project: Project): string {
  const copy = JSON.parse(JSON.stringify(project)) as Project
  copy.updated_at = 0
  return canonicalJson(copy)
}

function undoSemanticSignature(project: Project): string {
  const copy = JSON.parse(JSON.stringify(project)) as Project
  copy.updated_at = 0
  for (const track of copy.tracks) {
    delete (track as any).render_path
    delete (track as any).render_fingerprint
    delete (track as any).vocal_render_mode
    ;(track as any).render_revision = 0
    if ((track as any).reference_voice_path === undefined) (track as any).reference_voice_path = null
    if ((track as any).openutau_singer === undefined) (track as any).openutau_singer = ''
    if ((track as any).openutau_phonemizer === undefined) (track as any).openutau_phonemizer = ''
    if ((track as any).midi_channel === undefined) (track as any).midi_channel = null
    if ((track as any).midi_program === undefined) (track as any).midi_program = null
    if ((track as any).midi_input_device_id === undefined) (track as any).midi_input_device_id = null
    if ((track as any).midi_input_device_name === undefined) (track as any).midi_input_device_name = null
    if ((track as any).midi_input_channel === undefined) (track as any).midi_input_channel = null
    if ((track as any).midi_input_mode === undefined) (track as any).midi_input_mode = 'monophonic'
    if ((track as any).midi_monitor_enabled === undefined) (track as any).midi_monitor_enabled = true
    if ((track as any).room_x === undefined) (track as any).room_x = 0
    if ((track as any).room_distance === undefined) (track as any).room_distance = 0
    if ((track as any).created_by_job_id === undefined) (track as any).created_by_job_id = null
    if ((track as any).effects === undefined) (track as any).effects = []
    const automation = (track as any).automation || ((track as any).automation = {})
    for (const lane of ['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender', 'volume', 'pan']) {
      if (automation[lane] === undefined) automation[lane] = []
      for (const point of automation[lane] || []) if ((point as any).curve === undefined) (point as any).curve = 'linear'
    }
    for (const clip of (track as any).clips || []) {
      if ((clip as any).duration_ticks === undefined) (clip as any).duration_ticks = null
      if ((clip as any).offset_ticks === undefined) (clip as any).offset_ticks = 0
      if ((clip as any).fade_in_ticks === undefined) (clip as any).fade_in_ticks = 0
      if ((clip as any).fade_out_ticks === undefined) (clip as any).fade_out_ticks = 0
      if ((clip as any).gain_db === undefined) (clip as any).gain_db = 0
      if ((clip as any).disabled === undefined) (clip as any).disabled = false
      if ((clip as any).label === undefined) (clip as any).label = ''
      if ((clip as any).transcribed_lyrics === undefined) (clip as any).transcribed_lyrics = []
      if ((clip as any).created_by_job_id === undefined) (clip as any).created_by_job_id = null
      if ((clip as any).warp_active) {
        // Warp proxy path/seconds/remapped analysis are deterministic backend render
        // products. The editable semantics are source seconds, durable target ticks,
        // crop geometry, mode, and source snapshot; ignoring render products keeps
        // server-retargeted echoes from being misclassified as foreign edits.
        ;(clip as any).path = '$bdf-studio-warp-proxy'
        ;(clip as any).warp_slide_seconds = 0
        ;(clip as any).processing_history = ((clip as any).processing_history || []).filter((item: any) => !['warp', 'warp_slide'].includes(item?.operation))
        ;(clip as any).transcribed_lyrics = []
        ;(clip as any).beat_times = []
        ;(clip as any).downbeat_times = []
        for (const marker of (clip as any).warp_markers || []) if (typeof marker.target_ticks === 'number') marker.target_seconds = 0
      }
    }
    for (const clip of (track as any).vocal_clips || []) {
      delete (clip as any).render_path
      delete (clip as any).render_fingerprint
      delete (clip as any).render_preroll_seconds
      ;(clip as any).render_revision = 0
    }
    for (const breath of (track as any).breaths || []) {
      if ((breath as any).intensity === undefined) (breath as any).intensity = 1
      if ((breath as any).timbre === undefined) (breath as any).timbre = 'natural'
    }
    for (const note of track.notes) {
      ;(note as any).phonemes = []
      if ((note as any).lyric === undefined) (note as any).lyric = ''
      if ((note as any).language === undefined) (note as any).language = null
      if ((note as any).velocity === undefined) (note as any).velocity = 90
      if ((note as any).pitch_curve === undefined) (note as any).pitch_curve = []
      if ((note as any).pitch_snap_first === undefined) (note as any).pitch_snap_first = true
      if ((note as any).pitch_modulation === undefined) (note as any).pitch_modulation = 1
      if ((note as any).vibrato === undefined) (note as any).vibrato = null
      if ((note as any).techniques === undefined) (note as any).techniques = []
    }
  }
  return canonicalJson(copy)
}


type VocalPlaybackSource = {
  path: string
  startTicks: number
  offsetTicks: number
  durationTicks: number | null
  fadeInTicks: number
  fadeOutTicks: number
  gainDb: number
  clip: AudioClip | null
  vocalIndependent?: boolean
  prerollSeconds?: number
}

function independentVocalPlaybackSources(project: Project, track: Track, independentMixPath?: string): VocalPlaybackSource[] | null {
  if (!hasFreshIndependentVocalRender(project, track)) {
    if (!independentMixPath || !hasFreshIndependentVocalGenerationMix(project, track)) return null
    return [{
      path: independentMixPath,
      startTicks: 0,
      offsetTicks: 0,
      durationTicks: null,
      fadeInTicks: 0,
      fadeOutTicks: 0,
      gainDb: 0,
      clip: null,
      vocalIndependent: true,
    }]
  }
  const clips = ((track as any).vocal_clips || []) as any[]
  if (!clips.length) return null
  const disabled = new Set(clips.filter(clip => clip.disabled).map(clip => clip.id))
  const activeNotes = [...track.notes]
    .filter(note => !disabled.has((note as any).clip_id))
    .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
  if (!activeNotes.length) return null
  const byId = new Map(clips.map(clip => [clip.id, clip]))
  const usedIds = new Set<string>()
  for (const note of activeNotes) {
    const clipId = (note as any).clip_id
    if (!clipId || !byId.has(clipId) || disabled.has(clipId)) return null
    usedIds.add(clipId)
  }
  const sources: VocalPlaybackSource[] = []
  for (const clip of clips.filter(clip => usedIds.has(clip.id)).sort((a, b) => Number(a.start_ticks) - Number(b.start_ticks) || String(a.id).localeCompare(String(b.id)))) {
    if (!clip.render_path || !clip.render_fingerprint) return null
    if (vocalClipRenderInputHash(project, track, clip) !== clip.render_fingerprint) return null
    sources.push({
      path: clip.render_path,
      startTicks: Math.trunc(Number(clip.start_ticks)),
      offsetTicks: 0,
      durationTicks: null,
      fadeInTicks: 0,
      fadeOutTicks: 0,
      gainDb: 0,
      clip: null,
      vocalIndependent: true,
      prerollSeconds: Math.max(0, Number(clip.render_preroll_seconds || 0)),
    })
  }
  return sources.length ? sources : null
}

async function materializeIndependentVocalPlaybackMixes(project: Project): Promise<Map<string, string>> {
  const entries = await Promise.all(project.tracks.map(async track => {
    if (track.type !== 'vocal' || hasFreshIndependentVocalRender(project, track) || !hasFreshIndependentVocalGenerationMix(project, track)) return [track.id, null] as const
    try {
      const result = await withPlaybackTimeout(
        api.independentVocalMix(project, track.id),
        8000,
        'vocal mix timed out',
      )
      return [track.id, result.path] as const
    } catch {
      return [track.id, null] as const
    }
  }))
  return new Map(entries.filter((entry): entry is readonly [string, string] => Boolean(entry[1])))
}

export default function App() {
  const { t, locale } = useI18n()
  useShortcutVersion()
  const bindingHint = (id: string) => shortcutBindings(id).map(formatChord).join(' / ')
  const [project, setProject] = useState<Project | null>(null)
  const [selectedTrackId, setSelectedTrackId] = useState<string>()
  const [selectedMidiClipId, setSelectedMidiClipId] = useState<string>()
  const [selectedVocalClipId, setSelectedVocalClipId] = useState<string>()
  const [firstSelectedTrackId, setFirstSelectedTrackId] = useState<string>()
  const [playheadTicks, setPlayheadTicks] = useState(0)
  const [clipEditorAnchorTicks, setClipEditorAnchorTicks] = useState(0)
  const [selectedMidiClipAnchorTicks, setSelectedMidiClipAnchorTicks] = useState(0)
  const [selectedVocalClipAnchorTicks, setSelectedVocalClipAnchorTicks] = useState(0)
  const [audioEditorRequest, setAudioEditorRequest] = useState<{ trackId: string; clipId: string; nonce: number } | null>(null)
  const [audioEditorToggleRequest, setAudioEditorToggleRequest] = useState<{ trackId: string; clipId: string; nonce: number } | null>(null)
  const [audioEditorCloseNonce, setAudioEditorCloseNonce] = useState(0)
  const [audioEditorDockNode, setAudioEditorDockNode] = useState<HTMLDivElement | null>(null)
  const [audioEditorOwner, setAudioEditorOwner] = useState<{ trackId: string; clipId: string; anchorTicks: number } | null>(null)
  const [audioEditorOpen, setAudioEditorOpen] = useState(false)
  const [voicePlacement, setVoicePlacement] = useState<{ id: string; name: string; path: string } | null>(null)
  const [clipEditorCycleOverride, setClipEditorCycleOverride] = useState<{ kind: 'audio' | 'midi' | 'vocal'; trackId: string; clipId: string; anchorTicks: number } | null>(null)
  const [clipEditorWinnerRevision, setClipEditorWinnerRevision] = useState(0)
  const [clipEditorPinnedCandidates, setClipEditorPinnedCandidates] = useState<{ kind: 'audio' | 'midi' | 'vocal'; trackId: string; clipId: string; anchorTicks: number }[]>([])
  const [playing, setPlaying] = useState(false)
  const [videoMonitorOpen, setVideoMonitorOpen] = useState(false)
  const [timeline, setTimeline] = useState<TimelineState>(() => ({
    scrollTicks: 0,
    pxPerBeat: 112,
    gridDivision: safeStorageGetInt('bdf_studio_grid_division', 4, 1, 16),
    gridMode: safeStorageGetEnum('bdf_studio_grid_mode', ['fixed', 'off', 'auto-narrow', 'auto-medium', 'auto-wide'] as const, 'fixed') as TimelineState['gridMode'],
  }))
  const timelineRef = useRef(timeline)
  const pendingTimelineRef = useRef<TimelineState | null>(null)
  const pendingScrollSourceRef = useRef<string | undefined>(undefined)
  const timelineRafRef = useRef<number>(0)
  const timelineSyncTimerRef = useRef<number | null>(null)
  if (timelineSyncTimerRef.current === null && !timelineRafRef.current) {
    timelineRef.current = timeline
  }
  useEffect(() => {
    if (timelineSyncTimerRef.current === null && !timelineRafRef.current) {
      setLiveScrollTicks(timeline.scrollTicks)
    }
  }, [timeline.scrollTicks])
  useEffect(() => () => {
    if (timelineRafRef.current) window.cancelAnimationFrame(timelineRafRef.current)
    if (timelineSyncTimerRef.current !== null) window.clearTimeout(timelineSyncTimerRef.current)
  }, [])
  const [repaintRange, setRepaintRange] = useState({ start: 0, end: 0 })
  const [sourceAudio, setSourceAudio] = useState('')
  const [sourceClipId, setSourceClipId] = useState<string | undefined>()
  const [loopRange, setLoopRange] = useState<{ start: number; end: number } | null>(null)
  const [loopEnabled, setLoopEnabled] = useState(false)
  const [followPlayback, setFollowPlayback] = useState(() => safeStorageGet('bdf_studio_follow_playback') !== 'off')
  const [followSuspended, setFollowSuspended] = useState(false)
  const followSuspendedRef = useRef(followSuspended)
  followSuspendedRef.current = followSuspended
  const [trackHeaderWidth, setTrackHeaderWidth] = useState(() => safeStorageGetInt('bdf_studio_track_header_width', 196, 156, 280))
  const handleResizeTrackHeader = useCallback((next: number) => {
    const clamped = Math.max(156, Math.min(280, Math.round(next)))
    setTrackHeaderWidth(clamped)
    safeStorageSet('bdf_studio_track_header_width', String(clamped))
  }, [])
  const [, setGlobalTracksVisible] = useState(() => safeStorageGet('bdf_studio_global_tracks') === 'on')
  const [tempoLaneOpen, setTempoLaneOpen] = useState(() => safeStorageGet('bdf_studio_tempo_lane') === 'on' || safeStorageGet('bdf_studio_global_tracks') === 'on')
  const [signatureLaneOpen, setSignatureLaneOpen] = useState(() => safeStorageGet('bdf_studio_signature_lane') === 'on' || safeStorageGet('bdf_studio_global_tracks') === 'on')
  const [chordLaneOpen, setChordLaneOpen] = useState(() => safeStorageGet('bdf_studio_chord_lane') === 'on' || safeStorageGet('bdf_studio_global_tracks') === 'on')
  const [clipEditorVisible, setClipEditorVisible] = useState(() => safeStorageGet('bdf_studio_clip_editor') !== 'hidden')
  const [clipEditorMaximized, setClipEditorMaximized] = useState(false)
  const [automationCollapsedPref, setAutomationCollapsedPref] = useState<boolean | null>(() => {
    const saved = safeStorageGet('bdf_studio_automation_collapsed')
    if (saved === 'on') return true
    if (saved === 'off') return false
    return typeof window !== 'undefined' && window.innerHeight <= 760
  })
  const [renderFailedPopoverOpen, setRenderFailedPopoverOpen] = useState(false)
  const [flashDetected, setFlashDetected] = useState(false)
  const [flashExperimentalEnabled, setFlashExperimentalEnabled] = useState(() => safeStorageGet('bdf_studio_enable_flash') === 'on')
  useEffect(() => {
    const onFlashPref = () => setFlashExperimentalEnabled(safeStorageGet('bdf_studio_enable_flash') === 'on')
    window.addEventListener('bdf-flash-experimental-change', onFlashPref)
    return () => window.removeEventListener('bdf-flash-experimental-change', onFlashPref)
  }, [])
  const showFlashEntry = Boolean(flashDetected || flashExperimentalEnabled)
  const [studioDrawerTab, setStudioDrawerTab] = useState<StudioDrawerTab | null>(null)
  const [shortcutHelpOpen, setShortcutHelpOpen] = useState(false)
  const [drawerPinned, setDrawerPinned] = useState(() => safeStorageGet('bdf_studio.studioDrawerPinned') === '1')
  const [arrangementScoreSelection, setArrangementScoreSelection] = useState<ArrangementScoreSelection | null>(null)
  const [diagnostics, setDiagnostics] = useState<RuntimeDiagnostics | null>(null)
  const [installState, setInstallState] = useState<BootstrapInstallState | null>(null)
  const [setupNudgeDismissed, setSetupNudgeDismissed] = useState(false)
  const [defaultVoices, setDefaultVoices] = useState<VoiceProfile[]>([])
  const [desktopCapabilities, setDesktopCapabilities] = useState<DesktopCapabilities | null>(null)
  const [firstRunWelcomeOpen, setFirstRunWelcomeOpen] = useState(false)
  const [builtinTemplates, setBuiltinTemplates] = useState<BuiltinProjectTemplate[]>([])
  const [firstRunBusy, setFirstRunBusy] = useState('')
  const [firstRunError, setFirstRunError] = useState('')
  const syncChannelRef = useRef<StudioSyncChannel | null>(null)
  const lastTransportSyncAtRef = useRef(0)
  const [autoRenderPref, setAutoRenderPref] = useState<'auto' | 'on' | 'off'>(() => {
    const saved = safeStorageGet('bdf_studio.autoRender')
    if (saved === '1') return 'on'
    if (saved === '0') return 'off'
    return 'auto'
  })
  const [renderAlert, setRenderAlert] = useState<{
    jobId?: string
    message: string
    rawError?: string
    actionKind: ClassifiedRenderFailure['actionKind']
  } | null>(null)
  const [renderAlertCopied, setRenderAlertCopied] = useState(false)
  const autoRenderAttemptsRef = useRef<Record<string, string>>({})
  const seenFailedJobIdsRef = useRef<Set<string>>(new Set())
  const jobsInitializedRef = useRef(false)
  const prevInstallStatusRef = useRef<string | undefined>(undefined)

  const toggleStudioTab = useCallback((tab: StudioDrawerTab) => {
    setStudioDrawerTab(current => (current === tab ? null : tab))
  }, [])

  const toggleDrawerPinned = useCallback(() => {
    setDrawerPinned(current => {
      const next = !current
      safeStorageSet('bdf_studio.studioDrawerPinned', next ? '1' : '0')
      return next
    })
  }, [])

  useEffect(() => {
    if (!voicePlacement && !renderAlert && !studioDrawerTab) return
    const onEscape = (event: KeyboardEvent) => {
      if (isImeComposing(event) || event.defaultPrevented || event.key !== 'Escape') return
      if (voicePlacement) {
        event.preventDefault()
        event.stopPropagation()
        setVoicePlacement(null)
        return
      }
      if (renderAlert) {
        event.preventDefault()
        event.stopPropagation()
        setRenderAlert(null)
        return
      }
      if (studioDrawerTab) {
        const target = event.target instanceof HTMLElement ? event.target : null
        if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable || target.closest('[role="dialog"]'))) return
        event.preventDefault()
        event.stopPropagation()
        setStudioDrawerTab(null)
      }
    }
    window.addEventListener('keydown', onEscape)
    return () => window.removeEventListener('keydown', onEscape)
  }, [voicePlacement, renderAlert, studioDrawerTab])

  useEffect(() => {
    if (!studioDrawerTab || drawerPinned || studioDrawerTab === 'ai') return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target instanceof Element ? event.target : null
      if (!target) return
      if (target.closest('.studio-drawer-overlay, .track-list, .transport-bar, .bdf-studio-dock-layer, .bdf-select-menu, .bdf-modal, .bdf-modal-backdrop, .bdf-render-alert, .bdf-setup-nudge')) {
        return
      }
      if (target.closest('[role="menu"], [role="dialog"], .piano-context-menu, .track-context-menu, .fx-chip-menu, .v2-editor-actions-popover')) {
        return
      }
      if (target.closest('.arrangement-view, .piano-roll-wrap, .gm-roll-wrap, .timeline-ruler')) {
        if (shouldConsumeDismissalTarget(target)) consumeDismissalPointerEvent(event)
        setStudioDrawerTab(null)
      }
    }
    document.addEventListener('pointerdown', onPointerDown, true)
    return () => document.removeEventListener('pointerdown', onPointerDown, true)
  }, [studioDrawerTab, drawerPinned])

  const setClipEditorVisibility = useCallback((visible: boolean) => {
    safeStorageSet('bdf_studio_clip_editor', visible ? 'visible' : 'hidden')
    setClipEditorVisible(visible)
  }, [])
  const [metronomeEnabled, setMetronomeEnabled] = useState(() => safeStorageGet('bdf_studio_metronome') === 'on')
  const metronomeEnabledRef = useRef(false)
  const metronomeTimer = useRef<number | null>(null)
  const metronomeSessions = useRef<{ id: number; project: Project; startTicks: number; startContextTime: number; endContextTime?: number; scheduled: Set<number> }[]>([])
  const metronomeNodes = useRef<{ sessionId: number; osc: OscillatorNode; gain: GainNode; at: number; end: number }[]>([])
  const metronomeSession = useRef(0)
  metronomeEnabledRef.current = metronomeEnabled
  const [jobs, setJobs] = useState<RenderJob[]>([])
  const [soundPoolSyncVersion, setSoundPoolSyncVersion] = useState(0)
  const [speechStoryboardSyncVersion, setSpeechStoryboardSyncVersion] = useState(0)
  const [addLayerPanelOpen, setAddLayerPanelOpen] = useState(false)
  const [enhancerPanelOpen, setEnhancerPanelOpen] = useState(false)
  const [flashPanelOpen, setFlashPanelOpen] = useState(false)
  const [flashDraftDirty, setFlashDraftDirty] = useState(false)
  const flashDraftDirtyRef = useRef(false)
  const handleFlashDirtyChange = useCallback((dirty: boolean) => {
    flashDraftDirtyRef.current = dirty
    setFlashDraftDirty(dirty)
  }, [])
  const [addLayerAudition, setAddLayerAuditionState] = useState<AddLayerAuditionPlayback | null>(null)
  const addLayerAuditionRef = useRef<AddLayerAuditionPlayback | null>(null)
  const setAddLayerAudition = useCallback((value: AddLayerAuditionPlayback | null) => {
    addLayerAuditionRef.current = value
    setAddLayerAuditionState(value)
  }, [])
  const [projectList, setProjectList] = useState<{ id: string; title: string; bpm?: number | null; track_count?: number; updated_at?: number; pinned?: boolean; tags?: string[]; folders?: string[]; corrupt?: boolean; openable?: boolean; file_name?: string; error?: string }[]>([])
  const projectListRef = useRef(projectList)
  projectListRef.current = projectList
  const [past, setPastState] = useState<Project[]>([])
  const [future, setFutureState] = useState<Project[]>([])
  const pastRef = useRef<Project[]>([])
  const futureRef = useRef<Project[]>([])
  const setPast = useCallback((updater: Project[] | ((items: Project[]) => Project[])) => {
    const next = typeof updater === 'function' ? updater(pastRef.current) : updater
    pastRef.current = next
    setPastState(next)
  }, [])
  const setFuture = useCallback((updater: Project[] | ((items: Project[]) => Project[])) => {
    const next = typeof updater === 'function' ? updater(futureRef.current) : updater
    futureRef.current = next
    setFutureState(next)
  }, [])
  const [error, setError] = useState('')
  const [saveState, setSaveState] = useState<'saved'|'saving'|'error'>('saved')
  const [saveError, setSaveError] = useState('')
  const saveStateRef = useRef<'saved'|'saving'|'error'>(saveState)
  const saveErrorRef = useRef(saveError)
  saveStateRef.current = saveState
  saveErrorRef.current = saveError
  const [closePrompt, setClosePrompt] = useState<{ open: boolean; busy: boolean; error: string; dirtySubWindows: SubWindowKind[] }>({ open: false, busy: false, error: '', dirtySubWindows: [] })
  const [pendingOpenFilePrompt, setPendingOpenFilePrompt] = useState<{ open: boolean; path: string; kind: DesktopOpenFileKind; busy: boolean; error: string }>({ open: false, path: '', kind: 'bdfproj', busy: false, error: '' })
  const pendingOpenFileQueueRef = useRef<Array<{ path: string; kind: DesktopOpenFileKind }>>([])
  const pendingOpenFilePromptOpenRef = useRef(false)
  pendingOpenFilePromptOpenRef.current = pendingOpenFilePrompt.open
  const [uiZoom, setUiZoom] = useState(() => {
    normalizeStoredScaleRoot()
    const stored = safeStorageGet('bdf_studio_ui_zoom')
    const initial = resolveInitialUiZoom(stored, typeof window !== 'undefined' ? window.location.search : '')
    if ((stored === null || stored.trim() === '') && Math.abs(initial - 1) > 1e-3) {
      safeStorageSet('bdf_studio_ui_zoom', String(initial))
    }
    return initial
  })
  const uiZoomRef = useRef(uiZoom)
  uiZoomRef.current = uiZoom
  const [uiZoomNotice, setUiZoomNotice] = useState('')
  const uiZoomTimerRef = useRef<number | null>(null)
  const [projectNotice, setProjectNotice] = useState('')
  const projectNoticeTimerRef = useRef<number | null>(null)
  const [updateState, setUpdateState] = useState<SystemUpdateCheckState | null>(null)
  const [updateModalOpen, setUpdateModalOpen] = useState(false)
  const [updateLaunchError, setUpdateLaunchError] = useState('')
  const [updateActionError, setUpdateActionError] = useState('')
  const [updateDockNotice, setUpdateDockNotice] = useState<string | null>(null)
  const [dirtySubWindows, setDirtySubWindows] = useState<SubWindowKind[]>([])
  const dirtySubWindowsRef = useRef<SubWindowKind[]>([])
  dirtySubWindowsRef.current = dirtySubWindows
  const updateDockNoticeTimerRef = useRef<number | null>(null)
  const updateManualPendingRef = useRef(false)
  const updateModalOpenRef = useRef(false)
  updateModalOpenRef.current = updateModalOpen
  const showUpdateDockNotice = useCallback((message: string) => {
    setUpdateDockNotice(message)
    if (updateDockNoticeTimerRef.current !== null) window.clearTimeout(updateDockNoticeTimerRef.current)
    updateDockNoticeTimerRef.current = window.setTimeout(() => {
      updateDockNoticeTimerRef.current = null
      setUpdateDockNotice(null)
    }, 2500)
  }, [])
  const showProjectNotice = useCallback((message: string) => {
    setProjectNotice(message)
    if (projectNoticeTimerRef.current !== null) window.clearTimeout(projectNoticeTimerRef.current)
    projectNoticeTimerRef.current = window.setTimeout(() => {
      projectNoticeTimerRef.current = null
      setProjectNotice('')
    }, 2600)
  }, [])
  const applyUiZoom = useCallback((nextRaw: number) => {
    const clamped = clampUiZoom(nextRaw)
    uiZoomRef.current = clamped
    setUiZoom(clamped)
    safeStorageSet('bdf_studio_ui_zoom', String(clamped))
    void applyDesktopOrCssZoom(clamped)
    setUiZoomNotice(`${Math.round(clamped * 100)}%`)
    if (uiZoomTimerRef.current) window.clearTimeout(uiZoomTimerRef.current)
    uiZoomTimerRef.current = window.setTimeout(() => { setUiZoomNotice('') }, 1400)
  }, [])
  const lastPlayedVocalClipIdRef = useRef<string | undefined>(undefined)
  const [importingAudio, setImportingAudio] = useState(false)
  const [virtualKeyboardActive, setVirtualKeyboardActive] = useState(() => safeStorageGet('bdf_studio_virtual_midi') === 'on')
  const [virtualKeyboardOctave, setVirtualKeyboardOctave] = useState(() => safeStorageGetInt('bdf_studio_virtual_midi_octave', 0, -3, 3))
  const [virtualKeyboardVelocity, setVirtualKeyboardVelocity] = useState(() => safeStorageGetInt('bdf_studio_virtual_midi_velocity', 96, 1, 127))
  const [midiRecording, setMidiRecording] = useState(false)
  const [midiInputDevices, setMidiInputDevices] = useState<{ id: string; name: string }[]>([])
  const [midiClockEnabled, setMidiClockEnabled] = useState(() => safeStorageGet('bdf_studio_midi_clock_enabled') === 'on')
  const [midiAccessState, setMidiAccessState] = useState<'idle' | 'connecting' | 'connected' | 'denied'>('idle')
  const [midiConnectRequested, setMidiConnectRequested] = useState(() => safeStorageGet('bdf_studio_midi_clock_enabled') === 'on')
  const [midiClockInputId, setMidiClockInputId] = useState(() => safeStorageGet('bdf_studio_midi_clock_input') || '')
  const [midiClockStatus, setMidiClockStatus] = useState<MidiClockStatusSnapshot>(() => midiClockStatusSnapshot(createMidiClockState()))
  const [handoffExternalAudioHint, setHandoffExternalAudioHint] = useState<{ fileName: string; path: string; receivedAt: number } | null>(null)
  const [mixerOpen, setMixerOpen] = useState(() => safeStorageGet('bdf_studio_mixer_open') === 'on')
  const [mixerHeight, setMixerHeight] = useState(() => safeStorageGetInt('bdf_studio_mixer_height', 348, 260, 500))
  const handleResizeMixerHeight = useCallback((nextHeight: number) => {
    const clamped = Math.max(236, Math.min(480, Math.round(nextHeight)))
    setMixerHeight(clamped)
    safeStorageSet('bdf_studio_mixer_height', String(clamped))
  }, [])
  const [audioInputDevices, setAudioInputDevices] = useState<MediaDeviceInfo[]>([])
  const [inputMonitorStates, setInputMonitorStates] = useState<Record<string, { active: boolean; error: string }>>({})
  const inputMonitorGraphsRef = useRef<Map<string, { ctx: AudioContext; stream: MediaStream; source: MediaStreamAudioSourceNode; chainInput: AudioNode; inputRoutingNodes: AudioNode[]; gain: GainNode; panner: StereoPannerNode; analyser: AnalyserNode; effectNodes: AudioNode[]; effectSignature: string; failedEffectSignature?: string; meterOwner: object }>>(new Map())
  const inputMonitorRequestsRef = useRef<Map<string, number>>(new Map())
  const inputMonitorEffectSeqRef = useRef<Map<string, number>>(new Map())
  const midiMonitorNotesRef = useRef<Map<string, { trackId: string; pitch: number; velocity: number; sourceInputId: string | null; oscillators: OscillatorNode[]; envelope: GainNode; audibility: GainNode; filter: BiquadFilterNode; panner: StereoPannerNode; startedAt: number }>>(new Map())
  const selectedTrackIdRef = useRef(selectedTrackId)
  const firstSelectedTrackIdRef = useRef(firstSelectedTrackId)
  selectedTrackIdRef.current = selectedTrackId
  firstSelectedTrackIdRef.current = firstSelectedTrackId
  const midiSessionRef = useRef<{ trackId: string; startTicks: number; startMs: number; playbackStartMs: number | null; playbackWasRunning: boolean; punchInTicks: number | null; punchOutTicks: number | null; active: Map<number, { startMs: number; velocity: number }>; completed: { pitch: number; velocity: number; startMs: number; endMs: number; endTicksOverride?: number }[] } | null>(null)
  const virtualKeysDownRef = useRef<Map<string, number>>(new Map())
  const projectRef = useRef<Project | null>(null)
  const transactionBase = useRef<Project | null>(null)
  const transactionLocalMutationRef = useRef(false)
  const deferredSaveAfterTxRef = useRef(false)
  const clearTransactionState = () => {
    transactionBase.current = null
    transactionLocalMutationRef.current = false
  }
  const endTransactionRef = useRef<() => void>(() => {})
  const undoAncestry = useRef<string[]>([])
  const localRenderJobIds = useRef<Set<string>>(new Set())
  const undoIntegratedRenderClips = useRef<Set<string>>(new Set())
  const renderJobAwareness = useRef<Record<string, number>>({})
  const lastDirectEdit = useRef<{ key: string; time: number }>({ key: '', time: 0 })
  const locallyDeletingProjectId = useRef<string | null>(null)
  const saveTimer = useRef<number | null>(null)
  const activeProjectEpochRef = useRef(0)
  const projectTransitionSeqRef = useRef(0)
  const [projectTransitionBusy, setProjectTransitionBusy] = useState(false)
  const projectTransitionBusyRef = useRef(false)
  const createCooldownUntilRef = useRef(0)
  // Single-flight guard for every project create/switch path. Without it a rapid
  // double click increments projectTransitionSeqRef twice: the first request still
  // creates a project on the server and is then discarded, leaving an orphan.
  const beginProjectTransition = useCallback((): boolean => {
    if (projectTransitionBusyRef.current) return false
    projectTransitionBusyRef.current = true
    setProjectTransitionBusy(true)
    return true
  }, [])
  const endProjectTransition = useCallback(() => {
    projectTransitionBusyRef.current = false
    setProjectTransitionBusy(false)
  }, [])
  const stopPlaybackAudioRef = useRef<() => void>(() => {})
  const flushPendingSaveRef = useRef<(() => Promise<boolean>) | null>(null)
  const transportRecordingControllerRef = useRef<{ cancelActiveRecording: () => void; onLoopBoundary: (endTicks: number) => void } | null>(null)
  const registerRecordingController = useCallback((ctrl: { cancelActiveRecording: () => void; onLoopBoundary: (endTicks: number) => void } | null) => {
    transportRecordingControllerRef.current = ctrl
  }, [])
  const playback = useRef<PlaybackState>({ startMs: 0, startTicks: 0, startContextTime: 0, raf: 0, sources: [], transitionGains: [], routingDelayNodes: [], maxRoutingDelaySeconds: 0, starting: false, generation: 0, analysers: {}, loudness: emptyLoudnessReading() })
  const resetLoudness = useCallback(() => {
    const loudnessNode = playback.current.loudnessNode
    if (loudnessNode) {
      const epoch = (loudnessResetEpochs.get(loudnessNode) ?? 0) + 1
      try {
        loudnessNode.port.postMessage({ type: 'reset', epoch })
        loudnessResetEpochs.set(loudnessNode, epoch)
      } catch {}
    }
    playback.current.loudness = { ...emptyLoudnessReading(), available: playback.current.loudness.available, exact48k: playback.current.loudness.exact48k, sampleRate: playback.current.loudness.sampleRate }
    const projectId = projectRef.current?.id
    if (projectId) syncChannelRef.current?.post({ type: 'loudness_reset_applied', projectId })
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('bdf-loudness-reset'))
  }, [])
  const playbackSnapshotRef = useRef('')
  const playbackRebuildTimer = useRef<number | null>(null)
  const loopRestarting = useRef(false)
  const pendingLoopRestart = useRef<{ startTicks: number; endTicks: number; boundaryClock: number; scheduling: boolean; failed?: boolean } | null>(null)
  const pendingLoopTokenRef = useRef(0)
  const loopRangeRef = useRef<{ start: number; end: number } | null>(null)
  const loopEnabledRef = useRef(false)
  const playbackClockProbe = useRef({ clock: -1, wall: 0 })
  const playbackRecoveryTimer = useRef<number | null>(null)
  const playbackRecoveryInFlight = useRef(false)
  const playbackRecoveryAttempts = useRef(0)
  const playbackRecoveryGeneration = useRef(0)
  const playToggleRef = useRef<((continueFromPause?: boolean) => void) | null>(null)
  const seekTransportRef = useRef<((ticks: number) => void) | null>(null)
  const playbackAnchorTicksRef = useRef<number | null>(null)
  const midiClockRef = useRef(createMidiClockState())
  const midiClockEnabledRef = useRef(midiClockEnabled)
  const midiClockInputIdRef = useRef(midiClockInputId)
  const playingRef = useRef(playing)
  const playheadTicksRef = useRef(playheadTicks)
  playingRef.current = playing
  playheadTicksRef.current = playheadTicks
  loopRangeRef.current = loopRange
  loopEnabledRef.current = loopEnabled

  useEffect(() => {
    setAddLayerAudition(null)
    setAddLayerPanelOpen(false)
    setEnhancerPanelOpen(false)
    setRepaintRange({ start: 0, end: 0 })
  }, [project?.id, setAddLayerAudition])

  useEffect(() => {
    ;(window as any).__bdfStudioAddLayerAudition = addLayerAudition ? { ...addLayerAudition } : null
  }, [addLayerAudition])

  useEffect(() => {
    if (!project || !addLayerAudition) return
    const committed = project.tracks.some(track => (track.clips || []).some(clip => clip.created_by_job_id === addLayerAudition.jobId))
    if (committed) setAddLayerAudition(null)
  }, [project, addLayerAudition, setAddLayerAudition])

  const setProjectRef = useCallback((value: Project | null) => {
    if (value) {
      const awareness = { ...(value.render_job_awareness || {}), ...renderJobAwareness.current }
      const now = Date.now() / 1000
      for (const track of value.tracks || []) {
        if (track.created_by_job_id && !awareness[track.created_by_job_id]) {
          awareness[track.created_by_job_id] = now
          renderJobAwareness.current[track.created_by_job_id] = now
        }
        for (const clip of track.clips || []) {
          if (clip.created_by_job_id && !awareness[clip.created_by_job_id]) {
            awareness[clip.created_by_job_id] = now
            renderJobAwareness.current[clip.created_by_job_id] = now
          }
        }
      }
      value.render_job_awareness = awareness
    }
    projectRef.current = value
    if (value?.id) safeStorageSet('bdf_studio_current_project_id', value.id)
    setProject(value)
  }, [])

  const handleJobCreated = useCallback((job: RenderJob) => {
    localRenderJobIds.current.add(job.id)
    setJobs(current => [job, ...current.filter(item => item.id !== job.id)])
  }, [])

  const rememberUndoSignature = useCallback((target: Project) => {
    const signature = undoSemanticSignature(target)
    undoAncestry.current = [...undoAncestry.current.filter(item => item !== signature), signature].slice(-80)
  }, [])

  const saveVersion = useRef(0)
  const saveChain = useRef<Promise<void>>(Promise.resolve())
  const serverBaseProjectRef = useRef<Project | null>(null)
  const serverUpdatedAtRef = useRef(0)
  const localDirtySeqRef = useRef(0)
  const syncedDirtySeqRef = useRef(0)
  const inFlightSaveRef = useRef(false)
  const pendingSseProjectRef = useRef<Project | null>(null)
  const reconcileSseProjectRef = useRef<(incoming: Project) => void>(() => {})
  const [crossWindowConflict, setCrossWindowConflict] = useState<{ projectId: string; incoming: Project; conflicts: string[] } | null>(null)
  const crossWindowConflictRef = useRef<{ projectId: string; incoming: Project; conflicts: string[] } | null>(null)
  crossWindowConflictRef.current = crossWindowConflict

  const recordServerSnapshot = useCallback((snapshot: Project) => {
    serverBaseProjectRef.current = clone(snapshot)
    serverUpdatedAtRef.current = Number(snapshot.updated_at || 0)
  }, [])

  const markCleanServerSnapshot = useCallback((snapshot: Project) => {
    recordServerSnapshot(snapshot)
    syncedDirtySeqRef.current = localDirtySeqRef.current
    crossWindowConflictRef.current = null
    setCrossWindowConflict(null)
    saveStateRef.current = 'saved'
    saveErrorRef.current = ''
    setSaveState('saved')
    setSaveError('')
    setError(current => (current.startsWith('save failed:') || current.startsWith('保存失败：')) ? '' : current)
    if (isTauriDesktop()) void setDesktopDirtyState(false)
  }, [recordServerSnapshot])

  const hasLocalDirtyChanges = useCallback(() => {
    return (
      localDirtySeqRef.current !== syncedDirtySeqRef.current
      || saveTimer.current !== null
      || transactionBase.current !== null
      || inFlightSaveRef.current
    )
  }, [])

  const saveProjectNow = useCallback(async (next: Project, options?: { forceOverwrite?: boolean }): Promise<boolean> => {
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    if (!options?.forceOverwrite && crossWindowConflictRef.current?.projectId === next.id) {
      const msg = tr('Another window saved conflicting changes. Choose whether to keep your edits or reload the newer version.')
      saveStateRef.current = 'error'
      saveErrorRef.current = msg
      setSaveState('error')
      setSaveError(msg)
      return false
    }
    const version = ++saveVersion.current
    const projectEpoch = activeProjectEpochRef.current
    const isSameActiveProject = () => activeProjectEpochRef.current === projectEpoch && projectRef.current?.id === next.id
    saveStateRef.current = 'saving'
    saveErrorRef.current = ''
    setSaveState('saving')
    setSaveError('')
    const request = saveChain.current.catch(() => {}).then(async () => {
      inFlightSaveRef.current = true
      try {
        const active = transactionBase.current?.id === next.id
          ? transactionBase.current
          : (projectRef.current?.id === next.id ? projectRef.current : next)
        if (!options?.forceOverwrite && crossWindowConflictRef.current?.projectId === active.id) {
          throw new Error(tr('Another window saved conflicting changes. Choose whether to keep your edits or reload the newer version.'))
        }
        const seqAtExec = localDirtySeqRef.current
        const preMergeLocal = clone(active)
        let needsPostSaveMerge = false
        let toSave = clone(active)
        if (!options?.forceOverwrite && serverUpdatedAtRef.current > 0) {
          const serverLatest = await api.getProject(toSave.id)
          if (serverLatest && serverLatest.id === toSave.id && Number(serverLatest.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
            if (!isSameActiveProject()) return { savedProject: serverLatest, seqAtExec }
            const { merged, conflicts } = mergeCrossWindowProjects(serverBaseProjectRef.current, toSave, serverLatest)
            if (conflicts.length > 0) {
              const conflict = { projectId: serverLatest.id, incoming: serverLatest, conflicts }
              crossWindowConflictRef.current = conflict
              setCrossWindowConflict(conflict)
              throw new Error(tr('Another window saved conflicting changes. Choose whether to keep your edits or reload the newer version.'))
            }
            recordServerSnapshot(serverLatest)
            needsPostSaveMerge = true
            toSave = merged
            if (isSameActiveProject() && localDirtySeqRef.current === seqAtExec) {
              if (transactionBase.current?.id === merged.id) {
                transactionBase.current = clone(merged)
                needsPostSaveMerge = false
              } else if (transactionBase.current === null) {
                setProjectRef(clone(merged))
                applyLoopFromProject(merged)
                needsPostSaveMerge = false
              }
            }
          }
        }
        const deferredSse = pendingSseProjectRef.current
        if (!options?.forceOverwrite && deferredSse && deferredSse.id === toSave.id && Number(deferredSse.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
          if (!isSameActiveProject()) return { savedProject: deferredSse, seqAtExec }
          const { merged, conflicts } = mergeCrossWindowProjects(serverBaseProjectRef.current, toSave, deferredSse)
          if (conflicts.length > 0) {
            const conflict = { projectId: deferredSse.id, incoming: deferredSse, conflicts }
            crossWindowConflictRef.current = conflict
            setCrossWindowConflict(conflict)
            throw new Error(tr('Another window saved conflicting changes. Choose whether to keep your edits or reload the newer version.'))
          }
          recordServerSnapshot(deferredSse)
          needsPostSaveMerge = true
          toSave = merged
          if (isSameActiveProject() && localDirtySeqRef.current === seqAtExec) {
            if (transactionBase.current?.id === merged.id) {
              transactionBase.current = clone(merged)
              needsPostSaveMerge = false
            } else if (transactionBase.current === null) {
              setProjectRef(clone(merged))
              applyLoopFromProject(merged)
              needsPostSaveMerge = false
            }
          }
        }
        pendingSseProjectRef.current = null
        toSave.updated_at = Math.max(
          Number(toSave.updated_at || 0),
          Date.now() / 1000,
          serverUpdatedAtRef.current + 0.001,
        )
        const savedProject = await api.saveProject(toSave)
        if (!isSameActiveProject()) return { savedProject, seqAtExec }
        recordServerSnapshot(savedProject)
        rememberUndoSignature(savedProject)
        const activeAfterSave = projectRef.current
        if (localDirtySeqRef.current === seqAtExec) {
          syncedDirtySeqRef.current = seqAtExec
        } else {
          syncedDirtySeqRef.current = Math.max(syncedDirtySeqRef.current, seqAtExec)
        }
        if (transactionBase.current?.id === savedProject.id) {
          const syncedBase = syncServerNormalizedProjectMetadata(transactionBase.current, savedProject, {
            allowStructuralBoundsSync: true,
          })
          if (syncedBase.changed) {
            transactionBase.current = syncedBase.next
          } else {
            transactionBase.current.updated_at = savedProject.updated_at
          }
        } else if (activeAfterSave?.id === savedProject.id) {
          let syncSource = activeAfterSave
          let mergedRemoteDuringSave = false
          if (needsPostSaveMerge && localDirtySeqRef.current !== seqAtExec) {
            const postMerge = mergeCrossWindowProjects(preMergeLocal, activeAfterSave, toSave)
            if (postMerge.conflicts.length > 0) {
              const conflict = { projectId: savedProject.id, incoming: savedProject, conflicts: postMerge.conflicts }
              crossWindowConflictRef.current = conflict
              setCrossWindowConflict(conflict)
              throw new Error(tr('Another window saved conflicting changes. Choose whether to keep your edits or reload the newer version.'))
            }
            syncSource = postMerge.merged
            mergedRemoteDuringSave = true
          }
          if (localDirtySeqRef.current === seqAtExec) {
            const synced = syncServerNormalizedProjectMetadata(syncSource, savedProject, {
              allowStructuralBoundsSync: true,
            })
            if (synced.changed) {
              setProjectRef(synced.next)
            } else {
              activeAfterSave.updated_at = savedProject.updated_at
            }
          } else if (mergedRemoteDuringSave) {
            syncSource.updated_at = Math.max(Number(syncSource.updated_at || 0), Number(savedProject.updated_at || 0))
            setProjectRef(syncSource)
            applyLoopFromProject(syncSource)
          }
        }
        return { savedProject, seqAtExec }
      } finally {
        inFlightSaveRef.current = false
        const deferred = pendingSseProjectRef.current
        if (deferred && transactionBase.current === null && projectRef.current && deferred.id === projectRef.current.id && Number(deferred.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
          pendingSseProjectRef.current = null
          queueMicrotask(() => reconcileSseProjectRef.current(deferred))
        } else if (!deferred || (projectRef.current && deferred.id !== projectRef.current.id)) {
          pendingSseProjectRef.current = null
        }
      }
    })
    saveChain.current = request.then(() => undefined, () => undefined)
    try {
      const { savedProject, seqAtExec } = await request
      void savedProject
      void seqAtExec
      if (saveVersion.current === version && isSameActiveProject()) {
        saveStateRef.current = 'saved'
        saveErrorRef.current = ''
        setSaveState('saved')
        setError(current => (current.startsWith('save failed:') || current.startsWith('保存失败：')) ? '' : current)
      }
      return true
    } catch (e: any) {
      if (saveVersion.current === version && isSameActiveProject()) {
        const raw = e?.message || String(e)
        const readable = raw.match(/"detail":"([^"]+)"/)?.[1] || raw.replace(/^\d+: /, '')
        saveStateRef.current = 'error'
        saveErrorRef.current = readable
        setSaveState('error')
        setSaveError(readable)
        setError(tr('save failed: {reason}', { reason: readable }))
      }
      return false
    }
  }, [rememberUndoSignature, recordServerSnapshot, setProjectRef])

  const scheduleSave = useCallback((next: Project) => {
    if (crossWindowConflictRef.current?.projectId === next.id) return
    if (isTauriDesktop()) void setDesktopDirtyState(true)
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    if (transactionBase.current !== null) {
      deferredSaveAfterTxRef.current = true
      return
    }
    const targetId = next.id
    saveTimer.current = window.setTimeout(() => {
      saveTimer.current = null
      if (transactionBase.current !== null) {
        deferredSaveAfterTxRef.current = true
        return
      }
      const latest = projectRef.current
      if (latest && latest.id === targetId) void saveProjectNow(latest)
    }, 220)
  }, [saveProjectNow])

  const flushPendingSave = useCallback(async (): Promise<boolean> => {
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    await saveChain.current.catch(() => {})
    const latest = projectRef.current
    if (!latest) return false
    if (crossWindowConflictRef.current?.projectId === latest.id) return false
    if (localDirtySeqRef.current !== syncedDirtySeqRef.current || saveStateRef.current === 'saving') {
      return saveProjectNow(latest)
    }
    return saveStateRef.current !== 'error'
  }, [saveProjectNow])
  flushPendingSaveRef.current = flushPendingSave

  const ensureSavedBeforeProjectTransition = useCallback(async (transitionSeq: number): Promise<boolean> => {
    if (
      saveTimer.current !== null
      || localDirtySeqRef.current !== syncedDirtySeqRef.current
      || crossWindowConflictRef.current !== null
      || saveStateRef.current === 'error'
    ) {
      if (flushPendingSaveRef.current) {
        let flushed = false
        try {
          flushed = await flushPendingSaveRef.current()
        } catch {
          flushed = false
        }
        if (projectTransitionSeqRef.current !== transitionSeq) return false
        if (!flushed) {
          setError(saveErrorRef.current || tr('Please save or resolve conflicts on the current project before switching projects.'))
          return false
        }
      }
    }
    return projectTransitionSeqRef.current === transitionSeq
  }, [])

  const desktopHasUnsavedChanges = useCallback(() => {
    return (
      saveTimer.current !== null
      || saveStateRef.current !== 'saved'
      || localDirtySeqRef.current !== syncedDirtySeqRef.current
      || transactionBase.current !== null
      || flashDraftDirtyRef.current
      || crossWindowConflictRef.current !== null
    )
  }, [])

  useEffect(() => {
    if (!isTauriDesktop()) return
    void setDesktopDirtyState(desktopHasUnsavedChanges())
  }, [saveState, crossWindowConflict, flashDraftDirty, project?.id, desktopHasUnsavedChanges])

  useEffect(() => {
    if (Math.abs(uiZoomRef.current - 1) > 1e-3) {
      void applyDesktopOrCssZoom(uiZoomRef.current)
    }
    return () => {
      if (uiZoomTimerRef.current) window.clearTimeout(uiZoomTimerRef.current)
      if (projectNoticeTimerRef.current !== null) window.clearTimeout(projectNoticeTimerRef.current)
    }
  }, [])

  const finishDesktopClose = useCallback(async (action: 'close' | 'exit' | 'cancel') => {
    if (action === 'close' || action === 'exit') {
      stopPlaybackAudioRef.current()
      cancelAnimationFrame(playback.current.raf)
      setPlaying(false)
      closeSharedPlaybackContext()
    }
    setClosePrompt(current => ({ ...current, busy: true, error: '' }))
    const result = await resolveDesktopClose(action)
    if (!result?.ok) {
      const nextDirtySubs = normalizeDirtySubwindowKinds(result?.dirty_subwindows)
      setClosePrompt(current => ({
        open: true,
        busy: false,
        error: result?.error || tr('Unable to complete the close action'),
        dirtySubWindows: nextDirtySubs.length > 0 ? nextDirtySubs : current.dirtySubWindows,
      }))
      return false
    }
    if (action === 'cancel') setClosePrompt({ open: false, busy: false, error: '', dirtySubWindows: [] })
    else setClosePrompt(current => ({ ...current, busy: false }))
    return true
  }, [])

  const cancelDesktopClose = useCallback(() => {
    void finishDesktopClose('cancel')
  }, [finishDesktopClose])

  const exitDesktopWithoutSaving = useCallback(() => {
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    saveVersion.current += 1
    void finishDesktopClose('exit')
  }, [finishDesktopClose])

  const saveProjectAndExitDesktop = useCallback(async () => {
    if (closePrompt.dirtySubWindows.length > 0) {
      const names = closePrompt.dirtySubWindows.map(kind => t(SUBWINDOW_LABEL_KEYS[kind])).join(', ')
      setClosePrompt(existing => ({
        ...existing,
        busy: false,
        error: t('Subwindow(s) with unsaved or conflicting changes: {windows}. Resolve them first, or exit without saving.', { windows: names }),
      }))
      return
    }
    if (flashDraftDirtyRef.current) {
      setClosePrompt(existing => ({
        ...existing,
        busy: false,
        error: t('ACE Music Flash has unsaved score or lyrics edits. Return to the Flash panel to keep working, or exit without saving.'),
      }))
      return
    }
    if (transactionBase.current !== null) {
      endTransactionRef.current()
    }
    const current = projectRef.current
    if (!current || !desktopHasUnsavedChanges()) {
      await setDesktopDirtyState(false)
      await finishDesktopClose('close')
      return
    }
    setClosePrompt(existing => ({ ...existing, busy: true, error: '' }))
    const saved = await saveProjectNow(current)
    if (!saved) {
      setClosePrompt(existing => ({ ...existing, open: true, busy: false, error: saveErrorRef.current || tr('Save failed; close was cancelled') }))
      return
    }
    if (desktopHasUnsavedChanges()) {
      setClosePrompt(existing => ({ ...existing, open: true, busy: false, error: tr('The project changed while saving; save again or choose how to close') }))
      return
    }
    await setDesktopDirtyState(false)
    await finishDesktopClose('close')
  }, [closePrompt.dirtySubWindows, desktopHasUnsavedChanges, finishDesktopClose, saveProjectNow, t])

  useEffect(() => {
    if (!isDesktopWebView() || parseSubWindowParams(window.location.search).kind) return
    const target = window as any
    target.__bdfStudioCloseRequested = (payload?: { dirtySubWindows?: string[] }) => {
      const dirtySubWindows = normalizeDirtySubwindowKinds(payload?.dirtySubWindows)
      if (!desktopHasUnsavedChanges() && dirtySubWindows.length === 0) {
        void finishDesktopClose('close')
        return true
      }
      void ackDesktopClosePrompt()
      setClosePrompt({ open: true, busy: false, error: '', dirtySubWindows })
      return true
    }
    target.__bdfStudioDirtySubwindowsChanged = (dirtySubWindowLabels?: string[] | { dirtySubWindows?: string[] }) => {
      const rawList = Array.isArray(dirtySubWindowLabels) ? dirtySubWindowLabels : dirtySubWindowLabels?.dirtySubWindows
      const nextDirtySubWindows = normalizeDirtySubwindowKinds(rawList)
      dirtySubWindowsRef.current = nextDirtySubWindows
      setDirtySubWindows(prev => (prev.join(',') === nextDirtySubWindows.join(',') ? prev : nextDirtySubWindows))
      setClosePrompt(existing => {
        if (!existing.open) return existing
        if (existing.dirtySubWindows.join(',') === nextDirtySubWindows.join(',')) return existing
        return {
          ...existing,
          dirtySubWindows: nextDirtySubWindows,
          error: nextDirtySubWindows.length === 0 ? '' : existing.error,
        }
      })
      return true
    }
    return () => {
      if (target.__bdfStudioCloseRequested) delete target.__bdfStudioCloseRequested
      if (target.__bdfStudioDirtySubwindowsChanged) delete target.__bdfStudioDirtySubwindowsChanged
    }
  }, [desktopHasUnsavedChanges, finishDesktopClose])

  const applyLoopFromProject = useCallback((target: Project) => {
    const raw = target.metadata?.playback_loop
    if (raw && Number.isFinite(raw.start) && Number.isFinite(raw.end) && raw.end > raw.start) {
      setLoopRange({ start: Math.round(raw.start), end: Math.round(raw.end) })
      setLoopEnabled(Boolean(raw.enabled))
    } else {
      setLoopRange(null)
      setLoopEnabled(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    async function boot() {
      try {
        let importedStartupProjectId: string | null = null
        if (isTauriDesktop() && !parseSubWindowParams(window.location.search).kind) {
          const desktopToken = await initDesktopSessionToken()
          const initialPaths: string[] = []
          for (let i = 0; i < 64; i += 1) {
            const openFilePath = await takeInitialDesktopOpenFile()
            if (!openFilePath) break
            initialPaths.push(openFilePath)
          }
          for (const openFilePath of initialPaths) {
            const kind = classifyDesktopOpenFileKind(openFilePath)
            if (!kind) continue
            try {
              const imported = await api.importDesktopProject({ kind, path: openFilePath }, desktopToken || desktopSessionToken())
              if (imported?.id) {
                importedStartupProjectId = imported.id
                safeStorageSet('bdf_studio_current_project_id', imported.id)
              }
            } catch {
              // Fall back gracefully if a CLI file-association import fails.
            }
          }
        }
        const list = await api.listProjects()
        const loadableProjects = list.filter(item => !item.corrupt && item.openable !== false)
        const workspaceWasEmpty = list.length === 0
        let current: Project
        let projectSummaries = list
        const reopenResp = await api.consumeUpdateReopenProject().catch(() => ({ project_id: null }))
        const reopenId = reopenResp?.project_id && loadableProjects.some(item => item.id === reopenResp.project_id)
          ? reopenResp.project_id
          : null
        const rememberedId = safeStorageGet('bdf_studio_current_project_id')
        const remembered = rememberedId && loadableProjects.some(item => item.id === rememberedId) ? rememberedId : null
        const startupImport = importedStartupProjectId && loadableProjects.some(item => item.id === importedStartupProjectId)
          ? importedStartupProjectId
          : null
        if (loadableProjects.length) current = await api.getProject(startupImport || reopenId || remembered || loadableProjects[0].id)
        else {
          current = await api.createProject(tr('Untitled BDF Studio Project'))
          projectSummaries = await api.listProjects()
        }
        if (!current.tracks.length) {
          const track = await api.addTrack(current.id, { name: 'Vocal 1', type: 'vocal', language: 'zh', color: '#7c5cff' })
          current = await api.getProject(current.id)
          current.tracks = current.tracks.length ? current.tracks : [track]
        }
        const welcomeVisible = shouldShowFirstRunTemplateWizard({
          workspaceWasEmpty,
          projectCount: list.length,
          project: current,
          dismissed: safeStorageGet(FIRST_RUN_WELCOME_DISMISSED_KEY) === '1',
          hasCorruptProjects: list.some(item => item.corrupt),
        })
        if (!cancelled) {
          setProjectList(projectSummaries)
          setProjectRef(current)
          markCleanServerSnapshot(current)
          applyLoopFromProject(current)
          setSelectedTrackId(current.tracks[0]?.id)
          setFirstRunWelcomeOpen(welcomeVisible)
        }
        api.listBuiltinProjectTemplates().then(items => { if (!cancelled) setBuiltinTemplates(items) }).catch(() => { if (!cancelled) setBuiltinTemplates([]) })
        const initialJobs = await api.jobs()
        for (const job of initialJobs) {
          if (job.status === 'failed') seenFailedJobIdsRef.current.add(job.id)
        }
        jobsInitializedRef.current = true
        if (!cancelled) setJobs(initialJobs)
        api.systemDiagnostics().then(diag => { if (!cancelled) setDiagnostics(diag) }).catch(() => {})
        api.systemInstallStatus().then(status => { if (!cancelled) setInstallState(status) }).catch(() => {})
        api.listVoices().then(voices => { if (!cancelled) setDefaultVoices(voices) }).catch(() => {})
        api.desktopCapabilities().then(caps => { if (!cancelled) setDesktopCapabilities(caps) }).catch(() => {})
        api.flashStatus().then(status => { if (!cancelled) setFlashDetected(Boolean(status?.available)) }).catch(() => { if (!cancelled) setFlashDetected(false) })
      } catch (e: any) {
        if (!cancelled) setError(e.message || String(e))
      }
    }
    boot()
    return () => { cancelled = true }
  }, [setProjectRef, applyLoopFromProject, markCleanServerSnapshot])

  const applySystemUpdateState = useCallback((raw: SystemUpdateCheckState | null | undefined) => {
    const next = extractSystemUpdateState(raw)
    if (!next) return
    setUpdateState(next)
  }, [])

  useEffect(() => {
    let disposed = false
    const applyIncomingUpdate = (raw: unknown) => {
      const next = extractSystemUpdateState(raw)
      if (disposed || !next) return
      setUpdateState(next)
      if (updateManualPendingRef.current && next.status !== 'checking') {
        updateManualPendingRef.current = false
        if (next.status === 'update_available') {
          setUpdateLaunchError('')
          setUpdateActionError('')
          setUpdateModalOpen(true)
        } else if (next.status === 'current') {
          showUpdateDockNotice(t('You are up to date'))
        } else if (next.status === 'unavailable') {
          showUpdateDockNotice(t('Update check unavailable offline'))
        }
      }
    }

    api.systemUpdateCheckStatus().then(applyIncomingUpdate).catch(() => {})
    const unsub = subscribeServerEvent('system_update', event => {
      const next = parseSystemUpdateEventData(event.data)
      if (next) applyIncomingUpdate(next)
    })
    const unsubReconnect = subscribeServerReconnect(() => {
      if (disposed) return
      api.systemUpdateCheckStatus().then(applyIncomingUpdate).catch(() => {})
    })

    const startupTimer = window.setTimeout(() => {
      if (disposed) return
      api.startSystemUpdateCheck(false, { auto: true, useChinaMirror: readUseChinaMirrorPref(locale) })
        .then(applyIncomingUpdate)
        .catch(() => {})
    }, 18000)

    const periodicTimer = window.setInterval(() => {
      if (disposed) return
      api.startSystemUpdateCheck(false, { auto: true, useChinaMirror: readUseChinaMirrorPref(locale) })
        .then(applyIncomingUpdate)
        .catch(() => {})
    }, 6 * 3600 * 1000)

    return () => {
      disposed = true
      unsub()
      unsubReconnect()
      window.clearTimeout(startupTimer)
      window.clearInterval(periodicTimer)
      if (updateDockNoticeTimerRef.current !== null) {
        window.clearTimeout(updateDockNoticeTimerRef.current)
        updateDockNoticeTimerRef.current = null
      }
      setUpdateDockNotice(null)
    }
  }, [locale, showUpdateDockNotice, t])

  const handleDockVersionClick = useCallback(() => {
    const dlStatus = updateState?.download?.status || 'idle'
    const activeDownload = dlStatus !== 'idle'
    if ((updateState?.status === 'update_available' && (!updateState.is_ignored || activeDownload)) || activeDownload) {
      setUpdateLaunchError('')
      setUpdateActionError('')
      setUpdateModalOpen(true)
      return
    }
    if (updateState?.status === 'checking') return
    updateManualPendingRef.current = true
    const useChinaMirror = readUseChinaMirrorPref(locale)
    api.startSystemUpdateCheck(true, { useChinaMirror })
      .then(next => {
        const valid = extractSystemUpdateState(next)
        if (!valid) return
        setUpdateState(valid)
        if (valid.status !== 'checking' && updateManualPendingRef.current) {
          updateManualPendingRef.current = false
          if (valid.status === 'update_available') {
            setUpdateLaunchError('')
            setUpdateActionError('')
            setUpdateModalOpen(true)
          } else if (valid.status === 'current') {
            showUpdateDockNotice(t('You are up to date'))
          } else if (valid.status === 'unavailable') {
            showUpdateDockNotice(t('Update check unavailable offline'))
          }
        }
      })
      .catch(() => {
        updateManualPendingRef.current = false
        showUpdateDockNotice(t('Update check unavailable offline'))
      })
  }, [locale, showUpdateDockNotice, t, updateState])

  const handleIgnoreUpdateVersion = useCallback((version: string) => {
    setUpdateActionError('')
    api.updateSystemUpdatePreferences({ ignored_version: version })
      .then(next => {
        applySystemUpdateState(next)
        setUpdateModalOpen(false)
      })
      .catch(err => {
        setUpdateActionError(err instanceof Error ? err.message : String(err))
      })
  }, [applySystemUpdateState])

  const handleStartUpdateDownload = useCallback(() => {
    setUpdateLaunchError('')
    setUpdateActionError('')
    const useChinaMirror = readUseChinaMirrorPref(locale)
    api.startSystemUpdateDownload(useChinaMirror)
      .then(applySystemUpdateState)
      .catch(err => {
        setUpdateActionError(err instanceof Error ? err.message : String(err))
      })
  }, [applySystemUpdateState, locale])

  const handlePauseUpdateDownload = useCallback(() => {
    setUpdateActionError('')
    api.pauseSystemUpdateDownload()
      .then(applySystemUpdateState)
      .catch(err => {
        setUpdateActionError(err instanceof Error ? err.message : String(err))
      })
  }, [applySystemUpdateState])

  const handleCancelUpdateDownload = useCallback(() => {
    setUpdateLaunchError('')
    setUpdateActionError('')
    api.cancelSystemUpdateDownload()
      .then(applySystemUpdateState)
      .catch(err => {
        setUpdateActionError(err instanceof Error ? err.message : String(err))
      })
  }, [applySystemUpdateState])

  const handleRevealUpdateCacheDir = useCallback(() => {
    const dir = updateState?.cache_dir
    if (!dir) return
    void revealDesktopPath(dir)
      .then(res => {
        if (res && !res.ok) {
          setUpdateActionError(res.error || t('Unable to reveal the file in the file manager'))
        }
      })
      .catch(err => {
        setUpdateActionError(err instanceof Error ? err.message : t('Unable to reveal the file in the file manager'))
      })
  }, [t, updateState?.cache_dir])

  const handleSaveBeforeUpdateInstall = useCallback(async (): Promise<boolean> => {
    setUpdateLaunchError('')
    setUpdateActionError('')
    if (dirtySubWindowsRef.current.length > 0) {
      const names = dirtySubWindowsRef.current.map(kind => t(SUBWINDOW_LABEL_KEYS[kind])).join(', ')
      setUpdateActionError(t('Subwindow(s) with unsaved or conflicting changes: {windows}. Resolve them first, or exit without saving.', { windows: names }))
      return false
    }
    if (flashDraftDirtyRef.current) {
      setUpdateActionError(t('ACE Music Flash has unsaved score or lyrics edits. Return to the Flash panel to keep working, or exit without saving.'))
      return false
    }
    if (transactionBase.current !== null) {
      endTransactionRef.current()
    }
    const current = projectRef.current
    if (current && desktopHasUnsavedChanges()) {
      const saved = await saveProjectNow(current)
      if (!saved) {
        setUpdateActionError(saveErrorRef.current || t('Failed to save project before updating.'))
        return false
      }
    }
    return true
  }, [desktopHasUnsavedChanges, saveProjectNow, t])

  const handleInstallUpdateNow = useCallback(async (options: { forceInterrupt?: boolean; forceDiscardSubwindows?: boolean }): Promise<boolean> => {
    setUpdateLaunchError('')
    setUpdateActionError('')
    let preparedOk = false
    try {
      const prepared = await api.prepareSystemUpdateInstall(projectRef.current?.id || null)
      preparedOk = true
      const launch = await launchDesktopUpdateInstaller(prepared.installer_path, {
        forceDiscardSubwindows: Boolean(options.forceDiscardSubwindows),
      })
      if (!launch.ok) {
        void api.consumeUpdateReopenProject().catch(() => {})
        const dirtySubs = normalizeDirtySubwindowKinds(launch.dirty_subwindows)
        if (dirtySubs.length > 0) {
          dirtySubWindowsRef.current = dirtySubs
          setDirtySubWindows(dirtySubs)
          const names = dirtySubs.map(kind => t(SUBWINDOW_LABEL_KEYS[kind])).join(', ')
          setUpdateActionError(t('Subwindow(s) with unsaved or conflicting changes: {windows}. Resolve them first, or exit without saving.', { windows: names }))
        } else {
          setUpdateLaunchError(launch.error || t('Failed to start installer'))
        }
        return false
      }
      return true
    } catch (err) {
      if (preparedOk) {
        void api.consumeUpdateReopenProject().catch(() => {})
      }
      setUpdateLaunchError(err instanceof Error ? err.message : String(err))
      return false
    }
  }, [t])

  const reconcileIncomingSseProject = useCallback((incoming: Project) => {
    if (!projectRef.current || incoming.id !== projectRef.current.id) return
    if (Number(incoming.updated_at || 0) <= serverUpdatedAtRef.current + 1e-6) return
    if (
      inFlightSaveRef.current
      || api.hasInFlightLocalProjectMutation()
      || (transactionBase.current !== null && transactionLocalMutationRef.current)
    ) {
      pendingSseProjectRef.current = incoming
      return
    }
    const signature = undoSemanticSignature(incoming)
    const currentProject = projectRef.current
    const jobClipKeys = (target: Project) => new Set<string>((target.tracks || []).flatMap(track => (track.clips || []).flatMap(clip => clip.created_by_job_id ? [`${clip.created_by_job_id}:${clip.id}`] : [])))
    const currentJobClipKeys = jobClipKeys(currentProject)
    const newlyCreatedJobClipKeys = new Set<string>(
      Array.from(jobClipKeys(incoming)).filter(key => !currentJobClipKeys.has(key) && !undoIntegratedRenderClips.current.has(key))
    )
    const dirty = hasLocalDirtyChanges()
    if (dirty) {
      const { merged, conflicts } = mergeCrossWindowProjects(serverBaseProjectRef.current, currentProject, incoming)
      if (conflicts.length > 0) {
        if (saveTimer.current) {
          window.clearTimeout(saveTimer.current)
          saveTimer.current = null
        }
        const conflict = { projectId: incoming.id, incoming, conflicts }
        crossWindowConflictRef.current = conflict
        setCrossWindowConflict(conflict)
        return
      }
      const previousServerBase = serverBaseProjectRef.current
      recordServerSnapshot(incoming)
      if (transactionBase.current && transactionBase.current.id === incoming.id && previousServerBase) {
        const baseMerge = mergeCrossWindowProjects(previousServerBase, transactionBase.current, incoming)
        if (!baseMerge.conflicts.length) transactionBase.current = baseMerge.merged
      }
      if (newlyCreatedJobClipKeys.size && currentProject) {
        for (const key of newlyCreatedJobClipKeys) undoIntegratedRenderClips.current.add(key)
        setPast(items => [...items.slice(-80), clone(currentProject)])
        setFuture([])
      }
      rememberUndoSignature(merged)
      setProjectRef(merged)
      applyLoopFromProject(merged)
      if (!transactionBase.current && !inFlightSaveRef.current && saveTimer.current === null) {
        scheduleSave(merged)
      }
      return
    }
    const mutationWindow = api.recentLocalProjectMutation()
    // Job-created clip insertion is additive output rather than a lossy
    // whole-project rewrite. Make it undoable regardless of whether it was
    // initiated by this browser, the API, CLI, MCP, or another client.
    if (newlyCreatedJobClipKeys.size && currentProject) {
      for (const key of newlyCreatedJobClipKeys) undoIntegratedRenderClips.current.add(key)
      lastDirectEdit.current = { key: '', time: 0 }
      setPast(items => [...items.slice(-80), clone(currentProject)])
      setFuture([])
    } else if (!undoAncestry.current.includes(signature) && !mutationWindow) {
      lastDirectEdit.current = { key: '', time: 0 }
      setPast([])
      setFuture([])
    }
    rememberUndoSignature(incoming)
    setProjectRef(incoming)
    applyLoopFromProject(incoming)
    markCleanServerSnapshot(incoming)
  }, [applyLoopFromProject, hasLocalDirtyChanges, markCleanServerSnapshot, recordServerSnapshot, rememberUndoSignature, scheduleSave, setProjectRef])

  reconcileSseProjectRef.current = reconcileIncomingSseProject

  useEffect(() => {
    return api.subscribeLocalProjectMutation(event => {
      if (transactionBase.current !== null && !event.isSaveProject) {
        transactionLocalMutationRef.current = true
      }
      if (event.phase !== 'end') return
      if (inFlightSaveRef.current) return
      const serverProject = event.project
      if (
        serverProject
        && projectRef.current
        && serverProject.id === projectRef.current.id
        && Number(serverProject.updated_at || 0) > serverUpdatedAtRef.current + 1e-6
        && (event.isSaveProject || transactionBase.current !== null)
      ) {
        recordServerSnapshot(serverProject)
      }
      if (
        !api.hasInFlightLocalProjectMutation()
        && !(transactionBase.current !== null && transactionLocalMutationRef.current)
      ) {
        const deferred = pendingSseProjectRef.current
        pendingSseProjectRef.current = null
        if (deferred && projectRef.current && deferred.id === projectRef.current.id && Number(deferred.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
          queueMicrotask(() => reconcileSseProjectRef.current(deferred))
        }
      }
    })
  }, [recordServerSnapshot])

  useEffect(() => {
    let disposed = false
    const unsubscribe = subscribeServerEvents({
      project_updated: event => {
        try {
          const data = JSON.parse(event.data)
          const incoming = data.payload?.project
          if (incoming) {
            setProjectList(current => {
              const metadata = incoming.metadata || {}
              const summary = {
                id: incoming.id,
                title: incoming.title,
                bpm: incoming.bpm,
                track_count: incoming.tracks?.length,
                updated_at: incoming.updated_at,
                pinned: Boolean(metadata.pinned),
                tags: Array.isArray(metadata.tags) ? metadata.tags : [],
                folders: Array.isArray(metadata.folders) ? metadata.folders : [],
              }
              const next = current.some(item => item.id === incoming.id)
                ? current.map(item => item.id === incoming.id ? summary : item)
                : [summary, ...current]
              return [...next].sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) || (b.updated_at || 0) - (a.updated_at || 0))
            })
          }
          if (incoming) reconcileSseProjectRef.current(incoming)
        } catch {}
      },
      project_deleted: event => {
        try {
          const data = JSON.parse(event.data)
          const deletedId = data.payload?.project_id
          if (!deletedId) return
          setProjectList(current => current.filter(item => item.id !== deletedId))
          if (projectRef.current?.id === deletedId && locallyDeletingProjectId.current !== deletedId) {
            stopPlaybackForProjectSwitch()
            const transitionSeq = ++projectTransitionSeqRef.current
            const epoch = ++activeProjectEpochRef.current
            saveVersion.current += 1
            void (async () => {
              try {
                if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
                clearTransactionState()
                pendingSseProjectRef.current = null
                const list = await api.listProjects()
                if (disposed || projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
                const loadable = list.filter(item => !item.corrupt && item.openable !== false)
                let next: Project
                let nextList = list
                if (loadable.length) {
                  next = await api.getProject(loadable[0].id)
                } else {
                  next = await api.createProject(tr('Untitled BDF Studio Project'))
                  nextList = await api.listProjects().catch(() => list)
                  if (!nextList.some(item => item.id === next.id)) {
                    nextList = [{ id: next.id, title: next.title, bpm: next.bpm, track_count: next.tracks?.length, updated_at: next.updated_at }, ...nextList]
                  }
                }
                if (disposed || projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
                setProjectList(nextList)
                setProjectRef(next)
                markCleanServerSnapshot(next)
                applyLoopFromProject(next)
                setSelectedTrackId(next.tracks[0]?.id)
                setSourceAudio('')
                setSourceClipId(undefined)
                setSelectedMidiClipId(undefined)
                setSelectedVocalClipId(undefined)
                setAudioEditorOpen(false)
                lastDirectEdit.current = { key: '', time: 0 }
                setPast([]); setFuture([]); setPlayheadTicks(0); setClipEditorAnchorTicks(0)
              } catch (err: any) {
                if (!disposed && projectTransitionSeqRef.current === transitionSeq) {
                  setError(err?.message || String(err))
                }
              }
            })()
          }
        } catch {}
      },
      sound_pool: event => {
        try {
          const data = JSON.parse(event.data)
          if (data.payload?.project_id && data.payload.project_id === projectRef.current?.id) {
            setSoundPoolSyncVersion(count => count + 1)
          }
        } catch {}
      },
      speech_storyboard: event => {
        try {
          const data = JSON.parse(event.data)
          if (data.payload?.project_id && data.payload.project_id === projectRef.current?.id) {
            setSpeechStoryboardSyncVersion(count => count + 1)
          }
        } catch {}
      },
      render_job: event => {
        try {
          const data = JSON.parse(event.data)
          const job = data.payload as RenderJob
          setJobs(current => [job, ...current.filter(j => j.id !== job.id)])
        } catch {}
      },
      system_install: event => {
        try {
          const data = JSON.parse(event.data)
          if (data.payload) setInstallState(data.payload as BootstrapInstallState)
        } catch {}
      },
      voice_library: () => {
        api.listVoices().then(setDefaultVoices).catch(() => {})
      },
      diffsinger_library: () => {
        api.systemDiagnostics().then(setDiagnostics).catch(() => {})
      },
      soundfont_library: () => {
        api.systemDiagnostics().then(setDiagnostics).catch(() => {})
      },
      catalog_install_error: event => {
        try {
          const data = JSON.parse(event.data)
          const msg = String(data.payload?.error || '').trim()
          if (msg) setError(msg)
        } catch {}
      },
      handoff: event => {
        try {
          const data = JSON.parse(event.data)
          const handoffEvent = data.payload || data
          if (handoffEvent?.type === 'external_audio' && handoffEvent.payload?.file_name) {
            setHandoffExternalAudioHint({
              fileName: String(handoffEvent.payload.file_name),
              path: String(handoffEvent.payload.path || ''),
              receivedAt: Date.now(),
            })
          } else if (handoffEvent?.type === 'settings_updated') {
            window.dispatchEvent(new CustomEvent('bdf-studio:handoff-settings-updated', { detail: handoffEvent.payload || {} }))
          }
        } catch {}
      },
      desktop_windows: event => {
        try {
          const data = JSON.parse(event.data)
          if (Array.isArray(data.payload?.open_windows)) {
            setDesktopCapabilities(curr => curr ? { ...curr, open_windows: data.payload.open_windows } : curr)
          }
        } catch {}
      },
    })
    const unsubReconnect = subscribeServerReconnect(() => {
      if (disposed) return
      api.listProjects().then(list => { if (!disposed) setProjectList(list) }).catch(() => {})
      const activeId = projectRef.current?.id
      if (activeId) {
        api.getProject(activeId).then(fetched => {
          if (!disposed) reconcileSseProjectRef.current(fetched)
        }).catch(() => {})
      }
      api.jobs().then(list => { if (!disposed) setJobs(list) }).catch(() => {})
      api.systemDiagnostics().then(diag => { if (!disposed) setDiagnostics(diag) }).catch(() => {})
      api.systemInstallStatus().then(status => { if (!disposed) setInstallState(status) }).catch(() => {})
    })
    return () => {
      disposed = true
      unsubscribe()
      unsubReconnect()
    }
  }, [setProjectRef, applyLoopFromProject])

  useEffect(() => {
    if (!handoffExternalAudioHint) return
    const timeout = window.setTimeout(() => setHandoffExternalAudioHint(null), 12000)
    return () => window.clearTimeout(timeout)
  }, [handoffExternalAudioHint])

  const postCurrentMixerLevels = useCallback(() => {
    const currentId = projectRef.current?.id
    if (!currentId) return
    const levels: Record<string, number> = {}
    for (const [trackId, analyser] of Object.entries(playback.current.analysers)) {
      levels[trackId] = analyserPeakLevel(analyser)
    }
    for (const [trackId, graph] of inputMonitorGraphsRef.current.entries()) {
      levels[trackId] = Math.max(levels[trackId] || 0, analyserPeakLevel(graph.analyser))
    }
    syncChannelRef.current?.post({
      type: 'mixer_levels',
      projectId: currentId,
      levels,
      master: analyserPeakLevel(playback.current.masterAnalyser),
      loudness: {
        ...playback.current.loudness,
        history: playback.current.loudness.history.slice(-120),
      },
    })
  }, [])

  useEffect(() => {
    const channel = createStudioSyncChannel()
    syncChannelRef.current = channel
    const unsubscribe = channel.subscribe(message => {
      if (message.type === 'sync_request') {
        setSubWindowConnected(true)
        const current = projectRef.current
        if (current && message.projectId === current.id) {
          channel.post({
            type: 'selection',
            projectId: current.id,
            selectedTrackId: selectedTrackIdRef.current,
          })
          channel.post({
            type: 'transport',
            projectId: current.id,
            playing: playingRef.current,
            playheadTicks: playheadTicksRef.current,
            loopRange: loopEnabledRef.current ? loopRangeRef.current : null,
          })
          postCurrentMixerLevels()
        }
        return
      }
      if (message.type === 'selection' && message.selectedTrackId) {
        const current = projectRef.current
        if (current && message.projectId === current.id && current.tracks.some(track => track.id === message.selectedTrackId)) {
          setSelectedTrackId(message.selectedTrackId)
        }
        return
      }
      if (message.type === 'loudness_reset') {
        const current = projectRef.current
        if (current && message.projectId === current.id) resetLoudness()
      }
    })
    return () => {
      unsubscribe()
      channel.close()
      syncChannelRef.current = null
    }
  }, [resetLoudness])

  useEffect(() => {
    if (!isDesktopWebView() && !desktopCapabilities?.desktop_mode) return
    const onContextMenu = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null
      if (isCopyableContextMenuTarget(target)) return
      event.preventDefault()
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event)) return
      if (shouldSuppressDesktopShortcut(event)) event.preventDefault()
    }
    window.addEventListener('contextmenu', onContextMenu)
    window.addEventListener('keydown', onKeyDown, true)
    return () => {
      window.removeEventListener('contextmenu', onContextMenu)
      window.removeEventListener('keydown', onKeyDown, true)
    }
  }, [desktopCapabilities?.desktop_mode])

  useEffect(() => {
    if (!project?.title) return
    updateNativeTitle(project.title ? `${project.title} - BDF Studio` : 'BDF Studio', desktopCapabilities)
  }, [project?.title, desktopCapabilities])

  useEffect(() => {
    if (!project?.id) return
    syncChannelRef.current?.post({ type: 'project_switch', projectId: project.id })
  }, [project?.id])

  useEffect(() => {
    if (!project?.id) return
    syncChannelRef.current?.post({
      type: 'selection',
      projectId: project.id,
      selectedTrackId,
    })
  }, [project?.id, selectedTrackId])

  useEffect(() => {
    if (!project?.id) return
    const now = performance.now()
    if (playing && now - lastTransportSyncAtRef.current < 65) return
    lastTransportSyncAtRef.current = now
    syncChannelRef.current?.post({
      type: 'transport',
      projectId: project.id,
      playing,
      playheadTicks,
      loopRange: loopEnabled ? loopRange : null,
    })
  }, [project?.id, playing, playheadTicks, loopEnabled, loopRange])

  const [subWindowConnected, setSubWindowConnected] = useState(false)
  const hasOpenSubWindows = Boolean(desktopCapabilities?.open_windows?.length || subWindowConnected)
  const anyInputMonitorActive = Object.values(inputMonitorStates).some(state => state?.active)
  useEffect(() => {
    if (!project?.id) return
    let raf = 0
    let lastPublished = 0
    const publishLevels = (time = performance.now(), force = false) => {
      if (!force && time - lastPublished < 90) return
      lastPublished = time
      postCurrentMixerLevels()
    }
    publishLevels(performance.now(), true)
    if (!playing && !hasOpenSubWindows && !anyInputMonitorActive) return
    const tick = (time: number) => {
      publishLevels(time)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    // Background windows throttle both rAF and timers differently across browser
    // embeddings. The interval is a fallback for popup-visible/main-hidden cases;
    // the 90ms gate prevents double publication while the main window is active.
    const timer = window.setInterval(() => publishLevels(), 250)
    return () => {
      cancelAnimationFrame(raf)
      window.clearInterval(timer)
    }
  }, [project?.id, playing, hasOpenSubWindows, anyInputMonitorActive, postCurrentMixerLevels])

  const handlePopOutWindow = useCallback(async (kind: SubWindowKind) => {
    const opened = await openSubWindow(kind, projectRef.current?.id, desktopCapabilities)
    if (!opened) {
      if (kind === 'mixer') setMixerOpen(true)
      else if (kind === 'video') setVideoMonitorOpen(true)
      else if (kind === 'setup') setStudioDrawerTab('system')
      else if (kind === 'jobs') setStudioDrawerTab('jobs')
      return
    }
    if (kind === 'mixer') setMixerOpen(false)
    else if (kind === 'video') setVideoMonitorOpen(false)
    else if (kind === 'setup' || kind === 'jobs') setStudioDrawerTab(null)
  }, [desktopCapabilities])

  useEffect(() => {
    if (installState?.status !== 'running') return
    const timer = window.setInterval(() => {
      api.systemInstallStatus().then(setInstallState).catch(() => {})
    }, 1200)
    return () => window.clearInterval(timer)
  }, [installState?.status])

  useEffect(() => {
    const nextStatus = installState?.status
    if (prevInstallStatusRef.current === 'running' && nextStatus === 'completed') {
      api.systemDiagnostics().then(setDiagnostics).catch(() => {})
      api.listVoices().then(setDefaultVoices).catch(() => {})
    }
    prevInstallStatusRef.current = nextStatus
  }, [installState?.status])

  const soulxReady = Boolean(diagnostics?.models?.find(m => m.id === 'soulx_singer')?.status === 'ready')
  const diffsingerReady = Boolean(diagnostics?.diffsinger?.ready)
  const vocalEngineReady = Boolean(diagnostics?.fixture_mode || soulxReady || diffsingerReady)
  const musicEngineReady = Boolean(diagnostics?.fixture_mode || diagnostics?.models?.find(m => m.id === 'acestep_15')?.status === 'ready')
  const effectiveAutoRender = autoRenderPref === 'on' || (autoRenderPref === 'auto' && Boolean(diagnostics && !diagnostics.fixture_mode))

  const handleAutoRenderChange = useCallback((enabled: boolean) => {
    safeStorageSet('bdf_studio.autoRender', enabled ? '1' : '0')
    setAutoRenderPref(enabled ? 'on' : 'off')
  }, [])

  const startSystemInstall = useCallback(async ({ profile, useChinaMirror }: { profile: 'vocal' | 'full' | 'directml'; useChinaMirror: boolean }) => {
    const next = await api.startSystemInstall({ profile, use_china_mirror: useChinaMirror, install_deps: true })
    setInstallState(next)
  }, [])

  const cancelSystemInstall = useCallback(async () => {
    const next = await api.cancelSystemInstall()
    setInstallState(next)
  }, [])

  const triggerVocalRender = useCallback(async (trackId: string): Promise<RenderJob | null> => {
    const flushed = await flushPendingSave()
    if (!flushed) {
      setRenderAlert({
        message: saveErrorRef.current || t('Please fix save errors before rendering.'),
        actionKind: 'open_jobs',
      })
      return null
    }
    const current = projectRef.current
    if (!current) return null
    const track = current.tracks.find(item => item.id === trackId)
    if (!track || track.type !== 'vocal') return null
    if (diagnostics && !vocalEngineReady) {
      setStudioDrawerTab('system')
      setRenderAlert({
        message: t('Vocal render requires an installed DiffSinger voicebank + vocoder (CPU/GPU) or SoulX-Singer GPU engine. Open Setup to install in one click.'),
        actionKind: 'install_vocal',
      })
      return null
    }
    if (!trackHasSingableNotes(track)) {
      const hasNotes = activeVocalGuideNotes(track).length > 0
      setRenderAlert({
        message: t(
          hasNotes
            ? 'Vocal track notes have no lyrics yet — add lyrics or phonemes before AI rendering.'
            : 'Vocal track has no notes in any active clip — draw notes in the piano roll first.',
        ),
        actionKind: 'open_jobs',
      })
      return null
    }
    autoRenderAttemptsRef.current[track.id] = vocalRenderInputHash(current, track)
    const job = await api.renderVocal(current.id, track.id)
    handleJobCreated(job)
    setRenderAlert(null)
    return job
  }, [diagnostics, flushPendingSave, vocalEngineReady, handleJobCreated, t])

  useEffect(() => {
    if (!effectiveAutoRender || !vocalEngineReady || !project) return
    if (saveStateRef.current === 'error' || crossWindowConflictRef.current !== null) return
    const timer = window.setTimeout(() => {
      void (async () => {
        if (transactionBase.current !== null) return
        if (!(await flushPendingSave())) return
        if (transactionBase.current !== null) return
        const latest = projectRef.current
        if (!latest || latest.id !== project.id) return
        for (const track of latest.tracks) {
          if (track.type !== 'vocal' || track.frozen || !trackHasSingableNotes(track)) {
            delete autoRenderAttemptsRef.current[track.id]
            continue
          }
          const fingerprint = vocalRenderInputHash(latest, track)
          const stale = !track.render_path || vocalRenderIsStale(latest, track)
          if (!stale || hasFreshIndependentVocalRender(latest, track)) {
            delete autoRenderAttemptsRef.current[track.id]
            continue
          }
          const active = jobs.some(job => job.project_id === latest.id && job.track_id === track.id && job.mode === 'svs_score' && (job.status === 'queued' || job.status === 'running'))
          if (active || autoRenderAttemptsRef.current[track.id] === fingerprint) continue
          autoRenderAttemptsRef.current[track.id] = fingerprint
          try {
            handleJobCreated(await api.renderVocal(latest.id, track.id))
          } catch (err: any) {
            setError(t('Auto render: {error}', { error: err?.message || String(err) }))
          }
        }
      })()
    }, 1500)
    return () => window.clearTimeout(timer)
  }, [effectiveAutoRender, flushPendingSave, vocalEngineReady, project, jobs, handleJobCreated, t])

  useEffect(() => {
    if (!jobsInitializedRef.current) return
    const currentProjectId = project?.id
    for (const job of jobs) {
      if (job.status !== 'failed') continue
      if (seenFailedJobIdsRef.current.has(job.id)) continue
      if (job.project_id !== currentProjectId && !localRenderJobIds.current.has(job.id)) continue
      seenFailedJobIdsRef.current.add(job.id)
      const rawErr = job.error || job.message
      const summaryErr = formatRuntimeMessage(rawErr, locale) || t('Unknown render error')
      const classified = classifyRenderFailure(rawErr, {
        vocalEngineReady: diagnostics ? vocalEngineReady : undefined,
        musicEngineReady: diagnostics ? musicEngineReady : undefined,
      })
      setRenderAlert({
        jobId: job.id,
        message: t(classified.messageKey, { error: summaryErr }),
        rawError: rawErr,
        actionKind: classified.actionKind,
      })
      break
    }
  }, [jobs, project?.id, diagnostics, vocalEngineReady, musicEngineReady, locale, t])

  useEffect(() => {
    const timer = window.setInterval(() => {
      api.jobs().then(next => {
        setJobs(prev => {
          if (prev.length === 0 && next.length === 0) return prev
          if (prev.length === next.length && JSON.stringify(prev) === JSON.stringify(next)) return prev
          return next
        })
      }).catch(() => {})
    }, 1800)
    return () => window.clearInterval(timer)
  }, [])

  const activateImportedDesktopFile = useCallback(async (openFilePath: string, kind: DesktopOpenFileKind) => {
    const transitionSeq = ++projectTransitionSeqRef.current
    stopPlaybackAudioRef.current()
    cancelAnimationFrame(playback.current.raf)
    setPlaying(false)
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    clearTransactionState()
    const epoch = ++activeProjectEpochRef.current
    saveVersion.current += 1
    const imported = await api.importDesktopProject({ kind, path: openFilePath }, desktopSessionToken())
    if (!imported?.id) return false
    if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return false
    safeStorageSet('bdf_studio_current_project_id', imported.id)
    const [list, loaded] = await Promise.all([api.listProjects(), api.getProject(imported.id)])
    if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return false
    setProjectList(list)
    setProjectRef(loaded)
    markCleanServerSnapshot(loaded)
    await setDesktopDirtyState(false)
    applyLoopFromProject(loaded)
    setSelectedTrackId(loaded.tracks[0]?.id)
    setSelectedMidiClipId(undefined)
    setSelectedVocalClipId(undefined)
    setAudioEditorOpen(false)
    setPlayheadTicks(0)
    setClipEditorAnchorTicks(0)
    setSourceAudio('')
    setSourceClipId(undefined)
    lastDirectEdit.current = { key: '', time: 0 }
    setPast([])
    setFuture([])
    setError('')
    setFirstRunWelcomeOpen(false)
    syncChannelRef.current?.post({ type: 'project_switch', projectId: loaded.id })
    return true
  }, [applyLoopFromProject, markCleanServerSnapshot, setProjectRef])

  const advancePendingOpenFileQueue = useCallback(() => {
    const next = pendingOpenFileQueueRef.current.shift()
    if (next) {
      setPendingOpenFilePrompt({ open: true, path: next.path, kind: next.kind, busy: false, error: '' })
    } else {
      setPendingOpenFilePrompt(existing => ({ ...existing, open: false, busy: false, error: '' }))
    }
  }, [])

  const cancelPendingOpenFile = useCallback(() => {
    advancePendingOpenFileQueue()
  }, [advancePendingOpenFileQueue])

  const discardAndOpenPendingFile = useCallback(async () => {
    const { path, kind } = pendingOpenFilePrompt
    if (!path) {
      advancePendingOpenFileQueue()
      return
    }
    setPendingOpenFilePrompt(existing => ({ ...existing, busy: true, error: '' }))
    try {
      await activateImportedDesktopFile(path, kind)
      advancePendingOpenFileQueue()
    } catch (err) {
      setPendingOpenFilePrompt(existing => ({
        ...existing,
        open: true,
        busy: false,
        error: err instanceof Error ? err.message : String(err),
      }))
    }
  }, [activateImportedDesktopFile, advancePendingOpenFileQueue, pendingOpenFilePrompt])

  const saveAndOpenPendingFile = useCallback(async () => {
    const { path, kind } = pendingOpenFilePrompt
    if (!path) {
      advancePendingOpenFileQueue()
      return
    }
    const current = projectRef.current
    setPendingOpenFilePrompt(existing => ({ ...existing, busy: true, error: '' }))
    if (current) {
      const saved = await saveProjectNow(current)
      if (!saved) {
        setPendingOpenFilePrompt(existing => ({
          ...existing,
          open: true,
          busy: false,
          error: saveErrorRef.current || tr('Save failed; open was cancelled'),
        }))
        return
      }
      if (desktopHasUnsavedChanges()) {
        setPendingOpenFilePrompt(existing => ({
          ...existing,
          open: true,
          busy: false,
          error: tr('The project changed while saving; save again or choose how to open'),
        }))
        return
      }
    }
    try {
      await activateImportedDesktopFile(path, kind)
      advancePendingOpenFileQueue()
    } catch (err) {
      setPendingOpenFilePrompt(existing => ({
        ...existing,
        open: true,
        busy: false,
        error: err instanceof Error ? err.message : String(err),
      }))
    }
  }, [activateImportedDesktopFile, advancePendingOpenFileQueue, desktopHasUnsavedChanges, pendingOpenFilePrompt, saveProjectNow])

  useEffect(() => {
    if (!isTauriDesktop() || parseSubWindowParams(window.location.search).kind) return
    const onDesktopOpenFile = (event: Event) => {
      const detail = (event as CustomEvent<{ path?: string }>).detail
      const openFilePath = typeof detail?.path === 'string' ? detail.path.trim() : ''
      if (!openFilePath) return
      const kind = classifyDesktopOpenFileKind(openFilePath)
      if (!kind) return
      if (desktopHasUnsavedChanges() || pendingOpenFilePromptOpenRef.current) {
        if (pendingOpenFilePromptOpenRef.current) {
          pendingOpenFileQueueRef.current.push({ path: openFilePath, kind })
        } else {
          setPendingOpenFilePrompt({ open: true, path: openFilePath, kind, busy: false, error: '' })
        }
        return
      }
      void activateImportedDesktopFile(openFilePath, kind).catch(err => {
        setError(err instanceof Error ? err.message : String(err))
      })
    }
    window.addEventListener('bdf-desktop-open-file', onDesktopOpenFile)
    return () => window.removeEventListener('bdf-desktop-open-file', onDesktopOpenFile)
  }, [activateImportedDesktopFile, desktopHasUnsavedChanges])

  const updateProject = useCallback((mutator: (next: Project) => void, transient = true, skipSave = false, undoKey?: string) => {
    if (!transient && transactionBase.current !== null) {
      endTransactionRef.current()
    }
    const current = projectRef.current
    if (!current) return
    const next = cloneProjectForUpdate(current, mutator)
    const frozenViolation = frozenTrackLockViolation(current, next)
    if (frozenViolation) {
      setError(tr('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: frozenViolation.name }))
      return
    }
    const deferTxSave = transient && transactionBase.current !== null
    if (deferTxSave) {
      transactionLocalMutationRef.current = true
    }
    next.updated_at = (skipSave || deferTxSave) ? current.updated_at : Date.now() / 1000
    if (!transient) {
      const now = performance.now()
      const key = undoKey || mutator.toString()
      if (key !== lastDirectEdit.current.key || now - lastDirectEdit.current.time > 900) {
        setPast(items => [...items.slice(-80), clone(current)])
        setFuture([])
      }
      lastDirectEdit.current = { key, time: now }
      rememberUndoSignature(next)
    }
    setProjectRef(next)
    if (!skipSave && !deferTxSave) {
      localDirtySeqRef.current += 1
      scheduleSave(next)
    }
  }, [scheduleSave, setProjectRef, rememberUndoSignature])

  const persistLoopState = useCallback((range: { start: number; end: number } | null, enabled: boolean) => {
    updateProject(next => {
      const metadata = { ...(next.metadata || {}) }
      if (range && range.end > range.start) {
        metadata.playback_loop = { start: Math.round(range.start), end: Math.round(range.end), enabled }
      } else {
        delete metadata.playback_loop
      }
      next.metadata = metadata
    }, true)
  }, [updateProject])

  const beginTransaction = useCallback((explicitBase?: Project) => {
    if (transactionBase.current !== null) {
      endTransactionRef.current()
    }
    const hadPendingSave = saveTimer.current !== null || localDirtySeqRef.current !== syncedDirtySeqRef.current
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    transactionBase.current = explicitBase
      ? clone(explicitBase)
      : (projectRef.current ? clone(projectRef.current) : null)
    transactionLocalMutationRef.current = transactionBase.current !== null
    deferredSaveAfterTxRef.current = hadPendingSave
    if (isTauriDesktop() && transactionBase.current !== null) void setDesktopDirtyState(true)
  }, [])

  const endTransaction = useCallback(() => {
    const base = transactionBase.current
    const current = projectRef.current
    clearTransactionState()
    const hadDeferredSave = deferredSaveAfterTxRef.current
    deferredSaveAfterTxRef.current = false
    if (base && current && base.id === current.id) {
      if (undoTransactionSignature(base) !== undoTransactionSignature(current)) {
        lastDirectEdit.current = { key: '', time: 0 }
        setPast(items => [...items.slice(-80), base])
        setFuture([])
        current.updated_at = Date.now() / 1000
        rememberUndoSignature(current)
        localDirtySeqRef.current += 1
        scheduleSave(current)
      } else if (hadDeferredSave) {
        scheduleSave(current)
      }
    }
    const deferred = pendingSseProjectRef.current
    pendingSseProjectRef.current = null
    if (deferred && current && deferred.id === current.id && Number(deferred.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
      if (undoTransactionSignature(deferred) === undoTransactionSignature(current)) {
        recordServerSnapshot(deferred)
      } else if (!inFlightSaveRef.current && !api.hasInFlightLocalProjectMutation()) {
        queueMicrotask(() => reconcileSseProjectRef.current(deferred))
      } else {
        pendingSseProjectRef.current = deferred
      }
    }
    if (isTauriDesktop() && !desktopHasUnsavedChanges()) void setDesktopDirtyState(false)
  }, [scheduleSave, rememberUndoSignature, recordServerSnapshot, desktopHasUnsavedChanges])

  const cancelTransaction = useCallback(() => {
    const base = transactionBase.current
    const current = projectRef.current
    const hadDeferredSave = deferredSaveAfterTxRef.current
    deferredSaveAfterTxRef.current = false
    clearTransactionState()
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    if (base && current && base.id === current.id) {
      const serverDiverged = inFlightSaveRef.current
        || (
          serverBaseProjectRef.current?.id === base.id
          && undoTransactionSignature(serverBaseProjectRef.current) !== undoTransactionSignature(base)
        )
      const needsSave = serverDiverged || hadDeferredSave
      const restored = serverDiverged
        ? {
            ...clone(base),
            updated_at: Math.max(Number(base.updated_at || 0), serverUpdatedAtRef.current + 0.001, Date.now() / 1000),
          }
        : clone(base)
      setProjectRef(restored)
      if (needsSave) {
        localDirtySeqRef.current += 1
        scheduleSave(restored)
      }
    }
    const deferred = pendingSseProjectRef.current
    pendingSseProjectRef.current = null
    const activeAfter = projectRef.current
    if (deferred && activeAfter && deferred.id === activeAfter.id && Number(deferred.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
      if (undoTransactionSignature(deferred) === undoTransactionSignature(activeAfter)) {
        recordServerSnapshot(deferred)
      } else if (!inFlightSaveRef.current && !api.hasInFlightLocalProjectMutation()) {
        queueMicrotask(() => reconcileSseProjectRef.current(deferred))
      } else {
        pendingSseProjectRef.current = deferred
      }
    }
    if (isTauriDesktop() && !desktopHasUnsavedChanges()) void setDesktopDirtyState(false)
  }, [scheduleSave, recordServerSnapshot, setProjectRef, desktopHasUnsavedChanges])
  endTransactionRef.current = endTransaction

  const reconcileMidiSelection = useCallback((target: Project) => {
    if (!selectedMidiClipId) return
    const owner = target.tracks.find(track =>
      (track.type === 'midi' || track.type === 'ai_instrument') &&
      (track.midi_clips || []).some(clip => clip.id === selectedMidiClipId)
    )
    if (owner) {
      if (owner.id !== selectedTrackId) setSelectedTrackId(owner.id)
    } else {
      setSelectedMidiClipId(undefined)
    }
  }, [selectedMidiClipId, selectedTrackId])

  const reconcileVocalSelection = useCallback((target: Project) => {
    if (!selectedVocalClipId) return
    const owner = target.tracks.find(track => (track.vocal_clips || []).some(clip => clip.id === selectedVocalClipId))
    if (owner) {
      if (owner.id !== selectedTrackId) setSelectedTrackId(owner.id)
    } else {
      setSelectedVocalClipId(undefined)
    }
  }, [selectedVocalClipId, selectedTrackId])

  const undo = useCallback(() => {
    const current = projectRef.current
    const currentPast = pastRef.current
    if (!current || !currentPast.length) return
    if (crossWindowConflictRef.current?.projectId === current.id) return
    clearTransactionState()
    lastDirectEdit.current = { key: '', time: 0 }
    const previous = currentPast[currentPast.length - 1]
    setPast(items => items.slice(0, -1))
    setFuture(items => [...items, clone(current)])
    const versioned = clone(previous)
    versioned.updated_at = Date.now() / 1000
    rememberUndoSignature(versioned)
    localDirtySeqRef.current += 1
    setProjectRef(versioned)
    applyLoopFromProject(versioned)
    reconcileMidiSelection(versioned)
    reconcileVocalSelection(versioned)
    void saveProjectNow(versioned)
  }, [setPast, setFuture, setProjectRef, applyLoopFromProject, saveProjectNow, rememberUndoSignature, reconcileMidiSelection, reconcileVocalSelection])

  const redo = useCallback(() => {
    const current = projectRef.current
    const currentFuture = futureRef.current
    if (!current || !currentFuture.length) return
    if (crossWindowConflictRef.current?.projectId === current.id) return
    clearTransactionState()
    lastDirectEdit.current = { key: '', time: 0 }
    const next = currentFuture[currentFuture.length - 1]
    setFuture(items => items.slice(0, -1))
    setPast(items => [...items.slice(-80), clone(current)])
    const versioned = clone(next)
    versioned.updated_at = Date.now() / 1000
    rememberUndoSignature(versioned)
    localDirtySeqRef.current += 1
    setProjectRef(versioned)
    applyLoopFromProject(versioned)
    reconcileMidiSelection(versioned)
    reconcileVocalSelection(versioned)
    void saveProjectNow(versioned)
  }, [setPast, setFuture, setProjectRef, applyLoopFromProject, saveProjectNow, rememberUndoSignature, reconcileMidiSelection, reconcileVocalSelection])


  const changeSourceAudio = useCallback((path: string, clipId?: string) => {
    setSourceAudio(path)
    setSourceClipId(clipId)
  }, [])

  const stopPlaybackForProjectSwitch = useCallback(() => {
    transportRecordingControllerRef.current?.cancelActiveRecording()
    if (midiSessionRef.current) {
      midiSessionRef.current.active.clear()
      midiSessionRef.current = null
      setMidiRecording(false)
    }
    if (playbackRecoveryTimer.current !== null) {
      window.clearTimeout(playbackRecoveryTimer.current)
      playbackRecoveryTimer.current = null
    }
    playbackRecoveryInFlight.current = false
    playbackRecoveryGeneration.current += 1
    playback.current.startToken = undefined
    playback.current.starting = false
    playback.current.startingSince = 0
    setPlaying(false)
    stopPlaybackAudioRef.current()
    cancelAnimationFrame(playback.current.raf)
    setError(current => (isClockStallError(current) || current.startsWith('Audio output') || current.startsWith('音频输出')) ? '' : current)
  }, [])

  const openProject = useCallback(async (projectId: string) => {
    if (!beginProjectTransition()) return
    const transitionSeq = ++projectTransitionSeqRef.current
    try {
      if (!(await ensureSavedBeforeProjectTransition(transitionSeq))) return
      stopPlaybackForProjectSwitch()
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      const epoch = ++activeProjectEpochRef.current
      saveVersion.current += 1
      setPlayheadTicks(0)
      setClipEditorAnchorTicks(0)
      setSourceAudio('')
      setSourceClipId(undefined)
      const next = await api.getProject(projectId)
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      setProjectRef(next)
      markCleanServerSnapshot(next)
      applyLoopFromProject(next)
      setSelectedTrackId(next.tracks[0]?.id)
      setSelectedMidiClipId(undefined)
      setSelectedVocalClipId(undefined)
      setAudioEditorOpen(false)
      lastDirectEdit.current = { key: '', time: 0 }
      setPast([]); setFuture([])
    } catch (e: any) {
      if (projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
    } finally {
      endProjectTransition()
    }
  }, [ensureSavedBeforeProjectTransition, stopPlaybackForProjectSwitch, setProjectRef, applyLoopFromProject, markCleanServerSnapshot, beginProjectTransition, endProjectTransition])

  const activateNewProject = useCallback(async (loader: () => Promise<Project>): Promise<Project | null> => {
    if (!beginProjectTransition()) return null
    const transitionSeq = ++projectTransitionSeqRef.current
    try {
      if (!(await ensureSavedBeforeProjectTransition(transitionSeq))) return null
      stopPlaybackForProjectSwitch()
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      const epoch = ++activeProjectEpochRef.current
      saveVersion.current += 1
      const next = await loader()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return null
      const list = await api.listProjects()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return null
      setProjectList(list)
      setProjectRef(next)
      markCleanServerSnapshot(next)
      applyLoopFromProject(next)
      setSelectedTrackId(next.tracks[0]?.id)
      setSelectedMidiClipId(undefined)
      setSelectedVocalClipId(undefined)
      setAudioEditorOpen(false)
      lastDirectEdit.current = { key: '', time: 0 }
      setPlayheadTicks(0); setClipEditorAnchorTicks(0); setPast([]); setFuture([])
      setSourceAudio('')
      setSourceClipId(undefined)
      locallyDeletingProjectId.current = null
      return next
    } catch (e: any) {
      if (projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
      locallyDeletingProjectId.current = null
      return null
    } finally {
      endProjectTransition()
    }
  }, [ensureSavedBeforeProjectTransition, stopPlaybackForProjectSwitch, setProjectRef, applyLoopFromProject, markCleanServerSnapshot, beginProjectTransition, endProjectTransition])

  // Local forwarding helper: keeps the two-argument call shape asserted by
  // frontend/scripts/test-template-welcome.mjs while forwarding the active UI locale so
  // the backend builds pure zh/en track and clip names.
  const createBuiltinTemplateProject = useCallback(
    (templateId: string, title?: string) => api.createBuiltinTemplateProject(templateId, title, locale),
    [locale],
  )

  const createNewProject = useCallback(async (): Promise<boolean> => {
    const nowMs = () => (typeof performance !== 'undefined' ? performance.now() : Date.now())
    if (createCooldownUntilRef.current > nowMs()) return false
    const current = projectRef.current
    if (current && isBlankDefaultProject(current) && !desktopHasUnsavedChanges()) {
      showProjectNotice(t('Already on a blank project'))
      return false
    }
    const baseTitle = tr('Untitled BDF Studio Project')
    const takenTitles = new Set((projectListRef.current || []).map(item => String(item.title || '').trim()))
    let nextTitle = baseTitle
    if (takenTitles.has(nextTitle)) {
      let suffix = 2
      while (takenTitles.has(`${baseTitle} ${suffix}`)) suffix += 1
      nextTitle = `${baseTitle} ${suffix}`
    }
    const created = await activateNewProject(() => api.createProject(nextTitle))
    createCooldownUntilRef.current = nowMs() + 400
    if (!created) return false
    showProjectNotice(t('Created project: {title}', { title: created.title }))
    return true
  }, [activateNewProject, desktopHasUnsavedChanges, showProjectNotice, t])

  const createBuiltinTemplateById = useCallback((templateId: string) => {
    const template = builtinTemplates.find(item => item.id === templateId)
    const title = template ? builtinTemplateName(template, locale) : undefined
    return activateNewProject(() => createBuiltinTemplateProject(templateId, title))
  }, [activateNewProject, builtinTemplates, createBuiltinTemplateProject, locale])

  const completeFirstRunWelcome = useCallback(() => {
    safeStorageSet(FIRST_RUN_WELCOME_DISMISSED_KEY, '1')
    setFirstRunWelcomeOpen(false)
    setFirstRunBusy('')
    setFirstRunError('')
  }, [])

  const finishFirstRunAction = useCallback(async (kind: string, loader: () => Promise<Project | null>) => {
    setFirstRunBusy(kind)
    setFirstRunError('')
    try {
      const created = await loader()
      if (!created) throw new Error(t('Unable to create the selected project'))
      completeFirstRunWelcome()
    } catch (error: any) {
      setFirstRunBusy('')
      setFirstRunError(error?.message || t('Unable to create the selected project'))
    }
  }, [completeFirstRunWelcome, t])

  const startFirstRunBlank = useCallback(() => {
    void finishFirstRunAction('blank', async () => {
      if (isBlankDefaultProject(projectRef.current)) return projectRef.current
      return activateNewProject(() => api.createProject(tr('Untitled BDF Studio Project')))
    })
  }, [activateNewProject, finishFirstRunAction])

  const startFirstRunFlash = useCallback(() => {
    void (async () => {
      let ok = false
      await finishFirstRunAction('flash', async () => {
        const active = isBlankDefaultProject(projectRef.current)
          ? projectRef.current
          : await activateNewProject(() => api.createProject(tr('Untitled BDF Studio Project')))
        if (active) ok = true
        return active
      })
      if (ok) setFlashPanelOpen(true)
    })()
  }, [activateNewProject, finishFirstRunAction])

  const startFirstRunTemplate = useCallback((templateId: string) => {
    const template = builtinTemplates.find(item => item.id === templateId)
    const title = template ? builtinTemplateName(template, locale) : undefined
    void finishFirstRunAction(templateId, () => activateNewProject(() => createBuiltinTemplateProject(templateId, title)))
  }, [activateNewProject, builtinTemplates, createBuiltinTemplateProject, finishFirstRunAction, locale])


  const duplicateProjectById = useCallback(async (projectId?: string) => {
    const sourceId = projectId || projectRef.current?.id
    if (!sourceId) return
    if (!beginProjectTransition()) return
    const transitionSeq = ++projectTransitionSeqRef.current
    try {
      if (!(await ensureSavedBeforeProjectTransition(transitionSeq))) return
      stopPlaybackForProjectSwitch()
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      const epoch = ++activeProjectEpochRef.current
      saveVersion.current += 1
      const next = await api.duplicateProject(sourceId)
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      const list = await api.listProjects()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      setProjectList(list)
      setProjectRef(next)
      markCleanServerSnapshot(next)
      applyLoopFromProject(next)
      setSelectedTrackId(next.tracks[0]?.id)
      setPlayheadTicks(0); setClipEditorAnchorTicks(0)
      setSourceAudio(''); setSourceClipId(undefined)
      lastDirectEdit.current = { key: '', time: 0 }
      setPast([]); setFuture([])
    } catch (e: any) {
      if (projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
    } finally {
      endProjectTransition()
    }
  }, [ensureSavedBeforeProjectTransition, stopPlaybackForProjectSwitch, setProjectRef, applyLoopFromProject, markCleanServerSnapshot, beginProjectTransition, endProjectTransition])

  const instantiateTemplateById = useCallback(async (templateId: string) => {
    if (!beginProjectTransition()) return
    const transitionSeq = ++projectTransitionSeqRef.current
    try {
      if (!(await ensureSavedBeforeProjectTransition(transitionSeq))) return
      stopPlaybackForProjectSwitch()
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      const epoch = ++activeProjectEpochRef.current
      saveVersion.current += 1
      const next = await api.instantiateTemplate(templateId)
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      const list = await api.listProjects()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      setProjectList(list)
      setProjectRef(next)
      markCleanServerSnapshot(next)
      applyLoopFromProject(next)
      setSelectedTrackId(next.tracks[0]?.id)
      setSelectedMidiClipId(undefined)
      setSelectedVocalClipId(undefined)
      setAudioEditorOpen(false)
      lastDirectEdit.current = { key: '', time: 0 }
      setPlayheadTicks(0); setClipEditorAnchorTicks(0); setPast([]); setFuture([])
      setSourceAudio('')
      setSourceClipId(undefined)
    } catch (e: any) {
      if (projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
    } finally {
      endProjectTransition()
    }
  }, [stopPlaybackForProjectSwitch, setProjectRef, applyLoopFromProject, markCleanServerSnapshot, beginProjectTransition, endProjectTransition])

  const deleteProjectById = useCallback(async (projectId?: string) => {
    const current = projectRef.current
    const targetId = projectId || current?.id
    if (!targetId) return
    const targetTitle = targetId === current?.id ? current.title : (projectList.find(item => item.id === targetId)?.title || targetId)
    if (!(await dawConfirm(tr('Delete project “{title}”? This cannot be undone.', { title: targetTitle }), { danger: true }))) return
    const deletingActive = targetId === projectRef.current?.id
    const transitionSeq = deletingActive ? ++projectTransitionSeqRef.current : projectTransitionSeqRef.current
    let epoch = activeProjectEpochRef.current
    try {
      if (deletingActive) {
        stopPlaybackForProjectSwitch()
        if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
        clearTransactionState()
        epoch = ++activeProjectEpochRef.current
        saveVersion.current += 1
        locallyDeletingProjectId.current = targetId
      }
      await api.deleteProject(targetId)
      let list = await api.listProjects()
      if (!deletingActive) {
        setProjectList(list)
        return
      }
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      let next: Project
      const loadable = list.filter(item => !item.corrupt && item.openable !== false)
      if (loadable.length) next = await api.getProject(loadable[0].id)
      else {
        next = await api.createProject(tr('Untitled BDF Studio Project'))
        list = await api.listProjects()
      }
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      setProjectList(list)
      setProjectRef(next)
      markCleanServerSnapshot(next)
      applyLoopFromProject(next)
      setSelectedTrackId(next.tracks[0]?.id)
      setSelectedMidiClipId(undefined)
      setSelectedVocalClipId(undefined)
      setAudioEditorOpen(false)
      lastDirectEdit.current = { key: '', time: 0 }
      setPlayheadTicks(0); setClipEditorAnchorTicks(0); setPast([]); setFuture([])
      setSourceAudio(''); setSourceClipId(undefined)
    } catch (e: any) {
      if (!deletingActive || projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
    } finally {
      if (deletingActive && locallyDeletingProjectId.current === targetId) locallyDeletingProjectId.current = null
    }
  }, [projectList, stopPlaybackForProjectSwitch, setProjectRef, applyLoopFromProject, markCleanServerSnapshot])

  const setArrangementLoop = useCallback((range: { start: number; end: number } | null) => {
    if (range && range.end > range.start) {
      setLoopRange(range)
      setLoopEnabled(true)
      persistLoopState(range, true)
    } else {
      setLoopRange(null)
      setLoopEnabled(false)
      persistLoopState(null, false)
    }
  }, [persistLoopState])

  const toggleLoop = useCallback(() => {
    const existing = loopRangeRef.current
    if (existing && existing.end > existing.start) {
      const enabled = !loopEnabledRef.current
      setLoopEnabled(enabled)
      persistLoopState(existing, enabled)
      return
    }
    const current = projectRef.current
    if (!current) return
    const span = barTicks(current, playheadTicks)
    const start = ticksForBar(current, barForTick(current, playheadTicks))
    const range = { start, end: start + span }
    setLoopRange(range)
    setLoopEnabled(true)
    persistLoopState(range, true)
  }, [playheadTicks, persistLoopState])

  const updateProjectOrganization = useCallback(async (projectId: string, patch: { pinned?: boolean; tags?: string[]; folders?: string[] }) => {
    try {
      const updated = await api.updateProjectOrganization(projectId, patch)
      setProjectList(await api.listProjects())
      const current = projectRef.current
      if (current?.id === projectId) {
        const nextMetadata = { ...(current.metadata || {}) }
        for (const key of ['pinned', 'tags', 'folders'] as const) {
          if (key in patch) {
            if (updated.metadata && key in updated.metadata) nextMetadata[key] = updated.metadata[key]
            else delete nextMetadata[key]
          }
        }
        setProjectRef({ ...current, metadata: nextMetadata })
      }
    } catch (e: any) { setError(e.message || String(e)) }
  }, [setProjectRef])

  const refreshAudioInputDevices = useCallback(async () => {
    if (!navigator.mediaDevices?.enumerateDevices) {
      setAudioInputDevices([])
      return
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices()
      setAudioInputDevices(devices.filter(device => device.kind === 'audioinput' && device.deviceId))
    } catch {
      setAudioInputDevices([])
    }
  }, [])

  useEffect(() => {
    void refreshAudioInputDevices()
    const onDeviceChange = () => void refreshAudioInputDevices()
    navigator.mediaDevices?.addEventListener?.('devicechange', onDeviceChange)
    return () => navigator.mediaDevices?.removeEventListener?.('devicechange', onDeviceChange)
  }, [refreshAudioInputDevices])

  const audioInputForTrack = useCallback((trackId?: string) => {
    if (!trackId) return ''
    const inputs = projectRef.current?.metadata?.audio_inputs
    return inputs && typeof inputs === 'object' ? String(inputs[trackId] || '') : ''
  }, [])

  const setTrackAudioInput = useCallback((trackId: string, deviceId: string) => {
    stopInputMonitor(trackId)
    updateProject(next => {
      const metadata = { ...(next.metadata || {}) }
      const inputs = { ...((metadata.audio_inputs && typeof metadata.audio_inputs === 'object') ? metadata.audio_inputs : {}) }
      if (deviceId) inputs[trackId] = deviceId
      else delete inputs[trackId]
      if (Object.keys(inputs).length) metadata.audio_inputs = inputs
      else delete metadata.audio_inputs
      next.metadata = metadata
    }, false)
  }, [updateProject])


  const audioInputChannelForTrack = useCallback((trackId?: string) => {
    if (!trackId) return 0
    const channels = projectRef.current?.metadata?.audio_input_channels
    const value = channels && typeof channels === 'object' ? Number(channels[trackId] || 0) : 0
    return Number.isInteger(value) && value >= 1 && value <= 64 ? value : 0
  }, [])

  const setTrackAudioInputChannel = useCallback((trackId: string, channel: number) => {
    stopInputMonitor(trackId)
    const normalized = Number.isInteger(channel) && channel >= 1 && channel <= 64 ? channel : 0
    updateProject(next => {
      const metadata = { ...(next.metadata || {}) }
      const channels = { ...((metadata.audio_input_channels && typeof metadata.audio_input_channels === 'object') ? metadata.audio_input_channels : {}) }
      if (normalized) channels[trackId] = normalized
      else delete channels[trackId]
      if (Object.keys(channels).length) metadata.audio_input_channels = channels
      else delete metadata.audio_input_channels
      next.metadata = metadata
    }, false)
  }, [updateProject])

  const stopInputMonitor = useCallback((trackId: string) => {
    inputMonitorRequestsRef.current.set(trackId, (inputMonitorRequestsRef.current.get(trackId) || 0) + 1)
    inputMonitorEffectSeqRef.current.delete(trackId)
    const graph = inputMonitorGraphsRef.current.get(trackId)
    if (graph) {
      inputMonitorGraphsRef.current.delete(trackId)
      unregisterCompressorMeters(graph.meterOwner)
      graph.stream.getTracks().forEach(track => track.stop())
      try { graph.source.disconnect() } catch {}
      graph.inputRoutingNodes.forEach(node => { try { node.disconnect() } catch {} })
      graph.effectNodes.forEach(node => { try { node.disconnect() } catch {} })
      try { graph.gain.disconnect() } catch {}
      try { graph.panner.disconnect() } catch {}
      try { graph.analyser.disconnect() } catch {}
    }
    setInputMonitorStates(current => ({ ...current, [trackId]: { active: false, error: '' } }))
  }, [])

  const toggleInputMonitor = useCallback((trackId: string) => {
    const existing = inputMonitorGraphsRef.current.get(trackId)
    if (existing) {
      stopInputMonitor(trackId)
      return
    }
    const track = projectRef.current?.tracks.find(item => item.id === trackId)
    if (!isAudioInputTrack(track)) {
      setInputMonitorStates(current => ({ ...current, [trackId]: { active: false, error: 'Input monitoring is only available on audio/accompaniment tracks' } }))
      return
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      setInputMonitorStates(current => ({ ...current, [trackId]: { active: false, error: 'This browser does not expose audio input devices' } }))
      return
    }
    const requestId = (inputMonitorRequestsRef.current.get(trackId) || 0) + 1
    inputMonitorRequestsRef.current.set(trackId, requestId)
    setInputMonitorStates(current => ({ ...current, [trackId]: { active: false, error: '' } }))
    void (async () => {
      let stream: MediaStream | null = null
      let source: MediaStreamAudioSourceNode | null = null
      const inputRoutingNodes: AudioNode[] = []
      const effectNodes: AudioNode[] = []
      let meterOwner: object | null = null
      let gain: GainNode | null = null
      let panner: StereoPannerNode | null = null
      let analyser: AnalyserNode | null = null
      try {
        const constraints: MediaTrackConstraints = { echoCancellation: false, noiseSuppression: false, autoGainControl: false }
        const requestedChannel = audioInputChannelForTrack(trackId)
        if (requestedChannel) constraints.channelCount = { ideal: Math.max(2, requestedChannel) }
        const deviceId = audioInputForTrack(trackId)
        if (deviceId) constraints.deviceId = { exact: deviceId }
        stream = await navigator.mediaDevices.getUserMedia({ audio: constraints })
        if (inputMonitorRequestsRef.current.get(trackId) !== requestId || inputMonitorGraphsRef.current.has(trackId)) {
          stream.getTracks().forEach(item => item.stop())
          return
        }
        const ctx = playbackContext()
        const contextRunning = await ensurePlaybackContextRunning(ctx)
        if (!contextRunning) {
          stream.getTracks().forEach(item => item.stop())
          if (inputMonitorRequestsRef.current.get(trackId) === requestId) {
            setInputMonitorStates(current => ({ ...current, [trackId]: { active: false, error: tr('Audio playback context could not be resumed for input monitoring.') } }))
          }
          return
        }
        let latestProject = projectRef.current
        let latestTrack = latestProject?.tracks.find(item => item.id === trackId)
        if (!latestTrack) {
          stream.getTracks().forEach(item => item.stop())
          return
        }
        const needsLimiterWorklet = (latestTrack.effects || []).some(effect => effect.type === 'master_limiter' && effect.active && !effect.bypassed)
        if (needsLimiterWorklet) {
          await ensureLimiterWorklet(ctx)
        }
        latestProject = projectRef.current
        latestTrack = latestProject?.tracks.find(item => item.id === trackId)
        if (!latestTrack || inputMonitorRequestsRef.current.get(trackId) !== requestId || inputMonitorGraphsRef.current.has(trackId) || ctx.state === 'closed' || ctx !== sharedPlaybackContext) {
          stream.getTracks().forEach(item => item.stop())
          return
        }
        source = ctx.createMediaStreamSource(stream)
        let chainInput: AudioNode = source
        if (requestedChannel) {
          const settingsChannels = Number(stream.getAudioTracks()[0]?.getSettings?.().channelCount || 0)
          const availableChannels = settingsChannels > 0 ? settingsChannels : source.channelCount
          if (availableChannels < requestedChannel) {
            throw new Error(tr('Input channel {channel} is unavailable; this device exposes {count} channels', { channel: requestedChannel, count: availableChannels || 0 }))
          }
          const splitter = ctx.createChannelSplitter(Math.max(requestedChannel, availableChannels))
          const merger = ctx.createChannelMerger(1)
          source.connect(splitter)
          splitter.connect(merger, requestedChannel - 1, 0)
          inputRoutingNodes.push(splitter, merger)
          chainInput = merger
        }
        gain = ctx.createGain()
        gain.gain.value = 1
        analyser = ctx.createAnalyser()
        analyser.fftSize = 512
        panner = ctx.createStereoPanner()
        panner.pan.value = latestTrack.pan
        const currentProject = latestProject
        const soloed = Boolean(currentProject?.tracks.some(item => item.solo) || currentProject?.video_track?.solo)
        const audible = !latestTrack.mute && (!soloed || latestTrack.solo)
        gain.gain.value = audible && currentProject ? latestTrack.volume * projectMasterVolume(currentProject) : 0
        meterOwner = {}
        effectChainTail(ctx, chainInput, latestTrack.effects, effectNodes, meterOwner, Math.max(0, maxTrackEffectLatencySeconds(currentProject, ctx.sampleRate) - effectChainLatencySeconds(latestTrack.effects, ctx.sampleRate))).connect(gain)
        gain.connect(panner).connect(analyser)
        analyser.connect(ctx.destination)
        inputMonitorGraphsRef.current.set(trackId, { ctx, stream, source, chainInput, inputRoutingNodes, gain, panner, analyser, effectNodes, effectSignature: JSON.stringify((currentProject?.tracks || []).map(item => item.effects || [])), meterOwner })
        stream.getAudioTracks().forEach(item => item.addEventListener('ended', () => stopInputMonitor(trackId)))
        setInputMonitorStates(current => ({ ...current, [trackId]: { active: true, error: '' } }))
      } catch (error: any) {
        if (meterOwner) {
          try { unregisterCompressorMeters(meterOwner) } catch {}
        }
        for (const node of [source, ...inputRoutingNodes, ...effectNodes, gain, panner, analyser]) {
          try { node?.disconnect() } catch {}
        }
        stream?.getTracks().forEach(item => item.stop())
        if (inputMonitorRequestsRef.current.get(trackId) === requestId) {
          setInputMonitorStates(current => ({ ...current, [trackId]: { active: false, error: error?.message || String(error) } }))
        }
      }
    })()
  }, [audioInputChannelForTrack, audioInputForTrack, stopInputMonitor])

  useEffect(() => {
    const current = project
    if (!current) return
    const ctx = inputMonitorGraphsRef.current.size ? playbackContext() : playback.current.ctx
    const soloed = current.tracks.some(track => track.solo) || Boolean(current.video_track?.solo)
    for (const [trackId, graph] of Array.from(inputMonitorGraphsRef.current.entries())) {
      if (ctx && (graph.ctx !== ctx || graph.ctx.state === 'closed')) {
        stopInputMonitor(trackId)
        continue
      }
      const track = current.tracks.find(item => item.id === trackId)
      if (!track) continue
      if (ctx) {
        const signature = JSON.stringify(current.tracks.map(item => item.effects || []))
        if (signature !== graph.effectSignature && signature !== graph.failedEffectSignature) {
          const effectSeq = (inputMonitorEffectSeqRef.current.get(trackId) || 0) + 1
          inputMonitorEffectSeqRef.current.set(trackId, effectSeq)
          const rebuildMonitorEffects = (targetProject: Project, targetTrack: Track) => {
            if (inputMonitorGraphsRef.current.get(trackId) !== graph || graph.ctx !== ctx || ctx.state === 'closed') return
            const nextSignature = JSON.stringify(targetProject.tracks.map(item => item.effects || []))
            unregisterCompressorMeters(graph.meterOwner)
            try { graph.chainInput.disconnect() } catch {}
            graph.effectNodes.forEach(node => { try { node.disconnect() } catch {} })
            const effectNodes: AudioNode[] = []
            try {
              effectChainTail(ctx, graph.chainInput, targetTrack.effects, effectNodes, graph.meterOwner, Math.max(0, maxTrackEffectLatencySeconds(targetProject, ctx.sampleRate) - effectChainLatencySeconds(targetTrack.effects, ctx.sampleRate))).connect(graph.gain)
              graph.effectNodes = effectNodes
              graph.effectSignature = nextSignature
              graph.failedEffectSignature = undefined
              setInputMonitorStates(prev => (
                prev[trackId]?.active && prev[trackId]?.error
                  ? { ...prev, [trackId]: { active: true, error: '' } }
                  : prev
              ))
            } catch (error: any) {
              try { unregisterCompressorMeters(graph.meterOwner) } catch {}
              try { graph.chainInput.disconnect() } catch {}
              effectNodes.forEach(node => { try { node.disconnect() } catch {} })
              graph.effectNodes = []
              graph.effectSignature = ''
              graph.failedEffectSignature = nextSignature
              const active = inputMonitorGraphsRef.current.has(trackId)
              const nextError = error?.message || String(error)
              setInputMonitorStates(prev => (
                prev[trackId]?.active === active && prev[trackId]?.error === nextError
                  ? prev
                  : { ...prev, [trackId]: { active, error: nextError } }
              ))
            }
          }
          const needsLimiterWorklet = (track.effects || []).some(effect => effect.type === 'master_limiter' && effect.active && !effect.bypassed)
          if (needsLimiterWorklet) {
            void ensureLimiterWorklet(ctx).then(() => {
              if (inputMonitorEffectSeqRef.current.get(trackId) !== effectSeq) return
              const latestProject = projectRef.current
              const latestTrack = latestProject?.tracks.find(item => item.id === trackId)
              if (!latestProject || !latestTrack) return
              rebuildMonitorEffects(latestProject, latestTrack)
            }).catch((error: any) => {
              if (inputMonitorEffectSeqRef.current.get(trackId) !== effectSeq) return
              graph.failedEffectSignature = signature
              const active = inputMonitorGraphsRef.current.has(trackId)
              const nextError = error?.message || String(error)
              setInputMonitorStates(prev => (
                prev[trackId]?.active === active && prev[trackId]?.error === nextError
                  ? prev
                  : { ...prev, [trackId]: { active, error: nextError } }
              ))
            })
          } else {
            rebuildMonitorEffects(current, track)
          }
        } else if (signature === graph.effectSignature && graph.failedEffectSignature) {
          graph.failedEffectSignature = undefined
          setInputMonitorStates(prev => (
            prev[trackId]?.active && prev[trackId]?.error
              ? { ...prev, [trackId]: { active: true, error: '' } }
              : prev
          ))
        }
      }
      const audible = !track.mute && (!soloed || track.solo)
      const gainValue = audible ? track.volume * projectMasterVolume(current) : 0
      if (ctx) {
        graph.gain.gain.setTargetAtTime(gainValue, ctx.currentTime, 0.02)
        graph.panner.pan.setTargetAtTime(track.pan, ctx.currentTime, 0.02)
      } else {
        graph.gain.gain.value = gainValue
        graph.panner.pan.value = track.pan
      }
    }
  }, [project, inputMonitorStates, stopInputMonitor])

  useEffect(() => {
    const activeIds = Object.entries(inputMonitorStates).filter(([, state]) => state.active).map(([trackId]) => trackId)
    for (const trackId of activeIds) {
      if (!project?.tracks.some(track => track.id === trackId && isAudioInputTrack(track))) stopInputMonitor(trackId)
    }
  }, [project?.id, project?.tracks, inputMonitorStates, stopInputMonitor])

  useEffect(() => () => {
    for (const trackId of Array.from(inputMonitorGraphsRef.current.keys())) stopInputMonitor(trackId)
  }, [stopInputMonitor])

  useEffect(() => () => {
    stopPlaybackAudioRef.current()
    cancelAnimationFrame(playback.current.raf)
    if (playbackRecoveryTimer.current !== null) {
      window.clearTimeout(playbackRecoveryTimer.current)
      playbackRecoveryTimer.current = null
    }
    if (playbackRebuildTimer.current !== null) {
      window.clearTimeout(playbackRebuildTimer.current)
      playbackRebuildTimer.current = null
    }
    if (saveTimer.current !== null) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
  }, [])

  const selectedTrack = project?.tracks.find(t => t.id === selectedTrackId) || project?.tracks[0]
  const selectedMidiClips = (selectedTrack?.type === 'midi' || selectedTrack?.type === 'ai_instrument') ? (selectedTrack.midi_clips || []) : []
  const explicitMidiClip = selectedMidiClipAnchorTicks === clipEditorAnchorTicks
    ? selectedMidiClips.find(clip => clip.id === selectedMidiClipId)
    : undefined
  const selectedVocalClips = selectedTrack?.type === 'vocal' ? (selectedTrack.vocal_clips || []) : []
  const explicitVocalClip = selectedVocalClipAnchorTicks === clipEditorAnchorTicks
    ? selectedVocalClips.find(clip => clip.id === selectedVocalClipId)
    : undefined

  type ClipEditorCandidate = { kind: 'audio' | 'midi' | 'vocal'; track: Track; clip: any; clipId: string; trackIndex: number; clipIndex: number }
  const frozenAudioClipId = (track: Track) => (
    project && frozenTrackIsFresh(project, track) ? track.frozen?.audio_clip_id : undefined
  )
  const resolveClipEditorCandidate = (kind: 'audio' | 'midi' | 'vocal', trackId: string, clipId: string): ClipEditorCandidate | undefined => {
    const trackIndex = project?.tracks.findIndex(item => item.id === trackId) ?? -1
    const track = trackIndex >= 0 ? project?.tracks[trackIndex] : undefined
    if (!track) return undefined
    if (kind === 'audio') {
      const isAudioTrack = track.type === 'audio' || track.type === 'accompaniment'
      const isFreshFrozenClip = Boolean(frozenAudioClipId(track) && frozenAudioClipId(track) === clipId)
      if (!isAudioTrack && !isFreshFrozenClip) return undefined
      const clipIndex = (track.clips || []).findIndex(item => item.id === clipId)
      const clip = clipIndex >= 0 ? (track.clips || [])[clipIndex] : undefined
      return clip ? { kind, track, clip, clipId: clip.id, trackIndex, clipIndex } : undefined
    }
    if (kind === 'midi') {
      if (track.type !== 'midi' && track.type !== 'ai_instrument') return undefined
      const clipIndex = (track.midi_clips || []).findIndex(item => item.id === clipId)
      const clip = (track.midi_clips || [])[clipIndex]
      return clip ? { kind, track, clip, clipId: clip.id, trackIndex, clipIndex } : undefined
    }
    if (track.type !== 'vocal') return undefined
    const clipIndex = (track.vocal_clips || []).findIndex(item => item.id === clipId)
    const clip = (track.vocal_clips || [])[clipIndex]
    return clip ? { kind, track, clip, clipId: clip.id, trackIndex, clipIndex } : undefined
  }
  const rememberClipEditorCandidate = (kind: 'audio' | 'midi' | 'vocal', trackId: string, clipId: string, anchorTicks = clipEditorAnchorTicks) => {
    setClipEditorPinnedCandidates(items => [
      { kind, trackId, clipId, anchorTicks },
      ...items.filter(item => !(item.anchorTicks === anchorTicks && item.kind === kind && item.trackId === trackId && item.clipId === clipId)),
    ].slice(0, 24))
  }
  const clipEditorCandidates: ClipEditorCandidate[] = []
  ;(project?.tracks || []).forEach((track, trackIndex) => {
    const hit = (start: number, duration: number) => clipEditorAnchorTicks >= start && clipEditorAnchorTicks < start + duration
    const isAudioTrack = track.type === 'audio' || track.type === 'accompaniment'
    const freshFrozenClipId = frozenAudioClipId(track)
    if (isAudioTrack || freshFrozenClipId) {
      ;(track.clips || []).forEach((clip, clipIndex) => {
        const eligibleAudio = isAudioTrack || clip.id === freshFrozenClipId
        if (eligibleAudio && hit(clip.start_ticks, clip.duration_ticks || 0)) {
          clipEditorCandidates.push({ kind: 'audio', track, clip, clipId: clip.id, trackIndex, clipIndex })
        }
      })
    } else if (track.type === 'midi' || track.type === 'ai_instrument') {
      ;(track.midi_clips || []).forEach((clip, clipIndex) => {
        if (hit(clip.start_ticks, clip.duration_ticks)) clipEditorCandidates.push({ kind: 'midi', track, clip, clipId: clip.id, trackIndex, clipIndex })
      })
    } else if (track.type === 'vocal') {
      ;(track.vocal_clips || []).forEach((clip, clipIndex) => {
        if (hit(clip.start_ticks, clip.duration_ticks)) clipEditorCandidates.push({ kind: 'vocal', track, clip, clipId: clip.id, trackIndex, clipIndex })
      })
    }
  })
  clipEditorCandidates.sort((a, b) => a.trackIndex - b.trackIndex || b.clipIndex - a.clipIndex)
  const cycleCandidate = clipEditorCycleOverride && clipEditorCycleOverride.anchorTicks === clipEditorAnchorTicks
    ? resolveClipEditorCandidate(clipEditorCycleOverride.kind, clipEditorCycleOverride.trackId, clipEditorCycleOverride.clipId)
    : undefined
  const explicitScoreCandidate = explicitMidiClip && selectedTrack
    ? { kind: 'midi' as const, track: selectedTrack, clip: explicitMidiClip, clipId: explicitMidiClip.id, trackIndex: project?.tracks.indexOf(selectedTrack) || 0, clipIndex: selectedMidiClips.indexOf(explicitMidiClip) }
    : explicitVocalClip && selectedTrack
      ? { kind: 'vocal' as const, track: selectedTrack, clip: explicitVocalClip, clipId: explicitVocalClip.id, trackIndex: project?.tracks.indexOf(selectedTrack) || 0, clipIndex: selectedVocalClips.indexOf(explicitVocalClip) }
      : undefined
  const explicitAudioCandidate = audioEditorOpen && audioEditorOwner && audioEditorOwner.anchorTicks === clipEditorAnchorTicks
    ? resolveClipEditorCandidate('audio', audioEditorOwner.trackId, audioEditorOwner.clipId)
    : undefined
  const pinnedExplicitCandidates: ClipEditorCandidate[] = []
  for (const pinned of clipEditorPinnedCandidates) {
    if (pinned.anchorTicks !== clipEditorAnchorTicks) continue
    const resolved = resolveClipEditorCandidate(pinned.kind, pinned.trackId, pinned.clipId)
    if (resolved) pinnedExplicitCandidates.push(resolved)
  }
  const selectedTrackHit = clipEditorCandidates.find(candidate => candidate.track.id === selectedTrack?.id)
  const selectedScoreTrack = selectedTrack?.type === 'vocal' || selectedTrack?.type === 'midi' || selectedTrack?.type === 'ai_instrument'
  const clipEditorWinner = cycleCandidate || explicitScoreCandidate || explicitAudioCandidate || selectedTrackHit || (selectedScoreTrack ? undefined : clipEditorCandidates[0])
  const clipEditorTrack = clipEditorWinner?.track || selectedTrack
  const clipEditorOwnerCandidates: ClipEditorCandidate[] = []
  const addOwnerCandidate = (candidate: ClipEditorCandidate | undefined) => {
    if (candidate && !clipEditorOwnerCandidates.some(item => item.kind === candidate.kind && item.track.id === candidate.track.id && item.clipId === candidate.clipId)) {
      clipEditorOwnerCandidates.push(candidate)
    }
  }
  for (const candidate of [explicitScoreCandidate, explicitAudioCandidate, ...pinnedExplicitCandidates]) {
    if (candidate && !clipEditorCandidates.some(item => item.kind === candidate.kind && item.track.id === candidate.track.id && item.clipId === candidate.clipId)) {
      addOwnerCandidate(candidate)
    }
  }
  clipEditorCandidates.forEach(addOwnerCandidate)
  if (clipEditorWinner && !clipEditorOwnerCandidates.some(candidate => candidate.kind === clipEditorWinner.kind && candidate.track.id === clipEditorWinner.track.id && candidate.clipId === clipEditorWinner.clipId)) {
    clipEditorOwnerCandidates.unshift(clipEditorWinner)
  }
  const clipEditorWinnerIndex = clipEditorWinner ? clipEditorOwnerCandidates.findIndex(candidate => candidate.kind === clipEditorWinner.kind && candidate.track.id === clipEditorWinner.track.id && candidate.clipId === clipEditorWinner.clipId) : -1
  const cycleClipEditorWinner = () => {
    if (clipEditorOwnerCandidates.length < 2) return
    const next = clipEditorOwnerCandidates[(clipEditorWinnerIndex + 1) % clipEditorOwnerCandidates.length]
    setClipEditorCycleOverride({ kind: next.kind, trackId: next.track.id, clipId: next.clipId, anchorTicks: clipEditorAnchorTicks })
    setClipEditorWinnerRevision(value => value + 1)
    if (next.kind === 'audio') setAudioEditorToggleRequest({ trackId: next.track.id, clipId: next.clipId, nonce: Date.now() })
  }

  const editorMidiClips = (clipEditorTrack?.type === 'midi' || clipEditorTrack?.type === 'ai_instrument') ? (clipEditorTrack.midi_clips || []) : []
  const markerMidiClip = editorMidiClips.find(clip => clipEditorAnchorTicks >= clip.start_ticks && clipEditorAnchorTicks < clip.start_ticks + clip.duration_ticks)
  const activeMidiClip = clipEditorWinner?.kind === 'midi' ? clipEditorWinner.clip : explicitMidiClip || markerMidiClip
  const editorVocalClips = clipEditorTrack?.type === 'vocal' ? (clipEditorTrack.vocal_clips || []) : []
  const markerVocalClip = editorVocalClips.find(clip => clipEditorAnchorTicks >= clip.start_ticks && clipEditorAnchorTicks < clip.start_ticks + clip.duration_ticks)
  const playbackAnchor = Math.max(0, Math.round(playheadTicks))
  const playbackVocalClip = (playing && clipEditorTrack?.type === 'vocal')
    ? editorVocalClips.find(clip => playbackAnchor >= clip.start_ticks && playbackAnchor < clip.start_ticks + clip.duration_ticks)
    : undefined
  if (playing && clipEditorTrack?.type === 'vocal') {
    if (playbackVocalClip) lastPlayedVocalClipIdRef.current = playbackVocalClip.id
  } else {
    lastPlayedVocalClipIdRef.current = undefined
  }
  const stickyPlayedVocalClip = (playing && lastPlayedVocalClipIdRef.current)
    ? editorVocalClips.find(clip => clip.id === lastPlayedVocalClipIdRef.current)
    : undefined
  const baseActiveVocalClip = clipEditorWinner?.kind === 'vocal'
    ? clipEditorWinner.clip
    : explicitVocalClip || markerVocalClip || editorVocalClips[0]
  const activeVocalClip = playing
    ? (playbackVocalClip || stickyPlayedVocalClip || baseActiveVocalClip)
    : baseActiveVocalClip

  const markerAudioTarget = clipEditorWinner?.kind === 'audio' ? { track: clipEditorWinner.track, clip: clipEditorWinner.clip as AudioClip } : undefined
  const markerAudioClip = markerAudioTarget?.clip
  const scoreEditorKind = clipEditorWinner
    ? (clipEditorWinner.kind === 'vocal' ? 'vocal' : clipEditorWinner.kind === 'midi' ? 'midi' : null)
    : clipEditorTrack?.type === 'vocal' ? 'vocal' : (clipEditorTrack?.type === 'midi' || clipEditorTrack?.type === 'ai_instrument') ? 'midi' : null
  const contextualClipEditorVisible = clipEditorVisible && Boolean(scoreEditorKind)
  const recordingArmTrack = project?.tracks.find(t => t.id === firstSelectedTrackId) || selectedTrack

  function midiMonitorTargetTrack(): Track | undefined {
    const current = projectRef.current
    if (!current) return undefined
    const session = midiSessionRef.current
    if (session) {
      const sessionTrack = current.tracks.find(track => track.id === session.trackId)
      return isMidiCapableTrack(sessionTrack) ? sessionTrack : undefined
    }
    const preferredId = firstSelectedTrackIdRef.current || selectedTrackIdRef.current
    if (preferredId) {
      const preferred = current.tracks.find(track => track.id === preferredId)
      return isMidiCapableTrack(preferred) ? preferred : undefined
    }
    return current.tracks.find(track => isMidiCapableTrack(track))
  }

  function midiMonitorAudible(project: Project, track: Track): boolean {
    const soloed = project.tracks.some(item => item.solo) || Boolean(project.video_track?.solo)
    return !track.mute && (!soloed || track.solo)
  }

  function stopMonitoredMidiNote(key: string, release = true) {
    const note = midiMonitorNotesRef.current.get(key)
    if (!note) return
    midiMonitorNotesRef.current.delete(key)
    const now = note.envelope.context.currentTime
    try {
      note.envelope.gain.cancelScheduledValues(now)
      if (release) note.envelope.gain.setTargetAtTime(0.0001, now, 0.018)
      else note.envelope.gain.value = 0.0001
      for (const osc of note.oscillators) osc.stop(now + (release ? 0.07 : 0.005))
    } catch {}
    window.setTimeout(() => {
      note.oscillators.forEach(osc => { try { osc.disconnect() } catch {} })
      ;[note.envelope, note.audibility, note.filter, note.panner].forEach(node => { try { node.disconnect() } catch {} })
    }, release ? 110 : 20)
  }

  function stopMonitoredMidiPitch(pitch: number, sourceInputId: string | null = null) {
    for (const [key, note] of Array.from(midiMonitorNotesRef.current.entries())) {
      if (note.pitch === pitch && note.sourceInputId === sourceInputId) stopMonitoredMidiNote(key)
    }
  }

  function monitorMidiNoteOn(pitch: number, velocity: number, sourceInputId: string | null) {
    const project = projectRef.current
    const track = midiMonitorTargetTrack()
    if (!project || !track || !isMidiCapableTrack(track) || track.midi_monitor_enabled === false) return
    const key = `${track.id}:${pitch}`
    if (track.type === 'vocal' && (track.midi_input_mode || 'monophonic') !== 'polyphonic') {
      for (const [otherKey, other] of Array.from(midiMonitorNotesRef.current.entries())) {
        if (other.trackId === track.id && other.pitch !== pitch) stopMonitoredMidiNote(otherKey)
      }
    }
    stopMonitoredMidiNote(key, false)
    const ctx = playbackContext()
    const frequency = 440 * Math.pow(2, (pitch - 69) / 12)
    const fundamental = ctx.createOscillator()
    fundamental.type = 'triangle'
    fundamental.frequency.value = frequency
    const octave = ctx.createOscillator()
    octave.type = 'sine'
    octave.frequency.value = frequency * 2
    const fundamentalGain = ctx.createGain()
    fundamentalGain.gain.value = 0.72
    const octaveGain = ctx.createGain()
    octaveGain.gain.value = 0.22
    const envelope = ctx.createGain()
    const audibility = ctx.createGain()
    const filter = ctx.createBiquadFilter()
    filter.type = 'lowpass'
    filter.frequency.value = 5200
    filter.Q.value = 0.4
    const panner = ctx.createStereoPanner()
    panner.pan.value = Math.max(-1, Math.min(1, track.pan || 0))
    const velocityGain = Math.max(0.025, Math.min(1, velocity / 127)) * 0.16
    const now = ctx.currentTime
    envelope.gain.setValueAtTime(0.0001, now)
    envelope.gain.exponentialRampToValueAtTime(Math.max(0.0002, velocityGain), now + 0.012)
    audibility.gain.value = midiMonitorAudible(project, track) ? track.volume * projectMasterVolume(project) : 0
    fundamental.connect(fundamentalGain).connect(envelope)
    octave.connect(octaveGain).connect(envelope)
    envelope.connect(audibility)
    audibility.connect(filter)
    filter.connect(panner)
    panner.connect(ctx.destination)
    fundamental.start(now)
    octave.start(now)
    midiMonitorNotesRef.current.set(key, { trackId: track.id, pitch, velocity, sourceInputId, oscillators: [fundamental, octave], envelope, audibility, filter, panner, startedAt: performance.now() })
  }

  function midiNoteOn(pitch: number, velocity: number, sourceInputId: string | null = null) {
    monitorMidiNoteOn(pitch, velocity, sourceInputId)
    const session = midiSessionRef.current
    if (!session || session.active.has(pitch)) return
    session.active.set(pitch, { startMs: performance.now(), velocity: Math.max(1, Math.min(127, Math.round(velocity))) })
  }

  function midiNoteOff(pitch: number, sourceInputId: string | null = null) {
    stopMonitoredMidiPitch(pitch, sourceInputId)
    const session = midiSessionRef.current
    const active = session?.active.get(pitch)
    if (!session || !active) return
    session.active.delete(pitch)
    session.completed.push({ pitch, velocity: active.velocity, startMs: active.startMs, endMs: performance.now() })
  }

  useEffect(() => {
    const current = project
    const entries = Array.from(midiMonitorNotesRef.current.entries())
    const monoStopKeys = new Set<string>()
    if (current) {
      for (const track of current.tracks) {
        if (track.type !== 'vocal' || (track.midi_input_mode || 'monophonic') === 'polyphonic') continue
        const active = entries.filter(([, note]) => note.trackId === track.id).sort((a, b) => a[1].startedAt - b[1].startedAt)
        for (const [key] of active.slice(0, -1)) monoStopKeys.add(key)
      }
    }
    for (const [key, note] of entries) {
      const track = current?.tracks.find(item => item.id === note.trackId)
      if (!current || !track || !isMidiCapableTrack(track) || track.midi_monitor_enabled === false || monoStopKeys.has(key)) {
        stopMonitoredMidiNote(key, false)
        continue
      }
      note.audibility.gain.setTargetAtTime(midiMonitorAudible(current, track) ? track.volume * projectMasterVolume(current) : 0, note.audibility.context.currentTime, 0.015)
      note.panner.pan.setTargetAtTime(Math.max(-1, Math.min(1, track.pan || 0)), note.panner.context.currentTime, 0.015)
    }
  })

  useEffect(() => () => {
    for (const key of Array.from(midiMonitorNotesRef.current.keys())) stopMonitoredMidiNote(key, false)
  }, [])

  useEffect(() => {
    const onWindowBlur = () => {
      const held = Array.from(new Set(virtualKeysDownRef.current.values()))
      virtualKeysDownRef.current.clear()
      for (const pitch of held) midiNoteOff(pitch)
      // Release every still-sounding monitored note from external MIDI inputs too,
      // so a missed Note-Off while the window loses focus cannot leave hanging tones.
      for (const key of Array.from(midiMonitorNotesRef.current.keys())) stopMonitoredMidiNote(key, false)
    }
    window.addEventListener('blur', onWindowBlur)
    return () => window.removeEventListener('blur', onWindowBlur)
  }, [])

  function monophonicRecordedNotes(events: { pitch: number; velocity: number; startTicks: number; endTicks: number }[]): Note[] {
    const ordered = events
      .map(event => ({ ...event, startTicks: Math.round(event.startTicks), endTicks: Math.round(event.endTicks) }))
      .sort((a, b) => a.startTicks - b.startTicks || a.pitch - b.pitch)
    for (let index = ordered.length - 2; index >= 0; index--) {
      ordered[index].endTicks = Math.min(ordered[index].endTicks, ordered[index + 1].startTicks)
    }
    return ordered.filter(event => event.endTicks > event.startTicks).map(event => ({
      id: `note_${crypto.randomUUID().slice(0, 12)}`,
      start_ticks: Math.max(0, event.startTicks),
      duration_ticks: Math.max(1, event.endTicks - event.startTicks),
      pitch: event.pitch,
      lyric: '',
      language: null,
      velocity: event.velocity,
      phonemes: [],
      pitch_curve: [],
      pitch_snap_first: true,
      pitch_modulation: 1,
      vibrato: null,
      techniques: [],
    }))
  }

  function finishMidiRecording(punchedOut = false) {
    const session = midiSessionRef.current
    if (!session) return
    const endMs = performance.now()
    for (const [pitch, active] of Array.from(session.active.entries())) {
      session.completed.push({ pitch, velocity: active.velocity, startMs: active.startMs, endMs, endTicksOverride: punchedOut ? session.punchOutTicks ?? undefined : undefined })
    }
    session.active.clear()
    midiSessionRef.current = null
    setMidiRecording(false)
    const current = projectRef.current
    if (!current) return
    const playbackZero = !session.playbackWasRunning && session.playbackStartMs !== null
      ? session.playbackStartMs
      : session.startMs
    const latencyCompMs = safeStorageGetFiniteNumber('bdf_studio_record_latency_comp_ms', 0, 0, 500)
    const events = session.completed.flatMap(event => {
      const rawDurationSeconds = Math.max(0, (event.endMs - event.startMs) / 1000)
      const startSeconds = Math.max(0, (event.startMs - playbackZero - latencyCompMs) / 1000)
      const endSeconds = Math.max(startSeconds, startSeconds + rawDurationSeconds)
      const rawStartTicks = session.startTicks + secondsToTicksFrom(current, session.startTicks, startSeconds)
      const rawEndTicks = session.startTicks + secondsToTicksFrom(current, session.startTicks, endSeconds)
      const startTicks = session.punchInTicks === null ? rawStartTicks : Math.max(rawStartTicks, session.punchInTicks)
      const endTicks = event.endTicksOverride ?? (session.punchOutTicks === null ? rawEndTicks : Math.min(rawEndTicks, session.punchOutTicks))
      return endTicks - startTicks >= 1 ? [{ pitch: event.pitch, velocity: event.velocity, startTicks, endTicks }] : []
    })
    const notes = monophonicRecordedNotes(events)
    if (!notes.length) {
      const routedTrack = current.tracks.find(track => track.id === session.trackId)
      setError(routedTrack?.midi_input_device_id || routedTrack?.midi_input_channel !== null && routedTrack?.midi_input_channel !== undefined
        ? tr('MIDI recording captured no notes on the selected input/channel; check the track input routing')
        : tr('MIDI recording captured no notes'))
      return
    }
    const sourceTrack = current.tracks.find(track => track.id === session.trackId)
    const targetTrackFrozen = Boolean(sourceTrack?.frozen)
    const overlappedExistingNotes = notes.some(note => sourceTrack?.notes.some(existing =>
      note.start_ticks < existing.start_ticks + existing.duration_ticks && note.start_ticks + note.duration_ticks > existing.start_ticks
    ))
    let usedTakeTrack = false
    updateProject(next => {
      const track = next.tracks.find(item => item.id === session.trackId)
      if (!track) return
      if (track.type === 'midi' || track.type === 'ai_instrument') {
        const startTicks = Math.max(0, Math.round(Math.min(...events.map(event => event.startTicks))))
        const endTicks = Math.max(startTicks + 1, Math.round(Math.max(...events.map(event => event.endTicks))))
        const containingEmptyClip = (track.midi_clips || [])
          .filter(clip => !clip.disabled && !(clip.notes || []).length && clip.start_ticks <= startTicks && endTicks <= clip.start_ticks + clip.duration_ticks)
          .pop()
        if (containingEmptyClip) {
          containingEmptyClip.notes = [...(containingEmptyClip.notes || []), ...recordedInstrumentMidiNotes(events, containingEmptyClip.start_ticks)]
            .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
          return
        }
        track.midi_clips = [...(track.midi_clips || []), {
          id: `midiclip_${crypto.randomUUID().slice(0, 12)}`,
          name: track.type === 'ai_instrument' ? 'Instrument Clip' : 'MIDI Clip',
          start_ticks: startTicks,
          duration_ticks: Math.max(1, endTicks - startTicks),
          notes: recordedInstrumentMidiNotes(events, startTicks),
          controller_curves: {},
          disabled: false,
          color: null,
          fade_in_ticks: 0,
          fade_out_ticks: 0,
        }].sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        return
      }
      const clipPlan = vocalClipIdForRecordedNotes(track, notes)
      if (clipPlan.kind !== 'take') {
        let clipId = clipPlan.clipId || ''
        if (clipPlan.kind === 'new') {
          const clip = newRecordedVocalClip(clipPlan.startTicks || 0, clipPlan.endTicks || 1)
          clipId = clip.id
          track.vocal_clips = [...(track.vocal_clips || []), clip].sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        }
        notes.forEach(note => { note.clip_id = clipId || null })
        track.notes.push(...notes)
        track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        return
      }
      usedTakeTrack = true
      const takeClip = newRecordedVocalClip(clipPlan.startTicks || 0, clipPlan.endTicks || 1)
      notes.forEach(note => { note.clip_id = takeClip.id })
      next.tracks.push({
        id: `track_${crypto.randomUUID().slice(0, 12)}`,
        name: `${track.name} MIDI take`,
        type: 'vocal',
        color: track.color,
        voice_id: track.voice_id,
        reference_voice_path: track.reference_voice_path,
        openutau_singer: track.openutau_singer || '',
        openutau_phonemizer: track.openutau_phonemizer || '',
        vocal_engine: track.vocal_engine,
        diffsinger_voicebank_id: track.diffsinger_voicebank_id,
        diffsinger_vocoder_id: track.diffsinger_vocoder_id,
        diffsinger_speaker_mix: track.diffsinger_speaker_mix ? { ...track.diffsinger_speaker_mix } : undefined,
        diffsinger_steps: track.diffsinger_steps,
        diffsinger_depth: track.diffsinger_depth,
        diffsinger_language: track.diffsinger_language,
        vocal_control_mode: track.vocal_control_mode,
        vocal_pitch_shift: track.vocal_pitch_shift,
        vocal_auto_shift: track.vocal_auto_shift,
        language: track.language,
        notes,
        clips: [],
        vocal_clips: [takeClip],
        automation: emptyVocalAutomationLanes(),
        breaths: [],
        mute: false,
        solo: false,
        volume: track.volume,
        pan: track.pan,
        room_x: track.room_x,
        room_distance: track.room_distance,
        output_target: track.output_target,
        sends: clone(track.sends || []),
        effects: clone(track.effects || []),
        render_revision: 0,
      })
    }, false)
    if (usedTakeTrack) {
      setError(overlappedExistingNotes
        ? tr('Recorded MIDI overlapped existing notes, so the take was preserved on a new vocal track')
        : tr('Recorded MIDI crossed an existing vocal clip boundary, so the take was preserved on a new vocal track'))
    } else if (!targetTrackFrozen) setError('')
  }

  function toggleMidiRecording(trackIdOverride?: string, punchRange?: { startTicks: number; endTicks: number }) {
    if (midiSessionRef.current) {
      finishMidiRecording()
      return
    }
    const targetTrack = trackIdOverride
      ? projectRef.current?.tracks.find(track => track.id === trackIdOverride)
      : recordingArmTrack
    if (!isMidiCapableTrack(targetTrack)) {
      setError(tr('Select a vocal, AI instrument, or instrument MIDI track to record MIDI'))
      return false
    }
    if (targetTrack.frozen) {
      setError(tr('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: targetTrack.name }))
      return false
    }
    midiSessionRef.current = {
      trackId: targetTrack.id,
      startTicks: Math.max(0, Math.round(playheadTicks)),
      startMs: performance.now(),
      playbackStartMs: null,
      playbackWasRunning: playing,
      punchInTicks: punchRange?.startTicks ?? null,
      punchOutTicks: punchRange?.endTicks ?? null,
      active: new Map(),
      completed: [],
    }
    setMidiRecording(true)
    setError('')
    return true
  }

  const createVocalDoubles = useCallback(async (trackId: string, options: { count: number; similarity: number; randomize_user_pitch: boolean }) => {
    const current = projectRef.current
    if (!current) return
    try {
      const flushed = await flushPendingSave()
      if (!flushed) {
        const message = saveErrorRef.current || tr('Failed to save pending project changes before server operation')
        setError(message)
        throw new Error(message)
      }
      const latest = projectRef.current
      if (!latest || latest.id !== current.id) return
      const before = clone(latest)
      const epoch = activeProjectEpochRef.current
      const response = await api.createVocalDoubles(latest.id, trackId, options)
      if (projectRef.current?.id !== latest.id || activeProjectEpochRef.current !== epoch) return
      setPast(items => [...items.slice(-80), before])
      setFuture([])
      rememberUndoSignature(response.project)
      setProjectRef(response.project)
      markCleanServerSnapshot(response.project)
      applyLoopFromProject(response.project)
      if (response.tracks[0]?.id) setSelectedTrackId(response.tracks[0].id)
    } catch (error: any) {
      const message = error?.message || String(error)
      setError(message)
      throw error
    }
  }, [applyLoopFromProject, flushPendingSave, rememberUndoSignature, setProjectRef, markCleanServerSnapshot])

  const createHarmony = useCallback(async (trackId: string, options: HarmonyGenerateOptions) => {
    const current = projectRef.current
    if (!current) return
    try {
      const flushed = await flushPendingSave()
      if (!flushed) {
        const message = saveErrorRef.current || tr('Failed to save pending project changes before server operation')
        setError(message)
        throw new Error(message)
      }
      const latest = projectRef.current
      if (!latest || latest.id !== current.id) return
      const before = clone(latest)
      const epoch = activeProjectEpochRef.current
      const response = await api.createHarmony(latest.id, trackId, options)
      if (projectRef.current?.id !== latest.id || activeProjectEpochRef.current !== epoch) return
      setPast(items => [...items.slice(-80), before])
      setFuture([])
      rememberUndoSignature(response.project)
      setProjectRef(response.project)
      markCleanServerSnapshot(response.project)
      applyLoopFromProject(response.project)
      if (response.tracks[0]?.id) setSelectedTrackId(response.tracks[0].id)
    } catch (error: any) {
      const message = error?.message || String(error)
      setError(message)
      throw error
    }
  }, [applyLoopFromProject, flushPendingSave, rememberUndoSignature, setProjectRef, markCleanServerSnapshot])

  function prepareRecordingMode(trackId: string, mode: 'audio' | 'midi') {
    updateProject(next => {
      const track = next.tracks.find(item => item.id === trackId)
      if (!track) return
      if (mode === 'midi') {
        track.type = 'vocal'
        if (!track.voice_id) track.voice_id = 'zero-shot-reference'
        if (!track.language) track.language = 'zh'
      } else {
        track.type = 'audio'
      }
    }, false)
  }

  function toggleVirtualKeyboard() {
    setVirtualKeyboardActive(value => {
      const next = !value
      safeStorageSet('bdf_studio_virtual_midi', next ? 'on' : 'off')
      if (!next) {
        const held = Array.from(new Set(virtualKeysDownRef.current.values()))
        virtualKeysDownRef.current.clear()
        window.setTimeout(() => held.forEach(pitch => midiNoteOff(pitch)), 0)
      }
      return next
    })
  }

  const toggleMixer = useCallback(() => {
    setMixerOpen(value => {
      const next = !value
      safeStorageSet('bdf_studio_mixer_open', next ? 'on' : 'off')
      return next
    })
  }, [])

  const soloTrackAce = useCallback((trackId: string, additive = false) => {
    updateProject(next => {
      const target = next.tracks.find(track => track.id === trackId)
      if (!target) return
      if (additive) {
        target.solo = !target.solo
        return
      }
      const exclusivelySoloed = target.solo && !next.video_track?.solo && next.tracks.every(track => track.id === trackId || !track.solo)
      for (const track of next.tracks) track.solo = track.id === trackId && !exclusivelySoloed
      if (!additive && !exclusivelySoloed && next.video_track) next.video_track.solo = false
    }, false)
  }, [updateProject])

  const clearMetronome = useCallback(() => {
    metronomeSession.current += 1
    if (metronomeTimer.current !== null) window.clearInterval(metronomeTimer.current)
    metronomeTimer.current = null
    metronomeSessions.current = []
    const nodes = metronomeNodes.current.splice(0)
    nodes.forEach(({ osc, gain }) => {
      try { osc.stop(0) } catch {}
      try { osc.disconnect() } catch {}
      try { gain.disconnect() } catch {}
    })
  }, [])

  const scheduleMetronome = useCallback((targetProject: Project, startTicks = playback.current.startTicks, startContextTime = playback.current.startContextTime, endContextTime?: number, replace = true) => {
    if (replace) clearMetronome()
    const ctx = playback.current.ctx
    if (!ctx || !metronomeEnabledRef.current) return
    const session = {
      id: ++metronomeSession.current,
      project: targetProject,
      startTicks,
      startContextTime,
      endContextTime,
      scheduled: new Set<number>(),
    }
    metronomeSessions.current.push(session)
    const scheduleAhead = () => {
      if (!metronomeEnabledRef.current || playback.current.ctx !== ctx) return
      const horizon = ctx.currentTime + 2.25
      for (const item of [...metronomeSessions.current]) {
        const transportStartSeconds = ticksToSeconds(item.project, item.startTicks)
        const elapsed = Math.max(0, ctx.currentTime - item.startContextTime)
        const nowTicks = ctx.currentTime < item.startContextTime
          ? item.startTicks
          : secondsToTicks(item.project, transportStartSeconds + elapsed)
        let bar = Math.max(0, barForTick(item.project, nowTicks))
        let barStart = ticksForBar(item.project, bar)
        let nextBarStart = ticksForBar(item.project, bar + 1)
        const initialUnit = beatUnitTicks(item.project, barStart)
        let tick = barStart + Math.max(0, Math.floor((nowTicks - barStart) / initialUnit)) * initialUnit
        if (tick < nowTicks - 1) {
          tick += initialUnit
          if (tick >= nextBarStart - 0.5 && nextBarStart > barStart) {
            bar += 1
            barStart = nextBarStart
            nextBarStart = ticksForBar(item.project, bar + 1)
            tick = barStart
          }
        }
        for (let count = 0; count < 96; count++) {
          const clickTick = tick
          const clickBarStart = barStart
          const unit = beatUnitTicks(item.project, barStart)
          tick += unit
          if (tick >= nextBarStart - 0.5 && nextBarStart > barStart) {
            bar += 1
            barStart = nextBarStart
            nextBarStart = ticksForBar(item.project, bar + 1)
            tick = barStart
          }
          const at = item.startContextTime + ticksToSeconds(item.project, clickTick) - transportStartSeconds
          if (item.endContextTime !== undefined && at >= item.endContextTime - 0.0005) break
          if (at > horizon) break
          if (at < ctx.currentTime - 0.002 || item.scheduled.has(clickTick)) continue
          const clickAt = Math.max(ctx.currentTime + 0.001, at)
          item.scheduled.add(clickTick)
          const osc = ctx.createOscillator()
          const gain = ctx.createGain()
          const downbeat = Math.abs(clickTick - clickBarStart) < 0.5
          osc.frequency.value = downbeat ? 1760 : 1175
          gain.gain.setValueAtTime(0.0001, clickAt)
          gain.gain.exponentialRampToValueAtTime(downbeat ? 0.22 : 0.14, clickAt + 0.003)
          gain.gain.exponentialRampToValueAtTime(0.0001, clickAt + 0.055)
          osc.connect(gain).connect(ctx.destination)
          metronomeNodes.current.push({ sessionId: item.id, osc, gain, at: clickAt, end: clickAt + 0.075 })
          osc.start(clickAt)
          osc.stop(clickAt + 0.065)
        }
        for (const tickValue of Array.from(item.scheduled)) {
          const at = item.startContextTime + ticksToSeconds(item.project, tickValue) - transportStartSeconds
          if (at < ctx.currentTime - 0.2) item.scheduled.delete(tickValue)
        }
      }
      metronomeSessions.current = metronomeSessions.current.filter(item => item.endContextTime === undefined || item.endContextTime >= ctx.currentTime - 0.3)
      metronomeNodes.current = metronomeNodes.current.filter(node => node.end >= ctx.currentTime - 0.2)
    }
    scheduleAhead()
    if (metronomeTimer.current === null) metronomeTimer.current = window.setInterval(scheduleAhead, 180)
  }, [clearMetronome])

  const capMetronomeSessionsAt = useCallback((clock: number) => {
    for (const session of metronomeSessions.current) {
      session.endContextTime = Math.min(session.endContextTime ?? Number.POSITIVE_INFINITY, clock)
      const transportStartSeconds = ticksToSeconds(session.project, session.startTicks)
      for (const tick of Array.from(session.scheduled)) {
        const at = session.startContextTime + ticksToSeconds(session.project, tick) - transportStartSeconds
        if (at >= clock - 0.0005) session.scheduled.delete(tick)
      }
    }
    const canceled = metronomeNodes.current.filter(node => node.at >= clock - 0.0005)
    metronomeNodes.current = metronomeNodes.current.filter(node => node.at < clock - 0.0005)
    canceled.forEach(({ osc, gain }) => {
      try { osc.stop(0) } catch {}
      try { osc.disconnect() } catch {}
      try { gain.disconnect() } catch {}
    })
  }, [])

  const discardPendingLoopGraph = useCallback(() => {
    pendingLoopTokenRef.current += 1
    const pending = playback.current.pendingGraph
    const hadCommittedGraph = Boolean(pending)
    if (pending) {
      pending.sources.forEach(source => {
        try { source.stop(0) } catch {}
        try { source.disconnect() } catch {}
      })
      pending.transitionGains.forEach(gain => { try { gain.disconnect() } catch {} })
      pending.routingDelayNodes.forEach(node => { try { node.disconnect() } catch {} })
      try { pending.masterAnalyser?.disconnect() } catch {}
      try { pending.masterSplitter?.disconnect() } catch {}
      try { pending.masterLeftAnalyser?.disconnect() } catch {}
      try { pending.masterRightAnalyser?.disconnect() } catch {}
      if (pending.loudnessFeed && playback.current.loudnessNode) {
        try { pending.loudnessFeed.disconnect(playback.current.loudnessNode) } catch {}
      }
      unregisterCompressorMeters(pending.meterOwner)
    }
    playback.current.pendingGraph = undefined
    pendingLoopRestart.current = null
    return hadCommittedGraph
  }, [])

  const stopActiveSourcesAt = useCallback((clock: number) => {
    playback.current.sources.forEach(source => {
      try { source.stop(clock) } catch {}
    })
  }, [])

  const commitPendingLoopGraph = useCallback(() => {
    const pending = playback.current.pendingGraph
    const meta = pendingLoopRestart.current
    const activeCtx = playback.current.ctx
    if (!pending || !meta || !activeCtx || activeCtx.state === 'closed') return false
    const oldMasterAnalyser = playback.current.masterAnalyser
    const oldMasterSplitter = playback.current.masterSplitter
    const oldMasterLeftAnalyser = playback.current.masterLeftAnalyser
    const oldMasterRightAnalyser = playback.current.masterRightAnalyser
    const oldLoudnessFeed = playback.current.loudnessFeed
    const oldMeterOwner = playback.current.meterOwner
    const loudnessNode = playback.current.loudnessNode
    playback.current.sources.forEach(source => { try { source.stop() } catch {} })
    if (playback.current.guideTimer !== undefined) {
      window.clearInterval(playback.current.guideTimer)
      playback.current.guideTimer = undefined
    }
    playback.current.sources = pending.sources
    playback.current.transitionGains = pending.transitionGains
    playback.current.analysers = pending.analysers
    playback.current.liveTrackNodes = pending.liveTrackNodes
    playback.current.liveBusNodes = pending.liveBusNodes
    playback.current.routingDelayNodes = pending.routingDelayNodes
    playback.current.maxRoutingDelaySeconds = pending.maxRoutingDelaySeconds
    playback.current.masterAnalyser = pending.masterAnalyser
    playback.current.masterSplitter = pending.masterSplitter
    playback.current.masterLeftAnalyser = pending.masterLeftAnalyser
    playback.current.masterRightAnalyser = pending.masterRightAnalyser
    playback.current.masterInput = pending.masterInput
    playback.current.loudnessFeed = pending.loudnessFeed
    playback.current.startTicks = meta.startTicks
    playback.current.startContextTime = meta.boundaryClock
    playback.current.timingProject = pending.project
    playback.current.meterOwner = pending.meterOwner
    playback.current.startMs = performance.now() - Math.max(0, (activeCtx.currentTime - meta.boundaryClock) * 1000)
    playback.current.pendingGraph = undefined
    pendingLoopRestart.current = null
    pending.startGuidePump?.()
    window.setTimeout(() => {
      unregisterCompressorMeters(oldMeterOwner)
      try { oldMasterAnalyser?.disconnect() } catch {}
      try { oldMasterSplitter?.disconnect() } catch {}
      try { oldMasterLeftAnalyser?.disconnect() } catch {}
      try { oldMasterRightAnalyser?.disconnect() } catch {}
      if (oldLoudnessFeed && loudnessNode) {
        try { oldLoudnessFeed.disconnect(loudnessNode) } catch {}
      }
    }, 120)
    return true
  }, [])

  const stopPlaybackAudio = useCallback(() => {
    clearMetronome()
    discardPendingLoopGraph()
    playback.current.generation += 1
    playback.current.lastFailedTeardownGen = null
    playback.current.pendingSeekTicks = null
    if (playback.current.guideTimer !== undefined) {
      window.clearInterval(playback.current.guideTimer)
      playback.current.guideTimer = undefined
    }
    unregisterCompressorMeters(playback.current.meterOwner)
    playback.current.meterOwner = undefined
    playback.current.liveTrackNodes = undefined
    playback.current.liveBusNodes = undefined
    playback.current.sources.forEach(source => { try { source.stop() } catch {} })
    playback.current.routingDelayNodes.forEach(node => { try { node.disconnect() } catch {} })
    playback.current.routingDelayNodes = []
    playback.current.maxRoutingDelaySeconds = 0
    playback.current.sources = []
    playback.current.transitionGains = []
    const oldMasterAnalyser = playback.current.masterAnalyser
    const oldMasterSplitter = playback.current.masterSplitter
    const oldMasterLeftAnalyser = playback.current.masterLeftAnalyser
    const oldMasterRightAnalyser = playback.current.masterRightAnalyser
    const loudnessFeed = playback.current.loudnessFeed
    const loudnessNode = playback.current.loudnessNode
    if (loudnessFeed && loudnessNode) {
      try { loudnessFeed.disconnect(loudnessNode) } catch {}
    }
    playback.current.loudnessFeed = undefined
    playback.current.analysers = {}
    playback.current.masterAnalyser = undefined
    playback.current.masterSplitter = undefined
    playback.current.masterLeftAnalyser = undefined
    playback.current.masterRightAnalyser = undefined
    playback.current.masterInput = undefined
    window.setTimeout(() => {
      try { oldMasterAnalyser?.disconnect() } catch {}
      try { oldMasterSplitter?.disconnect() } catch {}
      try { oldMasterLeftAnalyser?.disconnect() } catch {}
      try { oldMasterRightAnalyser?.disconnect() } catch {}
    }, 30)
    // Keep the context alive: decoder and node creation are reused across transport starts.
    playback.current.ctx = undefined
  }, [clearMetronome, discardPendingLoopGraph])
  stopPlaybackAudioRef.current = stopPlaybackAudio

  const invalidatePlaybackOutput = useCallback(() => {
    for (const trackId of Array.from(inputMonitorRequestsRef.current.keys())) {
      inputMonitorRequestsRef.current.set(trackId, (inputMonitorRequestsRef.current.get(trackId) || 0) + 1)
    }
    for (const trackId of Array.from(inputMonitorGraphsRef.current.keys())) {
      stopInputMonitor(trackId)
    }
    playback.current.loudnessNode = undefined
    playback.current.loudnessSink = undefined
    playback.current.loudness = emptyLoudnessReading()
    playback.current.ctx = undefined
    playbackClockProbe.current = { clock: -1, wall: 0 }
    closeSharedPlaybackContext()
  }, [stopInputMonitor])

  const getTrackLevel = useCallback((trackId: string) => Math.max(
    analyserPeakLevel(playback.current.analysers[trackId]),
    analyserPeakLevel(inputMonitorGraphsRef.current.get(trackId)?.analyser),
  ), [])
  const getMasterLevel = useCallback(() => analyserPeakLevel(playback.current.masterAnalyser), [])
  const getMasterStereoLevels = useCallback((): [number, number] => [
    analyserPeakLevel(playback.current.masterLeftAnalyser || playback.current.masterAnalyser),
    analyserPeakLevel(playback.current.masterRightAnalyser || playback.current.masterAnalyser),
  ], [])
  const getCompressorMeter = useCallback((effectId: string): CompressorMeterReading => {
    const owners = compressorMeterRegistry.get(effectId)
    if (!owners?.size) return { active: false, inputDb: -60, gainReductionDb: 0 }
    let inputLevel = 0
    let reduction = 0
    owners.forEach(nodes => {
      inputLevel = Math.max(inputLevel, analyserPeakLevel(nodes.input))
      const value = Number(nodes.compressor.reduction || 0)
      reduction = Math.max(reduction, Math.abs(value))
    })
    const inputDb = inputLevel > 0.000001 ? Math.max(-60, Math.min(0, 20 * Math.log10(inputLevel))) : -60
    return { active: true, inputDb, gainReductionDb: Math.min(60, reduction) }
  }, [])
  const getLimiterMeter = useCallback((effectId: string): LimiterMeterReading => {
    const owners = limiterMeterRegistry.get(effectId)
    if (!owners?.size) return { active: false, outputDb: -60, gainReductionDb: 0 }
    let outputLevel = 0
    let reduction = 0
    owners.forEach(nodes => {
      outputLevel = Math.max(outputLevel, analyserPeakLevel(nodes.output))
      reduction = Math.max(reduction, nodes.reductionDb)
    })
    const outputDb = outputLevel > 0.000001 ? Math.max(-60, Math.min(0, 20 * Math.log10(outputLevel))) : -60
    return { active: true, outputDb, gainReductionDb: Math.min(60, reduction) }
  }, [])
  const getEqSpectrum = useCallback((effectId: string): { active: boolean; data: Uint8Array; sampleRate: number } => {
    const owners = eqSpectrumRegistry.get(effectId)
    const analyser = owners?.size ? owners.values().next().value as AnalyserNode : undefined
    if (!analyser) return { active: false, data: new Uint8Array(0), sampleRate: 48000 }
    const data = new Uint8Array(analyser.frequencyBinCount)
    analyser.getByteFrequencyData(data)
    return { active: true, data, sampleRate: analyser.context.sampleRate }
  }, [])
  const getLoudness = useCallback(() => playback.current.loudness, [])


  const masterVolumeSetting = project ? projectMasterVolume(project) : 1
  useEffect(() => {
    const ctx = playback.current.ctx
    for (const input of [playback.current.masterInput, playback.current.pendingGraph?.masterInput]) {
      if (!input) continue
      if (ctx) input.gain.setTargetAtTime(masterVolumeSetting, ctx.currentTime, 0.025)
      else input.gain.value = masterVolumeSetting
    }
  }, [masterVolumeSetting])

  const lastPlaybackCacheProjectIdRef = useRef<string | null>(null)
  const preloadPlaybackMedia = useCallback((targetProject: Project) => {
    const urls = Array.from(new Set(targetProject.tracks.flatMap(track => {
      const independent = independentVocalPlaybackSources(targetProject, track)
      const trackRenderUrls = track.type !== 'audio' && track.type !== 'accompaniment' ? [renderFileUrl(track.render_path)] : []
      return [
        ...(independent ? independent.map(source => renderFileUrl(source.path)) : trackRenderUrls),
        ...(track.clips || []).map(clip => renderFileUrl(clip.path)),
      ]
    }).filter((url): url is string => Boolean(url))))
    // Evict decoded buffers from previously viewed projects on project switch while
    // retaining in-project undo/redo buffers within the bounded LRU budget (X-RACE-02).
    if (lastPlaybackCacheProjectIdRef.current !== null && lastPlaybackCacheProjectIdRef.current !== targetProject.id) {
      decodedPlaybackBuffers.retainOnly(new Set(urls))
    }
    lastPlaybackCacheProjectIdRef.current = targetProject.id
    if (!urls.length) return
    const decodeContext = playbackDecodeContext()
    for (const url of urls) void decodePlaybackBuffer(decodeContext, url).catch(() => {})
  }, [])

  useEffect(() => {
    if (!project) return
    const timer = window.setTimeout(() => preloadPlaybackMedia(project), 80)
    return () => window.clearTimeout(timer)
  }, [project, preloadPlaybackMedia])

  useEffect(() => {
    const releaseAudioForUnload = () => {
      playback.current.startToken = undefined
      playback.current.starting = false
      playback.current.startingSince = 0
      stopPlaybackAudioRef.current()
      cancelAnimationFrame(playback.current.raf)
      closeSharedPlaybackContext()
    }
    const unregisterCloseHook = registerBeforeDesktopClose(releaseAudioForUnload)
    window.addEventListener('pagehide', releaseAudioForUnload)
    window.addEventListener('beforeunload', releaseAudioForUnload)
    return () => {
      unregisterCloseHook()
      window.removeEventListener('pagehide', releaseAudioForUnload)
      window.removeEventListener('beforeunload', releaseAudioForUnload)
    }
  }, [])

  useEffect(() => {
    if (isTauriDesktop()) return
    const warnUnsavedBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!desktopHasUnsavedChanges()) return
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warnUnsavedBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', warnUnsavedBeforeUnload)
    }
  }, [desktopHasUnsavedChanges])


  useEffect(() => {
    const warmOutput = () => { playbackContext() }
    window.addEventListener('pointerdown', warmOutput, { once: true })
    window.addEventListener('keydown', warmOutput, { once: true })
    return () => {
      window.removeEventListener('pointerdown', warmOutput)
      window.removeEventListener('keydown', warmOutput)
    }
  }, [])

  const fadeOutPlaybackGraph = useCallback((fadeSeconds = 0.09) => {
    discardPendingLoopGraph()
    if (playback.current.guideTimer !== undefined) {
      window.clearInterval(playback.current.guideTimer)
      playback.current.guideTimer = undefined
    }
    const ctx = playback.current.ctx
    const oldSources = playback.current.sources
    const oldGains = playback.current.transitionGains
    const oldMasterAnalyser = playback.current.masterAnalyser
    const oldMasterSplitter = playback.current.masterSplitter
    const oldMasterLeftAnalyser = playback.current.masterLeftAnalyser
    const oldMasterRightAnalyser = playback.current.masterRightAnalyser
    const oldLoudnessFeed = playback.current.loudnessFeed
    const oldRoutingDelayNodes = playback.current.routingDelayNodes
    const oldRoutingDelaySeconds = playback.current.maxRoutingDelaySeconds
    const persistentLoudnessNode = playback.current.loudnessNode
    playback.current.sources = []
    playback.current.transitionGains = []
    playback.current.routingDelayNodes = []
    playback.current.maxRoutingDelaySeconds = 0
    playback.current.loudnessFeed = undefined
    const cleanup = () => {
      oldGains.forEach(gain => { try { gain.disconnect() } catch {} })
      oldRoutingDelayNodes.forEach(node => { try { node.disconnect() } catch {} })
      try { oldMasterAnalyser?.disconnect() } catch {}
      try { oldMasterSplitter?.disconnect() } catch {}
      try { oldMasterLeftAnalyser?.disconnect() } catch {}
      try { oldMasterRightAnalyser?.disconnect() } catch {}
      if (oldLoudnessFeed && persistentLoudnessNode) {
        try { oldLoudnessFeed.disconnect(persistentLoudnessNode) } catch {}
      }
    }
    if (!ctx || !oldSources.length) {
      cleanup()
      return
    }
    const now = ctx.currentTime
    const fadedGains = new Set<GainNode>()
    for (const gain of oldGains) {
      if (!gain || fadedGains.has(gain)) continue
      fadedGains.add(gain)
      try {
        const rawVal = gain.gain.value
        const current = Math.max(0.0001, Number.isFinite(rawVal) ? rawVal : 1)
        const curve = new Float32Array(17)
        for (let step = 0; step < curve.length; step++) curve[step] = current * Math.cos((step / (curve.length - 1)) * Math.PI / 2)
        if (typeof (gain.gain as any).cancelAndHoldAtTime === 'function') {
          ;(gain.gain as any).cancelAndHoldAtTime(now)
        } else {
          gain.gain.cancelScheduledValues(now)
        }
        gain.gain.setValueAtTime(current, now)
        gain.gain.setValueCurveAtTime(curve, now, fadeSeconds)
      } catch {}
    }
    oldSources.forEach(source => {
      try {
        source.stop(now + fadeSeconds + 0.03)
      } catch {}
    })
    window.setTimeout(cleanup, Math.ceil((fadeSeconds + oldRoutingDelaySeconds + 0.08) * 1000))
  }, [discardPendingLoopGraph])

  const schedulePlayback = useCallback(async (targetProject: Project, startTicks: number, continuous = false, transitionFadeInSeconds = 0, deferredStartClock?: number, deferredLoopToken?: number) => {
    const deferred = deferredStartClock !== undefined && Number.isFinite(deferredStartClock)
    const generation = deferred ? playback.current.generation : playback.current.generation + 1
    const isStale = () => playback.current.generation !== generation || (deferred && deferredLoopToken !== undefined && pendingLoopTokenRef.current !== deferredLoopToken)
    if (!deferred) playback.current.generation = generation
    if (!deferred) (window as any).__bdfStudioVocalGuidePreviewCount = 0
    const independentMixPaths = await materializeIndependentVocalPlaybackMixes(targetProject)
    if (isStale()) return false
    const renderedTracks = targetProject.tracks
      .map(track => {
        const clipPaths = new Set((track.clips || []).map(clip => clip.path))
        const frozenFresh = frozenTrackIsFresh(targetProject, track)
        const frozenCacheId = track.frozen?.audio_clip_id || null
        const sources: VocalPlaybackSource[] = (track.clips || [])
          .filter(clip => !clip.disabled && (!frozenCacheId || clip.id !== frozenCacheId || frozenFresh))
          .map(clip => ({
            path: clip.path,
            startTicks: clip.start_ticks || 0,
            offsetTicks: clip.offset_ticks || 0,
            durationTicks: clip.duration_ticks || null,
            fadeInTicks: clip.fade_in_ticks || 0,
            fadeOutTicks: clip.fade_out_ticks || 0,
            gainDb: clip.gain_db || 0,
            clip,
          }))
        if (frozenFresh) {
          const frozenClip = (track.clips || []).find(clip => clip.id === frozenCacheId)
          if (!frozenClip) return { ...track, playbackSources: [] }
          return {
            ...track,
            clips: [frozenClip],
            notes: [],
            midi_clips: [],
            effects: [],
            room_x: 0,
            room_distance: 0,
            playbackSources: [{
              path: frozenClip.path,
              startTicks: 0,
              offsetTicks: 0,
              durationTicks: frozenClip.duration_ticks || null,
              fadeInTicks: 0,
              fadeOutTicks: 0,
              gainDb: 0,
              clip: null,
            }],
          }
        }
        const independentVocalSources = independentVocalPlaybackSources(targetProject, track, independentMixPaths.get(track.id))
        if (independentVocalSources) sources.push(...independentVocalSources)
        else if (track.render_path && !clipPaths.has(track.render_path) && track.type !== 'audio' && track.type !== 'accompaniment' && (track.type !== 'vocal' || vocalRenderPathUsableForPlayback(targetProject, track))) sources.push({ path: track.render_path, startTicks: 0, offsetTicks: 0, durationTicks: null, fadeInTicks: 0, fadeOutTicks: 0, gainDb: 0, clip: null })
        return { ...track, playbackSources: sources }
      })
    const activeAddLayerAudition = addLayerAuditionRef.current
    if (activeAddLayerAudition?.projectId === targetProject.id && activeAddLayerAudition.path && activeAddLayerAudition.durationSeconds > 0) {
      renderedTracks.push({
        id: 'bdf-studio-add-layer-audition',
        name: activeAddLayerAudition.label || 'Add a Layer audition',
        type: 'audio',
        color: '#63a8ef',
        voice_id: null,
        reference_voice_path: null,
        language: 'en',
        notes: [],
        clips: [],
        vocal_clips: [],
        midi_clips: [],
        automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
        breaths: [],
        mute: false,
        solo: false,
        volume: 1,
        pan: 0,
        effects: [],
        room_x: 0,
        room_distance: 0,
        playbackSources: [{
          path: activeAddLayerAudition.path,
          startTicks: activeAddLayerAudition.startTicks,
          offsetTicks: 0,
          durationTicks: null,
          fadeInTicks: 0,
          fadeOutTicks: 0,
          gainDb: 0,
          clip: null,
        }],
      } as any)
    }
    const videoState = targetProject.video_track
    const videoClip = videoState?.clip
    if (videoClip?.has_audio && !videoClip.audio_detached) {
      renderedTracks.push({
        id: 'bdf-studio-video-track',
        name: 'Video Track',
        type: 'audio',
        color: '#b48cff',
        voice_id: null,
        reference_voice_path: null,
        language: 'en',
        notes: [],
        clips: [],
        automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
        breaths: [],
        mute: Boolean(videoState?.mute),
        solo: Boolean(videoState?.solo),
        volume: videoState?.volume ?? 0.8,
        pan: 0,
        effects: [],
        playbackSources: [{
          path: videoClip.path,
          startTicks: videoClip.start_ticks,
          offsetTicks: videoClip.offset_ticks || 0,
          durationTicks: videoClip.duration_ticks,
          fadeInTicks: videoClip.fade_in_ticks || 0,
          fadeOutTicks: videoClip.fade_out_ticks || 0,
          gainDb: videoClip.gain_db || 0,
          clip: null,
        }],
      } as any)
    }
    const playable = renderedTracks.filter(track => track.playbackSources.length || (track.type === 'midi' && (track.midi_clips || []).some(clip => !clip.disabled && (clip.notes || []).length)) || vocalTrackUsesGuidePreview(track, track.playbackSources.length))
    const rendered = playable.filter(track => !track.mute)
    const anySolo = targetProject.tracks.some(track => track.solo) || Boolean(targetProject.video_track?.solo)
    const audible = rendered.filter(track => (!anySolo || track.solo) || track.id === 'bdf-studio-add-layer-audition')
    const isTrackAudibleNow = (track: { id: string; mute?: boolean; solo?: boolean }) =>
      track.id === 'bdf-studio-add-layer-audition' || (!track.mute && (!anySolo || Boolean(track.solo)))
    const ctx = await ensureRunningContextWithRebuild({
      acquire: playbackContext,
      ensureRunning: ensurePlaybackContextRunning,
      resetContext: invalidatePlaybackOutput,
    })
    if (!ctx) {
      setError(tr('Audio output could not start. Check the browser/system audio device, then press Play again.'))
      return false
    }
    if (isStale()) return false
    if (ctx && projectUsesLimiter(targetProject)) {
      try {
        await ensureLimiterWorklet(ctx)
      } catch (error: any) {
        setError(error?.message || tr('Limiter AudioWorklet could not be loaded'))
        return false
      }
      if (isStale()) return false
    }
    if (!deferred && !continuous) {
      const startedAtMs = performance.now()
      playback.current.startMs = startedAtMs
      playback.current.startTicks = startTicks
      playback.current.startContextTime = ctx?.currentTime || 0
      playback.current.timingProject = targetProject
    }
    const decodeFailures: string[] = []
    const tracksAndBuffers = await Promise.all(playable.flatMap(track => track.playbackSources.map(async sourceSpec => {
      const url = renderFileUrl(sourceSpec.path)
      if (!url || !ctx) return null
      try {
        const buffer = await decodePlaybackBuffer(ctx, url)
        return { track, buffer, sourceStartTicks: sourceSpec.startTicks, sourceOffsetTicks: sourceSpec.offsetTicks, sourceDurationTicks: sourceSpec.durationTicks, fadeInTicks: sourceSpec.fadeInTicks, fadeOutTicks: sourceSpec.fadeOutTicks, gainDb: sourceSpec.gainDb, clip: sourceSpec.clip, vocalIndependent: sourceSpec.vocalIndependent, prerollSeconds: sourceSpec.prerollSeconds || 0 }
      } catch (err: any) {
        decodeFailures.push(`${track.name}: ${err?.message || String(err)}`)
        return null
      }
    })))
    if (isStale()) return false
    const chordState = targetProject.chord_track
    const chordBuffer = chordState && !chordState.mute && !anySolo && chordState.clips?.length
      ? await renderChordPlaybackBuffer(ctx, targetProject)
      : null
    if (isStale()) return false
    const nextAnalysers: Record<string, AnalyserNode> = {}
    const nextLiveTrackNodes: Record<string, LiveTrackMixNodes> = {}
    const nextLiveBusNodes: Record<string, LiveBusMixNodes> = {}
    const meterOwner = {}
    const decodedTrackIds = new Set(tracksAndBuffers.flatMap(item => item ? [item.track.id] : []))
    if (decodeFailures.length > 0 && decodedTrackIds.size === 0 && !chordBuffer && !audible.some(track => (track.type === 'midi' && (track.midi_clips || []).some(clip => !clip.disabled && (clip.notes || []).length)) || vocalTrackUsesGuidePreview(track, track.playbackSources.length))) {
      setError(tr('Unable to play audio: {reason}', { reason: decodeFailures[0] }))
    }
    const zeroLatencyDirectMasterSourceIds: string[] = []
    if (audible.some(track => track.id === 'bdf-studio-video-track') && decodedTrackIds.has('bdf-studio-video-track')) zeroLatencyDirectMasterSourceIds.push('bdf-studio-video-track')
    if (audible.some(track => track.id === 'bdf-studio-add-layer-audition') && decodedTrackIds.has('bdf-studio-add-layer-audition')) zeroLatencyDirectMasterSourceIds.push('bdf-studio-add-layer-audition')
    if (chordBuffer) zeroLatencyDirectMasterSourceIds.push('bdf-studio-chord-track')
    const decodedAuditionItem = tracksAndBuffers.find(item => item?.track.id === 'bdf-studio-add-layer-audition')
    ;(window as any).__bdfStudioAddLayerPlayback = {
      active: Boolean(activeAddLayerAudition && activeAddLayerAudition.projectId === targetProject.id),
      injected: audible.some(track => track.id === 'bdf-studio-add-layer-audition') && decodedTrackIds.has('bdf-studio-add-layer-audition'),
      jobId: activeAddLayerAudition?.jobId || null,
      path: activeAddLayerAudition?.path || null,
      startTicks: activeAddLayerAudition?.startTicks ?? null,
      decodedDurationSeconds: decodedAuditionItem?.buffer.duration ?? null,
      latencyCompensated: zeroLatencyDirectMasterSourceIds.includes('bdf-studio-add-layer-audition'),
    }
    const audibleSourceTrackIds = audible
      .filter(track => targetProject.tracks.some(sourceTrack => sourceTrack.id === track.id))
      .filter(track => decodedTrackIds.has(track.id)
        || (track.type === 'midi' && (track.midi_clips || []).some(clip => !clip.disabled && (clip.notes || []).length))
        || vocalTrackUsesGuidePreview(track, track.playbackSources.length))
      .map(track => track.id)
    let orderedBuses: BusTrack[]
    try {
      orderedBuses = busTopology(targetProject)
    } catch (error) {
      console.warn('Playback routing graph is invalid', error)
      setError(error instanceof Error ? error.message : String(error))
      return false
    }
    if (isStale()) return false
    playback.current.ctx = ctx
    const renderedTrackById = new Map(renderedTracks.map(item => [item.id, item]))
    const latencyProject: Project = {
      ...targetProject,
      tracks: targetProject.tracks.map(track => {
        const rendered = renderedTrackById.get(track.id)
        return rendered ? { ...track, effects: rendered.effects } : track
      }),
    }
    const routingLatencyPlan = planRoutingLatency(latencyProject, ctx.sampleRate, effectChainLatencySeconds, zeroLatencyDirectMasterSourceIds, audibleSourceTrackIds)
    const masterInput = ctx.createGain()
    masterInput.gain.value = projectMasterVolume(targetProject)
    const masterPreFader = ctx.createGain()
    const masterEffectNodes: AudioNode[] = []
    const nextRoutingDelayNodes: DelayNode[] = []
    const nextSources: (AudioBufferSourceNode | OscillatorNode)[] = []
    const nextTransitionGains: GainNode[] = []
    const masterAnalyser = ctx.createAnalyser()
    masterAnalyser.fftSize = 512
    const masterSplitter = ctx.createChannelSplitter(2)
    const masterLeftAnalyser = ctx.createAnalyser()
    masterLeftAnalyser.fftSize = 512
    const masterRightAnalyser = ctx.createAnalyser()
    masterRightAnalyser.fftSize = 512
    let nextLoudnessFeed: GainNode | undefined
    const cleanupUncommittedMaster = () => {
      unregisterCompressorMeters(meterOwner)
      masterEffectNodes.forEach(node => { try { node.disconnect() } catch {} })
      try { masterPreFader.disconnect() } catch {}
      try { masterInput.disconnect() } catch {}
      try { masterAnalyser.disconnect() } catch {}
      try { masterSplitter.disconnect() } catch {}
      try { masterLeftAnalyser.disconnect() } catch {}
      try { masterRightAnalyser.disconnect() } catch {}
      if (nextLoudnessFeed && playback.current.loudnessNode) {
        try { nextLoudnessFeed.disconnect(playback.current.loudnessNode) } catch {}
      }
    }
    const cleanupUncommittedGraph = () => {
      nextSources.forEach(source => {
        try { source.stop() } catch {}
        try { source.disconnect() } catch {}
      })
      nextTransitionGains.forEach(node => { try { node.disconnect() } catch {} })
      nextRoutingDelayNodes.forEach(node => { try { node.disconnect() } catch {} })
      Object.values(nextAnalysers).forEach(node => { try { node.disconnect() } catch {} })
      cleanupUncommittedMaster()
    }
    let graphCommitted = false
    try {
    effectChainTail(ctx, masterPreFader, targetProject.master_effects, masterEffectNodes, meterOwner).connect(masterInput)
    masterInput.connect(masterAnalyser)
    masterInput.connect(masterSplitter)
    masterSplitter.connect(masterLeftAnalyser, 0)
    masterSplitter.connect(masterRightAnalyser, 1)
    masterAnalyser.connect(ctx.destination)
    try {
      if (ctx.audioWorklet) {
        await ensureLoudnessWorklet(ctx)
        if (isStale()) {
          cleanupUncommittedMaster()
          return false
        }
        let loudnessNode = playback.current.loudnessNode
        let loudnessSink = playback.current.loudnessSink
        if (!loudnessNode || !loudnessSink || loudnessNode.context !== ctx) {
          loudnessNode = new AudioWorkletNode(ctx, 'bdf-studio-loudness', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2] })
          loudnessSink = ctx.createGain()
          loudnessSink.gain.value = 0
          loudnessNode.connect(loudnessSink)
          loudnessSink.connect(ctx.destination)
          loudnessNode.port.onmessage = event => {
            if (playback.current.loudnessNode !== loudnessNode) return
            const data = event.data || {}
            if (Number(data.epoch ?? 0) !== (loudnessResetEpochs.get(loudnessNode) ?? 0)) return
            const reading = playback.current.loudness
            reading.available = true
            reading.exact48k = Boolean(data.exact48k)
            reading.sampleRate = Number(data.sampleRate || ctx.sampleRate)
            reading.momentary = Number(data.momentary ?? -120)
            reading.shortTerm = Number(data.shortTerm ?? -120)
            reading.integrated = Number(data.integrated ?? -120)
            reading.truePeakDb = Number(data.truePeakDb ?? -120)
            reading.maxMomentary = Math.max(reading.maxMomentary, reading.momentary)
            reading.maxShortTerm = Math.max(reading.maxShortTerm, reading.shortTerm)
            reading.history.push({ time: performance.now() / 1000, momentary: reading.momentary, shortTerm: reading.shortTerm })
            if (reading.history.length > 180) reading.history.splice(0, reading.history.length - 180)
          }
          playback.current.loudnessNode = loudnessNode
          playback.current.loudnessSink = loudnessSink
        }
        masterInput.connect(loudnessNode)
        nextLoudnessFeed = masterInput
      }
    } catch {
      playback.current.loudness.available = false
    }
    if (isStale()) {
      cleanupUncommittedMaster()
      return false
    }
    if (!continuous && !deferred) {
      const startedAtMs = performance.now()
      playback.current.pendingSeekTicks = null
      playback.current.startMs = startedAtMs
      playback.current.startTicks = startTicks
      playback.current.startContextTime = ctx?.currentTime || 0
      if (midiSessionRef.current && !midiSessionRef.current.playbackWasRunning && midiSessionRef.current.playbackStartMs === null) {
        midiSessionRef.current.playbackStartMs = startedAtMs
      }
    }
    const baseClock = deferred ? deferredStartClock! : ctx.currentTime
    if (deferred && baseClock <= ctx.currentTime + 0.003) {
      cleanupUncommittedMaster()
      return false
    }
    const scheduleOffsetSeconds = continuous && !deferred
      ? ticksToSeconds(targetProject, playback.current.startTicks) + (baseClock - playback.current.startContextTime)
      : ticksToSeconds(targetProject, startTicks)
    const busGraphs = new Map<string, { input: GainNode; output: AnalyserNode }>()
    let maxRoutingDelaySeconds = 0
    const connectOutputToTarget = (outputNode: AudioNode, sourceId: string, target: string, kind: 'direct' | 'send', sendId?: string, sendLevel = 1) => {
      const targetNode = target === MASTER_OUTPUT_TARGET ? masterPreFader : busGraphs.get(target)?.input
      if (!targetNode) return
      let tail: AudioNode = outputNode
      const edge = routingLatencyPlan.edges[routingEdgeKey(sourceId, target, kind, sendId)]
      if (edge?.delaySeconds > 0.000001) {
        const delay = ctx.createDelay(Math.max(0.05, edge.delaySeconds + 0.01))
        delay.delayTime.value = edge.delaySeconds
        nextRoutingDelayNodes.push(delay)
        maxRoutingDelaySeconds = Math.max(maxRoutingDelaySeconds, edge.delaySeconds)
        tail.connect(delay)
        tail = delay
      }
      if (kind === 'send') {
        const sendGain = ctx.createGain()
        sendGain.gain.value = Math.max(0, Math.min(2, sendLevel))
        tail.connect(sendGain)
        tail = sendGain
      }
      tail.connect(targetNode)
    }
    const connectOwnerOutputs = (owner: Track | BusTrack, outputNode: AudioNode) => {
      connectOutputToTarget(outputNode, owner.id, routingOutputTarget(owner), 'direct')
      for (const send of activeSends(owner)) connectOutputToTarget(outputNode, owner.id, send.target_bus_id, 'send', send.id, send.level)
    }
    const connectDirectMasterZeroSource = (sourceId: string, outputNode: AudioNode) => {
      connectOutputToTarget(outputNode, sourceId, MASTER_OUTPUT_TARGET, 'direct')
    }
    for (const bus of orderedBuses) {
      const input = ctx.createGain()
      input.gain.value = bus.mute ? 0 : 1
      const volume = ctx.createGain()
      volume.gain.value = bus.volume
      const panner = ctx.createStereoPanner()
      panner.pan.value = bus.pan
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 512
      effectChainTail(ctx, input, bus.effects, undefined, meterOwner).connect(volume)
      volume.connect(panner).connect(analyser)
      busGraphs.set(bus.id, { input, output: analyser })
      nextAnalysers[bus.id] = analyser
      nextLiveBusNodes[bus.id] = { mute: input, volume, panner }
    }
    for (const bus of orderedBuses) {
      const graph = busGraphs.get(bus.id)
      if (graph) connectOwnerOutputs(bus, graph.output)
    }
    const trackInputs = new Map<string, GainNode>()
    const inputForTrack = (track: Track) => {
      const existing = trackInputs.get(track.id)
      if (existing) return existing
      const input = ctx.createGain()
      const volume = ctx.createGain()
      volume.gain.value = track.volume
      const panner = ctx.createStereoPanner()
      panner.pan.value = track.pan
      const muteGate = ctx.createGain()
      muteGate.gain.value = isTrackAudibleNow(track) ? 1 : 0
      scheduleTrackMixAutomation(volume.gain, ctx, targetProject, track, 'volume', track.volume, scheduleOffsetSeconds, baseClock)
      scheduleTrackMixAutomation(panner.pan, ctx, targetProject, track, 'pan', track.pan, scheduleOffsetSeconds, baseClock)
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 512
      const roomNodes: AudioNode[] = []
      const roomTail = roomEffectTail(ctx, input, targetProject, track, roomNodes)
      if (new URLSearchParams(window.location.search).has('bdf_studio_playback_diagnostics')) {
        const diagnostics = ((window as any).__bdfStudioRoomPlaybackDiagnostics ||= {})
        diagnostics[track.id] = {
          nodeTypes: roomNodes.map(node => node.constructor.name),
          wetDelaySeconds: roomNodes[1] instanceof DelayNode ? roomNodes[1].delayTime.value : 0,
          wetGain: roomNodes[3] instanceof GainNode ? roomNodes[3].gain.value : 0,
          distanceGain: roomNodes[5] instanceof GainNode ? roomNodes[5].gain.value : 1,
          spatialPan: roomNodes[6] instanceof StereoPannerNode ? roomNodes[6].pan.value : 0,
          returnsSpatialPanner: roomNodes.length === 7 && roomTail === roomNodes[6],
        }
      }
      effectChainTail(ctx, roomTail, track.effects, undefined, meterOwner).connect(volume)
      volume.connect(panner).connect(muteGate).connect(analyser)
      connectOwnerOutputs(track, analyser)
      nextAnalysers[track.id] = analyser
      nextLiveTrackNodes[track.id] = {
        gate: muteGate,
        volume,
        panner,
        hasVolumeAuto: Boolean(track.automation?.volume?.length),
        hasPanAuto: Boolean(track.automation?.pan?.length),
      }
      trackInputs.set(track.id, input)
      return input
    }
    const pendingSourceStarts: { source: AudioBufferSourceNode; when: number; offset: number; duration: number }[] = []
    for (const item of tracksAndBuffers) {
      if (!item || !ctx) continue
      const source = ctx.createBufferSource()
      source.buffer = item.buffer
      const transitionGain = ctx.createGain()
      transitionGain.gain.value = transitionFadeInSeconds > 0.001 ? 0.0001 : 1
      const gain = ctx.createGain()
      const clipGain = Math.pow(10, (item.gainDb || 0) / 20)
      const baseGain = clipGain
      gain.gain.value = baseGain
      source.connect(transitionGain).connect(gain).connect(inputForTrack(item.track))
      const rawStartSeconds = ticksToSeconds(targetProject, item.sourceStartTicks)
      const prerollSeconds = Math.max(0, Number(item.prerollSeconds || 0))
      const prerollClipped = Math.max(0, prerollSeconds - rawStartSeconds)
      const sourceStartSeconds = Math.max(0, rawStartSeconds - prerollSeconds)
      const sourceOffsetSeconds = secondsBetweenTicks(targetProject, item.sourceStartTicks - item.sourceOffsetTicks, item.sourceStartTicks) + prerollClipped
      const clipDurationSeconds = item.sourceDurationTicks
        ? tickDurationSeconds(targetProject, item.sourceStartTicks, item.sourceDurationTicks)
        : Math.max(0, item.buffer.duration - sourceOffsetSeconds)
      const localOffset = scheduleOffsetSeconds - sourceStartSeconds
      const clipStartClock = baseClock - localOffset
      const effectiveDurationTicks = item.sourceDurationTicks != null
        ? Math.max(0, item.sourceDurationTicks)
        : Math.max(0, secondsToTicks(targetProject, rawStartSeconds + clipDurationSeconds) - item.sourceStartTicks)
      const clampedFadeInTicks = Math.min(Math.max(0, item.fadeInTicks || 0), effectiveDurationTicks)
      const clampedFadeOutTicks = Math.min(Math.max(0, item.fadeOutTicks || 0), Math.max(0, effectiveDurationTicks - clampedFadeInTicks))
      const fadeInSeconds = tickDurationSeconds(targetProject, item.sourceStartTicks, clampedFadeInTicks)
      const clipEndTicks = item.sourceStartTicks + effectiveDurationTicks
      const fadeOutSeconds = effectiveDurationTicks > 0
        ? tickDurationSeconds(targetProject, clipEndTicks - clampedFadeOutTicks, clampedFadeOutTicks)
        : 0
      const positionNow = Math.max(0, localOffset)
      const vocalDisabledSpans = !item.clip && item.track.type === 'vocal' && !item.vocalIndependent
        ? ((item.track.vocal_clips || []) as any[]).filter(clip => clip.disabled).map(clip => ({ start: Number(clip.start_ticks), end: Number(clip.start_ticks) + Number(clip.duration_ticks) }))
        : []
      const fadeGainAt = (position: number) => {
        const manual = Math.min(
          fadeInSeconds ? Math.max(0, Math.min(1, position / fadeInSeconds)) : 1,
          fadeOutSeconds ? Math.max(0, Math.min(1, (clipDurationSeconds - position) / fadeOutSeconds)) : 1,
        )
        const timelinePosition = secondsToTicks(targetProject, sourceStartSeconds + position)
        const vocalMute = vocalDisabledSpans.some(span => timelinePosition >= span.start && timelinePosition < span.end) ? 0 : 1
        if (!item.clip) return manual * vocalMute
        return manual * vocalMute * crossfadeGainAt(item.track, item.clip, timelinePosition)
      }
      const automationPositions = new Set<number>([positionNow, clipDurationSeconds])
      for (const span of vocalDisabledSpans) {
        for (const boundaryTicks of [span.start, span.end]) {
          const boundaryPosition = secondsBetweenTicks(targetProject, item.sourceStartTicks, boundaryTicks)
          automationPositions.add(boundaryPosition - 0.008)
          automationPositions.add(boundaryPosition)
          automationPositions.add(boundaryPosition + 0.008)
        }
      }
      if (fadeInSeconds > 0.001) automationPositions.add(fadeInSeconds)
      if (fadeOutSeconds > 0.001) automationPositions.add(clipDurationSeconds - fadeOutSeconds)
      if (item.clip) {
        for (const interval of crossfadeIntervals(item.track, item.clip)) {
          for (let step = 0; step <= 12; step++) {
            const ticks = interval.startTicks + (interval.endTicks - interval.startTicks) * step / 12
            automationPositions.add(secondsBetweenTicks(targetProject, item.sourceStartTicks, ticks))
          }
        }
      }
      const audibleStartClock = Math.max(baseClock, clipStartClock + positionNow)
      gain.gain.setValueAtTime(Math.max(0.0001, baseGain * fadeGainAt(positionNow)), audibleStartClock)
      let lastClock = audibleStartClock
      for (const position of Array.from(automationPositions).sort((a, b) => a - b)) {
        if (position <= positionNow + 0.0001 || position > clipDurationSeconds + 0.0001) continue
        const clock = clipStartClock + position
        if (clock <= baseClock + 0.001 || clock <= lastClock + 0.0005) continue
        gain.gain.linearRampToValueAtTime(Math.max(0.0001, baseGain * fadeGainAt(position)), clock)
        lastClock = clock
      }
      let scheduled = false
      if (localOffset >= 0 && localOffset < clipDurationSeconds) {
        const audioOffset = sourceOffsetSeconds + localOffset
        if (audioOffset >= 0 && audioOffset < item.buffer.duration) {
          const remaining = Math.max(0.01, Math.min(clipDurationSeconds - localOffset, item.buffer.duration - audioOffset))
          pendingSourceStarts.push({ source, when: baseClock, offset: audioOffset, duration: remaining })
          scheduled = true
        }
      } else if (localOffset < 0 && sourceOffsetSeconds < item.buffer.duration) {
        const safeOffset = Math.max(0, sourceOffsetSeconds)
        pendingSourceStarts.push({ source, when: baseClock - localOffset, offset: safeOffset, duration: Math.max(0.01, Math.min(clipDurationSeconds, item.buffer.duration - safeOffset)) })
        scheduled = true
      }
      if (transitionFadeInSeconds > 0.001) {
        const now = baseClock
        const curve = new Float32Array(17)
        for (let step = 0; step < curve.length; step++) curve[step] = Math.max(0.0001, Math.sin((step / (curve.length - 1)) * Math.PI / 2))
        transitionGain.gain.setValueCurveAtTime(curve, now, transitionFadeInSeconds)
      }
      if (scheduled) nextSources.push(source)
      else { try { source.disconnect() } catch {} }
      nextTransitionGains.push(transitionGain)
    }
    if (chordBuffer && chordState) {
      const source = ctx.createBufferSource()
      source.buffer = chordBuffer
      const transitionGain = ctx.createGain()
      transitionGain.gain.value = transitionFadeInSeconds > 0.001 ? 0.0001 : 1
      const gain = ctx.createGain()
      gain.gain.value = Math.max(0, Math.min(2, chordState.volume ?? 0.8))
      source.connect(transitionGain).connect(gain)
      connectDirectMasterZeroSource('bdf-studio-chord-track', gain)
      const localOffset = scheduleOffsetSeconds
      let chordScheduled = false
      if (localOffset >= 0 && localOffset < chordBuffer.duration) {
        pendingSourceStarts.push({ source, when: baseClock, offset: localOffset, duration: Math.max(0.01, chordBuffer.duration - localOffset) })
        chordScheduled = true
      } else if (localOffset < 0) {
        pendingSourceStarts.push({ source, when: baseClock - localOffset, offset: 0, duration: Math.max(0.01, chordBuffer.duration) })
        chordScheduled = true
      }
      if (chordScheduled) {
        nextSources.push(source)
        nextTransitionGains.push(transitionGain)
        if (transitionFadeInSeconds > 0.001) {
          const curve = new Float32Array(17)
          for (let step = 0; step < curve.length; step++) curve[step] = Math.max(0.0001, Math.sin((step / (curve.length - 1)) * Math.PI / 2))
          transitionGain.gain.setValueCurveAtTime(curve, baseClock, transitionFadeInSeconds)
        }
      } else {
        try { source.disconnect() } catch {}
        try { transitionGain.disconnect() } catch {}
        try { gain.disconnect() } catch {}
      }
    }
    for (const track of playable) {
      if (track.type !== 'midi') continue
      let midiTransitionGain: GainNode | null = null
      const ensureMidiTransitionGain = () => {
        if (midiTransitionGain) return midiTransitionGain
        const tg = ctx.createGain()
        tg.gain.value = 1
        if (transitionFadeInSeconds > 0) {
          const curve = new Float32Array(17)
          for (let step = 0; step < curve.length; step++) curve[step] = Math.max(0.0001, Math.sin((step / (curve.length - 1)) * Math.PI / 2))
          tg.gain.setValueCurveAtTime(curve, baseClock, transitionFadeInSeconds)
        }
        tg.connect(inputForTrack(track))
        nextTransitionGains.push(tg)
        midiTransitionGain = tg
        return tg
      }
      for (const clip of [...(track.midi_clips || [])].sort((a, b) => a.start_ticks - b.start_ticks)) {
        if (clip.disabled) continue
        for (const note of clip.notes || []) {
          const localStart = Math.max(0, note.start_ticks)
          const localEnd = Math.min(clip.duration_ticks, note.start_ticks + note.duration_ticks)
          if (localEnd <= localStart) continue
          const absoluteStart = clip.start_ticks + localStart
          const absoluteEnd = clip.start_ticks + localEnd
          const noteStartSeconds = ticksToSeconds(targetProject, absoluteStart)
          const noteEndSeconds = ticksToSeconds(targetProject, absoluteEnd)
          const startClock = baseClock + (noteStartSeconds - scheduleOffsetSeconds)
          const endClock = baseClock + (noteEndSeconds - scheduleOffsetSeconds)
          if (endClock <= baseClock + 0.004) continue
          const start = Math.max(baseClock, startClock)
          const stop = Math.max(start + 0.025, endClock + 0.07)
          const frequency = 440 * Math.pow(2, (note.pitch - 69) / 12)
          const osc = ctx.createOscillator()
          osc.type = 'triangle'
          osc.frequency.value = frequency
          const harmonic = ctx.createOscillator()
          harmonic.type = 'sine'
          harmonic.frequency.value = frequency * 2
          const harmonicGain = ctx.createGain()
          harmonicGain.gain.value = 0.18
          const noteGain = ctx.createGain()
          const velocityGain = 0.055 + (Math.max(1, Math.min(127, note.velocity)) / 127) * 0.12
          const releaseStart = Math.max(start + 0.01, Math.min(stop - 0.01, endClock - 0.018))
          const attackEnd = Math.min(start + 0.008, start + (releaseStart - start) * 0.5)
          const decayEnd = Math.min(start + Math.min(0.42, Math.max(0.08, (stop - start) * 0.45)), releaseStart)
          noteGain.gain.setValueAtTime(0.0001, start)
          noteGain.gain.exponentialRampToValueAtTime(velocityGain, attackEnd)
          if (decayEnd > attackEnd + 0.002) {
            noteGain.gain.exponentialRampToValueAtTime(Math.max(0.0002, velocityGain * 0.38), decayEnd)
          }
          noteGain.gain.setTargetAtTime(0.0001, releaseStart, 0.018)
          const clipGain = ctx.createGain()
          const clipStartSeconds = ticksToSeconds(targetProject, clip.start_ticks)
          const clipDurationSeconds = tickDurationSeconds(targetProject, clip.start_ticks, clip.duration_ticks)
          const clipStartClock = baseClock + (clipStartSeconds - scheduleOffsetSeconds)
          const pitchBendPoints = clip.controller_curves?.pitch_bend || []
          if (pitchBendPoints.length) {
            const bendSteps = 25
            const bendCurve = new Float32Array(bendSteps)
            const harmonicBendCurve = new Float32Array(bendSteps)
            for (let step = 0; step < bendSteps; step++) {
              const clock = start + (stop - start) * step / (bendSteps - 1)
              const clipPosition = Math.max(0, clock - clipStartClock)
              const absoluteTick = secondsToTicks(targetProject, clipStartSeconds + clipPosition)
              const bend = midiControllerValueAt(pitchBendPoints, absoluteTick - clip.start_ticks)
              const ratio = Math.pow(2, ((bend / 8192) * 2) / 12)
              bendCurve[step] = frequency * ratio
              harmonicBendCurve[step] = frequency * 2 * ratio
            }
            const bendDuration = Math.max(0.001, stop - start)
            osc.frequency.setValueCurveAtTime(bendCurve, start, bendDuration)
            harmonic.frequency.setValueCurveAtTime(harmonicBendCurve, start, bendDuration)
          }
          const clipDur = Math.max(0, clip.duration_ticks || 0)
          const clampedMidiFadeIn = Math.min(Math.max(0, clip.fade_in_ticks || 0), clipDur)
          const clampedMidiFadeOut = Math.min(Math.max(0, clip.fade_out_ticks || 0), Math.max(0, clipDur - clampedMidiFadeIn))
          const fadeInSeconds = tickDurationSeconds(targetProject, clip.start_ticks, clampedMidiFadeIn)
          const clipEndTicks = clip.start_ticks + clipDur
          const fadeOutSeconds = tickDurationSeconds(targetProject, clipEndTicks - clampedMidiFadeOut, clampedMidiFadeOut)
          const manualFadeAt = (position: number) => Math.min(
            fadeInSeconds ? Math.max(0, Math.min(1, position / fadeInSeconds)) : 1,
            fadeOutSeconds ? Math.max(0, Math.min(1, (clipDurationSeconds - position) / fadeOutSeconds)) : 1,
          )
          const curveSteps = 25
          const curve = new Float32Array(curveSteps)
          for (let step = 0; step < curveSteps; step++) {
            const clock = start + (stop - start) * step / (curveSteps - 1)
            const position = Math.max(0, Math.min(clipDurationSeconds, clock - clipStartClock))
            const timelinePosition = secondsToTicks(targetProject, clipStartSeconds + position)
            curve[step] = Math.max(0.000001, manualFadeAt(position) * midiCrossfadeGainAt(track, clip, timelinePosition))
          }
          clipGain.gain.setValueCurveAtTime(curve, start, Math.max(0.001, stop - start))
          osc.connect(noteGain)
          harmonic.connect(harmonicGain).connect(noteGain)
          noteGain.connect(clipGain).connect(ensureMidiTransitionGain())
          osc.start(start)
          harmonic.start(start)
          osc.stop(stop)
          harmonic.stop(stop)
          nextSources.push(osc, harmonic)
        }
      }
    }
    let guideNoteCount = 0
    const pendingGuideNotes: {
      startClock: number
      endClock: number
      pitch: number
      velocity: number
      filter: BiquadFilterNode
    }[] = []
    for (const track of playable) {
      if (!vocalTrackUsesGuidePreview(track, track.playbackSources.length)) continue
      const filter = ctx.createBiquadFilter()
      filter.type = 'lowpass'
      filter.frequency.value = 1800
      filter.Q.value = 0.7
      const guideTransitionGain = ctx.createGain()
      guideTransitionGain.gain.value = 1
      if (transitionFadeInSeconds > 0) {
        const curve = new Float32Array(17)
        for (let step = 0; step < curve.length; step++) curve[step] = Math.max(0.0001, Math.sin((step / (curve.length - 1)) * Math.PI / 2))
        guideTransitionGain.gain.setValueCurveAtTime(curve, baseClock, transitionFadeInSeconds)
      }
      filter.connect(guideTransitionGain).connect(inputForTrack(track))
      nextTransitionGains.push(guideTransitionGain)
      let bucketStart = Number.NEGATIVE_INFINITY
      let bucketCount = 0
      for (const note of activeVocalGuideNotes(track)) {
        const noteStartSeconds = ticksToSeconds(targetProject, note.start_ticks)
        const noteEndSeconds = ticksToSeconds(targetProject, note.start_ticks + note.duration_ticks)
        const startClock = baseClock + (noteStartSeconds - scheduleOffsetSeconds)
        const endClock = baseClock + (noteEndSeconds - scheduleOffsetSeconds)
        if (endClock <= baseClock + 0.004) continue
        if (startClock - bucketStart < 0.015) {
          if (bucketCount >= 4) continue
          bucketCount += 1
        } else {
          bucketStart = startClock
          bucketCount = 1
        }
        pendingGuideNotes.push({
          startClock,
          endClock,
          pitch: note.pitch,
          velocity: note.velocity ?? 96,
          filter,
        })
      }
    }
    pendingGuideNotes.sort((a, b) => a.startClock - b.startClock)
    let guideCursor = 0
    const scheduleGuideChunk = (horizonClock: number, sink: (AudioBufferSourceNode | OscillatorNode)[]) => {
      while (guideCursor < pendingGuideNotes.length && pendingGuideNotes[guideCursor].startClock <= horizonClock) {
        const entry = pendingGuideNotes[guideCursor++]
        const start = Math.max(baseClock, entry.startClock)
        const stop = Math.max(start + 0.03, entry.endClock + 0.06)
        const frequency = 440 * Math.pow(2, (entry.pitch - 69) / 12)
        const osc = ctx.createOscillator()
        osc.type = 'triangle'
        osc.frequency.value = frequency
        const harmonic = ctx.createOscillator()
        harmonic.type = 'sine'
        harmonic.frequency.value = frequency * 2
        const harmonicGain = ctx.createGain()
        harmonicGain.gain.value = 0.16
        const noteGain = ctx.createGain()
        const velocityGain = 0.05 + (Math.max(1, Math.min(127, entry.velocity)) / 127) * 0.11
        const releaseStart = Math.max(start + 0.018, Math.min(stop - 0.01, entry.endClock - 0.015))
        const attackEnd = Math.min(start + 0.014, start + (releaseStart - start) * 0.5)
        const decayStart = start + 0.04
        noteGain.gain.setValueAtTime(0.0001, start)
        noteGain.gain.exponentialRampToValueAtTime(velocityGain, attackEnd)
        if (decayStart < releaseStart - 0.002) {
          noteGain.gain.setTargetAtTime(Math.max(0.0002, velocityGain * 0.65), decayStart, 0.12)
        }
        noteGain.gain.setTargetAtTime(0.0001, releaseStart, 0.045)
        osc.connect(noteGain)
        harmonic.connect(harmonicGain).connect(noteGain)
        noteGain.connect(entry.filter)
        osc.start(start)
        harmonic.start(start)
        osc.stop(stop)
        harmonic.stop(stop)
        sink.push(osc, harmonic)
        guideNoteCount += 1
      }
      ;(window as any).__bdfStudioVocalGuidePreviewCount = guideNoteCount
    }
    scheduleGuideChunk(baseClock + 1.25, nextSources)
    const startGuidePump = guideCursor < pendingGuideNotes.length ? () => {
      if (playback.current.guideTimer !== undefined) {
        window.clearInterval(playback.current.guideTimer)
        playback.current.guideTimer = undefined
      }
      const timerId = window.setInterval(() => {
        if (playback.current.generation !== generation || !playback.current.ctx) {
          window.clearInterval(timerId)
          if (playback.current.guideTimer === timerId) playback.current.guideTimer = undefined
          return
        }
        scheduleGuideChunk(ctx.currentTime + 1.25, playback.current.sources)
        if (guideCursor >= pendingGuideNotes.length) {
          window.clearInterval(timerId)
          if (playback.current.guideTimer === timerId) playback.current.guideTimer = undefined
        }
      }, 250)
      playback.current.guideTimer = timerId
    } : undefined
    if (isStale()) {
      nextTransitionGains.forEach(node => { try { node.disconnect() } catch {} })
      nextRoutingDelayNodes.forEach(node => { try { node.disconnect() } catch {} })
      Object.values(nextAnalysers).forEach(node => { try { node.disconnect() } catch {} })
      cleanupUncommittedMaster()
      return false
    }
    maxRoutingDelaySeconds = Math.max(maxRoutingDelaySeconds, routingLatencyPlan.masterInputLatencySeconds)
    const graph: PlaybackGraph = {
      project: targetProject,
      sources: nextSources,
      transitionGains: nextTransitionGains,
      analysers: nextAnalysers,
      liveTrackNodes: nextLiveTrackNodes,
      liveBusNodes: nextLiveBusNodes,
      routingDelayNodes: nextRoutingDelayNodes,
      maxRoutingDelaySeconds,
      masterAnalyser,
      masterSplitter,
      masterLeftAnalyser,
      masterRightAnalyser,
      masterInput,
      loudnessFeed: nextLoudnessFeed,
      startTicks,
      startContextTime: baseClock,
      meterOwner,
      startGuidePump,
    }
    if (deferred) {
      if (isStale() || !playback.current.ctx || playback.current.ctx.state === 'closed') {
        cleanupUncommittedGraph()
        return false
      }
      stopActiveSourcesAt(baseClock)
      capMetronomeSessionsAt(baseClock)
      playback.current.pendingGraph = graph
      graphCommitted = true
      scheduleMetronome(targetProject, startTicks, baseClock, undefined, false)
    } else {
      const oldMeterOwner = playback.current.meterOwner
      if (playback.current.guideTimer !== undefined) {
        window.clearInterval(playback.current.guideTimer)
        playback.current.guideTimer = undefined
      }
      playback.current.sources = nextSources
      playback.current.transitionGains = nextTransitionGains
      playback.current.analysers = nextAnalysers
      playback.current.liveTrackNodes = nextLiveTrackNodes
      playback.current.liveBusNodes = nextLiveBusNodes
      playback.current.routingDelayNodes = nextRoutingDelayNodes
      playback.current.maxRoutingDelaySeconds = maxRoutingDelaySeconds
      playback.current.masterAnalyser = masterAnalyser
      playback.current.masterSplitter = masterSplitter
      playback.current.masterLeftAnalyser = masterLeftAnalyser
      playback.current.masterRightAnalyser = masterRightAnalyser
      playback.current.masterInput = masterInput
      playback.current.loudnessFeed = nextLoudnessFeed
      playback.current.timingProject = targetProject
      playback.current.meterOwner = meterOwner
      graphCommitted = true
      if (oldMeterOwner && oldMeterOwner !== meterOwner) window.setTimeout(() => unregisterCompressorMeters(oldMeterOwner), 160)
      startGuidePump?.()
      scheduleMetronome(targetProject)
    }
    // Commit the graph before starting sources. This makes cancellation race-safe:
    // a stop either happens before this synchronous commit (no source ever starts)
    // or after the sources are visible in playback.current and can really be stopped.
    for (const pending of pendingSourceStarts) pending.source.start(pending.when, pending.offset, pending.duration)
    return true
    } catch (err) {
      if (graphCommitted) {
        stopPlaybackAudioRef.current()
        playback.current.lastFailedTeardownGen = playback.current.generation
      } else {
        cleanupUncommittedGraph()
      }
      throw err
    }
  }, [scheduleMetronome, stopActiveSourcesAt, capMetronomeSessionsAt, invalidatePlaybackOutput])

  const seekTransport = useCallback((ticks: number) => {
    const target = Math.max(0, Math.floor(ticks))
    playbackAnchorTicksRef.current = target
    setPlayheadTicks(target)
    setClipEditorAnchorTicks(target)
    if (selectedVocalClipId) {
      const owner = projectRef.current?.tracks.find(track => (track.vocal_clips || []).some(clip => clip.id === selectedVocalClipId))
      const clip = owner?.vocal_clips?.find(item => item.id === selectedVocalClipId)
      if (clip && !(target >= clip.start_ticks && target < clip.start_ticks + clip.duration_ticks)) setSelectedVocalClipId(undefined)
    }
    if (!playing) return
    const current = projectRef.current
    if (!current) return
    stopPlaybackAudio()
    playback.current.pendingSeekTicks = target
    playback.current.startTicks = target
    playback.current.startMs = performance.now()
    playbackSnapshotRef.current = playbackAudioSnapshot(current, addLayerAuditionRef.current)
    const schedulePromise = schedulePlayback(current, target)
    const seekGeneration = playback.current.generation
    void schedulePromise.then(ok => {
      if (!ok) {
        if (playback.current.generation !== seekGeneration) return
        if (playback.current.pendingSeekTicks === target) playback.current.pendingSeekTicks = null
        if (!playback.current.ctx && !playback.current.starting) {
          setPlaying(false)
          cancelAnimationFrame(playback.current.raf)
        }
      }
    }).catch((err: any) => {
      const ownTeardown = playback.current.lastFailedTeardownGen === playback.current.generation
        && playback.current.generation === seekGeneration + 1
        && !playback.current.ctx
        && !playback.current.starting
      if (playback.current.generation !== seekGeneration && !ownTeardown) return
      if (ownTeardown) playback.current.lastFailedTeardownGen = null
      if (playback.current.pendingSeekTicks === target) playback.current.pendingSeekTicks = null
      if (!ownTeardown) stopPlaybackAudio()
      setPlaying(false)
      cancelAnimationFrame(playback.current.raf)
      setError(err?.message || String(err))
    })
  }, [playing, schedulePlayback, stopPlaybackAudio, selectedVocalClipId])

  seekTransportRef.current = seekTransport

  // Apply live track/bus mute, solo, volume, and pan smoothly without tearing down AudioBufferSourceNodes.
  useEffect(() => {
    if (!playing || !project) return
    const ctx = playback.current.ctx
    if (!ctx || ctx.state === 'closed') return
    const now = ctx.currentTime
    const anySolo = project.tracks.some(track => track.solo) || Boolean(project.video_track?.solo)
    const applyNodes = (
      trackNodes?: Record<string, LiveTrackMixNodes>,
      busNodes?: Record<string, LiveBusMixNodes>,
    ) => {
      if (trackNodes) {
        for (const track of project.tracks) {
          const nodes = trackNodes[track.id]
          if (!nodes) continue
          const audibleNow = !track.mute && (!anySolo || Boolean(track.solo))
          try { nodes.gate.gain.setTargetAtTime(audibleNow ? 1 : 0, now, 0.01) } catch {}
          if (!nodes.hasVolumeAuto) {
            try { nodes.volume.gain.setTargetAtTime(Math.max(0, Math.min(2, track.volume)), now, 0.012) } catch {}
          }
          if (!nodes.hasPanAuto) {
            try { nodes.panner.pan.setTargetAtTime(Math.max(-1, Math.min(1, track.pan)), now, 0.012) } catch {}
          }
        }
      }
      if (busNodes) {
        for (const bus of project.buses || []) {
          const nodes = busNodes[bus.id]
          if (!nodes) continue
          try { nodes.mute.gain.setTargetAtTime(bus.mute ? 0 : 1, now, 0.01) } catch {}
          try { nodes.volume.gain.setTargetAtTime(Math.max(0, Math.min(2, bus.volume)), now, 0.012) } catch {}
          try { nodes.panner.pan.setTargetAtTime(Math.max(-1, Math.min(1, bus.pan)), now, 0.012) } catch {}
        }
      }
    }
    applyNodes(playback.current.liveTrackNodes, playback.current.liveBusNodes)
    if (playback.current.pendingGraph) {
      applyNodes(playback.current.pendingGraph.liveTrackNodes, playback.current.pendingGraph.liveBusNodes)
    }
  }, [playing, project])

  useEffect(() => {
    if (!playing || !project) {
      playbackSnapshotRef.current = ''
      if (playbackRebuildTimer.current) {
        window.clearTimeout(playbackRebuildTimer.current)
        playbackRebuildTimer.current = null
      }
      return
    }
    const snapshot = playbackAudioSnapshot(project, addLayerAuditionRef.current)
    if (!playbackSnapshotRef.current) {
      playbackSnapshotRef.current = snapshot
      return
    }
    if (snapshot === playbackSnapshotRef.current) return
    playbackSnapshotRef.current = snapshot
    if (playbackRebuildTimer.current) window.clearTimeout(playbackRebuildTimer.current)
    let rebuildDeferCount = 0
    const attemptRebuild = () => {
      playbackRebuildTimer.current = null
      void (async () => {
        const current = projectRef.current
        if (!current || !playing) return
        const ctx = playback.current.ctx
        const activeLoop = loopEnabledRef.current ? loopRangeRef.current : null
        const currentTimingProject = playback.current.timingProject || current
        let boundaryClock: number | null = null
        let boundaryDeferWindow = 0.55
        if (ctx && activeLoop) {
          const epochStartSeconds = ticksToSeconds(currentTimingProject, playback.current.startTicks)
          const loopStartSeconds = ticksToSeconds(currentTimingProject, activeLoop.start)
          const loopEndSeconds = ticksToSeconds(currentTimingProject, activeLoop.end)
          const loopSeconds = Math.max(0.05, loopEndSeconds - loopStartSeconds)
          boundaryDeferWindow = Math.min(0.55, loopSeconds * 0.4)
          boundaryClock = playback.current.startContextTime + loopEndSeconds - epochStartSeconds
        }
        const timeUntilBoundary = ctx && boundaryClock !== null ? boundaryClock - ctx.currentTime : Number.POSITIVE_INFINITY
        if (
          (pendingLoopRestart.current && !pendingLoopRestart.current.failed)
          || loopRestarting.current
          || (playback.current.pendingSeekTicks !== null && playback.current.pendingSeekTicks !== undefined)
          || playback.current.starting
          || (rebuildDeferCount < 6 && timeUntilBoundary > 0 && timeUntilBoundary < boundaryDeferWindow)
        ) {
          rebuildDeferCount += 1
          playbackRebuildTimer.current = window.setTimeout(attemptRebuild, 80)
          return
        }
        const elapsed = ctx ? ctx.currentTime - playback.current.startContextTime : (performance.now() - playback.current.startMs) / 1000
        const timingProject = playback.current.timingProject || current
        const tempoChanged = tempoMapSignature(timingProject) !== tempoMapSignature(current)
        const ticks = secondsToTicks(timingProject, ticksToSeconds(timingProject, playback.current.startTicks) + elapsed)
        fadeOutPlaybackGraph()
        const rebuildPromise = schedulePlayback(current, ticks, Boolean(ctx) && !tempoChanged, 0.09)
        const rebuildGen = playback.current.generation
        try {
          const ok = await rebuildPromise
          if (!ok && playback.current.generation === rebuildGen && !playback.current.starting) {
            stopPlaybackAudio()
            setPlaying(false)
            cancelAnimationFrame(playback.current.raf)
          }
        } catch (err: any) {
          const ownTeardown = playback.current.lastFailedTeardownGen === playback.current.generation
            && playback.current.generation === rebuildGen + 1
            && !playback.current.ctx
            && !playback.current.starting
          if ((playback.current.generation === rebuildGen && !playback.current.starting) || ownTeardown) {
            if (ownTeardown) playback.current.lastFailedTeardownGen = null
            else stopPlaybackAudio()
            setPlaying(false)
            cancelAnimationFrame(playback.current.raf)
            setError(err?.message || String(err))
          }
        }
      })()
    }
    playbackRebuildTimer.current = window.setTimeout(attemptRebuild, 120)
  }, [project, playing, addLayerAudition, schedulePlayback, stopPlaybackAudio, fadeOutPlaybackGraph])

  useEffect(() => {
    if (!playing || !followPlayback || followSuspended || !project) return
    const workspace = document.querySelector<HTMLElement>('.center-workspace')
    const width = Math.max(240, (workspace?.clientWidth || 900) - 64)
    const visibleTicks = (width / Math.max(1, timeline.pxPerBeat)) * project.ppq
    const leadIn = visibleTicks * 0.05
    const leadOut = visibleTicks * 0.85
    const currentScroll = timelineRef.current.scrollTicks
    const position = playheadTicks - currentScroll
    if (position < leadIn || position > leadOut) {
      const targetScroll = Math.max(0, playheadTicks - visibleTicks * 0.18)
      if (Math.abs(targetScroll - currentScroll) > 1) {
        timelineRef.current = { ...timelineRef.current, scrollTicks: targetScroll }
        setLiveScrollTicks(targetScroll)
        publishTimelineScroll(targetScroll)
        setTimeline(current => ({ ...current, scrollTicks: targetScroll }))
      }
    }
  }, [playing, followPlayback, followSuspended, project, playheadTicks, timeline.pxPerBeat, timeline.scrollTicks])

  const previousMetronomeEnabled = useRef(metronomeEnabled)
  useEffect(() => {
    const wasEnabled = previousMetronomeEnabled.current
    previousMetronomeEnabled.current = metronomeEnabled
    if (wasEnabled === metronomeEnabled) return
    if (!metronomeEnabled) {
      clearMetronome()
    } else if (playing && project) {
      scheduleMetronome(project)
    }
  }, [metronomeEnabled, playing, project, clearMetronome, scheduleMetronome])

  const handleUserTimelineChange = useCallback((next: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }) => {
    const prev = timelineRef.current
    if (playing && !options?.systemGenerated && next.scrollTicks !== prev.scrollTicks && next.pxPerBeat === prev.pxPerBeat && !followSuspendedRef.current) setFollowSuspended(true)
    const scrollOnly = next.pxPerBeat === prev.pxPerBeat && next.gridDivision === prev.gridDivision && next.gridMode === prev.gridMode
    timelineRef.current = next
    setLiveScrollTicks(next.scrollTicks)
    if (!scrollOnly) {
      if (timelineRafRef.current) {
        window.cancelAnimationFrame(timelineRafRef.current)
        timelineRafRef.current = 0
      }
      if (timelineSyncTimerRef.current !== null) {
        window.clearTimeout(timelineSyncTimerRef.current)
        timelineSyncTimerRef.current = null
      }
      pendingTimelineRef.current = null
      pendingScrollSourceRef.current = undefined
      publishTimelineScroll(next.scrollTicks)
      setTimeline(next)
      return
    }
    pendingTimelineRef.current = next
    pendingScrollSourceRef.current = options?.sourceId
    if (!timelineRafRef.current) {
      timelineRafRef.current = window.requestAnimationFrame(() => {
        timelineRafRef.current = 0
        const flushed = pendingTimelineRef.current
        pendingTimelineRef.current = null
        pendingScrollSourceRef.current = undefined
        // Broadcast without sourceId suppression so arrangement, clip editors, and global
        // lanes remain smoothly synchronized on every animation frame (DIFF-GAP-FE-01).
        if (flushed) publishTimelineScroll(flushed.scrollTicks)
      })
    }
    if (timelineSyncTimerRef.current !== null) window.clearTimeout(timelineSyncTimerRef.current)
    timelineSyncTimerRef.current = window.setTimeout(() => {
      timelineSyncTimerRef.current = null
      publishTimelineScroll(timelineRef.current.scrollTicks)
      setTimeline(timelineRef.current)
    }, 350)
  }, [playing])

  useEffect(() => {
    playbackAnchorTicksRef.current = null
  }, [project?.id])

  const playToggle = useCallback(async (continueFromPause = false) => {
    if (!project) return
    if (playbackRecoveryTimer.current !== null) {
      window.clearTimeout(playbackRecoveryTimer.current)
      playbackRecoveryTimer.current = null
      playbackRecoveryInFlight.current = false
      playbackRecoveryGeneration.current += 1
    }
    if (playing) {
      if (midiSessionRef.current) finishMidiRecording()
      playbackRecoveryInFlight.current = false
      playbackRecoveryGeneration.current += 1
      playback.current.startToken = undefined
      setPlaying(false)
      stopPlaybackAudio()
      if (!inputMonitorGraphsRef.current.size) suspendSharedPlaybackContext()
      cancelAnimationFrame(playback.current.raf)
      const pausedTicks = continueFromPause
        ? Math.max(0, Math.round(playheadTicks))
        : (playbackAnchorTicksRef.current !== null ? playbackAnchorTicksRef.current : Math.max(0, Math.round(playheadTicks)))
      setPlayheadTicks(pausedTicks)
      setClipEditorAnchorTicks(pausedTicks)
      if (selectedTrackIdRef.current) {
        const pausedTrack = project.tracks.find(item => item.id === selectedTrackIdRef.current)
        if (pausedTrack?.type === 'vocal') {
          const clipAtPause = (pausedTrack.vocal_clips || []).find(
            clip => !clip.disabled && pausedTicks >= clip.start_ticks && pausedTicks < clip.start_ticks + clip.duration_ticks,
          )
          if (clipAtPause) {
            setSelectedVocalClipId(clipAtPause.id)
            setSelectedVocalClipAnchorTicks(pausedTicks)
          }
        }
      }
      return
    }
    if (playback.current.starting) {
      if (!isPlaybackStartStale(playback.current.starting, playback.current.startingSince, performance.now(), 4000)) {
        return
      }
      playback.current.startToken = undefined
      playback.current.starting = false
      playback.current.startingSince = 0
      stopPlaybackAudio()
      cancelAnimationFrame(playback.current.raf)
      invalidatePlaybackOutput()
    }
    if (!playbackRecoveryInFlight.current) playbackRecoveryAttempts.current = 0
    const recoveryGeneration = playbackRecoveryInFlight.current ? playbackRecoveryGeneration.current : null
    playback.current.starting = true
    playback.current.startingSince = performance.now()
    if (!playbackRecoveryInFlight.current) setFollowSuspended(false)
    try {
      playbackSnapshotRef.current = playbackAudioSnapshot(project, addLayerAuditionRef.current)
      const startTicks = continueFromPause
        ? Math.max(0, Math.round(playheadTicks))
        : Math.max(0, Math.round(playbackAnchorTicksRef.current ?? playheadTicks))
      if (continueFromPause) {
        if (playbackAnchorTicksRef.current === null) playbackAnchorTicksRef.current = startTicks
      } else {
        playbackAnchorTicksRef.current = startTicks
      }
      if (startTicks !== Math.round(playheadTicks)) setPlayheadTicks(startTicks)
      setClipEditorAnchorTicks(startTicks)
      const startToken = {}
      playback.current.startToken = startToken
      const scheduled = await withPlaybackTimeout(
        schedulePlayback(project, startTicks),
        12000,
        tr('Playback timed out while initializing audio output. Press Play again.'),
        () => {
          if (playback.current.startToken === startToken) {
            playback.current.startToken = undefined
            stopPlaybackAudio()
            invalidatePlaybackOutput()
          }
        },
      )
      if (playback.current.startToken !== startToken) {
        stopPlaybackAudio()
        cancelAnimationFrame(playback.current.raf)
        return
      }
      if (recoveryGeneration !== null && playbackRecoveryGeneration.current !== recoveryGeneration) {
        playback.current.startToken = undefined
        stopPlaybackAudio()
        cancelAnimationFrame(playback.current.raf)
        return
      }
      if (!scheduled) {
        playback.current.startToken = undefined
        stopPlaybackAudio()
        cancelAnimationFrame(playback.current.raf)
        return
      }
      playback.current.startToken = undefined
      playbackClockProbe.current = playback.current.ctx
        ? { clock: playback.current.ctx.currentTime, wall: performance.now() }
        : { clock: -1, wall: performance.now() }
      cancelAnimationFrame(playback.current.raf)
      const step = () => {
        const current = projectRef.current
        if (!current) return
        const ctx = playback.current.ctx
        if (ctx) {
          const wallNow = performance.now()
          const clockNow = ctx.currentTime
          if (playbackClockProbe.current.clock < 0 || clockNow > playbackClockProbe.current.clock + 0.0001) {
            playbackClockProbe.current = { clock: clockNow, wall: wallNow }
          } else if (wallNow - playbackClockProbe.current.wall > 750) {
            setPlaying(false)
            stopPlaybackAudio()
            suspendSharedPlaybackContext()
            cancelAnimationFrame(playback.current.raf)
            invalidatePlaybackOutput()
            if (playbackRecoveryAttempts.current < 1) {
              playbackRecoveryAttempts.current += 1
              playbackRecoveryInFlight.current = true
              setError(tr('Audio output clock stalled; rebuilding the audio engine once automatically…'))
              const recoveryGenerationAtStall = playbackRecoveryGeneration.current
              playbackRecoveryTimer.current = window.setTimeout(() => {
                playbackRecoveryTimer.current = null
                if (playbackRecoveryGeneration.current !== recoveryGenerationAtStall) return
                const restart = playToggleRef.current
                if (!restart) {
                  playbackRecoveryInFlight.current = false
                  return
                }
                restart(true)
                playbackRecoveryInFlight.current = false
              }, 400)
            } else {
              setError(tr('Audio output clock stalled again after automatic recovery; playback was stopped instead of pretending transport time was advancing. Press Play to try a new output engine.'))
            }
            return
          }
        }
        const activeLoop = loopEnabledRef.current ? loopRangeRef.current : null
        const pending = pendingLoopRestart.current
        if (pending && (!activeLoop || pending.startTicks !== activeLoop.start || pending.endTicks !== activeLoop.end)) {
          const hadCommitted = discardPendingLoopGraph()
          clearMetronome()
          if (ctx && metronomeEnabledRef.current) scheduleMetronome(current)
          if (hadCommitted && !loopRestarting.current) {
            loopRestarting.current = true
            const elapsedNow = ctx ? ctx.currentTime - playback.current.startContextTime : (performance.now() - playback.current.startMs) / 1000
            const timingProjectNow = playback.current.timingProject || current
            const resumeTicks = Math.max(0, Math.floor(secondsToTicks(timingProjectNow, ticksToSeconds(timingProjectNow, playback.current.startTicks) + elapsedNow)))
            fadeOutPlaybackGraph()
            const resumePromise = schedulePlayback(current, resumeTicks, true, 0.03)
            const resumeGen = playback.current.generation
            void resumePromise
              .then(ok => {
                if (!ok && playback.current.generation === resumeGen && !playback.current.starting) {
                  stopPlaybackAudio()
                  setPlaying(false)
                  cancelAnimationFrame(playback.current.raf)
                }
              })
              .catch((err: any) => {
                const ownTeardown = playback.current.lastFailedTeardownGen === playback.current.generation
                  && playback.current.generation === resumeGen + 1
                  && !playback.current.ctx
                  && !playback.current.starting
                if ((playback.current.generation === resumeGen && !playback.current.starting) || ownTeardown) {
                  if (ownTeardown) playback.current.lastFailedTeardownGen = null
                  else stopPlaybackAudio()
                  setPlaying(false)
                  cancelAnimationFrame(playback.current.raf)
                  setError(err?.message || String(err))
                }
              })
              .finally(() => { loopRestarting.current = false })
          }
        }
        if (ctx && pendingLoopRestart.current && ctx.currentTime >= pendingLoopRestart.current.boundaryClock) {
          const boundaryEndTicks = pendingLoopRestart.current.endTicks
          const committed = commitPendingLoopGraph()
          if (committed) {
            const midiPunchAtBoundary = midiSessionRef.current
            if (midiPunchAtBoundary && midiPunchAtBoundary.punchOutTicks === boundaryEndTicks) finishMidiRecording(true)
            transportRecordingControllerRef.current?.onLoopBoundary(boundaryEndTicks)
          } else {
            pendingLoopRestart.current = null
          }
        }
        if (playback.current.pendingSeekTicks !== null && playback.current.pendingSeekTicks !== undefined) {
          setPlayheadTicks(Math.floor(playback.current.pendingSeekTicks))
          playback.current.raf = requestAnimationFrame(step)
          return
        }
        const elapsed = ctx ? ctx.currentTime - playback.current.startContextTime : (performance.now() - playback.current.startMs) / 1000
        const timingProject = playback.current.timingProject || current
        let ticks = secondsToTicks(timingProject, ticksToSeconds(timingProject, playback.current.startTicks) + elapsed)
        const midiPunch = midiSessionRef.current
        if (midiPunch && midiPunch.punchOutTicks !== null && ticks >= midiPunch.punchOutTicks) {
          finishMidiRecording(true)
        }
        if (activeLoop && ctx && !pendingLoopRestart.current && !loopRestarting.current) {
          const epochStartSeconds = ticksToSeconds(timingProject, playback.current.startTicks)
          const boundaryClock = playback.current.startContextTime + ticksToSeconds(timingProject, activeLoop.end) - epochStartSeconds
          const timeUntilBoundary = boundaryClock - ctx.currentTime
          if (timeUntilBoundary > 0.025 && timeUntilBoundary < 0.45) {
            const loopToken = pendingLoopTokenRef.current
            const loopGen = playback.current.generation
            const pendingRestart: { startTicks: number; endTicks: number; boundaryClock: number; scheduling: boolean; failed?: boolean } = { startTicks: activeLoop.start, endTicks: activeLoop.end, boundaryClock, scheduling: true }
            pendingLoopRestart.current = pendingRestart
            void schedulePlayback(current, activeLoop.start, false, 0, boundaryClock, loopToken).then(success => {
              if (!success && pendingLoopRestart.current === pendingRestart) {
                pendingRestart.scheduling = false
                pendingRestart.failed = true
              }
            }).catch((err: any) => {
              if (pendingLoopRestart.current === pendingRestart) {
                pendingRestart.scheduling = false
                pendingRestart.failed = true
                return
              }
              if (
                playback.current.lastFailedTeardownGen === playback.current.generation
                && playback.current.generation === loopGen + 1
                && !playback.current.ctx
                && !playback.current.starting
              ) {
                playback.current.lastFailedTeardownGen = null
                setPlaying(false)
                cancelAnimationFrame(playback.current.raf)
                setError(err?.message || String(err))
              }
            })
          }
        }
        if (activeLoop && ticks >= activeLoop.end && !loopRestarting.current) {
          const activePending = pendingLoopRestart.current
          if (activePending && playback.current.pendingGraph && ctx && ctx.currentTime < activePending.boundaryClock + 0.05) {
            ticks = activeLoop.end
          } else {
            loopRestarting.current = true
            transportRecordingControllerRef.current?.onLoopBoundary(activeLoop.end)
            const span = Math.max(1, activeLoop.end - activeLoop.start)
            const restartTicks = activeLoop.start + ((ticks - activeLoop.end) % span)
            ticks = restartTicks
            stopPlaybackAudio()
            playback.current.pendingSeekTicks = restartTicks
            playback.current.startTicks = restartTicks
            playback.current.startMs = performance.now()
            const restartPromise = schedulePlayback(current, restartTicks)
            const restartGeneration = playback.current.generation
            void restartPromise
              .then(ok => {
                if (!ok) {
                  if (playback.current.generation !== restartGeneration) return
                  if (playback.current.pendingSeekTicks === restartTicks) playback.current.pendingSeekTicks = null
                  if (!playback.current.ctx && !playback.current.starting) {
                    setPlaying(false)
                    cancelAnimationFrame(playback.current.raf)
                  }
                }
              })
              .catch((err: any) => {
                const ownTeardown = playback.current.lastFailedTeardownGen === playback.current.generation
                  && playback.current.generation === restartGeneration + 1
                  && !playback.current.ctx
                  && !playback.current.starting
                if (playback.current.generation !== restartGeneration && !ownTeardown) return
                if (ownTeardown) playback.current.lastFailedTeardownGen = null
                if (playback.current.pendingSeekTicks === restartTicks) playback.current.pendingSeekTicks = null
                if (!ownTeardown) stopPlaybackAudio()
                setPlaying(false)
                cancelAnimationFrame(playback.current.raf)
                setError(err?.message || String(err))
              })
              .finally(() => { loopRestarting.current = false })
          }
        }
        setPlayheadTicks(Math.floor(ticks))
        playback.current.raf = requestAnimationFrame(step)
      }
      playback.current.raf = requestAnimationFrame(step)
      setError(current => (isClockStallError(current) || current.startsWith('Audio output') || current.startsWith('音频输出')) ? '' : current)
      setPlaying(true)
    } catch (e: any) {
      stopPlaybackAudio()
      cancelAnimationFrame(playback.current.raf)
      setError(e?.message || String(e))
    } finally {
      playback.current.starting = false
      playback.current.startingSince = 0
    }
  }, [project, playing, playheadTicks, schedulePlayback, stopPlaybackAudio, capMetronomeSessionsAt, clearMetronome, commitPendingLoopGraph, discardPendingLoopGraph, invalidatePlaybackOutput, scheduleMetronome, stopActiveSourcesAt])

  playToggleRef.current = (continueFromPause = false) => { void playToggle(continueFromPause) }

  const startAddLayerAudition = useCallback((job: RenderJob) => {
    const current = projectRef.current
    if (!current || job.project_id !== current.id || job.status !== 'completed' || !job.output_path || job.arrangement_start_ticks === null || job.arrangement_start_ticks === undefined) return
    const fallbackSeconds = Number(job.end_s ?? 0) - Number(job.start_s ?? 0)
    const durationSeconds = Number(job.duration_seconds ?? fallbackSeconds)
    if (!Number.isFinite(durationSeconds) || durationSeconds <= 0) return
    const startTicks = Math.max(0, Math.round(job.arrangement_start_ticks))
    const label = job.music_track === 'custom'
      ? (job.custom_instrument || 'Custom layer')
      : `${job.music_track.replace(/_/g, ' ')} layer`
    setAddLayerAudition({
      projectId: current.id,
      jobId: job.id,
      path: job.output_path,
      startTicks,
      durationSeconds,
      label,
    })
    playbackAnchorTicksRef.current = startTicks
    if (playing) {
      seekTransport(startTicks)
    } else {
      setPlayheadTicks(startTicks)
      setClipEditorAnchorTicks(startTicks)
      void playToggle()
    }
  }, [playing, seekTransport, playToggle, setAddLayerAudition])

  const stopAddLayerAudition = useCallback(() => {
    setAddLayerAudition(null)
  }, [setAddLayerAudition])

  const closeAddLayerPanel = useCallback(() => {
    setAddLayerPanelOpen(false)
    stopAddLayerAudition()
  }, [stopAddLayerAudition])
  const closeEnhancerPanel = useCallback(() => {
    setEnhancerPanelOpen(false)
  }, [])
  const closeFlashPanel = useCallback(() => {
    setFlashPanelOpen(false)
  }, [])

  const continuePlayToggle = useCallback(() => { void playToggle(true) }, [playToggle])

  const backToStart = useCallback(() => {
    playbackAnchorTicksRef.current = 0
    seekTransport(0)
  }, [seekTransport])

  const stop = useCallback(() => {
    if (midiSessionRef.current) finishMidiRecording()
    if (playbackRecoveryTimer.current !== null) {
      window.clearTimeout(playbackRecoveryTimer.current)
      playbackRecoveryTimer.current = null
    }
    playbackRecoveryInFlight.current = false
    playbackRecoveryGeneration.current += 1
    playback.current.startToken = undefined
    playback.current.starting = false
    playback.current.startingSince = 0
    setPlaying(false)
    if (playbackAnchorTicksRef.current !== null) {
      setPlayheadTicks(playbackAnchorTicksRef.current)
      setClipEditorAnchorTicks(playbackAnchorTicksRef.current)
    }
    stopPlaybackAudio()
    cancelAnimationFrame(playback.current.raf)
    setError(current => isClockStallError(current) ? '' : current)
  }, [stopPlaybackAudio])

  useEffect(() => {
    const whiteKeys: Record<string, number> = { a: 0, s: 2, d: 4, f: 5, g: 7, h: 9, j: 11, k: 12 }
    const blackKeys: Record<string, number> = { w: 1, e: 3, t: 6, y: 8, u: 10 }
    const midiPitchForKey = (key: string) => {
      const offset = whiteKeys[key] ?? blackKeys[key]
      return offset === undefined ? null : Math.max(0, Math.min(127, 60 + virtualKeyboardOctave * 12 + offset))
    }
    const editableTarget = (event: KeyboardEvent) => {
      const target = event.target instanceof Element ? (event.target as HTMLElement) : null
      return Boolean(target?.isContentEditable || target?.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]'))
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event) || editableTarget(event) || isShortcutCaptureEvent(event)) return
      const key = event.key.toLowerCase()
      if (matchesShortcut(event, 'transport.virtual-keyboard')) {
        event.preventDefault()
        event.stopImmediatePropagation()
        toggleVirtualKeyboard()
        return
      }
      if (!virtualKeyboardActive || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
      if (key === 'z' || key === 'x' || key === 'c' || key === 'v') {
        event.preventDefault()
        event.stopImmediatePropagation()
        if (key === 'z' || key === 'x') {
          setVirtualKeyboardOctave(value => {
            const next = Math.max(-3, Math.min(3, value + (key === 'x' ? 1 : -1)))
            safeStorageSet('bdf_studio_virtual_midi_octave', String(next))
            return next
          })
        } else {
          setVirtualKeyboardVelocity(value => {
            const next = Math.max(1, Math.min(127, value + (key === 'v' ? 10 : -10)))
            safeStorageSet('bdf_studio_virtual_midi_velocity', String(next))
            return next
          })
        }
        return
      }
      const pitch = midiPitchForKey(key)
      if (pitch === null) return
      event.preventDefault()
      event.stopImmediatePropagation()
      if (!event.repeat && !virtualKeysDownRef.current.has(key)) {
        virtualKeysDownRef.current.set(key, pitch)
        midiNoteOn(pitch, virtualKeyboardVelocity)
      }
    }
    const onKeyUp = (event: KeyboardEvent) => {
      const key = event.key.toLowerCase()
      const activePitch = virtualKeysDownRef.current.get(key)
      if (activePitch !== undefined) {
        virtualKeysDownRef.current.delete(key)
        midiNoteOff(activePitch)
        if (!isImeComposing(event) && !editableTarget(event) && !isShortcutCaptureEvent(event)) {
          event.preventDefault()
          event.stopImmediatePropagation()
        }
        return
      }
      if (!virtualKeyboardActive || isImeComposing(event) || editableTarget(event) || isShortcutCaptureEvent(event) || event.ctrlKey || event.metaKey || event.altKey) return
      const pitch = midiPitchForKey(key)
      if (pitch === null) return
      event.preventDefault()
      event.stopImmediatePropagation()
      midiNoteOff(pitch)
    }
    window.addEventListener('keydown', onKeyDown, true)
    window.addEventListener('keyup', onKeyUp, true)
    return () => {
      window.removeEventListener('keydown', onKeyDown, true)
      window.removeEventListener('keyup', onKeyUp, true)
    }
  })

  const publishMidiClockStatus = useCallback(() => {
    const snapshot = midiClockStatusSnapshot(midiClockRef.current)
    setMidiClockStatus(snapshot)
    ;(window as any).__bdfStudioMidiClockStatus = snapshot
  }, [])

  useEffect(() => {
    midiClockEnabledRef.current = midiClockEnabled
    safeStorageSet('bdf_studio_midi_clock_enabled', midiClockEnabled ? 'on' : 'off')
    if (!midiClockEnabled) {
      resetMidiClockTransport(midiClockRef.current)
      publishMidiClockStatus()
    }
  }, [midiClockEnabled, publishMidiClockStatus])

  useEffect(() => {
    midiClockInputIdRef.current = midiClockInputId
    safeStorageSet('bdf_studio_midi_clock_input', midiClockInputId)
    resetMidiClockTransport(midiClockRef.current)
    publishMidiClockStatus()
  }, [midiClockInputId, publishMidiClockStatus])

  useEffect(() => {
    resetMidiClockTransport(midiClockRef.current)
    publishMidiClockStatus()
  }, [project?.id, publishMidiClockStatus])

  const transportReferenceSeconds = useCallback((project: Project): number => {
    if (playingRef.current) {
      const timingProject = playback.current.timingProject || project
      const elapsed = playback.current.ctx
        ? playback.current.ctx.currentTime - playback.current.startContextTime
        : Math.max(0, (performance.now() - playback.current.startMs) / 1000)
      return ticksToSeconds(timingProject, playback.current.startTicks) + elapsed
    }
    return ticksToSeconds(project, playheadTicksRef.current)
  }, [])

  const handleMidiClockRealtime = useCallback((status: number, data: Uint8Array | number[], inputId: string, receivedTimeMs?: number) => {
    if (!midiClockEnabledRef.current) return
    const selectedInput = midiClockInputIdRef.current
    if (selectedInput && inputId !== selectedInput) return
    const project = projectRef.current
    if (!project) return
    const clock = midiClockRef.current
    const nowMs = Number.isFinite(receivedTimeMs) ? Number(receivedTimeMs) : performance.now()

    if (status === 0xf2) {
      if (data.length < 3) return
      const midiBeats = ((Number(data[2]) & 0x7f) << 7) | (Number(data[1]) & 0x7f)
      clock.anchorTicks = songPositionTicks(midiBeats, project.ppq)
      clock.songPositionPending = true
      clock.pulses = 0
      if (clock.running && clock.anchorTicks !== null) {
        clock.songPositionPending = false
        seekTransportRef.current?.(clock.anchorTicks)
        clock.lastDriftSeconds = 0
      }
      publishMidiClockStatus()
      return
    }

    if (status === 0xfa || status === 0xfb) {
      if (clock.running && status === 0xfb) return
      // MIDI Start is explicitly song-start unless a Song Position Pointer was
      // just supplied. Continue preserves the external sequence anchor; absent
      // any external anchor, the first Continue adopts the current BDF Studio playhead.
      const anchor = clock.songPositionPending && clock.anchorTicks !== null
        ? clock.anchorTicks
        : status === 0xfa
          ? 0
          : (clock.anchorTicks ?? Math.max(0, Math.round(playheadTicksRef.current)))
      clock.songPositionPending = false
      beginMidiClockTransport(clock, anchor, nowMs, status === 0xfb)
      // Start/Continue define the musical anchor before playback begins. Seeking
      // first is essential when the transport is stopped away from that anchor;
      // otherwise pressing play would incorrectly reuse the old local playhead.
      seekTransportRef.current?.(anchor)
      if (!playingRef.current) playToggleRef.current?.()
      publishMidiClockStatus()
      return
    }

    if (status === 0xfc) {
      if (!clock.running) return
      const wasClockDriven = clock.clockDriven
      clock.anchorTicks = clockReferenceTicks(clock, project.ppq)
      clock.pulses = 0
      stopMidiClockTransport(clock)
      if (wasClockDriven && playingRef.current) playToggleRef.current?.(true)
      publishMidiClockStatus()
      return
    }

    if (status !== 0xf8) return
    observeMidiClockPulse(clock, nowMs)
    if (!clock.running) {
      publishMidiClockStatus()
      return
    }
    const referenceTicks = clockReferenceTicks(clock, project.ppq)
    const referenceSeconds = ticksToSeconds(project, referenceTicks)
    const transportSeconds = transportReferenceSeconds(project)
    const driftSeconds = referenceSeconds - transportSeconds
    clock.lastDriftSeconds = driftSeconds
    if (playingRef.current && correctiveMidiClockSeek(driftSeconds, nowMs, clock.lastCorrectionAtMs)) {
      clock.corrections += 1
      clock.lastCorrectionAtMs = nowMs
      seekTransportRef.current?.(referenceTicks)
      clock.lastDriftSeconds = 0
    }
    publishMidiClockStatus()
  }, [publishMidiClockStatus, transportReferenceSeconds])

  const requestMidiDevices = useCallback(() => {
    setMidiConnectRequested(true)
  }, [])

  useEffect(() => {
    if (!(navigator as any).requestMIDIAccess) return
    if (!midiConnectRequested) {
      let permissionCancelled = false
      const permissions = (navigator as any).permissions
      if (permissions?.query) {
        Promise.resolve(permissions.query({ name: 'midi' }))
          .then((status: any) => {
            if (!permissionCancelled && status?.state === 'granted') {
              setMidiConnectRequested(true)
            }
          })
          .catch(() => {})
      }
      return () => {
        permissionCancelled = true
      }
    }
    let cancelled = false
    let access: any = null
    setMidiAccessState(prev => (prev === 'connected' ? prev : 'connecting'))
    const refreshInputs = () => {
      if (!access) return
      const connected = Array.from(access.inputs.values()).map((input: any) => ({ id: String(input.id || ''), name: String(input.name || input.id || 'MIDI input') })).filter(input => input.id)
      setMidiInputDevices(connected)
      const connectedIds = new Set(connected.map(input => input.id))
      for (const [key, note] of Array.from(midiMonitorNotesRef.current.entries())) {
        if (note.sourceInputId && !connectedIds.has(note.sourceInputId)) stopMonitoredMidiNote(key, false)
      }
    }
    const attach = () => {
      if (!access) return
      refreshInputs()
      for (const input of access.inputs.values()) {
        input.onmidimessage = (message: any) => {
          const data = message.data || []
          const [status, note, velocity] = data
          if (!status) return
          if (status === 0xf2 || status >= 0xf8) {
            handleMidiClockRealtime(status, data, String(input.id || ''), Number(message.receivedTime))
            return
          }
          const command = status & 0xf0
          const channel = status & 0x0f
          const routedTrack = midiMonitorTargetTrack()
          if (routedTrack?.midi_input_device_id && String(input.id || '') !== routedTrack.midi_input_device_id) return
          if (routedTrack?.midi_input_channel !== null && routedTrack?.midi_input_channel !== undefined && channel !== routedTrack.midi_input_channel) return
          if (command === 0x90 && velocity > 0) midiNoteOn(note, velocity, String(input.id || ''))
          else if (command === 0x80 || (command === 0x90 && velocity === 0)) midiNoteOff(note, String(input.id || ''))
        }
      }
    }
    ;(navigator as any).requestMIDIAccess().then((midiAccess: any) => {
      if (cancelled) return
      access = midiAccess
      setMidiAccessState('connected')
      attach()
      access.onstatechange = attach
    }).catch(() => {
      if (!cancelled) {
        setMidiAccessState('denied')
        setMidiInputDevices([])
      }
    })
    return () => {
      cancelled = true
      if (access) {
        for (const input of access.inputs.values()) input.onmidimessage = null
        access.onstatechange = null
      }
    }
  }, [handleMidiClockRealtime, midiConnectRequested])

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      const target = event.target instanceof Element ? (event.target as HTMLElement) : null
      const inDialog = Boolean(target?.closest?.('[role="dialog"]'))
      const isTextEditingTarget = Boolean(target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable || target.closest('[contenteditable]:not([contenteditable="false"]), [role="dialog"]')))
      if (isTauriDesktop() && !isTextEditingTarget && (event.ctrlKey || event.metaKey) && !event.altKey) {
        const isZoomIn = event.key === '+' || event.key === '=' || event.code === 'Equal' || event.code === 'NumpadAdd'
        const isZoomOut = event.key === '-' || event.key === '_' || event.code === 'Minus' || event.code === 'NumpadSubtract'
        const isZoomReset = event.key === '0' || event.code === 'Digit0' || event.code === 'Numpad0'
        if (isZoomIn || isZoomOut || isZoomReset) {
          event.preventDefault()
          applyUiZoom(stepUiZoom(uiZoomRef.current, isZoomReset ? 'reset' : isZoomIn ? 'in' : 'out'))
          return
        }
      }
      const isUndoGesture = matchesShortcut(event, 'edit.undo')
      const isRedoGesture = matchesShortcut(event, 'edit.redo')
      const isRangeInput = target instanceof HTMLInputElement && target.type === 'range'
      if (isTextEditingTarget && target) {
        if (target.classList.contains('lyric-editor') && matchesShortcut(event, 'help.shortcuts')) {
          event.preventDefault()
          ;(target as HTMLInputElement).blur()
          setShortcutHelpOpen(open => !open)
          return
        }
        if (isRangeInput && !inDialog && (event.ctrlKey || event.metaKey) && (isUndoGesture || isRedoGesture)) {
          event.preventDefault()
          isUndoGesture ? undo() : redo()
        } else if (isUndoGesture && (event.ctrlKey || event.metaKey) && target.classList.contains('lyric-editor') && !(target as HTMLInputElement).value) {
          event.preventDefault()
          undo()
        }
        return
      }
      if (matchesShortcut(event, 'help.shortcuts')) {
        event.preventDefault()
        setShortcutHelpOpen(open => !open)
        return
      }
      if (matchesShortcut(event, 'app.toggle-clip-editor')) {
        event.preventDefault()
        if (audioEditorOpen) {
          setAudioEditorCloseNonce(n => n + 1)
          setAudioEditorOpen(false)
        } else if (scoreEditorKind) {
          setClipEditorVisibility(!clipEditorVisible)
        } else if (markerAudioClip && selectedTrack) {
          setAudioEditorToggleRequest({ trackId: markerAudioTarget?.track.id || selectedTrack.id, clipId: markerAudioClip.id, nonce: Date.now() })
        }
        return
      }
      const isInteractiveButton = Boolean(target?.closest?.('button, [role="button"], [role="menuitem"], summary'))
      if (matchesShortcut(event, 'transport.continue-play') && !isInteractiveButton) { event.preventDefault(); continuePlayToggle() }
      else if (matchesShortcut(event, 'transport.play-pause') && !isInteractiveButton) { event.preventDefault(); playToggle() }
      if (matchesShortcut(event, 'transport.back-to-start') && !target?.closest?.('button, [role="dialog"]')) { event.preventDefault(); backToStart() }
      if (matchesShortcut(event, 'transport.toggle-loop')) { event.preventDefault(); toggleLoop() }
      if (matchesShortcut(event, 'mixer.toggle')) { event.preventDefault(); toggleMixer() }
      if (matchesShortcut(event, 'mixer.solo-selected') && selectedTrack) { event.preventDefault(); soloTrackAce(selectedTrack.id, false) }
      if (matchesShortcut(event, 'edit.undo')) { event.preventDefault(); undo() }
      if (matchesShortcut(event, 'edit.redo')) { event.preventDefault(); redo() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [playToggle, continuePlayToggle, backToStart, toggleLoop, undo, redo, selectedTrack, soloTrackAce, scoreEditorKind, clipEditorVisible, audioEditorOpen, markerAudioClip, markerAudioTarget, setClipEditorVisibility, applyUiZoom])

  function effectsUndoKey(effects: EffectInstance[] | undefined, prefix: string): string | undefined {
    return Array.isArray(effects) ? `${prefix}:${effects.map(effect => `${effect.id}:${effect.type}`).join('|')}` : undefined
  }

  const patchTrack = useCallback((trackId: string, patch: Partial<Track>) => {
    updateProject(next => {
      const track = next.tracks.find(t => t.id === trackId)
      if (track) Object.assign(track, patch)
    }, false, false, effectsUndoKey(patch.effects, `track-${trackId}-effects`) ?? `track-${trackId}-${Object.keys(patch).sort().join('-')}`)
  }, [updateProject])

  const patchBus = useCallback((busId: string, patch: Partial<BusTrack>) => {
    updateProject(next => {
      const bus = (next.buses || []).find(item => item.id === busId)
      if (!bus) return
      const sanitized: Partial<BusTrack> = { ...patch }
      if (sanitized.volume !== undefined) sanitized.volume = Math.max(0, Math.min(2, sanitized.volume))
      if (sanitized.pan !== undefined) sanitized.pan = Math.max(-1, Math.min(1, sanitized.pan))
      if (sanitized.sends) sanitized.sends = sanitized.sends.map(send => ({ ...send, level: Math.max(0, Math.min(2, Number(send.level) || 0)) }))
      Object.assign(bus, sanitized)
    }, false, false, effectsUndoKey(patch.effects, `bus-${busId}-effects`) || `bus-${busId}-${Object.keys(patch).sort().join('-')}`)
  }, [updateProject])

  const addBus = useCallback(() => {
    const busId = `bus_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
    updateProject(next => {
      const palette = ['#3aa98f', '#4f83e3', '#c7863d', '#b75fd6', '#d65767', '#79a93d']
      const buses = next.buses || []
      const bus: BusTrack = {
        id: busId,
        type: 'bus',
        name: `Bus ${buses.length + 1}`,
        color: palette[buses.length % palette.length],
        mute: false,
        volume: 1,
        pan: 0,
        effects: [],
        output_target: 'master',
        sends: [],
      }
      next.buses = [...buses, bus]
    }, false, false, `bus-add-${busId}`)
  }, [updateProject])

  const deleteBus = useCallback((busId: string) => {
    updateProject(next => {
      next.buses = (next.buses || []).filter(bus => bus.id !== busId)
      for (const owner of [...next.tracks, ...(next.buses || [])]) {
        if ((owner.output_target || 'master') === busId) owner.output_target = 'master'
        owner.sends = (owner.sends || []).filter(send => send.target_bus_id !== busId)
      }
    }, false, false, `bus-delete-${busId}`)
  }, [updateProject])


  function patchMasterVolume(volume: number) {
    const clamped = Math.max(0, Math.min(2, volume))
    updateProject(next => {
      next.metadata = { ...(next.metadata || {}), master_volume: Math.round(clamped * 10000) / 10000 }
    }, false)
  }

  function patchChordTrack(patch: { mute?: boolean; volume?: number }) {
    updateProject(next => {
      const state = chordTrack(next)
      if (patch.mute !== undefined) state.mute = patch.mute
      if (patch.volume !== undefined) state.volume = Math.max(0, Math.min(2, patch.volume))
    }, false, false, `chord-${Object.keys(patch).sort().join('-')}`)
  }


  function patchVideoTrack(patch: { mute?: boolean; solo?: boolean; volume?: number }) {
    updateProject(next => {
      const state = videoTrack(next)
      if (patch.mute !== undefined) state.mute = patch.mute
      if (patch.solo !== undefined) {
        state.solo = patch.solo
        if (patch.solo) for (const track of next.tracks) track.solo = false
      }
      if (patch.volume !== undefined) state.volume = Math.max(0, Math.min(2, patch.volume))
    }, false, false, `video-${Object.keys(patch).sort().join('-')}`)
  }

  const adoptServerProject = useCallback((serverProject: Project, undoBase?: Project): boolean => {
    if (projectRef.current && projectRef.current.id !== serverProject.id) {
      return false
    }
    if (saveTimer.current) {
      window.clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    saveVersion.current += 1
    const current = undoBase || projectRef.current
    if (current) {
      setPast(items => [...items.slice(-80), clone(current)])
      setFuture([])
    }
    setProjectRef(serverProject)
    markCleanServerSnapshot(serverProject)
    rememberUndoSignature(serverProject)
    return true
  }, [setProjectRef, rememberUndoSignature, markCleanServerSnapshot])

  const freezeTrack = useCallback(async (trackId: string) => {
    const current = projectRef.current
    if (!current) return
    try {
      const flushed = await flushPendingSave()
      if (!flushed) {
        const message = saveErrorRef.current || tr('Failed to save pending project changes before server operation')
        setError(message)
        throw new Error(message)
      }
      const latest = projectRef.current
      if (!latest || latest.id !== current.id) return
      const undoBase = clone(latest)
      const epoch = activeProjectEpochRef.current
      const response = await api.freezeTrack(latest.id, trackId)
      if (projectRef.current?.id !== latest.id || activeProjectEpochRef.current !== epoch) return
      if (adoptServerProject(response.project, undoBase)) applyLoopFromProject(response.project)
    } catch (error: any) {
      const message = error?.message || String(error)
      setError(message)
      throw error
    }
  }, [adoptServerProject, applyLoopFromProject, flushPendingSave])

  const unfreezeTrack = useCallback(async (trackId: string) => {
    const current = projectRef.current
    if (!current) return
    try {
      const flushed = await flushPendingSave()
      if (!flushed) {
        const message = saveErrorRef.current || tr('Failed to save pending project changes before server operation')
        setError(message)
        throw new Error(message)
      }
      const latest = projectRef.current
      if (!latest || latest.id !== current.id) return
      const undoBase = clone(latest)
      const epoch = activeProjectEpochRef.current
      const response = await api.unfreezeTrack(latest.id, trackId)
      if (projectRef.current?.id !== latest.id || activeProjectEpochRef.current !== epoch) return
      if (adoptServerProject(response.project, undoBase)) applyLoopFromProject(response.project)
    } catch (error: any) {
      const message = error?.message || String(error)
      setError(message)
      throw error
    }
  }, [adoptServerProject, applyLoopFromProject, flushPendingSave])

  const bounceInPlace = useCallback(async (trackId: string, clipId: string | null, destination: 'replace' | 'new_track') => {
    const current = projectRef.current
    if (!current) return
    try {
      const flushed = await flushPendingSave()
      if (!flushed) {
        const message = saveErrorRef.current || tr('Failed to save pending project changes before server operation')
        setError(message)
        throw new Error(message)
      }
      const latest = projectRef.current
      if (!latest || latest.id !== current.id) return
      const undoBase = clone(latest)
      const epoch = activeProjectEpochRef.current
      const response = await api.bounceInPlace(latest.id, trackId, { clip_id: clipId, destination })
      if (projectRef.current?.id !== latest.id || activeProjectEpochRef.current !== epoch) return
      if (adoptServerProject(response.project, undoBase)) applyLoopFromProject(response.project)
    } catch (error: any) {
      const message = error?.message || String(error)
      setError(message)
      throw error
    }
  }, [adoptServerProject, applyLoopFromProject, flushPendingSave])

  function patchRoomSize(roomSize: 'studio_8' | 'choir_16' | 'church_30') {
    updateProject(next => {
      next.room_size = roomSize
    }, false)
  }

  function patchMasterEffects(effects: EffectInstance[]) {
    updateProject(next => {
      next.master_effects = effects
    }, false, false, effectsUndoKey(effects, 'master-effects'))
  }


  function isDesktopLocalImport(file: File | DesktopLocalFile): file is DesktopLocalFile {
    return Boolean((file as DesktopLocalFile).desktop_local_file)
  }

  async function handleImportAudio(file: File | DesktopLocalFile) {
    const transitionSeq = ++projectTransitionSeqRef.current
    setImportingAudio(true)
    try {
      if (!(await ensureSavedBeforeProjectTransition(transitionSeq))) return
      stopPlaybackForProjectSwitch()
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      const epoch = ++activeProjectEpochRef.current
      saveVersion.current += 1
      const imported = isDesktopLocalImport(file)
        ? await api.importDesktopProject({ kind: 'audio', path: file.path }, desktopSessionToken())
        : await importAudio(file)
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      const list = await api.listProjects()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      setProjectList(list)
      setProjectRef(imported)
      markCleanServerSnapshot(imported)
      applyLoopFromProject(imported)
      setSelectedTrackId(imported.tracks[0]?.id)
      setPlayheadTicks(0); setClipEditorAnchorTicks(0)
      setSourceAudio(''); setSourceClipId(undefined)
      lastDirectEdit.current = { key: '', time: 0 }
      setPast([])
      setFuture([])
    } catch (e: any) {
      if (projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
    } finally {
      setImportingAudio(false)
    }
  }

  async function handleImportedProject(loader: () => Promise<Project>) {
    const transitionSeq = ++projectTransitionSeqRef.current
    try {
      if (!(await ensureSavedBeforeProjectTransition(transitionSeq))) return
      stopPlaybackForProjectSwitch()
      if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
      clearTransactionState()
      const epoch = ++activeProjectEpochRef.current
      saveVersion.current += 1
      const imported = await loader()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      const list = await api.listProjects()
      if (projectTransitionSeqRef.current !== transitionSeq || activeProjectEpochRef.current !== epoch) return
      setProjectList(list)
      setProjectRef(imported)
      markCleanServerSnapshot(imported)
      applyLoopFromProject(imported)
      setSelectedTrackId(imported.tracks[0]?.id)
      setPlayheadTicks(0); setClipEditorAnchorTicks(0)
      setSourceAudio(''); setSourceClipId(undefined)
      lastDirectEdit.current = { key: '', time: 0 }
      setPast([])
      setFuture([])
    } catch (e: any) {
      if (projectTransitionSeqRef.current === transitionSeq) setError(e.message || String(e))
    }
  }

  const addTrackByType = useCallback((type: 'vocal' | 'accompaniment' | 'audio' | 'midi' | 'ai_instrument', afterTrackId?: string) => {
    const id = `track_${crypto.randomUUID().slice(0, 12)}`
    const defaultDemoVoice = type === 'vocal' ? preferredDefaultVoiceForTrack({ language: 'zh' }, defaultVoices) : null
    updateProject(next => {
      const index = next.tracks.length + 1
      const track = {
        id,
        name: type === 'vocal' ? `Vocal ${index}` : type === 'audio' ? `Track ${index}` : type === 'midi' ? `MIDI ${index}` : type === 'ai_instrument' ? `Violin ${index}` : `BGM ${index}`,
        type,
        color: type === 'vocal' ? '#7c5cff' : type === 'audio' ? '#ff8f5a' : type === 'midi' ? '#5aa7ff' : type === 'ai_instrument' ? '#d8a24a' : '#2fb996',
        voice_id: defaultDemoVoice ? defaultDemoVoice.id : 'zero-shot-reference',
        reference_voice_path: defaultDemoVoice ? defaultDemoVoice.path : null,
        language: 'zh',
        notes: [],
        clips: [],
        midi_clips: [],
        automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
        breaths: [],
        effects: [],
        mute: false,
        solo: false,
        volume: 0.8,
        pan: 0,
        render_path: null,
        render_revision: 0,
        instrument_name: type === 'ai_instrument' ? 'violin' : '',
        instrument_backend: type === 'ai_instrument' ? 'midi-ddsp' : '',
        midi_program: type === 'ai_instrument' ? 40 : null,
      }
      const insertAfter = afterTrackId ? next.tracks.findIndex(item => item.id === afterTrackId) : -1
      if (insertAfter >= 0) next.tracks.splice(insertAfter + 1, 0, track)
      else next.tracks.push(track)
    }, false, false, `insert-track-${id}`)
    setSelectedTrackId(id)
  }, [updateProject, defaultVoices])

  const handleDockToggleClipEditor = useCallback(() => {
    if (mixerOpen) {
      setMixerOpen(false)
      if (scoreEditorKind) setClipEditorVisibility(true)
      return
    }
    if (audioEditorOpen) {
      setAudioEditorCloseNonce(n => n + 1)
      setAudioEditorOpen(false)
    } else if (scoreEditorKind) {
      setClipEditorVisibility(!clipEditorVisible)
    } else if (markerAudioClip && selectedTrack) {
      setAudioEditorToggleRequest({ trackId: markerAudioTarget?.track.id || selectedTrack.id, clipId: markerAudioClip.id, nonce: Date.now() })
    }
  }, [mixerOpen, audioEditorOpen, scoreEditorKind, clipEditorVisible, markerAudioClip, selectedTrack, markerAudioTarget, setClipEditorVisibility])

  const handleDockToggleVideo = useCallback(() => {
    updateProject(next => { videoTrack(next).visible = !videoTrack(next).visible }, false)
  }, [updateProject])

  if (!project) {
    return <div className="boot-screen"><BdfStudioMark size={64} className="boot-mark" /><div>{t('Loading BDF Studio…')}</div>{error && <div className="error-banner">{error}</div>}</div>
  }

  const coarsePlayheadTicks = playing ? Math.floor(playheadTicks / 480) * 480 : playheadTicks

  return (
    <div className="app-shell">
      <TransportBar
        project={project}
        projects={projectList.length ? projectList : [{ id: project.id, title: project.title }]}
        playing={playing}
        playheadTicks={playheadTicks}
        canUndo={past.length > 0}
        canRedo={future.length > 0}
        undoDepth={past.length}
        onPlayToggle={playToggle}
        onStop={stop}
        onBackToStart={backToStart}
        onSeek={seekTransport}
        loopEnabled={loopEnabled}
        loopRange={loopRange}
        onLoopToggle={toggleLoop}
        followPlayback={followPlayback && !followSuspended}
        onFollowToggle={() => {
          if (followSuspended) {
            setFollowSuspended(false)
            setFollowPlayback(true)
            safeStorageSet('bdf_studio_follow_playback', 'on')
            return
          }
          setFollowPlayback(value => { const next = !value; safeStorageSet('bdf_studio_follow_playback', next ? 'on' : 'off'); return next })
        }}
        metronomeEnabled={metronomeEnabled}
        onMetronomeToggle={() => setMetronomeEnabled(value => { const next = !value; safeStorageSet('bdf_studio_metronome', next ? 'on' : 'off'); return next })}
        onTitleChange={title => updateProject(next => { next.title = title }, false)}
        onBpmChange={bpm => updateProject(next => {
          const clamped = Math.max(1, Math.min(360, bpm))
          const playhead = Math.max(0, Math.round(playheadTicks))
          const section = (next.tempo_map || []).filter(point => point.ticks > 0 && point.ticks <= playhead).sort((a, b) => a.ticks - b.ticks).pop()
          if (section) section.bpm = clamped
          else next.bpm = clamped
        }, false, false, 'transport-bpm-section')}
        onTimeSignatureChange={(numerator, denominator) => updateProject(next => {
          const playhead = Math.max(0, Math.round(playheadTicks))
          const bar = barForTick(next, playhead)
          const positives = [...(next.signature_map || [])].sort((a, b) => a.bar - b.bar)
          const section = positives.filter(point => point.bar <= bar).pop()
          if (section) {
            section.numerator = numerator
            section.denominator = denominator
          } else {
            next.time_signature = { numerator, denominator }
          }
        }, false, false, 'transport-signature-section')}
        onUndo={undo}
        onRedo={redo}
        onOpenProject={openProject}
        onNewProject={createNewProject}
        onCreateBuiltinTemplate={createBuiltinTemplateById}
        builtinTemplates={builtinTemplates}
        projectTransitionBusy={projectTransitionBusy}
        onDuplicateProject={duplicateProjectById}
        onDeleteProject={deleteProjectById}
        onUpdateProjectOrganization={updateProjectOrganization}
        onInstantiateTemplate={instantiateTemplateById}
        onImportMidi={file => {
          const musicXml = /\.(musicxml|xml|mxl)$/i.test(file.name)
          void handleImportedProject(() => (isDesktopLocalImport(file)
            ? api.importDesktopProject({ kind: musicXml ? 'musicxml' : 'midi', path: file.path }, desktopSessionToken())
            : musicXml ? importMusicXML(file) : importMidi(file)))
        }}
        onImportUstx={file => {
          const svp = /\.svp$/i.test(file.name)
          const ufdata = /\.ufdata$/i.test(file.name)
          void handleImportedProject(() => (isDesktopLocalImport(file)
            ? api.importDesktopProject({ kind: svp ? 'svp' : ufdata ? 'ufdata' : 'ustx', path: file.path }, desktopSessionToken())
            : svp ? importSvp(file) : ufdata ? importUfdata(file) : importUstx(file)))
        }}
        onImportAudio={handleImportAudio}
        importingAudio={importingAudio}
        armedTrackId={recordingArmTrack?.id}
        recordingTrackEmpty={Boolean(recordingArmTrack && !recordingArmTrack.notes.length && !recordingArmTrack.clips.length && !(recordingArmTrack.midi_clips || []).length)}
        onRecordingMode={prepareRecordingMode}
        recordingTrackId={isAudioInputTrack(recordingArmTrack) ? recordingArmTrack?.id : undefined}
        recordingTrackType={recordingArmTrack?.type}
        recordingTrackName={recordingArmTrack?.name}
        recordingTrackFrozen={Boolean(recordingArmTrack?.frozen)}
        recordingInputDeviceId={isAudioInputTrack(recordingArmTrack) ? audioInputForTrack(recordingArmTrack?.id) : ''}
        recordingInputChannel={isAudioInputTrack(recordingArmTrack) ? audioInputChannelForTrack(recordingArmTrack?.id) : 0}
        onAudioInputRefresh={() => void refreshAudioInputDevices()}
        midiInputDevices={midiInputDevices}
        midiAccessState={midiAccessState}
        onConnectMidi={requestMidiDevices}
        midiClockEnabled={midiClockEnabled}
        midiClockInputId={midiClockInputId}
        midiClockStatus={midiClockStatus}
        onMidiClockEnabledChange={enabled => {
          setMidiClockEnabled(enabled)
          if (enabled) requestMidiDevices()
        }}
        onMidiClockInputChange={setMidiClockInputId}
        midiRecording={midiRecording}
        onMidiRecordToggle={toggleMidiRecording}
        virtualKeyboardActive={virtualKeyboardActive}
        virtualKeyboardOctave={virtualKeyboardOctave}
        virtualKeyboardVelocity={virtualKeyboardVelocity}
        onVirtualKeyboardToggle={toggleVirtualKeyboard}
        mixerOpen={mixerOpen}
        onMixerToggle={toggleMixer}
        studioDrawerOpen={studioDrawerTab !== null}
        studioDrawerTab={studioDrawerTab}
        onOpenExport={() => toggleStudioTab('export')}
        onToggleStudioDrawer={() => setStudioDrawerTab(current => (current ? null : 'voice'))}
        onShortcutHelp={() => setShortcutHelpOpen(true)}
        getLoudness={getLoudness}
        onResetLoudness={resetLoudness}
        registerRecordingController={registerRecordingController}
        saveState={saveState}
        saveError={saveError}
        onRetrySave={() => projectRef.current && void saveProjectNow(projectRef.current)}
      />
      <div
        className={`workspace-grid ${mixerOpen ? 'mixer-open' : ''} ${clipEditorMaximized ? 'editor-maximized' : ''}`}
        data-studio-drawer={studioDrawerTab ? 'open' : 'closed'}
        style={{ '--bdf-track-header-w': `${trackHeaderWidth}px` } as CSSProperties}
      >
        <main className={`center-workspace ${contextualClipEditorVisible ? '' : 'editor-collapsed'} ${audioEditorOpen ? 'audio-editor-open' : ''} ${clipEditorMaximized ? 'editor-maximized' : ''}`}>
          {(() => {
            const keySig = projectKeySignature(project)
            const rootNames = rootNamesForKey(keySig.root, keySig.scale)
            const videoOpen = project.video_track?.visible === true
            const anyGlobalLaneOpen = tempoLaneOpen || signatureLaneOpen || (chordLaneOpen && project.chord_track?.visible !== false) || videoOpen
            const toggleAllGlobal = () => {
              const next = !anyGlobalLaneOpen
              setGlobalTracksVisible(next)
              setTempoLaneOpen(next)
              setSignatureLaneOpen(next)
              setChordLaneOpen(next)
              safeStorageSet('bdf_studio_global_tracks', next ? 'on' : 'off')
              safeStorageSet('bdf_studio_tempo_lane', next ? 'on' : 'off')
              safeStorageSet('bdf_studio_signature_lane', next ? 'on' : 'off')
              safeStorageSet('bdf_studio_chord_lane', next ? 'on' : 'off')
              if (next && project.chord_track?.visible === false) {
                updateProject(proj => { chordTrack(proj).visible = true }, false)
              }
            }
            return (
              <>
                <div className="global-lanes-bar" role="toolbar" aria-label={t('Global tracks and project key')}>
                  <div className="global-lanes-bar-key" style={{ width: trackHeaderWidth, minWidth: trackHeaderWidth }}>
                    <span className="global-key-label">{t('Key')}</span>
                    <DawSelect
                      compact
                      className="global-key-root-select"
                      ariaLabel={t('Project key root')}
                      value={String(keySig.root)}
                      onChange={value => {
                        const root = Number(value)
                        if (!Number.isFinite(root)) return
                        safeStorageSet('bdf_studio_scale_root', String(root))
                        updateProject(proj => { setProjectKeySignature(proj, root, keySig.scale) }, false, false, 'project-key-signature')
                      }}
                      options={rootNames.map((name, idx) => ({ value: String(idx), label: name }))}
                    />
                    <DawSelect
                      compact
                      className="global-key-scale-select"
                      ariaLabel={t('Project scale')}
                      value={keySig.scale}
                      onChange={value => {
                        safeStorageSet('bdf_studio_scale_type', value)
                        updateProject(proj => { setProjectKeySignature(proj, keySig.root, value) }, false, false, 'project-key-signature')
                      }}
                      options={SCALE_TYPES.map(([id, label]) => ({ value: id, label: t(label) }))}
                    />
                  </div>
                  <div className="global-lanes-bar-pills">
                    <button
                      type="button"
                      className={`global-lane-pill ${tempoLaneOpen ? 'active' : ''}`}
                      aria-pressed={tempoLaneOpen}
                      onClick={() => setTempoLaneOpen(v => { const next = !v; safeStorageSet('bdf_studio_tempo_lane', next ? 'on' : 'off'); return next })}
                    >
                      {t('Tempo')}
                    </button>
                    <button
                      type="button"
                      className={`global-lane-pill ${signatureLaneOpen ? 'active' : ''}`}
                      aria-pressed={signatureLaneOpen}
                      onClick={() => setSignatureLaneOpen(v => { const next = !v; safeStorageSet('bdf_studio_signature_lane', next ? 'on' : 'off'); return next })}
                    >
                      {t('Signature')}
                    </button>
                    <button
                      type="button"
                      className={`global-lane-pill ${chordLaneOpen && project.chord_track?.visible !== false ? 'active' : ''}`}
                      aria-pressed={chordLaneOpen && project.chord_track?.visible !== false}
                      onClick={() => {
                        const next = !(chordLaneOpen && project.chord_track?.visible !== false)
                        setChordLaneOpen(next)
                        safeStorageSet('bdf_studio_chord_lane', next ? 'on' : 'off')
                        if (next && project.chord_track?.visible === false) {
                          updateProject(proj => { chordTrack(proj).visible = true }, false)
                        }
                      }}
                    >
                      {t('Chords')}
                    </button>
                    <button
                      type="button"
                      className={`global-lane-pill ${videoOpen ? 'active' : ''}`}
                      aria-pressed={videoOpen}
                      onClick={() => updateProject(proj => { videoTrack(proj).visible = !videoTrack(proj).visible }, false)}
                    >
                      {t('Video')}
                    </button>
                  </div>
                </div>
                {tempoLaneOpen && (
                  <TempoLane
                    project={project}
                    timeline={timeline}
                    playheadTicks={playheadTicks}
                    labelWidth={trackHeaderWidth}
                    onTimelineChange={handleUserTimelineChange}
                    beginTransaction={beginTransaction}
                    endTransaction={endTransaction}
                    cancelTransaction={cancelTransaction}
                    updateProject={updateProject}
                  />
                )}
                {signatureLaneOpen && (
                  <SignatureLane
                    project={project}
                    timeline={timeline}
                    playheadTicks={playheadTicks}
                    labelWidth={trackHeaderWidth}
                    onTimelineChange={handleUserTimelineChange}
                    beginTransaction={beginTransaction}
                    endTransaction={endTransaction}
                    cancelTransaction={cancelTransaction}
                    updateProject={updateProject}
                  />
                )}
                {chordLaneOpen && project.chord_track?.visible !== false && (
                  <ChordLane
                    project={project}
                    timeline={timeline}
                    playheadTicks={playheadTicks}
                    labelWidth={trackHeaderWidth}
                    onTimelineChange={handleUserTimelineChange}
                    beginTransaction={beginTransaction}
                    endTransaction={endTransaction}
                    cancelTransaction={cancelTransaction}
                    updateProject={updateProject}
                  />
                )}
                {videoOpen && (
                  <VideoLane
                    project={project}
                    timeline={timeline}
                    playheadTicks={playheadTicks}
                    labelWidth={trackHeaderWidth}
                    onTimelineChange={handleUserTimelineChange}
                    beginTransaction={beginTransaction}
                    endTransaction={endTransaction}
                    cancelTransaction={cancelTransaction}
                    updateProject={updateProject}
                    onOpenMonitor={() => setVideoMonitorOpen(true)}
                    onProjectAdopted={adoptServerProject}
                    onFlushSave={flushPendingSave}
                  />
                )}
                <div className="arrangement-split">
                  <TrackList
                    project={project}
                    selectedTrackId={selectedTrack?.id}
                    headerWidth={trackHeaderWidth}
                    onResizeWidth={handleResizeTrackHeader}
                    onSelect={trackId => {
                      setSelectedTrackId(trackId)
                      const chosen = project?.tracks.find(item => item.id === trackId)
                      if (chosen && (chosen.type === 'vocal' || chosen.type === 'midi' || chosen.type === 'ai_instrument')) {
                        setAudioEditorCloseNonce(n => n + 1)
                        setAudioEditorOpen(false)
                        setClipEditorCycleOverride(null)
                      }
                    }}
                    onSelectionChange={setFirstSelectedTrackId}
                    onAddTrack={addTrackByType}
                    onPatchTrack={patchTrack}
                    onCreateVocalDoubles={createVocalDoubles}
                    onCreateHarmony={createHarmony}
                    onFreezeTrack={freezeTrack}
                    onUnfreezeTrack={unfreezeTrack}
                    onBounceInPlace={bounceInPlace}
                    updateProject={updateProject}
                    getTrackLevel={getTrackLevel}
                    getMasterLevel={getMasterLevel}
                    getLoudness={getLoudness}
                    onResetLoudness={resetLoudness}
                    onSoloTrack={soloTrackAce}
                    globalTracksVisible={anyGlobalLaneOpen}
                    onGlobalTracksToggle={toggleAllGlobal}
                    chordTrackVisible={chordLaneOpen && project.chord_track?.visible !== false}
                    onChordTrackToggle={() => {
                      const next = !(chordLaneOpen && project.chord_track?.visible !== false)
                      setChordLaneOpen(next)
                      safeStorageSet('bdf_studio_chord_lane', next ? 'on' : 'off')
                      if (next && project.chord_track?.visible === false) {
                        updateProject(proj => { chordTrack(proj).visible = true }, false)
                      }
                    }}
                    videoTrackVisible={videoOpen}
                    onVideoTrackToggle={() => updateProject(proj => { videoTrack(proj).visible = !videoTrack(proj).visible }, false)}
                    onOpenMixer={() => setMixerOpen(true)}
                    voicePlacementVoiceId={voicePlacement?.id}
                    onVoicePlacementChange={setVoicePlacement}
                  />
                  <ArrangementView
                    project={project}
                    renderJobs={jobs}
                    selectedTrackId={selectedTrack?.id}
                    playheadTicks={playheadTicks}
                    editorAnchorTicks={clipEditorAnchorTicks}
                    audioEditorRequest={audioEditorRequest}
                    audioEditorToggleRequest={audioEditorToggleRequest}
                    audioEditorCloseNonce={audioEditorCloseNonce}
                    clipEditorWinnerKind={clipEditorWinner?.kind || null}
                    clipEditorWinnerTrackId={clipEditorWinner?.track.id}
                    clipEditorWinnerClipId={clipEditorWinner?.clipId}
                    clipEditorWinnerRevision={clipEditorWinnerRevision}
                    onAudioEditorOwnerChange={owner => {
                      setAudioEditorOpen(Boolean(owner))
                      setAudioEditorOwner(owner)
                      if (owner) {
                        rememberClipEditorCandidate('audio', owner.trackId, owner.clipId, owner.anchorTicks)
                        setSelectedMidiClipId(undefined)
                        setSelectedVocalClipId(undefined)
                        setClipEditorCycleOverride(null)
                      }
                    }}
                    audioEditorDock={audioEditorDockNode}
                    onSelect={setSelectedTrackId}
                    onSeek={seekTransport}
                    beginTransaction={beginTransaction}
                    endTransaction={endTransaction}
                    cancelTransaction={cancelTransaction}
                    updateProject={updateProject}
                    timeline={timeline}
                    onTimelineChange={handleUserTimelineChange}
                    repaintRange={repaintRange}
                    onRepaintRange={setRepaintRange}
                    loopRange={loopRange}
                    loopEnabled={loopEnabled}
                    onLoopRange={setArrangementLoop}
                    onLoopToggle={toggleLoop}
                    onSelectClip={clip => changeSourceAudio(clip.path, clip.id)}
                    onSelectMidiClip={(trackId, clipId) => { setSelectedTrackId(trackId); setSelectedMidiClipId(clipId); setSelectedVocalClipId(undefined); setSelectedMidiClipAnchorTicks(clipEditorAnchorTicks); rememberClipEditorCandidate('midi', trackId, clipId); setClipEditorCycleOverride(null) }}
                    onSelectVocalClip={(trackId, clipId) => { setSelectedTrackId(trackId); setSelectedVocalClipId(clipId); setSelectedMidiClipId(undefined); setSelectedVocalClipAnchorTicks(clipEditorAnchorTicks); rememberClipEditorCandidate('vocal', trackId, clipId); setClipEditorCycleOverride(null) }}
                    selectedMidiClipId={selectedMidiClipId}
                    selectedVocalClipId={activeVocalClip?.id}
                    onOpenEditor={() => setClipEditorVisibility(true)}
                    onScoreSelectionChange={setArrangementScoreSelection}
                    voicePlacement={voicePlacement}
                    onVoicePlacementChange={setVoicePlacement}
                    onProjectAdopted={adoptServerProject}
                    onFlushSave={flushPendingSave}
                    onBounceInPlace={bounceInPlace}
                  />
                </div>
              </>
            )
          })()}
          {mixerOpen ? (
            <div className="v2-mixer-bottom-dock" style={{ height: mixerHeight }}>
              <div
                className="v2-mixer-resizer"
                role="separator"
                aria-orientation="horizontal"
                aria-label={t('Drag to resize mixer height')}
                onPointerDown={event => {
                  if (event.button !== 0) return
                  event.preventDefault()
                  const startY = event.clientY
                  const startH = mixerHeight
                  const onMove = (moveEvent: PointerEvent) => {
                    handleResizeMixerHeight(startH + (startY - moveEvent.clientY))
                  }
                  const onUp = () => {
                    window.removeEventListener('pointermove', onMove)
                    window.removeEventListener('pointerup', onUp)
                    window.removeEventListener('pointercancel', onUp)
                  }
                  window.addEventListener('pointermove', onMove)
                  window.addEventListener('pointerup', onUp)
                  window.addEventListener('pointercancel', onUp)
                }}
              />
              <MixerPanel
                project={project}
                playing={playing}
                selectedTrackId={selectedTrack?.id}
                onSelect={setSelectedTrackId}
                onPatchTrack={patchTrack}
                onPatchBus={patchBus}
                onAddBus={addBus}
                onDeleteBus={deleteBus}
                onMasterVolume={patchMasterVolume}
                onChordTrackPatch={patchChordTrack}
                onVideoTrackPatch={patchVideoTrack}
                onMasterEffects={patchMasterEffects}
                onRoomSizeChange={patchRoomSize}
                onSoloTrack={soloTrackAce}
                getTrackLevel={getTrackLevel}
                getMasterLevel={getMasterLevel}
                getMasterStereoLevels={getMasterStereoLevels}
                getLoudness={getLoudness}
                onResetLoudness={resetLoudness}
                getCompressorMeter={getCompressorMeter}
                getLimiterMeter={getLimiterMeter}
                getEqSpectrum={getEqSpectrum}
                audioInputDevices={audioInputDevices}
                midiInputDevices={midiInputDevices}
                midiAccessState={midiAccessState}
                onConnectMidi={requestMidiDevices}
                audioInputForTrack={audioInputForTrack}
                audioInputChannelForTrack={audioInputChannelForTrack}
                onAudioInputChange={setTrackAudioInput}
                onAudioInputChannelChange={setTrackAudioInputChannel}
                inputMonitorActive={trackId => Boolean(inputMonitorStates[trackId]?.active)}
                inputMonitorError={trackId => inputMonitorStates[trackId]?.error || ''}
                onInputMonitorToggle={toggleInputMonitor}
                onPopOut={() => void handlePopOutWindow('mixer')}
                onClose={() => setMixerOpen(false)}
                onProjectAdopted={adoptServerProject}
                onFlushSave={flushPendingSave}
                studioDrawerOpen={studioDrawerTab !== null}
                onDockedPanelOpen={() => setStudioDrawerTab(null)}
                layoutSyncKey={`${tempoLaneOpen}:${signatureLaneOpen}:${chordLaneOpen}:${project.video_track?.visible === true}:${Boolean(project.video_track?.clip)}`}
              />
            </div>
          ) : contextualClipEditorVisible ? (() => {
            const effectiveClipWinner = (playing && activeVocalClip && clipEditorTrack?.type === 'vocal' && (!clipEditorWinner || clipEditorWinner.kind === 'vocal'))
              ? {
                  kind: 'vocal' as const,
                  track: clipEditorTrack,
                  clip: activeVocalClip,
                  clipId: activeVocalClip.id,
                  trackIndex: clipEditorWinner?.trackIndex ?? (project?.tracks.indexOf(clipEditorTrack) ?? 0),
                  clipIndex: editorVocalClips.indexOf(activeVocalClip),
                }
              : clipEditorWinner
            const clipHeaderPrefix = (
              <>
                <span className="v2-clip-accent-pill" aria-hidden="true" />
                {effectiveClipWinner ? (
                  <ClipTitleInlineEditor
                    title={effectiveClipWinner.clip.name || effectiveClipWinner.clip.label || effectiveClipWinner.track.name}
                    subtitle={effectiveClipWinner.track.name}
                    ariaLabel={effectiveClipWinner.kind === 'midi' ? t('MIDI clip name') : t('Clip name')}
                    candidateCount={clipEditorOwnerCandidates.length}
                    candidateIndex={clipEditorWinnerIndex}
                    disabled={Boolean(effectiveClipWinner.track.frozen)}
                    canRename={effectiveClipWinner.kind === 'midi'}
                    onCycle={cycleClipEditorWinner}
                    onRename={nextName => {
                      const targetTrackId = effectiveClipWinner.track.id
                      const targetClipId = effectiveClipWinner.clipId
                      updateProject(next => {
                        const track = next.tracks.find(item => item.id === targetTrackId)
                        if (!track || (track.type !== 'midi' && track.type !== 'ai_instrument')) return
                        const clip = (track.midi_clips || []).find(item => item.id === targetClipId)
                        if (clip) clip.name = nextName
                      }, false)
                    }}
                  />
                ) : (
                  <span className="v2-clip-title-static">{clipEditorTrack?.name || t('Clip Editor')}</span>
                )}
              </>
            )
            const clipHeaderSuffix = (
              <>
                <button
                  type="button"
                  className={`v2-clip-close-btn ${clipEditorMaximized ? 'active' : ''}`}
                  title={clipEditorMaximized ? t('Restore editor height') : t('Maximize editor')}
                  aria-label={clipEditorMaximized ? t('Restore editor height') : t('Maximize editor')}
                  onClick={() => setClipEditorMaximized(v => !v)}
                >
                  {clipEditorMaximized ? <Minimize2 size={13} strokeWidth={1.85} aria-hidden="true" /> : <Maximize2 size={13} strokeWidth={1.85} aria-hidden="true" />}
                </button>
                <button
                  type="button"
                  className="editor-visibility-toggle v2-clip-close-btn"
                  title={scoreEditorKind ? t('Hide Clip Editor (Shift+Tab); double-click a vocal or MIDI clip to reopen').split('Shift+Tab').join(bindingHint('app.toggle-clip-editor')) : t('Close Clip Editor')}
                  aria-label={t('Close Clip Editor')}
                  onClick={() => {
                    setClipEditorMaximized(false)
                    if (scoreEditorKind) setClipEditorVisibility(false)
                    else if (markerAudioClip && selectedTrack) setAudioEditorToggleRequest({ trackId: markerAudioTarget?.track.id || selectedTrack.id, clipId: markerAudioClip.id, nonce: Date.now() })
                  }}
                >
                  <X size={14} strokeWidth={1.9} aria-hidden="true" />
                </button>
              </>
            )
            return (
              <div
                className="v2-clip-editor-window"
                style={{ '--bdf-clip-track-color': clipEditorTrack?.color || 'var(--bdf-accent)' } as CSSProperties}
              >
                {(clipEditorTrack?.type === 'midi' || clipEditorTrack?.type === 'ai_instrument') ? (
                  <GeneralMidiEditor
                    project={project}
                    track={clipEditorTrack}
                    clip={activeMidiClip}
                    playheadTicks={playheadTicks}
                    timeline={timeline}
                    onSeek={seekTransport}
                    onTimelineChange={handleUserTimelineChange}
                    beginTransaction={beginTransaction}
                    endTransaction={endTransaction}
                    cancelTransaction={cancelTransaction}
                    updateProject={updateProject}
                    headerPrefix={clipHeaderPrefix}
                    headerSuffix={clipHeaderSuffix}
                    onCreateClip={(trackId, ticks) => {
                      const id = `midiclip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
                      updateProject(next => {
                        const track = next.tracks.find(item => item.id === trackId)
                        if (!track || (track.type !== 'midi' && track.type !== 'ai_instrument')) return
                        track.midi_clips = [...(track.midi_clips || []), { id, name: 'MIDI Clip', start_ticks: Math.max(0, Math.floor(ticks)), duration_ticks: barTicks(next, ticks), notes: [], disabled: false }].sort((a, b) => a.start_ticks - b.start_ticks)
                      }, false)
                      setSelectedMidiClipId(id)
                      setSelectedMidiClipAnchorTicks(clipEditorAnchorTicks)
                    }}
                  />
                ) : clipEditorTrack && (
                  <>
                    <PianoRoll
                      project={project}
                      track={clipEditorTrack}
                      clipId={activeVocalClip?.id}
                      voiceProfile={
                        clipEditorTrack.type === 'vocal'
                          ? (defaultVoices.find(v => v.id === clipEditorTrack.voice_id)
                            || defaultVoices.find(v => v.path === clipEditorTrack.reference_voice_path)
                            || preferredDefaultVoiceForTrack(clipEditorTrack, defaultVoices))
                          : null
                      }
                      playheadTicks={playheadTicks}
                      onSeek={seekTransport}
                      beginTransaction={beginTransaction}
                      endTransaction={endTransaction}
                      cancelTransaction={cancelTransaction}
                      updateProject={updateProject}
                      onFlushSave={flushPendingSave}
                      onSyncServerSnapshot={recordServerSnapshot}
                      timeline={timeline}
                      loopRange={loopRange}
                      loopEnabled={loopEnabled}
                      onTimelineChange={handleUserTimelineChange}
                      onSelectVocalClip={clipId => {
                        setSelectedTrackId(clipEditorTrack.id)
                        setSelectedVocalClipId(clipId)
                        setSelectedMidiClipId(undefined)
                        setSelectedVocalClipAnchorTicks(clipEditorAnchorTicks)
                        rememberClipEditorCandidate('vocal', clipEditorTrack.id, clipId)
                        setClipEditorCycleOverride(null)
                      }}
                      headerPrefix={clipHeaderPrefix}
                      headerSuffix={clipHeaderSuffix}
                      vocalStatusControl={clipEditorTrack.type === 'vocal' ? (() => {
                        const trackJobs = jobs.filter(j => j.project_id === project.id && j.track_id === clipEditorTrack.id && j.mode === 'svs_score')
                        const trackJob = trackJobs.find(j => j.status === 'running') || trackJobs.find(j => j.status === 'queued') || trackJobs[0]
                        const activeNotes = activeVocalGuideNotes(clipEditorTrack)
                        if (trackJob && (trackJob.status === 'queued' || trackJob.status === 'running')) {
                          const clipFraction = activeVocalClip?.id ? trackJob.clip_progress?.[activeVocalClip.id] : undefined
                          const progressFraction = trackJob.status === 'queued' ? 0 : Math.max(0, Math.min(1, clipFraction ?? trackJob.progress ?? 0))
                          const percent = progressFraction >= 1 ? 100 : Math.min(99, Math.round(progressFraction * 100))
                          return (
                            <button
                              type="button"
                              data-testid="piano-vocal-render-progress"
                              className="v2-vocal-status-pill is-running"
                              onClick={() => setStudioDrawerTab('jobs')}
                              title={`${formatRuntimeMessage(trackJob.message, locale) || t('View render jobs')} (${percent}%)`}
                            >
                              <span>{trackJob.status === 'queued' ? t('Render queued…') : t('Rendering AI… {percent}%', { percent })}</span>
                              <i className="v2-vocal-status-progress" aria-hidden="true"><b style={{ width: `${percent}%` }} /></i>
                            </button>
                          )
                        }
                        if (trackJob?.status === 'failed') {
                          const reasonText = formatRuntimeMessage(trackJob.error || trackJob.message, locale) || t('Vocal synthesis failed')
                          return (
                            <div className="v2-render-failed-wrap">
                              <button
                                type="button"
                                className="v2-vocal-status-pill is-error"
                                aria-expanded={renderFailedPopoverOpen}
                                onClick={() => setRenderFailedPopoverOpen(open => !open)}
                                title={reasonText}
                              >
                                <AlertTriangle size={11} aria-hidden="true" />
                                <span>{t('Render Failed')}</span>
                              </button>
                              {renderFailedPopoverOpen && (
                                <div className="v2-render-failed-popover" role="dialog" aria-label={t('Render failure details')}>
                                  <div className="v2-render-failed-head">
                                    <strong>{t('Vocal render failed')}</strong>
                                    <button type="button" aria-label={t('Dismiss')} onClick={() => setRenderFailedPopoverOpen(false)}><X size={12} aria-hidden="true" /></button>
                                  </div>
                                  <p className="v2-render-failed-reason">{reasonText}</p>
                                  <div className="v2-render-failed-actions">
                                    <button
                                      type="button"
                                      className="bdf-btn primary"
                                      onClick={() => {
                                        setRenderFailedPopoverOpen(false)
                                        void triggerVocalRender(clipEditorTrack.id).catch((err: any) => {
                                          const raw = err?.message || String(err)
                                          setRenderAlert({ message: formatRuntimeMessage(raw, locale) || raw, rawError: raw, actionKind: 'open_jobs' })
                                        })
                                      }}
                                    >
                                      {t('Retry render')}
                                    </button>
                                    <button
                                      type="button"
                                      className="bdf-btn"
                                      onClick={() => {
                                        setRenderFailedPopoverOpen(false)
                                        updateProject(proj => {
                                          const trk = proj.tracks.find(item => item.id === clipEditorTrack.id)
                                          if (!trk) return
                                          for (const note of trk.notes) {
                                            note.phonemes = []
                                            ;(note as any).phonemes_locked = false
                                          }
                                        }, false)
                                      }}
                                    >
                                      {t('Reset pronunciation')}
                                    </button>
                                    <button
                                      type="button"
                                      className="bdf-btn"
                                      onClick={() => {
                                        setRenderFailedPopoverOpen(false)
                                        setStudioDrawerTab('jobs')
                                      }}
                                    >
                                      {t('View Jobs')}
                                    </button>
                                  </div>
                                </div>
                              )}
                            </div>
                          )
                        }
                        if (!activeNotes.length) return null
                        if (diagnostics && !vocalEngineReady) {
                          return (
                            <button
                              type="button"
                              className="v2-vocal-status-pill is-preview"
                              onClick={() => setStudioDrawerTab('system')}
                              title={t('Install open DiffSinger voicebank to render vocals')}
                            >
                              <Cpu size={11} aria-hidden="true" />
                              <span>{t('Install AI Vocal')}</span>
                            </button>
                          )
                        }
                        const isStale = !clipEditorTrack.render_path || vocalRenderIsStale(project, clipEditorTrack)
                        if (isStale && !hasFreshIndependentVocalRender(project, clipEditorTrack)) {
                          return (
                            <button
                              type="button"
                              className="v2-vocal-status-pill is-action"
                              onClick={() => void triggerVocalRender(clipEditorTrack.id).catch((err: any) => {
                                const raw = err?.message || String(err)
                                setRenderAlert({ message: formatRuntimeMessage(raw, locale) || raw, rawError: raw, actionKind: 'open_jobs' })
                              })}
                              title={t('Render vocal')}
                            >
                              <Cpu size={11} aria-hidden="true" />
                              <span>{t('Render vocal')}</span>
                            </button>
                          )
                        }
                        return (
                          <button
                            type="button"
                            className="v2-vocal-status-pill is-ready"
                            onClick={() => setStudioDrawerTab('voice')}
                            title={t('AI Vocal Ready')}
                          >
                            <span>{t('AI Vocal Ready')}</span>
                          </button>
                        )
                      })() : undefined}
                    />
                    <AutomationLane
                      project={project}
                      track={clipEditorTrack}
                      clipId={activeVocalClip?.id}
                      playheadTicks={coarsePlayheadTicks}
                      collapsed={automationCollapsedPref ?? (clipEditorTrack.notes.length === 0)}
                      onToggleCollapsed={() => {
                        const current = automationCollapsedPref ?? (clipEditorTrack.notes.length === 0)
                        const next = !current
                        setAutomationCollapsedPref(next)
                        safeStorageSet('bdf_studio_automation_collapsed', next ? 'on' : 'off')
                      }}
                      beginTransaction={beginTransaction}
                      endTransaction={endTransaction}
                      cancelTransaction={cancelTransaction}
                      updateProject={updateProject}
                      timeline={timeline}
                      onTimelineChange={handleUserTimelineChange}
                    />
                  </>
                )}
              </div>
            )
          })() : (
            <div
              className="clip-editor-control-strip"
              style={{ '--bdf-clip-track-color': clipEditorTrack?.color || 'var(--bdf-accent)' } as CSSProperties}
            >
              <button
                type="button"
                className="editor-visibility-toggle"
                title={(scoreEditorKind ? t('Show Clip Editor (Shift+Tab)') : markerAudioClip ? t('Open/close Audio Editor for the audio clip at the marker line (Shift+Tab)') : t('Clip Editor is available for vocal and MIDI score tracks; place the marker line on an audio clip or double-click it to edit audio')).split('Shift+Tab').join(bindingHint('app.toggle-clip-editor'))}
                disabled={!scoreEditorKind && !markerAudioClip}
                onClick={() => {
                  if (scoreEditorKind) setClipEditorVisibility(true)
                  else if (markerAudioClip && selectedTrack) setAudioEditorToggleRequest({ trackId: markerAudioTarget?.track.id || selectedTrack.id, clipId: markerAudioClip.id, nonce: Date.now() })
                }}
              >
                {scoreEditorKind ? t('▴ Clip Editor') : markerAudioClip ? t('▴ Audio Editor') : t('— Clip Editor')}
              </button>
              {clipEditorWinner && (
                <button type="button" className="clip-editor-owner-hint" disabled={clipEditorOwnerCandidates.length < 2} title={clipEditorOwnerCandidates.length > 1 ? t('Overlapping clips at the marker line: click to cycle the active editor clip') : t('Clip Editor owner at the marker line')} onClick={cycleClipEditorWinner}>
                  <span>{t(clipEditorWinner.kind)}</span>
                  <span className="v2-meta-sep" aria-hidden="true">/</span>
                  <span>{clipEditorWinner.track.name}</span>
                  <span className="v2-meta-sep" aria-hidden="true">/</span>
                  <span>{clipEditorWinner.clip.name || clipEditorWinner.clip.label || t('clip')}</span>
                  {clipEditorOwnerCandidates.length > 1 && <span className="v2-clip-cycle-pill">{clipEditorWinnerIndex + 1}/{clipEditorOwnerCandidates.length}</span>}
                </button>
              )}
            </div>
          )}
          <div ref={setAudioEditorDockNode} className="audio-editor-dock" />
          <StudioDock
            studioDrawerTab={studioDrawerTab}
            clipEditorOpen={contextualClipEditorVisible || audioEditorOpen}
            mixerOpen={mixerOpen}
            videoTrackVisible={project.video_track?.visible === true}
            showFlashEntry={showFlashEntry}
            onAddTrack={addTrackByType}
            addLayerOpen={addLayerPanelOpen}
            onOpenAddLayer={() => setAddLayerPanelOpen(true)}
            enhancerOpen={enhancerPanelOpen}
            onOpenEnhancer={() => setEnhancerPanelOpen(true)}
            flashOpen={flashPanelOpen}
            onOpenFlash={() => setFlashPanelOpen(true)}
            onToggleStudioTab={toggleStudioTab}
            onToggleClipEditor={handleDockToggleClipEditor}
            onToggleMixer={toggleMixer}
            onToggleVideo={handleDockToggleVideo}
            updateState={updateState}
            updateModalOpen={updateModalOpen}
            updateNotice={updateDockNotice}
            onVersionClick={handleDockVersionClick}
          />
        </main>
        {studioDrawerTab !== null && (
          <div className="studio-drawer-overlay">
            <RenderPanel
              project={project}
              track={selectedTrack}
              playheadTicks={coarsePlayheadTicks}
              playing={playing}
              jobs={jobs}
              soundPoolSyncVersion={soundPoolSyncVersion}
              speechStoryboardSyncVersion={speechStoryboardSyncVersion}
              repaintRange={repaintRange}
              onRepaintRange={setRepaintRange}
              sourceAudio={sourceAudio}
              sourceClipId={sourceClipId}
              onSourceAudioChange={changeSourceAudio}
              onPatchTrack={patchTrack}
              updateProject={updateProject}
              beginTransaction={beginTransaction}
              endTransaction={endTransaction}
              onJobCreated={handleJobCreated}
              arrangementScoreSelection={arrangementScoreSelection}
              activeTab={studioDrawerTab}
              onTabChange={setStudioDrawerTab}
              onClose={() => setStudioDrawerTab(null)}
              autoRender={effectiveAutoRender}
              onAutoRenderChange={handleAutoRenderChange}
              diagnostics={diagnostics}
              vocalEngineReady={diagnostics ? vocalEngineReady : undefined}
              installState={installState}
              onStartInstall={startSystemInstall}
              onCancelInstall={cancelSystemInstall}
              onDiagnosticsUpdated={setDiagnostics}
              onTriggerVocalRender={triggerVocalRender}
              onFlushSave={flushPendingSave}
              drawerPinned={drawerPinned}
              onToggleDrawerPinned={toggleDrawerPinned}
              onPopOutTab={tab => void handlePopOutWindow(tab)}
              uiZoom={uiZoom}
              onUiZoomChange={applyUiZoom}
              showFlashEntry={showFlashEntry}
              loopRange={loopRange}
              updateState={updateState}
              onUpdateStateChange={applySystemUpdateState}
              onOpenUpdateModal={latest => {
                if (latest) applySystemUpdateState(latest)
                setUpdateLaunchError('')
                setUpdateActionError('')
                setUpdateModalOpen(true)
              }}
            />
          </div>
        )}
        <AddLayerPanel
          open={addLayerPanelOpen}
          project={project}
          jobs={jobs}
          selection={repaintRange}
          loopRangeSeconds={loopRange && loopRange.end > loopRange.start ? { start: ticksToSeconds(project, loopRange.start), end: ticksToSeconds(project, loopRange.end) } : null}
          selectedClipRangeSeconds={(() => {
            const c = activeVocalClip || activeMidiClip
            if (c && c.duration_ticks > 0) {
              return { start: ticksToSeconds(project, c.start_ticks), end: ticksToSeconds(project, c.start_ticks + c.duration_ticks) }
            }
            const audioClip = selectedTrack?.clips?.find(item => item.id === sourceClipId) || selectedTrack?.clips?.[0]
            if (audioClip && audioClip.duration_ticks > 0) {
              return { start: ticksToSeconds(project, audioClip.start_ticks), end: ticksToSeconds(project, audioClip.start_ticks + audioClip.duration_ticks) }
            }
            return null
          })()}
          projectDurationSeconds={ticksToSeconds(project, Math.max(project.ppq * 16, ...project.tracks.flatMap(trk => [
            ...(trk.notes || []).map(n => n.start_ticks + n.duration_ticks),
            ...(trk.clips || []).map(c => c.start_ticks + (c.duration_ticks || 0)),
            ...(trk.midi_clips || []).map(c => c.start_ticks + (c.duration_ticks || 0)),
          ])))}
          onSetSelection={setRepaintRange}
          auditionJobId={addLayerAudition?.jobId || null}
          onClose={closeAddLayerPanel}
          onJobCreated={handleJobCreated}
          onFlushSave={flushPendingSave}
          onAudition={startAddLayerAudition}
          onStopAudition={stopAddLayerAudition}
        />
        <MusicEnhancerPanel
          open={enhancerPanelOpen}
          project={project}
          jobs={jobs}
          selection={repaintRange}
          showFlashEntry={showFlashEntry}
          loopRangeSeconds={loopRange && loopRange.end > loopRange.start ? { start: ticksToSeconds(project, loopRange.start), end: ticksToSeconds(project, loopRange.end) } : null}
          selectedClipRangeSeconds={(() => {
            const c = activeVocalClip || activeMidiClip
            if (c && c.duration_ticks > 0) {
              return { start: ticksToSeconds(project, c.start_ticks), end: ticksToSeconds(project, c.start_ticks + c.duration_ticks) }
            }
            const audioClip = selectedTrack?.clips?.find(item => item.id === sourceClipId) || selectedTrack?.clips?.[0]
            if (audioClip && audioClip.duration_ticks > 0) {
              return { start: ticksToSeconds(project, audioClip.start_ticks), end: ticksToSeconds(project, audioClip.start_ticks + audioClip.duration_ticks) }
            }
            return null
          })()}
          projectDurationSeconds={ticksToSeconds(project, Math.max(project.ppq * 16, ...project.tracks.flatMap(trk => [
            ...(trk.notes || []).map(n => n.start_ticks + n.duration_ticks),
            ...(trk.clips || []).map(c => c.start_ticks + (c.duration_ticks || 0)),
            ...(trk.midi_clips || []).map(c => c.start_ticks + (c.duration_ticks || 0)),
          ])))}
          onSetSelection={setRepaintRange}
          onClose={closeEnhancerPanel}
          onJobCreated={handleJobCreated}
          onFlushSave={flushPendingSave}
        />
        <FlashScorePanel
          open={flashPanelOpen}
          project={project}
          playheadTicks={coarsePlayheadTicks}
          onClose={closeFlashPanel}
          onJobCreated={handleJobCreated}
          onFlushSave={flushPendingSave}
          onDirtyChange={handleFlashDirtyChange}
        />
      </div>
      <div id="bdf-top-toast-stack" className={`bdf-top-toast-stack ${studioDrawerTab !== null ? 'drawer-open' : ''}`}>
        {renderAlert && (
          <div className="bdf-render-alert" role="alert">
            <AlertTriangle size={14} aria-hidden="true" />
            <span className="bdf-render-alert-msg" title={renderAlert.message}>{renderAlert.message}</span>
            <button
              type="button"
              className="bdf-render-alert-copy"
              title={t('Copy error')}
              aria-label={t('Copy error')}
              onClick={() => {
                void copyTextToClipboard(renderAlert.rawError || renderAlert.message).then(ok => {
                  if (!ok) return
                  setRenderAlertCopied(true)
                  window.setTimeout(() => setRenderAlertCopied(false), 1800)
                })
              }}
            >
              {renderAlertCopied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
              <span>{renderAlertCopied ? t('Copied') : t('Copy')}</span>
            </button>
            <button
              type="button"
              className="bdf-render-alert-action"
              onClick={() => {
                const kind = renderAlert.actionKind
                setRenderAlert(null)
                setStudioDrawerTab(kind === 'open_jobs' ? 'jobs' : 'system')
              }}
            >
              {renderAlert.actionKind === 'install_vocal'
                ? t('Install AI Vocal')
                : renderAlert.actionKind === 'install_full'
                  ? t('Install Full AI Suite')
                  : renderAlert.actionKind === 'open_setup'
                    ? t('Open Setup')
                    : t('View Jobs')}
            </button>
            <button
              type="button"
              className="bdf-render-alert-close"
              aria-label={t('Dismiss')}
              onClick={() => setRenderAlert(null)}
            >
              <X size={13} aria-hidden="true" />
            </button>
          </div>
        )}
        {uiZoomNotice && (
          <div className="ui-zoom-toast" role="status" aria-live="polite">
            {t('Scale {zoom}', { zoom: uiZoomNotice })}
          </div>
        )}
        {projectNotice && (
          <div className="project-notice-toast" role="status" aria-live="polite" data-testid="project-notice-toast">
            {projectNotice}
          </div>
        )}
      </div>
      {videoMonitorOpen && project.video_track?.clip && (
        <VideoMonitor
          project={project}
          playing={playing}
          playheadTicks={playheadTicks}
          loopRange={loopRange}
          jobs={jobs}
          showComposer={false}
          showFlashEntry={showFlashEntry}
          onPlayToggle={playToggle}
          onSeek={seekTransport}
          onJobCreated={handleJobCreated}
          onFlushSave={flushPendingSave}
          updateProject={updateProject}
          onClose={() => setVideoMonitorOpen(false)}
          onPopOut={() => void handlePopOutWindow('video')}
        />
      )}
      {updateState && (
        <UpdateModal
          open={updateModalOpen}
          updateState={updateState}
          hasUnsavedChanges={desktopHasUnsavedChanges() || dirtySubWindows.length > 0}
          projectTitle={project.title}
          hasBusyTasks={
            jobs.some(j => j.status === 'queued' || j.status === 'running')
            || installState?.status === 'running'
          }
          launchError={updateLaunchError}
          actionError={updateActionError}
          onClose={() => {
            setUpdateActionError('')
            setUpdateModalOpen(false)
          }}
          onIgnoreVersion={handleIgnoreUpdateVersion}
          onStartDownload={handleStartUpdateDownload}
          onPauseDownload={handlePauseUpdateDownload}
          onCancelDownload={handleCancelUpdateDownload}
          onSaveBeforeInstall={handleSaveBeforeUpdateInstall}
          onInstallNow={handleInstallUpdateNow}
          onRevealCacheDir={handleRevealUpdateCacheDir}
        />
      )}
      <FirstRunWelcomeCard
        open={firstRunWelcomeOpen}
        templates={builtinTemplates}
        busy={firstRunBusy}
        error={firstRunError}
        showFlashEntry={showFlashEntry}
        onBlank={startFirstRunBlank}
        onFlashScore={startFirstRunFlash}
        onTemplate={startFirstRunTemplate}
        onDismiss={completeFirstRunWelcome}
      />
      <DawModal
        open={closePrompt.open}
        title={t('Unsaved changes')}
        width={460}
        className="desktop-close-modal"
        onClose={cancelDesktopClose}
        footer={(
          <>
            {closePrompt.dirtySubWindows.map(kind => (
              <button
                key={kind}
                type="button"
                className="bdf-btn primary"
                disabled={closePrompt.busy}
                onClick={() => void openSubWindow(kind, projectRef.current?.id, desktopCapabilities)}
              >
                {t('Switch to {window}', { window: t(SUBWINDOW_LABEL_KEYS[kind]) })}
              </button>
            ))}
            <button
              type="button"
              className="bdf-btn primary"
              disabled={closePrompt.busy || closePrompt.dirtySubWindows.length > 0 || flashDraftDirty}
              onClick={() => void saveProjectAndExitDesktop()}
            >
              {closePrompt.busy ? t('Working…') : t('Save and exit')}
            </button>
            <button type="button" className="bdf-btn danger" disabled={closePrompt.busy} onClick={exitDesktopWithoutSaving}>{t('Exit without saving')}</button>
            <button type="button" className="bdf-btn" disabled={closePrompt.busy} onClick={cancelDesktopClose}>{t('Cancel')}</button>
          </>
        )}
      >
        {closePrompt.dirtySubWindows.length > 0 && (
          <p>
            {t('Subwindow(s) with unsaved or conflicting changes: {windows}. Resolve them first, or exit without saving.', {
              windows: closePrompt.dirtySubWindows.map(kind => t(SUBWINDOW_LABEL_KEYS[kind])).join(', '),
            })}
          </p>
        )}
        {flashDraftDirty && (
          <p>
            {t('ACE Music Flash has unsaved score or lyrics edits. Return to the Flash panel to keep working, or exit without saving.')}
          </p>
        )}
        {closePrompt.dirtySubWindows.length === 0 && !flashDraftDirty && (
          <p>{t('This project has unsaved changes. Save before closing BDF Studio?')}</p>
        )}
        {closePrompt.error && <p className="inline-error" role="alert">{closePrompt.error}</p>}
      </DawModal>
      <DawModal
        open={pendingOpenFilePrompt.open}
        title={t('Save before opening')}
        width={460}
        className="desktop-open-file-modal"
        onClose={cancelPendingOpenFile}
        footer={(
          <>
            <button type="button" className="bdf-btn primary" disabled={pendingOpenFilePrompt.busy} onClick={() => void saveAndOpenPendingFile()}>
              {pendingOpenFilePrompt.busy ? t('Working…') : t('Save and open')}
            </button>
            <button type="button" className="bdf-btn danger" disabled={pendingOpenFilePrompt.busy} onClick={() => void discardAndOpenPendingFile()}>
              {t('Discard and open')}
            </button>
            <button type="button" className="bdf-btn" disabled={pendingOpenFilePrompt.busy} onClick={cancelPendingOpenFile}>
              {t('Cancel')}
            </button>
          </>
        )}
      >
        <p>
          {t('This project has unsaved changes. Save before opening “{name}”?', {
            name: basenameFromPath(pendingOpenFilePrompt.path),
          })}
        </p>
        {pendingOpenFilePrompt.error && <p className="inline-error" role="alert">{pendingOpenFilePrompt.error}</p>}
      </DawModal>
      <ShortcutHelp open={shortcutHelpOpen} onClose={() => setShortcutHelpOpen(false)} />
      <div className={`bdf-bottom-toast-stack ${studioDrawerTab !== null ? 'drawer-open' : ''} ${contextualClipEditorVisible || audioEditorOpen ? 'above-editor-bar' : ''}`}>
        {diagnostics && !vocalEngineReady && !setupNudgeDismissed && !firstRunWelcomeOpen && studioDrawerTab === null && installState?.status !== 'running' && (
          <div className={`bdf-setup-nudge ${contextualClipEditorVisible || audioEditorOpen ? 'above-editor-bar' : ''}`} role="status" aria-live="polite">
            <div className="bdf-setup-nudge-head">
              <Cpu size={14} aria-hidden="true" />
              <strong>{t('Install DiffSinger voicebank to sing')}</strong>
            </div>
            <p>{t('Melody preview is active. Install an open DiffSinger voicebank and vocoder in Setup to render singing vocals on CPU or GPU.')}</p>
            <div className="bdf-setup-nudge-actions">
              <button
                type="button"
                className="is-primary"
                onClick={() => {
                  setSetupNudgeDismissed(true)
                  setStudioDrawerTab('system')
                }}
              >
                {t('Install AI Vocal')}
              </button>
              <button
                type="button"
                onClick={() => setSetupNudgeDismissed(true)}
              >
                {t('Use Preview')}
              </button>
            </div>
          </div>
        )}
        {handoffExternalAudioHint && (
          <div className="handoff-global-hint" data-testid="handoff-global-hint" role="status" aria-live="polite">
            <span>{t('Stable external audio detected in the DAW hotfolder: {name}. Nothing was imported automatically.', { name: handoffExternalAudioHint.fileName })}</span>
            <button type="button" onClick={() => setStudioDrawerTab('export')}>{t('Open Handoff')}</button>
            <button type="button" aria-label={t('Dismiss hotfolder hint')} onClick={() => setHandoffExternalAudioHint(null)}>×</button>
          </div>
        )}
        {crossWindowConflict && (
          <div className="handoff-global-hint" data-testid="cross-window-conflict-banner" role="alert">
            <span>{t('Another window saved newer conflicting changes to this project. Choose whether to load the external version or keep your local edits.')}</span>
            <button
              type="button"
              onClick={() => {
                const incoming = crossWindowConflict.incoming
                if (saveTimer.current) { window.clearTimeout(saveTimer.current); saveTimer.current = null }
                clearTransactionState()
                saveVersion.current += 1
                rememberUndoSignature(incoming)
                setProjectRef(incoming)
                applyLoopFromProject(incoming)
                markCleanServerSnapshot(incoming)
                setError('')
              }}
            >
              {t('Load newer version')}
            </button>
            <button
              type="button"
              onClick={() => {
                const current = projectRef.current
                const incoming = crossWindowConflict.incoming
                if (!current) return
                const { merged, conflicts } = mergeCrossWindowProjects(serverBaseProjectRef.current, current, incoming)
                const knownConflicts = new Set(crossWindowConflict.conflicts)
                const unseenConflicts = conflicts.filter(field => !knownConflicts.has(field))
                if (unseenConflicts.length > 0) {
                  const nextConflict = { projectId: incoming.id, incoming, conflicts }
                  crossWindowConflictRef.current = nextConflict
                  setCrossWindowConflict(nextConflict)
                  return
                }
                recordServerSnapshot(incoming)
                crossWindowConflictRef.current = null
                setCrossWindowConflict(null)
                setError('')
                setProjectRef(merged)
                applyLoopFromProject(merged)
                localDirtySeqRef.current += 1
                void saveProjectNow(merged, { forceOverwrite: true })
              }}
            >
              {t('Keep my edits & save')}
            </button>
          </div>
        )}
        {error && !crossWindowConflict && (
          <div className="error-banner global" onClick={() => setError("")}>
            {formatRuntimeMessage(error, locale)}
          </div>
        )}
      </div>
    </div>
  )
}
