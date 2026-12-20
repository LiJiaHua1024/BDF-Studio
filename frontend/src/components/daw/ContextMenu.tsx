import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'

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

/** Viewport-clamped compact dark context menu with optional shortcut hints. */
export function ContextMenu(props: ContextMenuProps) {
  const menuRef = useRef<HTMLDivElement | null>(null)
  const estWidth = 200
  const estHeight = props.items.length * 29 + 12
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1440
  const vh = typeof window !== 'undefined' ? window.innerHeight : 900
  const initialLeft = Math.max(8, Math.min(vw - estWidth - 8, props.x))
  const initialTop = Math.max(8, Math.min(vh - estHeight - 8, props.y))
  const [pos, setPos] = useState({ left: initialLeft, top: initialTop })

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

  return (
    <div
      ref={menuRef}
      className={`bdf-context-menu ${props.className || ''}`}
      role="menu"
      style={{ left: pos.left, top: pos.top }}
      onClick={event => event.stopPropagation()}
    >
      {props.items.map(item => (
        <button
          key={item.id}
          type="button"
          role="menuitem"
          disabled={item.disabled}
          className={`bdf-context-item ${item.danger ? 'danger' : ''}`}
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
