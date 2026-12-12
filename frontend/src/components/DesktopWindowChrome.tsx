import { useEffect, useId, useState } from 'react'
import {
  closeCurrentDesktopWindow,
  getCurrentDesktopWindowState,
  isFramelessDesktopChrome,
  minimizeCurrentDesktopWindow,
  toggleMaximizeCurrentDesktopWindow,
  type DesktopWindowControlResult,
} from '../desktopBridge'
import { useI18n } from '../i18n'

const WINDOW_STATE_EVENT = 'openace:desktop-window-state'

export function OpenAceMark({ size = 24, className = '' }: { size?: number; className?: string }) {
  const rawId = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const bgId = `oa-bg-${rawId}`
  const waveId = `oa-wave-${rawId}`
  return (
    <svg
      className={`openace-mark ${className}`.trim()}
      width={size}
      height={size}
      viewBox="0 0 64 64"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={bgId} x1="8" y1="4" x2="56" y2="60" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#171a21" />
          <stop offset="0.58" stopColor="#11141c" />
          <stop offset="1" stopColor="#18224a" />
        </linearGradient>
        <linearGradient id={waveId} x1="14" y1="40" x2="51" y2="20" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#4f72ff" />
          <stop offset="0.55" stopColor="#78a2ff" />
          <stop offset="1" stopColor="#52e0c4" />
        </linearGradient>
      </defs>
      <rect x="2.5" y="2.5" width="59" height="59" rx="16" fill={`url(#${bgId})`} stroke="#425071" strokeWidth="2" />
      <rect x="7" y="7" width="50" height="50" rx="12" fill="none" stroke="#ffffff" strokeOpacity="0.055" />
      <path
        d="M15 39.5C19.5 29 22.5 20.5 27 20.5C31.8 20.5 33.5 34 38.4 34C43 34 44.7 25.5 49.5 25.5"
        fill="none"
        stroke={`url(#${waveId})`}
        strokeWidth="4.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path d="M19 44.5H45" stroke="#e9efff" strokeOpacity="0.42" strokeWidth="2.4" strokeLinecap="round" />
      <circle cx="47.5" cy="17.5" r="3.2" fill="#52e0c4" fillOpacity="0.92" />
    </svg>
  )
}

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
    const onState = (event: Event) => {
      const detail = (event as CustomEvent<{ maximized?: boolean }>).detail
      if (typeof detail?.maximized === 'boolean') setMaximized(detail.maximized)
    }
    window.addEventListener(WINDOW_STATE_EVENT, onState)
    return () => {
      cancelled = true
      window.clearInterval(poll)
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
  return (
    <>
      <div
        className={`desktop-window-brand pywebview-drag-region ${props.compact ? 'is-compact' : ''} ${props.className || ''}`.trim()}
        onDoubleClick={toggleMaximize}
      >
        <OpenAceMark size={props.compact ? 19 : 22} />
        <span className="desktop-window-title">{props.title}</span>
      </div>
      <div className="desktop-window-drag-fill pywebview-drag-region" aria-hidden="true" onDoubleClick={toggleMaximize} />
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
