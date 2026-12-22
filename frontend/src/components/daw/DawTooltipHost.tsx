import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { computeTooltipPosition, parseTooltipContent, type TooltipPosition } from './tooltipUtils'

const STASH_ATTR = 'data-bdf-title-stash'
const CUSTOM_ATTR = 'data-bdf-tooltip'
const COLD_DELAY_MS = 320
const WARM_DELAY_MS = 70
const WARM_WINDOW_MS = 380

interface ActiveTooltipState {
  anchor: Element
  text: string
  position: TooltipPosition | null
}

function getEffectiveCssZoom(): number {
  if (typeof document === 'undefined') return 1
  const raw = document.documentElement.style.zoom
  if (!raw) return 1
  const parsed = Number.parseFloat(raw)
  return Number.isFinite(parsed) && parsed > 0.25 && parsed < 4 ? parsed : 1
}

function readTooltipText(el: Element): string {
  const custom = el.getAttribute(CUSTOM_ATTR)
  if (custom && custom.trim()) return custom.trim()
  const stashed = el.getAttribute(STASH_ATTR)
  if (stashed && stashed.trim()) return stashed.trim()
  const native = el.getAttribute('title')
  if (native && native.trim()) return native.trim()
  return ''
}

function findTooltipAnchorFromNode(node: EventTarget | null): Element | null {
  let cur: Element | null = node instanceof Element
    ? node
    : (node instanceof Node ? node.parentElement : null)
  while (cur && cur !== document.documentElement) {
    if (cur.classList?.contains('bdf-tooltip')) return null
    if (readTooltipText(cur)) return cur
    cur = cur.parentElement
  }
  return null
}

function resolvePointerAnchor(event: PointerEvent): Element | null {
  if (Number.isFinite(event.clientX) && Number.isFinite(event.clientY) && typeof document.elementFromPoint === 'function') {
    const hit = document.elementFromPoint(event.clientX, event.clientY)
    if (hit) {
      const fromPoint = findTooltipAnchorFromNode(hit)
      if (fromPoint) return fromPoint
    }
  }
  return findTooltipAnchorFromNode(event.target)
}

function isTextInputElement(el: Element): boolean {
  const tag = el.tagName
  if (tag === 'TEXTAREA') return true
  if (tag === 'INPUT') {
    const type = (el.getAttribute('type') || 'text').toLowerCase()
    return type === 'text' || type === 'search' || type === 'email' || type === 'password' || type === 'url' || type === 'number'
  }
  return (el as HTMLElement).isContentEditable === true
}

