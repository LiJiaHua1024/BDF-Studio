import { useEffect, useRef } from 'react'
import type { RefObject } from 'react'

export const DEFAULT_DISMISS_IGNORE_SELECTORS = [
  '.bdf-select-menu',
  '.bdf-modal',
  '.bdf-modal-backdrop',
]

export type DismissReason = 'pointer' | 'escape'

export interface DismissibleContainerLike {
  contains?(node: unknown): boolean
}

interface ClosestCapableTarget {
  closest?: (selector: string) => unknown
}

export function shouldDismissOnTarget(
  target: EventTarget | null,
  containers: Array<DismissibleContainerLike | null | undefined>,
  ignoreSelectors: string[] = DEFAULT_DISMISS_IGNORE_SELECTORS,
): boolean {
  if (!target) return false
  for (const container of containers) {
    if (container && typeof container.contains === 'function' && container.contains(target)) {
      return false
    }
  }
  const element = target as ClosestCapableTarget
  if (typeof element.closest === 'function') {
    for (const selector of ignoreSelectors) {
      if (element.closest(selector)) return false
    }
  }
  return true
}

export function shouldConsumeDismissalTarget(target: EventTarget | null): boolean {
  if (!target) return false
  const element = target as ClosestCapableTarget
  return typeof element.closest === 'function' && Boolean(element.closest('canvas'))
}

export function consumeDismissalPointerEvent(event: Pick<Event, 'preventDefault' | 'stopPropagation' | 'stopImmediatePropagation'>): void {
  event.preventDefault()
  event.stopPropagation()
  event.stopImmediatePropagation?.()
}

export type DismissEscapePolicy = boolean | ((event: KeyboardEvent) => boolean)

export interface DismissibleLayerRegistration {
  containers: () => Array<DismissibleContainerLike | null | undefined>
  ignoreSelectors: () => string[]
  shouldDismissTarget: (target: EventTarget | null) => boolean
  closeOnEscape: (event: KeyboardEvent) => boolean
  onClose: (reason: DismissReason) => void
}

interface ActiveDismissibleLayer extends DismissibleLayerRegistration {
  id: number
}

const activeLayers: ActiveDismissibleLayer[] = []
let nextLayerId = 1

function topmostLayer(): ActiveDismissibleLayer | undefined {
  return activeLayers[activeLayers.length - 1]
}

function targetInteractsWithLayer(layer: ActiveDismissibleLayer, target: EventTarget | null): boolean {
  return !shouldDismissOnTarget(target, layer.containers(), layer.ignoreSelectors())
}

function onDocumentPointerDown(event: PointerEvent): void {
  const layer = topmostLayer()
  if (!layer) return
  if (targetInteractsWithLayer(layer, event.target)) return
  if (!layer.shouldDismissTarget(event.target)) return
  if (shouldConsumeDismissalTarget(event.target)) consumeDismissalPointerEvent(event)
  layer.onClose('pointer')
}

function isImeComposingEvent(event: KeyboardEvent): boolean {
  const legacyKeyCode = (event as KeyboardEvent & { keyCode?: number }).keyCode
  return Boolean(event.isComposing || event.key === 'Process' || legacyKeyCode === 229)
}

function onWindowKeyDown(event: KeyboardEvent): void {
  if (isImeComposingEvent(event)) return
  if (event.key !== 'Escape' || event.defaultPrevented) return
  const layer = topmostLayer()
  if (!layer) return
  event.preventDefault()
  event.stopPropagation()
  event.stopImmediatePropagation()
  if (!layer.closeOnEscape(event)) return
  layer.onClose('escape')
}

function installGlobalDismissListeners(): void {
  if (typeof document !== 'undefined') document.addEventListener('pointerdown', onDocumentPointerDown, true)
  if (typeof window !== 'undefined') window.addEventListener('keydown', onWindowKeyDown)
}

export function registerDismissibleLayer(registration: DismissibleLayerRegistration): () => void {
  const layer: ActiveDismissibleLayer = { ...registration, id: nextLayerId++ }
  activeLayers.push(layer)
  return () => {
    const index = activeLayers.findIndex(item => item.id === layer.id)
    if (index >= 0) activeLayers.splice(index, 1)
  }
}

installGlobalDismissListeners()

export interface UseDismissibleLayerOptions {
  ignoreSelectors?: string[]
  closeOnEscape?: DismissEscapePolicy
  /** Return false for outside targets that intentionally should not dismiss this layer. */
  dismissTarget?: (target: EventTarget | null) => boolean
}

export function useDismissibleLayer(
  open: boolean,
  onClose: (reason?: DismissReason) => void,
  containerRefs: RefObject<HTMLElement | null> | Array<RefObject<HTMLElement | null>>,
  options?: UseDismissibleLayerOptions,
): void {
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose
  const refsRef = useRef(containerRefs)
  refsRef.current = containerRefs
  const optionsRef = useRef(options)
  optionsRef.current = options

  useEffect(() => {
    if (!open) return
    return registerDismissibleLayer({
      containers: () => {
        const refs = Array.isArray(refsRef.current) ? refsRef.current : [refsRef.current]
        return refs.map(ref => ref.current)
      },
      ignoreSelectors: () => optionsRef.current?.ignoreSelectors ?? DEFAULT_DISMISS_IGNORE_SELECTORS,
      shouldDismissTarget: target => optionsRef.current?.dismissTarget?.(target) ?? true,
      closeOnEscape: event => {
        const policy = optionsRef.current?.closeOnEscape
        if (typeof policy === 'function') return policy(event)
        return policy !== false
      },
      onClose: reason => onCloseRef.current(reason),
    })
  }, [open])
}
