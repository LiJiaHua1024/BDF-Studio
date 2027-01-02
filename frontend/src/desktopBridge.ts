import { api } from './api'
import type { DesktopCapabilities, DesktopFileDialogPayload, DesktopFileDialogResult, LoudnessReading, SubWindowKind } from './types'

const VALID_SUBWINDOW_KINDS: ReadonlySet<string> = new Set(['mixer', 'video', 'setup', 'jobs'])

export const UI_ZOOM_MIN = 0.8
export const UI_ZOOM_MAX = 1.6
export const UI_ZOOM_STEPS = [0.8, 0.85, 0.9, 1.0, 1.1, 1.25, 1.4, 1.5, 1.6] as const

export function clampUiZoom(raw: number): number {
  if (!Number.isFinite(raw)) return 1.0
  return Math.max(UI_ZOOM_MIN, Math.min(UI_ZOOM_MAX, Math.round(raw * 100) / 100))
}

export function parseInitialUiZoomParam(search: string): number | null {
  const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
  const raw = params.get('zoom')
  if (raw === null || raw.trim() === '') return null
  const num = Number(raw)
  return Number.isFinite(num) ? clampUiZoom(num) : null
}

export function resolveInitialUiZoom(storedRaw: string | null, search: string): number {
  if (storedRaw !== null && storedRaw.trim() !== '') {
    const storedNum = Number(storedRaw)
    if (Number.isFinite(storedNum)) return clampUiZoom(storedNum)
  }
  return parseInitialUiZoomParam(search) ?? 1.0
}

export function stepUiZoom(current: number, direction: 'in' | 'out' | 'reset'): number {
  if (direction === 'reset') return 1.0
  const clamped = clampUiZoom(current)
  if (direction === 'in') {
    return UI_ZOOM_STEPS.find(s => s > clamped + 0.005) ?? UI_ZOOM_MAX
  }
  return [...UI_ZOOM_STEPS].reverse().find(s => s < clamped - 0.005) ?? UI_ZOOM_MIN
}

export type DesktopOpenFileKind = 'svp' | 'ufdata' | 'midi' | 'musicxml' | 'ustx' | 'bdfproj' | 'audio'

export function classifyDesktopOpenFileKind(filePath: string): DesktopOpenFileKind | null {
  const lower = String(filePath || '').trim().toLowerCase()
  if (!lower) return null
  if (lower.endsWith('.svp')) return 'svp'
  if (lower.endsWith('.ufdata')) return 'ufdata'
  if (lower.endsWith('.mid') || lower.endsWith('.midi')) return 'midi'
  if (lower.endsWith('.musicxml') || lower.endsWith('.mxl') || lower.endsWith('.xml')) return 'musicxml'
  if (lower.endsWith('.ustx') || lower.endsWith('.zip')) return 'ustx'
  if (lower.endsWith('.bdfproj') || lower.endsWith('.bdf.json')) return 'bdfproj'
  if (/\.(wav|mp3|flac|ogg|m4a|aac|aiff|aif|ape)$/i.test(lower)) return 'audio'
  return null
}

export interface ParsedSubWindowParams {
  kind: SubWindowKind | null
  projectId: string | null
  isDesktop: boolean
}


export type DesktopChromeMode = 'frameless' | 'native'

export function parseDesktopChromeMode(search: string): DesktopChromeMode | null {
  const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
  const raw = (params.get('chrome') || '').trim().toLowerCase()
  if (raw === 'frameless' || raw === 'native') return raw
  return null
}

export function isFramelessDesktopChrome(search?: string): boolean {
  if (search !== undefined) {
    return parseDesktopChromeMode(search) === 'frameless'
  }
  if (typeof window === 'undefined' || !isTauriDesktop()) return false
  return parseDesktopChromeMode(window.location.search) === 'frameless'
}

const SAFE_PROJECT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/

export function parseSubWindowParams(search: string): ParsedSubWindowParams {
  const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
  const rawKind = (params.get('window') || '').trim().toLowerCase()
  const kind = VALID_SUBWINDOW_KINDS.has(rawKind) ? (rawKind as SubWindowKind) : null
  const rawProject = (params.get('project') || '').trim()
  const projectId = rawProject && !rawProject.includes('..') && SAFE_PROJECT_ID_RE.test(rawProject) ? rawProject : null
  return {
    kind,
    projectId,
    isDesktop: params.get('desktop') === '1',
  }
}

