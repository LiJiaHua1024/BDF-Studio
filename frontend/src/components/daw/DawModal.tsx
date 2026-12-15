import { useRef } from 'react'
import type { ReactNode } from 'react'
import { X } from 'lucide-react'
import { useI18n } from '../../i18n'
import { isImeComposing } from '../../shortcuts'
import { useDismissibleLayer } from '../../hooks/useDismissibleLayer'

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
  const modalRef = useRef<HTMLElement | null>(null)
  useDismissibleLayer(props.open, props.onClose, modalRef, {
    ignoreSelectors: ['.oa-select-menu'],
    closeOnEscape: props.closeOnEscape !== false,
  })

  if (!props.open) return null

  return (
    <div className="oa-modal-backdrop">
      <section
        ref={modalRef}
        className={`oa-modal ${props.className || ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={props.ariaLabel || props.title}
        style={props.width ? { width: props.width } : undefined}
        onClick={event => event.stopPropagation()}
        onKeyDown={event => {
          if (isImeComposing(event)) return
          if (event.key !== 'Escape') event.stopPropagation()
        }}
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