export function DawTooltipHost() {
  const [tooltip, setTooltip] = useState<ActiveTooltipState | null>(null)
  const tooltipRef = useRef<HTMLDivElement | null>(null)
  const activeAnchorRef = useRef<Element | null>(null)
  const suppressedAnchorRef = useRef<Element | null>(null)
  const suppressedPointRef = useRef<{ x: number; y: number } | null>(null)
  const visibleAnchorRef = useRef<Element | null>(null)
  const stashedElementsRef = useRef<Element[]>([])
  const observerRef = useRef<MutationObserver | null>(null)
  const showTimerRef = useRef<number | null>(null)
  const warmUntilRef = useRef<number>(0)

  visibleAnchorRef.current = tooltip?.anchor ?? null

  useEffect(() => {
    if (typeof document === 'undefined' || typeof window === 'undefined') return

    const clearShowTimer = () => {
      if (showTimerRef.current !== null) {
        window.clearTimeout(showTimerRef.current)
        showTimerRef.current = null
      }
    }

    const restoreStashedTitles = () => {
      observerRef.current?.disconnect()
      observerRef.current = null
      const stashed = stashedElementsRef.current
      stashedElementsRef.current = []
      for (const el of stashed) {
        const saved = el.getAttribute(STASH_ATTR)
        el.removeAttribute(STASH_ATTR)
        if (saved !== null && el.isConnected && !el.hasAttribute('title')) {
          el.setAttribute('title', saved)
        }
      }
    }

    const stashAncestorTitles = (startEl: Element) => {
      restoreStashedTitles()
      const stashed: Element[] = []
      let cur: Element | null = startEl
      while (cur && cur !== document.documentElement) {
        const native = cur.getAttribute('title')
        if (native !== null) {
          cur.setAttribute(STASH_ATTR, native)
          cur.removeAttribute('title')
          stashed.push(cur)
        }
        cur = cur.parentElement
      }
      stashedElementsRef.current = stashed
      if (stashed.length > 0 && typeof MutationObserver !== 'undefined') {
        const observer = new MutationObserver(records => {
          for (const rec of records) {
            if (rec.type !== 'attributes' || rec.attributeName !== 'title') continue
            const target = rec.target as Element
            const updated = target.getAttribute('title')
            if (updated !== null) {
              target.setAttribute(STASH_ATTR, updated)
              target.removeAttribute('title')
              if (target === visibleAnchorRef.current) {
                const nextText = readTooltipText(target)
                setTooltip(prev => (prev && prev.anchor === target
                  ? (nextText ? { ...prev, text: nextText } : null)
                  : prev))
              }
            }
          }
        })
        for (const el of stashed) {
          observer.observe(el, { attributes: true, attributeFilter: ['title'] })
        }
        observerRef.current = observer
      }
    }

    const hideTooltip = (markWarm = false) => {
      clearShowTimer()
      if (markWarm && visibleAnchorRef.current) {
        warmUntilRef.current = Date.now() + WARM_WINDOW_MS
      }
      setTooltip(prev => (prev ? null : prev))
    }

    const dismissAll = (suppressCurrent = false, point: { x: number; y: number } | null = null) => {
      if (suppressCurrent && activeAnchorRef.current) {
        suppressedAnchorRef.current = activeAnchorRef.current
        suppressedPointRef.current = point
      } else if (!suppressCurrent) {
        suppressedAnchorRef.current = null
        suppressedPointRef.current = null
      }
      activeAnchorRef.current = null
      hideTooltip(false)
      restoreStashedTitles()
    }

    const scheduleShow = (anchor: Element) => {
      clearShowTimer()
      const text = readTooltipText(anchor)
      if (!text) return
      const isWarm = visibleAnchorRef.current !== null || Date.now() < warmUntilRef.current
      const delay = isWarm ? WARM_DELAY_MS : COLD_DELAY_MS
      showTimerRef.current = window.setTimeout(() => {
        showTimerRef.current = null
        if (activeAnchorRef.current !== anchor || !anchor.isConnected) return
        const latest = readTooltipText(anchor)
        if (!latest) return
        setTooltip({ anchor, text: latest, position: null })
      }, delay)
    }

    const handlePointer = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return
      const anchor = resolvePointerAnchor(event)
      if (!anchor) {
        if (activeAnchorRef.current || stashedElementsRef.current.length > 0 || visibleAnchorRef.current) {
          activeAnchorRef.current = null
          suppressedAnchorRef.current = null
          suppressedPointRef.current = null
          hideTooltip(true)
          restoreStashedTitles()
        }
        return
      }

      if (anchor === suppressedAnchorRef.current) {
        // After a click, ignore layout-shift/reflow pointerover and sub-2px jitter
        // so dynamic title updates (and DOM title queries) remain intact while stationary.
        const pt = suppressedPointRef.current
        const moved = event.type === 'pointermove'
          && pt !== null
          && Math.hypot(event.clientX - pt.x, event.clientY - pt.y) > 2
        if (!moved) return
        activeAnchorRef.current = anchor
        if (anchor.hasAttribute('title')) {
          stashAncestorTitles(anchor)
        }
        hideTooltip(false)
        return
      }

      if (anchor === activeAnchorRef.current) {
        // Guard against a fresh title attribute added while actively hovered.
        if (anchor.hasAttribute('title')) {
          stashAncestorTitles(anchor)
        }
        return
      }

      if (suppressedAnchorRef.current && anchor !== suppressedAnchorRef.current) {
        suppressedAnchorRef.current = null
        suppressedPointRef.current = null
      }

      activeAnchorRef.current = anchor
      stashAncestorTitles(anchor)

      if (visibleAnchorRef.current && visibleAnchorRef.current !== anchor) {
        warmUntilRef.current = Date.now() + WARM_WINDOW_MS
        setTooltip(null)
      }
      scheduleShow(anchor)
    }

    const handlePointerDown = (event: PointerEvent) => {
      dismissAll(true, { x: event.clientX, y: event.clientY })
    }

    const handleImmediateDismiss = () => {
      dismissAll(false)
    }

    const handleVisibilityChange = () => {
      if (document.hidden) dismissAll(false)
    }

    const handleFocusIn = (event: FocusEvent) => {
      const target = event.target instanceof Element ? event.target : null
      if (!target || isTextInputElement(target)) return
      let focusVisible = false
      try {
        focusVisible = target.matches(':focus-visible')
      } catch {
        focusVisible = false
      }
      if (!focusVisible) return
      const anchor = findTooltipAnchorFromNode(target)
      if (!anchor) return
      activeAnchorRef.current = anchor
      scheduleShow(anchor)
    }

    const handleFocusOut = () => {
      if (!stashedElementsRef.current.length) {
        activeAnchorRef.current = null
        hideTooltip(false)
      }
    }

    document.addEventListener('pointerover', handlePointer, true)
    document.addEventListener('pointermove', handlePointer, true)
    document.addEventListener('pointerdown', handlePointerDown, true)
    document.addEventListener('pointercancel', handleImmediateDismiss, true)
    document.addEventListener('keydown', handleImmediateDismiss, true)
    document.addEventListener('wheel', handleImmediateDismiss, { capture: true, passive: true })
    document.addEventListener('scroll', handleImmediateDismiss, { capture: true, passive: true })
    document.addEventListener('dragstart', handleImmediateDismiss, true)
    document.addEventListener('contextmenu', handleImmediateDismiss, true)
    document.addEventListener('focusin', handleFocusIn, true)
    document.addEventListener('focusout', handleFocusOut, true)
    document.addEventListener('visibilitychange', handleVisibilityChange)
    document.documentElement.addEventListener('mouseleave', handleImmediateDismiss)
    window.addEventListener('blur', handleImmediateDismiss)
    window.addEventListener('resize', handleImmediateDismiss)

    return () => {
      clearShowTimer()
      restoreStashedTitles()
      document.removeEventListener('pointerover', handlePointer, true)
      document.removeEventListener('pointermove', handlePointer, true)
      document.removeEventListener('pointerdown', handlePointerDown, true)
      document.removeEventListener('pointercancel', handleImmediateDismiss, true)
      document.removeEventListener('keydown', handleImmediateDismiss, true)
      document.removeEventListener('wheel', handleImmediateDismiss, true)
      document.removeEventListener('scroll', handleImmediateDismiss, true)
      document.removeEventListener('dragstart', handleImmediateDismiss, true)
      document.removeEventListener('contextmenu', handleImmediateDismiss, true)
      document.removeEventListener('focusin', handleFocusIn, true)
      document.removeEventListener('focusout', handleFocusOut, true)
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      document.documentElement.removeEventListener('mouseleave', handleImmediateDismiss)
      window.removeEventListener('blur', handleImmediateDismiss)
      window.removeEventListener('resize', handleImmediateDismiss)
    }
  }, [])

  useLayoutEffect(() => {
    if (!tooltip || !tooltipRef.current) return
    if (!tooltip.anchor.isConnected) {
      setTooltip(null)
      return
    }
    const zoom = getEffectiveCssZoom()
    const rawAnchor = tooltip.anchor.getBoundingClientRect()
    const rawTip = tooltipRef.current.getBoundingClientRect()
    if (rawAnchor.width === 0 && rawAnchor.height === 0) {
      setTooltip(null)
      return
    }
    const nextPos = computeTooltipPosition(
      {
        left: rawAnchor.left / zoom,
        top: rawAnchor.top / zoom,
        right: rawAnchor.right / zoom,
        bottom: rawAnchor.bottom / zoom,
        width: rawAnchor.width / zoom,
        height: rawAnchor.height / zoom,
      },
      {
        width: rawTip.width / zoom,
        height: rawTip.height / zoom,
      },
      {
        width: window.innerWidth / zoom,
        height: window.innerHeight / zoom,
      },
    )
    setTooltip(prev => {
      if (!prev || prev.anchor !== tooltip.anchor) return prev
      if (
        prev.position
        && prev.position.left === nextPos.left
        && prev.position.top === nextPos.top
        && prev.position.placement === nextPos.placement
        && prev.position.arrowLeft === nextPos.arrowLeft
      ) {
        return prev
      }
      return { ...prev, position: nextPos }
    })
  }, [tooltip?.anchor, tooltip?.text])

  if (!tooltip || typeof document === 'undefined') return null
  const parsed = parseTooltipContent(tooltip.text)
  if (!parsed.label) return null
  const pos = tooltip.position

  return createPortal(
    <div
      ref={tooltipRef}
      role="tooltip"
      className={`bdf-tooltip${pos ? ` is-ready is-${pos.placement}` : ''}`}
      style={pos ? { left: pos.left, top: pos.top } : { left: -9999, top: -9999, visibility: 'hidden' }}
    >
      <span className="bdf-tooltip-body">
        <span className="bdf-tooltip-label">{parsed.label}</span>
        {parsed.shortcut && <kbd className="bdf-tooltip-kbd">{parsed.shortcut}</kbd>}
      </span>
      {pos && (
        <span
          className="bdf-tooltip-arrow"
          aria-hidden="true"
          style={{ left: pos.arrowLeft }}
        />
      )}
    </div>,
    document.body,
  )
}
