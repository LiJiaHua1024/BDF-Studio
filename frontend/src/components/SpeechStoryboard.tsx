import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type SpeechStoryboardRowPayload } from '../api'
import { useI18n } from '../i18n'
import { isImeComposing } from '../shortcuts'
import { DawDisclosure, DawSelect } from './daw'

export interface SpeechVoiceOption {
  id: string
  label: string
}

interface Props {
  projectId: string
  voices: SpeechVoiceOption[]
  defaultVoice: string
  onRowsChange?: (rows: SpeechStoryboardRowPayload[]) => void
  rowsRef?: React.MutableRefObject<SpeechStoryboardRowPayload[]>
  refreshToken?: number
  expanded?: boolean
  onOpenWideEditor?: () => void
}

const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(max, value))

function readableError(error: unknown): string {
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

function isIntermediateNumericInput(raw: string): boolean {
  const trimmed = raw.trim()
  if (!trimmed) return true
  if (trimmed === '-' || trimmed === '+' || trimmed === '.' || trimmed === '-.' || trimmed === '+.') return true
  if (trimmed === '-0' || trimmed === '-0.') return true
  return /[.\eE+-]$/.test(trimmed)
}

function StoryboardNumericInput(props: {
  ariaLabel: string
  value: number
  min: number
  max: number
  step: number
  integer?: boolean
  unit?: string
  onInvalid?(message: string): void
  onCommit(value: number): void
}) {
  const { t } = useI18n()
  const [draft, setDraft] = useState<string | null>(null)
  const [focused, setFocused] = useState(false)
  const [invalid, setInvalid] = useState(false)
  const startValueRef = useRef<number>(props.value)
  const escapedRef = useRef(false)

  useEffect(() => {
    if (!focused) setDraft(null)
  }, [props.value, focused])

  const normalize = (rawVal: number) => {
    const bounded = clamp(rawVal, props.min, props.max)
    return props.integer ? Math.round(bounded) : bounded
  }

  const inputEl = (
    <input
      aria-label={props.ariaLabel}
      aria-invalid={invalid || undefined}
      type="text"
      inputMode="decimal"
      value={draft ?? String(props.value)}
      onFocus={() => {
        escapedRef.current = false
        startValueRef.current = props.value
        setFocused(true)
        setDraft(String(props.value))
      }}
      onChange={event => {
        const raw = event.target.value
        setDraft(raw)
        if (isIntermediateNumericInput(raw)) {
          setInvalid(false)
          return
        }
        const parsed = Number(raw.trim())
        if (!Number.isFinite(parsed)) {
          setInvalid(true)
          props.onInvalid?.(t('Invalid number for {field}: "{value}"', { field: props.ariaLabel, value: raw.trim() }))
          return
        }
        setInvalid(false)
        props.onInvalid?.('')
        if (parsed >= props.min && parsed <= props.max) {
          props.onCommit(props.integer ? Math.round(parsed) : parsed)
        }
      }}
      onBlur={() => {
        setFocused(false)
        if (escapedRef.current) {
          escapedRef.current = false
          setInvalid(false)
          setDraft(null)
          return
        }
        if (draft !== null) {
          const trimmed = draft.trim()
          if (trimmed !== '') {
            const parsed = Number(trimmed)
            if (Number.isFinite(parsed)) {
              setInvalid(false)
              props.onInvalid?.('')
              props.onCommit(normalize(parsed))
            } else {
              setInvalid(true)
              props.onInvalid?.(t('Invalid number for {field}: "{value}"', { field: props.ariaLabel, value: trimmed }))
            }
          }
        }
        setDraft(null)
      }}
      onKeyDown={event => {
        if (isImeComposing(event.nativeEvent)) return
        if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          escapedRef.current = true
          setInvalid(false)
          props.onInvalid?.('')
          setDraft(null)
          setFocused(false)
          if (startValueRef.current !== props.value) props.onCommit(startValueRef.current)
          event.currentTarget.blur()
          return
        }
        if (event.key === 'Enter') {
          event.currentTarget.blur()
          return
        }
        if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
          event.preventDefault()
          const current = draft !== null && Number.isFinite(Number(draft.trim())) ? Number(draft.trim()) : props.value
          const delta = event.key === 'ArrowUp' ? props.step : -props.step
          const next = normalize(Number((current + delta).toFixed(6)))
          setInvalid(false)
          props.onInvalid?.('')
          setDraft(String(next))
          props.onCommit(next)
        }
      }}
    />
  )
  if (!props.unit) return inputEl
  return (
    <span className="bdf-unit-input">
      {inputEl}
      <span className="bdf-unit-suffix" aria-hidden="true">{props.unit}</span>
    </span>
  )
}

