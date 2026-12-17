import { api } from './api'
import type { DesktopCapabilities, DesktopFileDialogPayload, DesktopFileDialogResult, LoudnessReading, SubWindowKind } from './types'

const VALID_SUBWINDOW_KINDS: ReadonlySet<string> = new Set(['mixer', 'video', 'setup', 'jobs'])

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
  const effective = search ?? (typeof window !== 'undefined' ? window.location.search : '')
  return parseDesktopChromeMode(effective) === 'frameless'
}

export function parseSubWindowParams(search: string): ParsedSubWindowParams {
  const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
  const rawKind = (params.get('window') || '').trim().toLowerCase()
  const kind = VALID_SUBWINDOW_KINDS.has(rawKind) ? (rawKind as SubWindowKind) : null
  const rawProject = (params.get('project') || '').trim()
  return {
    kind,
    projectId: rawProject || null,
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
  if (readTauriInvoke() !== null) return true
  const params = new URLSearchParams(window.location.search.startsWith('?') ? window.location.search.slice(1) : window.location.search)
  return params.get('shell') === 'tauri'
}

export function isDesktopWebView(): boolean {
  if (typeof window === 'undefined') return false
  if (isTauriDesktop()) return true
  if (parseSubWindowParams(window.location.search).isDesktop) return true
  return Boolean((window as any).pywebview?.api)
}

export async function takeInitialDesktopOpenFile(): Promise<string | null> {
  const res = await invokeTauriCommand<string | null>('take_initial_open_file')
  return res || null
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
  const pywebviewApi = (window as any).pywebview?.api
  if (pywebviewApi && typeof pywebviewApi.open_window === 'function') {
    try {
      await pywebviewApi.open_window(kind, projectId || null)
      return true
    } catch {
      // Fall through to HTTP desktop API or browser popup fallback cleanly.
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
  const pywebviewApi = (window as any).pywebview?.api
  if (pywebviewApi && typeof pywebviewApi.close_window === 'function') {
    try {
      await pywebviewApi.close_window(kind)
      return
    } catch {
      // Fall through to HTTP desktop API or window.close().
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
  const pywebviewApi = (window as any).pywebview?.api
  if (pywebviewApi && typeof pywebviewApi.set_title === 'function') {
    try {
      void Promise.resolve(pywebviewApi.set_title(title)).catch(() => {})
      return
    } catch {
      // Ignore bridge errors cleanly.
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

type PyWebViewApi = Record<string, unknown> & {
  current_window_state?: () => Promise<DesktopWindowControlResult>
  minimize_current_window?: () => Promise<DesktopWindowControlResult>
  toggle_maximize_current_window?: () => Promise<DesktopWindowControlResult>
  close_current_window?: () => Promise<DesktopWindowControlResult>
  open_file_dialog?: (payload: DesktopFileDialogPayload) => Promise<DesktopFileDialogResult>
  open_folder_dialog?: (payload: DesktopFileDialogPayload) => Promise<DesktopFileDialogResult>
  save_file_dialog?: (payload: DesktopFileDialogPayload) => Promise<DesktopFileDialogResult>
  reveal_path?: (path: string) => Promise<{ ok: boolean; path?: string; mode?: string; error?: string }>
  resolve_close_request?: (action: 'close' | 'exit' | 'cancel') => Promise<{ ok: boolean; error?: string }>
}

function readPyWebViewApi(): PyWebViewApi | null {
  if (typeof window === 'undefined') return null
  return ((window as any).pywebview?.api || null) as PyWebViewApi | null
}

function hasCurrentWindowControls(api: PyWebViewApi | null): api is PyWebViewApi {
  return Boolean(api && typeof api.current_window_state === 'function')
}

async function waitForPyWebViewApi(timeoutMs = 700): Promise<PyWebViewApi | null> {
  const existing = readPyWebViewApi()
  if (hasCurrentWindowControls(existing)) return existing
  if (typeof window === 'undefined') return null
  return new Promise(resolve => {
    let settled = false
    let poll = 0
    let timeout = 0
    const finish = (value: PyWebViewApi | null) => {
      if (settled) return
      settled = true
      window.clearInterval(poll)
      window.clearTimeout(timeout)
      window.removeEventListener('pywebviewready', onReady)
      resolve(value)
    }
    const read = () => readPyWebViewApi()
    const readReady = () => {
      const api = read()
      return hasCurrentWindowControls(api) ? api : null
    }
    const onReady = () => finish(readReady() || read())
    poll = window.setInterval(() => {
      const api = readReady()
      if (api) finish(api)
    }, 50)
    timeout = window.setTimeout(() => finish(read()), timeoutMs)
    window.addEventListener('pywebviewready', onReady)
  })
}

async function invokePyWebViewMethod<T>(method: string, ...args: unknown[]): Promise<T | null> {
  const api = await waitForPyWebViewApi()
  const fn = api?.[method]
  if (typeof fn !== 'function') return null
  try {
    return await (fn as (...values: unknown[]) => Promise<T>).apply(api, args)
  } catch {
    return null
  }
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
  const tauriRes = await invokeTauriCommand<DesktopWindowControlResult>(tauriCmd)
  if (tauriRes) return tauriRes
  return invokePyWebViewMethod<DesktopWindowControlResult>(method)
}

let cachedTauriDesktopToken = ''

export async function initDesktopSessionToken(): Promise<string> {
  if (typeof window === 'undefined') return ''
  const existing = String((window as any).pywebview?.token || cachedTauriDesktopToken || '').trim()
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
  return String((window as any).pywebview?.token || cachedTauriDesktopToken || '')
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

export async function closeCurrentDesktopWindow(): Promise<DesktopWindowControlResult | null> {
  const result = await invokeCurrentWindowControl('close_current_window')
  if (!result?.ok && typeof window !== 'undefined') {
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

export function applyCssZoomFallback(scale: number): void {
  if (typeof document === 'undefined' || !document.documentElement) return
  document.documentElement.style.zoom = Math.abs(scale - 1) < 1e-3 ? '' : String(scale)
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
  const tauriRes = await invokeTauriCommand<DesktopFileDialogResult>(tauriCmd, { payload })
  if (tauriRes) return tauriRes
  const directMethod = kind === 'open' ? 'open_file_dialog' : kind === 'folder' ? 'open_folder_dialog' : 'save_file_dialog'
  const direct = await invokePyWebViewMethod<DesktopFileDialogResult>(directMethod, payload)
  if (direct) return direct
  if (!isDesktopWebView()) return null
  try {
    return kind === 'open'
      ? await api.openDesktopFileDialog(payload, desktopSessionToken())
      : kind === 'folder'
        ? await api.openDesktopFolderDialog(payload, desktopSessionToken())
        : await api.saveDesktopFileDialog(payload, desktopSessionToken())
  } catch {
    return null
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
  const direct = await invokePyWebViewMethod<{ ok: boolean; path?: string; mode?: string; error?: string }>('reveal_path', path)
  if (direct) return direct
  if (!isDesktopWebView()) return null
  try {
    return await api.revealDesktopPath(path, desktopSessionToken())
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : String(error) }
  }
}

export async function resolveDesktopClose(action: 'close' | 'exit' | 'cancel'): Promise<{ ok: boolean; error?: string } | null> {
  const tauriRes = await invokeTauriCommand<{ ok: boolean; error?: string }>('desktop_resolve_close', { action })
  if (tauriRes) return tauriRes
  const direct = await invokePyWebViewMethod<{ ok: boolean; error?: string }>('resolve_close_request', action)
  if (direct) return direct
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
  return {
    post(message: StudioSyncMessage) {
      try {
        channel?.postMessage(message)
      } catch {
        // Ignore closed-channel races during teardown.
      }
    },
    subscribe(listener: (message: StudioSyncMessage) => void) {
      if (!channel) return () => {}
      const onMessage = (event: MessageEvent) => {
        if (event.data && typeof event.data === 'object' && 'type' in event.data) {
          listener(event.data as StudioSyncMessage)
        }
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
