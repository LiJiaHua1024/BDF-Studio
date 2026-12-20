import { useEffect, useId, useState, type MouseEvent } from 'react'
import {
  closeCurrentDesktopWindow,
  getCurrentDesktopWindowState,
  isFramelessDesktopChrome,
  isTauriDesktop,
  minimizeCurrentDesktopWindow,
  startDesktopWindowDragging,
  toggleMaximizeCurrentDesktopWindow,
  type DesktopWindowControlResult,
} from '../desktopBridge'
import { useI18n } from '../i18n'

const WINDOW_STATE_EVENT = 'bdf-studio:desktop-window-state'

export function BdfStudioMark({ size = 24, className = '' }: { size?: number; className?: string }) {
  const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const bgId = `bdf-bg-${rawId}`
  const cyanId = `bdf-cyan-${rawId}`
  return (
    <svg
      className={`bdf-mark bdf-studio-mark ${className}`.trim()}
      width={size}
      height={size}
      viewBox="0 0 512 512"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#132238" />
          <stop offset="100%" stopColor="#070B12" />
        </linearGradient>
        <linearGradient id={cyanId} gradientUnits="userSpaceOnUse" x1="254" y1="106" x2="382" y2="406">
          <stop offset="0%" stopColor="#00F5FF" />
          <stop offset="50%" stopColor="#00C8FF" />
          <stop offset="100%" stopColor="#268BFF" />
        </linearGradient>
      </defs>
      <rect x="24" y="24" width="464" height="464" rx="108" fill={`url(#${bgId})`} stroke="#00C8FF" strokeOpacity="0.28" strokeWidth="6" />
      <rect x="128" y="106" width="76" height="300" rx="16" fill="#080B10" stroke="#E8F3FF" strokeWidth="12" />
      <line x1="128" y1="156" x2="204" y2="156" stroke="#E8F3FF" strokeWidth="7" />
      <line x1="128" y1="206" x2="204" y2="206" stroke="#E8F3FF" strokeWidth="7" />
      <line x1="128" y1="256" x2="204" y2="256" stroke="#E8F3FF" strokeWidth="7" />
      <line x1="128" y1="306" x2="204" y2="306" stroke="#E8F3FF" strokeWidth="7" />
      <line x1="128" y1="356" x2="204" y2="356" stroke="#E8F3FF" strokeWidth="7" />
      <g fill="none" stroke={`url(#${cyanId})`} strokeWidth="14" strokeLinecap="butt" strokeLinejoin="round">
        <path d="M 270 122 L 308 122 A 74 67 0 0 1 308 256 L 270 256" />
        <path d="M 308 256 A 74 67 0 0 1 308 390 L 270 390" />
        <circle cx="254" cy="122" r="18" />
        <circle cx="254" cy="256" r="18" />
        <circle cx="254" cy="390" r="18" />
      </g>
    </svg>
  )
}

export const OpenAceMark = BdfStudioMark

function WindowControlGlyph({ kind }: { kind: 'minimize' | 'maximize' | 'restore' | 'close' }) {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" focusable="false">
      {kind === 'minimize' && <path d="M2.5 8.5H9.5" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />}
      {kind === 'maximize' && <rect x="2.5" y="2.5" width="7" height="7" rx="1" fill="none" stroke="currentColor" strokeWidth="1.25" />}
      {kind === 'restore' && (
        <g fill="none" stroke="currentColor" strokeWidth="1.15" strokeLinejoin="round">
          <path d="M4.25 2.5H9.5V7.75" />
          <rect x="2.5" y="4.25" width="5.25" height="5.25" rx="0.8" />
        </g>
      )}
      {kind === 'close' && (
        <g stroke="currentColor" strokeWidth="1.35" strokeLinecap="round">
          <path d="M3 3L9 9" />
          <path d="M9 3L3 9" />
        </g>
      )}
    </svg>
  )
}

function publishWindowState(result: DesktopWindowControlResult | null) {
  if (typeof window === 'undefined' || typeof result?.maximized !== 'boolean') return
  window.dispatchEvent(new CustomEvent(WINDOW_STATE_EVENT, { detail: { maximized: result.maximized } }))
}

