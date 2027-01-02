import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, Download, ExternalLink, Pause, Play, RefreshCw, Scissors, Square, Zap } from 'lucide-react'
import { api } from '../api'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import type { FlashAbcExport, FlashStatus, Project, RenderJob } from '../types'
import {
  decodeFlashPcmF32Stereo,
  extractFlashSessionId,
  type FlashSessionLifecycleStatus,
  MAX_FLASH_PROMPT_CHARS,
  shouldPollFlashStatus,
  validateFlashForm,
} from '../vocalAssist'
import { DawCheckbox, DawDisclosure, DawModal, DawSelect, dawConfirm } from './daw'

function isSafeHttpsUrl(value: string | null | undefined): boolean {
  if (!value) return false
  try {
    const parsed = new URL(value.trim())
    return parsed.protocol === 'https:'
  } catch {
    return false
  }
}

interface Props {
  open: boolean
  project: Project
  playheadTicks: number
  onClose(): void
  onJobCreated(job: RenderJob): void
  onFlushSave?: () => Promise<boolean>
  onDirtyChange?: (dirty: boolean) => void
}

const FLASH_STYLE_PRESETS = [
  {
    key: 'Pop Mandarin Ballad',
    caption: 'Mandarin pop ballad, warm piano, lush strings, heartfelt lead vocal, clean studio mix',
  },
  {
    key: 'City Pop Groove',
    caption: 'Uplifting city pop, glossy synths, funky electric bass, crisp drums, bright lead vocal',
  },
  {
    key: 'Acoustic Folk',
    caption: 'Intimate acoustic folk, fingerstyle steel guitar, gentle brush drums, warm natural vocal',
  },
  {
    key: 'Electronic Synth',
    caption: 'Modern electropop, atmospheric pads, tight punchy beat, soaring chorus vocal',
  },
]

function responseErrorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error)
  const match = raw.match(/^\d+:\s*(.*)$/s)
  if (!match) return raw
  try {
    const parsed = JSON.parse(match[1])
    return String(parsed.detail || parsed.error || raw)
  } catch {
    return match[1] || raw
  }
}