export function subWindowUrl(
  kind: SubWindowKind,
  projectId?: string | null,
  isDesktop = false,
): string {
  const params = new URLSearchParams()
  if (isDesktop) params.set('desktop', '1')
  params.set('window', kind)
  if (projectId) params.set('project', projectId)
  return `/?${params.toString()}`
}

export function shouldSuppressDesktopShortcut(event: {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  shiftKey?: boolean
  altKey?: boolean
}): boolean {
  const key = (event.key || '').toLowerCase()
  if (key === 'f5') return true
  if ((event.ctrlKey || event.metaKey) && !event.altKey) {
    if (key === 'r' || key === 'p') return true
  }
  return false
}

type TauriInvokeFn = <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>

function readTauriInvoke(): TauriInvokeFn | null {
  if (typeof window === 'undefined') return null
  const w = window as any
  const coreInvoke = w.__TAURI__?.core?.invoke
  if (typeof coreInvoke === 'function') return coreInvoke as TauriInvokeFn
  const internalInvoke = w.__TAURI_INTERNALS__?.invoke
  if (typeof internalInvoke === 'function') return internalInvoke as TauriInvokeFn
  return null
}

async function invokeTauriCommand<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  const invoke = readTauriInvoke()
  if (!invoke) return null
  try {
    return await invoke<T>(cmd, args)
  } catch (err) {
    console.error('[BDF Studio Tauri IPC]', cmd, err)
    return null
  }
}

export function isTauriDesktop(): boolean {
  if (typeof window === 'undefined') return false
  return readTauriInvoke() !== null
}

export function isDesktopWebView(): boolean {
  if (typeof window === 'undefined') return false
  return isTauriDesktop()
}

export async function takeInitialDesktopOpenFile(): Promise<string | null> {
  const res = await invokeTauriCommand<string | null>('take_initial_open_file')
  return res || null
}

export interface DesktopUpdateLaunchResult {
  ok: boolean
  launched?: string
  cache_dir?: string
  dirty_subwindows?: string[]
  error?: string
}

export async function launchDesktopUpdateInstaller(
  installerPath: string,
  options?: { forceDiscardSubwindows?: boolean },
): Promise<DesktopUpdateLaunchResult> {
  const invoke = readTauriInvoke()
  if (!invoke) {
    return { ok: false, error: 'Desktop installer launch is unavailable outside Tauri.' }
  }
  try {
    const res = await invoke<DesktopUpdateLaunchResult>('desktop_launch_update_installer', {
      installerPath,
      forceDiscardSubwindows: Boolean(options?.forceDiscardSubwindows),
    })
    return res && typeof res === 'object' ? res : { ok: false, error: 'Unexpected installer response.' }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) }
  }
}

const BROWSER_POPUP_SIZES: Record<SubWindowKind, string> = {
  mixer: 'popup,width=980,height=560',
  video: 'popup,width=860,height=620',
  setup: 'popup,width=560,height=680',
  jobs: 'popup,width=540,height=620',
}

export async function openSubWindow(
  kind: SubWindowKind,
  projectId?: string | null,
  capabilities?: DesktopCapabilities | null,
): Promise<boolean> {
  if (typeof window === 'undefined') return false
  const tauriInvoke = readTauriInvoke()
  if (tauriInvoke) {
    try {
      const opened = await tauriInvoke<boolean>('desktop_open_subwindow', {
        kind,
        projectId: projectId || null,
      })
      if (opened) return true
    } catch (err) {
      console.error('[BDF Studio Tauri IPC] desktop_open_subwindow', err)
    }
  }
  if (capabilities?.supports_subwindows && capabilities.backend !== 'tauri') {
    try {
      await api.openDesktopWindow(kind, projectId)
      return true
    } catch {
      return false
    }
  }
  const url = subWindowUrl(kind, projectId, false)
  const opened = window.open(url, `bdfstudio_${kind}`, BROWSER_POPUP_SIZES[kind])
  return Boolean(opened)
}