function minimizeDesktopWindow() {
  void minimizeCurrentDesktopWindow()
}

function toggleDesktopWindowMaximize() {
  void toggleMaximizeCurrentDesktopWindow().then(publishWindowState)
}

function closeDesktopWindow() {
  void closeCurrentDesktopWindow()
}

function useDesktopWindowActions() {
  const [maximized, setMaximized] = useState(false)

  useEffect(() => {
    let cancelled = false
    const refresh = () => {
      void getCurrentDesktopWindowState().then(result => {
        if (!cancelled && typeof result?.maximized === 'boolean') setMaximized(result.maximized)
      })
    }
    refresh()
    const poll = window.setInterval(refresh, 1000)
    window.addEventListener('resize', refresh)
    const onState = (event: Event) => {
      const detail = (event as CustomEvent<{ maximized?: boolean }>).detail
      if (typeof detail?.maximized === 'boolean') setMaximized(detail.maximized)
    }
    window.addEventListener(WINDOW_STATE_EVENT, onState)
    return () => {
      cancelled = true
      window.clearInterval(poll)
      window.removeEventListener('resize', refresh)
      window.removeEventListener(WINDOW_STATE_EVENT, onState)
    }
  }, [])

  return {
    maximized,
    minimize: minimizeDesktopWindow,
    toggleMaximize: toggleDesktopWindowMaximize,
    close: closeDesktopWindow,
  }
}

interface BrandProps {
  title: string
  className?: string
  compact?: boolean
}

export function DesktopWindowBrand(props: BrandProps) {
  if (!isFramelessDesktopChrome()) return null
  return <DesktopWindowBrandInner {...props} />
}

function DesktopWindowBrandInner(props: BrandProps) {
  const toggleMaximize = toggleDesktopWindowMaximize
  const tauriDesktop = isTauriDesktop()
  const onDragMouseDown = (event: MouseEvent<HTMLDivElement>) => {
    if (event.button === 0 && event.detail === 1) void startDesktopWindowDragging()
  }
  return (
    <>
      <div
        className={`desktop-window-brand ${props.compact ? 'is-compact' : ''} ${props.className || ''}`.trim()}
        data-tauri-drag-region
        onMouseDown={tauriDesktop ? undefined : onDragMouseDown}
        onDoubleClick={tauriDesktop ? undefined : toggleMaximize}
      >
        <OpenAceMark size={props.compact ? 19 : 22} />
        <span className="desktop-window-title">{props.title}</span>
      </div>
      <div
        className="desktop-window-drag-fill"
        aria-hidden="true"
        data-tauri-drag-region
        onMouseDown={tauriDesktop ? undefined : onDragMouseDown}
        onDoubleClick={tauriDesktop ? undefined : toggleMaximize}
      />
    </>
  )
}

export function DesktopWindowControls({ className = '' }: { className?: string }) {
  if (!isFramelessDesktopChrome()) return null
  return <DesktopWindowControlsInner className={className} />
}

function DesktopWindowControlsInner({ className = '' }: { className?: string }) {
  const { t } = useI18n()
  const { maximized, minimize, toggleMaximize, close } = useDesktopWindowActions()
  return (
    <div className={`desktop-window-controls ${className}`.trim()} data-maximized={maximized ? 'true' : 'false'}>
      <button
        type="button"
        className="desktop-window-control desktop-window-control-minimize"
        title={t('Minimize window')}
        aria-label={t('Minimize window')}
        onClick={minimize}
      >
        <WindowControlGlyph kind="minimize" />
      </button>
      <button
        type="button"
        className="desktop-window-control desktop-window-control-maximize"
        title={maximized ? t('Restore window') : t('Maximize window')}
        aria-label={maximized ? t('Restore window') : t('Maximize window')}
        onClick={toggleMaximize}
      >
        <WindowControlGlyph kind={maximized ? 'restore' : 'maximize'} />
      </button>
      <button
        type="button"
        className="desktop-window-control desktop-window-control-close"
        title={t('Close window')}
        aria-label={t('Close window')}
        onClick={close}
      >
        <WindowControlGlyph kind="close" />
      </button>
    </div>
  )
}
