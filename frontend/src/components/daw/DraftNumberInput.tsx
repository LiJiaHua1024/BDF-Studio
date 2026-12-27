import { useRef, useState } from 'react'
import { isImeComposing } from '../../shortcuts'

export interface DraftNumberInputProps {
  ariaLabel?: string
  className?: string
  wrapperClassName?: string
  unit?: string
  title?: string
  placeholder?: string
  value: number | null
  min: number
  max: number
  step?: number
  integer?: boolean
  disabled?: boolean
  readOnly?: boolean
  allowEmpty?: boolean
  emptyValue?: number
  format?: (value: number) => string
  onCommit: (next: number) => void
  onDoubleClick?: () => void
}

export function DraftNumberInput({
  ariaLabel,
  className,
  wrapperClassName,
  unit,
  title,
  placeholder,
  value,
  min,
  max,
  step,
  integer = false,
  disabled = false,
  readOnly = false,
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
  const editValue = value === null ? '' : String(value)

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

  function stepValue(direction: 1 | -1) {
    if (disabled || readOnly) return
    const currentText = (draft !== null ? draft : editValue).trim()
    const currentNum = currentText !== '' && Number.isFinite(Number(currentText))
      ? Number(currentText)
      : (value ?? min)
    const delta = (step && step > 0 ? step : (integer ? 1 : 0.1)) * direction
    const rawNext = currentNum + delta
    const clamped = Math.max(min, Math.min(max, integer ? Math.round(rawNext) : Math.round(rawNext * 1000) / 1000))
    dirtyRef.current = false
    committedDuringFocusRef.current = true
    setDraft(String(clamped))
    onCommit(clamped)
  }

  const inputEl = (
    <input
      aria-label={ariaLabel}
      className={unit ? ['bdf-unit-input-field', className].filter(Boolean).join(' ') : className}
      title={title}
      placeholder={placeholder}
      type="text"
      inputMode={integer ? 'numeric' : 'decimal'}
      disabled={disabled}
      readOnly={readOnly}
      value={draft !== null ? draft : displayValue}
      onFocus={() => {
        if (disabled || readOnly) return
        skipNextBlurCommitRef.current = false
        dirtyRef.current = false
        baselineRef.current = value
        committedDuringFocusRef.current = false
        setDraft(editValue)
      }}
      onBlur={() => {
        if (skipNextBlurCommitRef.current) {
          skipNextBlurCommitRef.current = false
          return
        }
        commitDraft()
      }}
      onDoubleClick={() => {
        if (disabled || readOnly) return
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
        } else if (event.key === 'ArrowUp') {
          event.preventDefault()
          stepValue(1)
        } else if (event.key === 'ArrowDown') {
          event.preventDefault()
          stepValue(-1)
        }
      }}
      onChange={event => {
        if (disabled || readOnly) return
        skipNextBlurCommitRef.current = false
        dirtyRef.current = true
        setDraft(event.target.value)
      }}
    />
  )

  if (!unit) return inputEl
  return (
    <span className={`bdf-unit-input ${disabled ? 'is-disabled' : ''} ${wrapperClassName || ''}`.trim()}>
      {inputEl}
      <span className="bdf-unit-suffix" aria-hidden="true">{unit}</span>
    </span>
  )
}
