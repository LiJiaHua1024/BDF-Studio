export interface DawColorSwatchProps {
  value: string
  onChange(value: string): void
  ariaLabel?: string
  title?: string
  className?: string
  disabled?: boolean
  showHex?: boolean
}

export function normalizeHexColor(raw: string | undefined, fallback = '#00c8ff'): string {
  const text = String(raw || '').trim()
  if (/^#[0-9a-f]{6}$/i.test(text)) return text.toLowerCase()
  const shortMatch = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/i.exec(text)
  if (shortMatch) {
    return `#${shortMatch[1]}${shortMatch[1]}${shortMatch[2]}${shortMatch[2]}${shortMatch[3]}${shortMatch[3]}`.toLowerCase()
  }
  const rgbMatch = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})/i.exec(text)
  if (rgbMatch) {
    const toHex = (val: string) => Math.max(0, Math.min(255, Number(val))).toString(16).padStart(2, '0')
    return `#${toHex(rgbMatch[1])}${toHex(rgbMatch[2])}${toHex(rgbMatch[3])}`
  }
  return fallback
}

/** Custom dark DAW color swatch trigger backed by a hidden-opacity `<input type="color">`. */
export function DawColorSwatch(props: DawColorSwatchProps) {
  const safeColor = normalizeHexColor(props.value, '#00c8ff')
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
