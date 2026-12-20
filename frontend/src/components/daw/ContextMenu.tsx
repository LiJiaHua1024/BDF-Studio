import type { ReactNode } from 'react'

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
  const estWidth = 200
  const estHeight = props.items.length * 29 + 12
  const left = Math.max(8, Math.min((typeof window !== 'undefined' ? window.innerWidth : 1440) - estWidth - 8, props.x))
  const top = Math.max(8, Math.min((typeof window !== 'undefined' ? window.innerHeight : 900) - estHeight - 8, props.y))

  return (
    <div
      className={`bdf-context-menu ${props.className || ''}`}
      role="menu"
      style={{ left, top }}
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
