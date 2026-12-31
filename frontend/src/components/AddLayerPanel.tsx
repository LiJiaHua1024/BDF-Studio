import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, Music4, Play, Square } from 'lucide-react'
import { api, renderFileUrl } from '../api'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import type { Project, RenderJob } from '../types'
import { ADD_LAYER_TYPES, addLayerCandidateCommitted, addLayerSelectionValid, groupAddLayerCandidates, formatAddLayerSeconds, layerTypeLabelKey, validateAddLayerForm, type AddLayerType } from '../addLayer'
import { DawAudioPlayer, DawCheckbox, DawModal, DawProgress, DawSelect } from './daw'

interface Props {
  open: boolean
  project: Project
  jobs: RenderJob[]
  selection: { start: number; end: number }
  loopRangeSeconds?: { start: number; end: number } | null
  selectedClipRangeSeconds?: { start: number; end: number } | null
  projectDurationSeconds?: number
  onSetSelection?(range: { start: number; end: number }): void
  auditionJobId?: string | null
  onClose(): void
  onJobCreated(job: RenderJob): void
  onFlushSave?: () => Promise<boolean>
  onAudition(job: RenderJob): void
  onStopAudition(): void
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

export default function AddLayerPanel(props: Props) {
  const { t } = useI18n()
  const [layerType, setLayerType] = useState<AddLayerType>('backing_vocals')
  const [customInstrument, setCustomInstrument] = useState('')
  const [caption, setCaption] = useState('')
  const [lyrics, setLyrics] = useState('')
  const [candidateCount, setCandidateCount] = useState(2)
  const [useFullProjectContext, setUseFullProjectContext] = useState(true)
  const [generating, setGenerating] = useState(false)
  const [committingJobId, setCommittingJobId] = useState('')
  const [cancelingJobId, setCancelingJobId] = useState('')
  const [formError, setFormError] = useState('')
  const projectIdRef = useRef(props.project.id)
  projectIdRef.current = props.project.id
  const mountedRef = useRef(true)
  const onStopAuditionRef = useRef(props.onStopAudition)
  onStopAuditionRef.current = props.onStopAudition
  const genSeqRef = useRef(0)
  const commitSeqRef = useRef(0)
  const cancelSeqRef = useRef(0)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      onStopAuditionRef.current()
    }
  }, [])

  useEffect(() => {
    genSeqRef.current += 1
    commitSeqRef.current += 1
    cancelSeqRef.current += 1
    setFormError('')
    setGenerating(false)
    setCommittingJobId('')
    setCancelingJobId('')
  }, [props.project.id])

  const selectionStart = Number(props.selection.start)
  const selectionEnd = Number(props.selection.end)
  const selectionSeconds = selectionEnd - selectionStart
  const selectionValid = addLayerSelectionValid(selectionStart, selectionEnd, useFullProjectContext)
  const groups = useMemo(() => groupAddLayerCandidates(props.jobs, props.project.id), [props.jobs, props.project.id])

  const validateForm = (): string => {
    const key = validateAddLayerForm({ layerType, customInstrument, caption, lyrics, selectionStart, selectionEnd, useFullProjectContext })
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
        if (!mountedRef.current) return
        if (projectIdRef.current !== targetProjectId || genSeqRef.current !== seq) return
        if (!ok) {
          setFormError(t('Please save the project before generating.'))
          return
        }
      }
      const response = await api.createAddLayerCandidates(targetProjectId, {
        layer_type: layerType,
        caption: caption.trim(),
        start_s: selectionStart,
        end_s: selectionEnd,
        use_full_project_context: useFullProjectContext,
        candidate_count: candidateCount,
        lyrics: layerType === 'backing_vocals' ? lyrics : '',
        custom_instrument: layerType === 'custom' ? customInstrument.trim() : '',
      })
      if (!mountedRef.current || projectIdRef.current !== targetProjectId || genSeqRef.current !== seq) return
      response.jobs.forEach(job => props.onJobCreated(job))
    } catch (error) {
      if (mountedRef.current && projectIdRef.current === targetProjectId && genSeqRef.current === seq) {
        setFormError(responseErrorMessage(error))
      }
    } finally {
      if (mountedRef.current && projectIdRef.current === targetProjectId && genSeqRef.current === seq) {
        setGenerating(false)
      }
    }
  }

  const commit = async (job: RenderJob) => {
    if (committingJobId) return
    const targetProjectId = props.project.id
    const seq = ++commitSeqRef.current
    setCommittingJobId(job.id)
    setFormError('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) {
        if (mountedRef.current && projectIdRef.current === targetProjectId && commitSeqRef.current === seq) {
          setFormError(t('Please save the project before committing changes.'))
        }
        return
      }
      if (!mountedRef.current || projectIdRef.current !== targetProjectId || commitSeqRef.current !== seq) return
      await api.commitAddLayerCandidate(targetProjectId, job.id)
    } catch (error) {
      if (mountedRef.current && projectIdRef.current === targetProjectId && commitSeqRef.current === seq) {
        setFormError(responseErrorMessage(error))
      }
    } finally {
      if (mountedRef.current && projectIdRef.current === targetProjectId && commitSeqRef.current === seq) {
        setCommittingJobId('')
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
      if (mountedRef.current && projectIdRef.current === targetProjectId && cancelSeqRef.current === seq) {
        setFormError(responseErrorMessage(error))
      }
    } finally {
      if (mountedRef.current && projectIdRef.current === targetProjectId && cancelSeqRef.current === seq) {
        setCancelingJobId('')
      }
    }
  }

  const auditioning = (job: RenderJob) => props.auditionJobId === job.id
  const canAudition = (job: RenderJob) => job.status === 'completed' && Boolean(job.output_path) && !addLayerCandidateCommitted(job, props.project)
  const fullProjectEnd = Math.min(120, Math.max(8, Math.round((props.projectDurationSeconds || 30) * 10) / 10))
  const loopValid = Boolean(props.loopRangeSeconds && props.loopRangeSeconds.end - props.loopRangeSeconds.start >= 1)
  const clipValid = Boolean(props.selectedClipRangeSeconds && props.selectedClipRangeSeconds.end - props.selectedClipRangeSeconds.start >= 1)

  return (
    <DawModal open={props.open} title={t('Add a Layer')} width={680} className="add-layer-modal" onClose={props.onClose}>
      <div className="add-layer-selection-bar" aria-label={t('Arrangement selection')}>
        <div className="add-layer-selection-info">
          <strong>{t('Target range')}</strong>
          <span className="mono" title={t('Supports 1–120s selection')}>{selectionValid ? `${formatAddLayerSeconds(selectionStart)} – ${formatAddLayerSeconds(selectionEnd)} (${formatAddLayerSeconds(selectionSeconds)})` : t('No selection')}</span>
        </div>
        {props.onSetSelection && (
          <div className="add-layer-range-shortcuts">
            <button
              type="button"
              className="add-layer-small-button"
              disabled={!loopValid}
              onClick={() => props.loopRangeSeconds && props.onSetSelection!({ start: props.loopRangeSeconds.start, end: Math.min(props.loopRangeSeconds.start + 120, props.loopRangeSeconds.end) })}
            >
              {t('Use loop range')}
            </button>
            <button
              type="button"
              className="add-layer-small-button"
              disabled={!clipValid}
              onClick={() => props.selectedClipRangeSeconds && props.onSetSelection!({ start: props.selectedClipRangeSeconds.start, end: Math.min(props.selectedClipRangeSeconds.start + 120, props.selectedClipRangeSeconds.end) })}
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

      <section className="add-layer-form-section" aria-label={t('Layer generation settings')}>
        <div className="bdf-form-grid add-layer-form-grid">
          <label htmlFor="add-layer-type">{t('Layer type')}</label>
          <DawSelect
            id="add-layer-type"
            selectClassName="add-layer-type-select"
            ariaLabel={t('Layer type')}
            value={layerType}
            onChange={value => setLayerType(value as AddLayerType)}
            options={ADD_LAYER_TYPES.map(type => ({ value: type, label: t(layerTypeLabelKey(type)) }))}
          />

          {layerType === 'custom' && (
            <>
              <label htmlFor="add-layer-custom-instrument">{t('Custom instrument')}</label>
              <input
                id="add-layer-custom-instrument"
                className="add-layer-custom-input"
                value={customInstrument}
                maxLength={120}
                placeholder={t('e.g. glass harmonica, modular bass, erhu')}
                onChange={event => setCustomInstrument(event.target.value)}
              />
            </>
          )}

          <label htmlFor="add-layer-caption">{t('Styles')}</label>
          <textarea
            id="add-layer-caption"
            className="add-layer-caption-input"
            value={caption}
            maxLength={512}
            rows={3}
            placeholder={t('Describe style, instrumentation, and feel (English tags work best)')}
            onChange={event => setCaption(event.target.value)}
          />

          {layerType === 'backing_vocals' && (
            <>
              <label htmlFor="add-layer-lyrics">{t('Backing reference lyrics')}</label>
              <textarea
                id="add-layer-lyrics"
                className="add-layer-lyrics-input"
                value={lyrics}
                maxLength={4096}
                rows={3}
                placeholder={t('Optional. Blank uses vocal notes overlapping the selection.')}
                onChange={event => setLyrics(event.target.value)}
              />
            </>
          )}

          <label htmlFor="add-layer-candidate-count">{t('Candidates')}</label>
          <DawSelect
            id="add-layer-candidate-count"
            selectClassName="add-layer-count-select"
            ariaLabel={t('Candidates')}
            value={String(candidateCount)}
            onChange={value => setCandidateCount(Number(value))}
            options={[1, 2, 3, 4].map(count => ({ value: String(count), label: count === 1 ? t('1 candidate') : t('{count} candidates', { count }) }))}
          />

          <span>{t('Context')}</span>
          <DawCheckbox
            className="add-layer-context-toggle"
            checked={useFullProjectContext}
            onChange={setUseFullProjectContext}
            label={t('Include full-song context mix')}
          />
        </div>
        {formError && <div className="add-layer-error" role="alert"><AlertTriangle size={13} aria-hidden="true" />{formError}</div>}
        <div className="modal-primary-action-row">
          <button type="button" className="bdf-btn primary add-layer-generate-button" disabled={generating || !selectionValid} onClick={() => void generate()}>
            {generating ? t('Creating candidates…') : candidateCount > 1 ? t('Generate {count} candidates', { count: candidateCount }) : t('Generate candidate')}
          </button>
        </div>
      </section>

      {groups.length > 0 && (
      <section className="add-layer-candidates-section" aria-label={t('Generated candidates')}>
        <div className="add-layer-candidates-heading">
          <Music4 size={14} aria-hidden="true" />
          <strong>{t('Generated candidates')}</strong>
        </div>
        {groups.map(group => (
          <div className="add-layer-group" key={group.groupId} data-group-id={group.groupId}>
            {group.jobs.map(job => {
              const committed = addLayerCandidateCommitted(job, props.project)
              const outputUrl = renderFileUrl(job.output_path)
              const active = auditioning(job)
              const layerLabel = job.music_track === 'custom' ? (job.custom_instrument || t('Layer type Custom')) : t(layerTypeLabelKey(job.music_track || ''))
              return (
                <article className={`add-layer-candidate ${active ? 'auditioning' : ''} ${committed ? 'committed' : ''}`} key={job.id} data-job-id={job.id}>
                  <header className="add-layer-candidate-header">
                    <strong>{t('Candidate {index}', { index: job.candidate_index || 1 })}</strong>
                    <span className="add-layer-candidate-type">{layerLabel}</span>
                    <span className={`add-layer-status add-layer-status-${job.status}`}>{tStatus(job.status)}</span>
                    {committed && <span className="add-layer-committed-pill"><CheckCircle2 size={12} aria-hidden="true" />{t('Committed')}</span>}
                  </header>
                  <div className="add-layer-candidate-meta">
                    <span>{job.use_full_project_context ? t('Full-song context') : t('Selection-only context')}</span>
                    <span>{formatAddLayerSeconds(Number(job.start_s || 0))} – {formatAddLayerSeconds(Number(job.end_s || 0))}</span>
                  </div>
                  {(job.status === 'queued' || job.status === 'running') && (
                    <div className="add-layer-progress-row">
                      <DawProgress value={Math.max(0, Math.min(1, job.progress || 0))} max={1} ariaLabel={t('Candidate generation progress')} />
                      <span>{Math.round((job.progress || 0) * 100)}%</span>
                      <button type="button" className="add-layer-small-button" disabled={cancelingJobId === job.id} onClick={() => void cancel(job)}>{cancelingJobId === job.id ? t('Canceling…') : t('Cancel')}</button>
                    </div>
                  )}
                  {job.status === 'failed' && <div className="add-layer-error"><AlertTriangle size={13} aria-hidden="true" />{formatRuntimeMessage(job.error || job.message) || t('Generation failed')}</div>}
                  {job.status === 'canceled' && <div className="add-layer-muted">{t('Canceled before completion')}</div>}
                  {job.status === 'completed' && (
                    <div className="add-layer-candidate-actions">
                      {outputUrl ? (
                        <DawAudioPlayer
                          className="add-layer-isolated-audio"
                          preload="metadata"
                          fallbackDurationSeconds={Math.max(0, Number(job.end_s || 0) - Number(job.start_s || 0)) || undefined}
                          src={outputUrl}
                          ariaLabel={t('Isolated candidate audio')}
                        />
                      ) : <span className="add-layer-muted">{t('Output audio unavailable')}</span>}
                      <div className="add-layer-action-buttons">
                        <button
                          type="button"
                          className={`add-layer-audition-button ${active ? 'active' : ''}`}
                          disabled={!canAudition(job)}
                          title={committed ? t('Already committed to the arrangement') : t('Audition in place with the project')}
                          onClick={() => active ? props.onStopAudition() : props.onAudition(job)}
                        >
                          {active ? <Square size={12} aria-hidden="true" /> : <Play size={12} aria-hidden="true" />}
                          {active ? t('Stop audition') : t('Audition in place')}
                        </button>
                        <button
                          type="button"
                          className="add-layer-commit-button"
                          disabled={committed || Boolean(committingJobId)}
                          onClick={() => void commit(job)}
                        >
                          {committed ? t('Committed') : committingJobId === job.id ? t('Committing…') : t('Commit to arrangement')}
                        </button>
                      </div>
                    </div>
                  )}
                </article>
              )
            })}
          </div>
        ))}
      </section>
      )}
    </DawModal>
  )
}
