import { useEffect, useMemo, useRef, useState } from 'react'
import { Keyboard, RotateCcw, Search } from 'lucide-react'
import { useI18n } from '../i18n'
import {
  SHORTCUT_DEFINITIONS,
  chordFromEvent,
  findResetShortcutConflict,
  findShortcutConflict,
  formatChord,
  getShortcutOverrides,
  isImeComposing,
  resetAllShortcutOverrides,
  resetShortcutOverride,
  setShortcutOverride,
  shortcutBindings,
  type ShortcutCategory,
} from '../shortcuts'
import { useShortcutVersion } from '../shortcutHooks'
import { DawModal, dawConfirm } from './daw'

interface Props {
  open: boolean
  onClose(): void
}

const categories: { id: 'all' | ShortcutCategory; label: string }[] = [
  { id: 'all', label: 'All shortcuts' },
  { id: 'arrangement', label: 'Arrangement' },
  { id: 'piano-roll', label: 'Piano Roll' },
  { id: 'mixer', label: 'Mixer' },
  { id: 'transport', label: 'Transport' },
]

export default function ShortcutHelp(props: Props) {
  const { t } = useI18n()
  const shortcutVersionValue = useShortcutVersion()
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<'all' | ShortcutCategory>('all')
  const [recordingId, setRecordingId] = useState<string | null>(null)
  const [capturedChord, setCapturedChord] = useState<string | null>(null)
  const [resetConflict, setResetConflict] = useState<{ id: string; label: string } | null>(null)
  const [storageError, setStorageError] = useState('')
  const captureRef = useRef<HTMLDivElement | null>(null)
  const overrides = getShortcutOverrides()

  useEffect(() => {
    if (!props.open) {
      setRecordingId(null)
      setCapturedChord(null)
      setResetConflict(null)
      setStorageError('')
    }
  }, [props.open])

  useEffect(() => {
    if (!props.open || !recordingId) return
    const onEscape = (event: KeyboardEvent) => {
      if (isImeComposing(event) || event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      const cancelledId = recordingId
      setRecordingId(null)
      setCapturedChord(null)
      requestAnimationFrame(() => {
        document.querySelector<HTMLElement>(`[data-action-id="${cancelledId}"] .shortcut-customize`)?.focus()
      })
    }
    document.addEventListener('keydown', onEscape, true)
    return () => document.removeEventListener('keydown', onEscape, true)
  }, [props.open, recordingId])

  useEffect(() => {
    if (recordingId) captureRef.current?.focus()
  }, [recordingId])

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return SHORTCUT_DEFINITIONS.filter(definition => {
      if (category !== 'all' && definition.category !== category) return false
      if (!needle) return true
      const visibleBindings = definition.displayBindings || shortcutBindings(definition.id)
      const categoryLabel = categories.find(item => item.id === definition.category)?.label || definition.category
      const searchableBindings = [...definition.defaultBindings, ...visibleBindings, ...shortcutBindings(definition.id)]
      const formattedBindings = searchableBindings.flatMap(binding => {
        const formatted = formatChord(binding)
        return Array.from(new Set([
          formatted,
          formatted.split('Ctrl/⌘+').join('Ctrl+'),
          formatted.split('Ctrl/⌘+').join('Cmd+'),
        ]))
      })
      const text = [
        definition.id,
        definition.label,
        t(definition.label),
        definition.category,
        categoryLabel,
        t(categoryLabel),
        ...searchableBindings,
        ...formattedBindings,
      ].join(' ').toLowerCase()
      return text.includes(needle)
    })
  }, [category, query, t, shortcutVersionValue])

  function beginRecording(id: string) {
    setResetConflict(null)
    setStorageError('')
    setRecordingId(id)
    setCapturedChord(null)
  }

  function cancelRecording(id?: string) {
    const cancelledId = id || recordingId
    setRecordingId(null)
    setCapturedChord(null)
    if (cancelledId) {
      requestAnimationFrame(() => {
        document.querySelector<HTMLElement>(`[data-action-id="${cancelledId}"] .shortcut-customize`)?.focus()
      })
    }
  }

  function finishRecording(id: string) {
    if (!capturedChord) return
    try {
      setResetConflict(null)
      setStorageError('')
      setShortcutOverride(id, capturedChord)
      setRecordingId(null)
      setCapturedChord(null)
    } catch (error) {
      setStorageError(error instanceof Error ? error.message : t('Unable to save custom shortcut in local storage.'))
    }
  }

  function onCaptureKey(id: string, event: React.KeyboardEvent) {
    if (isImeComposing(event.nativeEvent)) return
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      cancelRecording(id)
      return
    }
    if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.stopPropagation()
      return
    }
    if (event.target instanceof Element && event.target.closest('button')) {
      event.stopPropagation()
      return
    }
    event.preventDefault()
    event.stopPropagation()
    const chord = chordFromEvent(event.nativeEvent)
    if (chord) setCapturedChord(chord)
  }

  const conflict = recordingId && capturedChord ? findShortcutConflict(recordingId, capturedChord) : null

  function onCategoryKeyDown(event: React.KeyboardEvent) {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End']
    if (!keys.includes(event.key)) return
    event.preventDefault()
    const current = Math.max(0, categories.findIndex(item => item.id === category))
    const next = event.key === 'Home' ? 0
      : event.key === 'End' ? categories.length - 1
      : event.key === 'ArrowRight' ? (current + 1) % categories.length
      : (current + categories.length - 1) % categories.length
    const nextCategory = categories[next].id
    setCategory(nextCategory)
    requestAnimationFrame(() => document.getElementById(`shortcut-category-${nextCategory}`)?.focus())
  }

  return (
    <DawModal
      open={props.open}
      title={t('Keyboard Shortcuts')}
      ariaLabel={t('Keyboard Shortcuts')}
      width={780}
      className="shortcut-help-modal"
      closeOnEscape={!recordingId}
      onClose={props.onClose}
      footer={
        <div className="shortcut-help-footer">
          <span>{t('Custom shortcuts are stored locally in this browser or desktop profile. Browser or operating-system reserved shortcuts may still take precedence.')}</span>
          <button
            type="button"
            className="shortcut-reset-all"
            onClick={async () => {
              setResetConflict(null)
              setStorageError('')
              const confirmed = await dawConfirm(t('Reset all custom shortcuts to defaults?'), {
                title: t('Reset all defaults'),
                confirmLabel: t('Reset all defaults'),
                cancelLabel: t('Cancel'),
                danger: true,
              })
              if (!confirmed) return
              try {
                resetAllShortcutOverrides()
              } catch (error) {
                setStorageError(error instanceof Error ? error.message : t('Unable to reset custom shortcuts in local storage.'))
              }
            }}
            disabled={!Object.keys(overrides).length}
          >
            <RotateCcw size={12} aria-hidden="true" />{t('Reset all defaults')}
          </button>
        </div>
      }
    >
      <div className="shortcut-help-tools">
        <label className="shortcut-search">
          <Search size={13} aria-hidden="true" />
          <input autoFocus data-testid="shortcut-search" value={query} onChange={event => setQuery(event.target.value)} placeholder={t('Search shortcuts')} />
        </label>
        <div className="shortcut-category-tabs" role="tablist" aria-label={t('Shortcut categories')} onKeyDown={onCategoryKeyDown}>
          {categories.map(item => (
            <button key={item.id} id={`shortcut-category-${item.id}`} type="button" role="tab" aria-selected={category === item.id} aria-controls="shortcut-list-panel" tabIndex={category === item.id ? 0 : -1} className={category === item.id ? 'active' : ''} onClick={() => setCategory(item.id)}>{t(item.label)}</button>
          ))}
        </div>
      </div>
      {storageError && <div className="shortcut-conflict" role="alert">{storageError}</div>}
      <div className="shortcut-list" id="shortcut-list-panel" role="tabpanel" aria-labelledby={`shortcut-category-${category}`} data-testid="shortcut-list">
        {filtered.map(definition => {
          const customized = Boolean(overrides[definition.id])
          const bindings = overrides[definition.id] ? shortcutBindings(definition.id) : (definition.displayBindings || shortcutBindings(definition.id))
          const recording = recordingId === definition.id
          return (
            <div className={`shortcut-row${customized ? ' customized' : ''}`} data-action-id={definition.id} key={definition.id}>
              <div className="shortcut-row-main">
                <strong><Keyboard size={12} aria-hidden="true" />{t(definition.label)}</strong>
                <small>{t(categories.find(item => item.id === definition.category)?.label || definition.category)}{definition.referenceNote ? ` · ${t(definition.referenceNote)}` : ''}</small>
              </div>
              <div className="shortcut-bindings" aria-label={t('Current shortcut')}>
                {bindings.map(binding => <kbd key={binding}>{formatChord(binding)}</kbd>)}
                {customized && <em>{t('Custom')}</em>}
                {!definition.customizable && <em>{t('Reference only')}</em>}
              </div>
              <div className="shortcut-actions">
                {recording ? (
                  <div
                    ref={captureRef}
                    className={`shortcut-capture${conflict ? ' has-conflict' : ''}`}
                    tabIndex={0}
                    role="group"
                    aria-label={t('Press a new shortcut')}
                    onKeyDown={event => onCaptureKey(definition.id, event)}
                  >
                    <span>{capturedChord ? formatChord(capturedChord) : t('Press keys…')}</span>
                    <button type="button" disabled={!capturedChord || Boolean(conflict)} onClick={() => finishRecording(definition.id)}>{t('Apply')}</button>
                    <button type="button" onClick={() => cancelRecording(definition.id)}>{t('Cancel')}</button>
                  </div>
                ) : (
                  <>
                    <button type="button" className="shortcut-customize" disabled={!definition.customizable} onClick={() => beginRecording(definition.id)}>{t('Customize')}</button>
                    <button
                      type="button"
                      className="shortcut-reset"
                      disabled={!customized}
                      onClick={() => {
                        try {
                          setResetConflict(null)
                          setStorageError('')
                          resetShortcutOverride(definition.id)
                        } catch (error) {
                          const conflictDef = findResetShortcutConflict(definition.id)
                          if (conflictDef) setResetConflict({ id: definition.id, label: conflictDef.label })
                          else setStorageError(error instanceof Error ? error.message : t('Unable to reset custom shortcut in local storage.'))
                        }
                      }}
                    >
                      {t('Reset')}
                    </button>
                  </>
                )}
              </div>
              {recording && conflict && <div className="shortcut-conflict" role="alert">{t('Conflicts with {action}', { action: t(conflict.label) })}</div>}
              {!recording && resetConflict?.id === definition.id && <div className="shortcut-conflict" role="alert">{t('Conflicts with {action}', { action: t(resetConflict.label) })}</div>}
            </div>
          )
        })}
        {!filtered.length && <div className="shortcut-empty">{t('No shortcuts match the current search.')}</div>}
      </div>
    </DawModal>
  )
}
