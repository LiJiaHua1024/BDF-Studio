import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Clock, ExternalLink, Pause, Play, Plus, X } from 'lucide-react'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import type { Project, RenderJob } from '../types'
import { secondsBetweenTicks, secondsToTicks, tickDurationSeconds, ticksToSeconds } from '../tempo'
import { api, renderFileUrl } from '../api'
import { videoClipTiming, videoPictureTransform, videoTrack, videoVisualAlphaAt } from '../video'
import VideoPictureControls from './VideoPictureControls'
import { DawCheckbox, DawDisclosure, DawSelect } from './daw'
import { formatPlatformChord, isImeComposing } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'

interface VideoComposerMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  job_id?: string
  analysis?: Record<string, any>
}

interface VideoComposerSession {
  id: string
  title: string
  messages: VideoComposerMessage[]
}

export interface VideoComposerSectionProps {
  project: Project
  loopRange?: { start: number; end: number } | null
  jobs: RenderJob[]
  showFlashEntry?: boolean
  onJobCreated?(job: RenderJob): void
  onFlushSave?: () => Promise<boolean>
}

interface Props {
  project: Project
  playing: boolean
  playheadTicks: number
  loopRange?: { start: number; end: number } | null
  jobs: RenderJob[]
  showComposer?: boolean
  showFlashEntry?: boolean
  onPlayToggle?(continueFromPause?: boolean): void
  onSeek?(ticks: number): void
  onJobCreated?(job: RenderJob): void
  onFlushSave?: () => Promise<boolean>
  updateProject?(mutator: (project: Project) => void, transient?: boolean, skipSave?: boolean, undoKey?: string): void
  onClose(): void
  onPopOut?(): void
  isSubWindow?: boolean
  hideCloseButton?: boolean
}

function readStoredActiveSession(projectId: string): string {
  return safeStorageGet(`bdf_studio_video_composer_active_${projectId}`) || ''
}

function writeStoredActiveSession(projectId: string, sessionId: string) {
  safeStorageSet(`bdf_studio_video_composer_active_${projectId}`, sessionId)
}

function formatVideoTimecode(seconds: number): string {
  const safe = Math.max(0, Number.isFinite(seconds) ? seconds : 0)
  const mins = Math.floor(safe / 60)
  const secs = safe - mins * 60
  return `${String(mins).padStart(2, '0')}:${secs.toFixed(2).padStart(5, '0')}`
}