export default function FlashScorePanel(props: Props) {
  const { locale, t } = useI18n()
  const [status, setStatus] = useState<FlashStatus | null>(() => ({
    available: false,
    base_url: null,
    version: null,
    readiness: 'offline',
    busy: false,
    current: null,
    queued_count: 0,
    error: '',
    install_url: '',
    license_notice: '',
  }))
  const [statusLoading, setStatusLoading] = useState(false)
  const [waking, setWaking] = useState(false)
  const [releasingVram, setReleasingVram] = useState(false)
  const [mode, setMode] = useState<'score' | 'prompt'>('score')
  const [caption, setCaption] = useState(FLASH_STYLE_PRESETS[0].caption)
  const [selectedTrackId, setSelectedTrackId] = useState('')
  const [includeChords, setIncludeChords] = useState(true)
  const [includeIns, setIncludeIns] = useState(false)
  const [abcDraft, setAbcDraft] = useState('')
  const [lyricsDraft, setLyricsDraft] = useState('')
  const [abcDirty, setAbcDirty] = useState(false)
  const [lyricsDirty, setLyricsDirty] = useState(false)
  const [abcMeta, setAbcMeta] = useState<FlashAbcExport | null>(null)
  const [abcLoading, setAbcLoading] = useState(false)
  const [abcError, setAbcError] = useState('')
  const [durationOverride, setDurationOverride] = useState('')
  const [seedInput, setSeedInput] = useState('')
  const [livePreviewAudio, setLivePreviewAudio] = useState(true)
  const [splitStems, setSplitStems] = useState(false)
  const [extractVocalMidi, setExtractVocalMidi] = useState(false)
  const [importTrackName, setImportTrackName] = useState('')
  const [retakeMode, setRetakeMode] = useState<'seconds' | 'abc_prefix'>('seconds')
  const [retakeSeconds, setRetakeSeconds] = useState('4')
  const [retakeAbcPrefix, setRetakeAbcPrefix] = useState('')

  const [sessionId, setSessionId] = useState('')
  const [sessionStatus, setSessionStatus] = useState<FlashSessionLifecycleStatus>('idle')
  const [renderedSeconds, setRenderedSeconds] = useState(0)
  const [totalSeconds, setTotalSeconds] = useState(0)
  const [sessionError, setSessionError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [retaking, setRetaking] = useState(false)
  const [controlling, setControlling] = useState(false)
  const [importing, setImporting] = useState(false)
  const [sessionPollNonce, setSessionPollNonce] = useState(0)
  const [importedSummary, setImportedSummary] = useState('')

  const audioCtxRef = useRef<AudioContext | null>(null)
  const activeSourcesRef = useRef<AudioBufferSourceNode[]>([])
  const nextScheduleTimeRef = useRef(0)
  const seenSeqRef = useRef(0)
  const fetchedFramesRef = useRef(0)
  const availableFramesRef = useRef(0)
  const pausedRef = useRef(false)
  const pollInFlightRef = useRef(false)
  const pollSeqRef = useRef(0)
  const controlSeqRef = useRef(0)
  const controlInFlightRef = useRef(false)
  const mountedRef = useRef(true)
  const activePollTokenRef = useRef(0)
  const abcDownloadSeqRef = useRef(0)
  const statusSeqRef = useRef(0)
  const statusLoadingSeqRef = useRef(0)
  const livePreviewRef = useRef(livePreviewAudio)
  livePreviewRef.current = livePreviewAudio
  const activeProjectIdRef = useRef(props.project.id)
  activeProjectIdRef.current = props.project.id
  const openRef = useRef(props.open)
  openRef.current = props.open
  const sessionEpochRef = useRef(0)
  const submittingSeqRef = useRef(0)
  const retakingSeqRef = useRef(0)
  const importingSeqRef = useRef(0)
  const prevProjectIdRef = useRef(props.project.id)
  const abcDirtyRef = useRef(abcDirty)
  abcDirtyRef.current = abcDirty
  const lyricsDirtyRef = useRef(lyricsDirty)
  lyricsDirtyRef.current = lyricsDirty
  const onDirtyChange = props.onDirtyChange

  useEffect(() => {
    onDirtyChange?.(props.open && (abcDirty || lyricsDirty))
  }, [onDirtyChange, props.open, abcDirty, lyricsDirty])

  useEffect(() => () => {
    onDirtyChange?.(false)
  }, [onDirtyChange])
  const abcFetchSeqRef = useRef(0)
  const abcSyncedKeyRef = useRef('')

  const vocalTracks = useMemo(
    () => props.project.tracks.filter(track => track.type === 'vocal'),
    [props.project.tracks],
  )

  useEffect(() => {
    if (selectedTrackId && !vocalTracks.some(track => track.id === selectedTrackId)) {
      setSelectedTrackId('')
    }
  }, [selectedTrackId, vocalTracks])

  const stopAudioStream = useCallback(() => {
    pausedRef.current = false
    for (const source of activeSourcesRef.current) {
      try {
        source.stop()
      } catch {}
      try {
        source.disconnect()
      } catch {}
    }
    activeSourcesRef.current = []
    nextScheduleTimeRef.current = 0
    const ctx = audioCtxRef.current
    audioCtxRef.current = null
    if (ctx && ctx.state !== 'closed') {
      void ctx.close().catch(() => {})
    }
  }, [])

  const pauseAudioStream = useCallback(() => {
    const ctx = audioCtxRef.current
    if (ctx && ctx.state === 'running') {
      void ctx.suspend().catch(() => {})
    }
  }, [])

  const resumeAudioStream = useCallback(() => {
    const ctx = audioCtxRef.current
    if (ctx && ctx.state === 'suspended') {
      void ctx.resume().catch(() => {})
    }
  }, [])

  const schedulePcmBuffer = useCallback((buffer: ArrayBuffer) => {
    if (!openRef.current || !livePreviewRef.current || pausedRef.current) return
    const decoded = decodeFlashPcmF32Stereo(buffer)
    if (!decoded.frames) return
    let ctx = audioCtxRef.current
    if (!ctx || ctx.state === 'closed') {
      const AudioContextClass = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
      if (!AudioContextClass) return
      try {
        ctx = new AudioContextClass({ sampleRate: 48000 })
      } catch {
        ctx = new AudioContextClass()
      }
      audioCtxRef.current = ctx
      nextScheduleTimeRef.current = ctx.currentTime + 0.04
    }
    if (!pausedRef.current && ctx.state === 'suspended') {
      void ctx.resume().catch(() => {})
    }
    const audioBuffer = ctx.createBuffer(2, decoded.frames, 48000)
    audioBuffer.getChannelData(0).set(decoded.left)
    audioBuffer.getChannelData(1).set(decoded.right)
    const source = ctx.createBufferSource()
    source.buffer = audioBuffer
    source.connect(ctx.destination)
    const startAt = Math.max(ctx.currentTime + 0.02, nextScheduleTimeRef.current)
    source.start(startAt)
    nextScheduleTimeRef.current = startAt + decoded.frames / 48000
    activeSourcesRef.current.push(source)
    source.onended = () => {
      activeSourcesRef.current = activeSourcesRef.current.filter(item => item !== source)
    }
  }, [])

  useEffect(() => {
    if (!props.open) stopAudioStream()
  }, [props.open, stopAudioStream])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      stopAudioStream()
    }
  }, [stopAudioStream])

  const refreshStatus = useCallback(async () => {
    const targetProjectId = activeProjectIdRef.current
    const targetEpoch = sessionEpochRef.current
    const statusSeq = ++statusSeqRef.current
    const loadingSeq = ++statusLoadingSeqRef.current
    setStatusLoading(true)
    try {
      const next = await api.flashStatus()
      if (!mountedRef.current) return
      if (statusSeqRef.current === statusSeq) setStatus(next)
    } catch (error) {
      if (!mountedRef.current) return
      if (statusSeqRef.current === statusSeq && activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === targetEpoch) {
        setStatus(prev => (prev ? { ...prev, available: false } : {
          available: false,
          base_url: null,
          version: null,
          readiness: 'offline',
          busy: false,
          current: null,
          queued_count: 0,
          error: responseErrorMessage(error),
          install_url: '',
          license_notice: '',
        }))
        setSessionError(responseErrorMessage(error))
      }
    } finally {
      if (!mountedRef.current) return
      if (statusLoadingSeqRef.current === loadingSeq) setStatusLoading(false)
    }
  }, [])

  const refreshAbcFromProject = useCallback(async (force = false) => {
    const projectId = props.project.id
    const seq = ++abcFetchSeqRef.current
    const optionsKey = `${projectId}|${selectedTrackId}|${includeChords}|${includeIns}`
    if (force) {
      abcDirtyRef.current = false
      setAbcDirty(false)
    }
    setAbcLoading(true)
    setAbcError('')
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (seq !== abcFetchSeqRef.current || activeProjectIdRef.current !== projectId) return
        if (!ok) {
          setAbcMeta(null)
          setAbcError(t('Please save the project before exporting.'))
          return
        }
      }
      const next = await api.exportProjectAbc(projectId, {
        track_id: selectedTrackId || null,
        include_chords: includeChords,
        include_ins: includeIns,
      })
      if (seq !== abcFetchSeqRef.current || activeProjectIdRef.current !== projectId) return
      setAbcMeta(next)
      abcSyncedKeyRef.current = optionsKey
      if (force || !abcDirtyRef.current) {
        setAbcDraft(next.abc)
        abcDirtyRef.current = false
        setAbcDirty(false)
      }
      if (!lyricsDirtyRef.current) {
        setLyricsDraft(next.lyrics || '')
      }
    } catch (error) {
      if (seq !== abcFetchSeqRef.current || activeProjectIdRef.current !== projectId) return
      setAbcMeta(null)
      setAbcError(responseErrorMessage(error))
    } finally {
      if (seq === abcFetchSeqRef.current && activeProjectIdRef.current === projectId) {
        setAbcLoading(false)
      }
    }
  }, [props.project.id, selectedTrackId, includeChords, includeIns, props.onFlushSave, t])

  useEffect(() => {
    if (prevProjectIdRef.current === props.project.id) return
    prevProjectIdRef.current = props.project.id
    sessionEpochRef.current += 1
    abcFetchSeqRef.current += 1
    abcSyncedKeyRef.current = ''
    abcDirtyRef.current = false
    lyricsDirtyRef.current = false
    seenSeqRef.current = 0
    fetchedFramesRef.current = 0
    availableFramesRef.current = 0
    activePollTokenRef.current = 0
    pollInFlightRef.current = false
    setAbcDirty(false)
    setLyricsDirty(false)
    setAbcDraft('')
    setRetakeAbcPrefix('')
    setLyricsDraft('')
    setAbcMeta(null)
    setAbcError('')
    setSelectedTrackId('')
    setSessionId('')
    setSessionStatus('idle')
    setRenderedSeconds(0)
    setTotalSeconds(0)
    setSessionError('')
    setImportedSummary('')
    sessionEpochRef.current += 1
    abcDownloadSeqRef.current += 1
    submittingSeqRef.current += 1
    retakingSeqRef.current += 1
    importingSeqRef.current += 1
    setSubmitting(false)
    setRetaking(false)
    controlInFlightRef.current = false
    setControlling(false)
    setImporting(false)
    stopAudioStream()
  }, [props.project.id, stopAudioStream])

  useEffect(() => {
    if (!props.open) return
    void refreshStatus()
    if (mode === 'score') void refreshAbcFromProject(false)
  }, [props.open, mode, refreshStatus, refreshAbcFromProject])

  const downloadAbc = useCallback(async () => {
    const projectId = props.project.id
    const downloadSeq = ++abcDownloadSeqRef.current
    const currentKey = `${projectId}|${selectedTrackId}|${includeChords}|${includeIns}`
    setAbcError('')
    try {
      let content = abcDraft
      if (!abcDirtyRef.current && (!content.trim() || abcSyncedKeyRef.current !== currentKey)) {
        if (props.onFlushSave) {
          const ok = await props.onFlushSave()
          if (activeProjectIdRef.current !== projectId || abcDownloadSeqRef.current !== downloadSeq) return
          if (!ok) {
            setAbcError(t('Please save the project before exporting.'))
            return
          }
        }
        const exported = await api.exportProjectAbc(projectId, {
          track_id: selectedTrackId || null,
          include_chords: includeChords,
          include_ins: includeIns,
        })
        if (activeProjectIdRef.current !== projectId || abcDownloadSeqRef.current !== downloadSeq) return
        content = exported.abc || ''
      }
      if (!content.trim()) {
        setAbcError(t('No ABC score content to download'))
        return
      }
      const safeTitle = (props.project.title || 'score').replace(/[\\/:*?"<>|]+/g, '_').trim() || 'score'
      const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${safeTitle}.abc`
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (error) {
      if (activeProjectIdRef.current === projectId && abcDownloadSeqRef.current === downloadSeq) {
        setAbcError(responseErrorMessage(error))
      }
    }
  }, [abcDraft, includeChords, includeIns, props.onFlushSave, props.project.id, props.project.title, selectedTrackId, t])

  useEffect(() => {
    if (!props.open || !sessionId || !shouldPollFlashStatus(sessionStatus)) {
      return
    }
    let cancelled = false
    const targetProjectId = props.project.id
    const targetEpoch = sessionEpochRef.current
    const isStale = () => cancelled || !openRef.current || activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== targetEpoch
    const poll = async () => {
      if (isStale() || pollInFlightRef.current) return
      const pollToken = ++pollSeqRef.current
      activePollTokenRef.current = pollToken
      pollInFlightRef.current = true
      const pollControlSeq = controlSeqRef.current
      try {
        const page = await api.flashSessionEvents(sessionId, seenSeqRef.current)
        if (isStale()) return
        for (const ev of page.events || []) {
          seenSeqRef.current = Math.max(seenSeqRef.current, Number(ev.seq || seenSeqRef.current))
          if (ev.event === 'metadata' && ev.metadata && typeof ev.metadata.duration === 'number' && Number.isFinite(ev.metadata.duration)) {
            setTotalSeconds(Number(ev.metadata.duration))
          } else if (ev.event === 'audio' && typeof ev.end === 'number') {
            const targetEnd = Math.max(0, Math.round(ev.end))
            availableFramesRef.current = Math.max(availableFramesRef.current, targetEnd)
            setRenderedSeconds(availableFramesRef.current / 48000)
          } else if (ev.event === 'error') {
            setSessionError(ev.message || t('ACE Music Flash generation failed'))
          }
        }
        const nextStatus = (page.status || 'running') as typeof sessionStatus
        if (nextStatus === 'paused') {
          pausedRef.current = true
          pauseAudioStream()
        }
        const isPaused = nextStatus === 'paused' || pausedRef.current
        if (!isPaused) {
          while (availableFramesRef.current > fetchedFramesRef.current && !isStale() && !pausedRef.current) {
            const chunkEnd = Math.min(availableFramesRef.current, fetchedFramesRef.current + 480000)
            const pcm = await api.flashSessionPcm(sessionId, fetchedFramesRef.current, chunkEnd, 'preview')
            if (isStale() || pausedRef.current) return
            fetchedFramesRef.current = chunkEnd
            schedulePcmBuffer(pcm)
          }
        }
        if (!isStale() && controlSeqRef.current === pollControlSeq && !(pausedRef.current && nextStatus === 'running')) {
          setSessionStatus(nextStatus)
        }
      } catch (error) {
        if (!isStale()) setSessionError(responseErrorMessage(error))
      } finally {
        if (activePollTokenRef.current === pollToken) {
          activePollTokenRef.current = 0
          pollInFlightRef.current = false
        }
      }
    }
    void poll()
    const timer = window.setInterval(() => void poll(), 350)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [props.open, props.project.id, sessionId, sessionStatus, sessionPollNonce, pauseAudioStream, schedulePcmBuffer, t])

  const handleWake = async () => {
    const targetProjectId = props.project.id
    const targetEpoch = sessionEpochRef.current
    const statusSeq = ++statusSeqRef.current
    setWaking(true)
    setSessionError('')
    try {
      const next = await api.flashWake()
      if (statusSeqRef.current === statusSeq) setStatus(next)
    } catch (error) {
      if (activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === targetEpoch) {
        setSessionError(responseErrorMessage(error))
      }
    } finally {
      setWaking(false)
    }
  }

  const handleReleaseVram = async () => {
    const targetProjectId = props.project.id
    const targetEpoch = sessionEpochRef.current
    const statusSeq = ++statusSeqRef.current
    setReleasingVram(true)
    setSessionError('')
    try {
      const res = await api.flashShutdown()
      if (res.status && statusSeqRef.current === statusSeq) setStatus(res.status)
      if (activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== targetEpoch) return
      if (res.released) {
        setImportedSummary(t('Released ACE Music Flash GPU memory so ACE-Step / SoulX can run cleanly.'))
      } else if (res.message) {
        setSessionError(res.message)
      }
    } catch (error) {
      if (activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === targetEpoch) {
        setSessionError(responseErrorMessage(error))
      }
    } finally {
      setReleasingVram(false)
    }
  }

  const startGeneration = async () => {
    const targetProjectId = props.project.id
    const trimmedDur = durationOverride.trim()
    const parsedDur = trimmedDur ? Number(trimmedDur) : null
    if (parsedDur !== null && (!Number.isFinite(parsedDur) || parsedDur < 0.08 || parsedDur > 600)) {
      setSessionError(t('Duration override must be between 0.08 and 600 seconds'))
      return
    }
    const err = validateFlashForm({ caption, lyrics: lyricsDraft, duration: parsedDur })
    if (err) {
      setSessionError(t(err))
      return
    }
    const epoch = ++sessionEpochRef.current
    const submitSeq = ++submittingSeqRef.current
    pollInFlightRef.current = false
    stopAudioStream()
    setSubmitting(true)
    setSessionError('')
    setImportedSummary('')
    const metaDuration = abcMeta?.duration_seconds && Number.isFinite(abcMeta.duration_seconds) ? abcMeta.duration_seconds : 0
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== epoch) return
        if (!ok) {
          setSessionError(t('Please save the project before generating.'))
          if (sessionId && shouldPollFlashStatus(sessionStatus)) {
            setSessionPollNonce(count => count + 1)
          }
          return
        }
      }
      const seedTrimmed = seedInput.trim()
      if (seedTrimmed && !/^\d+$/.test(seedTrimmed)) {
        setSessionError(t('Seed must be a non-negative integer'))
        return
      }
      const seedVal = seedTrimmed ? Number(seedTrimmed) : null
      if (seedVal !== null && (!Number.isSafeInteger(seedVal) || seedVal < 0)) {
        setSessionError(t('Seed must be a non-negative integer'))
        return
      }
      const result = await api.createFlashSession(targetProjectId, {
        caption: caption.trim(),
        mode,
        track_id: selectedTrackId || null,
        include_chords: includeChords,
        include_ins: includeIns,
        lyrics: lyricsDraft.trim() || null,
        score: mode === 'score' && abcDraft.trim() ? abcDraft.trim() : null,
        duration: parsedDur,
        seed: seedVal,
        streaming: true,
        use_abc: true,
      })
      if (activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== epoch) return
      const sid = extractFlashSessionId(result)
      if (!sid) throw new Error(t('ACE Music Flash did not return a session ID'))
      seenSeqRef.current = 0
      fetchedFramesRef.current = 0
      availableFramesRef.current = 0
      setRenderedSeconds(0)
      setTotalSeconds(parsedDur !== null && Number.isFinite(parsedDur) ? parsedDur : metaDuration)
      setSessionId(sid)
      setSessionStatus(String(result.session?.status || 'running') === 'queued' ? 'queued' : 'running')
      setSessionPollNonce(count => count + 1)
      if (result.abc && !abcDirtyRef.current) setAbcDraft(result.abc)
    } catch (error) {
      if (activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === epoch) {
        setSessionError(responseErrorMessage(error))
        if (sessionId && shouldPollFlashStatus(sessionStatus)) {
          setSessionPollNonce(count => count + 1)
        }
      }
    } finally {
      if (submittingSeqRef.current === submitSeq) setSubmitting(false)
    }
  }

  const handleControl = async (action: 'pause' | 'resume' | 'stop') => {
    if (!sessionId || controlInFlightRef.current || retaking || submitting) return
    controlInFlightRef.current = true
    setControlling(true)
    const seq = ++controlSeqRef.current
    const targetProjectId = props.project.id
    const wasPaused = pausedRef.current
    const epoch = action === 'stop' ? ++sessionEpochRef.current : sessionEpochRef.current
    setSessionError('')
    if (action === 'pause') {
      pausedRef.current = true
      pauseAudioStream()
    } else if (action === 'stop') {
      submittingSeqRef.current += 1
      retakingSeqRef.current += 1
      setSubmitting(false)
      setRetaking(false)
      pollInFlightRef.current = false
      stopAudioStream()
    }
    try {
      const result = await api.controlFlashSession(sessionId, action)
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== epoch) return
      if (action === 'pause') setSessionStatus('paused')
      else if (action === 'resume') {
        pausedRef.current = false
        resumeAudioStream()
        setSessionStatus(String(result?.status || 'running') === 'queued' ? 'queued' : 'running')
      } else setSessionStatus('stopped')
    } catch (error) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === epoch) {
        setSessionError(responseErrorMessage(error))
        if (action === 'pause' && !wasPaused) {
          pausedRef.current = false
          resumeAudioStream()
        } else if (action === 'stop' && shouldPollFlashStatus(sessionStatus)) {
          setSessionPollNonce(count => count + 1)
        }
      }
    } finally {
      if (controlSeqRef.current === seq) {
        controlInFlightRef.current = false
        if (mountedRef.current) setControlling(false)
      }
    }
  }

  const handleRetake = async () => {
    if (!sessionId || retaking || submitting) return
    const targetProjectId = props.project.id
    const rawSec = retakeSeconds.trim() ? Number(retakeSeconds) : 0
    if (retakeMode === 'seconds' && (!Number.isFinite(rawSec) || rawSec < 0 || rawSec > 600)) {
      setSessionError(t('Retake start seconds must be between 0 and 600'))
      return
    }
    const sec = Number.isFinite(rawSec) ? Math.max(0, Math.min(600, rawSec)) : 0
    const seedTrimmed = seedInput.trim()
    if (seedTrimmed && !/^\d+$/.test(seedTrimmed)) {
      setSessionError(t('Seed must be a non-negative integer'))
      return
    }
    const seedVal = seedTrimmed ? Number(seedTrimmed) : null
    if (seedVal !== null && (!Number.isSafeInteger(seedVal) || seedVal < 0)) {
      setSessionError(t('Seed must be a non-negative integer'))
      return
    }
    if (retakeMode === 'abc_prefix' && !retakeAbcPrefix.trim()) {
      setSessionError(t('Enter an ABC prefix before rewriting from score'))
      return
    }
    const epoch = ++sessionEpochRef.current
    const retakeSeq = ++retakingSeqRef.current
    pollInFlightRef.current = false
    setRetaking(true)
    stopAudioStream()
    setSessionError('')
    setImportedSummary('')
    try {
      const payload = retakeMode === 'abc_prefix'
        ? {
            abc_prefix: retakeAbcPrefix.trim(),
            seed: seedVal,
          }
        : {
            seconds: sec,
            seed: seedVal,
          }
      const result = await api.retakeFlashSession(sessionId, payload)
      if (activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== epoch) return
      const nextSid = extractFlashSessionId(result, sessionId)
      seenSeqRef.current = 0
      const startFrames = retakeMode === 'abc_prefix' ? 0 : Math.round(sec * 48000)
      fetchedFramesRef.current = startFrames
      availableFramesRef.current = startFrames
      setRenderedSeconds(retakeMode === 'abc_prefix' ? 0 : sec)
      setSessionId(nextSid)
      setSessionStatus(String(result?.status || 'queued') === 'running' ? 'running' : 'queued')
      setSessionPollNonce(count => count + 1)
    } catch (error) {
      if (activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === epoch) {
        setSessionError(responseErrorMessage(error))
        setSessionPollNonce(count => count + 1)
      }
    } finally {
      if (retakingSeqRef.current === retakeSeq) {
        setRetaking(false)
      }
    }
  }

  const handleImport = async () => {
    if (!sessionId) return
    const targetProjectId = props.project.id
    const epoch = sessionEpochRef.current
    const importSeq = ++importingSeqRef.current
    setImporting(true)
    setSessionError('')
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== epoch) return
        if (!ok) {
          setSessionError(t('Please save the project before importing.'))
          return
        }
      }
      const result = await api.importFlashSession(targetProjectId, sessionId, {
        track_name: importTrackName.trim(),
        start_ticks: Math.max(0, Math.round(props.playheadTicks)),
        split_stems: splitStems || extractVocalMidi,
        extract_vocal_midi: extractVocalMidi,
      })
      if (activeProjectIdRef.current !== targetProjectId || sessionEpochRef.current !== epoch) return
      if (result.separation_job) {
        props.onJobCreated(result.separation_job)
      }
      setImportedSummary(
        result.separation_job
          ? extractVocalMidi
            ? t('Imported “{name}”, queued Demucs separation & vocal-to-MIDI extraction', { name: result.track.name })
            : t('Imported “{name}” and queued Demucs stem separation', { name: result.track.name })
          : t('Imported “{name}” to arrangement', { name: result.track.name }),
      )
    } catch (error) {
      if (activeProjectIdRef.current === targetProjectId && sessionEpochRef.current === epoch) {
        setSessionError(responseErrorMessage(error))
      }
    } finally {
      if (importingSeqRef.current === importSeq) setImporting(false)
    }
  }

  const combinedChars = caption.trim().length + lyricsDraft.trim().length
  const statusChipClass = status?.available
    ? (status.readiness === 'ready' ? 'is-ok' : 'is-warn')
    : 'is-muted'
  const safeInstallUrl = isSafeHttpsUrl(status?.install_url) ? status!.install_url!.trim() : ''
  const offlineSummaryText = status?.error
    ? formatRuntimeMessage(status.error, locale)
    : t('Local ACE Music Flash service is not running.')
  const techDetailText = status?.available
    ? `${status.base_url || ''} (v${status.version || '?'}, ${status.flash_precision || status.lm_backend || (status.audio_backend && status.audio_device ? `${status.audio_backend}/${status.audio_device}` : status.audio_backend || 'local')})`
    : t('Default local service endpoint: 127.0.0.1:23765–23784. Start ACE Music service locally (staged mode recommended on 16 GB GPUs).')
  const requestClose = useCallback(() => {
    if (abcDirtyRef.current || lyricsDirtyRef.current) {
      void dawConfirm(t('Discard unsaved Flash score or lyrics edits?'), { danger: true }).then(confirmed => {
        if (confirmed && mountedRef.current) props.onClose()
      })
      return
    }
    props.onClose()
  }, [props.onClose, t])

  return (
    <DawModal
      open={props.open}
      title={t('ACE Music v1 Flash')}
      width={780}
      className="flash-score-modal"
      onClose={requestClose}
    >
      <section className={`flash-status-card ${status?.available ? 'is-online' : 'is-offline'}`} aria-label={t('Flash daemon status')}>
        <div className="flash-status-head">
          <div className="flash-status-title">
            <Zap size={12} aria-hidden="true" />
            <strong>{t('Local ACE Music service')}</strong>
            <span className={`sys-diag-status-chip ${statusChipClass}`}>
              {!status?.available
                ? t('Offline')
                : status.readiness === 'ready'
                  ? t('Ready')
                  : tStatus(status.readiness || 'Cold', locale)}
            </span>
            {!status?.available && (
              <span className="flash-status-meta">{offlineSummaryText}</span>
            )}
          </div>
          <div className="flash-status-actions">
            <button type="button" className="add-layer-small-button" disabled={statusLoading} onClick={() => void refreshStatus()}>
              <RefreshCw size={11} className={statusLoading ? 'spin' : ''} aria-hidden="true" />
              {t('Refresh')}
            </button>
            <button
              type="button"
              className="add-layer-small-button"
              disabled={waking || !status?.available}
              onClick={() => void handleWake()}
            >
              {waking ? t('Waking…') : t('Wake GPU')}
            </button>
            {status?.available && (
              <button
                type="button"
                className="add-layer-small-button"
                disabled={releasingVram || Boolean(status?.busy)}
                onClick={() => void handleReleaseVram()}
              >
                {releasingVram ? t('Releasing…') : t('Release Flash VRAM')}
              </button>
            )}
            {safeInstallUrl && (
              <a className="add-layer-small-button flash-install-link" href={safeInstallUrl} target="_blank" rel="noopener noreferrer">
                {t('Install / Releases')}
                <ExternalLink size={11} aria-hidden="true" />
              </a>
            )}
          </div>
        </div>
        <DawDisclosure className="flash-tech-details" summary={t('Technical details')}>
          <div className="flash-tech-detail-text">{techDetailText}</div>
          {status?.license_notice && <div className="flash-license-note">{formatRuntimeMessage(status.license_notice, locale)}</div>}
        </DawDisclosure>
      </section>

      <section className="add-layer-form-section" aria-label={t('Flash generation settings')}>
        <div className="flash-mode-row">
          <div className="enhancer-ab-toggle" role="group" aria-label={t('Flash mode')}>
            <button
              type="button"
              className={`enhancer-ab-side ${mode === 'score' ? 'active' : ''}`}
              onClick={() => setMode('score')}
            >
              {t('Score to Song (ABC + Chords)')}
            </button>
            <button
              type="button"
              className={`enhancer-ab-side ${mode === 'prompt' ? 'active' : ''}`}
              onClick={() => setMode('prompt')}
            >
              {t('Prompt only')}
            </button>
          </div>
          <span className={`flash-char-count ${combinedChars > MAX_FLASH_PROMPT_CHARS ? 'is-over' : ''}`}>
            {combinedChars}/{MAX_FLASH_PROMPT_CHARS}
          </span>
        </div>

        <div className="bdf-form-grid enhancer-form-grid">
          <label htmlFor="flash-caption">{t('Music style & vocals')}</label>
          <div>
            <textarea
              id="flash-caption"
              className="enhancer-caption-input"
              rows={2}
              value={caption}
              placeholder={t('Describe genre, instrumentation, vocal style, mood…')}
              onChange={event => setCaption(event.target.value)}
            />
            <div className="enhancer-preset-row">
              {FLASH_STYLE_PRESETS.map(preset => (
                <button key={preset.key} type="button" className="enhancer-preset-chip" onClick={() => setCaption(preset.caption)}>
                  {t(preset.key)}
                </button>
              ))}
            </div>
          </div>

          {mode === 'score' && (
            <>
              <label>{t('Score source')}</label>
              <div className="flash-score-options">
                <DawSelect
                  compact
                  ariaLabel={t('Score vocal track')}
                  value={selectedTrackId}
                  onChange={setSelectedTrackId}
                  options={[
                    { value: '', label: t('Auto primary vocal track') },
                    ...vocalTracks.map(track => ({ value: track.id, label: track.name })),
                  ]}
                />
                <DawCheckbox checked={includeChords} onChange={setIncludeChords} label={t('Include Chord Track')} />
                <DawCheckbox checked={includeIns} onChange={setIncludeIns} label={t('Include MIDI Instrument')} />
              </div>

              <label htmlFor="flash-abc-score">{t('ABC score')}</label>
              <div className="flash-abc-field">
                <div className="flash-abc-editor">
                  <div className="flash-abc-header">
                    <div className="flash-abc-header-left">
                      <span className="flash-abc-badge">ABC</span>
                      {abcMeta ? (
                        <span className="flash-abc-meta mono">
                          {t('{bars} bars, {notes} vocal notes, {chords} chords, {bpm} BPM, {key}', {
                            bars: abcMeta.bar_count,
                            notes: abcMeta.note_count,
                            chords: abcMeta.chord_count,
                            bpm: abcMeta.bpm,
                            key: (() => {
                              const rawKey = String(abcMeta.keyscale || '').trim()
                              const match = rawKey.match(/^([A-G](?:#|b)?)\s+(major|minor)$/i)
                              if (!match) return rawKey
                              return match[2].toLowerCase() === 'minor'
                                ? t('{note} minor', { note: match[1] })
                                : t('{note} major', { note: match[1] })
                            })(),
                          })}
                        </span>
                      ) : (
                        <span className="flash-abc-meta">{t('Score Notation (L:1/16)')}</span>
                      )}
                    </div>
                    <div className="flash-abc-header-actions">
                      <button type="button" className="add-layer-small-button flash-abc-action-btn" disabled={abcLoading} onClick={() => void refreshAbcFromProject(true)}>
                        <RefreshCw size={11} className={abcLoading ? 'spin' : ''} aria-hidden="true" />
                        {abcLoading ? t('Exporting…') : t('Sync ABC')}
                      </button>
                      <button type="button" className="add-layer-small-button flash-abc-action-btn flash-install-link" onClick={() => void downloadAbc()}>
                        <Download size={11} aria-hidden="true" />
                        {t('Download .abc')}
                      </button>
                    </div>
                  </div>
                  <textarea
                    id="flash-abc-score"
                    className="flash-abc-preview"
                    rows={6}
                    value={abcDraft}
                    placeholder={t('ABC notation (L:1/16, chords, V: Vocal) exported from your BDF Studio score…')}
                    onChange={event => {
                      abcDirtyRef.current = true
                      setAbcDirty(true)
                      setAbcDraft(event.target.value)
                    }}
                  />
                </div>
                {abcMeta?.warnings?.map((warn, idx) => (
                  <div key={idx} className="voice-warning">{formatRuntimeMessage(warn, locale)}</div>
                ))}
                {abcError && <div className="add-layer-warning"><AlertTriangle size={12} aria-hidden="true" />{formatRuntimeMessage(abcError, locale)}</div>}
              </div>
            </>
          )}

          <label htmlFor="flash-lyrics">{t('Section lyrics')}</label>
          <textarea
            id="flash-lyrics"
            className="enhancer-caption-input"
            rows={4}
            value={lyricsDraft}
            placeholder={t('[Verse]\n...\n[Chorus]\n...')}
            onChange={event => {
              lyricsDirtyRef.current = true
              setLyricsDirty(true)
              setLyricsDraft(event.target.value)
            }}
          />

          <label>{t('Advanced')}</label>
          <div className="flash-advanced-row">
            <label className="flash-inline-input">
              <span>{t('Duration')}</span>
              <span className="bdf-unit-input">
                <input
                  className="bdf-unit-input-field"
                  type="text"
                  inputMode="decimal"
                  value={durationOverride}
                  placeholder={abcMeta && Number.isFinite(abcMeta.duration_seconds) ? String(Math.round(abcMeta.duration_seconds)) : t('auto')}
                  onChange={event => setDurationOverride(event.target.value)}
                />
                <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
              </span>
            </label>
            <label className="flash-inline-input">
              <span>{t('Seed')}</span>
              <input
                type="text"
                inputMode="numeric"
                value={seedInput}
                placeholder={t('Random')}
                onChange={event => setSeedInput(event.target.value)}
              />
            </label>
            <DawCheckbox checked={livePreviewAudio} onChange={setLivePreviewAudio} label={t('Stream audio preview')} />
          </div>
        </div>

        <div className="flash-primary-actions">
          <button
            type="button"
            className="bdf-btn primary add-layer-commit-button"
            disabled={Boolean(status && !status.available) || submitting || retaking || importing || sessionStatus === 'queued' || sessionStatus === 'running'}
            onClick={() => void startGeneration()}
          >
            {submitting ? t('Starting Flash…') : sessionStatus === 'queued' ? t('Queued…') : sessionStatus === 'running' ? t('Streaming…') : t('Generate Song')}
          </button>
          {sessionId && (
            <div className="flash-transport-row">
              {sessionStatus === 'running' ? (
                <button type="button" className="add-layer-small-button" disabled={retaking || controlling || submitting || importing} onClick={() => void handleControl('pause')}>
                  <Pause size={12} aria-hidden="true" />
                  {t('Pause')}
                </button>
              ) : sessionStatus === 'paused' ? (
                <button type="button" className="add-layer-small-button" disabled={retaking || controlling || submitting || importing} onClick={() => void handleControl('resume')}>
                  <Play size={12} aria-hidden="true" />
                  {t('Resume')}
                </button>
              ) : null}
              {(sessionStatus === 'queued' || sessionStatus === 'running' || sessionStatus === 'paused') && (
                <button type="button" className="add-layer-small-button" disabled={retaking || controlling || submitting || importing} onClick={() => void handleControl('stop')}>
                  <Square size={12} aria-hidden="true" />
                  {t('Stop')}
                </button>
              )}
              <div className="flash-retake-group">
                <DawSelect
                  compact
                  ariaLabel={t('Retake mode')}
                  value={retakeMode}
                  onChange={val => {
                    const next = val === 'abc_prefix' ? 'abc_prefix' : 'seconds'
                    setRetakeMode(next)
                    if (next === 'abc_prefix' && !retakeAbcPrefix.trim() && abcDraft.trim()) {
                      setRetakeAbcPrefix(abcDraft)
                    }
                  }}
                  options={[
                    { value: 'seconds', label: t('From seconds') },
                    { value: 'abc_prefix', label: t('From ABC prefix') },
                  ]}
                />
                {retakeMode === 'abc_prefix' ? (
                  <>
                    <textarea
                      className="flash-retake-abc-input"
                      rows={2}
                      aria-label={t('Retake ABC prefix')}
                      placeholder={t('Keep ABC header + prefix bars to rewrite continuation…')}
                      value={retakeAbcPrefix}
                      onChange={event => setRetakeAbcPrefix(event.target.value)}
                    />
                    <button type="button" className="add-layer-small-button" disabled={retaking || submitting || importing} onClick={() => void handleRetake()}>
                      {t('Retake from ABC')}
                    </button>
                  </>
                ) : (
                  <>
                    <input
                      type="text"
                      inputMode="decimal"
                      aria-label={t('Retake from seconds')}
                      value={retakeSeconds}
                      onChange={event => setRetakeSeconds(event.target.value)}
                    />
                    <button type="button" className="add-layer-small-button" disabled={retaking || submitting || importing} onClick={() => void handleRetake()}>
                      {t('Retake from {s}s', { s: retakeSeconds || '0' })}
                    </button>
                  </>
                )}
              </div>
            </div>
          )}
        </div>

        {sessionId && (
          <div className="flash-session-bar">
            <div className="flash-session-progress-meta">
              <span>{t('Session: {id}', { id: sessionId.slice(0, 10) })} ({tStatus(sessionStatus, locale)})</span>
              <span className="mono">
                {renderedSeconds.toFixed(1)}s
                {Number.isFinite(totalSeconds) && totalSeconds > 0 ? ` / ${totalSeconds.toFixed(1)}s` : ''}
              </span>
            </div>
            {(sessionStatus === 'complete' || sessionStatus === 'stopped') && (
              <div className="flash-import-row">
                <input
                  type="text"
                  value={importTrackName}
                  placeholder={t('New track name (optional)')}
                  onChange={event => setImportTrackName(event.target.value)}
                />
                <DawCheckbox
                  checked={splitStems}
                  onChange={next => {
                    setSplitStems(next)
                    if (!next) setExtractVocalMidi(false)
                  }}
                  label={t('Split Stems (Demucs)')}
                />
                <DawCheckbox
                  checked={extractVocalMidi}
                  onChange={next => {
                    setExtractVocalMidi(next)
                    if (next) setSplitStems(true)
                  }}
                  label={t('Extract Vocal → MIDI Track')}
                />
                <button type="button" className="add-layer-commit-button" disabled={importing || retaking || submitting} onClick={() => void handleImport()}>
                  <Scissors size={12} aria-hidden="true" />
                  {importing ? t('Importing…') : t('Import to Arrangement')}
                </button>
              </div>
            )}
          </div>
        )}

        {importedSummary && (
          <div className="flash-import-success">
            <CheckCircle2 size={13} aria-hidden="true" />
            <span>{importedSummary}</span>
          </div>
        )}
        {sessionError && (
          <div className="add-layer-error">
            <AlertTriangle size={13} aria-hidden="true" />
            <span>{sessionError}</span>
          </div>
        )}
      </section>
    </DawModal>
  )
}
