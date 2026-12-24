import { useId, useState } from 'react'
import type { ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'

export interface DawDisclosureProps {
  summary: ReactNode
  children: ReactNode
  defaultOpen?: boolean
  open?: boolean
  onToggle?(open: boolean): void
  className?: string
  summaryClassName?: string
  contentClassName?: string
  ariaLabel?: string
  title?: string
  hideChevron?: boolean
}

/** Controlled/uncontrolled dark DAW disclosure panel replacing native `<details>/<summary>`. */
export function DawDisclosure(props: DawDisclosureProps) {
  const contentId = useId()
  const [internalOpen, setInternalOpen] = useState(Boolean(props.defaultOpen))
  const isOpen = props.open !== undefined ? props.open : internalOpen

  function toggle() {
    const next = !isOpen
    if (props.open === undefined) setInternalOpen(next)
    props.onToggle?.(next)
  }

  return (
    <div
      className={['bdf-disclosure', isOpen ? 'open' : '', props.className || ''].filter(Boolean).join(' ')}
      data-open={isOpen ? 'true' : 'false'}
    >
      <button
        type="button"
        className={['bdf-disclosure-summary', props.summaryClassName || ''].filter(Boolean).join(' ')}
        aria-expanded={isOpen}
        aria-controls={contentId}
        aria-label={props.ariaLabel}
        title={props.title}
        onClick={toggle}
      >
        {!props.hideChevron && <ChevronRight size={12} className="bdf-disclosure-chevron" aria-hidden="true" />}
        <span className="bdf-disclosure-summary-inner">{props.summary}</span>
      </button>
      <div
        id={contentId}
        hidden={!isOpen}
        className={['bdf-disclosure-content', props.contentClassName || ''].filter(Boolean).join(' ')}
      >
        {props.children}
      </div>
    </div>
  )
}