export async function closeSubWindow(kind: SubWindowKind): Promise<void> {
  if (typeof window === 'undefined') return
  const tauriInvoke = readTauriInvoke()
  if (tauriInvoke) {
    try {
      await tauriInvoke('desktop_close_subwindow', { kind })
      return
    } catch (err) {
      console.error('[BDF Studio Tauri IPC] desktop_close_subwindow', err)
    }
  }
  if (isDesktopWebView()) {
    try {
      await api.closeDesktopWindow(kind)
      return
    } catch {
      // Fall through to window.close().
    }
  }
  window.close()
}

export function updateNativeTitle(
  title: string,
  capabilities?: DesktopCapabilities | null,
): void {
  if (typeof document !== 'undefined') {
    document.title = title
  }
  if (typeof window === 'undefined') return
  const tauriInvoke = readTauriInvoke()
  if (tauriInvoke) {
    try {
      void Promise.resolve(tauriInvoke('desktop_set_title', { title })).catch(err => {
        console.error('[BDF Studio Tauri IPC] desktop_set_title', err)
      })
      return
    } catch (err) {
      console.error('[BDF Studio Tauri IPC] desktop_set_title', err)
    }
  }
  if (capabilities?.desktop_mode && capabilities.backend !== 'tauri') {
    api.setDesktopTitle(title).catch(() => {})
  }
}


export interface DesktopWindowControlResult {
  ok?: boolean
  error?: string
  minimized?: boolean
  maximized?: boolean
  frameless?: boolean
  closed?: boolean
}

async function invokeCurrentWindowControl(
  method: 'current_window_state' | 'minimize_current_window' | 'toggle_maximize_current_window' | 'close_current_window',
): Promise<DesktopWindowControlResult | null> {
  const tauriCmd =
    method === 'current_window_state'
      ? 'desktop_window_state'
      : method === 'minimize_current_window'
        ? 'desktop_minimize'
        : method === 'toggle_maximize_current_window'
          ? 'desktop_toggle_maximize'
          : 'desktop_close'
  return invokeTauriCommand<DesktopWindowControlResult>(tauriCmd)
}

let cachedTauriDesktopToken = ''

export async function initDesktopSessionToken(): Promise<string> {
  if (typeof window === 'undefined') return ''
  const existing = cachedTauriDesktopToken.trim()
  if (existing) return existing
  const token = await invokeTauriCommand<string>('get_desktop_token')
  if (typeof token === 'string' && token.trim()) {
    cachedTauriDesktopToken = token.trim()
    return cachedTauriDesktopToken
  }
  return ''
}

export function resetDesktopSessionTokenCacheForTests(): void {
  cachedTauriDesktopToken = ''
}

export function desktopSessionToken(): string {
  if (typeof window === 'undefined') return ''
  return cachedTauriDesktopToken
}

export function getCurrentDesktopWindowState(): Promise<DesktopWindowControlResult | null> {
  return invokeCurrentWindowControl('current_window_state')
}

export function minimizeCurrentDesktopWindow(): Promise<DesktopWindowControlResult | null> {
  return invokeCurrentWindowControl('minimize_current_window')
}

export function toggleMaximizeCurrentDesktopWindow(): Promise<DesktopWindowControlResult | null> {
  return invokeCurrentWindowControl('toggle_maximize_current_window')
}

const beforeDesktopCloseListeners = new Set<() => void>()

export function registerBeforeDesktopClose(listener: () => void): () => void {
  beforeDesktopCloseListeners.add(listener)
  return () => {
    beforeDesktopCloseListeners.delete(listener)
  }
}

export function runBeforeDesktopCloseHooks(): void {
  for (const listener of Array.from(beforeDesktopCloseListeners)) {
    try {
      listener()
    } catch {
      // Never let a close cleanup hook prevent the window from closing.
    }
  }
}

export async function closeCurrentDesktopWindow(): Promise<DesktopWindowControlResult | null> {
  const result = await invokeCurrentWindowControl('close_current_window')
  if (result?.ok) {
    if (result.closed) {
      runBeforeDesktopCloseHooks()
    }
    return result
  }
  if (typeof window !== 'undefined') {
    runBeforeDesktopCloseHooks()
    try { window.close() } catch {}
  }
  return result
}

export async function setDesktopDirtyState(dirty: boolean): Promise<void> {
  if (!readTauriInvoke()) return
  await invokeTauriCommand<void>('desktop_set_dirty', { dirty })
}

