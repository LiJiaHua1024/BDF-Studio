import { useCallback, useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { api, renderFileUrl } from '../api'
import { subscribeServerEvents, subscribeServerReconnect } from '../eventStream'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { DawAudioPlayer, DawModal } from './daw'
import { chordTrack } from '../chords'
import {
  ackDesktopClosePrompt,
  applyDesktopOrCssZoom,
  clampUiZoom,
  closeCurrentDesktopWindow,
  closeSubWindow,
  createStudioSyncChannel,
  isFramelessDesktopChrome,
  isDesktopWebView,
  isTauriDesktop,
  parseSubWindowParams,
  resolveDesktopClose,
  resolveInitialUiZoom,
  revealDesktopPath,
  setDesktopDirtyState,
  shouldSuppressDesktopShortcut,
  stepUiZoom,
  type StudioSyncChannel,
} from '../desktopBridge'
import { formatRuntimeMessage, tr, tStatus, useI18n } from '../i18n'
import { frozenTrackLockViolation } from '../freeze'
import { canonicalJson } from '../renderFingerprint'
import { copyTextToClipboard, hasActiveTextSelection, isCopyableContextMenuTarget } from '../clipboard'
import type {
  BootstrapInstallState,
  BusTrack,
  EffectInstance,
  LoudnessReading,
  Project,
  RenderJob,
  SubWindowKind,
  Track,
} from '../types'
import { videoTrack } from '../video'
import { isImeComposing, isShortcutCaptureEvent, matchesShortcut } from '../shortcuts'
import MixerPanel from './MixerPanel'
import { DesktopWindowBrand, DesktopWindowControls } from './DesktopWindowChrome'
import SystemDiagnosticsPanel from './SystemDiagnosticsPanel'
import VideoMonitor from './VideoMonitor'

interface Props {
  kind: SubWindowKind
  initialProjectId?: string | null
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value))
}

function sameJsonValue(a: unknown, b: unknown): boolean {
  return canonicalJson(a) === canonicalJson(b)
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function mergeRecordFields(
  base: Record<string, unknown>,
  local: Record<string, unknown>,
  remote: Record<string, unknown>,
  conflicts: string[],
  prefix: string,
  options?: { maxNumeric?: boolean; atomicKeys?: Set<string> },
): Record<string, unknown> {
  const keys = new Set([...Object.keys(base), ...Object.keys(local), ...Object.keys(remote)])
  const merged: Record<string, unknown> = {}
  for (const key of keys) {
    const bVal = base[key]
    const lVal = local[key]
    const rVal = remote[key]
    if (options?.maxNumeric) {
      const mergedMax = Math.max(Number(lVal || 0), Number(rVal || 0))
      if (mergedMax > 0) merged[key] = mergedMax
      continue
    }
    const localChanged = !sameJsonValue(lVal, bVal)
    const remoteChanged = !sameJsonValue(rVal, bVal)
    if (!localChanged && !remoteChanged) {
      if (lVal !== undefined) merged[key] = clone(lVal)
    } else if (localChanged && !remoteChanged) {
      if (lVal !== undefined) merged[key] = clone(lVal)
    } else if (!localChanged && remoteChanged) {
      if (rVal !== undefined) merged[key] = clone(rVal)
    } else if (sameJsonValue(lVal, rVal)) {
      if (lVal !== undefined) merged[key] = clone(lVal)
    } else if (!options?.atomicKeys?.has(key) && isPlainRecord(bVal) && isPlainRecord(lVal) && isPlainRecord(rVal)) {
      merged[key] = mergeRecordFields(bVal, lVal, rVal, conflicts, `${prefix}.${key}`)
    } else {
      conflicts.push(`${prefix}.${key}`)
      if (lVal !== undefined) merged[key] = clone(lVal)
    }
  }
  return merged
}

function mergeIdCollections<T extends { id: string }>(
  baseList: T[],
  localList: T[],
  remoteList: T[],
  conflicts: string[],
  prefix: string,
  mergeItem: (b: T, l: T, r: T, itemPrefix: string) => T,
): T[] {
  const baseById = new Map(baseList.map(item => [item.id, item]))
  const localById = new Map(localList.map(item => [item.id, item]))
  const remoteById = new Map(remoteList.map(item => [item.id, item]))
  const orderedIds: string[] = []
  const seen = new Set<string>()
  for (const list of [remoteList, localList]) {
    for (const item of list) {
      if (!seen.has(item.id)) {
        seen.add(item.id)
        orderedIds.push(item.id)
      }
    }
  }
  const merged: T[] = []
  for (const id of orderedIds) {
    const b = baseById.get(id)
    const l = localById.get(id)
    const r = remoteById.get(id)
    if (b && l && r) {
      const lChanged = !sameJsonValue(l, b)
      const rChanged = !sameJsonValue(r, b)
      if (!lChanged && !rChanged) merged.push(clone(l))
      else if (lChanged && !rChanged) merged.push(clone(l))
      else if (!lChanged && rChanged) merged.push(clone(r))
      else if (sameJsonValue(l, r)) merged.push(clone(l))
      else merged.push(mergeItem(b, l, r, `${prefix}[${id}]`))
    } else if (!b && l && r) {
      if (sameJsonValue(l, r)) merged.push(clone(l))
      else {
        conflicts.push(`${prefix}[${id}]`)
        merged.push(clone(l))
      }
    } else if (!b && l && !r) {
      merged.push(clone(l))
    } else if (!b && !l && r) {
      merged.push(clone(r))
    } else if (b && l && !r) {
      if (!sameJsonValue(l, b)) {
        conflicts.push(`${prefix}[${id}]`)
        merged.push(clone(l))
      }
    } else if (b && !l && r) {
      if (!sameJsonValue(r, b)) {
        conflicts.push(`${prefix}[${id}]`)
      }
    }
  }
  return merged
}

function mergeCrossWindowProjects(
  base: Project,
  local: Project,
  remote: Project,
): { merged: Project; conflicts: string[] } {
  const conflicts: string[] = []
  const merged = clone(local) as Project & Record<string, unknown>
  const bRec = base as unknown as Record<string, unknown>
  const lRec = local as unknown as Record<string, unknown>
  const rRec = remote as unknown as Record<string, unknown>
  const keys = new Set([...Object.keys(bRec), ...Object.keys(lRec), ...Object.keys(rRec)])

  for (const key of keys) {
    if (key === 'updated_at') continue
    const bVal = bRec[key]
    const lVal = lRec[key]
    const rVal = rRec[key]
    if (key === 'tracks') {
      merged.tracks = mergeIdCollections<Track>(
        base.tracks || [],
        local.tracks || [],
        remote.tracks || [],
        conflicts,
        'tracks',
        (bTrack, lTrack, rTrack, prefix) =>
          mergeRecordFields(
            bTrack as unknown as Record<string, unknown>,
            lTrack as unknown as Record<string, unknown>,
            rTrack as unknown as Record<string, unknown>,
            conflicts,
            prefix,
          ) as unknown as Track,
      )
      continue
    }
    if (key === 'buses') {
      merged.buses = mergeIdCollections<BusTrack>(
        base.buses || [],
        local.buses || [],
        remote.buses || [],
        conflicts,
        'buses',
        (bBus, lBus, rBus, prefix) =>
          mergeRecordFields(
            bBus as unknown as Record<string, unknown>,
            lBus as unknown as Record<string, unknown>,
            rBus as unknown as Record<string, unknown>,
            conflicts,
            prefix,
          ) as unknown as BusTrack,
      )
      continue
    }
    if (key === 'metadata' && (bVal === undefined || isPlainRecord(bVal)) && (lVal === undefined || isPlainRecord(lVal)) && (rVal === undefined || isPlainRecord(rVal))) {
      merged.metadata = mergeRecordFields(
        (bVal as Record<string, unknown>) || {},
        (lVal as Record<string, unknown>) || {},
        (rVal as Record<string, unknown>) || {},
        conflicts,
        'metadata',
      )
      continue
    }
    if (key === 'render_job_awareness' && (bVal === undefined || isPlainRecord(bVal)) && (lVal === undefined || isPlainRecord(lVal)) && (rVal === undefined || isPlainRecord(rVal))) {
      merged.render_job_awareness = mergeRecordFields(
        (bVal as Record<string, unknown>) || {},
        (lVal as Record<string, unknown>) || {},
        (rVal as Record<string, unknown>) || {},
        conflicts,
        'render_job_awareness',
        { maxNumeric: true },
      ) as unknown as Project['render_job_awareness']
      continue
    }
    if (key === 'chord_track' && isPlainRecord(bVal) && isPlainRecord(lVal) && isPlainRecord(rVal)) {
      merged.chord_track = mergeRecordFields(bVal, lVal, rVal, conflicts, 'chord_track') as unknown as Project['chord_track']
      continue
    }
    if (key === 'video_track' && isPlainRecord(bVal) && isPlainRecord(lVal) && isPlainRecord(rVal)) {
      const bClip = isPlainRecord(bVal.clip) ? bVal.clip : null
      const lClip = isPlainRecord(lVal.clip) ? lVal.clip : null
      const rClip = isPlainRecord(rVal.clip) ? rVal.clip : null
      const sameClipId = Boolean(bClip && lClip && rClip && bClip.id && bClip.id === lClip.id && lClip.id === rClip.id)
      merged.video_track = mergeRecordFields(
        bVal,
        lVal,
        rVal,
        conflicts,
        'video_track',
        sameClipId ? undefined : { atomicKeys: new Set(['clip']) },
      ) as unknown as Project['video_track']
      continue
    }
    const localChanged = !sameJsonValue(lVal, bVal)
    const remoteChanged = !sameJsonValue(rVal, bVal)
    if (!localChanged && remoteChanged) {
      if (rVal !== undefined) merged[key] = clone(rVal)
      else delete merged[key]
    } else if (localChanged && remoteChanged && !sameJsonValue(lVal, rVal)) {
      conflicts.push(key)
    }
  }
  return { merged, conflicts }
}

function effectsUndoKey(effects: EffectInstance[] | undefined, prefix: string): string | undefined {
  return Array.isArray(effects) ? `${prefix}:${effects.map(effect => `${effect.id}:${effect.type}`).join('|')}` : undefined
}

function emptySyncedLoudnessReading(): LoudnessReading {
  return { available: false, exact48k: false, sampleRate: 0, momentary: -120, shortTerm: -120, integrated: -120, truePeakDb: -120, maxMomentary: -120, maxShortTerm: -120, history: [] }
}

function formatConflictFieldLabel(
  field: string,
  base: Project | null,
  local: Project | null,
  remote: Project | null,
): string {
  const trackMatch = /^tracks\[([^\]]+)\](?:\.(.+))?$/.exec(field)
  if (trackMatch) {
    const [, id, prop] = trackMatch
    const found =
      local?.tracks?.find(item => item.id === id)
      || remote?.tracks?.find(item => item.id === id)
      || base?.tracks?.find(item => item.id === id)
    if (found?.name) return prop ? `${found.name} (${prop})` : found.name
  }
  const busMatch = /^buses\[([^\]]+)\](?:\.(.+))?$/.exec(field)
  if (busMatch) {
    const [, id, prop] = busMatch
    const found =
      local?.buses?.find(item => item.id === id)
      || remote?.buses?.find(item => item.id === id)
      || base?.buses?.find(item => item.id === id)
    if (found?.name) return prop ? `${found.name} (${prop})` : found.name
  }
  return field
}

