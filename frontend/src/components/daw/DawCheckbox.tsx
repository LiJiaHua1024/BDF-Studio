import type { ReactNode } from 'react'
import { Check } from 'lucide-react'

export interface DawCheckboxProps {
  id?: string
  testId?: string
  checked: boolean
  onChange(checked: boolean): void
  label?: ReactNode
  ariaLabel?: string
  title?: string
  disabled?: boolean
  className?: string
  inputClassName?: string
}

/** Custom square DAW checkbox preserving native `<input type="checkbox">` Playwright hooks. */
export function DawCheckbox(props: DawCheckboxProps) {
  const classes = [
    'bdf-checkbox',
    props.checked ? 'checked' : '',
    props.disabled ? 'disabled' : '',
    props.className || '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <label className={classes} title={props.title}>
      <span className="bdf-checkbox-control">
        <input
          id={props.id}
          data-testid={props.testId}
          type="checkbox"
          className={['bdf-checkbox-native', props.inputClassName || ''].filter(Boolean).join(' ')}
          aria-label={props.ariaLabel}
          checked={props.checked}
          disabled={props.disabled}
          onChange={event => props.onChange(event.target.checked)}
        />
        <span className="bdf-checkbox-box" aria-hidden="true">
          {props.checked && <Check size={11} strokeWidth={2.8} />}
        </span>
      </span>
      {props.label !== undefined && props.label !== null && <span>{props.label}</span>}
    </label>
  )
}
