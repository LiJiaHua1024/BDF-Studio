import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown } from 'lucide-react'
import { useI18n } from '../../i18n'
import { useDismissibleLayer } from '../../hooks/useDismissibleLayer'

export interface DawSelectOption {
  value: string
  label: string
  disabled?: boolean
}

export interface DawSelectProps {
  value: string
  options: DawSelectOption[]
  onChange(value: string): void
  ariaLabel?: string
  title?: string
  className?: string
  selectClassName?: string
  disabled?: boolean
  compact?: boolean
  placeholder?: string
}

/**
 * Custom dark DAW select pill backed by a synchronized hidden-opacity `<select>`
 * bridge so Playwright `.select_option()` and screen readers work natively.
 */
export function DawSelect(props: DawSelectProps) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const [highlightIndex, setHighlightIndex] = useState(-1)
  const [menuPos, setMenuPos] = useState<{ top: number; left: number; minWidth: number } | null>(null)
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const selectRef = useRef<HTMLSelectElement | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)

  const selectedOption = props.options.find(opt => opt.value === props.value)
  const displayLabel = selectedOption?.label ?? props.placeholder ?? props.value

  useLayoutEffect(() => {
    if (!open || !wrapRef.current) return
    const updatePosition = () => {
      if (!wrapRef.current) return
      const rect = wrapRef.current.getBoundingClientRect()
      const estHeight = Math.min(264, props.options.length * 29 + 10)
      const fitsBelow = rect.bottom + 4 + estHeight <= window.innerHeight - 8
      const top = fitsBelow ? rect.bottom + 4 : Math.max(8, rect.top - 4 - estHeight)
      const minWidth = Math.max(120, Math.round(rect.width))
      const left = Math.max(8, Math.min(window.innerWidth - minWidth - 8, rect.left))
      setMenuPos({ top, left, minWidth })
    }
    updatePosition()
    window.addEventListener('resize', updatePosition)
    window.addEventListener('scroll', updatePosition, true)
    return () => {
      window.removeEventListener('resize', updatePosition)
      window.removeEventListener('scroll', updatePosition, true)
    }
  }, [open, props.options.length])

  useEffect(() => {
    if (!open) return
    const activeIdx = props.options.findIndex(opt => opt.value === props.value && !opt.disabled)
    setHighlightIndex(activeIdx >= 0 ? activeIdx : 0)
  }, [open, props.options, props.value])

  useDismissibleLayer(open, reason => {
    setOpen(false)
    if (reason === 'escape') selectRef.current?.focus()
  }, [wrapRef, menuRef])

  function chooseOption(option: DawSelectOption) {
    if (option.disabled) return
    setOpen(false)
    if (option.value !== props.value) props.onChange(option.value)
  }

  function onSelectKeyDown(event: React.KeyboardEvent<HTMLSelectElement>) {
    if (props.disabled) return
    if (event.key === ' ' || event.key === 'Enter' || (event.altKey && event.key === 'ArrowDown')) {
      event.preventDefault()
      setOpen(prev => !prev)
      return
    }
    if (open && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault()
      const delta = event.key === 'ArrowDown' ? 1 : -1
      setHighlightIndex(curr => {
        const len = props.options.length
        if (!len) return -1
        for (let step = 1; step <= len; step++) {
          const next = (curr + delta * step + len) % len
          if (!props.options[next].disabled) return next
        }
        return curr
      })
    }
  }

  const classes = [
    'oa-select',
    props.compact ? 'compact' : '',
    open ? 'open' : '',
    props.disabled ? 'disabled' : '',
    props.className || '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <div ref={wrapRef} className={classes}>
      <div className="oa-select-face" aria-hidden="true">
        <span className="oa-select-label">{displayLabel}</span>
        <ChevronDown size={props.compact ? 11 : 12} className="oa-select-chevron" />
      </div>
      <select
        ref={selectRef}
        className={['oa-select-native', props.selectClassName || ''].filter(Boolean).join(' ')}
        aria-label={props.ariaLabel}
        title={props.title}
        value={props.value}
        disabled={props.disabled}
        onChange={event => props.onChange(event.target.value)}
        onMouseDown={event => {
          if (props.disabled) return
          event.preventDefault()
          selectRef.current?.focus()
          setOpen(prev => !prev)
        }}
        onKeyDown={onSelectKeyDown}
      >
        {props.options.map(opt => (
          <option key={opt.value} value={opt.value} disabled={opt.disabled}>
            {opt.label}
          </option>
        ))}
      </select>
      {open && menuPos && createPortal(
        <div
          ref={menuRef}
          className="oa-select-menu"
          role="listbox"
          aria-label={props.ariaLabel || props.title || t('Options')}
          style={{ top: menuPos.top, left: menuPos.left, minWidth: menuPos.minWidth }}
          onMouseDown={event => event.stopPropagation()}
        >
          {props.options.map((opt, idx) => {
            const isSelected = opt.value === props.value
            const isHighlighted = idx === highlightIndex
            return (
              <button
                key={opt.value}
                type="button"
                role="option"
                aria-selected={isSelected}
                disabled={opt.disabled}
                className={`oa-select-option ${isSelected ? 'selected' : ''} ${isHighlighted ? 'highlighted' : ''}`}
                onMouseEnter={() => setHighlightIndex(idx)}
                onClick={() => chooseOption(opt)}
              >
                <span className="oa-select-check">{isSelected ? <Check size={12} strokeWidth={2.4} /> : null}</span>
                <span>{opt.label}</span>
              </button>
            )
          })}
        </div>,
        document.body,
      )}
    </div>
  )
}
