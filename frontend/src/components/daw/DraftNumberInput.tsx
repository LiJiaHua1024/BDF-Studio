import { useRef, useState } from 'react'
import { isImeComposing } from '../../shortcuts'

export interface DraftNumberInputProps {
  ariaLabel?: string
  className?: string
  title?: string
  placeholder?: string
  value: number | null
  min: number
  max: number
  integer?: boolean
  allowEmpty?: boolean
  emptyValue?: number
  format?: (value: number) => string
  onCommit: (next: number) => void
  onDoubleClick?: () => void
}

export function DraftNumberInput({
  ariaLabel,
  className,
  title,
  placeholder,
  value,
  min,
  max,
  integer = false,
  allowEmpty = false,
  emptyValue,
  format,
  onCommit,
  onDoubleClick,
}: DraftNumberInputProps) {
  const [draft, setDraft] = useState<string | null>(null)
  const skipNextBlurCommitRef = useRef(false)
  const dirtyRef = useRef(false)
  const baselineRef = useRef<number | null>(null)
  const committedDuringFocusRef = useRef(false)
  const displayValue = value === null ? '' : (format ? format(value) : String(value))

  function commitDraft() {
    if (draft === null) return
    if (!dirtyRef.current) {
      setDraft(null)
      return
    }
    dirtyRef.current = false
    const trimmed = draft.trim()
    if (trimmed === '') {
      if (allowEmpty) {
        onCommit(emptyValue ?? min)
      }
      setDraft(null)
      return
    }
    if (trimmed !== '-' && trimmed !== '.' && trimmed !== '-.') {
      const parsed = Number(trimmed)
      if (Number.isFinite(parsed)) {
        const clamped = Math.max(min, Math.min(max, integer ? Math.round(parsed) : parsed))
        onCommit(clamped)
      }
    }
    setDraft(null)
  }

  return (
    <input
      aria-label={ariaLabel}
      className={className}
      title={title}
      placeholder={placeholder}
      type="text"
      inputMode={integer ? 'numeric' : 'decimal'}
      value={draft !== null ? draft : displayValue}
      onFocus={() => {
        skipNextBlurCommitRef.current = false
        dirtyRef.current = false
        baselineRef.current = value
        committedDuringFocusRef.current = false
        setDraft(displayValue)
      }}
      onBlur={() => {
        if (skipNextBlurCommitRef.current) {
          skipNextBlurCommitRef.current = false
          return
        }
        commitDraft()
      }}
      onDoubleClick={() => {
        if (onDoubleClick) {
          skipNextBlurCommitRef.current = false
          dirtyRef.current = false
          setDraft(null)
          onDoubleClick()
        }
      }}
      onKeyDown={event => {
        if (isImeComposing(event)) return
        if (event.key === 'Escape') {
          event.preventDefault()
          skipNextBlurCommitRef.current = true
          dirtyRef.current = false
          if (committedDuringFocusRef.current && baselineRef.current !== null) {
            onCommit(baselineRef.current)
          }
          committedDuringFocusRef.current = false
          setDraft(null)
          event.currentTarget.blur()
        } else if (event.key === 'Enter') {
          event.preventDefault()
          skipNextBlurCommitRef.current = true
          commitDraft()
          event.currentTarget.blur()
        }
      }}
      onChange={event => {
        skipNextBlurCommitRef.current = false
        dirtyRef.current = true
        const raw = event.target.value
        setDraft(raw)
        const trimmed = raw.trim()
        if (trimmed === '' || trimmed === '-' || trimmed === '.' || trimmed === '-.' || trimmed.endsWith('.')) return
        const parsed = Number(trimmed)
        if (Number.isFinite(parsed) && (!integer || Number.isInteger(parsed)) && parsed >= min && parsed <= max) {
          committedDuringFocusRef.current = true
          onCommit(parsed)
        }
      }}
    />
  )
}
