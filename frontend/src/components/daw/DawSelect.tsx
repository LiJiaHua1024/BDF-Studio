import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown } from 'lucide-react'
import { useI18n } from '../../i18n'
import { useDismissibleLayer } from '../../hooks/useDismissibleLayer'
import { isImeComposing } from '../../shortcuts'

export interface DawSelectOption {
  value: string
  label: string
  disabled?: boolean
}

export interface DawSelectProps {
  id?: string
  testId?: string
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
  const [menuPos, setMenuPos] = useState<{ top: number; left: number; minWidth: number; maxHeight: number } | null>(null)
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const selectRef = useRef<HTMLSelectElement | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)
  const optionsRef = useRef(props.options)
  optionsRef.current = props.options
  const valueRef = useRef(props.value)
  valueRef.current = props.value

  const selectedOption = props.options.find(opt => opt.value === props.value)
  const displayLabel = selectedOption?.label ?? props.placeholder ?? props.value

  useLayoutEffect(() => {
    if (!open || !wrapRef.current) return
    const updatePosition = () => {
      if (!wrapRef.current) return
      const rect = wrapRef.current.getBoundingClientRect()
      const estHeight = Math.min(264, props.options.length * 29 + 10)
      const spaceBelow = Math.max(0, window.innerHeight - rect.bottom - 12)
      const spaceAbove = Math.max(0, rect.top - 12)
      const openBelow = spaceBelow >= estHeight || spaceBelow >= spaceAbove
      const available = openBelow ? spaceBelow : spaceAbove
      const maxHeight = Math.max(36, Math.min(260, Math.floor(available)))
      const renderedHeight = Math.min(estHeight, maxHeight)
      const top = openBelow
        ? rect.bottom + 4
        : Math.max(8, rect.top - 4 - renderedHeight)
      const minWidth = Math.min(Math.max(120, Math.round(rect.width)), Math.max(120, window.innerWidth - 16))
      const left = Math.max(8, Math.min(window.innerWidth - minWidth - 8, rect.left))
      setMenuPos({ top, left, minWidth, maxHeight })
    }
    updatePosition()
    window.addEventListener('resize', updatePosition)
    window.addEventListener('scroll', updatePosition, true)
    return () => {
      window.removeEventListener('resize', updatePosition)
      window.removeEventListener('scroll', updatePosition, true)
    }
  }, [open, props.options.length])

  useLayoutEffect(() => {
    if (!open || !menuPos || !menuRef.current) return
    const measuredWidth = menuRef.current.getBoundingClientRect().width
    const measuredHeight = menuRef.current.getBoundingClientRect().height
    if (!(measuredWidth > 0)) return
    const maxAllowed = Math.max(0, window.innerWidth - 16)
    const effectiveWidth = Math.min(Math.max(menuPos.minWidth, Math.ceil(measuredWidth)), maxAllowed)
    const clampedLeft = Math.max(8, Math.min(window.innerWidth - effectiveWidth - 8, menuPos.left))
    const clampedTop = measuredHeight > 0
      ? Math.max(8, Math.min(window.innerHeight - Math.ceil(measuredHeight) - 8, menuPos.top))
      : menuPos.top
    if (clampedLeft !== menuPos.left || clampedTop !== menuPos.top) {
      setMenuPos(curr => (curr ? { ...curr, left: clampedLeft, top: clampedTop } : curr))
    }
  }, [open, menuPos, props.options.length])

  useEffect(() => {
    if (!open || highlightIndex < 0 || !menuRef.current) return
    const items = menuRef.current.querySelectorAll<HTMLElement>('.bdf-select-option')
    const target = items[highlightIndex]
    target?.scrollIntoView?.({ block: 'nearest' })
  }, [open, highlightIndex])

  useEffect(() => {
    if (!open) return
    const opts = optionsRef.current
    const activeIdx = opts.findIndex(opt => opt.value === valueRef.current && !opt.disabled)
    if (activeIdx >= 0) {
      setHighlightIndex(activeIdx)
      return
    }
    setHighlightIndex(opts.findIndex(opt => !opt.disabled))
  }, [open])

  useEffect(() => {
    if (!open) return
    setHighlightIndex(curr => {
      if (!props.options.length) return -1
      if (curr >= 0 && curr < props.options.length && !props.options[curr].disabled) return curr
      const activeIdx = props.options.findIndex(opt => opt.value === valueRef.current && !opt.disabled)
      if (activeIdx >= 0) return activeIdx
      return props.options.findIndex(opt => !opt.disabled)
    })
  }, [open, props.options.length])

  useEffect(() => {
    if (props.disabled && open) setOpen(false)
  }, [props.disabled, open])

  useDismissibleLayer(open, reason => {
    setOpen(false)
    if (reason === 'escape') selectRef.current?.focus()
  }, [wrapRef, menuRef], { ignoreSelectors: [] })

  function chooseOption(option: DawSelectOption) {
    if (props.disabled || option.disabled) return
    setOpen(false)
    selectRef.current?.focus()
    if (option.value !== props.value) props.onChange(option.value)
  }

  function onSelectKeyDown(event: React.KeyboardEvent<HTMLSelectElement>) {
    if (props.disabled || isImeComposing(event.nativeEvent)) return
    if (open && event.key === 'Tab') {
      setOpen(false)
      return
    }
    if (event.key === 'F4' || (event.altKey && event.key === 'ArrowDown')) {
      event.preventDefault()
      setOpen(prev => !prev)
      return
    }
    if (!open && (event.key === 'ArrowDown' || event.key === 'ArrowUp' || event.key === 'ArrowLeft' || event.key === 'ArrowRight' || event.key === 'Home' || event.key === 'End')) {
      event.preventDefault()
      return
    }
    if (event.key === ' ' || event.key === 'Enter') {
      event.preventDefault()
      if (!open) {
        setOpen(true)
        return
      }
      const highlighted = highlightIndex >= 0 ? props.options[highlightIndex] : undefined
      if (highlighted && !highlighted.disabled) {
        chooseOption(highlighted)
      } else {
        setOpen(false)
      }
      return
    }
    if (open && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault()
      const delta = event.key === 'ArrowDown' ? 1 : -1
      setHighlightIndex(curr => {
        const len = props.options.length
        if (!len) return -1
        const start = curr >= 0 && curr < len ? curr : (delta > 0 ? -1 : 0)
        for (let step = 1; step <= len; step++) {
          const next = (start + delta * step + len) % len
          if (!props.options[next].disabled) return next
        }
        return curr
      })
      return
    }
    if (open && event.key === 'Home') {
      event.preventDefault()
      const first = props.options.findIndex(opt => !opt.disabled)
      if (first >= 0) setHighlightIndex(first)
      return
    }
    if (open && event.key === 'End') {
      event.preventDefault()
      for (let idx = props.options.length - 1; idx >= 0; idx--) {
        if (!props.options[idx].disabled) {
          setHighlightIndex(idx)
          break
        }
      }
    }
  }

  const classes = [
    'bdf-select',
    props.compact ? 'compact' : '',
    open ? 'open' : '',
    props.disabled ? 'disabled' : '',
    props.className || '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <div ref={wrapRef} className={classes}>
      <div className="bdf-select-face" aria-hidden="true">
        <span className="bdf-select-label">{displayLabel}</span>
        <ChevronDown size={props.compact ? 11 : 12} className="bdf-select-chevron" />
      </div>
      <select
        ref={selectRef}
        id={props.id}
        data-testid={props.testId}
        className={['bdf-select-native', props.selectClassName || ''].filter(Boolean).join(' ')}
        aria-label={props.ariaLabel}
        title={props.title}
        value={props.value}
        disabled={props.disabled}
        onChange={event => props.onChange(event.target.value)}
        onMouseDown={event => {
          if (event.button !== 0 || props.disabled) return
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
          className="bdf-select-menu"
          role="listbox"
          aria-label={props.ariaLabel || props.title || t('Options')}
          style={{ top: menuPos.top, left: menuPos.left, minWidth: menuPos.minWidth, maxHeight: menuPos.maxHeight }}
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
                className={`bdf-select-option ${isSelected ? 'selected' : ''} ${isHighlighted ? 'highlighted' : ''}`}
                onMouseDown={event => event.preventDefault()}
                onMouseEnter={() => setHighlightIndex(idx)}
                onClick={() => chooseOption(opt)}
              >
                <span className="bdf-select-check">{isSelected ? <Check size={12} strokeWidth={2.4} /> : null}</span>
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
