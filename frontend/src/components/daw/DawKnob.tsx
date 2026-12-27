import { useEffect, useRef } from 'react'

export interface DawKnobProps {
  value: number
  min: number
  max: number
  step?: number
  defaultValue?: number
  bipolar?: boolean
  size?: number
  label?: string
  formatValue?: (value: number) => string
  ariaLabel?: string
  title?: string
  disabled?: boolean
  className?: string
  onChange(value: number): void
  onCommit?(value: number): void
  onCancel?(startValue: number): void
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v))
}

function snapStep(v: number, min: number, step?: number): number {
  if (!step || step <= 0) return v
  return min + Math.round((v - min) / step) * step
}

function polarToCartesian(cx: number, cy: number, r: number, angleDeg: number) {
  const rad = ((angleDeg - 90) * Math.PI) / 180
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) }
}

function arcPath(cx: number, cy: number, r: number, startDeg: number, endDeg: number): string {
  const start = polarToCartesian(cx, cy, r, startDeg)
  const end = polarToCartesian(cx, cy, r, endDeg)
  const sweep = endDeg >= startDeg ? 1 : 0
  const largeArc = Math.abs(endDeg - startDeg) > 180 ? 1 : 0
  return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} ${sweep} ${end.x.toFixed(2)} ${end.y.toFixed(2)}`
}

/** Thin-ring SVG 270° rotary DAW knob with vertical drag, Shift fine mode, wheel & double-click reset. */
export function DawKnob(props: DawKnobProps) {
  const size = props.size ?? 32
  const cx = size / 2
  const cy = size / 2
  const r = size / 2 - 4
  const span = Math.max(1e-9, props.max - props.min)
  const norm = clamp((props.value - props.min) / span, 0, 1)

  const startAngle = -135
  const endAngle = 135
  const valueAngle = startAngle + norm * (endAngle - startAngle)
  const originNorm = props.bipolar ? clamp((0 - props.min) / span, 0, 1) : 0
  const originAngle = startAngle + originNorm * (endAngle - startAngle)

  const dragRef = useRef<{ pointerId: number; startY: number; startVal: number; latest: number } | null>(null)
  const knobRef = useRef<HTMLDivElement | null>(null)
  const wheelHandlerRef = useRef<(event: WheelEvent) => void>(() => {})

  function updateFromValue(raw: number, commit = false) {
    const next = clamp(snapStep(raw, props.min, props.step), props.min, props.max)
    const rounded = Math.round(next * 10000) / 10000
    props.onChange(rounded)
    if (commit) props.onCommit?.(rounded)
    return rounded
  }

  function onPointerDown(event: React.PointerEvent<HTMLDivElement>) {
    if (props.disabled || event.button !== 0) return
    event.preventDefault()
    event.currentTarget.focus({ preventScroll: true })
    try { event.currentTarget.setPointerCapture(event.pointerId) } catch {}
    dragRef.current = { pointerId: event.pointerId, startY: event.clientY, startVal: props.value, latest: props.value }
  }

  function onPointerMove(event: React.PointerEvent<HTMLDivElement>) {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    const dy = drag.startY - event.clientY
    const sensitivity = event.shiftKey ? 500 : 140
    const next = updateFromValue(drag.startVal + (dy / sensitivity) * span, false)
    drag.latest = next
  }

  function onPointerUp(event: React.PointerEvent<HTMLDivElement>) {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    dragRef.current = null
    try { event.currentTarget.releasePointerCapture(event.pointerId) } catch {}
    props.onCommit?.(drag.latest)
  }

  function cancelActiveDrag(startVal: number, latest: number) {
    if (props.onCancel) {
      props.onCancel(startVal)
      return
    }
    if (latest !== startVal) props.onChange(startVal)
  }

  function onPointerCancel(event: React.PointerEvent<HTMLDivElement>) {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    dragRef.current = null
    try { event.currentTarget.releasePointerCapture(event.pointerId) } catch {}
    cancelActiveDrag(drag.startVal, drag.latest)
  }

  function onDoubleClick() {
    if (props.disabled || props.defaultValue === undefined) return
    updateFromValue(props.defaultValue, true)
  }

  wheelHandlerRef.current = (event: WheelEvent) => {
    if (props.disabled) return
    const delta = event.deltaY !== 0 ? -event.deltaY : -event.deltaX
    if (!delta) return
    event.preventDefault()
    event.stopPropagation()
    const baseStep = props.step ?? span / 40
    const step = event.shiftKey ? baseStep * 0.25 : baseStep
    updateFromValue(props.value + (delta > 0 ? step : -step), true)
  }

  const cancelActiveDragRef = useRef(cancelActiveDrag)
  cancelActiveDragRef.current = cancelActiveDrag

  useEffect(() => {
    const cancelCurrentDrag = () => {
      const drag = dragRef.current
      if (!drag) return false
      dragRef.current = null
      try { knobRef.current?.releasePointerCapture(drag.pointerId) } catch {}
      cancelActiveDragRef.current(drag.startVal, drag.latest)
      return true
    }
    const onWindowBlur = () => {
      cancelCurrentDrag()
    }
    const onWindowPointerCancel = (event: PointerEvent) => {
      const drag = dragRef.current
      if (!drag) return
      if (event.pointerId && drag.pointerId && event.pointerId !== drag.pointerId) return
      cancelCurrentDrag()
    }
    const onWindowKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (!dragRef.current) return
      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()
      cancelCurrentDrag()
    }
    window.addEventListener('blur', onWindowBlur)
    window.addEventListener('pointercancel', onWindowPointerCancel)
    window.addEventListener('keydown', onWindowKeyDown, true)
    return () => {
      window.removeEventListener('blur', onWindowBlur)
      window.removeEventListener('pointercancel', onWindowPointerCancel)
      window.removeEventListener('keydown', onWindowKeyDown, true)
    }
  }, [])

  useEffect(() => {
    const node = knobRef.current
    if (!node) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    node.addEventListener('wheel', listener, { passive: false })
    return () => node.removeEventListener('wheel', listener)
  }, [])

  const pointerOuter = polarToCartesian(cx, cy, r - 2, valueAngle)
  const pointerInner = polarToCartesian(cx, cy, r * 0.36, valueAngle)
  const hasArc = Math.abs(valueAngle - originAngle) > 0.8
  const arcLow = Math.min(originAngle, valueAngle)
  const arcHigh = Math.max(originAngle, valueAngle)

  return (
    <div
      ref={knobRef}
      className={`bdf-knob ${props.disabled ? 'disabled' : ''} ${props.className || ''}`}
      role="slider"
      tabIndex={props.disabled ? -1 : 0}
      aria-label={props.ariaLabel || props.label}
      aria-valuemin={props.min}
      aria-valuemax={props.max}
      aria-valuenow={props.value}
      title={props.title}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onLostPointerCapture={onPointerCancel}
      onDoubleClick={onDoubleClick}
      onKeyDown={event => {
        if (props.disabled) return
        if (event.key === 'Escape' && dragRef.current) {
          const drag = dragRef.current
          event.preventDefault()
          event.stopPropagation()
          dragRef.current = null
          try { event.currentTarget.releasePointerCapture(drag.pointerId) } catch {}
          cancelActiveDrag(drag.startVal, drag.latest)
          return
        }
        const step = props.step ?? span / 40
        const pageStep = Math.max(step * 10, span / 10)
        if (event.key === 'ArrowUp' || event.key === 'ArrowRight') {
          event.preventDefault()
          updateFromValue(props.value + step, true)
        } else if (event.key === 'ArrowDown' || event.key === 'ArrowLeft') {
          event.preventDefault()
          updateFromValue(props.value - step, true)
        } else if (event.key === 'PageUp') {
          event.preventDefault()
          updateFromValue(props.value + pageStep, true)
        } else if (event.key === 'PageDown') {
          event.preventDefault()
          updateFromValue(props.value - pageStep, true)
        } else if (event.key === 'Home') {
          event.preventDefault()
          updateFromValue(props.min, true)
        } else if (event.key === 'End') {
          event.preventDefault()
          updateFromValue(props.max, true)
        }
      }}
    >
      <svg className="bdf-knob-svg" width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
        <circle cx={cx} cy={cy} r={r - 3.5} fill="#141d2c" stroke="rgba(195, 218, 245, 0.28)" strokeWidth="1.1" />
        <path d={arcPath(cx, cy, r, startAngle, endAngle)} fill="none" stroke="rgba(195, 218, 245, 0.22)" strokeWidth="2.2" strokeLinecap="round" />
        {props.bipolar && (() => {
          const tickInner = polarToCartesian(cx, cy, r - 2.2, originAngle)
          const tickOuter = polarToCartesian(cx, cy, r + 1.4, originAngle)
          return (
            <line
              x1={tickInner.x}
              y1={tickInner.y}
              x2={tickOuter.x}
              y2={tickOuter.y}
              stroke="rgba(226, 240, 255, 0.62)"
              strokeWidth="1.3"
              strokeLinecap="round"
            />
          )
        })()}
        {hasArc && (
          <path d={arcPath(cx, cy, r, arcLow, arcHigh)} fill="none" stroke="var(--bdf-accent-hover)" strokeWidth="2.4" strokeLinecap="round" />
        )}
        <line
          x1={pointerInner.x}
          y1={pointerInner.y}
          x2={pointerOuter.x}
          y2={pointerOuter.y}
          stroke="#f4f8ff"
          strokeWidth="1.9"
          strokeLinecap="round"
        />
      </svg>
      {props.label && <span className="bdf-knob-label">{props.label}</span>}
      {props.formatValue && <span className="bdf-knob-value">{props.formatValue(props.value)}</span>}
    </div>
  )
}
