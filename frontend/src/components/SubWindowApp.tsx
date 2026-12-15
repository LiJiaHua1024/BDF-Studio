import { useCallback, useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { api, renderFileUrl } from '../api'
import { chordTrack } from '../chords'
import {
  closeSubWindow,
  createStudioSyncChannel,
  isFramelessDesktopChrome,
  isDesktopWebView,
  parseSubWindowParams,
  shouldSuppressDesktopShortcut,
  type StudioSyncChannel,
} from '../desktopBridge'
import { tStatus, useI18n } from '../i18n'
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

function effectsUndoKey(effects: EffectInstance[] | undefined, prefix: string): string | undefined {
  return Array.isArray(effects) ? `${prefix}:${effects.map(effect => `${effect.id}:${effect.type}`).join('|')}` : undefined
}

function emptySyncedLoudnessReading(): LoudnessReading {
  return { available: false, exact48k: false, sampleRate: 0, momentary: -120, shortTerm: -120, integrated: -120, truePeakDb: -120, maxMomentary: -120, maxShortTerm: -120, history: [] }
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

  const projectRef = useRef<Project | null>(null)
  const projectLoadGenerationRef = useRef(0)
  const saveTimerRef = useRef<number | null>(null)
  const saveChainRef = useRef<Promise<void>>(Promise.resolve())
  const syncChannelRef = useRef<StudioSyncChannel | null>(null)
  const syncedMixerLevelsRef = useRef<{ projectId: string; levels: Record<string, number>; master: number; at: number } | null>(null)
  const syncedLoudnessRef = useRef<{ projectId: string; reading: LoudnessReading; at: number } | null>(null)
  const loudnessResetPendingRef = useRef(false)
  const lastUndoableEditRef = useRef<{ key: string; time: number }>({ key: '', time: 0 })

  const setProjectRef = useCallback((next: Project | null) => {
    projectRef.current = next
    setProject(next)
  }, [])

  useEffect(() => {
    document.title = t(WINDOW_TITLE_KEYS[props.kind])
  }, [props.kind, t])

  useEffect(() => {
    if (!isDesktopWebView()) return
    const onContextMenu = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null
      if (target?.closest('input, textarea, [contenteditable="true"]')) return
      event.preventDefault()
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (shouldSuppressDesktopShortcut(event)) event.preventDefault()
    }
    window.addEventListener('contextmenu', onContextMenu)
    window.addEventListener('keydown', onKeyDown, true)
    return () => {
      window.removeEventListener('contextmenu', onContextMenu)
      window.removeEventListener('keydown', onKeyDown, true)
    }
  }, [])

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

  const loadProjectById = useCallback(async (preferredId?: string | null) => {
    const generation = ++projectLoadGenerationRef.current
    const isCurrentLoad = () => generation === projectLoadGenerationRef.current
    const list = await api.listProjects()
    if (!isCurrentLoad()) return
    const remembered = window.localStorage.getItem('openace_current_project_id')
    const rememberedValid = remembered && list.some(item => item.id === remembered) ? remembered : null
    const preferredValid = preferredId && list.some(item => item.id === preferredId) ? preferredId : null
    const desktopRestoration = parseSubWindowParams(window.location.search).isDesktop
    const targetId =
      (desktopRestoration ? rememberedValid || preferredValid : preferredValid || rememberedValid) ||
      list[0]?.id
    if (targetId) {
      const loaded = await api.getProject(targetId)
      if (!isCurrentLoad()) return
      setProjectRef(loaded)
      reportDesktopProject(loaded.id)
      syncChannelRef.current?.post({ type: 'sync_request', projectId: loaded.id })
      setSelectedTrackId(current =>
        current && loaded.tracks.some(track => track.id === current) ? current : loaded.tracks[0]?.id,
      )
      setPastMutations([])
      setFutureMutations([])
      lastUndoableEditRef.current = { key: '', time: 0 }
      return
    }
    const created = await api.createProject('Untitled BDF Studio Project')
    if (!isCurrentLoad()) return
    setProjectRef(created)
    reportDesktopProject(created.id)
    syncChannelRef.current?.post({ type: 'sync_request', projectId: created.id })
    setSelectedTrackId(created.tracks[0]?.id)
    setPastMutations([])
    setFutureMutations([])
    lastUndoableEditRef.current = { key: '', time: 0 }
  }, [reportDesktopProject, setProjectRef])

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
        if (projectRef.current?.id !== message.projectId) {
          void loadProjectById(message.projectId)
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
        }
        return
      }
      if (message.type === 'mixer_levels') {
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

  useEffect(() => {
    const source = new EventSource('/api/events')
    source.addEventListener('project_updated', event => {
      try {
        const data = JSON.parse((event as MessageEvent).data)
        const incoming = data.payload?.project as Project | undefined
        const current = projectRef.current
        if (incoming && (!current || (incoming.id === current.id && incoming.updated_at > current.updated_at))) {
          setProjectRef(incoming)
        } else if (!incoming && data.payload?.project_id && current?.id === data.payload.project_id) {
          void api.getProject(current.id).then(setProjectRef).catch(() => {})
        }
      } catch {}
    })
    source.addEventListener('render_job', event => {
      try {
        const data = JSON.parse((event as MessageEvent).data)
        const job = data.payload as RenderJob
        setJobs(current => [job, ...current.filter(item => item.id !== job.id)])
      } catch {}
    })
    source.addEventListener('system_install', event => {
      try {
        const data = JSON.parse((event as MessageEvent).data)
        if (data.payload) setInstallState(data.payload as BootstrapInstallState)
      } catch {}
    })
    return () => source.close()
  }, [setProjectRef])

  useEffect(() => {
    if (props.kind !== 'jobs') return
    const timer = window.setInterval(() => {
      api.jobs().then(setJobs).catch(() => {})
    }, 1800)
    return () => window.clearInterval(timer)
  }, [props.kind])

  useEffect(() => {
    if (installState?.status !== 'running') return
    const timer = window.setInterval(() => {
      api.systemInstallStatus().then(setInstallState).catch(() => {})
    }, 1200)
    return () => window.clearInterval(timer)
  }, [installState?.status])

  const projectJobs = project ? jobs.filter(job => job.project_id === project.id).slice(0, 12) : []
  const hasActiveJobs = projectJobs.some(job => job.status === 'queued' || job.status === 'running')

  useEffect(() => {
    if (!hasActiveJobs) return
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hasActiveJobs])

  const persistProject = useCallback((next: Project) => {
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      const latest = projectRef.current
      if (!latest || latest.id !== next.id) return
      const runSave = saveChainRef.current.catch(() => {}).then(() => api.saveProject(latest))
      saveChainRef.current = runSave.then(saved => {
        if (projectRef.current && projectRef.current.id === saved.id && projectRef.current.updated_at <= saved.updated_at) {
          setProjectRef(saved)
        }
      }, err => {
        setError(err?.message || String(err))
      })
    }, 90)
  }, [setProjectRef])

  const mutateProject = useCallback((mutator: (next: Project) => void, undoKey?: string) => {
    const current = projectRef.current
    if (!current) return
    const next = clone(current)
    mutator(next)
    next.updated_at = Date.now() / 1000
    const now = performance.now()
    const key = undoKey || mutator.toString()
    if (key !== lastUndoableEditRef.current.key || now - lastUndoableEditRef.current.time > 900) {
      setPastMutations(items => [...items.slice(-80), clone(current)])
      setFutureMutations([])
    }
    lastUndoableEditRef.current = { key, time: now }
    setProjectRef(next)
    persistProject(next)
  }, [setProjectRef, persistProject])

  const undoMutation = useCallback(() => {
    const current = projectRef.current
    if (!current || !pastMutations.length) return
    const previous = pastMutations[pastMutations.length - 1]
    setPastMutations(items => items.slice(0, -1))
    setFutureMutations(items => [...items, clone(current)])
    const versioned = clone(previous)
    versioned.updated_at = Date.now() / 1000
    lastUndoableEditRef.current = { key: '', time: 0 }
    setProjectRef(versioned)
    persistProject(versioned)
  }, [pastMutations, setProjectRef, persistProject])

  const redoMutation = useCallback(() => {
    const current = projectRef.current
    if (!current || !futureMutations.length) return
    const nextMutation = futureMutations[futureMutations.length - 1]
    setFutureMutations(items => items.slice(0, -1))
    setPastMutations(items => [...items, clone(current)])
    const versioned = clone(nextMutation)
    versioned.updated_at = Date.now() / 1000
    lastUndoableEditRef.current = { key: '', time: 0 }
    setProjectRef(versioned)
    persistProject(versioned)
  }, [futureMutations, setProjectRef, persistProject])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return
      const target = event.target as HTMLElement | null
      if (target?.closest('input, textarea, select, [contenteditable="true"]')) return
      if (matchesShortcut(event, 'edit.redo')) {
        event.preventDefault()
        redoMutation()
      } else if (matchesShortcut(event, 'edit.undo')) {
        event.preventDefault()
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
    if (!synced || synced.projectId !== projectRef.current?.id || performance.now() - synced.at > 2500) return emptySyncedLoudnessReading()
    return synced.reading
  }, [])

  const requestLoudnessReset = useCallback(() => {
    const projectId = projectRef.current?.id
    if (!projectId) return
    loudnessResetPendingRef.current = true
    syncedLoudnessRef.current = { projectId, reading: emptySyncedLoudnessReading(), at: performance.now() }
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

  const handleStartInstall = useCallback(async ({ profile, useChinaMirror }: { profile: 'vocal' | 'full'; useChinaMirror: boolean }) => {
    const next = await api.startSystemInstall({ profile, use_china_mirror: useChinaMirror, install_deps: true })
    setInstallState(next)
  }, [])

  const handleCancelInstall = useCallback(async () => {
    const next = await api.cancelSystemInstall()
    setInstallState(next)
  }, [])

  const closeCurrentWindow = useCallback(() => {
    void closeSubWindow(props.kind)
  }, [props.kind])

  function jobTiming(job: RenderJob) {
    const end = job.finished_at || clockNow / 1000
    const seconds = Math.max(0, end - job.created_at)
    const formatted = seconds < 10 ? seconds.toFixed(1) : Math.round(seconds).toString()
    if (job.status === 'queued') return t('{seconds}s elapsed', { seconds: formatted })
    if (job.status === 'running') return t('{seconds}s elapsed', { seconds: formatted })
    return t('{seconds}s total', { seconds: formatted })
  }

  return (
    <div className={`oa-subwindow-shell oa-subwindow-${props.kind} ${framelessDesktopChrome ? 'is-frameless-desktop' : ''}`.trim()}>
      {framelessDesktopChrome && (
        <div className="oa-desktop-subwindow-chrome">
          <DesktopWindowBrand title={t(WINDOW_TITLE_KEYS[props.kind])} compact />
          <DesktopWindowControls />
        </div>
      )}
      {error && (
        <div className="error-banner global" onClick={() => setError('')}>
          {error}
        </div>
      )}

      {props.kind === 'setup' && (
        <div className="oa-subwindow-scroll">
          {!framelessDesktopChrome && (
            <div className="oa-subwindow-topbar">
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
          />
        </div>
      )}

      {props.kind === 'jobs' && (
        <div className="oa-subwindow-scroll">
          {!framelessDesktopChrome && (
            <div className="oa-subwindow-topbar">
              <strong>{t(WINDOW_TITLE_KEYS.jobs)}</strong>
              <button type="button" className="studio-drawer-close" aria-label={t('Close')} onClick={closeCurrentWindow}>
                <X size={14} aria-hidden="true" />
              </button>
            </div>
          )}
          <section id="inspector-jobs" className="side-section jobs-section">
            <div className="panel-title">{t('Render jobs')}</div>
            {projectJobs.length === 0 && <div className="empty-state">{t('No renders yet')}</div>}
            {projectJobs.map(job => (
              <div key={job.id} className={`job-card ${job.status}`}>
                <div className="job-row">
                  <strong>{t(job.mode)}{job.fixture ? ` · ${t('CI FIXTURE')}` : ''}</strong>
                  <span>{tStatus(job.status, locale)} · {Math.round(job.progress * 100)}%</span>
                </div>
                <div className="progress"><div style={{ width: `${Math.round(job.progress * 100)}%` }} /></div>
                <div className="job-message">{job.error || job.message}</div>
                <div className="job-timing">{jobTiming(job)}</div>
                {(job.status === 'queued' || job.status === 'running') && (
                  <button
                    type="button"
                    className="job-cancel danger"
                    onClick={() => void api.cancelJob(job.id).then(updated => setJobs(curr => [updated, ...curr.filter(j => j.id !== updated.id)])).catch(() => {})}
                  >
                    {job.status === 'queued' ? t('Cancel queued job') : t('Cancel running job')}
                  </button>
                )}
                {job.output_path && renderFileUrl(job.output_path) && <audio controls src={renderFileUrl(job.output_path)!} />}
              </div>
            ))}
          </section>
          {projectJobs.find(job => job.diagnostic_path)?.diagnostic_path && (
            <section className="side-section">
              <div className="panel-title">{t('Acoustic X-ray')}</div>
              <img
                className="diagnostic-image"
                src={renderFileUrl(projectJobs.find(job => job.diagnostic_path)!.diagnostic_path)!}
                alt={t('diagnostic')}
              />
            </section>
          )}
        </div>
      )}

      {props.kind === 'mixer' && project && (
        <div className="oa-subwindow-mixer-wrap">
          <MixerPanel
            isSubWindow
            project={project}
            selectedTrackId={selectedTrackId}
            onSelect={selectTrack}
            onPatchTrack={patchTrack}
            onPatchBus={patchBus}
            onAddBus={addBus}
            onDeleteBus={deleteBus}
            onUndo={undoMutation}
            onRedo={redoMutation}
            canUndo={pastMutations.length > 0}
            canRedo={futureMutations.length > 0}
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
            project={project}
            playing={transport.playing}
            playheadTicks={transport.playheadTicks}
            loopRange={transport.loopRange}
            jobs={jobs}
            onJobCreated={job => setJobs(curr => [job, ...curr.filter(item => item.id !== job.id)])}
            updateProject={mutator => mutateProject(mutator, 'video-picture-transform')}
            onClose={closeCurrentWindow}
            hideCloseButton={framelessDesktopChrome}
          />
        ) : (
          <div className="oa-subwindow-empty">
            {!framelessDesktopChrome && (
              <div className="oa-subwindow-topbar">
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
        <div className="oa-subwindow-empty">
          <div className="empty-state">{t('Loading BDF Studio…')}</div>
        </div>
      )}
    </div>
  )
}
