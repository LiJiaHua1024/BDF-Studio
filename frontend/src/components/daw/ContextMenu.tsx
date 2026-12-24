import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'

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
  items: ContextMenuItem[]
  onClose?(): void
}

/** Viewport-clamped compact dark context menu with keyboard navigation and shortcut hints. */
export function ContextMenu(props: ContextMenuProps) {
  const menuRef = useRef<HTMLDivElement | null>(null)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])
  const estWidth = 248
  const estHeight = props.items.length * 29 + 12
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1440
  const vh = typeof window !== 'undefined' ? window.innerHeight : 900
  const initialLeft = Math.max(8, Math.min(vw - estWidth - 8, props.x))
  const initialTop = Math.max(8, Math.min(vh - estHeight - 8, props.y))
  const [pos, setPos] = useState({ left: initialLeft, top: initialTop })
  const [focusedIndex, setFocusedIndex] = useState(() => props.items.findIndex(item => !item.disabled))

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
    const firstEnabled = props.items.findIndex(item => !item.disabled)
    setFocusedIndex(firstEnabled)
    if (firstEnabled >= 0) {
      itemRefs.current[firstEnabled]?.focus({ preventScroll: true })
    } else {
      menuRef.current?.focus({ preventScroll: true })
    }
  }, [props.items])

  function focusNext(delta: 1 | -1) {
    const len = props.items.length
    if (!len) return
    const start = focusedIndex >= 0 && focusedIndex < len ? focusedIndex : (delta > 0 ? -1 : 0)
    for (let step = 1; step <= len; step++) {
      const idx = (start + delta * step + len) % len
      if (!props.items[idx].disabled) {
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
      const idx = props.items.findIndex(item => !item.disabled)
      if (idx >= 0) {
        setFocusedIndex(idx)
        itemRefs.current[idx]?.focus({ preventScroll: true })
      }
      return
    }
    if (event.key === 'End') {
      event.preventDefault()
      for (let idx = props.items.length - 1; idx >= 0; idx--) {
        if (!props.items[idx].disabled) {
          setFocusedIndex(idx)
          itemRefs.current[idx]?.focus({ preventScroll: true })
          break
        }
      }
      return
    }
    if (event.key === 'Enter' || event.key === ' ') {
      const item = focusedIndex >= 0 ? props.items[focusedIndex] : undefined
      if (item && !item.disabled) {
        event.preventDefault()
        item.onSelect()
        props.onClose?.()
      }
    }
  }

  return (
    <div
      ref={menuRef}
      className={`bdf-context-menu ${props.className || ''}`}
      role="menu"
      tabIndex={-1}
      style={{ left: pos.left, top: pos.top }}
      onClick={event => event.stopPropagation()}
      onKeyDown={onMenuKeyDown}
    >
      {props.items.map((item, idx) => (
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
