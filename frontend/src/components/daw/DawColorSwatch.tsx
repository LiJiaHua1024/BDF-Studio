export interface DawColorSwatchProps {
  value: string
  onChange(value: string): void
  ariaLabel?: string
  title?: string
  className?: string
  disabled?: boolean
  showHex?: boolean
}

/** Custom dark DAW color swatch trigger backed by a hidden-opacity `<input type="color">`. */
export function DawColorSwatch(props: DawColorSwatchProps) {
  const safeColor = props.value || '#00c8ff'
  return (
    <span
      className={['bdf-color-swatch', props.disabled ? 'disabled' : '', props.className || ''].filter(Boolean).join(' ')}
      title={props.title || safeColor}
    >
      <span className="bdf-color-chip" style={{ background: safeColor }} aria-hidden="true" />
      {props.showHex && <span className="bdf-color-hex">{safeColor.toUpperCase()}</span>}
      <input
        type="color"
        className="bdf-color-native"
        aria-label={props.ariaLabel}
        value={safeColor}
        disabled={props.disabled}
        onChange={event => props.onChange(event.target.value)}
      />
    </span>
  )
}
