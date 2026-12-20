export interface DawProgressProps {
  value: number
  max?: number
  className?: string
  ariaLabel?: string
}

/** Custom dark DAW linear progress bar replacing native `<progress>`. */
export function DawProgress(props: DawProgressProps) {
  const max = props.max && props.max > 0 ? props.max : 1
  const clamped = Math.max(0, Math.min(max, Number.isFinite(props.value) ? props.value : 0))
  const pct = (clamped / max) * 100

  return (
    <div
      className={['bdf-progress', props.className || ''].filter(Boolean).join(' ')}
      role="progressbar"
      aria-label={props.ariaLabel}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pct)}
    >
      <div className="bdf-progress-fill" style={{ width: `${pct}%` }} />
    </div>
  )
}
