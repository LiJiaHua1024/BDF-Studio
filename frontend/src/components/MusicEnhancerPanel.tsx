import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, GitCompareArrows, Music4, Play, Pause, Square, Wand2 } from 'lucide-react'
import { api, renderFileUrl } from '../api'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import type { Project, RenderJob } from '../types'
import {
  ENHANCER_STYLE_PRESETS,
  enhancerSelectionValid,
  enhancerVersions,
  formatEnhancerSeconds,
  validateEnhancerForm,
} from '../musicEnhancer'
import { EnhancerABPlayer, type ABSide } from '../enhancerAB'
import { DawModal, DawProgress, DawSelect, DawSlider } from './daw'

interface Props {
  open: boolean
  project: Project
  jobs: RenderJob[]
  selection: { start: number; end: number }
  showFlashEntry?: boolean
  loopRangeSeconds?: { start: number; end: number } | null
  selectedClipRangeSeconds?: { start: number; end: number } | null
  projectDurationSeconds?: number
  onSetSelection?(range: { start: number; end: number }): void
  onClose(): void
  onJobCreated(job: RenderJob): void
  onFlushSave?: () => Promise<boolean>
}

function responseErrorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error)
  const match = raw.match(/^\d+:\s*(.*)$/s)
  if (!match) return raw
  try {
    const parsed = JSON.parse(match[1])
    return String(parsed.detail || raw)
  } catch {
    return match[1] || raw
  }
}

interface ABState {
  jobId: string
  player: EnhancerABPlayer
  loading: boolean
  error: string
  playing: boolean
  side: ABSide
  position: number
}