type SaveState = 'idle' | 'saving' | 'saved' | 'draft' | 'error'

/** Multi-row speech storyboard table: per-line voice/speed/pitch/pause, single-line re-render audition, durable per-project state. */
export default function SpeechStoryboard(props: Props) {
  const { t } = useI18n()
  const [rows, setRows] = useState<SpeechStoryboardRowPayload[]>([])
  const [rowKeys, setRowKeys] = useState<string[]>([])
  const nextRowKeyRef = useRef(0)
  const makeRowKeys = (count: number) => Array.from({ length: count }, () => `speech-row-${++nextRowKeyRef.current}`)
  const [script, setScript] = useState('')
  const [error, setError] = useState('')
  const [auditioning, setAuditioning] = useState(-1)
  const [loaded, setLoaded] = useState(false)
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [saveError, setSaveError] = useState('')
  const [draftNotice, setDraftNotice] = useState('')

  const mountedRef = useRef(true)
  const activeProjectIdRef = useRef(props.projectId)
  activeProjectIdRef.current = props.projectId
  const prevProjectIdRef = useRef(props.projectId)

  const audioRef = useRef<HTMLAudioElement | null>(null)
  const objectUrlRef = useRef('')
  const auditionSeqRef = useRef(0)
  const auditioningRef = useRef(-1)

  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pendingSaveRef = useRef<{ projectId: string; rows: SpeechStoryboardRowPayload[]; revision: number } | null>(null)
  const localRevisionRef = useRef(0)
  const lastSavedRevisionRef = useRef(0)
  const inFlightPutCountRef = useRef(0)
  const putSeqRef = useRef(0)
  const getSeqRef = useRef(0)

  const rowsLatest = useRef<SpeechStoryboardRowPayload[]>([])
  const rowsRefProp = useRef(props.rowsRef)
  rowsRefProp.current = props.rowsRef
  const onRowsChangeProp = useRef(props.onRowsChange)
  onRowsChangeProp.current = props.onRowsChange

  const validateDraft = useCallback((candidate: SpeechStoryboardRowPayload[]): { valid: boolean; kind?: 'too_many_speakers' | 'blank_text'; message?: string } => {
    const distinctVoices = new Set(candidate.map(row => row.voice).filter(Boolean))
    if (distinctVoices.size > 4) {
      return {
        valid: false,
        kind: 'too_many_speakers',
        message: t('Speech generation supports at most 4 speakers per storyboard'),
      }
    }
    const blankIndex = candidate.findIndex(row => !row.text.trim())
    if (blankIndex >= 0) {
      return {
        valid: false,
        kind: 'blank_text',
        message: t('Fill in line {index} to save storyboard', { index: blankIndex + 1 }),
      }
    }
    return { valid: true }
  }, [t])

  const projectEpochRef = useRef(0)
  const parseSeqRef = useRef(0)
  const parseRequestSeqRef = useRef(0)
  const executePut = useCallback(async (projectId: string, snapshot: SpeechStoryboardRowPayload[], revision: number) => {
    const epoch = projectEpochRef.current
    const putSeq = ++putSeqRef.current
    inFlightPutCountRef.current += 1
    try {
      await api.speechStoryboardPut(projectId, snapshot)
      if (!mountedRef.current || activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch || putSeq !== putSeqRef.current) return
      lastSavedRevisionRef.current = Math.max(lastSavedRevisionRef.current, revision)
      if (localRevisionRef.current === revision && !pendingSaveRef.current) {
        setSaveState(snapshot.length ? 'saved' : 'idle')
        setSaveError('')
        setError('')
      }
    } catch (exc) {
      if (!mountedRef.current || activeProjectIdRef.current !== projectId || projectEpochRef.current !== epoch || putSeq !== putSeqRef.current || localRevisionRef.current !== revision || Boolean(pendingSaveRef.current)) return
      const msg = readableError(exc)
      setSaveState('error')
      setSaveError(msg)
      setError(msg)
    } finally {
      if (activeProjectIdRef.current === projectId && projectEpochRef.current === epoch) {
        inFlightPutCountRef.current = Math.max(0, inFlightPutCountRef.current - 1)
      }
    }
  }, [])

  const flushPendingSave = useCallback(() => {
    if (saveTimer.current) {
      clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    const pending = pendingSaveRef.current
    pendingSaveRef.current = null
    if (pending) {
      void executePut(pending.projectId, pending.rows, pending.revision)
    }
  }, [executePut])

  const stopAudition = useCallback(() => {
    auditionSeqRef.current += 1
    const audio = audioRef.current
    audioRef.current = null
    if (audio) {
      audio.onended = null
      audio.onerror = null
      audio.pause()
    }
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = ''
    }
    auditioningRef.current = -1
    setAuditioning(-1)
  }, [])

  const publish = useCallback((next: SpeechStoryboardRowPayload[], options?: { immediate?: boolean; nextKeys?: string[] }) => {
    parseSeqRef.current += 1
    const projectId = activeProjectIdRef.current
    const revision = ++localRevisionRef.current
    rowsLatest.current = next
    setRows(next)
    setRowKeys(prev => {
      if (options?.nextKeys && options.nextKeys.length === next.length) return options.nextKeys
      if (prev.length === next.length) return prev
      return makeRowKeys(next.length)
    })
    if (rowsRefProp.current) rowsRefProp.current.current = next
    onRowsChangeProp.current?.(next)

    if (saveTimer.current) {
      clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    pendingSaveRef.current = null

    const validation = validateDraft(next)
    if (!validation.valid) {
      setSaveState('draft')
      setSaveError('')
      setDraftNotice(validation.message || '')
      if (validation.kind === 'too_many_speakers') {
        setError(validation.message || '')
      } else {
        setError('')
      }
      return
    }

    setDraftNotice('')
    setSaveError('')
    setError('')
    setSaveState('saving')
    const snapshot = next.map(row => ({ ...row }))
    if (options?.immediate) {
      void executePut(projectId, snapshot, revision)
      return
    }
    pendingSaveRef.current = { projectId, rows: snapshot, revision }
    saveTimer.current = setTimeout(() => {
      saveTimer.current = null
      const pending = pendingSaveRef.current
      if (!pending || pending.projectId !== projectId || pending.revision !== revision) return
      pendingSaveRef.current = null
      void executePut(pending.projectId, pending.rows, pending.revision)
    }, 600)
  }, [executePut, validateDraft])

  useEffect(() => {
    const projectChanged = prevProjectIdRef.current !== props.projectId
    if (projectChanged) {
      flushPendingSave()
      projectEpochRef.current += 1
      putSeqRef.current += 1
      parseSeqRef.current += 1
      parseRequestSeqRef.current += 1
      setParsing(false)
      prevProjectIdRef.current = props.projectId
      auditionSeqRef.current += 1
      const audio = audioRef.current
      audioRef.current = null
      if (audio) {
        audio.onended = null
        audio.onerror = null
        audio.pause()
      }
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current)
        objectUrlRef.current = ''
      }
      auditioningRef.current = -1
      setAuditioning(-1)

      localRevisionRef.current = 0
      lastSavedRevisionRef.current = 0
      inFlightPutCountRef.current = 0
      rowsLatest.current = []
      setRows([])
      setRowKeys([])
      if (rowsRefProp.current) rowsRefProp.current.current = []
      onRowsChangeProp.current?.([])
      setLoaded(false)
      setError('')
      setSaveError('')
      setDraftNotice('')
      setSaveState('idle')
      setScript('')
    } else if (
      pendingSaveRef.current
      || inFlightPutCountRef.current > 0
      || localRevisionRef.current !== lastSavedRevisionRef.current
    ) {
      return
    }

    let cancelled = false
    const targetProjectId = props.projectId
    const seq = ++getSeqRef.current
    const reqRevision = localRevisionRef.current
    api.speechStoryboardGet(targetProjectId).then(result => {
      if (cancelled || !mountedRef.current) return
      if (activeProjectIdRef.current !== targetProjectId || getSeqRef.current !== seq) return
      if (localRevisionRef.current !== reqRevision || pendingSaveRef.current || inFlightPutCountRef.current > 0) return
      rowsLatest.current = result.rows
      setRows(result.rows)
      setRowKeys(makeRowKeys(result.rows.length))
      if (rowsRefProp.current) rowsRefProp.current.current = result.rows
      onRowsChangeProp.current?.(result.rows)
      setLoaded(true)
      setSaveState(result.rows.length ? 'saved' : 'idle')
      setSaveError('')
      setDraftNotice('')
    }).catch(exc => {
      if (cancelled || !mountedRef.current) return
      if (activeProjectIdRef.current !== targetProjectId || getSeqRef.current !== seq) return
      setLoaded(true)
      setError(readableError(exc))
    })
    return () => { cancelled = true }
  }, [props.projectId, props.refreshToken, flushPendingSave])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      auditionSeqRef.current += 1
      const audio = audioRef.current
      audioRef.current = null
      if (audio) {
        audio.onended = null
        audio.onerror = null
        audio.pause()
      }
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current)
        objectUrlRef.current = ''
      }
      flushPendingSave()
    }
  }, [flushPendingSave])

  const [parsing, setParsing] = useState(false)
  const parseScript = useCallback(async () => {
    if (parsing || !script.trim()) return
    const targetProjectId = props.projectId
    const epoch = projectEpochRef.current
    const parseSeq = ++parseSeqRef.current
    const requestSeq = ++parseRequestSeqRef.current
    setParsing(true)
    setError('')
    try {
      const result = await api.speechParse(targetProjectId, script, props.defaultVoice)
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch || parseSeqRef.current !== parseSeq) return
      publish(result.rows)
    } catch (exc) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch && parseSeqRef.current === parseSeq) {
        setError(readableError(exc))
      }
    } finally {
      if (mountedRef.current && parseRequestSeqRef.current === requestSeq) setParsing(false)
    }
  }, [parsing, props.defaultVoice, props.projectId, publish, script])

  const updateRow = useCallback((index: number, patch: Partial<SpeechStoryboardRowPayload>) => {
    publish(rowsLatest.current.map((row, rowIndex) => rowIndex === index ? { ...row, ...patch } : row))
  }, [publish])

  const addRow = useCallback(() => {
    const last = rowsLatest.current[rowsLatest.current.length - 1]
    const existingVoices = Array.from(new Set(rowsLatest.current.map(row => row.voice).filter(Boolean)))
    const voice = last?.voice
      ? last.voice
      : existingVoices.length >= 4 && !existingVoices.includes(props.defaultVoice)
        ? existingVoices[existingVoices.length - 1]
        : props.defaultVoice
    publish([
      ...rowsLatest.current,
      {
        voice,
        text: '',
        speed: last ? last.speed : 1,
        pitch: last ? last.pitch : 0,
        pause_after_ms: last ? last.pause_after_ms : 160,
      },
    ], { nextKeys: [...rowKeys, `speech-row-${++nextRowKeyRef.current}`] })
  }, [props.defaultVoice, publish, rowKeys])

  const removeRow = useCallback((index: number) => {
    if (auditioningRef.current === index) {
      stopAudition()
    } else if (auditioningRef.current > index) {
      auditioningRef.current -= 1
      setAuditioning(curr => (curr > index ? curr - 1 : curr))
    }
    publish(
      rowsLatest.current.filter((_, rowIndex) => rowIndex !== index),
      { nextKeys: rowKeys.filter((_, rowIndex) => rowIndex !== index) },
    )
  }, [publish, rowKeys, stopAudition])

  const audition = useCallback(async (index: number) => {
    if (auditioningRef.current === index) {
      stopAudition()
      return
    }
    stopAudition()
    const row = rowsLatest.current[index]
    if (!row || !row.text.trim()) return
    const seq = ++auditionSeqRef.current
    const targetProjectId = props.projectId
    setError('')
    auditioningRef.current = index
    setAuditioning(index)
    try {
      const url = await api.speechPreviewLineUrl(targetProjectId, row)
      if (!mountedRef.current || auditionSeqRef.current !== seq || activeProjectIdRef.current !== targetProjectId) {
        if (url) URL.revokeObjectURL(url)
        return
      }
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = url
      const audio = new Audio(url)
      audioRef.current = audio
      audio.onended = () => {
        if (mountedRef.current && auditionSeqRef.current === seq && audioRef.current === audio) {
          stopAudition()
        }
      }
      audio.onerror = () => {
        if (mountedRef.current && auditionSeqRef.current === seq && audioRef.current === audio) {
          stopAudition()
          setError(t('speech line audition failed to decode'))
        }
      }
      await audio.play()
    } catch (exc) {
      if (!mountedRef.current || auditionSeqRef.current !== seq || activeProjectIdRef.current !== targetProjectId) return
      if (exc && typeof exc === 'object' && 'name' in exc && (exc as { name?: string }).name === 'AbortError') return
      stopAudition()
      setError(readableError(exc))
    }
  }, [props.projectId, stopAudition, t])

  return (
    <div className={`speech-storyboard ${props.expanded ? 'is-expanded' : ''}`} data-testid="speech-storyboard">
      <div className="speech-storyboard-toolbar">
        <DawDisclosure className="speech-script-import" summary={t('Import script into table')}>
          <textarea
            className="speech-script-input"
            rows={4}
            maxLength={3000}
            placeholder={t('Example: @zh_CN-huayan-medium 你好，欢迎收听。')}
            value={script}
            onChange={event => setScript(event.target.value)}
          />
          <div className="sound-examples speech-mention-examples">
            {props.voices.slice(0, 4).map(voice => (
              <button type="button" key={voice.id} className="speech-mention-button" onClick={() => setScript(current => `${current}${current && !current.endsWith(' ') ? ' ' : ''}@${voice.id} `)}>{t(voice.label)}</button>
            ))}
          </div>
          <button type="button" className="secondary speech-parse-button" disabled={parsing || !script.trim()} onClick={() => void parseScript()}>{t('Parse into table rows')}</button>
        </DawDisclosure>
        {props.onOpenWideEditor && !props.expanded && (
          <button type="button" className="speech-wide-open-btn" onClick={props.onOpenWideEditor}>{t('Wide editor')}</button>
        )}
      </div>
      {error && <div className="hint speech-storyboard-error" role="alert">{error}</div>}
      <div className="speech-storyboard-rows">
        {rows.map((row, index) => (
          <div className="speech-storyboard-row" key={rowKeys[index] || `fallback-${index}`} data-testid={`speech-row-${index}`}>
            <div className="speech-row-head">
              <span className="speech-row-index">{index + 1}</span>
              <DawSelect
                compact
                selectClassName="speech-row-voice"
                ariaLabel={t('row voice')}
                value={row.voice}
                onChange={value => updateRow(index, { voice: value })}
                options={props.voices.map(voice => ({ value: voice.id, label: t(voice.label) }))}
              />
              <button type="button" className={`speech-row-audition${auditioning === index ? ' active' : ''}`} disabled={!row.text.trim()} title={t('Preview this line')} onClick={() => void audition(index)}>{auditioning === index ? t('Stop') : t('Play')}</button>
              <button type="button" className="danger speech-row-delete" onClick={() => removeRow(index)}>{t('Delete')}</button>
            </div>
            <textarea
              className="speech-row-text"
              rows={props.expanded ? 2 : 2}
              maxLength={1200}
              placeholder={t('spoken text for this line')}
              value={row.text}
              onChange={event => updateRow(index, { text: event.target.value })}
            />
            <div className="speech-row-controls">
              <label>{t('Speed')}
                <StoryboardNumericInput ariaLabel={t('Speed')} min={0.5} max={2} step={0.05} unit="×" value={row.speed} onInvalid={setError} onCommit={speed => updateRow(index, { speed })} />
              </label>
              <label>{t('Pitch')}
                <StoryboardNumericInput ariaLabel={t('Pitch st')} min={-12} max={12} step={1} unit={t('st')} value={row.pitch} onInvalid={setError} onCommit={pitch => updateRow(index, { pitch })} />
              </label>
              <label>{t('Pause')}
                <StoryboardNumericInput ariaLabel={t('Pause ms')} min={0} max={5000} step={20} integer unit="ms" value={row.pause_after_ms} onInvalid={setError} onCommit={pause_after_ms => updateRow(index, { pause_after_ms })} />
              </label>
            </div>
          </div>
        ))}
      </div>
      <div className="speech-storyboard-footer">
        <div className="speech-storyboard-footer-left">
          <button type="button" className="secondary speech-row-add" disabled={rows.length >= 64} onClick={addRow}>{t('Add line')}</button>
          <span className="speech-line-count mono">
            {rows.length ? t('{count} lines', { count: rows.length }) : (loaded ? t('No lines yet') : t('Loading storyboard…'))}
          </span>
        </div>
        {(rows.length > 0 || saveState === 'error' || saveState === 'draft') && (
          <span
            className={`speech-save-indicator is-${saveState}${saveState === 'error' ? ' speech-storyboard-error' : ''}`}
            data-testid="speech-storyboard-status"
            title={saveState === 'error' ? t('Save failed: {error}', { error: saveError }) : undefined}
          >
            <i className="speech-save-dot" aria-hidden="true" />
            <span>
              {saveState === 'error'
                ? t('Save failed: {error}', { error: saveError })
                : saveState === 'draft'
                  ? draftNotice
                  : saveState === 'saving'
                    ? t('Saving')
                    : t('Saved')}
            </span>
          </span>
        )}
      </div>
    </div>
  )
}
