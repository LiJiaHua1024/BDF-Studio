import { useEffect } from 'react'
import type { ReactNode } from 'react'
import { X } from 'lucide-react'
import { useI18n } from '../../i18n'

export interface DawModalProps {
  open: boolean
  title: string
  ariaLabel?: string
  width?: number
  className?: string
  onClose(): void
  closeOnEscape?: boolean
  children: ReactNode
  footer?: ReactNode
}

/** Unified dark-glass commercial DAW modal with Escape close and crisp two-column form support. */
export function DawModal(props: DawModalProps) {
  const { t } = useI18n()
  useEffect(() => {
    if (!props.open || props.closeOnEscape === false) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        props.onClose()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [props.open, props.closeOnEscape, props.onClose])

  if (!props.open) return null

  return (
    <div className="oa-modal-backdrop" onClick={props.onClose}>
      <section
        className={`oa-modal ${props.className || ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={props.ariaLabel || props.title}
        style={props.width ? { width: props.width } : undefined}
        onClick={event => event.stopPropagation()}
        onKeyDown={event => event.stopPropagation()}
      >
        <header className="oa-modal-header">
          <h3 className="oa-modal-title">{props.title}</h3>
          <button type="button" className="oa-modal-close" aria-label={t('Close {title}', { title: props.title })} onClick={props.onClose}>
            <X size={14} />
          </button>
        </header>
        <div className="oa-modal-body">{props.children}</div>
        {props.footer && <footer className="oa-modal-footer">{props.footer}</footer>}
      </section>
    </div>
  )
}