export async function ackDesktopClosePrompt(): Promise<void> {
  if (!readTauriInvoke()) return
  await invokeTauriCommand<void>('desktop_ack_close_prompt')
}

export async function startDesktopWindowDragging(): Promise<void> {
  if (!readTauriInvoke()) return
  await invokeTauriCommand<void>('desktop_start_dragging')
}

export async function setDesktopZoom(zoom: number): Promise<number | null> {
  if (!readTauriInvoke()) return null
  return invokeTauriCommand<number>('desktop_set_zoom', { zoom })
}

let cssZoomResizeCleanup: (() => void) | null = null

function syncCssZoomViewportTiers(scale: number): void {
  if (typeof document === 'undefined' || !document.documentElement) return
  const root = document.documentElement
  const active = Math.abs(scale - 1) >= 1e-3
  if (!active) {
    root.removeAttribute?.('data-css-zoom')
    root.removeAttribute?.('data-zoom-w')
    root.removeAttribute?.('data-zoom-h')
    return
  }
  root.setAttribute?.('data-css-zoom', 'active')
  if (typeof window === 'undefined' || !Number.isFinite(window.innerWidth) || !Number.isFinite(window.innerHeight)) return
  const effW = window.innerWidth / scale
  const effH = window.innerHeight / scale
  const wTiers = [1260, 1180, 1120, 980, 780].filter(bp => effW <= bp).map(String)
  const hTiers = [840, 760, 640, 520].filter(bp => effH <= bp).map(String)
  if (wTiers.length) root.setAttribute?.('data-zoom-w', wTiers.join(' '))
  else root.removeAttribute?.('data-zoom-w')
  if (hTiers.length) root.setAttribute?.('data-zoom-h', hTiers.join(' '))
  else root.removeAttribute?.('data-zoom-h')
}

export function applyCssZoomFallback(scale: number): void {
  if (typeof document === 'undefined' || !document.documentElement) return
  const active = Math.abs(scale - 1) >= 1e-3
  document.documentElement.style.zoom = active ? String(scale) : ''
  if (active) {
    document.documentElement.style.setProperty?.('--bdf-css-zoom', String(scale))
  } else {
    document.documentElement.style.removeProperty?.('--bdf-css-zoom')
  }
  cssZoomResizeCleanup?.()
  cssZoomResizeCleanup = null
  syncCssZoomViewportTiers(scale)
  if (active && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    const onResize = () => syncCssZoomViewportTiers(scale)
    window.addEventListener('resize', onResize)
    cssZoomResizeCleanup = () => window.removeEventListener('resize', onResize)
  }
}

export async function applyDesktopOrCssZoom(scale: number): Promise<void> {
  if (isTauriDesktop()) {
    const applied = await setDesktopZoom(scale)
    if (applied !== null) {
      applyCssZoomFallback(1)
      return
    }
  }
  applyCssZoomFallback(scale)
}

async function desktopFileDialog(kind: 'open' | 'folder' | 'save', payload: DesktopFileDialogPayload): Promise<DesktopFileDialogResult | null> {
  if (isTauriDesktop() && !desktopSessionToken()) {
    await initDesktopSessionToken()
  }
  const tauriCmd =
    kind === 'open'
      ? 'desktop_open_file_dialog'
      : kind === 'folder'
        ? 'desktop_open_folder_dialog'
        : 'desktop_save_file_dialog'
  const tauriInvoke = readTauriInvoke()
  if (tauriInvoke) {
    try {
      const tauriRes = await tauriInvoke<DesktopFileDialogResult>(tauriCmd, { payload })
      if (tauriRes) return tauriRes
    } catch (err) {
      console.error('[BDF Studio Tauri IPC]', tauriCmd, err)
      return {
        ok: false,
        canceled: false,
        paths: [],
        error: err instanceof Error ? err.message : String(err),
      }
    }
  }
  if (!isDesktopWebView()) return null
  try {
    return kind === 'open'
      ? await api.openDesktopFileDialog(payload, desktopSessionToken())
      : kind === 'folder'
        ? await api.openDesktopFolderDialog(payload, desktopSessionToken())
        : await api.saveDesktopFileDialog(payload, desktopSessionToken())
  } catch (err) {
    return {
      ok: false,
      canceled: false,
      paths: [],
      error: err instanceof Error ? err.message : String(err),
    }
  }
}