export function VideoComposerSection(props: VideoComposerSectionProps) {
  const { locale, t } = useI18n()
  const messagesRef = useRef<HTMLDivElement | null>(null)
  const activeProjectIdRef = useRef(props.project.id)
  activeProjectIdRef.current = props.project.id
  const prevProjectIdRef = useRef(props.project.id)
  const projectEpochRef = useRef(0)
  const [showHistory, setShowHistory] = useState(false)
  const [activeSessionId, setActiveSessionId] = useState(() => readStoredActiveSession(props.project.id))
  const [localSessions, setLocalSessions] = useState<Record<string, VideoComposerSession>>({})
  const [prompt, setPrompt] = useState('')
  const [useLoop, setUseLoop] = useState(false)
  const [backend, setBackend] = useState<'auto' | 'acestep' | 'flash'>('acestep')
  const [busy, setBusy] = useState(false)
  const [composerError, setComposerError] = useState('')
  const clip = props.project.video_track?.clip
  const isSameProjectRender = prevProjectIdRef.current === props.project.id

  const sessions = useMemo(() => {
    const serverSessions = Array.isArray(props.project.metadata?.video_composer_sessions) ? props.project.metadata.video_composer_sessions as VideoComposerSession[] : []
    const merged = new Map<string, VideoComposerSession>()
    for (const session of serverSessions) merged.set(session.id, session)
    if (isSameProjectRender) {
      for (const session of Object.values(localSessions)) {
        if (!merged.has(session.id) || (merged.get(session.id)?.messages?.length || 0) < (session.messages?.length || 0)) merged.set(session.id, session)
      }
    }
    return [...merged.values()]
  }, [props.project.metadata, localSessions, isSameProjectRender])
  const effectiveActiveSessionId = isSameProjectRender ? activeSessionId : readStoredActiveSession(props.project.id)
  const activeSession = sessions.find(session => session.id === effectiveActiveSessionId) || sessions[sessions.length - 1]

  useEffect(() => {
    if (prevProjectIdRef.current === props.project.id) return
    prevProjectIdRef.current = props.project.id
    projectEpochRef.current += 1
    setLocalSessions({})
    setActiveSessionId(readStoredActiveSession(props.project.id))
    setShowHistory(false)
    setPrompt('')
    setBusy(false)
    setComposerError('')
  }, [props.project.id])

  useEffect(() => {
    if (prevProjectIdRef.current !== props.project.id) return
    if (activeSession && activeSession.id !== activeSessionId) setActiveSessionId(activeSession.id)
  }, [activeSession, activeSessionId, props.project.id])

  useEffect(() => {
    if (prevProjectIdRef.current !== props.project.id) return
    if (activeSessionId) writeStoredActiveSession(props.project.id, activeSessionId)
  }, [activeSessionId, props.project.id])

  useEffect(() => {
    const element = messagesRef.current
    if (element) element.scrollTop = element.scrollHeight
  }, [activeSession?.id, activeSession?.messages?.length])

  async function createSession() {
    if (busy) return
    const projectId = props.project.id
    const epoch = projectEpochRef.current
    setBusy(true)
    setComposerError('')
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
        if (!ok) {
          setComposerError(t('Please save the project before generating.'))
          return
        }
      }
      const session = await api.createVideoComposerSession(projectId)
      if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
      setLocalSessions(current => ({ ...current, [session.id]: session }))
      setActiveSessionId(session.id)
    } catch (error: any) {
      if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
      setComposerError(formatRuntimeMessage(error?.message || String(error), locale))
    } finally {
      if (activeProjectIdRef.current === projectId && projectEpochRef.current === epoch) setBusy(false)
    }
  }

  async function generateMusic() {
    if (!prompt.trim() || busy) return
    const projectId = props.project.id
    const epoch = projectEpochRef.current
    const submittedPrompt = prompt.trim()
    setBusy(true)
    setComposerError('')
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
        if (!ok) {
          setComposerError(t('Please save the project before generating.'))
          return
        }
      }
      let sessionId = activeSession?.id || ''
      if (!sessionId) {
        const session = await api.createVideoComposerSession(projectId)
        if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
        setLocalSessions(current => ({ ...current, [session.id]: session }))
        sessionId = session.id
        setActiveSessionId(session.id)
      }
      const effectiveBackend = props.showFlashEntry ? backend : 'acestep'
      const result = await api.generateVideoComposerMusic(projectId, sessionId, submittedPrompt, useLoop && Boolean(props.loopRange), effectiveBackend)
      if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
      if (result.session) setLocalSessions(current => ({ ...current, [result.session.id]: result.session }))
      if (result.job) props.onJobCreated?.(result.job)
      setPrompt(current => (current.trim() === submittedPrompt ? '' : current))
    } catch (error: any) {
      if (activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch) return
      setComposerError(formatRuntimeMessage(error?.message || String(error), locale))
    } finally {
      if (activeProjectIdRef.current === projectId && projectEpochRef.current === epoch) setBusy(false)
    }
  }

  if (!clip) {
    return (
      <div className="video-composer-empty-clip">
        <span>{t('Import a video clip on the Video Track to score directly against picture cues.')}</span>
      </div>
    )
  }

  const fullSeconds = tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks)
  const loopSeconds = props.loopRange ? tickDurationSeconds(props.project, props.loopRange.start, props.loopRange.end - props.loopRange.start) : 0
  const rangeText = useLoop && props.loopRange
    ? `${t('Loop range')} ${loopSeconds.toFixed(2)}s`
    : `${t('Full video')} ${fullSeconds.toFixed(2)}s`
  const backendOptions = props.showFlashEntry
    ? [
        { value: 'auto', label: t('Auto (Flash / ACE-Step)') },
        { value: 'acestep', label: t('ACE-Step 1.5 (≤180s)') },
        { value: 'flash', label: t('ACE Music v1 Flash (≤600s)') },
      ]
    : [
        { value: 'acestep', label: t('ACE-Step 1.5 (≤180s)') },
      ]

  return (
    <div className="video-composer-body">
      <div className="video-composer-headbar">
        <strong className="video-composer-session-title">{activeSession?.title ? t(activeSession.title) : t('Scoring session')}</strong>
        <div className="video-composer-head-actions">
          <button type="button" className="video-composer-new" disabled={busy} title={t('Start a new scoring session')} onClick={() => void createSession()}>
            <Plus size={12} aria-hidden="true" />
            <span>{t('New')}</span>
          </button>
          <button type="button" className={showHistory ? 'video-composer-history-toggle active' : 'video-composer-history-toggle'} title={t('Reopen an earlier scoring session')} onClick={() => setShowHistory(current => !current)}>
            <Clock size={12} aria-hidden="true" />
            <span>{t('History')}</span>
          </button>
        </div>
      </div>
      {showHistory && (
        <DawSelect
          compact
          className="video-composer-history-wrap"
          selectClassName="video-composer-history"
          ariaLabel={t('Video Composer session history')}
          title={t('Video Composer session history')}
          value={activeSession?.id || ''}
          onChange={setActiveSessionId}
          options={
            sessions.length === 0
              ? [{ value: '', label: t('No sessions yet') }]
              : sessions.map(session => ({
                  value: session.id,
                  label: `${session.title} (${session.messages?.length || 0})`,
                }))
          }
        />
      )}
      <div className="video-composer-controls-row">
        {props.showFlashEntry && (
          <DawSelect
            compact
            ariaLabel={t('Video composer backend')}
            title={t('Video composer backend')}
            value={backend}
            onChange={next => setBackend((next === 'acestep' || next === 'flash') ? next : 'auto')}
            options={backendOptions}
          />
        )}
        <span className="video-composer-range-text mono">{rangeText}</span>
        <DawCheckbox
          title={t('Uses the active loop or timeline range as the scoring region')}
          inputClassName="video-composer-loop-toggle"
          checked={useLoop && Boolean(props.loopRange)}
          disabled={!props.loopRange}
          onChange={setUseLoop}
          label={t('use loop range')}
        />
      </div>
      {(activeSession?.messages || []).length > 0 && (
        <div className="video-composer-messages" ref={messagesRef}>
          {(activeSession?.messages || []).map(message => {
            const job = message.job_id ? props.jobs.find(item => item.id === message.job_id) : undefined
            return (
              <div key={message.id} className={`video-composer-message ${message.role}`}>
                <div>{message.text}</div>
                {message.job_id && <div className="video-composer-job-status">{job ? `${tStatus(job.status, locale)} ${Math.round((job.progress || 0) * 100)}%` : tStatus('queued', locale)}</div>}
                {message.analysis && <div className="video-composer-analysis">{t('{frames} frames, {brightness}, {motion} motion, {scenes} scene changes', { frames: message.analysis.frames_analyzed, brightness: t(String(message.analysis.brightness_class)), motion: t(String(message.analysis.motion_class)), scenes: message.analysis.scene_change_count })}</div>}
              </div>
            )
          })}
        </div>
      )}
      <textarea
        className="video-composer-prompt"
        placeholder={t('Describe mood, timing, style, or events for a music cue…')}
        value={prompt}
        onChange={event => setPrompt(event.target.value)}
        onKeyDown={event => {
          if (!isImeComposing(event) && (event.ctrlKey || event.metaKey) && event.key === 'Enter') void generateMusic()
        }}
      />
      <div className="video-composer-actions">
        <span className="video-composer-shortcut mono">{formatPlatformChord('Mod+Enter')}</span>
        <button type="button" className="video-composer-generate" disabled={!prompt.trim() || busy} onClick={() => void generateMusic()}>{busy ? t('Analyzing…') : t('Generate music cue')}</button>
      </div>
      {composerError && <div className="inline-error video-composer-error" onClick={() => { if (!hasActiveTextSelection()) setComposerError('') }}>{composerError}</div>}
    </div>
  )
}