const WINDOW_TITLE_KEYS: Record<SubWindowKind, string> = {
  mixer: 'BDF Studio Mixer',
  video: 'BDF Studio Video Monitor',
  setup: 'BDF Studio AI Engine Setup',
  jobs: 'BDF Studio Render Jobs',
}

export default function SubWindowApp(props: Props) {
  const { locale, t } = useI18n()
  const framelessDesktopChrome = isFramelessDesktopChrome()
  const [project, setProject] = useState<Project | null>(null)
  const [selectedTrackId, setSelectedTrackId] = useState<string | undefined>()
  const [jobs, setJobs] = useState<RenderJob[]>([])
  const [installState, setInstallState] = useState<BootstrapInstallState | null>(null)
  const [error, setError] = useState('')
  const [clockNow, setClockNow] = useState(() => Date.now())
  const [pastMutations, setPastMutations] = useState<Project[]>([])
  const [futureMutations, setFutureMutations] = useState<Project[]>([])
  const [transport, setTransport] = useState<{
    playing: boolean
    playheadTicks: number
    loopRange: { start: number; end: number } | null
  }>({ playing: false, playheadTicks: 0, loopRange: null })
  const transportRef = useRef(transport)
  transportRef.current = transport

  const [crossWindowConflict, setCrossWindowConflict] = useState<{ remote: Project; message: string } | null>(null)
  const [cancelingJobIds, setCancelingJobIds] = useState<string[]>([])
  const cancelingJobIdsRef = useRef<Set<string>>(new Set())
  const [copiedJobErrorId, setCopiedJobErrorId] = useState('')
  const [closePrompt, setClosePrompt] = useState<{ open: boolean; busy: boolean; error: string }>({ open: false, busy: false, error: '' })
  const [subwindowDirty, setSubwindowDirty] = useState(false)
  const [uiZoom, setUiZoom] = useState(() => {
    const stored = safeStorageGet('bdf_studio_ui_zoom')
    const initial = resolveInitialUiZoom(stored, typeof window !== 'undefined' ? window.location.search : '')
    if ((stored === null || stored.trim() === '') && Math.abs(initial - 1) > 1e-3) {
      safeStorageSet('bdf_studio_ui_zoom', String(initial))
    }
    return initial
  })
  const uiZoomRef = useRef(uiZoom)
  uiZoomRef.current = uiZoom
  const applyUiZoom = useCallback((nextRaw: number) => {
    const clamped = clampUiZoom(nextRaw)
    uiZoomRef.current = clamped
    setUiZoom(clamped)
    safeStorageSet('bdf_studio_ui_zoom', String(clamped))
    void applyDesktopOrCssZoom(clamped)
  }, [])
  const projectRef = useRef<Project | null>(null)
  const projectLoadGenerationRef = useRef(0)
  const projectSwitchSeqRef = useRef(0)
  const jobsPollSeqRef = useRef(0)
  const installPollSeqRef = useRef(0)
  const saveTimerRef = useRef<number | null>(null)
  const saveChainRef = useRef<Promise<void>>(Promise.resolve())
  const serverBaseProjectRef = useRef<Project | null>(null)
  const serverUpdatedAtRef = useRef(0)
  const localDirtySeqRef = useRef(0)
  const syncedDirtySeqRef = useRef(0)
  const inFlightSaveRef = useRef(false)
  const saveErrorRef = useRef('')
  const pendingSseProjectRef = useRef<Project | null>(null)
  const saveVersionRef = useRef(0)
  const crossWindowConflictRef = useRef<{ remote: Project; message: string } | null>(null)
  crossWindowConflictRef.current = crossWindowConflict
  const subwindowHasUnsavedChanges = useCallback(() => {
    return (
      saveTimerRef.current !== null
      || inFlightSaveRef.current
      || localDirtySeqRef.current > syncedDirtySeqRef.current
      || crossWindowConflictRef.current !== null
      || Boolean(saveErrorRef.current)
    )
  }, [])
  const syncSubwindowDirty = useCallback(() => {
    const dirty = subwindowHasUnsavedChanges()
    setSubwindowDirty(dirty)
    if (isTauriDesktop()) void setDesktopDirtyState(dirty)
  }, [subwindowHasUnsavedChanges])
  const updateCrossWindowConflict = useCallback((next: { remote: Project; message: string } | null) => {
    crossWindowConflictRef.current = next
    if (next) {
      if (saveTimerRef.current) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      const prevSaveError = saveErrorRef.current
      saveErrorRef.current = ''
      if (prevSaveError) {
        setError(current => (current === prevSaveError ? '' : current))
      }
    }
    setCrossWindowConflict(next)
    syncSubwindowDirty()
  }, [syncSubwindowDirty])
  const syncChannelRef = useRef<StudioSyncChannel | null>(null)
  const syncedMixerLevelsRef = useRef<{ projectId: string; levels: Record<string, number>; master: number; at: number } | null>(null)
  const syncedLoudnessRef = useRef<{ projectId: string; reading: LoudnessReading; at: number } | null>(null)
  const loudnessResetPendingRef = useRef(false)
  const lastUndoableEditRef = useRef<{ key: string; time: number }>({ key: '', time: 0 })

  const setProjectRef = useCallback((next: Project | null) => {
    projectRef.current = next
    setProject(next)
  }, [])

  const recordServerSnapshot = useCallback((snapshot: Project) => {
    serverBaseProjectRef.current = clone(snapshot)
    serverUpdatedAtRef.current = Math.max(serverUpdatedAtRef.current, Number(snapshot.updated_at || 0))
  }, [])

  const markCleanServerSnapshot = useCallback((snapshot: Project) => {
    serverBaseProjectRef.current = clone(snapshot)
    serverUpdatedAtRef.current = Number(snapshot.updated_at || 0)
    localDirtySeqRef.current = 0
    syncedDirtySeqRef.current = 0
    saveErrorRef.current = ''
    updateCrossWindowConflict(null)
    setPastMutations([])
    setFutureMutations([])
    syncSubwindowDirty()
  }, [updateCrossWindowConflict, syncSubwindowDirty])

  useEffect(() => {
    if (!isTauriDesktop()) return
    void setDesktopDirtyState(subwindowDirty)
  }, [subwindowDirty])

  const hasLocalDirtyChanges = useCallback(() => {
    return localDirtySeqRef.current > syncedDirtySeqRef.current
  }, [])

  useEffect(() => {
    document.title = t(WINDOW_TITLE_KEYS[props.kind])
  }, [props.kind, t])

  useEffect(() => {
    if (!isDesktopWebView()) return
    if (Math.abs(uiZoomRef.current - 1) > 1e-3) {
      void applyDesktopOrCssZoom(uiZoomRef.current)
    }
    const onContextMenu = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null
      if (isCopyableContextMenuTarget(target)) return
      event.preventDefault()
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event)) return
      if (shouldSuppressDesktopShortcut(event)) event.preventDefault()
      if (isTauriDesktop() && (event.ctrlKey || event.metaKey) && !event.altKey) {
        const target = event.target instanceof Element ? event.target : null
        if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), .shortcut-capture')) return
        const isZoomIn = event.key === '+' || event.key === '=' || event.code === 'Equal' || event.code === 'NumpadAdd'
        const isZoomOut = event.key === '-' || event.key === '_' || event.code === 'Minus' || event.code === 'NumpadSubtract'
        const isZoomReset = event.key === '0' || event.code === 'Digit0' || event.code === 'Numpad0'
        if (isZoomIn || isZoomOut || isZoomReset) {
          event.preventDefault()
          applyUiZoom(stepUiZoom(uiZoomRef.current, isZoomReset ? 'reset' : isZoomIn ? 'in' : 'out'))
        }
      }
    }
    window.addEventListener('contextmenu', onContextMenu)
    window.addEventListener('keydown', onKeyDown, true)
    return () => {
      window.removeEventListener('contextmenu', onContextMenu)
      window.removeEventListener('keydown', onKeyDown, true)
    }
  }, [applyUiZoom])

  const desktopProjectSyncProbeRef = useRef<Promise<boolean> | null>(null)
  const desktopProjectReportChainRef = useRef<Promise<void>>(Promise.resolve())
  const desktopProjectSyncEnabled = useCallback(() => {
    if (!isDesktopWebView()) return Promise.resolve(false)
    if (!desktopProjectSyncProbeRef.current) {
      desktopProjectSyncProbeRef.current = api.desktopCapabilities()
        .then(capabilities => Boolean(capabilities.desktop_mode))
        .catch(() => false)
    }
    return desktopProjectSyncProbeRef.current
  }, [])

  const reportDesktopProject = useCallback((projectId: string) => {
    const runReport = async () => {
      const enabled = await desktopProjectSyncEnabled()
      if (!enabled) return
      await api.updateDesktopWindowProject(props.kind, projectId).catch(() => undefined)
    }
    const chained = desktopProjectReportChainRef.current.then(runReport, runReport)
    desktopProjectReportChainRef.current = chained.then(() => undefined, () => undefined)
  }, [desktopProjectSyncEnabled, props.kind])

  const loadProjectById = useCallback(async (preferredId?: string | null, options?: { preferExplicit?: boolean }) => {
    const generation = ++projectLoadGenerationRef.current
    const isCurrentLoad = () => generation === projectLoadGenerationRef.current
    const list = await api.listProjects()
    if (!isCurrentLoad()) return
    const remembered = safeStorageGet('bdf_studio_current_project_id')
    const openableProjects = list.filter(item => !item.corrupt && item.openable !== false)
    const rememberedValid = remembered && openableProjects.some(item => item.id === remembered) ? remembered : null
    const preferredValid = preferredId && openableProjects.some(item => item.id === preferredId) ? preferredId : null
    const desktopRestoration = parseSubWindowParams(window.location.search).isDesktop
    const preferRemembered = desktopRestoration && !options?.preferExplicit
    const targetId =
      (preferRemembered ? rememberedValid || preferredValid : preferredValid || rememberedValid) ||
      openableProjects[0]?.id
    if (targetId) {
      const loaded = await api.getProject(targetId)
      if (!isCurrentLoad()) return
      if (saveTimerRef.current) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      saveVersionRef.current += 1
      loudnessResetPendingRef.current = false
      markCleanServerSnapshot(loaded)
      setProjectRef(loaded)
      reportDesktopProject(loaded.id)
      syncChannelRef.current?.post({ type: 'sync_request', projectId: loaded.id })
      setSelectedTrackId(current =>
        current && loaded.tracks.some(track => track.id === current) ? current : loaded.tracks[0]?.id,
      )
      lastUndoableEditRef.current = { key: '', time: 0 }
      return
    }
    const created = await api.createProject(tr('Untitled BDF Studio Project'))
    if (!isCurrentLoad()) return
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    saveVersionRef.current += 1
    loudnessResetPendingRef.current = false
    markCleanServerSnapshot(created)
    setProjectRef(created)
    reportDesktopProject(created.id)
    syncChannelRef.current?.post({ type: 'sync_request', projectId: created.id })
    setSelectedTrackId(created.tracks[0]?.id)
    lastUndoableEditRef.current = { key: '', time: 0 }
  }, [markCleanServerSnapshot, reportDesktopProject, setProjectRef])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        await loadProjectById(props.initialProjectId)
        const [initialJobs, initialInstall] = await Promise.all([
          api.jobs().catch(() => [] as RenderJob[]),
          api.systemInstallStatus().catch(() => null),
        ])
        if (!cancelled) {
          setJobs(initialJobs)
          setInstallState(initialInstall)
        }
      } catch (err: any) {
        if (!cancelled) setError(err?.message || String(err))
      }
    })()
    return () => {
      cancelled = true
      projectLoadGenerationRef.current += 1
    }
  }, [props.initialProjectId, loadProjectById])

  useEffect(() => {
    const channel = createStudioSyncChannel()
    syncChannelRef.current = channel
    const unsubscribe = channel.subscribe(message => {
      if (message.type === 'project_switch') {
        const switchSeq = ++projectSwitchSeqRef.current
        if (projectRef.current?.id !== message.projectId) {
          const targetProjectId = message.projectId
          syncedMixerLevelsRef.current = null
          syncedLoudnessRef.current = null
          loudnessResetPendingRef.current = false
          void (async () => {
            if (saveTimerRef.current || hasLocalDirtyChanges() || inFlightSaveRef.current) {
              const flushed = await flushPendingSaveRef.current().catch(() => false)
              if (!flushed) {
                if (projectSwitchSeqRef.current === switchSeq) {
                  setError(tr('Please save or resolve conflicts on the current project before switching projects.'))
                }
                return
              }
            }
            if (projectSwitchSeqRef.current !== switchSeq) return
            if (projectRef.current?.id !== targetProjectId) {
              try {
                await loadProjectById(targetProjectId, { preferExplicit: true })
              } catch (err: any) {
                if (projectSwitchSeqRef.current === switchSeq) setError(err?.message || String(err))
              }
            }
          })()
        }
        return
      }
      if (message.type === 'selection') {
        if (!projectRef.current || message.projectId === projectRef.current.id) {
          setSelectedTrackId(message.selectedTrackId)
        }
        return
      }
      if (message.type === 'transport') {
        if (!projectRef.current || message.projectId === projectRef.current.id) {
          setTransport({
            playing: message.playing,
            playheadTicks: message.playheadTicks,
            loopRange: message.loopRange,
          })
        }
        return
      }
      if (message.type === 'loudness_reset_applied') {
        if (!projectRef.current || message.projectId === projectRef.current.id) {
          loudnessResetPendingRef.current = false
          syncedLoudnessRef.current = {
            projectId: message.projectId,
            reading: emptySyncedLoudnessReading(),
            at: performance.now(),
          }
          window.dispatchEvent(new Event('bdf-loudness-reset'))
        }
        return
      }
      if (message.type === 'mixer_levels') {
        if (!projectRef.current || message.projectId !== projectRef.current.id) return
        syncedMixerLevelsRef.current = {
          projectId: message.projectId,
          levels: message.levels || {},
          master: Number(message.master) || 0,
          at: performance.now(),
        }
        if (message.loudness && !loudnessResetPendingRef.current) {
          syncedLoudnessRef.current = {
            projectId: message.projectId,
            reading: message.loudness,
            at: performance.now(),
          }
        }
      }
    })
    return () => {
      unsubscribe()
      channel.close()
      syncChannelRef.current = null
    }
  }, [loadProjectById])

  const reconcileIncomingProjectRef = useRef<(incoming: Project) => void>(() => {})

  useEffect(() => {
    const unsubscribe = subscribeServerEvents({
      project_updated: event => {
        try {
          const data = JSON.parse(event.data)
          const incoming = data.payload?.project as Project | undefined
          const current = projectRef.current
          if (incoming) {
            reconcileIncomingProjectRef.current(incoming)
          } else if (data.payload?.project_id && current?.id === data.payload.project_id) {
            const loadGen = projectLoadGenerationRef.current
            void api.getProject(current.id).then(fetched => {
              if (projectLoadGenerationRef.current !== loadGen) return
              reconcileIncomingProjectRef.current(fetched)
            }).catch(() => {})
          }
        } catch {}
      },
      render_job: event => {
        try {
          const data = JSON.parse(event.data)
          const job = data.payload as RenderJob
          jobsPollSeqRef.current += 1
          setJobs(current => [job, ...current.filter(item => item.id !== job.id)])
        } catch {}
      },
      system_install: event => {
        try {
          const data = JSON.parse(event.data)
          if (data.payload) {
            installPollSeqRef.current += 1
            setInstallState(data.payload as BootstrapInstallState)
          }
        } catch {}
      },
      catalog_install_error: event => {
        try {
          const data = JSON.parse(event.data)
          const msg = String(data.payload?.error || '').trim()
          if (msg) setError(msg)
        } catch {}
      },
    })
    const unsubReconnect = subscribeServerReconnect(() => {
      const current = projectRef.current
      if (current) {
        const loadGen = projectLoadGenerationRef.current
        void api.getProject(current.id).then(fetched => {
          if (projectLoadGenerationRef.current !== loadGen) return
          reconcileIncomingProjectRef.current(fetched)
        }).catch(() => {})
      }
      const jSeq = ++jobsPollSeqRef.current
      void api.jobs().then(list => {
        if (jobsPollSeqRef.current === jSeq) setJobs(list)
      }).catch(() => {})
      const iSeq = ++installPollSeqRef.current
      void api.systemInstallStatus().then(state => {
        if (installPollSeqRef.current === iSeq) setInstallState(state)
      }).catch(() => {})
    })
    return () => {
      unsubscribe()
      unsubReconnect()
    }
  }, [setProjectRef])

  useEffect(() => {
    if (props.kind !== 'jobs') return
    let active = true
    let inFlight = false
    const timer = window.setInterval(() => {
      if (inFlight) return
      inFlight = true
      const seq = ++jobsPollSeqRef.current
      api.jobs()
        .then(list => { if (active && jobsPollSeqRef.current === seq) setJobs(list) })
        .catch(() => {})
        .finally(() => { inFlight = false })
    }, 1800)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [props.kind])

  useEffect(() => {
    if (installState?.status !== 'running') return
    let active = true
    let inFlight = false
    const timer = window.setInterval(() => {
      if (inFlight) return
      inFlight = true
      const seq = ++installPollSeqRef.current
      api.systemInstallStatus()
        .then(state => { if (active && installPollSeqRef.current === seq) setInstallState(state) })
        .catch(() => {})
        .finally(() => { inFlight = false })
    }, 1200)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [installState?.status])

  const projectJobs = project ? jobs.filter(job => job.project_id === project.id).slice(0, 12) : []
  const hasActiveJobs = projectJobs.some(job => job.status === 'queued' || job.status === 'running')

  useEffect(() => {
    if (!hasActiveJobs) return
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hasActiveJobs])

  const persistProjectRef = useRef<(next: Project, immediate?: boolean) => void>(() => {})
  const flushPendingSaveRef = useRef<() => Promise<boolean>>(async () => true)

  const reconcileIncomingProject = useCallback((incoming: Project) => {
    const current = projectRef.current
    if (!current) {
      markCleanServerSnapshot(incoming)
      setProjectRef(incoming)
      return
    }
    if (incoming.id !== current.id) return
    const remoteUpdated = Number(incoming.updated_at || 0)
    if (remoteUpdated <= serverUpdatedAtRef.current + 1e-6) return
    if (inFlightSaveRef.current) {
      pendingSseProjectRef.current = incoming
      return
    }
    if (!hasLocalDirtyChanges()) {
      if (saveTimerRef.current) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      markCleanServerSnapshot(incoming)
      setProjectRef(incoming)
      return
    }
    const base = serverBaseProjectRef.current
    if (base && base.id === incoming.id) {
      const { merged, conflicts } = mergeCrossWindowProjects(base, current, incoming)
      if (conflicts.length === 0) {
        recordServerSnapshot(incoming)
        setPastMutations([])
        setFutureMutations([])
        merged.updated_at = Math.max(Number(current.updated_at || 0), remoteUpdated, Date.now() / 1000)
        updateCrossWindowConflict(null)
        setProjectRef(merged)
        if (hasLocalDirtyChanges() && !saveTimerRef.current && !inFlightSaveRef.current) {
          persistProjectRef.current(merged)
        }
        return
      }
      const friendlyFields = conflicts
        .slice(0, 3)
        .map(field => formatConflictFieldLabel(field, base, current, incoming))
        .join(', ')
      updateCrossWindowConflict({
        remote: clone(incoming),
        message: t('Another window updated conflicting fields ({fields}). Autosave paused to preserve both edits.', { fields: friendlyFields }),
      })
      return
    }
    updateCrossWindowConflict({
      remote: clone(incoming),
      message: t('Another window saved a newer version while this window had unsaved edits. Autosave paused.'),
    })
  }, [hasLocalDirtyChanges, markCleanServerSnapshot, recordServerSnapshot, setProjectRef, t, updateCrossWindowConflict])

  reconcileIncomingProjectRef.current = reconcileIncomingProject

  const persistProject = useCallback((next: Project, immediate = false) => {
    if (crossWindowConflictRef.current) return
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    const versionAtSchedule = saveVersionRef.current
    const enqueueSave = () => {
      if (saveVersionRef.current !== versionAtSchedule || crossWindowConflictRef.current) return
      const runSave = saveChainRef.current.catch(() => {}).then(async () => {
        if (saveVersionRef.current !== versionAtSchedule || crossWindowConflictRef.current) return
        const latest = projectRef.current
        if (!latest || latest.id !== next.id) return
        const seqAtStart = localDirtySeqRef.current
        inFlightSaveRef.current = true
        syncSubwindowDirty()
        try {
          const preMergeLocal = clone(latest)
          let remoteMerged = false
          let payloadToSave = latest
          try {
            const latestRemote = await api.getProject(latest.id)
            if (saveVersionRef.current !== versionAtSchedule || crossWindowConflictRef.current) return
            if (
              latestRemote.id === latest.id &&
              Number(latestRemote.updated_at || 0) > serverUpdatedAtRef.current + 1e-6
            ) {
              const base = serverBaseProjectRef.current
              const mergedResult =
                base && base.id === latest.id
                  ? mergeCrossWindowProjects(base, latest, latestRemote)
                  : { merged: latestRemote, conflicts: ['project'] }
              if (mergedResult.conflicts.length > 0) {
                const friendlyFields = mergedResult.conflicts
                  .slice(0, 3)
                  .map(field => formatConflictFieldLabel(field, base, latest, latestRemote))
                  .join(', ')
                updateCrossWindowConflict({
                  remote: clone(latestRemote),
                  message: t('Another window saved conflicting changes ({fields}). Autosave paused to avoid overwriting.', { fields: friendlyFields }),
                })
                return
              }
              recordServerSnapshot(latestRemote)
              setPastMutations([])
              setFutureMutations([])
              remoteMerged = true
              payloadToSave = mergedResult.merged
              payloadToSave.updated_at = Math.max(
                Number(latest.updated_at || 0),
                Number(latestRemote.updated_at || 0),
                Date.now() / 1000,
              )
              if (localDirtySeqRef.current === seqAtStart && projectRef.current?.id === latest.id) {
                setProjectRef(payloadToSave)
              }
            }
          } catch (fetchErr: any) {
            if (saveVersionRef.current === versionAtSchedule) {
              const msg = fetchErr?.message || String(fetchErr)
              saveErrorRef.current = msg
              setError(msg)
              syncSubwindowDirty()
            }
            return
          }
          pendingSseProjectRef.current = null
          const saved = await api.saveProject(payloadToSave)
          if (saveVersionRef.current !== versionAtSchedule) return
          saveErrorRef.current = ''
          recordServerSnapshot(saved)
          if (localDirtySeqRef.current === seqAtStart) {
            syncedDirtySeqRef.current = seqAtStart
            if (projectRef.current && projectRef.current.id === saved.id) {
              setProjectRef(saved)
            }
          } else if (projectRef.current?.id === saved.id) {
            syncedDirtySeqRef.current = Math.max(syncedDirtySeqRef.current, seqAtStart)
            const current = projectRef.current
            const mergeBase = remoteMerged ? preMergeLocal : payloadToSave
            const mergedAfter = mergeCrossWindowProjects(mergeBase, current, saved)
            if (mergedAfter.conflicts.length > 0) {
              const friendlyFields = mergedAfter.conflicts
                .slice(0, 3)
                .map(field => formatConflictFieldLabel(field, mergeBase, current, saved))
                .join(', ')
              updateCrossWindowConflict({
                remote: clone(saved),
                message: t('Another window saved conflicting changes ({fields}). Autosave paused to avoid overwriting.', { fields: friendlyFields }),
              })
              return
            }
            if (remoteMerged) {
              setPastMutations([])
              setFutureMutations([])
            }
            mergedAfter.merged.updated_at = Math.max(Number(current.updated_at || 0), Number(saved.updated_at || 0))
            setProjectRef(mergedAfter.merged)
            if (!saveTimerRef.current && projectRef.current) {
              persistProjectRef.current(projectRef.current)
            }
          }
        } catch (err: any) {
          if (saveVersionRef.current === versionAtSchedule) {
            const msg = err?.message || String(err)
            saveErrorRef.current = msg
            setError(msg)
          }
        } finally {
          inFlightSaveRef.current = false
          syncSubwindowDirty()
          const deferred = pendingSseProjectRef.current
          pendingSseProjectRef.current = null
          if (deferred && projectRef.current && deferred.id === projectRef.current.id && Number(deferred.updated_at || 0) > serverUpdatedAtRef.current + 1e-6) {
            queueMicrotask(() => reconcileIncomingProjectRef.current(deferred))
          }
        }
      })
      saveChainRef.current = runSave
    }
    if (immediate) {
      enqueueSave()
      return
    }
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      enqueueSave()
    }, 90)
  }, [recordServerSnapshot, setProjectRef, t])

  persistProjectRef.current = persistProject

  const flushPendingSave = useCallback(async () => {
    if (crossWindowConflictRef.current) return false
    const current = projectRef.current
    if (!current) return false
    if (saveTimerRef.current || (hasLocalDirtyChanges() && !inFlightSaveRef.current)) {
      persistProject(current, true)
    }
    await saveChainRef.current.catch(() => {})
    return !crossWindowConflictRef.current && !hasLocalDirtyChanges()
  }, [hasLocalDirtyChanges, persistProject])

  flushPendingSaveRef.current = flushPendingSave

  const mutateProject = useCallback((mutator: (next: Project) => void, undoKey?: string) => {
    const current = projectRef.current
    if (!current) return
    const next = clone(current)
    mutator(next)
    const frozenViolation = frozenTrackLockViolation(current, next)
    if (frozenViolation) {
      setError(tr('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: frozenViolation.name }))
      return
    }
    next.updated_at = Date.now() / 1000
    const now = performance.now()
    const key = undoKey || mutator.toString()
    if (key !== lastUndoableEditRef.current.key || now - lastUndoableEditRef.current.time > 900) {
      setPastMutations(items => [...items.slice(-80), clone(current)])
      setFutureMutations([])
    }
    lastUndoableEditRef.current = { key, time: now }
    localDirtySeqRef.current += 1
    setProjectRef(next)
    syncSubwindowDirty()
    persistProject(next)
  }, [setProjectRef, persistProject, syncSubwindowDirty])

  const undoMutation = useCallback(() => {
    if (crossWindowConflictRef.current) return
    const current = projectRef.current
    if (!current || !pastMutations.length) return
    const previous = pastMutations[pastMutations.length - 1]
    setPastMutations(items => items.slice(0, -1))
    setFutureMutations(items => [...items, clone(current)])
    const versioned = clone(previous)
    versioned.updated_at = Date.now() / 1000
    lastUndoableEditRef.current = { key: '', time: 0 }
    localDirtySeqRef.current += 1
    setProjectRef(versioned)
    syncSubwindowDirty()
    persistProject(versioned)
  }, [pastMutations, setProjectRef, persistProject, syncSubwindowDirty])

  const redoMutation = useCallback(() => {
    if (crossWindowConflictRef.current) return
    const current = projectRef.current
    if (!current || !futureMutations.length) return
    const nextMutation = futureMutations[futureMutations.length - 1]
    setFutureMutations(items => items.slice(0, -1))
    setPastMutations(items => [...items, clone(current)])
    const versioned = clone(nextMutation)
    versioned.updated_at = Date.now() / 1000
    lastUndoableEditRef.current = { key: '', time: 0 }
    localDirtySeqRef.current += 1
    setProjectRef(versioned)
    syncSubwindowDirty()
    persistProject(versioned)
  }, [futureMutations, setProjectRef, persistProject, syncSubwindowDirty])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return
      if (matchesShortcut(event, 'edit.redo')) {
        event.preventDefault()
        if (crossWindowConflictRef.current) return
        redoMutation()
      } else if (matchesShortcut(event, 'edit.undo')) {
        event.preventDefault()
        if (crossWindowConflictRef.current) return
        undoMutation()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [undoMutation, redoMutation])

  const selectTrack = useCallback((trackId: string) => {
    setSelectedTrackId(trackId)
    if (projectRef.current) {
      syncChannelRef.current?.post({
        type: 'selection',
        projectId: projectRef.current.id,
        selectedTrackId: trackId,
      })
    }
  }, [])

  const patchTrack = useCallback((trackId: string, patch: Partial<Track>) => {
    mutateProject(next => {
      const target = next.tracks.find(item => item.id === trackId)
      if (target) Object.assign(target, patch)
    }, effectsUndoKey(patch.effects, `track-${trackId}-effects`) || `track-${trackId}-${Object.keys(patch).sort().join('-')}`)
  }, [mutateProject])

  const patchBus = useCallback((busId: string, patch: Partial<BusTrack>) => {
    mutateProject(next => {
      const target = (next.buses || []).find(item => item.id === busId)
      if (!target) return
      const sanitized: Partial<BusTrack> = { ...patch }
      if (sanitized.volume !== undefined) sanitized.volume = Math.max(0, Math.min(2, sanitized.volume))
      if (sanitized.pan !== undefined) sanitized.pan = Math.max(-1, Math.min(1, sanitized.pan))
      if (sanitized.sends) sanitized.sends = sanitized.sends.map(send => ({ ...send, level: Math.max(0, Math.min(2, Number(send.level) || 0)) }))
      Object.assign(target, sanitized)
    }, effectsUndoKey(patch.effects, `bus-${busId}-effects`) || `bus-${busId}-${Object.keys(patch).sort().join('-')}`)
  }, [mutateProject])

  const addBus = useCallback(() => {
    const busId = `bus_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
    mutateProject(next => {
      const palette = ['#3aa98f', '#4f83e3', '#c7863d', '#b75fd6', '#d65767', '#79a93d']
      const buses = next.buses || []
      next.buses = [...buses, {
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
      }]
    }, `bus-add-${busId}`)
  }, [mutateProject])

  const deleteBus = useCallback((busId: string) => {
    mutateProject(next => {
      next.buses = (next.buses || []).filter(bus => bus.id !== busId)
      for (const owner of [...next.tracks, ...(next.buses || [])]) {
        if ((owner.output_target || 'master') === busId) owner.output_target = 'master'
        owner.sends = (owner.sends || []).filter(send => send.target_bus_id !== busId)
      }
    }, `bus-delete-${busId}`)
  }, [mutateProject])

  const getSyncedTrackLevel = useCallback((trackId: string) => {
    const synced = syncedMixerLevelsRef.current
    if (!synced || synced.projectId !== projectRef.current?.id || performance.now() - synced.at > 2500) return 0
    return Math.max(0, Math.min(1, Number(synced.levels[trackId] || 0)))
  }, [])

  const getSyncedMasterLevel = useCallback(() => {
    const synced = syncedMixerLevelsRef.current
    if (!synced || synced.projectId !== projectRef.current?.id || performance.now() - synced.at > 2500) return 0
    return Math.max(0, Math.min(1, Number(synced.master) || 0))
  }, [])

  const getSyncedLoudness = useCallback(() => {
    const synced = syncedLoudnessRef.current
    if (!synced || synced.projectId !== projectRef.current?.id) return emptySyncedLoudnessReading()
    if (transportRef.current.playing && performance.now() - synced.at > 2500) return emptySyncedLoudnessReading()
    return synced.reading
  }, [])

  const requestLoudnessReset = useCallback(() => {
    const projectId = projectRef.current?.id
    if (!projectId) return
    loudnessResetPendingRef.current = true
    syncedLoudnessRef.current = { projectId, reading: emptySyncedLoudnessReading(), at: performance.now() }
    window.dispatchEvent(new Event('bdf-loudness-reset'))
    syncChannelRef.current?.post({ type: 'loudness_reset', projectId })
  }, [])

  const patchMasterVolume = useCallback((volume: number) => {
    const clamped = Math.max(0, Math.min(2, volume))
    mutateProject(next => {
      next.metadata = { ...(next.metadata || {}), master_volume: Math.round(clamped * 10000) / 10000 }
    })
  }, [mutateProject])

  const patchChordTrack = useCallback((patch: { mute?: boolean; volume?: number }) => {
    mutateProject(next => {
      const state = chordTrack(next)
      if (patch.mute !== undefined) state.mute = patch.mute
      if (patch.volume !== undefined) state.volume = Math.max(0, Math.min(2, patch.volume))
    })
  }, [mutateProject])

  const patchVideoTrack = useCallback((patch: { mute?: boolean; solo?: boolean; volume?: number }) => {
    mutateProject(next => {
      const state = videoTrack(next)
      if (patch.mute !== undefined) state.mute = patch.mute
      if (patch.solo !== undefined) {
        state.solo = patch.solo
        if (patch.solo) for (const track of next.tracks) track.solo = false
      }
      if (patch.volume !== undefined) state.volume = Math.max(0, Math.min(2, patch.volume))
    })
  }, [mutateProject])

  const patchMasterEffects = useCallback((effects: EffectInstance[]) => {
    mutateProject(next => {
      next.master_effects = effects
    })
  }, [mutateProject])

  const patchRoomSize = useCallback((roomSize: 'studio_8' | 'choir_16' | 'church_30') => {
    mutateProject(next => {
      next.room_size = roomSize
    })
  }, [mutateProject])

  const soloTrackAce = useCallback((trackId: string, additive = false) => {
    mutateProject(next => {
      const target = next.tracks.find(track => track.id === trackId)
      if (!target) return
      if (additive) {
        target.solo = !target.solo
        return
      }
      const exclusivelySoloed =
        target.solo && !next.video_track?.solo && next.tracks.every(track => track.id === trackId || !track.solo)
      for (const track of next.tracks) track.solo = track.id === trackId && !exclusivelySoloed
      if (!additive && !exclusivelySoloed && next.video_track) next.video_track.solo = false
    })
  }, [mutateProject])

  const handleStartInstall = useCallback(async ({ profile, useChinaMirror }: { profile: 'vocal' | 'full' | 'directml'; useChinaMirror: boolean }) => {
    const seq = ++installPollSeqRef.current
    try {
      const next = await api.startSystemInstall({ profile, use_china_mirror: useChinaMirror, install_deps: true })
      if (installPollSeqRef.current === seq) setInstallState(next)
    } catch (err: any) {
      setError(err?.message || String(err))
      throw err
    }
  }, [])

  const handleCancelInstall = useCallback(async () => {
    const seq = ++installPollSeqRef.current
    try {
      const next = await api.cancelSystemInstall()
      if (installPollSeqRef.current === seq) setInstallState(next)
    } catch (err: any) {
      setError(err?.message || String(err))
      throw err
    }
  }, [])

  const finishSubWindowClose = useCallback(async (action: 'close' | 'exit' | 'cancel') => {
    setClosePrompt(current => ({ ...current, busy: true, error: '' }))
    const result = await resolveDesktopClose(action)
    if (!result?.ok) {
      setClosePrompt({ open: true, busy: false, error: result?.error || tr('Unable to complete the close action') })
      return false
    }
    if (action === 'cancel') setClosePrompt({ open: false, busy: false, error: '' })
    else setClosePrompt(current => ({ ...current, busy: false }))
    return true
  }, [])

  const cancelSubWindowClose = useCallback(() => {
    void finishSubWindowClose('cancel')
  }, [finishSubWindowClose])

  const closeSubWindowWithoutSaving = useCallback(() => {
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    saveVersionRef.current += 1
    void finishSubWindowClose('exit')
  }, [finishSubWindowClose])

  const saveAndCloseSubWindow = useCallback(async () => {
    if (crossWindowConflictRef.current) {
      setClosePrompt({
        open: true,
        busy: false,
        error: t('This window has conflicting edits from another window. Resolve the conflict first, or close without saving.'),
      })
      return
    }
    setClosePrompt(existing => ({ ...existing, busy: true, error: '' }))
    const flushed = await flushPendingSave()
    if (!flushed || subwindowHasUnsavedChanges()) {
      setClosePrompt({
        open: true,
        busy: false,
        error: saveErrorRef.current || tr('Save failed; close was cancelled'),
      })
      return
    }
    await setDesktopDirtyState(false)
    await finishSubWindowClose('close')
  }, [finishSubWindowClose, flushPendingSave, subwindowHasUnsavedChanges, t])

  useEffect(() => {
    if (!isTauriDesktop()) return
    const target = window as any
    target.__bdfStudioCloseRequested = () => {
      if (!subwindowHasUnsavedChanges()) {
        void finishSubWindowClose('close')
        return true
      }
      void ackDesktopClosePrompt()
      setClosePrompt({ open: true, busy: false, error: '' })
      return true
    }
    return () => {
      if (target.__bdfStudioCloseRequested) delete target.__bdfStudioCloseRequested
    }
  }, [finishSubWindowClose, subwindowHasUnsavedChanges])

  useEffect(() => {
    if (isTauriDesktop()) return
    const warnUnsavedBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!subwindowHasUnsavedChanges()) return
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warnUnsavedBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', warnUnsavedBeforeUnload)
    }
  }, [subwindowHasUnsavedChanges])

  const closeCurrentWindow = useCallback(() => {
    if (isTauriDesktop()) {
      void closeCurrentDesktopWindow()
      return
    }
    void closeSubWindow(props.kind)
  }, [props.kind])

  function jobTiming(job: RenderJob) {
    const end = job.finished_at || clockNow / 1000
    const seconds = Math.max(0, end - job.created_at)
    const formatted = seconds < 10 ? seconds.toFixed(1) : Math.round(seconds).toString()
    if (job.status === 'queued') return t('Queued ({seconds}s waiting)', { seconds: formatted })
    if (job.status === 'running') return t('{seconds}s elapsed', { seconds: formatted })
    return t('{seconds}s total', { seconds: formatted })
  }

  return (
    <div className={`bdf-subwindow-shell bdf-subwindow-${props.kind} ${framelessDesktopChrome ? 'is-frameless-desktop' : ''}`.trim()}>
      {framelessDesktopChrome && (
        <div className="bdf-desktop-subwindow-chrome">
          <DesktopWindowBrand title={t(WINDOW_TITLE_KEYS[props.kind])} compact />
          <DesktopWindowControls />
        </div>
      )}
      {(crossWindowConflict || error) && (
        <div className="subwindow-banner-stack">
          {crossWindowConflict && (
            <div className="error-banner global" role="alert">
              <span>{crossWindowConflict.message}</span>
              <button
                type="button"
                className="mini-btn"
                style={{ marginLeft: 8 }}
                onClick={() => {
                  const incoming = clone(crossWindowConflict.remote)
                  if (saveTimerRef.current) {
                    window.clearTimeout(saveTimerRef.current)
                    saveTimerRef.current = null
                  }
                  saveVersionRef.current += 1
                  markCleanServerSnapshot(incoming)
                  setProjectRef(incoming)
                }}
              >
                {t('Load newer version')}
              </button>
              <button
                type="button"
                className="mini-btn"
                style={{ marginLeft: 6 }}
                onClick={() => {
                  const remoteSnapshot = crossWindowConflict.remote
                  const current = projectRef.current
                  const base = serverBaseProjectRef.current
                  recordServerSnapshot(remoteSnapshot)
                  setPastMutations([])
                  setFutureMutations([])
                  updateCrossWindowConflict(null)
                  if (current) {
                    const nextProject = base && base.id === current.id
                      ? mergeCrossWindowProjects(base, current, remoteSnapshot).merged
                      : clone(current)
                    nextProject.updated_at = Math.max(
                      Number(current.updated_at || 0),
                      Number(remoteSnapshot.updated_at || 0),
                      Date.now() / 1000,
                    )
                    setProjectRef(nextProject)
                    localDirtySeqRef.current += 1
                    persistProject(nextProject)
                  }
                }}
              >
                {t('Keep my edits & save')}
              </button>
            </div>
          )}

          {error && (
            <div className="error-banner global" onClick={() => { if (!hasActiveTextSelection()) setError('') }}>
              {formatRuntimeMessage(error, locale)}
            </div>
          )}
        </div>
      )}

      {props.kind === 'setup' && (
        <div className="bdf-subwindow-scroll">
          {!framelessDesktopChrome && (
            <div className="bdf-subwindow-topbar">
              <strong>{t(WINDOW_TITLE_KEYS.setup)}</strong>
              <button type="button" className="studio-drawer-close" aria-label={t('Close')} onClick={closeCurrentWindow}>
                <X size={14} aria-hidden="true" />
              </button>
            </div>
          )}
          <SystemDiagnosticsPanel
            installState={installState}
            onStartInstall={handleStartInstall}
            onCancelInstall={handleCancelInstall}
            uiZoom={uiZoom}
            onUiZoomChange={applyUiZoom}
          />
        </div>
      )}

      {props.kind === 'jobs' && (
        <div className="bdf-subwindow-scroll">
          {!framelessDesktopChrome && (
            <div className="bdf-subwindow-topbar">
              <strong>{t(WINDOW_TITLE_KEYS.jobs)}</strong>
              <button type="button" className="studio-drawer-close" aria-label={t('Close')} onClick={closeCurrentWindow}>
                <X size={14} aria-hidden="true" />
              </button>
            </div>
          )}
          <section id="inspector-jobs" className="side-section jobs-section">
            <div className="panel-title">{t('Render jobs')}</div>
            {projectJobs.length === 0 && <div className="empty-state">{t('No renders yet')}</div>}
            {projectJobs.map(job => {
              const queuedOrder = job.status === 'queued'
                ? projectJobs.filter(item => item.status === 'queued').sort((a, b) => a.created_at - b.created_at).findIndex(item => item.id === job.id) + 1
                : 0
              const pct = job.status === 'running'
                ? Math.min(99, Math.round(job.progress * 100))
                : Math.round(job.progress * 100)
              const canceling = cancelingJobIds.includes(job.id)
              return (
              <div key={job.id} className={`job-card ${job.status}`}>
                <div className="job-row">
                  <strong>{t(job.mode)}{job.fixture ? ` [${t('CI FIXTURE')}]` : ''}{queuedOrder > 0 ? ` #${queuedOrder}` : ''}</strong>
                  <span>{tStatus(job.status, locale)}{job.status === 'failed' ? '' : ` ${pct}%`}</span>
                </div>
                <div className="progress"><div style={{ width: `${pct}%` }} /></div>
                <div className="job-message">{formatRuntimeMessage(job.error || job.message, locale)}</div>
                <div className="job-timing">{jobTiming(job)}</div>
                <div className="job-actions-row">
                  {(() => {
                    const jobActions: Array<{ key: string; className: string; disabled?: boolean; label: string; onClick: () => void }> = []
                    if (job.status === 'queued' || job.status === 'running') {
                      jobActions.push({
                        key: 'cancel',
                        className: 'job-cancel danger',
                        disabled: canceling,
                        label: canceling ? t('Canceling…') : (job.status === 'queued' ? t('Cancel queued job') : t('Cancel running job')),
                        onClick: () => {
                          if (canceling || cancelingJobIdsRef.current.has(job.id)) return
                          cancelingJobIdsRef.current.add(job.id)
                          setCancelingJobIds(curr => (curr.includes(job.id) ? curr : [...curr, job.id]))
                          jobsPollSeqRef.current += 1
                          void api.cancelJob(job.id).then(updated => {
                            jobsPollSeqRef.current += 1
                            setJobs(curr => [updated, ...curr.filter(j => j.id !== updated.id)])
                          }).catch((err: any) => setError(err?.message || String(err)))
                            .finally(() => {
                              cancelingJobIdsRef.current.delete(job.id)
                              setCancelingJobIds(curr => curr.filter(id => id !== job.id))
                            })
                        },
                      })
                    }
                    if (job.error) {
                      jobActions.push({
                        key: 'copy-error',
                        className: 'mini-btn',
                        label: copiedJobErrorId === job.id ? t('Copied') : t('Copy error'),
                        onClick: () => {
                          void copyTextToClipboard(formatRuntimeMessage(job.error || '', locale)).then(ok => {
                            if (!ok) return
                            setCopiedJobErrorId(job.id)
                            window.setTimeout(() => setCopiedJobErrorId(curr => (curr === job.id ? '' : curr)), 1600)
                          })
                        },
                      })
                    }
                    if (isDesktopWebView() && job.output_path) {
                      jobActions.push({
                        key: 'reveal',
                        className: 'mini-btn job-reveal-button',
                        label: t('Reveal file'),
                        onClick: () => { void revealDesktopPath(job.output_path!) },
                      })
                    }
                    return jobActions.map(action => (
                      <button
                        key={action.key}
                        type="button"
                        className={`bdf-btn ${action.className}`}
                        disabled={action.disabled}
                        onClick={action.onClick}
                      >
                        {action.label}
                      </button>
                    ))
                  })()}
                </div>
                {job.output_path && renderFileUrl(job.output_path) && <DawAudioPlayer src={renderFileUrl(job.output_path)!} ariaLabel={t('Render output preview')} />}
              </div>
              )
            })}
          </section>
          {(() => {
            const diagnosticPath = projectJobs.find(job => job.diagnostic_path)?.diagnostic_path
            const diagnosticUrl = diagnosticPath ? renderFileUrl(diagnosticPath) : null
            if (!diagnosticUrl) return null
            return (
              <section className="side-section">
                <div className="panel-title">{t('Acoustic X-ray')}</div>
                <img
                  className="diagnostic-image"
                  src={diagnosticUrl}
                  alt={t('diagnostic')}
                />
              </section>
            )
          })()}
        </div>
      )}

      {props.kind === 'mixer' && project && (
        <div className="bdf-subwindow-mixer-wrap">
          <MixerPanel
            isSubWindow
            project={project}
            playing={transport.playing}
            selectedTrackId={selectedTrackId}
            onSelect={selectTrack}
            onPatchTrack={patchTrack}
            onPatchBus={patchBus}
            onAddBus={addBus}
            onDeleteBus={deleteBus}
            onUndo={undoMutation}
            onRedo={redoMutation}
            canUndo={!crossWindowConflict && pastMutations.length > 0}
            canRedo={!crossWindowConflict && futureMutations.length > 0}
            onMasterVolume={patchMasterVolume}
            onChordTrackPatch={patchChordTrack}
            onVideoTrackPatch={patchVideoTrack}
            onMasterEffects={patchMasterEffects}
            onRoomSizeChange={patchRoomSize}
            onSoloTrack={soloTrackAce}
            getTrackLevel={getSyncedTrackLevel}
            getMasterLevel={getSyncedMasterLevel}
            getLoudness={getSyncedLoudness}
            onResetLoudness={requestLoudnessReset}
          />
        </div>
      )}

      {props.kind === 'video' && project && (
        project.video_track?.clip ? (
          <VideoMonitor
            isSubWindow
            showComposer={false}
            project={project}
            playing={transport.playing}
            playheadTicks={transport.playheadTicks}
            loopRange={transport.loopRange}
            jobs={jobs}
            onJobCreated={job => setJobs(curr => [job, ...curr.filter(item => item.id !== job.id)])}
            onFlushSave={flushPendingSave}
            updateProject={mutator => mutateProject(mutator, 'video-picture-transform')}
            onClose={closeCurrentWindow}
            hideCloseButton={framelessDesktopChrome}
          />
        ) : (
          <div className="bdf-subwindow-empty">
            {!framelessDesktopChrome && (
              <div className="bdf-subwindow-topbar">
                <strong>{t(WINDOW_TITLE_KEYS.video)}</strong>
                <button type="button" className="studio-drawer-close" aria-label={t('Close')} onClick={closeCurrentWindow}>
                  <X size={14} aria-hidden="true" />
                </button>
              </div>
            )}
            <div className="empty-state">
              {t('No video clip in project yet — add a video file in the main window to preview it here.')}
            </div>
          </div>
        )
      )}

      {(props.kind === 'mixer' || props.kind === 'video') && !project && (
        <div className="bdf-subwindow-empty">
          <div className="empty-state">{t('Loading BDF Studio…')}</div>
        </div>
      )}

      <DawModal
        open={closePrompt.open}
        title={t('Unsaved changes')}
        width={440}
        className="desktop-close-modal subwindow-close-modal"
        onClose={cancelSubWindowClose}
        footer={(
          <>
            <button
              type="button"
              className="bdf-btn primary"
              disabled={closePrompt.busy || Boolean(crossWindowConflict)}
              onClick={() => void saveAndCloseSubWindow()}
            >
              {closePrompt.busy ? t('Working…') : t('Save and close')}
            </button>
            <button
              type="button"
              className="bdf-btn danger"
              disabled={closePrompt.busy}
              onClick={closeSubWindowWithoutSaving}
            >
              {t('Close without saving')}
            </button>
            <button
              type="button"
              className="bdf-btn"
              disabled={closePrompt.busy}
              onClick={cancelSubWindowClose}
            >
              {t('Cancel')}
            </button>
          </>
        )}
      >
        <p>
          {crossWindowConflict
            ? t('This window has conflicting edits from another window. Resolve the conflict first, or close without saving.')
            : t('This window has unsaved changes. Save before closing?')}
        </p>
        {closePrompt.error && <p className="inline-error" role="alert">{closePrompt.error}</p>}
      </DawModal>
    </div>
  )
}
