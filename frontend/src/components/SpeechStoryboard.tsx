import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type SpeechStoryboardRowPayload } from '../api'
import { useI18n } from '../i18n'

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
}

const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(max, value))

/** Multi-row speech storyboard table: per-line voice/speed/pitch/pause, single-line re-render audition, durable per-project state. */
export default function SpeechStoryboard(props: Props) {
  const { t } = useI18n()
  const [rows, setRows] = useState<SpeechStoryboardRowPayload[]>([])
  const [script, setScript] = useState('')
  const [error, setError] = useState('')
  const [auditioning, setAuditioning] = useState(-1)
  const [loaded, setLoaded] = useState(false)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const objectUrlRef = useRef('')
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const rowsLatest = useRef<SpeechStoryboardRowPayload[]>([])

  const publish = useCallback((next: SpeechStoryboardRowPayload[]) => {
    rowsLatest.current = next
    setRows(next)
    if (props.rowsRef) props.rowsRef.current = next
    props.onRowsChange?.(next)
    if (saveTimer.current) clearTimeout(saveTimer.current)
    saveTimer.current = setTimeout(() => {
      if (!rowsLatest.current.length) return
      api.speechStoryboardPut(props.projectId, rowsLatest.current).catch(() => {})
    }, 600)
  }, [props])

  useEffect(() => {
    let cancelled = false
    api.speechStoryboardGet(props.projectId).then(result => {
      if (!cancelled && result.rows.length) {
        rowsLatest.current = result.rows
        setRows(result.rows)
        if (props.rowsRef) props.rowsRef.current = result.rows
        props.onRowsChange?.(result.rows)
      }
      if (!cancelled) setLoaded(true)
    }).catch(() => { if (!cancelled) setLoaded(true) })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.projectId, props.refreshToken])

  useEffect(() => () => {
    audioRef.current?.pause()
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
    if (saveTimer.current) clearTimeout(saveTimer.current)
  }, [])

  const stopAudition = useCallback(() => {
    audioRef.current?.pause()
    audioRef.current = null
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
    objectUrlRef.current = ''
    setAuditioning(-1)
  }, [])

  const parseScript = useCallback(async () => {
    if (!script.trim()) return
    setError('')
    try {
      const result = await api.speechParse(props.projectId, script, props.defaultVoice)
      publish(result.rows)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    }
  }, [props.defaultVoice, props.projectId, publish, script])

  const updateRow = useCallback((index: number, patch: Partial<SpeechStoryboardRowPayload>) => {
    publish(rowsLatest.current.map((row, rowIndex) => rowIndex === index ? { ...row, ...patch } : row))
  }, [publish])

  const addRow = useCallback(() => {
    publish([...rowsLatest.current, { voice: props.defaultVoice, text: '', speed: 1, pitch: 0, pause_after_ms: 160 }])
  }, [props.defaultVoice, publish])

  const removeRow = useCallback((index: number) => {
    if (auditioning === index) stopAudition()
    publish(rowsLatest.current.filter((_, rowIndex) => rowIndex !== index))
  }, [auditioning, publish, stopAudition])

  const audition = useCallback(async (index: number) => {
    if (auditioning === index) {
      stopAudition()
      return
    }
    stopAudition()
    const row = rowsLatest.current[index]
    if (!row || !row.text.trim()) return
    setError('')
    setAuditioning(index)
    try {
      const url = await api.speechPreviewLineUrl(props.projectId, row)
      objectUrlRef.current = url
      const audio = new Audio(url)
      audioRef.current = audio
      audio.onended = () => { if (audioRef.current === audio) stopAudition() }
      audio.onerror = () => { if (audioRef.current === audio) { stopAudition(); setError(t('speech line audition failed to decode')) } }
      await audio.play()
    } catch (exc) {
      stopAudition()
      setError(exc instanceof Error ? exc.message : String(exc))
    }
  }, [auditioning, props.projectId, stopAudition, t])

  return (
    <div className="speech-storyboard" data-testid="speech-storyboard">
      <details className="speech-script-import">
        <summary>{t('Import @mention script into the table')}</summary>
        <textarea
          className="speech-script-input"
          rows={4}
          maxLength={3000}
          placeholder={t('Type a script. Example: @en_US-lessac-medium Hello. @zh_CN-huayan-medium 你好。')}
          value={script}
          onChange={event => setScript(event.target.value)}
        />
        <div className="sound-examples speech-mention-examples">
          {props.voices.slice(0, 4).map(voice => (
            <button type="button" key={voice.id} className="speech-mention-button" onClick={() => setScript(current => `${current}${current && !current.endsWith(' ') ? ' ' : ''}@${voice.id} `)}>@{voice.id}</button>
          ))}
        </div>
        <button type="button" className="secondary speech-parse-button" disabled={!script.trim()} onClick={() => void parseScript()}>{t('Parse into table rows')}</button>
      </details>
      {error && <div className="hint speech-storyboard-error" role="alert">{error}</div>}
      <div className="speech-storyboard-rows">
        {rows.map((row, index) => (
          <div className="speech-storyboard-row" key={index} data-testid={`speech-row-${index}`}>
            <div className="speech-row-head">
              <span className="speech-row-index">{index + 1}</span>
              <select
                className="speech-row-voice"
                aria-label={t('row voice')}
                value={row.voice}
                onChange={event => updateRow(index, { voice: event.target.value })}
              >
                {props.voices.map(voice => <option key={voice.id} value={voice.id}>{t(voice.label)}</option>)}
              </select>
              <button type="button" className={`speech-row-audition${auditioning === index ? ' active' : ''}`} disabled={!row.text.trim()} title={t('single-line re-render: synthesize only this row for audition')} onClick={() => void audition(index)}>{auditioning === index ? t('Stop') : t('Play')}</button>
              <button type="button" className="danger speech-row-delete" onClick={() => removeRow(index)}>{t('Delete')}</button>
            </div>
            <textarea
              className="speech-row-text"
              rows={2}
              maxLength={1200}
              placeholder={t('spoken text for this line')}
              value={row.text}
              onChange={event => updateRow(index, { text: event.target.value })}
            />
            <div className="speech-row-controls">
              <label>{t('Speed')}
                <input type="number" min={0.5} max={2} step={0.05} value={row.speed} onChange={event => updateRow(index, { speed: clamp(Number(event.target.value) || 1, 0.5, 2) })} />
              </label>
              <label>{t('Pitch st')}
                <input type="number" min={-12} max={12} step={1} value={row.pitch} onChange={event => updateRow(index, { pitch: clamp(Number(event.target.value) || 0, -12, 12) })} />
              </label>
              <label>{t('Pause ms')}
                <input type="number" min={0} max={5000} step={20} value={row.pause_after_ms} onChange={event => updateRow(index, { pause_after_ms: clamp(Number(event.target.value) || 0, 0, 5000) })} />
              </label>
            </div>
          </div>
        ))}
      </div>
      <div className="speech-storyboard-footer">
        <button type="button" className="secondary speech-row-add" disabled={rows.length >= 64} onClick={addRow}>{t('Add line')}</button>
        <span className="hint-inline">{rows.length ? t('{count} storyboard lines · saved per project', { count: rows.length }) : loaded ? t('No lines yet — import a script or add a line') : t('Loading storyboard…')}</span>
      </div>
    </div>
  )
}
