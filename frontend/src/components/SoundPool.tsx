import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Project, SoundPoolEntry } from '../types'
import { useI18n } from '../i18n'
import { isImeComposing } from '../shortcuts'

interface Props {
  project: Project
  playheadTicks: number
  selectionStartTicks?: number | null
  selectedAudioTrackId?: string
  refreshToken?: number
}

/** Durable local Sound Generator history pool: real audition, exact-tick reuse, drag source. */
export default function SoundPool(props: Props) {
  const { t } = useI18n()
  const [entries, setEntries] = useState<SoundPoolEntry[]>([])
  const [error, setError] = useState('')
  const [playingId, setPlayingId] = useState('')
  const [renamingId, setRenamingId] = useState('')
  const [renameValue, setRenameValue] = useState('')
  const [busyKey, setBusyKey] = useState('')
  const audioRef = useRef<HTMLAudioElement | null>(null)

  const refresh = useCallback(() => {
    api.listSoundPool(props.project.id).then(result => setEntries(result.entries)).catch(exc => setError(exc instanceof Error ? exc.message : String(exc)))
  }, [props.project.id])

  useEffect(() => { refresh() }, [refresh, props.refreshToken])
  useEffect(() => () => {
    audioRef.current?.pause()
    audioRef.current = null
  }, [])

  const stopAudition = useCallback(() => {
    audioRef.current?.pause()
    audioRef.current = null
    setPlayingId('')
  }, [])

  const audition = useCallback((entry: SoundPoolEntry) => {
    if (playingId === entry.id) {
      stopAudition()
      return
    }
    stopAudition()
    const audio = new Audio(api.soundPoolAudioUrl(props.project.id, entry.id))
    audioRef.current = audio
    setPlayingId(entry.id)
    audio.onended = () => { if (audioRef.current === audio) stopAudition() }
    audio.onerror = () => { if (audioRef.current === audio) { stopAudition(); setError(t('pool audio could not be decoded by this browser')) } }
    void audio.play().catch(() => { stopAudition(); setError(t('pool audio playback was blocked or failed')) })
  }, [playingId, props.project.id, stopAudition, t])

  const place = useCallback(async (entry: SoundPoolEntry) => {
    if (busyKey) return
    setBusyKey(`place-${entry.id}`)
    setError('')
    try {
      const startTicks = Math.max(0, Math.round(props.selectionStartTicks ?? props.playheadTicks))
      await api.placeSoundPoolEntry(props.project.id, entry.id, startTicks, props.selectedAudioTrackId || undefined)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusyKey('')
    }
  }, [busyKey, props.playheadTicks, props.project.id, props.selectedAudioTrackId, props.selectionStartTicks])

  const commitRename = useCallback(async (entry: SoundPoolEntry) => {
    const name = renameValue.trim()
    setRenamingId('')
    if (!name || name === entry.name) return
    try {
      await api.renameSoundPoolEntry(props.project.id, entry.id, name)
      refresh()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    }
  }, [props.project.id, refresh, renameValue])

  const remove = useCallback(async (entry: SoundPoolEntry) => {
    if (busyKey) return
    setBusyKey(`delete-${entry.id}`)
    setError('')
    try {
      if (playingId === entry.id) stopAudition()
      await api.deleteSoundPoolEntry(props.project.id, entry.id)
      refresh()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setBusyKey('')
    }
  }, [busyKey, playingId, props.project.id, refresh, stopAudition])

  return (
    <div className="sound-pool" data-testid="sound-pool">
      <div className="panel-title">{t('Sound history pool')}</div>
      <div className="hint">{t('Every completed sound generation is kept here as an immutable local copy. Audition, reuse without regenerating, or drag a row into the arrangement. Reused copies live in the media library, so deleting pool history never breaks placed clips.')}</div>
      {error && <div className="hint sound-pool-error" role="alert">{error}</div>}
      <div className="sound-pool-list">
        {entries.map(entry => (
          <div
            className="sound-pool-row"
            key={entry.id}
            draggable
            data-testid={`sound-pool-row-${entry.id}`}
            onDragStart={event => {
              event.dataTransfer.setData('application/x-openace-soundpool', entry.id)
              event.dataTransfer.effectAllowed = 'copy'
            }}
            title={t('drag into the arrangement to place without regenerating')}
          >
            <div className="sound-pool-summary">
              {renamingId === entry.id ? (
                <input
                  className="sound-pool-rename-input"
                  autoFocus
                  value={renameValue}
                  onChange={event => setRenameValue(event.target.value)}
                  onBlur={() => void commitRename(entry)}
                  onKeyDown={event => {
                    if (isImeComposing(event)) return
                    if (event.key === 'Enter') void commitRename(entry)
                    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setRenamingId('') }
                  }}
                />
              ) : (
                <strong onDoubleClick={() => { setRenamingId(entry.id); setRenameValue(entry.name) }}>{entry.name}</strong>
              )}
              <span>
                {entry.duration_seconds.toFixed(2)}s
                {entry.loop_ready ? ` · ${t('loop-ready {beats} beats', { beats: entry.loop_beats })}` : ''}
                {entry.pitch ? ` · ${entry.pitch > 0 ? '+' : ''}${entry.pitch}st` : ''}
                {entry.reference_used ? ` · ${t('reference')}` : ''}
              </span>
            </div>
            <button type="button" className={`sound-pool-audition ${playingId === entry.id ? 'active' : ''}`} onClick={() => audition(entry)}>{playingId === entry.id ? t('Stop') : t('Play')}</button>
            <button type="button" className="sound-pool-place" disabled={busyKey === `place-${entry.id}`} onClick={() => void place(entry)}>{t('Reuse')}</button>
            <button type="button" className="sound-pool-rename" onClick={() => { setRenamingId(entry.id); setRenameValue(entry.name) }}>{t('Rename')}</button>
            <button type="button" className="danger sound-pool-delete" disabled={busyKey === `delete-${entry.id}`} onClick={() => void remove(entry)}>{t('Delete')}</button>
          </div>
        ))}
        {!entries.length && <div className="empty-state">{t('No generated sounds yet')}</div>}
      </div>
    </div>
  )
}
