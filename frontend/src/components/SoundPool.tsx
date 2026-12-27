import { useCallback, useEffect, useRef, useState } from 'react'
import { MoreHorizontal } from 'lucide-react'
import { api } from '../api'
import type { Project, SoundPoolEntry } from '../types'
import { useI18n } from '../i18n'
import { isImeComposing } from '../shortcuts'
import { dawConfirm } from './daw'

interface Props {
  project: Project
  playheadTicks: number
  selectionStartTicks?: number | null
  selectedAudioTrackId?: string
  refreshToken?: number
  onFlushSave?: () => Promise<boolean>
}

/** Durable local Sound Generator history pool: real audition, exact-tick reuse, drag source. */
export default function SoundPool(props: Props) {
  const { t } = useI18n()
  const [entries, setEntries] = useState<SoundPoolEntry[]>([])
  const [error, setError] = useState('')
  const [playingId, setPlayingId] = useState('')
  const [renamingId, setRenamingId] = useState('')
  const [renameValue, setRenameValue] = useState('')
  const [menuEntryId, setMenuEntryId] = useState('')
  const [busyKey, setBusyKey] = useState('')
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const mountedRef = useRef(true)
  const activeProjectIdRef = useRef(props.project.id)
  activeProjectIdRef.current = props.project.id
  const prevProjectIdRef = useRef(props.project.id)
  const refreshSeqRef = useRef(0)
  const auditionSeqRef = useRef(0)
  const playingIdRef = useRef('')

  const stopAudition = useCallback(() => {
    auditionSeqRef.current += 1
    const audio = audioRef.current
    audioRef.current = null
    if (audio) {
      audio.onended = null
      audio.onerror = null
      audio.pause()
    }
    playingIdRef.current = ''
    setPlayingId('')
  }, [])

  const refresh = useCallback((projectId = props.project.id) => {
    const seq = ++refreshSeqRef.current
    api.listSoundPool(projectId)
      .then(result => {
        if (!mountedRef.current || activeProjectIdRef.current !== projectId || refreshSeqRef.current !== seq) return
        setEntries(result.entries)
        setError('')
      })
      .catch(exc => {
        if (!mountedRef.current || activeProjectIdRef.current !== projectId || refreshSeqRef.current !== seq) return
        setError(exc instanceof Error ? exc.message : String(exc))
      })
  }, [props.project.id])

  const actionSeqRef = useRef(0)
  const renameSeqRef = useRef(0)
  useEffect(() => {
    if (prevProjectIdRef.current !== props.project.id) {
      prevProjectIdRef.current = props.project.id
      actionSeqRef.current += 1
      renameSeqRef.current += 1
      setEntries([])
      setError('')
      setRenamingId('')
      setRenameValue('')
      setBusyKey('')
      stopAudition()
    }
    refresh(props.project.id)
  }, [props.project.id, props.refreshToken, refresh, stopAudition])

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
    }
  }, [])

  const audition = useCallback((entry: SoundPoolEntry) => {
    if (playingIdRef.current === entry.id) {
      stopAudition()
      return
    }
    stopAudition()
    const seq = ++auditionSeqRef.current
    const projectId = props.project.id
    setError('')
    const audio = new Audio(api.soundPoolAudioUrl(projectId, entry.id))
    audioRef.current = audio
    playingIdRef.current = entry.id
    setPlayingId(entry.id)
    audio.onended = () => {
      if (mountedRef.current && auditionSeqRef.current === seq && audioRef.current === audio) {
        stopAudition()
      }
    }
    audio.onerror = () => {
      if (mountedRef.current && auditionSeqRef.current === seq && audioRef.current === audio) {
        stopAudition()
        setError(t('pool audio could not be decoded by this browser'))
      }
    }
    void audio.play().catch(err => {
      if (!mountedRef.current || auditionSeqRef.current !== seq || audioRef.current !== audio) return
      if (err && typeof err === 'object' && 'name' in err && (err as { name?: string }).name === 'AbortError') return
      stopAudition()
      setError(t('pool audio playback was blocked or failed'))
    })
  }, [props.project.id, stopAudition, t])

  const place = useCallback(async (entry: SoundPoolEntry) => {
    if (busyKey) return
    const projectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusyKey(`place-${entry.id}`)
    setError('')
    try {
      if (props.onFlushSave) {
        const ok = await props.onFlushSave()
        if (!mountedRef.current || activeProjectIdRef.current !== projectId || actionSeqRef.current !== seq) return
        if (!ok) {
          setError(t('Please save the project before saving or inserting samples.'))
          return
        }
      }
      const startTicks = Math.max(0, Math.round(props.selectionStartTicks ?? props.playheadTicks))
      await api.placeSoundPoolEntry(projectId, entry.id, startTicks, props.selectedAudioTrackId || undefined)
    } catch (exc) {
      if (mountedRef.current && activeProjectIdRef.current === projectId && actionSeqRef.current === seq) {
        setError(exc instanceof Error ? exc.message : String(exc))
      }
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === projectId && actionSeqRef.current === seq) {
        setBusyKey('')
      }
    }
  }, [busyKey, props.onFlushSave, props.playheadTicks, props.project.id, props.selectedAudioTrackId, props.selectionStartTicks, t])

  const renameCommittedRef = useRef<string>('')
  const commitRename = useCallback(async (entry: SoundPoolEntry) => {
    if (renameCommittedRef.current === entry.id) return
    renameCommittedRef.current = entry.id
    const name = renameValue.trim().slice(0, 120)
    setRenamingId('')
    if (!name || name === entry.name) return
    const projectId = props.project.id
    const seq = ++renameSeqRef.current
    try {
      await api.renameSoundPoolEntry(projectId, entry.id, name)
      if (mountedRef.current && activeProjectIdRef.current === projectId && renameSeqRef.current === seq) {
        refresh(projectId)
      }
    } catch (exc) {
      if (mountedRef.current && activeProjectIdRef.current === projectId && renameSeqRef.current === seq) {
        setError(exc instanceof Error ? exc.message : String(exc))
      }
    }
  }, [props.project.id, refresh, renameValue])

  const remove = useCallback(async (entry: SoundPoolEntry) => {
    if (busyKey) return
    if (!await dawConfirm(t('Delete sound "{name}" from history pool?', { name: entry.name }), { danger: true })) return
    const projectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusyKey(`delete-${entry.id}`)
    setError('')
    try {
      if (playingIdRef.current === entry.id) stopAudition()
      await api.deleteSoundPoolEntry(projectId, entry.id)
      if (mountedRef.current && activeProjectIdRef.current === projectId && actionSeqRef.current === seq) {
        refresh(projectId)
      }
    } catch (exc) {
      if (mountedRef.current && activeProjectIdRef.current === projectId && actionSeqRef.current === seq) {
        setError(exc instanceof Error ? exc.message : String(exc))
      }
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === projectId && actionSeqRef.current === seq) {
        setBusyKey('')
      }
    }
  }, [busyKey, props.project.id, refresh, stopAudition, t])

  return (
    <div className="sound-pool" data-testid="sound-pool">
      <div className="panel-title">{t('Sound history pool')}</div>
      {error && <div className="hint sound-pool-error" role="alert">{error}</div>}
      <div className="sound-pool-list">
        {entries.map(entry => (
          <div
            className="sound-pool-row"
            key={entry.id}
            draggable
            data-testid={`sound-pool-row-${entry.id}`}
            onDragStart={event => {
              event.dataTransfer.setData('application/x-bdf-studio-soundpool', entry.id)
              event.dataTransfer.effectAllowed = 'copy'
            }}
            title={t('Drag into the arrangement to place')}
          >
            <div className="sound-pool-summary">
              {renamingId === entry.id ? (
                <input
                  className="sound-pool-rename-input"
                  autoFocus
                  maxLength={120}
                  value={renameValue}
                  onChange={event => setRenameValue(event.target.value)}
                  onBlur={() => void commitRename(entry)}
                  onKeyDown={event => {
                    if (isImeComposing(event)) return
                    if (event.key === 'Enter') { event.preventDefault(); void commitRename(entry) }
                    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); renameCommittedRef.current = entry.id; setRenamingId('') }
                  }}
                />
              ) : (
                <strong onDoubleClick={() => { renameCommittedRef.current = ''; setRenamingId(entry.id); setRenameValue(entry.name) }}>{entry.name}</strong>
              )}
              <span className="sound-pool-meta-tags">
                <span className="mono">{entry.duration_seconds.toFixed(1)}s</span>
                {entry.loop_ready && <span>{t('Loop {beats} beats', { beats: entry.loop_beats })}</span>}
                {entry.pitch !== 0 && <span className="mono">{entry.pitch > 0 ? `+${entry.pitch}` : entry.pitch} {t('st')}</span>}
                {entry.reference_used && <span>{t('Ref')}</span>}
              </span>
            </div>
            <div className="sound-pool-row-actions">
              <button type="button" className={`sound-pool-audition ${playingId === entry.id ? 'active' : ''}`} onClick={() => audition(entry)}>{playingId === entry.id ? t('Stop') : t('Play')}</button>
              <button type="button" className="sound-pool-place" disabled={busyKey === `place-${entry.id}`} onClick={() => void place(entry)}>{t('Use')}</button>
              <div className="sound-pool-more-wrap">
                <button
                  type="button"
                  className="sound-pool-more-btn"
                  aria-label={t('More actions')}
                  aria-expanded={menuEntryId === entry.id}
                  onClick={() => setMenuEntryId(cur => (cur === entry.id ? '' : entry.id))}
                >
                  <MoreHorizontal size={13} aria-hidden="true" />
                </button>
                {menuEntryId === entry.id && (
                  <div className="sound-pool-more-menu" role="menu">
                    <button type="button" role="menuitem" className="sound-pool-rename" disabled={Boolean(busyKey)} onClick={() => { setMenuEntryId(''); renameCommittedRef.current = ''; setRenamingId(entry.id); setRenameValue(entry.name) }}>{t('Rename')}</button>
                    <button type="button" role="menuitem" className="danger sound-pool-delete" disabled={busyKey === `delete-${entry.id}`} onClick={() => { setMenuEntryId(''); void remove(entry) }}>{t('Delete')}</button>
                  </div>
                )}
              </div>
            </div>
          </div>
        ))}
        {!entries.length && <div className="empty-state">{t('No generated sounds yet')}</div>}
      </div>
    </div>
  )
}
