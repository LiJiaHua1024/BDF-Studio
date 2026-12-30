export interface DawSliderProps {
  id?: string
  testId?: string
  value: number
  min: number
  max: number
  step?: number
  defaultValue?: number
  orientation?: 'horizontal' | 'vertical'
  bipolar?: boolean
  label?: string
  formatValue?: (value: number) => string
  showValue?: boolean
  ariaLabel?: string
  title?: string
  className?: string
  inputClassName?: string
  disabled?: boolean
  onChange(value: number): void
  onCommit?(value: number): void
}

function clamp(val: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, val))
}

/**
 * Custom slim DAW fader/slider with Electric Cobalt active fill, double-click reset,
 * and a native `<input type="range">` bridge for keyboard/accessibility/Playwright compatibility.
 */
export function DawSlider(props: DawSliderProps) {
  const orientation = props.orientation ?? 'horizontal'
  const span = Math.max(1e-9, props.max - props.min)
  const rawNorm = Number.isFinite(props.value) ? (props.value - props.min) / span : 0
  const norm = clamp(rawNorm, 0, 1)
  const pct = norm * 100

  let fillStyle: React.CSSProperties
  if (props.bipolar) {
    const midPct = clamp(((0 - props.min) / span) * 100, 0, 100)
    const lo = Math.min(midPct, pct)
    const size = Math.abs(pct - midPct)
    fillStyle = orientation === 'vertical'
      ? { bottom: `${lo}%`, height: `${size}%` }
      : { left: `${lo}%`, width: `${size}%` }
  } else {
    fillStyle = orientation === 'vertical'
      ? { bottom: '0%', height: `${pct}%` }
      : { left: '0%', width: `${pct}%` }
  }

  const thumbStyle: React.CSSProperties = orientation === 'vertical'
    ? { bottom: `${pct}%` }
    : { left: `${pct}%` }

  const classes = [
    'bdf-slider',
    orientation === 'vertical' ? 'bdf-slider-vertical' : '',
    props.disabled ? 'disabled' : '',
    props.className || '',
  ]
    .filter(Boolean)
    .join(' ')

  function handleDoubleClick() {
    if (props.disabled || props.defaultValue === undefined) return
    const next = clamp(props.defaultValue, props.min, props.max)
    props.onChange(next)
    props.onCommit?.(next)
  }

  return (
    <div className={classes} title={props.title}>
      {props.label && <span className="bdf-slider-label">{props.label}</span>}
      <div className="bdf-slider-track-wrap" onDoubleClick={handleDoubleClick}>
        <div className="bdf-slider-track" aria-hidden="true">
          <div className="bdf-slider-fill" style={fillStyle} />
          <div className="bdf-slider-thumb" style={thumbStyle} />
        </div>
        <input
          id={props.id}
          data-testid={props.testId}
          type="range"
          className={['bdf-slider-native', props.inputClassName || ''].filter(Boolean).join(' ')}
          aria-label={props.ariaLabel || props.label}
          min={props.min}
          max={props.max}
          step={props.step ?? 'any'}
          value={props.value}
          disabled={props.disabled}
          onChange={event => props.onChange(Number(event.target.value))}
          onMouseUp={event => props.onCommit?.(Number((event.target as HTMLInputElement).value))}
          onTouchEnd={event => props.onCommit?.(Number((event.target as HTMLInputElement).value))}
          onKeyUp={event => {
            if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'].includes(event.key)) {
              props.onCommit?.(Number((event.target as HTMLInputElement).value))
            }
          }}
        />
      </div>
      {props.showValue && (
        <span className="bdf-slider-value">
          {props.formatValue ? props.formatValue(props.value) : String(props.value)}
        </span>
      )}
    </div>
  )
}
