import { useRef } from 'react'
import { Upload } from 'lucide-react'
import { useI18n } from '../../i18n'

export interface DawFileTriggerProps {
  accept?: string
  label?: string
  fileName?: string
  disabled?: boolean
  className?: string
  inputClassName?: string
  ariaLabel?: string
  onFile(file: File): void
}

/** Custom dark DAW file picker button backed by a hidden `<input type="file">`. */
export function DawFileTrigger(props: DawFileTriggerProps) {
  const { t } = useI18n()
  const inputRef = useRef<HTMLInputElement | null>(null)

  return (
    <div className={['bdf-file-trigger', props.className || ''].filter(Boolean).join(' ')}>
      <input
        ref={inputRef}
        hidden
        type="file"
        accept={props.accept}
        disabled={props.disabled}
        className={props.inputClassName}
        aria-label={props.ariaLabel || props.label || t('Choose file')}
        onChange={event => {
          const file = event.target.files?.[0]
          event.target.value = ''
          if (file) props.onFile(file)
        }}
      />
      <button
        type="button"
        className="bdf-file-trigger-btn"
        disabled={props.disabled}
        onClick={() => inputRef.current?.click()}
      >
        <Upload size={11} aria-hidden="true" />
        <span>{props.label || t('Choose file')}</span>
      </button>
      {props.fileName && (
        <span className="bdf-file-trigger-name" title={props.fileName}>
          {props.fileName}
        </span>
      )}
    </div>
  )
}