export default function MusicEnhancerPanel(props: Props) {
  const { t } = useI18n()
  const [caption, setCaption] = useState('')
  const [lyrics, setLyrics] = useState('')
  const [consistency, setConsistency] = useState(0.5)
  const [keyOverride, setKeyOverride] = useState('')
  const [musicBackend, setMusicBackend] = useState<'auto' | 'acestep' | 'flash'>('acestep')
  const [generating, setGenerating] = useState(false)
  const [committingKey, setCommittingKey] = useState('')
  const [pendingReplaceJobId, setPendingReplaceJobId] = useState('')
  const [cancelingJobId, setCancelingJobId] = useState('')
  const [formError, setFormError] = useState('')
  const [analysis, setAnalysis] = useState<{ bpm: number; key: string; key_confidence: number; key_source: string } | null>(null)
  const [analysisError, setAnalysisError] = useState('')
  const [abState, setAbState] = useState<ABState | null>(null)
  const audioContextRef = useRef<AudioContext | null>(null)
  const abPlayerRef = useRef<EnhancerABPlayer | null>(null)
  const abJobRef = useRef('')
  const abRequestRef = useRef('')
  const abRequestSeqRef = useRef(0)
  const projectIdRef = useRef(props.project.id)
  projectIdRef.current = props.project.id
  const genSeqRef = useRef(0)
  const commitSeqRef = useRef(0)
  const cancelSeqRef = useRef(0)
  const disposePlayer = () => {
    abRequestSeqRef.current += 1
    abPlayerRef.current?.dispose()
    abPlayerRef.current = null
    abJobRef.current = ''
    abRequestRef.current = ''
    if (audioContextRef.current) {
      const ctx = audioContextRef.current
      audioContextRef.current = null
      if (ctx.state !== 'closed') {
        ctx.close().catch(() => {})
      }
    }
    setAbState(null)
  }

  useEffect(() => {
    genSeqRef.current += 1
    commitSeqRef.current += 1
    cancelSeqRef.current += 1
    disposePlayer()
    setGenerating(false)
    setCommittingKey('')
    setCancelingJobId('')
    setPendingReplaceJobId('')
    setFormError('')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.project.id])

  const selectionStart = Number(props.selection.start)
  const selectionEnd = Number(props.selection.end)
  const selectionSeconds = selectionEnd - selectionStart
  const selectionValid = enhancerSelectionValid(selectionStart, selectionEnd)
  const versions = useMemo(() => enhancerVersions(props.jobs, props.project), [props.jobs, props.project])

  // Read-only analysis preview so the panel truthfully shows what generation
  // would inject before the user spends GPU time. Debounced because the
  // arrangement selection updates on every pointer move during an Alt-drag,
  // and each analysis renders the selection mixture offline.
  useEffect(() => {
    if (!props.open || !selectionValid) {
      setAnalysis(null)
      setAnalysisError('')
      return
    }
    let stale = false
    setAnalysis(null)
    setAnalysisError('')
    const timer = window.setTimeout(() => {
      void (async () => {
        if (props.onFlushSave) {
          const ok = await props.onFlushSave()
          if (stale) return
          if (!ok) {
            setAnalysis(null)
            setAnalysisError(t('Please save the project before generating.'))
            return
          }
        }
        api.analyzeMusicEnhancement(props.project.id, { startS: selectionStart, endS: selectionEnd })
          .then(result => {
            if (!stale) {
              setAnalysis(result)
              setAnalysisError('')
            }
          })
          .catch(error => {
            if (!stale) {
              setAnalysis(null)
              setAnalysisError(responseErrorMessage(error))
            }
          })
      })()
    }, 350)
    return () => { stale = true; window.clearTimeout(timer) }
  }, [props.open, props.project.id, selectionStart, selectionEnd, selectionValid])

  // Position ticker for the comparison player.
  useEffect(() => {
    if (!abState?.playing) return
    const timer = window.setInterval(() => {
      const player = abPlayerRef.current
      if (!player) return
      setAbState(current => current ? { ...current, position: player.positionSeconds() } : current)
    }, 120)
    return () => window.clearInterval(timer)
  }, [abState?.playing])

  // Closing the panel must never leave a hidden comparison source running.
  useEffect(() => {
    if (!props.open) {
      disposePlayer()
      setPendingReplaceJobId('')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.open])
  useEffect(() => () => disposePlayer(), [])

  const validateForm = (): string => {
    const key = validateEnhancerForm({ caption, lyrics, consistency, keyOverride, selectionStart, selectionEnd })
    return key ? t(key) : ''
  }

  const generate = async () => {
    const validation = validateForm()
    if (validation) {
      setFormError(validation)
      return
    }
    const targetProjectId = props.project.id
    const seq = ++genSeqRef.current
    setGenerating(true)
    setFormError('')
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (projectIdRef.current !== targetProjectId || genSeqRef.current !== seq) return
        if (!ok) {
          setFormError(t('Please save the project before generating.'))
          return
        }
      }
      const job = await api.musicEnhance(targetProjectId, { startS: selectionStart, endS: selectionEnd }, caption.trim(), lyrics, consistency, keyOverride.trim(), musicBackend)
      if (projectIdRef.current !== targetProjectId || genSeqRef.current !== seq) return
      props.onJobCreated(job)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && genSeqRef.current === seq) {
        setFormError(responseErrorMessage(error))
      }
    } finally {
      if (projectIdRef.current === targetProjectId && genSeqRef.current === seq) {
        setGenerating(false)
      }
    }
  }

  const snapshotRemovalSummary = (job: RenderJob): { vocalNotes: number; clips: number } => {
    const snap = job.enhance_source_snapshot
    if (!snap) return { vocalNotes: 0, clips: 0 }
    const vocalNotes = Object.values(snap.vocal_notes || {}).reduce(
      (sum, ids) => sum + (Array.isArray(ids) ? ids.length : 0),
      0,
    )
    const clips =
      (snap.audio_clip_ids?.length || 0) +
      (snap.midi_clip_ids?.length || 0) +
      (snap.chord_clip_ids?.length || 0)
    return { vocalNotes, clips }
  }

  const commit = async (job: RenderJob, placement: 'new_track' | 'replace') => {
    if (committingKey) return
    const targetProjectId = props.project.id
    const seq = ++commitSeqRef.current
    setCommittingKey(`${job.id}:${placement}`)
    setFormError('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) {
        if (projectIdRef.current === targetProjectId && commitSeqRef.current === seq) {
          setFormError(t('Please save the project before committing changes.'))
        }
        return
      }
      if (projectIdRef.current !== targetProjectId || commitSeqRef.current !== seq) return
      await api.commitEnhancement(targetProjectId, job.id, placement)
      if (projectIdRef.current !== targetProjectId || commitSeqRef.current !== seq) return
      setPendingReplaceJobId('')
    } catch (error) {
      if (projectIdRef.current === targetProjectId && commitSeqRef.current === seq) {
        setFormError(responseErrorMessage(error))
      }
    } finally {
      if (projectIdRef.current === targetProjectId && commitSeqRef.current === seq) {
        setCommittingKey('')
      }
    }
  }

  const cancel = async (job: RenderJob) => {
    if (cancelingJobId) return
    const targetProjectId = props.project.id
    const seq = ++cancelSeqRef.current
    setCancelingJobId(job.id)
    setFormError('')
    try {
      await api.cancelJob(job.id)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && cancelSeqRef.current === seq) {
        setFormError(responseErrorMessage(error))
      }
    } finally {
      if (projectIdRef.current === targetProjectId && cancelSeqRef.current === seq) {
        setCancelingJobId('')
      }
    }
  }

  const startCompare = async (job: RenderJob) => {
    setFormError('')
    if (abJobRef.current === job.id && abPlayerRef.current) {
      const player = abPlayerRef.current
      if (player.isPlaying) {
        player.pause()
        setAbState(current => current ? { ...current, playing: false } : current)
      } else {
        player.play()
        setAbState(current => current ? { ...current, playing: true } : current)
      }
      return
    }
    disposePlayer()
    const sourceUrl = renderFileUrl(job.source_audio)
    const outputUrl = renderFileUrl(job.output_path)
    if (!sourceUrl || !outputUrl) {
      setFormError(t('Enhancement audio is unavailable for comparison'))
      return
    }
    setAbState({ jobId: job.id, player: null as unknown as EnhancerABPlayer, loading: true, error: '', playing: false, side: 'B', position: 0 })
    const seq = ++abRequestSeqRef.current
    abRequestRef.current = job.id
    try {
      if (!audioContextRef.current || audioContextRef.current.state === 'closed') {
        const AudioContextClass = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
        audioContextRef.current = new AudioContextClass()
      }
      const player = await EnhancerABPlayer.load(audioContextRef.current, sourceUrl, outputUrl)
      if (abRequestSeqRef.current !== seq || abRequestRef.current !== job.id) {
        // A newer comparison request or close superseded this load.
        player.dispose()
        return
      }
      abPlayerRef.current = player
      abJobRef.current = job.id
      player.play(0)
      setAbState({ jobId: job.id, player, loading: false, error: '', playing: true, side: 'B', position: 0 })
    } catch (error) {
      if (abRequestSeqRef.current === seq && abRequestRef.current === job.id) {
        disposePlayer()
        setFormError(responseErrorMessage(error))
      }
    }
  }

  const stopCompare = () => {
    disposePlayer()
  }

  const switchSide = (side: ABSide) => {
    const player = abPlayerRef.current
    if (!player) return
    player.setSide(side)
    setAbState(current => current ? { ...current, side } : current)
  }

  const seekCompare = (seconds: number) => {
    const player = abPlayerRef.current
    if (!player) return
    player.seek(seconds)
    setAbState(current => current ? { ...current, position: seconds } : current)
  }

  const enhancerJobIds = useMemo(() => new Set(versions.map(version => version.job.id)), [versions])
  // If the auditioned job disappears (project switch), stop comparing.
  useEffect(() => {
    const activeJobId = abJobRef.current || abRequestRef.current
    if (activeJobId && !enhancerJobIds.has(activeJobId)) disposePlayer()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enhancerJobIds])

  const fullProjectEnd = Math.min(180, Math.max(8, Math.round((props.projectDurationSeconds || 30) * 10) / 10))
  const loopValid = Boolean(props.loopRangeSeconds && props.loopRangeSeconds.end - props.loopRangeSeconds.start >= 1)
  const clipValid = Boolean(props.selectedClipRangeSeconds && props.selectedClipRangeSeconds.end - props.selectedClipRangeSeconds.start >= 1)

  return (
    <DawModal open={props.open} title={t('Music Enhancer')} width={700} className="music-enhancer-modal" onClose={props.onClose}>
      <div className="add-layer-selection-bar" aria-label={t('Arrangement selection')}>
        <div className="add-layer-selection-info">
          <strong>{t('Target range')}</strong>
          <span className="mono" title={t('Supports 1–180s selection')}>{selectionValid ? `${formatEnhancerSeconds(selectionStart)} – ${formatEnhancerSeconds(selectionEnd)} (${formatEnhancerSeconds(selectionSeconds)})` : t('No selection')}</span>
        </div>
        {props.onSetSelection && (
          <div className="add-layer-range-shortcuts">
            <button
              type="button"
              className="add-layer-small-button"
              disabled={!loopValid}
              onClick={() => props.loopRangeSeconds && props.onSetSelection!({ start: props.loopRangeSeconds.start, end: Math.min(props.loopRangeSeconds.start + 180, props.loopRangeSeconds.end) })}
            >
              {t('Use loop range')}
            </button>
            <button
              type="button"
              className="add-layer-small-button"
              disabled={!clipValid}
              onClick={() => props.selectedClipRangeSeconds && props.onSetSelection!({ start: props.selectedClipRangeSeconds.start, end: Math.min(props.selectedClipRangeSeconds.start + 180, props.selectedClipRangeSeconds.end) })}
            >
              {t('Use selected clip')}
            </button>
            <button
              type="button"
              className="add-layer-small-button"
              onClick={() => props.onSetSelection!({ start: 0, end: fullProjectEnd })}
            >
              {t('Use full project')}
            </button>
          </div>
        )}
      </div>

      <section className="add-layer-form-section" aria-label={t('Enhancement settings')}>
        <div className="bdf-form-grid enhancer-form-grid">
          {props.showFlashEntry && (
            <>
              <label htmlFor="enhancer-backend">{t('Enhancement backend')}</label>
              <div>
                <DawSelect
                  id="enhancer-backend"
                  selectClassName="enhancer-key-input"
                  ariaLabel={t('Enhancement backend')}
                  value={musicBackend}
                  onChange={value => setMusicBackend((value === 'flash' || value === 'auto') ? value : 'acestep')}
                  options={[
                    { value: 'acestep', label: t('ACE-Step 1.5 (audio cover)') },
                    { value: 'flash', label: t('ACE Music v1 Flash (ABC / prompt rearrange)') },
                  ]}
                />
              </div>
            </>
          )}

          <label htmlFor="enhancer-caption">{t('Target style')}</label>
          <div>
            <textarea
              id="enhancer-caption"
              className="enhancer-caption-input"
              value={caption}
              rows={2}
              placeholder={t('Describe target style and production feel (English tags work best)')}
              onChange={event => setCaption(event.target.value)}
            />
            <div className="enhancer-preset-row">
              {ENHANCER_STYLE_PRESETS.map(preset => (
                <button key={preset.key} type="button" className="enhancer-preset-chip" onClick={() => setCaption(preset.caption)}>{t(preset.key)}</button>
              ))}
            </div>
          </div>

          <label htmlFor="enhancer-consistency">{t('Original similarity')}</label>
          <div>
            <DawSlider
              id="enhancer-consistency"
              inputClassName="enhancer-consistency-slider"
              ariaLabel={t('Original similarity')}
              min={0}
              max={1}
              step={0.05}
              defaultValue={0.5}
              value={consistency}
              showValue={false}
              onChange={setConsistency}
            />
            <div className="enhancer-consistency-labels">
              <span>{t('Strongest transformation')}</span>
              <span className="hint-inline mono">{Math.round(consistency * 100)}%</span>
              <span>{t('Closest to original')}</span>
            </div>
          </div>

          <label htmlFor="enhancer-key">{t('Key override')}</label>
          <div>
            <input
              id="enhancer-key"
              className="enhancer-key-input"
              value={keyOverride}
              placeholder={analysis?.key ? t('Auto: {key}', { key: analysis.key }) : t('Leave blank to auto-detect key')}
              onChange={event => setKeyOverride(event.target.value)}
            />
            {(analysis || analysisError || selectionValid) && (
              <div className="hint enhancer-analysis-line" data-testid="enhancer-analysis">
                {analysis
                  ? analysis.key
                    ? t('Detected {key} ({confidence}%) / {bpm} BPM', { key: analysis.key, confidence: Math.round(analysis.key_confidence * 100), bpm: analysis.bpm })
                    : t('Project {bpm} BPM (auto key)', { bpm: analysis.bpm })
                  : analysisError
                    ? <span className="add-layer-warning"><AlertTriangle size={12} aria-hidden="true" />{t('Analysis failed: {error}', { error: analysisError })}</span>
                    : t('Analyzing selection…')}
              </div>
            )}
          </div>

          <label htmlFor="enhancer-lyrics">{t('Lyrics guidance')}</label>
          <textarea
            id="enhancer-lyrics"
            className="enhancer-lyrics-input"
            value={lyrics}
            maxLength={4096}
            rows={2}
            placeholder={t('Leave blank for instrumental enhancement')}
            onChange={event => setLyrics(event.target.value)}
          />
        </div>
        {formError && <div className="add-layer-error" role="alert"><AlertTriangle size={13} aria-hidden="true" />{formError}</div>}
        <div className="modal-primary-action-row">
          <button type="button" className="bdf-btn primary enhancer-generate-button" disabled={generating || !selectionValid} onClick={() => void generate()}>
            {generating ? t('Creating enhancement…') : t('Generate enhancement')}
          </button>
        </div>
      </section>

      {versions.length > 0 && (
      <section className="add-layer-candidates-section" aria-label={t('Enhancement versions')}>
        <div className="add-layer-candidates-heading">
          <Music4 size={14} aria-hidden="true" />
          <strong>{t('Enhancement versions')}</strong>
        </div>
        {versions.map(({ job, committed }) => {
          const comparing = abState?.jobId === job.id
          const rangeText = `${formatEnhancerSeconds(Number(job.start_s || 0))} – ${formatEnhancerSeconds(Number(job.end_s || 0))}`
          return (
            <article className={`add-layer-candidate enhancer-version ${comparing ? 'auditioning' : ''} ${committed ? 'committed' : ''}`} key={job.id} data-job-id={job.id}>
              <header className="add-layer-candidate-header">
                <strong>{t('Version {time}', { time: new Date((job.created_at || 0) * 1000).toLocaleTimeString() })}</strong>
                <span className={`add-layer-status add-layer-status-${job.status}`}>{tStatus(job.status)}</span>
                {committed && <span className="add-layer-committed-pill"><CheckCircle2 size={12} aria-hidden="true" />{t('Placed')}</span>}
              </header>
              <div className="add-layer-candidate-meta enhancer-version-meta">
                <span>{rangeText}</span>
                {job.enhance_bpm ? <span>{t('{bpm} BPM', { bpm: job.enhance_bpm })}</span> : null}
                {job.enhance_key ? <span>{t('key {key}{source}', { key: job.enhance_key, source: job.enhance_key_source === 'user' ? '*' : '' })}</span> : null}
                <span className="enhancer-version-caption" title={job.caption}>{job.caption}</span>
                <span>{t('{percent}% consistency', { percent: Math.round((job.cover_strength ?? 1) * 100) })}</span>
              </div>
              {(job.status === 'queued' || job.status === 'running') && (
                <div className="add-layer-progress-row">
                  <DawProgress value={Math.max(0, Math.min(1, job.progress || 0))} max={1} ariaLabel={t('Enhancement progress')} />
                  <span>{Math.round((job.progress || 0) * 100)}%</span>
                  <button type="button" className="add-layer-small-button" disabled={cancelingJobId === job.id} onClick={() => void cancel(job)}>{cancelingJobId === job.id ? t('Canceling…') : t('Cancel')}</button>
                </div>
              )}
              {job.status === 'failed' && <div className="add-layer-error"><AlertTriangle size={13} aria-hidden="true" />{formatRuntimeMessage(job.error || job.message) || t('Generation failed')}</div>}
              {job.status === 'canceled' && <div className="add-layer-muted">{t('Canceled before completion')}</div>}
              {job.status === 'completed' && (
                <div className="enhancer-version-actions">
                  <div className="enhancer-compare-row">
                    {!comparing || !abState || abState.loading ? (
                      <button
                        type="button"
                        className="enhancer-compare-button"
                        disabled={Boolean(abState?.loading)}
                        title={t('Load synchronized source/enhanced comparison')}
                        onClick={() => void startCompare(job)}
                      >
                        <GitCompareArrows size={12} aria-hidden="true" />
                        {abState?.loading && abState.jobId === job.id ? t('Loading comparison…') : t('Compare A/B')}
                      </button>
                    ) : (
                      <div className="enhancer-ab-player" data-testid="enhancer-ab-player">
                        <button
                          type="button"
                          className="enhancer-ab-transport"
                          aria-label={abState.playing ? t('Pause comparison') : t('Play comparison')}
                          onClick={() => void startCompare(job)}
                        >
                          {abState.playing ? <Pause size={12} aria-hidden="true" /> : <Play size={12} aria-hidden="true" />}
                        </button>
                        <div className="enhancer-ab-toggle" role="group" aria-label={t('A/B source toggle')}>
                          <button type="button" className={`enhancer-ab-side enhancer-ab-a ${abState.side === 'A' ? 'active' : ''}`} onClick={() => switchSide('A')}>{t('A Original')}</button>
                          <button type="button" className={`enhancer-ab-side enhancer-ab-b ${abState.side === 'B' ? 'active' : ''}`} onClick={() => switchSide('B')}>{t('B Enhanced')}</button>
                        </div>
                        <DawSlider
                          className="enhancer-ab-seek"
                          inputClassName="enhancer-ab-seek"
                          min={0}
                          max={abState.player?.loopDuration || selectionSeconds || 1}
                          step={0.01}
                          value={Math.min(abState.position, abState.player?.loopDuration || 1)}
                          ariaLabel={t('Comparison position')}
                          showValue={false}
                          onChange={seekCompare}
                        />
                        <span className="enhancer-ab-position">{abState.position.toFixed(1)}s</span>
                        <button type="button" className="enhancer-ab-stop" aria-label={t('Stop comparison')} onClick={stopCompare}>
                          <Square size={12} aria-hidden="true" />
                        </button>
                      </div>
                    )}
                  </div>
                  <div className="add-layer-action-buttons enhancer-place-buttons">
                    <button
                      type="button"
                      className="add-layer-commit-button enhancer-place-new-track enhancer-place-new-track-primary"
                      disabled={committed || Boolean(committingKey)}
                      title={t('Place the enhanced mixture on a fresh comparison track at the selection start; the original arrangement is untouched')}
                      onClick={() => void commit(job, 'new_track')}
                    >
                      {committed ? t('Placed') : committingKey === `${job.id}:new_track` ? t('Placing…') : t('Place as new track')}
                    </button>
                    <button
                      type="button"
                      className="add-layer-commit-button enhancer-place-replace"
                      disabled={committed || Boolean(committingKey)}
                      title={t('Replace the original selection content with the enhanced mixture in one undoable step')}
                      onClick={() => {
                        setFormError('')
                        setPendingReplaceJobId(current => (current === job.id ? '' : job.id))
                      }}
                    >
                      <Wand2 size={12} aria-hidden="true" />
                      {committingKey === `${job.id}:replace` ? t('Replacing…') : t('Replace selection')}
                    </button>
                  </div>
                  {pendingReplaceJobId === job.id && !committed ? (() => {
                    const counts = snapshotRemovalSummary(job)
                    const summaryText = counts.vocalNotes || counts.clips
                      ? t('Destructive in-place replacement will delete {notes} vocal notes and {clips} audio/MIDI/chord clips inside the selection (undoable).', {
                        notes: counts.vocalNotes,
                        clips: counts.clips,
                      })
                      : t('Destructive in-place replacement removes all contributing notes and clips inside the selection (undoable).')
                    return (
                      <div className="enhancer-replace-confirm-banner" role="alert">
                        <div className="enhancer-replace-confirm-text">
                          <AlertTriangle size={13} aria-hidden="true" />
                          <span>{summaryText}</span>
                        </div>
                        <div className="enhancer-replace-confirm-actions">
                          <button
                            type="button"
                            className="add-layer-commit-button enhancer-place-replace-confirm"
                            disabled={Boolean(committingKey)}
                            onClick={() => void commit(job, 'replace')}
                          >
                            {committingKey === `${job.id}:replace` ? t('Replacing…') : t('Confirm replace')}
                          </button>
                          <button
                            type="button"
                            className="enhancer-place-replace-cancel"
                            disabled={Boolean(committingKey)}
                            onClick={() => setPendingReplaceJobId('')}
                          >
                            {t('Cancel')}
                          </button>
                        </div>
                      </div>
                    )
                  })() : null}
                </div>
              )}
            </article>
          )
        })}
      </section>
      )}
    </DawModal>
  )
}
