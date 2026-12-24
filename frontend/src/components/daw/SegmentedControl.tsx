import { useRef, type KeyboardEvent } from 'react'

export interface SegmentedOption<T extends string = string> {
  value: T
  label: string
  disabled?: boolean
  title?: string
}

export interface SegmentedControlProps<T extends string = string> {
  value: T
  options: SegmentedOption<T>[]
  onChange(value: T): void
  ariaLabel?: string
  className?: string
  disabled?: boolean
}

/** Compact dark DAW pill segmented toggle for binary/ternary mode switches. */
export function SegmentedControl<T extends string = string>(props: SegmentedControlProps<T>) {
  const btnRefs = useRef<Array<HTMLButtonElement | null>>([])

  function moveSelection(fromIndex: number, delta: 1 | -1) {
    const len = props.options.length
    if (!len || props.disabled) return
    for (let step = 1; step <= len; step++) {
      const idx = (fromIndex + delta * step + len) % len
      const opt = props.options[idx]
      if (!opt.disabled) {
        props.onChange(opt.value)
        btnRefs.current[idx]?.focus()
        return
      }
    }
  }

  function onItemKeyDown(event: KeyboardEvent<HTMLButtonElement>, idx: number) {
    if (props.disabled) return
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      event.preventDefault()
      moveSelection(idx, 1)
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      event.preventDefault()
      moveSelection(idx, -1)
    } else if (event.key === 'Home') {
      event.preventDefault()
      const first = props.options.findIndex(opt => !opt.disabled)
      if (first >= 0) {
        props.onChange(props.options[first].value)
        btnRefs.current[first]?.focus()
      }
    } else if (event.key === 'End') {
      event.preventDefault()
      for (let i = props.options.length - 1; i >= 0; i--) {
        if (!props.options[i].disabled) {
          props.onChange(props.options[i].value)
          btnRefs.current[i]?.focus()
          break
        }
      }
    }
  }

  return (
    <div className={`bdf-segmented ${props.className || ''}`} role="group" aria-label={props.ariaLabel}>
      {props.options.map((opt, idx) => {
        const active = opt.value === props.value
        return (
          <button
            key={opt.value}
            ref={el => { btnRefs.current[idx] = el }}
            type="button"
            className={`bdf-segmented-item ${active ? 'active' : ''}`}
            aria-pressed={active}
            title={opt.title}
            disabled={props.disabled || opt.disabled}
            onKeyDown={event => onItemKeyDown(event, idx)}
            onClick={() => props.onChange(opt.value)}
          >
            {opt.label}
          </button>
        )
      })}
    </div>
  )
}
