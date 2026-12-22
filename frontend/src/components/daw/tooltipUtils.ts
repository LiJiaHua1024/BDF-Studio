export interface ParsedTooltip {
  label: string
  shortcut: string | null
}

export interface RectLike {
  left: number
  top: number
  right: number
  bottom: number
  width: number
  height: number
}

export interface TooltipPosition {
  left: number
  top: number
  placement: 'top' | 'bottom'
  arrowLeft: number
}

const SINGLE_KEY_RE = /^(?:[A-Z0-9?/,.\[\]\-+\\]|F(?:1[0-2]|[1-9])|Space|Esc|Escape|Enter|Return|Tab|Backspace|Delete|Del|Home|End|PgUp|PgDn|Up|Down|Left|Right|↑|↓|←|→)$/
const MODIFIER_TOKEN_RE = /^(?:Ctrl|Cmd|Command|Meta|Alt|Option|Opt|Shift|Ctrl\/⌘|⌘|⌃|⌥|⇧)$/i

function isSingleShortcutCombo(candidate: string): boolean {
  const trimmed = candidate.trim()
  if (!trimmed || trimmed.length > 26) return false
  if (/[;。，！？]/.test(trimmed)) return false
  const parts = trimmed.split(/\s*\+\s*/).filter(Boolean)
  if (!parts.length || parts.length > 4) return false
  if (parts.length === 1) {
    return SINGLE_KEY_RE.test(parts[0])
  }
  const last = parts[parts.length - 1]
  const mods = parts.slice(0, -1)
  return mods.every(part => MODIFIER_TOKEN_RE.test(part)) && SINGLE_KEY_RE.test(last)
}

export function isShortcutBadgeText(candidate: string): boolean {
  const trimmed = candidate.trim()
  if (!trimmed || trimmed.length > 36) return false
  const variants = trimmed.split(/\s+\/\s+/)
  if (variants.length > 2) return false
  return variants.every(isSingleShortcutCombo)
}

export function parseTooltipContent(raw: string): ParsedTooltip {
  const text = String(raw || '').replace(/\s+/g, ' ').trim()
  if (!text) return { label: '', shortcut: null }

  const dashIndex = text.lastIndexOf(' — ')
  if (dashIndex > 0) {
    const label = text.slice(0, dashIndex).trim()
    const candidate = text.slice(dashIndex + 3).trim()
    if (label && isShortcutBadgeText(candidate)) {
      return { label, shortcut: candidate }
    }
  }

  const parenMatch = text.match(/^(.*?)\s*\(([^()]{1,26})\)$/)
  if (parenMatch) {
    const label = parenMatch[1].trim()
    const candidate = parenMatch[2].trim()
    if (label && !label.endsWith(';') && isShortcutBadgeText(candidate)) {
      return { label, shortcut: candidate }
    }
  }

  return { label: text, shortcut: null }
}

export function computeTooltipPosition(
  anchor: RectLike,
  tipSize: { width: number; height: number },
  viewport: { width: number; height: number },
  margin = 8,
  gap = 8,
): TooltipPosition {
  const tipWidth = Math.max(1, tipSize.width)
  const tipHeight = Math.max(1, tipSize.height)
  const vw = Math.max(margin * 2 + 1, viewport.width)
  const vh = Math.max(margin * 2 + 1, viewport.height)

  const spaceAbove = anchor.top - gap - margin
  const spaceBelow = vh - anchor.bottom - gap - margin

  let placement: 'top' | 'bottom'
  if (anchor.top < 56) {
    placement = spaceBelow >= tipHeight || spaceBelow >= spaceAbove ? 'bottom' : 'top'
  } else if (vh - anchor.bottom < Math.max(tipHeight + gap + margin, 96)) {
    placement = spaceAbove >= tipHeight || spaceAbove >= spaceBelow ? 'top' : 'bottom'
  } else if (spaceBelow >= tipHeight) {
    placement = 'bottom'
  } else if (spaceAbove >= tipHeight) {
    placement = 'top'
  } else {
    placement = spaceBelow >= spaceAbove ? 'bottom' : 'top'
  }

  const rawTop = placement === 'bottom'
    ? anchor.bottom + gap
    : anchor.top - tipHeight - gap
  const top = Math.round(Math.max(margin, Math.min(vh - tipHeight - margin, rawTop)))

  const anchorCenterX = anchor.left + anchor.width / 2
  const rawLeft = anchorCenterX - tipWidth / 2
  const maxLeft = Math.max(margin, vw - tipWidth - margin)
  const left = Math.round(Math.max(margin, Math.min(maxLeft, rawLeft)))

  const minArrow = Math.min(12, tipWidth / 2)
  const maxArrow = Math.max(minArrow, tipWidth - minArrow)
  const arrowLeft = Math.round(Math.max(minArrow, Math.min(maxArrow, anchorCenterX - left)))

  return { left, top, placement, arrowLeft }
}
