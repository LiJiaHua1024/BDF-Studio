import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type MouseEventHandler, type MutableRefObject, type PointerEventHandler, type ReactNode } from 'react'

export interface ContextMenuItem {
  id: string
  label: string
  shortcut?: string
  danger?: boolean
  disabled?: boolean
  icon?: ReactNode
  onSelect(): void
}

export interface ContextMenuProps {
  x: number
  y: number
  className?: string
  items?: ContextMenuItem[]
  children?: ReactNode
  menuRef?: MutableRefObject<HTMLDivElement | null>
  style?: CSSProperties
  onClose?(): void
  onPointerDown?: PointerEventHandler<HTMLDivElement>
  onContextMenu?: MouseEventHandler<HTMLDivElement>
}

/** Viewport-clamped compact dark context menu with keyboard navigation and shortcut hints. */
export function ContextMenu(props: ContextMenuProps) {
  const menuRef = useRef<HTMLDivElement | null>(null)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])
  const items = props.items || []
  const estWidth = 248
  const estHeight = Math.max(120, items.length * 29 + 12)
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1440
  const vh = typeof window !== 'undefined' ? window.innerHeight : 900
  const initialLeft = Math.max(8, Math.min(vw - estWidth - 8, props.x))
  const initialTop = Math.max(8, Math.min(vh - estHeight - 8, props.y))
  const [pos, setPos] = useState({ left: initialLeft, top: initialTop })
  const [focusedIndex, setFocusedIndex] = useState(() => items.findIndex(item => !item.disabled))

  useLayoutEffect(() => {
    const el = menuRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const winW = window.innerWidth
    const winH = window.innerHeight
    const nextLeft = Math.max(8, Math.min(winW - rect.width - 8, props.x))
    const nextTop = Math.max(8, Math.min(winH - rect.height - 8, props.y))
    setPos(prev => (prev.left === nextLeft && prev.top === nextTop ? prev : { left: nextLeft, top: nextTop }))
  }, [props.x, props.y, props.items])

  useEffect(() => {
    if (props.children !== undefined) {
      const el = menuRef.current
      if (!el) return
      const enabled = el.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')
      ;(enabled || el).focus({ preventScroll: true })
      return
    }
    const firstEnabled = items.findIndex(item => !item.disabled)
    setFocusedIndex(firstEnabled)
    if (firstEnabled >= 0) {
      itemRefs.current[firstEnabled]?.focus({ preventScroll: true })
    } else {
      menuRef.current?.focus({ preventScroll: true })
    }
  }, [props.items, props.x, props.y])

  function focusNext(delta: 1 | -1) {
    if (props.children !== undefined) {
      const el = menuRef.current
      if (!el) return
      const menuItems = Array.from(el.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)'))
      if (!menuItems.length) return
      const current = menuItems.indexOf(document.activeElement as HTMLElement)
      const next = current < 0 ? (delta > 0 ? 0 : menuItems.length - 1) : (current + delta + menuItems.length) % menuItems.length
      menuItems[next]?.focus({ preventScroll: true })
      return
    }
    const len = items.length
    if (!len) return
    const start = focusedIndex >= 0 && focusedIndex < len ? focusedIndex : (delta > 0 ? -1 : 0)
    for (let step = 1; step <= len; step++) {
      const idx = (start + delta * step + len) % len
      if (!items[idx].disabled) {
        setFocusedIndex(idx)
        itemRefs.current[idx]?.focus({ preventScroll: true })
        return
      }
    }
  }

  function onMenuKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      props.onClose?.()
      return
    }
    const active = document.activeElement
    if (active instanceof Element && active.closest('input, textarea, select, [role="slider"]')) {
      return
    }
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      focusNext(1)
      return
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      focusNext(-1)
      return
    }
    if (event.key === 'Home') {
      event.preventDefault()
      if (props.children !== undefined) {
        const first = menuRef.current?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')
        first?.focus({ preventScroll: true })
        return
      }
      const idx = items.findIndex(item => !item.disabled)
      if (idx >= 0) {
        setFocusedIndex(idx)
        itemRefs.current[idx]?.focus({ preventScroll: true })
      }
      return
    }
    if (event.key === 'End') {
      event.preventDefault()
      if (props.children !== undefined) {
        const list = menuRef.current ? Array.from(menuRef.current.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)')) : []
        list[list.length - 1]?.focus({ preventScroll: true })
        return
      }
      for (let idx = items.length - 1; idx >= 0; idx--) {
        if (!items[idx].disabled) {
          setFocusedIndex(idx)
          itemRefs.current[idx]?.focus({ preventScroll: true })
          break
        }
      }
      return
    }
    if (props.children === undefined && (event.key === 'Enter' || event.key === ' ')) {
      const item = focusedIndex >= 0 ? items[focusedIndex] : undefined
      if (item && !item.disabled) {
        event.preventDefault()
        item.onSelect()
        props.onClose?.()
      }
    }
  }

  return (
    <div
      ref={el => {
        menuRef.current = el
        if (props.menuRef) props.menuRef.current = el
      }}
      className={`bdf-context-menu ${props.className || ''}`}
      role="menu"
      tabIndex={-1}
      style={{ left: pos.left, top: pos.top, ...props.style }}
      onClick={event => event.stopPropagation()}
      onPointerDown={props.onPointerDown}
      onContextMenu={props.onContextMenu}
      onKeyDown={onMenuKeyDown}
    >
      {props.children !== undefined ? props.children : items.map((item, idx) => (
        <button
          key={item.id}
          ref={el => { itemRefs.current[idx] = el }}
          type="button"
          role="menuitem"
          tabIndex={focusedIndex === idx ? 0 : -1}
          disabled={item.disabled}
          className={`bdf-context-item ${item.danger ? 'danger' : ''}`}
          onMouseEnter={() => { if (!item.disabled) setFocusedIndex(idx) }}
          onClick={() => {
            item.onSelect()
            props.onClose?.()
          }}
        >
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            {item.icon}
            <span>{item.label}</span>
          </span>
          {item.shortcut && <span className="bdf-context-shortcut">{item.shortcut}</span>}
        </button>
      ))}
    </div>
  )
}
