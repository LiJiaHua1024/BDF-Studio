import { useEffect, useRef, useState } from 'react'
import { useI18n } from '../i18n'
import { isImeComposing } from '../shortcuts'

interface ClipTitleInlineEditorProps {
  title: string
  subtitle: string
  ariaLabel: string
  candidateCount: number
  candidateIndex: number
  disabled?: boolean
  canRename?: boolean
  onCycle(): void
  onRename?(nextName: string): void
}

export default function ClipTitleInlineEditor(props: ClipTitleInlineEditorProps) {
  const { t } = useI18n()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(props.title)
  const escapedRef = useRef(false)
  const inputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (!editing) setDraft(props.title)
  }, [props.title, editing])

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [editing])

  const beginEdit = () => {
    if (!props.canRename || props.disabled || !props.onRename) return
    escapedRef.current = false
    setDraft(props.title)
    setEditing(true)
  }

  const commitEdit = () => {
    setEditing(false)
    if (escapedRef.current) {
      escapedRef.current = false
      return
    }
    const next = draft.trim()
    if (next && next !== props.title) {
      props.onRename?.(next)
    }
  }

  if (editing) {
    return (
      <input
        ref={inputRef}
        type="text"
        aria-label={props.ariaLabel}
        className="v2-clip-title-inline-input"
        value={draft}
        onChange={event => setDraft(event.target.value)}
        onBlur={commitEdit}
        onKeyDown={event => {
          if (isImeComposing(event)) return
          if (event.key === 'Enter') {
            event.preventDefault()
            event.currentTarget.blur()
          } else if (event.key === 'Escape') {
            event.preventDefault()
            event.stopPropagation()
            escapedRef.current = true
            setDraft(props.title)
            setEditing(false)
          }
        }}
      />
    )
  }

  const canCycle = props.candidateCount > 1
  const tooltip = canCycle
    ? t('Overlapping clips at the marker line: click to cycle the active editor clip')
    : props.canRename && !props.disabled
      ? t('Double-click to rename clip')
      : t('Active Clip Editor owner')

  return (
    <button
      type="button"
      className={`clip-editor-owner-hint v2-clip-title-btn${!canCycle && props.canRename && !props.disabled ? ' is-renameable' : ''}`}
      disabled={!canCycle && (!props.canRename || props.disabled)}
      title={tooltip}
      onClick={canCycle ? props.onCycle : undefined}
      onDoubleClick={beginEdit}
    >
      <strong>{props.title}</strong>
      <span className="v2-clip-meta-sub">{props.subtitle}</span>
      {canCycle && (
        <span className="v2-clip-cycle-pill">{props.candidateIndex + 1}/{props.candidateCount}</span>
      )}
    </button>
  )
}