export function openDesktopFileDialog(payload: DesktopFileDialogPayload): Promise<DesktopFileDialogResult | null> {
  return desktopFileDialog('open', payload)
}

export function openDesktopFolderDialog(payload: DesktopFileDialogPayload): Promise<DesktopFileDialogResult | null> {
  return desktopFileDialog('folder', payload)
}

export function saveDesktopFileDialog(payload: DesktopFileDialogPayload): Promise<DesktopFileDialogResult | null> {
  return desktopFileDialog('save', payload)
}

export async function revealDesktopPath(path: string): Promise<{ ok: boolean; path?: string; mode?: string; error?: string } | null> {
  const tauriRes = await invokeTauriCommand<{ ok: boolean; path?: string; mode?: string; error?: string }>('desktop_reveal_path', { path })
  if (tauriRes) return tauriRes
  if (!isDesktopWebView()) return null
  try {
    return await api.revealDesktopPath(path, desktopSessionToken())
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) }
  }
}

export async function resolveDesktopClose(action: 'close' | 'exit' | 'cancel'): Promise<{ ok: boolean; error?: string; dirty_subwindows?: string[] } | null> {
  if (action === 'close' || action === 'exit') {
    runBeforeDesktopCloseHooks()
  }
  const tauriRes = await invokeTauriCommand<{ ok: boolean; error?: string; dirty_subwindows?: string[] }>('desktop_resolve_close', { action })
  if (tauriRes) return tauriRes
  if (!isDesktopWebView()) return null
  try {
    return await api.resolveDesktopClose(action, desktopSessionToken())
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) }
  }
}

export type StudioSyncMessage =
  | {
      type: 'transport'
      projectId: string
      playing: boolean
      playheadTicks: number
      loopRange: { start: number; end: number } | null
    }
  | {
      type: 'selection'
      projectId: string
      selectedTrackId?: string
    }
  | {
      type: 'project_switch'
      projectId: string
    }
  | {
      type: 'sync_request'
      projectId: string
    }
  | {
      type: 'mixer_levels'
      projectId: string
      levels: Record<string, number>
      master: number
      loudness?: LoudnessReading
    }
  | {
      type: 'loudness_reset'
      projectId: string
    }
  | {
      type: 'loudness_reset_applied'
      projectId: string
    }

export interface StudioSyncChannel {
  post(message: StudioSyncMessage): void
  subscribe(listener: (message: StudioSyncMessage) => void): () => void
  close(): void
}

export function createStudioSyncChannel(): StudioSyncChannel {
  const ChannelClass = typeof BroadcastChannel !== 'undefined' ? BroadcastChannel : null
  const channel = ChannelClass ? new ChannelClass('bdf-studio-sync') : null
  const senderId = `win_${Math.random().toString(36).slice(2, 10)}_${Date.now().toString(36)}`
  let outSeq = 0
  const lastSeqBySender = new Map<string, number>()
  return {
    post(message: StudioSyncMessage) {
      try {
        outSeq += 1
        channel?.postMessage({ ...message, __syncSender: senderId, __syncSeq: outSeq })
      } catch {
        // Ignore closed-channel races during teardown.
      }
    },
    subscribe(listener: (message: StudioSyncMessage) => void) {
      if (!channel) return () => {}
      const onMessage = (event: MessageEvent) => {
        if (!event.data || typeof event.data !== 'object' || !('type' in event.data)) return
        const payload = event.data as Record<string, unknown>
        const remoteSender = typeof payload.__syncSender === 'string' ? payload.__syncSender : ''
        const remoteSeq = typeof payload.__syncSeq === 'number' && Number.isFinite(payload.__syncSeq) ? payload.__syncSeq : null
        if (remoteSender && remoteSeq !== null) {
          const prev = lastSeqBySender.get(remoteSender) ?? 0
          if (remoteSeq <= prev) return
          lastSeqBySender.set(remoteSender, remoteSeq)
        }
        listener(event.data as StudioSyncMessage)
      }
      channel.addEventListener('message', onMessage)
      return () => channel.removeEventListener('message', onMessage)
    },
    close() {
      try {
        channel?.close()
      } catch {
        // Ignore duplicate closes.
      }
    },
  }
}
