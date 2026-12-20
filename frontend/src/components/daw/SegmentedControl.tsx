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
  return (
    <div className={`bdf-segmented ${props.className || ''}`} role="group" aria-label={props.ariaLabel}>
      {props.options.map(opt => {
        const active = opt.value === props.value
        return (
          <button
            key={opt.value}
            type="button"
            className={`bdf-segmented-item ${active ? 'active' : ''}`}
            aria-pressed={active}
            title={opt.title}
            disabled={props.disabled || opt.disabled}
            onClick={() => props.onChange(opt.value)}
          >
            {opt.label}
          </button>
        )
      })}
    </div>
  )
}
