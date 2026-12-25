import { useEffect, useRef } from 'react'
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

const activeModalStack: symbol[] = []

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not(:disabled)',
  'input:not(:disabled):not([type="hidden"])',
  'select:not(:disabled)',
  'textarea:not(:disabled)',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

function getFocusableElements(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(el => {
    if (el.getAttribute('aria-hidden') === 'true') return false
    if (el.closest('[hidden], [inert]')) return false
    if (el.tabIndex < 0) return false
    return true
  })
}

function focusInitialDialogElement(modal: HTMLElement) {
  if (typeof document !== 'undefined' && modal.contains(document.activeElement)) return
  const body = modal.querySelector<HTMLElement>('.bdf-modal-body')
  const footer = modal.querySelector<HTMLElement>('.bdf-modal-footer')
  const bodyFocusable = body ? getFocusableElements(body) : []
  const footerFocusable = footer ? getFocusableElements(footer) : []
  const target = bodyFocusable[0] || footerFocusable[0] || getFocusableElements(modal)[0] || modal
  target.focus({ preventScroll: true })
}

function handleDialogTabKey(event: KeyboardEvent, modal: HTMLElement | null) {
  if (!modal || event.key !== 'Tab' || event.defaultPrevented) return
  const targetEl = event.target as HTMLElement | null
  if (targetEl?.closest?.('.bdf-select-menu')) return
  const focusables = getFocusableElements(modal)
  if (!focusables.length) {
    event.preventDefault()
    modal.focus()
    return
  }
  const active = typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null
  const first = focusables[0]
  const last = focusables[focusables.length - 1]
  if (event.shiftKey) {
    if (!active || active === first || !modal.contains(active)) {
      event.preventDefault()
      last.focus()
    }
  } else if (!active || active === last || !modal.contains(active)) {
    event.preventDefault()
    first.focus()
  }
}

/** Unified dark-glass commercial DAW modal with Escape close, focus trap, and crisp two-column form support. */
export function DawModal(props: DawModalProps) {
  const { t } = useI18n()
  const modalRef = useRef<HTMLElement | null>(null)
  const previousFocusRef = useRef<HTMLElement | null>(null)
  const wasOpenRef = useRef(false)
  const modalIdRef = useRef<symbol | null>(null)
  if (!modalIdRef.current) modalIdRef.current = Symbol('DawModal')

  // Capture triggering element BEFORE React commits child autoFocus inputs into the DOM.
  if (props.open && !wasOpenRef.current && typeof document !== 'undefined') {
    const active = document.activeElement as HTMLElement | null
    if (active && active !== document.body && active !== document.documentElement) {
      previousFocusRef.current = active
    } else {
      previousFocusRef.current = active
    }
  }
  wasOpenRef.current = props.open

  useDismissibleLayer(props.open, props.onClose, modalRef, {
    ignoreSelectors: ['.bdf-select-menu'],
    closeOnEscape: props.closeOnEscape !== false,
  })

  useEffect(() => {
    if (!props.open) return
    const modalId = modalIdRef.current!
    activeModalStack.push(modalId)
    const modal = modalRef.current
    if (!previousFocusRef.current || (modal && modal.contains(previousFocusRef.current))) {
      const active = typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null
      if (active && (!modal || !modal.contains(active))) {
        previousFocusRef.current = active
      }
    }
    const body = modal?.querySelector<HTMLElement>('.bdf-modal-body') ?? null
    if (body) body.scrollTop = 0
    if (modal) focusInitialDialogElement(modal)
    const resetFrame = typeof window !== 'undefined' ? window.requestAnimationFrame(() => {
      if (body) body.scrollTop = 0
    }) : 0

    const isTopModal = () => activeModalStack[activeModalStack.length - 1] === modalId

    const onDocumentKeyDown = (event: KeyboardEvent) => {
      if (!isTopModal()) return
      if (isImeComposing(event)) return
      const currentModal = modalRef.current
      if (!currentModal) return
      const targetEl = event.target instanceof Element ? event.target : null
      if (event.key === 'Tab') {
        if (targetEl?.closest('.bdf-select-menu')) return
        handleDialogTabKey(event, currentModal)
        event.stopPropagation()
        return
      }
      if (event.key !== 'Escape' && !targetEl?.closest('.bdf-select-menu')) {
        event.stopPropagation()
      }
    }

    const onDocumentFocusIn = (event: FocusEvent) => {
      if (!isTopModal()) return
      const currentModal = modalRef.current
      if (!currentModal) return
      const target = event.target instanceof Element ? event.target : null
      if (!target) return
      if (currentModal.contains(target)) return
      if (target.closest('.bdf-select-menu')) return
      focusInitialDialogElement(currentModal)
    }

    document.addEventListener('keydown', onDocumentKeyDown)
    document.addEventListener('focusin', onDocumentFocusIn)
    return () => {
      if (resetFrame && typeof window !== 'undefined') window.cancelAnimationFrame(resetFrame)
      document.removeEventListener('keydown', onDocumentKeyDown)
      document.removeEventListener('focusin', onDocumentFocusIn)
      const idx = activeModalStack.lastIndexOf(modalId)
      if (idx >= 0) activeModalStack.splice(idx, 1)
      const previous = previousFocusRef.current
      previousFocusRef.current = null
      if (previous && previous.isConnected !== false && typeof previous.focus === 'function') {
        previous.focus({ preventScroll: true })
        if (typeof window !== 'undefined' && typeof document !== 'undefined' && document.activeElement !== previous) {
          window.requestAnimationFrame(() => {
            if (previous.isConnected !== false) previous.focus({ preventScroll: true })
          })
        }
      }
    }
  }, [props.open])

  if (!props.open) return null

  return (
    <div className="bdf-modal-backdrop">
      <section
        ref={modalRef}
        className={`bdf-modal ${props.className || ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={props.ariaLabel || props.title}
        tabIndex={-1}
        style={props.width ? { width: props.width } : undefined}
        onClick={event => event.stopPropagation()}
        onKeyDown={event => {
          if (isImeComposing(event)) return
          if (event.key === 'Tab') handleDialogTabKey(event.nativeEvent, modalRef.current)
          if (event.key !== 'Escape') event.stopPropagation()
        }}
      >
        <header className="bdf-modal-header">
          <h3 className="bdf-modal-title">{props.title}</h3>
          <button type="button" className="bdf-modal-close" aria-label={t('Close {title}', { title: props.title })} onClick={props.onClose}>
            <X size={14} />
          </button>
        </header>
        <div className="bdf-modal-body">{props.children}</div>
        {props.footer && <footer className="bdf-modal-footer">{props.footer}</footer>}
      </section>
    </div>
  )
}