export default function VideoMonitor(props: Props) {
  const { t } = useI18n()
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const videoTransformRef = useRef<HTMLDivElement | null>(null)
  const projectRef = useRef(props.project)
  projectRef.current = props.project
  const playingRef = useRef(props.playing)
  const prevPlayingRef = useRef(props.playing)
  const playheadTicksRef = useRef(props.playheadTicks)
  playheadTicksRef.current = props.playheadTicks
  const blockedRef = useRef(false)
  const playPendingRef = useRef(false)
  const playAttemptSeqRef = useRef(0)
  if (!prevPlayingRef.current && props.playing) {
    blockedRef.current = false
  }
  prevPlayingRef.current = props.playing
  playingRef.current = props.playing
  const [blocked, setBlocked] = useState(false)
  const clip = props.project.video_track?.clip
  const src = clip ? renderFileUrl(clip.path) : null

  useEffect(() => {
    playAttemptSeqRef.current += 1
    playPendingRef.current = false
    blockedRef.current = false
    setBlocked(false)
  }, [clip?.id, src])

  const syncPausedVideoRef = useRef<() => void>(() => {})

  useEffect(() => {
    const video = videoRef.current
    if (!video || !clip || !src) return
    let raf = 0
    let disposed = false
    const syncOnce = () => {
      if (disposed) return
      const currentProject = projectRef.current
      const currentClip = currentProject.video_track?.clip
      if (!currentClip) return
      const timing = videoClipTiming(currentProject)
      if (timing) {
        const timelineSeconds = ticksToSeconds(currentProject, playheadTicksRef.current)
        const local = timelineSeconds - timing.startSeconds
        const offsetSeconds = currentClip.offset_ticks
          ? secondsBetweenTicks(currentProject, currentClip.start_ticks - currentClip.offset_ticks, currentClip.start_ticks)
          : 0
        const sourceDuration = currentClip.duration_seconds || (offsetSeconds + timing.durationSeconds)
        const sourceRemaining = Math.max(0, sourceDuration - offsetSeconds)
        const inside = local >= 0 && local < Math.min(timing.durationSeconds, sourceRemaining)
        if (videoTransformRef.current) {
          videoTransformRef.current.style.opacity = String(videoVisualAlphaAt(currentProject, timelineSeconds))
        }
        video.volume = 0
        video.muted = true
        if (inside) {
          const targetTime = offsetSeconds + local
          if (Math.abs(video.currentTime - targetTime) > 0.12) {
            try { video.currentTime = Math.max(0, Math.min(targetTime, currentClip.duration_seconds || targetTime)) } catch {}
          }
          if (playingRef.current && video.paused && !blockedRef.current && !playPendingRef.current) {
            const attemptSeq = ++playAttemptSeqRef.current
            playPendingRef.current = true
            video.play()
              .then(() => {
                if (disposed || playAttemptSeqRef.current !== attemptSeq) return
                playPendingRef.current = false
                blockedRef.current = false
                setBlocked(false)
              })
              .catch(() => {
                if (disposed || playAttemptSeqRef.current !== attemptSeq) return
                playPendingRef.current = false
                blockedRef.current = true
                setBlocked(true)
              })
          } else if (!playingRef.current && !video.paused) {
            video.pause()
          }
        } else if (!video.paused) video.pause()
      }
    }
    syncPausedVideoRef.current = syncOnce
    syncOnce()
    if (!props.playing) {
      return () => {
        disposed = true
        playAttemptSeqRef.current += 1
        playPendingRef.current = false
      }
    }
    const tick = () => {
      if (disposed) return
      syncOnce()
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => {
      disposed = true
      playAttemptSeqRef.current += 1
      playPendingRef.current = false
      cancelAnimationFrame(raf)
    }
  }, [props.playing, clip?.id, src])

  useEffect(() => {
    if (!props.playing) syncPausedVideoRef.current()
  }, [props.playing, props.playheadTicks, props.project])

  function patchPicture(patch: Record<string, number>) {
    props.updateProject?.(project => {
      const target = videoTrack(project).clip
      if (target) Object.assign(target, patch)
    }, false, undefined, 'video-picture-transform')
  }

  function stepFrame(direction: -1 | 1) {
    if (!clip || !props.onSeek) return
    const fps = Math.max(12, Math.min(120, Number((clip as unknown as { fps?: number }).fps) || 30))
    const currentSeconds = ticksToSeconds(props.project, props.playheadTicks)
    const nextSeconds = Math.max(0, currentSeconds + direction / fps)
    props.onSeek(Math.max(0, Math.round(secondsToTicks(props.project, nextSeconds))))
  }

  if (!clip) return null
  const fullSeconds = tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks)
  const timelineSeconds = ticksToSeconds(props.project, props.playheadTicks)
  const clipStartSeconds = ticksToSeconds(props.project, clip.start_ticks)
  const localSeconds = Math.max(0, Math.min(fullSeconds, timelineSeconds - clipStartSeconds))
  const pictureTransform = videoPictureTransform(clip)
  const audioStatusText = clip.audio_detached ? t('embedded audio detached') : clip.has_audio ? t('embedded audio') : t('no embedded audio')

  return (
    <div className={`video-monitor-shell ${props.isSubWindow ? 'is-subwindow' : ''}`}>
      <div className={`video-monitor ${props.isSubWindow ? 'is-subwindow' : ''}`}>
        <div className="video-monitor-title">
          <div className="video-monitor-heading">
            <strong>{clip.label || t('Video monitor')}</strong>
            <span className="video-monitor-meta">
              <span className="mono">{clip.width}×{clip.height}</span>
              <span>{audioStatusText}</span>
            </span>
          </div>
          <div className="video-monitor-title-actions">
            {props.onPopOut && !props.isSubWindow && (
              <button
                type="button"
                className="v2-popout-btn"
                title={t('Pop out Video Monitor window')}
                aria-label={t('Pop out Video Monitor window')}
                onClick={props.onPopOut}
              >
                <ExternalLink size={12} aria-hidden="true" />
              </button>
            )}
            {!props.hideCloseButton && <button type="button" className="video-monitor-close-btn" aria-label={t('Close video monitor')} onClick={props.onClose}><X size={13} aria-hidden="true" /></button>}
          </div>
        </div>
        {src ? (
          <div className="video-canvas-preview" style={{ aspectRatio: `${clip.width || 16} / ${clip.height || 9}` }}>
            <div
              ref={videoTransformRef}
              className="video-transform-frame"
              style={{ transform: `translate(${pictureTransform.x * 100}%, ${pictureTransform.y * 100}%)` }}
            >
              <div className="video-transform-scale" style={{ transform: `scale(${pictureTransform.scale})` }}>
                <video ref={videoRef} src={src} playsInline preload="auto" controls={false} disablePictureInPicture controlsList="nodownload noplaybackrate noremoteplayback" onContextMenu={event => event.preventDefault()} />
              </div>
            </div>
          </div>
        ) : <div className="inline-error">{t('Video media is outside the served uploads store')}</div>}
        {blocked && <button type="button" className="video-audio-unblock" onClick={() => {
          const video = videoRef.current
          if (!video) return
          const attemptSeq = ++playAttemptSeqRef.current
          blockedRef.current = false
          playPendingRef.current = true
          void video.play().then(() => {
            if (playAttemptSeqRef.current !== attemptSeq) return
            playPendingRef.current = false
            blockedRef.current = false
            setBlocked(false)
          }).catch(() => {
            if (playAttemptSeqRef.current !== attemptSeq) return
            playPendingRef.current = false
            blockedRef.current = true
            setBlocked(true)
          })
        }}>{t('Enable video playback')}</button>}

        <div className="video-monitor-transport">
          <div className="video-monitor-transport-btns">
            <button
              type="button"
              className="video-transport-btn"
              disabled={!props.onSeek}
              title={t('Previous frame')}
              aria-label={t('Previous frame')}
              onClick={() => stepFrame(-1)}
            >
              <ChevronLeft size={13} aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`video-transport-btn primary ${props.playing ? 'active' : ''}`}
              disabled={!props.onPlayToggle}
              title={props.playing ? t('Pause') : t('Play')}
              aria-label={props.playing ? t('Pause') : t('Play')}
              onClick={() => props.onPlayToggle?.(true)}
            >
              {props.playing ? <Pause size={12} fill="currentColor" aria-hidden="true" /> : <Play size={12} fill="currentColor" aria-hidden="true" />}
            </button>
            <button
              type="button"
              className="video-transport-btn"
              disabled={!props.onSeek}
              title={t('Next frame')}
              aria-label={t('Next frame')}
              onClick={() => stepFrame(1)}
            >
              <ChevronRight size={13} aria-hidden="true" />
            </button>
          </div>
          <div className="video-monitor-timecode mono">
            <span>{formatVideoTimecode(localSeconds)}</span>
            <em>/</em>
            <span>{formatVideoTimecode(fullSeconds)}</span>
          </div>
        </div>

        <DawDisclosure
          className="video-picture-controls"
          defaultOpen
          summary={<span>{t('Picture transform')}</span>}
        >
          <VideoPictureControls key={clip.id} project={props.project} clip={clip} onPatch={patchPicture} />
        </DawDisclosure>

        {props.showComposer && (
          <DawDisclosure
            className="video-composer"
            defaultOpen
            summary={<span>{t('Video Composer')}</span>}
          >
            <VideoComposerSection
              project={props.project}
              loopRange={props.loopRange}
              jobs={props.jobs}
              showFlashEntry={props.showFlashEntry}
              onJobCreated={props.onJobCreated}
              onFlushSave={props.onFlushSave}
            />
          </DawDisclosure>
        )}
      </div>
    </div>
  )
}
