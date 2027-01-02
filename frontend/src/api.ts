import type { AudioClip, DiffSingerPredictedF0, DiffSingerVocoder, DiffSingerVoicebank, OpenCatalogItem, SoundPoolEntry, BootstrapInstallState, BuiltinProjectTemplate, DesktopCapabilities, DesktopExportResult, DesktopFileDialogPayload, DesktopFileDialogResult, EffectInstance, EngineEnvSummary, FlashAbcExport, FlashSessionEvent, FlashStatus, HandoffArtifact, HandoffSettings, HandoffStatus, PluginHostCapabilities, PluginScanResult, MidiClip, FxLibraryState, MediaFile, Note, Project, RenderJob, RuntimeDiagnostics, RuntimeLogTail, SmartMediaCollection, SmartMediaRule, SoulxWorkerStatus, SubWindowKind, SystemUpdateCheckState, Track, UnisonPreset, InstrumentUnisonPreset, PronunciationCandidate, PronunciationNotePayload, HarmonyGenerateOptions, VoiceLibraryState, VoiceProfile, WarpMarker } from './types'

const RAW_ENCODE_URI_COMPONENT = globalThis.encodeURIComponent

class EncodedPathSegment {
  readonly encoded: string
  constructor(raw: unknown) {
    this.encoded = RAW_ENCODE_URI_COMPONENT(String(raw ?? ''))
  }
  toString(): string {
    return this.encoded
  }
  valueOf(): string {
    return this.encoded
  }
}

function encodeURIComponent(value: string | number | boolean): string {
  return new EncodedPathSegment(value) as unknown as string
}

function apiPath(strings: TemplateStringsArray, ...values: unknown[]): string {
  let out = strings[0] || ''
  for (let i = 0; i < values.length; i += 1) {
    const val = values[i]
    const seg = val instanceof EncodedPathSegment ? val.encoded : RAW_ENCODE_URI_COMPONENT(String(val ?? ''))
    out += seg + (strings[i + 1] || '')
  }
  return out
}

function formatApiErrorBody(status: number, rawText: string): string {
  const trimmed = (rawText || '').trim()
  if (!trimmed) return `Request failed with status ${status}`
  try {
    const parsed = JSON.parse(trimmed)
    if (parsed && typeof parsed === 'object') {
      const detail = (parsed as Record<string, unknown>).detail
      if (typeof detail === 'string' && detail.trim()) return `${status}: ${detail.trim()}`
      if (Array.isArray(detail) && detail.length > 0) {
        const msgs = detail.map(item => {
          if (item && typeof item === 'object' && 'msg' in item) return String((item as Record<string, unknown>).msg)
          return String(item)
        }).filter(Boolean)
        if (msgs.length) return `${status}: ${msgs.join('; ')}`
      }
    }
  } catch {
    // Keep non-JSON text fallback.
  }
  return `${status}: ${trimmed}`
}

const API_TOKEN_STORAGE_KEY = 'bdf_studio_api_token'
let memoryApiToken = ''

function storedApiToken(): string {
  if (typeof window === 'undefined') return memoryApiToken
  try {
    const val = window.sessionStorage?.getItem(API_TOKEN_STORAGE_KEY)
    if (val) {
      memoryApiToken = val
      return val
    }
    return memoryApiToken
  } catch {
    return memoryApiToken
  }
}

function saveStoredApiToken(token: string): void {
  memoryApiToken = token
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage?.setItem(API_TOKEN_STORAGE_KEY, token)
  } catch {}
}

function clearStoredApiToken(): void {
  memoryApiToken = ''
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage?.removeItem(API_TOKEN_STORAGE_KEY)
  } catch {}
}

export function getApiAuthHeaders(): Record<string, string> {
  const token = storedApiToken()
  return token ? { 'X-BDF-Studio-Token': token } : {}
}

function mergeAuthHeaders(headers?: HeadersInit): HeadersInit | undefined {
  const auth = getApiAuthHeaders()
  if (!Object.keys(auth).length) return headers
  if (!headers) return auth
  if (headers instanceof Headers) {
    const next = new Headers(headers)
    for (const [key, value] of Object.entries(auth)) {
      if (!next.has(key)) next.set(key, value)
    }
    return next
  }
  if (Array.isArray(headers)) {
    const lower = new Set(headers.map(([k]) => String(k).toLowerCase()))
    const extra = Object.entries(auth).filter(([k]) => !lower.has(k.toLowerCase()))
    return [...headers, ...extra]
  }
  return { ...auth, ...headers }
}

export function authedFetch(url: string, init?: RequestInit): Promise<Response> {
  const headers = mergeAuthHeaders(init?.headers)
  return fetch(url, headers ? { ...(init || {}), headers } : init)
}

let authSessionReadyPromise: Promise<void> = Promise.resolve()

export function whenAuthSessionReady(): Promise<void> {
  return authSessionReadyPromise
}

export function bootstrapApiToken(): string {
  if (typeof window === 'undefined') return ''
  try {
    const search = window.location?.search || ''
    const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search)
    const tokenFromUrl = (params.get('token') || '').trim()
    const token = tokenFromUrl || storedApiToken()
    if (tokenFromUrl) {
      saveStoredApiToken(tokenFromUrl)
      params.delete('token')
      const remaining = params.toString()
      const cleanUrl = `${window.location?.pathname || '/'}${remaining ? `?${remaining}` : ''}${window.location?.hash || ''}`
      try {
        window.history?.replaceState?.(null, '', cleanUrl)
      } catch {}
    }
    if (token && typeof fetch === 'function') {
      authSessionReadyPromise = fetch('/api/auth/session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-BDF-Studio-Token': token },
        body: JSON.stringify({ token }),
      }).then(() => undefined, () => undefined)
    } else {
      authSessionReadyPromise = Promise.resolve()
    }
    return token
  } catch {
    authSessionReadyPromise = Promise.resolve()
    return ''
  }
}

export function refreshAuthSession(): Promise<void> {
  if (typeof window === 'undefined' || typeof fetch !== 'function') {
    return Promise.resolve()
  }
  const token = storedApiToken()
  if (!token) return Promise.resolve()
  authSessionReadyPromise = fetch('/api/auth/session', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-BDF-Studio-Token': token },
    body: JSON.stringify({ token }),
  }).then(() => undefined, () => undefined)
  return authSessionReadyPromise
}

bootstrapApiToken()

let localProjectMutationInFlight = 0
let lastLocalProjectMutationAt = 0

export interface LocalProjectMutationEvent {
  phase: 'start' | 'end'
  isSaveProject: boolean
  project?: Project
}

const localProjectMutationListeners = new Set<(event: LocalProjectMutationEvent) => void>()

export function hasInFlightLocalProjectMutation(): boolean {
  return localProjectMutationInFlight > 0
}

export function subscribeLocalProjectMutation(listener: (event: LocalProjectMutationEvent) => void): () => void {
  localProjectMutationListeners.add(listener)
  return () => { localProjectMutationListeners.delete(listener) }
}

function emitLocalProjectMutation(event: LocalProjectMutationEvent): void {
  for (const listener of localProjectMutationListeners) {
    try {
      listener(event)
    } catch {
      // Listener errors must never break API requests.
    }
  }
}

function extractServerProject(value: unknown): Project | undefined {
  if (!value || typeof value !== 'object') return undefined
  const record = value as Record<string, unknown>
  if (typeof record.id === 'string' && Array.isArray(record.tracks) && typeof record.updated_at === 'number') {
    return value as Project
  }
  if ('project' in record && record.project && typeof record.project === 'object') {
    const nested = record.project as Record<string, unknown>
    if (typeof nested.id === 'string' && Array.isArray(nested.tracks) && typeof nested.updated_at === 'number') {
      return record.project as Project
    }
  }
  return undefined
}

export function recentLocalProjectMutation() {
  return localProjectMutationInFlight > 0 || Date.now() - lastLocalProjectMutationAt < 1000
}

const DEFAULT_REQUEST_TIMEOUT_MS = 120000
const READONLY_PROJECT_POST_RE = /^\/api\/projects\/[^/?#]+\/(?:export\/abc|speech\/parse|speech\/preview-line|render\/music-enhance\/analyze)(?:$|\?)/

async function request<T>(url: string, init?: RequestInit & { timeoutMs?: number }): Promise<T> {
  const method = (init?.method || 'GET').toUpperCase()
  const urlPath = url.split('?')[0]
  const isReadonlyProjectPost = method === 'POST' && READONLY_PROJECT_POST_RE.test(urlPath)
  const projectMutation =
    method !== 'GET'
    && !isReadonlyProjectPost
    && (url.includes('/api/projects/') || /^\/api\/desktop\/import\/(audio-clip|audio-files|midi-clips|video)(\?|$)/.test(url))
  const isSaveProject = method === 'PUT' && /^\/api\/projects\/[^/?#]+$/.test(urlPath)
  let serverProject: Project | undefined
  if (projectMutation) {
    localProjectMutationInFlight += 1
    emitLocalProjectMutation({ phase: 'start', isSaveProject })
  }
  const timeoutMs = init?.timeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS
  const controller = typeof AbortController !== 'undefined' && timeoutMs > 0 ? new AbortController() : null
  let timeoutId: ReturnType<typeof setTimeout> | undefined
  let onExternalAbort: (() => void) | undefined
  if (controller) {
    if (init?.signal) {
      if (init.signal.aborted) {
        controller.abort()
      } else {
        onExternalAbort = () => controller.abort()
        init.signal.addEventListener('abort', onExternalAbort, { once: true })
      }
    }
    timeoutId = setTimeout(() => controller.abort(), timeoutMs)
  }
  try {
    const fetchInit: RequestInit | undefined = controller
      ? { ...(init || {}), signal: controller.signal }
      : init
    const response = await authedFetch(url, fetchInit)
    if (!response.ok) {
      if (response.status === 401 && typeof window !== 'undefined') {
        clearStoredApiToken()
      }
      const text = await response.text()
      throw new Error(formatApiErrorBody(response.status, text))
    }
    const rawBody = await response.text()
    let data: T
    try {
      data = (rawBody ? JSON.parse(rawBody) : {}) as T
    } catch {
      throw new Error(`Invalid JSON response from ${urlPath}`)
    }
    if (projectMutation) serverProject = extractServerProject(data)
    return data
  } finally {
    if (timeoutId !== undefined) clearTimeout(timeoutId)
    if (onExternalAbort && init?.signal) init.signal.removeEventListener('abort', onExternalAbort)
    if (projectMutation) {
      localProjectMutationInFlight = Math.max(0, localProjectMutationInFlight - 1)
      lastLocalProjectMutationAt = Date.now()
      emitLocalProjectMutation({ phase: 'end', isSaveProject, project: serverProject })
    }
  }
}

function json(init?: object) {
  return { headers: { 'Content-Type': 'application/json' }, ...(init || {}) }
}

function desktopJsonHeaders(token?: string | null): HeadersInit {
  return {
    'Content-Type': 'application/json',
    ...(token ? { 'x-bdf-studio-desktop-token': token } : {}),
  }
}

function desktopPost<T>(path: string, payload: unknown, token?: string | null): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    headers: desktopJsonHeaders(token),
    body: JSON.stringify(payload),
  })
}

export interface SpeechStoryboardRowPayload {
  voice: string
  text: string
  speed: number
  pitch: number
  pause_after_ms: number
}

export const api = {
  recentLocalProjectMutation,
  hasInFlightLocalProjectMutation,
  subscribeLocalProjectMutation,
  health: () => request<any>('/api/health'),
  systemDiagnostics: () => request<RuntimeDiagnostics>('/api/system/diagnostics'),
  soulxWorkerStatus: () => request<SoulxWorkerStatus>('/api/system/soulx-worker'),
  unloadSoulxWorker: () => request<{ unloaded: boolean; status: SoulxWorkerStatus }>('/api/system/soulx-worker/unload', { method: 'POST' }),
  flashStatus: () => request<FlashStatus>('/api/flash/status'),
  flashWake: () => request<FlashStatus>('/api/flash/wake', { method: 'POST' }),
  flashShutdown: () => request<{ ok: boolean; released: boolean; was_running: boolean; method: string; message: string; status: FlashStatus }>('/api/flash/shutdown', { method: 'POST' }),
  exportProjectAbc: (projectId: string, body: { track_id?: string | null; include_chords?: boolean; include_ins?: boolean } = {}) =>
    request<FlashAbcExport>(apiPath`/api/projects/${projectId}/export/abc`, json({ method: 'POST', body: JSON.stringify(body) })),
  createFlashSession: (
    projectId: string,
    body: {
      caption: string
      mode?: 'score' | 'prompt'
      track_id?: string | null
      include_chords?: boolean
      include_ins?: boolean
      lyrics?: string | null
      score?: string | null
      duration?: number | null
      seed?: number | null
      bpm?: number | null
      keyscale?: string | null
      timesignature?: number | null
      streaming?: boolean
      use_abc?: boolean
    },
  ) => request<{ session: Record<string, any>; abc: string; lyrics: string; meta: FlashAbcExport | null }>(apiPath`/api/projects/${projectId}/flash/sessions`, json({ method: 'POST', body: JSON.stringify(body) })),
  flashSessionEvents: (sessionId: string, since = 0) =>
    request<{ events: FlashSessionEvent[]; status: string }>(`/api/flash/sessions/${encodeURIComponent(sessionId)}/events?since=${Math.max(0, Math.round(since))}`),
  flashSessionPcm: async (sessionId: string, start: number, end: number, mix: 'preview' | 'track' = 'preview'): Promise<ArrayBuffer> => {
    const response = await authedFetch(`/api/flash/sessions/${encodeURIComponent(sessionId)}/pcm?start=${Math.max(0, Math.round(start))}&end=${Math.max(1, Math.round(end))}&mix=${mix}`)
    if (!response.ok) {
      const text = await response.text()
      throw new Error(`${response.status}: ${text}`)
    }
    return response.arrayBuffer()
  },
  controlFlashSession: (sessionId: string, action: 'pause' | 'resume' | 'stop') =>
    request<Record<string, any>>(apiPath`/api/flash/sessions/${encodeURIComponent(sessionId)}/control`, json({ method: 'POST', body: JSON.stringify({ action }) })),
  retakeFlashSession: (sessionId: string, body: { seconds?: number | null; abc_prefix?: string | null; seed?: number | null }) =>
    request<Record<string, any>>(apiPath`/api/flash/sessions/${encodeURIComponent(sessionId)}/retake`, json({ method: 'POST', body: JSON.stringify(body) })),
  importFlashSession: (projectId: string, sessionId: string, body: { track_name?: string; start_ticks?: number; split_stems?: boolean; extract_vocal_midi?: boolean }) =>
    request<{ project: Project; track: Track; clip: AudioClip; media: MediaFile; separation_job: RenderJob | null }>(apiPath`/api/projects/${projectId}/flash/sessions/${encodeURIComponent(sessionId)}/import`, json({ method: 'POST', body: JSON.stringify(body) })),
  applyFxChain: (projectId: string, chainId: string, target: string) =>
    request<{ project: Project; effects: EffectInstance[] }>(apiPath`/api/projects/${projectId}/apply-fx-chain/${encodeURIComponent(chainId)}`, json({ method: 'POST', body: JSON.stringify({ target }) })),
  systemEngineEnv: () => request<EngineEnvSummary>('/api/system/engine-env'),
  updateSystemEngineEnv: (payload: { ai_root?: string; reset?: boolean }) =>
    request<EngineEnvSummary>('/api/system/engine-env', json({ method: 'PUT', body: JSON.stringify(payload) })),
  systemInstallStatus: () => request<BootstrapInstallState>('/api/system/install/status'),
  startSystemInstall: (payload: { profile?: 'vocal' | 'full' | 'directml'; use_china_mirror?: boolean; install_deps?: boolean; hf_endpoint?: string; pypi_mirror?: string }) => request<BootstrapInstallState>('/api/system/install/start', json({ method: 'POST', body: JSON.stringify(payload) })),
  cancelSystemInstall: () => request<BootstrapInstallState>('/api/system/install/cancel', json({ method: 'POST', body: JSON.stringify({}) })),
  systemRuntimeLog: () => request<RuntimeLogTail>('/api/system/log'),
  openSystemLogDirectory: () => request<{ ok: boolean; path: string }>('/api/system/log/open-directory', json({ method: 'POST', body: JSON.stringify({}) })),
  desktopCapabilities: () => request<DesktopCapabilities>('/api/desktop/capabilities'),
  openDesktopWindow: (kind: SubWindowKind, projectId?: string | null) => request<{ ok: boolean; kind: SubWindowKind; open_windows: SubWindowKind[] }>('/api/desktop/windows/open', json({ method: 'POST', body: JSON.stringify({ kind, project_id: projectId || null }) })),
  updateDesktopWindowProject: (kind: SubWindowKind, projectId: string) => request<{ ok: boolean; kind: SubWindowKind; updated: boolean; open_windows: SubWindowKind[] }>('/api/desktop/windows/project', json({ method: 'POST', body: JSON.stringify({ kind, project_id: projectId }) })),
  closeDesktopWindow: (kind: SubWindowKind) => request<{ ok: boolean; kind: SubWindowKind; open_windows: SubWindowKind[] }>('/api/desktop/windows/close', json({ method: 'POST', body: JSON.stringify({ kind }) })),
  setDesktopTitle: (title: string) => request<{ ok: boolean; title: string }>('/api/desktop/title', json({ method: 'POST', body: JSON.stringify({ title }) })),
  openDesktopFileDialog: (payload: DesktopFileDialogPayload, token?: string | null) => desktopPost<DesktopFileDialogResult>('/api/desktop/files/open', payload, token),
  openDesktopFolderDialog: (payload: DesktopFileDialogPayload, token?: string | null) => desktopPost<DesktopFileDialogResult>('/api/desktop/files/open-folder', payload, token),
  saveDesktopFileDialog: (payload: DesktopFileDialogPayload, token?: string | null) => desktopPost<DesktopFileDialogResult>('/api/desktop/files/save', payload, token),
  revealDesktopPath: (path: string, token?: string | null) => desktopPost<{ ok: boolean; path: string; mode: string }>('/api/desktop/files/reveal', { path }, token),
  resolveDesktopClose: (action: 'close' | 'exit' | 'cancel', token?: string | null) => desktopPost<{ ok: boolean }>('/api/desktop/close/resolve', { action }, token),
  importDesktopProject: (payload: { kind: string; path: string; general_midi?: boolean; musicxml_mode?: 'auto' | 'vocal' | 'midi'; lyric_verse?: string }, token?: string | null) => desktopPost<Project>('/api/desktop/import/project', payload, token),
  importDesktopAudioClip: (payload: { project_id: string; path: string; start_ticks: number; track_id?: string }, token?: string | null) => desktopPost<{ project: Project; track: Track; clip: AudioClip }>('/api/desktop/import/audio-clip', payload, token),
  importDesktopMidiClips: (payload: { project_id: string; path: string; start_ticks: number; track_id?: string }, token?: string | null) => desktopPost<{ project: Project }>('/api/desktop/import/midi-clips', payload, token),
  importDesktopVideo: (payload: { project_id: string; path: string; start_ticks?: number; replace?: boolean }, token?: string | null) => desktopPost<{ project: Project; clip: any }>('/api/desktop/import/video', payload, token),
  exportDesktopProject: (payload: { project_id: string; fmt: string; target_path: string } & Record<string, unknown>, token?: string | null) => desktopPost<DesktopExportResult>('/api/desktop/export', payload, token),
  handoffStatus: () => request<HandoffStatus>('/api/handoff/status'),
  updateHandoffSettings: (patch: Partial<HandoffSettings>) => request<{ ok: boolean; settings: HandoffSettings; status: HandoffStatus }>('/api/handoff/settings', json({ method: 'PUT', body: JSON.stringify(patch) })),
  scanHandoffHotfolder: () => request<{ ok: boolean; detected: HandoffStatus['recent_hotfolder']; status: HandoffStatus }>('/api/handoff/scan', json({ method: 'POST', body: JSON.stringify({}) })),
  createHandoffPackage: (projectId: string) => request<HandoffArtifact>('/api/handoff/package', json({ method: 'POST', body: JSON.stringify({ project_id: projectId }) })),
  createHandoffStems: (projectId: string) => request<HandoffArtifact>('/api/handoff/stems', json({ method: 'POST', body: JSON.stringify({ project_id: projectId }) })),
  prepareHandoffRenderedVocal: (projectId: string, trackId: string) => request<HandoffArtifact>('/api/handoff/rendered-vocal', json({ method: 'POST', body: JSON.stringify({ project_id: projectId, track_id: trackId }) })),
  prepareHandoffClip: (projectId: string, trackId: string, kind: 'audio' | 'midi' | 'vocal' | 'video', clipId: string) => request<HandoffArtifact>('/api/handoff/clip', json({ method: 'POST', body: JSON.stringify({ project_id: projectId, track_id: trackId, kind, clip_id: clipId }) })),
  handoffFileUrl: (path: string) => `/api/handoff/file?path=${encodeURIComponent(path)}`,
  systemUpdateCheckStatus: () => request<SystemUpdateCheckState>('/api/system/update-check'),
  startSystemUpdateCheck: (
    force = false,
    options?: { auto?: boolean; useChinaMirror?: boolean },
  ) => {
    const params = new URLSearchParams()
    if (force) params.set('force', 'true')
    if (options?.auto) params.set('auto', 'true')
    if (options?.useChinaMirror) params.set('use_china_mirror', 'true')
    const qs = params.toString()
    return request<SystemUpdateCheckState>(`/api/system/update-check${qs ? `?${qs}` : ''}`, json({ method: 'POST', body: JSON.stringify({}) }))
  },
  updateSystemUpdatePreferences: (payload: { auto_check?: boolean; ignored_version?: string | null; clear_ignored_version?: boolean }) =>
    request<SystemUpdateCheckState>('/api/system/update/preferences', json({ method: 'PUT', body: JSON.stringify(payload) })),
  startSystemUpdateDownload: (useChinaMirror = false) =>
    request<SystemUpdateCheckState>('/api/system/update/download', json({ method: 'POST', body: JSON.stringify({ use_china_mirror: useChinaMirror }) })),
  pauseSystemUpdateDownload: () =>
    request<SystemUpdateCheckState>('/api/system/update/download/pause', json({ method: 'POST', body: JSON.stringify({}) })),
  cancelSystemUpdateDownload: () =>
    request<SystemUpdateCheckState>('/api/system/update/download/cancel', json({ method: 'POST', body: JSON.stringify({}) })),
  consumeUpdateReopenProject: () =>
    request<{ project_id: string | null }>('/api/system/update/reopen-project'),
  prepareSystemUpdateInstall: (reopenProjectId?: string | null) =>
    request<{ ok: boolean; version: string; installer_path: string; cache_dir: string; args: string[] }>(
      '/api/system/update/prepare-install',
      json({ method: 'POST', body: JSON.stringify({ reopen_project_id: reopenProjectId || null }) }),
    ),
  listProjects: () => request<any[]>('/api/projects'),
  createProject: (title: string) => request<Project>('/api/projects', json({ method: 'POST', body: JSON.stringify({ title }) })),
  createStudioDemo: () => request<Project>('/api/projects/studio-demo', json({ method: 'POST', body: JSON.stringify({}) })),
  getProject: (id: string) => request<Project>(apiPath`/api/projects/${id}`),
  saveProject: (project: Project) => request<Project>(apiPath`/api/projects/${project.id}`, json({ method: 'PUT', body: JSON.stringify(project) })),
  duplicateProject: (projectId: string) => request<Project>(apiPath`/api/projects/${projectId}/duplicate`, json({ method: 'POST' })),
  deleteProject: (projectId: string) => request<any>(apiPath`/api/projects/${projectId}`, { method: 'DELETE' }),
  listBuiltinProjectTemplates: () => request<BuiltinProjectTemplate[]>('/api/builtin-project-templates'),
  createBuiltinTemplateProject: (templateId: string, title?: string, locale?: string) => request<Project>(apiPath`/api/projects/builtin-templates/${encodeURIComponent(templateId)}`, json({ method: 'POST', body: JSON.stringify({ title: title || null, locale: locale || null }) })),
  listTemplates: (query = '') => request<any[]>(`/api/templates${query ? `?query=${encodeURIComponent(query)}` : ''}`),
  saveTemplate: (projectId: string, payload: { name: string; description?: string; tags?: string[] }) => request<any>(apiPath`/api/projects/${projectId}/templates`, json({ method: 'POST', body: JSON.stringify(payload) })),
  instantiateTemplate: (templateId: string, title?: string) => request<Project>(apiPath`/api/templates/${encodeURIComponent(templateId)}/instantiate`, json({ method: 'POST', body: JSON.stringify({ title: title || null }) })),
  deleteTemplate: (templateId: string) => request<any>(apiPath`/api/templates/${encodeURIComponent(templateId)}`, { method: 'DELETE' }),
  templatePackageExportUrl: (templateId: string) => apiPath`/api/templates/${encodeURIComponent(templateId)}/export`,
  importTemplatePackage: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<any>('/api/templates/import', { method: 'POST', body })
  },
  importDesktopTemplatePackage: (path: string, token?: string | null) => desktopPost<any>('/api/desktop/import/template', { path }, token),
  exportDesktopTemplatePackage: (templateId: string, targetPath: string, token?: string | null) => desktopPost<{ path: string; file_name: string; bytes: number; sha256: string }>('/api/desktop/export/template', { template_id: templateId, target_path: targetPath }, token),
  listSamples: (query = '') => request<any[]>(`/api/samples${query ? `?query=${encodeURIComponent(query)}` : ''}`),
  saveMidiSample: (projectId: string, payload: { clip_id: string; name: string; description?: string; tags?: string[] }) => request<any>(apiPath`/api/projects/${projectId}/samples/midi`, json({ method: 'POST', body: JSON.stringify(payload) })),
  saveVocalSample: (projectId: string, payload: { track_id: string; clip_id: string; name: string; description?: string; tags?: string[] }) => request<any>(apiPath`/api/projects/${projectId}/samples/vocal`, json({ method: 'POST', body: JSON.stringify(payload) })),
  saveArrangementSample: (projectId: string, payload: { track_id: string; start_ticks: number; end_ticks: number; name: string; description?: string; tags?: string[] }) => request<any>(apiPath`/api/projects/${projectId}/samples/arrangement`, json({ method: 'POST', body: JSON.stringify(payload) })),
  insertSample: (projectId: string, sampleId: string, payload: { target_track_id: string; start_ticks: number }) => request<any>(apiPath`/api/projects/${projectId}/samples/${encodeURIComponent(sampleId)}/insert`, json({ method: 'POST', body: JSON.stringify(payload) })),
  saveAudioSample: (projectId: string, payload: { clip_id: string; name: string; description?: string; tags?: string[]; start_ticks?: number | null; end_ticks?: number | null }) => request<any>(apiPath`/api/projects/${projectId}/samples/audio`, json({ method: 'POST', body: JSON.stringify(payload) })),
  saveVideoSample: (projectId: string, payload: { name: string; description?: string; tags?: string[] }) => request<any>(apiPath`/api/projects/${projectId}/samples/video`, json({ method: 'POST', body: JSON.stringify(payload) })),
  insertAudioSample: (projectId: string, sampleId: string, startTicks: number, targetTrackId?: string) => request<any>(apiPath`/api/projects/${projectId}/samples/${encodeURIComponent(sampleId)}/insert-audio`, json({ method: 'POST', body: JSON.stringify({ start_ticks: Math.max(0, Math.round(startTicks)), target_track_id: targetTrackId || null }) })),
  insertVideoSample: (projectId: string, sampleId: string, startTicks: number) => request<any>(apiPath`/api/projects/${projectId}/samples/${encodeURIComponent(sampleId)}/insert-video`, json({ method: 'POST', body: JSON.stringify({ start_ticks: Math.max(0, Math.round(startTicks)) }) })),
  sampleMediaUrl: (sampleId: string) => apiPath`/api/samples/${encodeURIComponent(sampleId)}/media`,
  deleteSample: (sampleId: string) => request<any>(apiPath`/api/samples/${encodeURIComponent(sampleId)}`, { method: 'DELETE' }),
  updateProjectOrganization: (projectId: string, patch: { pinned?: boolean; tags?: string[]; folders?: string[] }) => request<Project>(apiPath`/api/projects/${projectId}/organization`, json({ method: 'PATCH', body: JSON.stringify(patch) })),
  addTrack: (projectId: string, payload: object) => request<Track>(apiPath`/api/projects/${projectId}/tracks`, json({ method: 'POST', body: JSON.stringify(payload) })),
  createVocalDoubles: (projectId: string, trackId: string, payload: { count: number; similarity: number; randomize_user_pitch: boolean }) => request<{ project: Project; tracks: Track[] }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-doubles`, json({ method: 'POST', body: JSON.stringify(payload) })),
  createHarmony: (projectId: string, trackId: string, payload: HarmonyGenerateOptions) => request<{ project: Project; tracks: Track[] }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/harmony`, json({ method: 'POST', body: JSON.stringify(payload) })),
  pronunciationCandidates: (lyric: string, language: string) => request<{ candidates: PronunciationCandidate[] }>(`/api/pronunciation-candidates?lyric=${encodeURIComponent(lyric)}&language=${encodeURIComponent(language)}`),
  applyPronunciationOverride: (projectId: string, trackId: string, noteId: string, syllable: string) => request<{ project: Project; note: PronunciationNotePayload }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}/pronunciation`, json({ method: 'POST', body: JSON.stringify({ syllable }) })),
  resetPronunciationOverride: (projectId: string, trackId: string, noteId: string) => request<{ project: Project; note: PronunciationNotePayload }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}/pronunciation`, { method: 'DELETE' }),
  addNote: (projectId: string, trackId: string, note: Partial<Note>) => request<Note>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes`, json({ method: 'POST', body: JSON.stringify(note) })),
  updateNote: (projectId: string, trackId: string, noteId: string, patch: Partial<Note>) => request<Note>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}`, json({ method: 'PATCH', body: JSON.stringify(patch) })),
  deleteNote: (projectId: string, trackId: string, noteId: string) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}`, { method: 'DELETE' }),
  independentVocalMix: (project: Project, trackId: string) => request<{ path: string }>(apiPath`/api/projects/${project.id}/tracks/${trackId}/independent-vocal-mix`, json({ method: 'POST', body: JSON.stringify(project) })),
  splitNote: (projectId: string, trackId: string, noteId: string, splitTicks: number) => request<{ first: Note; second: Note; project?: Project }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}/split`, json({ method: 'POST', body: JSON.stringify({ split_ticks: splitTicks }) })),
  copyVocalRange: (projectId: string, trackId: string, startTicks: number, endTicks: number) => request<{ notes: Note[]; count: number }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-range/copy`, json({ method: 'POST', body: JSON.stringify({ start_ticks: startTicks, end_ticks: endTicks }) })),
  vocalRangeOperation: (projectId: string, trackId: string, operation: 'split' | 'delete' | 'move', payload: { start_ticks: number; end_ticks: number; delta_ticks?: number }) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-range/${operation}`, json({ method: 'POST', body: JSON.stringify(payload) })),
  splitVocalClip: (projectId: string, trackId: string, clipId: string, splitTicks: number) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/${clipId}/split`, json({ method: 'POST', body: JSON.stringify({ split_ticks: splitTicks }) })),
  setVocalClipDisabled: (projectId: string, trackId: string, clipId: string, disabled: boolean) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/${clipId}/disabled`, json({ method: 'POST', body: JSON.stringify({ disabled }) })),
  resizeVocalClip: (projectId: string, trackId: string, clipId: string, startTicks: number, endTicks: number) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/${clipId}/resize`, json({ method: 'POST', body: JSON.stringify({ start_ticks: startTicks, end_ticks: endTicks }) })),
  copyVocalClip: (projectId: string, trackId: string, clipId: string) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/${clipId}/copy`, json({ method: 'POST', body: JSON.stringify({}) })),
  pasteVocalClip: (projectId: string, trackId: string, clipboard: any, startTicks: number) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/paste`, json({ method: 'POST', body: JSON.stringify({ clipboard, start_ticks: startTicks }) })),
  duplicateVocalClip: (projectId: string, trackId: string, clipId: string, startTicks?: number) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/${clipId}/duplicate`, json({ method: 'POST', body: JSON.stringify({ start_ticks: startTicks }) })),
  deleteVocalClip: (projectId: string, trackId: string, clipId: string) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-clips/${clipId}`, { method: 'DELETE' }),
  moveVocalRanges: (projectId: string, trackIds: string[], startTicks: number, endTicks: number, deltaTicks: number, trackDelta = 0) => request<any>(apiPath`/api/projects/${projectId}/vocal-ranges/move`, json({ method: 'POST', body: JSON.stringify({ track_ids: trackIds, start_ticks: startTicks, end_ticks: endTicks, delta_ticks: deltaTicks, track_delta: trackDelta }) })),
  moveArrangementRange: (projectId: string, mediaTrackIds: string[], vocalTrackIds: string[], startTicks: number, endTicks: number, deltaTicks: number, trackDelta = 0) => request<any>(apiPath`/api/projects/${projectId}/arrangement-range/move`, json({ method: 'POST', body: JSON.stringify({ media_track_ids: mediaTrackIds, vocal_track_ids: vocalTrackIds, start_ticks: startTicks, end_ticks: endTicks, delta_ticks: deltaTicks, track_delta: trackDelta }) })),
  duplicateArrangementRange: (projectId: string, mediaTrackIds: string[], vocalTrackIds: string[], startTicks: number, endTicks: number) => request<any>(apiPath`/api/projects/${projectId}/arrangement-range/duplicate`, json({ method: 'POST', body: JSON.stringify({ media_track_ids: mediaTrackIds, vocal_track_ids: vocalTrackIds, start_ticks: startTicks, end_ticks: endTicks }) })),
  pasteVocalNotes: (projectId: string, trackId: string, notes: Note[], startTicks: number) => request<any>(apiPath`/api/projects/${projectId}/tracks/${trackId}/vocal-notes/paste`, json({ method: 'POST', body: JSON.stringify({ notes, start_ticks: startTicks }) })),
  pasteVocalNoteRanges: (projectId: string, operations: { track_id: string; notes: Note[]; start_ticks: number }[]) => request<any>(apiPath`/api/projects/${projectId}/vocal-notes/paste-multi`, json({ method: 'POST', body: JSON.stringify({ operations }) })),
  pasteArrangementRange: (projectId: string, payload: { audio_items: { track_id: string; clip: AudioClip; relative_start: number }[]; midi_items: { track_id: string; clip: MidiClip; relative_start: number }[]; vocal_items: { track_id: string; notes: Note[]; relative_start: number }[] }, cursorTicks: number) => request<any>(apiPath`/api/projects/${projectId}/arrangement-range/paste`, json({ method: 'POST', body: JSON.stringify({ ...payload, cursor_ticks: cursorTicks }) })),
  insertMelisma: (projectId: string, trackId: string, noteId: string, payload: { start_ticks: number; duration_ticks: number; pitch: number }) => request<{ melisma: Note; notes: Note[]; project?: Project }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}/melisma`, json({ method: 'POST', body: JSON.stringify(payload) })),
  mergeNotes: (projectId: string, trackId: string, noteIds: string[]) => request<Note>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/merge`, json({ method: 'POST', body: JSON.stringify({ note_ids: noteIds }) })),
  rippleDeleteRange: (projectId: string, startTicks: number, endTicks: number) => request<any>(apiPath`/api/projects/${projectId}/editing/ripple-delete-range`, json({ method: 'POST', body: JSON.stringify({ start_ticks: Math.round(startTicks), end_ticks: Math.round(endTicks) }) })),
  processClip: (projectId: string, trackId: string, clipId: string, payload: { operation: string; pitch_semitones?: number; formant_semitones?: number; tempo_factor?: number }) => request<{ project: Project; track: Track; clip: AudioClip; media: MediaFile | null; analyzed_bpm: number | null }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/clips/${clipId}/process`, json({ method: 'POST', body: JSON.stringify(payload) })),
  bounceInPlace: (projectId: string, trackId: string, payload: { clip_id?: string | null; destination: 'replace' | 'new_track' }) => request<{ project: Project; source_track: Track; track: Track; clip: AudioClip; media: MediaFile | null }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/bounce-in-place`, json({ method: 'POST', body: JSON.stringify(payload) })),
  freezeTrack: (projectId: string, trackId: string) => request<{ project: Project; track: Track; clip: AudioClip; media: MediaFile | null }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/freeze`, json({ method: 'POST' })),
  unfreezeTrack: (projectId: string, trackId: string) => request<{ project: Project; track: Track; removed_clip_id?: string | null }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/unfreeze`, json({ method: 'POST' })),
  consolidateClips: (projectId: string, trackId: string, clipIds: string[]) => request<{ project: Project; track: Track; clip: AudioClip; media: MediaFile | null; results: { track: Track; clip: AudioClip; media: MediaFile | null }[] }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/clips/consolidate`, json({ method: 'POST', body: JSON.stringify({ clip_ids: clipIds }) })),
  consolidateProjectClips: (projectId: string, clipIds: string[]) => request<{ project: Project; track: Track; clip: AudioClip; media: MediaFile | null; results: { track: Track; clip: AudioClip; media: MediaFile | null }[] }>(apiPath`/api/projects/${projectId}/clips/consolidate`, json({ method: 'POST', body: JSON.stringify({ clip_ids: clipIds }) })),
  warpClip: (projectId: string, trackId: string, clipId: string, payload: { enabled?: boolean; markers?: WarpMarker[]; reset?: boolean; sync_project?: boolean; mode?: string; set_clip_start?: number; slide?: number }) => request<{ project: Project; track: Track; clip: AudioClip; media: MediaFile | null }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/clips/${clipId}/warp`, json({ method: 'POST', body: JSON.stringify(payload) })),
  clipVocalToMidi: (projectId: string, trackId: string, clipId: string) => request<{ project: Project; track: Track; provenance: Record<string, unknown> }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/clips/${clipId}/vocal-to-midi`, json({ method: 'POST', body: JSON.stringify({}) })),
  instruments: () => request<any>('/api/instruments'),
  createAiInstrumentTrack: (projectId: string, instrumentName: string, name?: string) => request<{ project: Project; track: Track }>(apiPath`/api/projects/${projectId}/ai-instrument-tracks`, json({ method: 'POST', body: JSON.stringify({ instrument_name: instrumentName, name: name || '' }) })),
  renderInstrument: (projectId: string, trackId: string) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/instrument`, json({ method: 'POST', body: JSON.stringify({ track_id: trackId }) })),
  renderVocal: (projectId: string, trackId: string) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/vocal`, json({ method: 'POST', body: JSON.stringify({ track_id: trackId }) })),
  renderedF0: (projectId: string, trackId: string) => request<{ frame_ms: number; times: number[]; f0_hz: (number | null)[]; source?: string }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/rendered-f0`),
  vocal2bgm: (projectId: string, sourceAudio: string, caption: string, trackId?: string, clipId?: string, musicTrackClasses?: string[]) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/vocal2bgm`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, caption, track_id: trackId || null, clip_id: clipId || null, music_track_classes: musicTrackClasses || null }) })),
  instrumentLayer: (projectId: string, sourceAudio: string, musicTrack: string, caption: string, trackId?: string, clipId?: string, selection?: { startS: number; endS: number }, lyrics = '') => request<RenderJob>(apiPath`/api/projects/${projectId}/render/instrument-layer`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, music_track: musicTrack, caption, lyrics, track_id: trackId || null, clip_id: clipId || null, start_s: selection?.startS ?? 0, end_s: selection?.endS ?? -1 }) })),
  createAddLayerCandidates: (projectId: string, payload: { layer_type: string; caption: string; start_s: number; end_s: number; use_full_project_context: boolean; candidate_count: number; lyrics?: string; custom_instrument?: string }) => request<{ candidate_group_id: string; jobs: RenderJob[] }>(apiPath`/api/projects/${projectId}/render/add-layer/candidates`, json({ method: 'POST', body: JSON.stringify(payload) })),
  commitAddLayerCandidate: (projectId: string, jobId: string) => request<{ job: RenderJob; track: Track; clip: AudioClip; already_committed: boolean }>(apiPath`/api/projects/${projectId}/render/add-layer/${encodeURIComponent(jobId)}/commit`, json({ method: 'POST', body: JSON.stringify({}) })),
  extractStem: (projectId: string, sourceAudio: string, musicTrack: string, trackId?: string, clipId?: string) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/extract-stem`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, music_track: musicTrack, track_id: trackId || null, clip_id: clipId || null }) })),
  coverGenerate: (projectId: string, sourceAudio: string, caption: string, coverStrength: number, trackId?: string, clipId?: string) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/cover`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, caption, cover_strength: coverStrength, track_id: trackId || null, clip_id: clipId || null }) })),
  repaint: (projectId: string, sourceAudio: string, startS: number, endS: number, caption: string, clipId?: string, options?: { lyrics?: string; repaintStrength?: number }) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/repaint`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, start_s: startS, end_s: endS, caption, clip_id: clipId || null, lyrics: options?.lyrics || '', repaint_strength: options?.repaintStrength ?? null }) })),
  analyzeMusicEnhancement: (projectId: string, selection: { startS: number; endS: number }) => request<{ bpm: number; key: string; key_confidence: number; key_source: string }>(apiPath`/api/projects/${projectId}/render/music-enhance/analyze`, json({ method: 'POST', body: JSON.stringify({ start_s: selection.startS, end_s: selection.endS }) })),
  musicEnhance: (projectId: string, selection: { startS: number; endS: number }, caption: string, lyrics: string, consistency: number, keyOverride: string, musicBackend: 'auto' | 'acestep' | 'flash' = 'auto') => request<RenderJob>(apiPath`/api/projects/${projectId}/render/music-enhance`, json({ method: 'POST', body: JSON.stringify({ start_s: selection.startS, end_s: selection.endS, caption, lyrics, cover_strength: consistency, key_override: keyOverride, music_backend: musicBackend }) })),
  commitEnhancement: (projectId: string, jobId: string, placement: 'new_track' | 'replace') => request<{ job: RenderJob; track: Track; clip: AudioClip; already_committed: boolean; replacement?: Record<string, number> | null }>(apiPath`/api/projects/${projectId}/render/music-enhance/${encodeURIComponent(jobId)}/commit`, json({ method: 'POST', body: JSON.stringify({ placement }) })),
  soundGenerate: (projectId: string, selection: { startS: number; endS: number }, prompt: string, options?: { referenceAudio?: string; pitch?: number; loudness?: number; loopReady?: boolean; loopCrossfadeMs?: number }) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/sound-generate`, json({ method: 'POST', body: JSON.stringify({ start_s: selection.startS, end_s: selection.endS, caption: prompt, source_audio: options?.referenceAudio || null, sound_pitch_shift: options?.pitch ?? 0, sound_loudness: options?.loudness ?? 1, sound_loop_ready: options?.loopReady ?? false, sound_loop_crossfade_ms: options?.loopCrossfadeMs ?? 0 }) })),
  listSoundPool: (projectId: string) => request<{ entries: SoundPoolEntry[] }>(apiPath`/api/projects/${projectId}/sound-pool`),
  renameSoundPoolEntry: (projectId: string, entryId: string, name: string) => request<{ entry: SoundPoolEntry }>(apiPath`/api/projects/${projectId}/sound-pool/${encodeURIComponent(entryId)}/rename`, json({ method: 'POST', body: JSON.stringify({ name }) })),
  deleteSoundPoolEntry: (projectId: string, entryId: string) => request<any>(apiPath`/api/projects/${projectId}/sound-pool/${encodeURIComponent(entryId)}`, { method: 'DELETE' }),
  soundPoolAudioUrl: (projectId: string, entryId: string) => apiPath`/api/projects/${projectId}/sound-pool/${encodeURIComponent(entryId)}/audio`,
  placeSoundPoolEntry: (projectId: string, entryId: string, startTicks: number, trackId?: string) => request<{ project: Project; clips: AudioClip[]; tracks: Track[] }>(apiPath`/api/projects/${projectId}/sound-pool/${encodeURIComponent(entryId)}/place`, json({ method: 'POST', body: JSON.stringify({ arrangement_start_ticks: Math.max(0, Math.round(startTicks)), track_id: trackId || null }) })),
  speechGenerate: (projectId: string, arrangementStartTicks: number, script: string, options?: { voice?: string; speed?: number; pitch?: number; loudness?: number; rows?: SpeechStoryboardRowPayload[] }) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/speech-generate`, json({ method: 'POST', body: JSON.stringify({ arrangement_start_ticks: Math.max(0, Math.round(arrangementStartTicks)), caption: script, speech_voice: options?.voice || 'en_US-lessac-medium', speech_speed: options?.speed ?? 1, speech_pitch: options?.pitch ?? 0, speech_loudness: options?.loudness ?? 1, ...(options?.rows ? { speech_rows: options.rows } : {}) }) })),
  speechParse: (projectId: string, script: string, defaultVoice: string) => request<{ rows: SpeechStoryboardRowPayload[] }>(apiPath`/api/projects/${projectId}/speech/parse`, json({ method: 'POST', body: JSON.stringify({ script, default_voice: defaultVoice }) })),
  speechPreviewLineUrl: async (projectId: string, row: SpeechStoryboardRowPayload): Promise<string> => {
    const response = await authedFetch(apiPath`/api/projects/${projectId}/speech/preview-line`, json({ method: 'POST', body: JSON.stringify({ voice: row.voice, text: row.text, speed: row.speed, pitch: row.pitch }) }))
    if (!response.ok) {
      const detail = await response.json().catch(() => null)
      throw new Error((detail && detail.detail) || `speech line preview failed (${response.status})`)
    }
    return URL.createObjectURL(await response.blob())
  },
  speechStoryboardGet: (projectId: string) => request<{ rows: SpeechStoryboardRowPayload[] }>(apiPath`/api/projects/${projectId}/speech/storyboard`),
  speechStoryboardPut: (projectId: string, rows: SpeechStoryboardRowPayload[]) => request<{ rows: SpeechStoryboardRowPayload[] }>(apiPath`/api/projects/${projectId}/speech/storyboard`, json({ method: 'PUT', body: JSON.stringify({ rows }) })),
  text2music: (projectId: string, caption: string, durationSeconds: number, arrangementStartTicks: number, lyrics = '') => request<RenderJob>(apiPath`/api/projects/${projectId}/render/text2music`, json({ method: 'POST', body: JSON.stringify({ caption, lyrics, duration_seconds: durationSeconds, arrangement_start_ticks: Math.max(0, Math.round(arrangementStartTicks)) }) })),
  separate: (projectId: string, sourceAudio: string, clipId?: string) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/separate`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, clip_id: clipId || null }) })),
  svc: (projectId: string, sourceAudio: string, referenceVoice: string, clipId?: string, transpose?: { pitchShift: number; autoShift: boolean }) => request<RenderJob>(apiPath`/api/projects/${projectId}/render/svc`, json({ method: 'POST', body: JSON.stringify({ source_audio: sourceAudio, reference_voice: referenceVoice, clip_id: clipId || null, pitch_shift: transpose?.pitchShift || 0, auto_shift: transpose?.autoShift || false }) })),
  listVoices: () => request<VoiceProfile[]>('/api/voices'),
  voiceLibrary: () => request<VoiceLibraryState>('/api/voice-library'),
  setVoiceLike: (voiceId: string, liked: boolean) => request<VoiceLibraryState>(apiPath`/api/voice-library/likes/${encodeURIComponent(voiceId)}`, json({ method: 'PUT', body: JSON.stringify({ liked }) })),
  recordVoiceUse: (voiceId: string) => request<VoiceLibraryState>(apiPath`/api/voice-library/recent/${encodeURIComponent(voiceId)}`, json({ method: 'POST' })),
  renameVoice: (voiceId: string, name: string) => request<VoiceProfile>(apiPath`/api/voices/${voiceId}`, json({ method: 'PATCH', body: JSON.stringify({ name }) })),
  trimVoice: (voiceId: string, startSeconds: number, endSeconds: number) => request<VoiceProfile>(apiPath`/api/voices/${voiceId}/trim`, json({ method: 'POST', body: JSON.stringify({ start_seconds: startSeconds, end_seconds: endSeconds }) })),
  updateMediaOrganization: (mediaName: string, patch: { tags?: string[]; folders?: string[]; display_name?: string }) => request<MediaFile>(apiPath`/api/media/${encodeURIComponent(mediaName)}/organization`, json({ method: 'PATCH', body: JSON.stringify(patch) })),
  deleteVoice: (voiceId: string, unassign = false) => request<any>(`${apiPath`/api/voices/${voiceId}`}${unassign ? '?unassign=true' : ''}`, { method: 'DELETE' }),
  diffsingerStatus: () => request<{ loaded_count: number; loaded_models: string[]; session_hits: number; renders_completed: number; providers: string[]; active_provider?: string; available_providers?: string[]; gpu_accelerated?: boolean; provider_preference?: string; last_fallback_reason?: string; voicebanks: number; vocoders: number }>('/api/diffsinger/status'),
  listDiffSingerVoicebanks: () => request<DiffSingerVoicebank[]>('/api/diffsinger/voicebanks'),
  listDiffSingerVocoders: () => request<DiffSingerVocoder[]>('/api/diffsinger/vocoders'),
  listDiffSingerCatalog: () => request<{ items: OpenCatalogItem[] }>('/api/diffsinger/catalog'),
  installDiffSingerCatalogItem: (payload: { item_id: string; use_mirror?: boolean; include_recommended_vocoder?: boolean; wait?: boolean }) => request<any>('/api/diffsinger/catalog/install', json({ method: 'POST', body: JSON.stringify(payload) })),
  listSystemSoundFonts: () => request<{ fluidsynth: any; catalog: OpenCatalogItem[] }>('/api/system/soundfonts'),
  installSystemSoundFont: (payload: { item_id: string; wait?: boolean }) => request<any>('/api/system/soundfonts/install', json({ method: 'POST', body: JSON.stringify(payload) })),
  importDiffSingerPath: (path: string, kind: 'auto' | 'voicebank' | 'vocoder' = 'auto') => request<{ kind: string; install_dir: string; voicebanks: DiffSingerVoicebank[]; vocoders: DiffSingerVocoder[] }>('/api/diffsinger/import', json({ method: 'POST', body: JSON.stringify({ path, kind }) })),
  importDiffSingerArchive: async (file: File, kind: 'auto' | 'voicebank' | 'vocoder' = 'auto'): Promise<{ kind: string; install_dir: string; voicebanks: DiffSingerVoicebank[]; vocoders: DiffSingerVocoder[] }> => {
    const body = new FormData()
    body.append('file', file)
    body.append('kind', kind)
    const response = await authedFetch('/api/diffsinger/import-archive', { method: 'POST', body })
    if (!response.ok) throw new Error(`${response.status}: ${await response.text()}`)
    return response.json()
  },
  deleteDiffSingerVoicebank: (voicebankId: string) => request<{ ok: boolean; voicebank_id: string }>(apiPath`/api/diffsinger/voicebanks/${encodeURIComponent(voicebankId)}`, { method: 'DELETE' }),
  deleteDiffSingerVocoder: (vocoderId: string) => request<{ ok: boolean; vocoder_id: string }>(apiPath`/api/diffsinger/vocoders/${encodeURIComponent(vocoderId)}`, { method: 'DELETE' }),
  predictDiffSingerPitch: (projectId: string, trackId: string, payload?: { voicebank_id?: string; steps?: number; start_ticks?: number | null; end_ticks?: number | null }) => request<DiffSingerPredictedF0>(apiPath`/api/projects/${projectId}/tracks/${trackId}/predict-pitch`, json({ method: 'POST', body: JSON.stringify(payload || {}) })),
  bakeDiffSingerPitch: (projectId: string, trackId: string, payload?: { voicebank_id?: string; steps?: number; start_ticks?: number | null; end_ticks?: number | null; sample_step_ms?: number; recalculate?: boolean }) => request<{ project: Project; track: Track; baked_points: number; range_start_ticks: number; range_end_ticks: number; voicebank_id: string }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/bake-predicted-pitch`, json({ method: 'POST', body: JSON.stringify(payload || {}) })),
  predictedF0: (projectId: string, trackId: string, optional = true) => request<DiffSingerPredictedF0 | null>(`${apiPath`/api/projects/${projectId}/tracks/${trackId}/predicted-f0`}${optional ? '?optional=true' : ''}`),
  setDiffSingerVoiceMix: (projectId: string, trackId: string, speakerMix: Record<string, number>) => request<Track>(apiPath`/api/projects/${projectId}/tracks/${trackId}/diffsinger/voice-mix`, json({ method: 'POST', body: JSON.stringify({ speaker_mix: speakerMix }) })),
  applyPredictedPhonemes: (projectId: string, trackId: string, payload?: { voicebank_id?: string; steps?: number }) => request<{ project: Project; track: Track; updated_notes: number; predicted: DiffSingerPredictedF0 }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/apply-predicted-phonemes`, json({ method: 'POST', body: JSON.stringify(payload || {}) })),
  updateNotePhonemeTimings: (projectId: string, trackId: string, noteId: string, timings: { symbol: string; start_ms: number; duration_ms: number; is_vowel?: boolean; locked?: boolean | null }[], lock = true) => request<Note>(apiPath`/api/projects/${projectId}/tracks/${trackId}/notes/${noteId}/phoneme-timings`, json({ method: 'POST', body: JSON.stringify({ timings, lock }) })),
  listUnisonPresets: () => request<UnisonPreset[]>('/api/unison-presets'),
  saveUnisonPreset: (projectId: string, trackId: string, payload: { name: string; tags: string[]; language: string }) => request<UnisonPreset>(apiPath`/api/projects/${projectId}/tracks/${trackId}/unison/presets`, json({ method: 'POST', body: JSON.stringify(payload) })),
  applyUnisonPreset: (projectId: string, trackId: string, presetId: string) => request<{ track: Track; preset: UnisonPreset }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/unison/apply-preset`, json({ method: 'POST', body: JSON.stringify({ preset_id: presetId }) })),
  updateUnisonPreset: (presetId: string, payload: { name?: string; tags?: string[]; language?: string }) => request<UnisonPreset>(apiPath`/api/unison-presets/${encodeURIComponent(presetId)}`, json({ method: 'PATCH', body: JSON.stringify(payload) })),
  deleteUnisonPreset: (presetId: string) => request<any>(apiPath`/api/unison-presets/${encodeURIComponent(presetId)}`, { method: 'DELETE' }),
  listInstrumentUnisonPresets: () => request<InstrumentUnisonPreset[]>('/api/instrument-unison-presets'),
  saveInstrumentUnisonPreset: (projectId: string, trackId: string, payload: { name: string; tags: string[] }) => request<InstrumentUnisonPreset>(apiPath`/api/projects/${projectId}/tracks/${trackId}/instrument-unison/presets`, json({ method: 'POST', body: JSON.stringify(payload) })),
  applyInstrumentUnisonPreset: (projectId: string, trackId: string, presetId: string) => request<{ track: Track; preset: InstrumentUnisonPreset }>(apiPath`/api/projects/${projectId}/tracks/${trackId}/instrument-unison/apply-preset`, json({ method: 'POST', body: JSON.stringify({ preset_id: presetId }) })),
  updateInstrumentUnisonPreset: (presetId: string, payload: { name?: string; tags?: string[] }) => request<InstrumentUnisonPreset>(apiPath`/api/instrument-unison-presets/${encodeURIComponent(presetId)}`, json({ method: 'PATCH', body: JSON.stringify(payload) })),
  deleteInstrumentUnisonPreset: (presetId: string) => request<any>(apiPath`/api/instrument-unison-presets/${encodeURIComponent(presetId)}`, { method: 'DELETE' }),
  timePhonemes: (symbols: string[], durationMs: number) => request<any[]>('/api/phonemes/time', json({ method: 'POST', body: JSON.stringify({ symbols, duration_ms: durationMs }) })),
  jobs: () => request<RenderJob[]>('/api/jobs'),
  cancelJob: (jobId: string) => request<RenderJob>(apiPath`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),
  listMedia: () => request<MediaFile[]>('/api/media'),
  listSmartMediaCollections: () => request<SmartMediaCollection[]>('/api/media/smart-collections'),
  saveSmartMediaCollection: (payload: { name: string; match: string; rules: SmartMediaRule[] }, collectionId?: string) => request<SmartMediaCollection>(`/api/media/smart-collections${collectionId ? `/${encodeURIComponent(collectionId)}` : ''}`, json({ method: collectionId ? 'PATCH' : 'POST', body: JSON.stringify(payload) })),
  deleteSmartMediaCollection: (collectionId: string) => request<any>(apiPath`/api/media/smart-collections/${encodeURIComponent(collectionId)}`, { method: 'DELETE' }),
  deleteMedia: (mediaName: string) => request<any>(apiPath`/api/media/${encodeURIComponent(mediaName)}`, { method: 'DELETE' }),
  placeMediaClip: (projectId: string, mediaName: string, startTicks: number, trackId?: string) => request<{ project: Project; track: Track; clip: AudioClip }>(apiPath`/api/projects/${projectId}/media/clip`, json({ method: 'POST', body: JSON.stringify({ media_name: mediaName, start_ticks: Math.max(0, Math.round(startTicks)), track_id: trackId || null }) })),
  pasteMidiClip: (projectId: string, clipId: string, targetTrackId: string, startTicks: number) => request<{ project: Project; clip: import('./types').MidiClip; type_conversion: boolean }>(apiPath`/api/projects/${projectId}/midi-clips/${clipId}/paste`, json({ method: 'POST', body: JSON.stringify({ target_track_id: targetTrackId, start_ticks: Math.max(0, Math.round(startTicks)) }) })),
  importMidiClips: (projectId: string, file: File, startTicks: number, trackId?: string) => {
    const body = new FormData()
    body.append('file', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (trackId) body.append('track_id', trackId)
    return request<{ project: Project; clips: import('./types').MidiClip[]; tracks: Track[]; ppq_scaled: boolean; tempo_map_imported: boolean }>(apiPath`/api/projects/${projectId}/import-midi-clips`, { method: 'POST', body })
  },
  importVocalMidi: (projectId: string, file: File, startTicks: number, trackId?: string, splitPolyphony = false) => {
    const body = new FormData()
    body.append('file', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (trackId) body.append('track_id', trackId)
    if (splitPolyphony) body.append('split_polyphony', 'true')
    return request<{ project: Project; tracks: Track[]; track_results: any[]; vocal_tracks_imported: number; vocal_notes_imported: number; ppq_scaled: boolean; tempo_map_imported: boolean }>(apiPath`/api/projects/${projectId}/import-vocal-midi`, { method: 'POST', body })
  },
  importMusicXml: (projectId: string, file: File, startTicks: number, trackId?: string) => {
    const body = new FormData()
    body.append('file', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (trackId) body.append('track_id', trackId)
    return request<{ project: Project; tracks: Track[]; track_results: any[]; vocal_tracks_imported: number; vocal_notes_imported: number; instrumental_parts_imported: number; instrumental_tracks_imported: number; instrumental_clips_imported: number; ppq_scaled: boolean; tempo_map_imported: boolean }>(apiPath`/api/projects/${projectId}/import-musicxml`, { method: 'POST', body })
  },
  importScoreFiles: (projectId: string, files: File[], startTicks: number, splitPolyphony = false) => {
    const body = new FormData()
    for (const file of files) body.append('files', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (splitPolyphony) body.append('split_polyphony', 'true')
    return request<{ project: Project; tracks: Track[]; file_results: any[]; files_imported: number; vocal_tracks_imported: number; vocal_notes_imported: number; instrumental_parts_imported: number; instrumental_tracks_imported: number; instrumental_clips_imported: number; ppq_scaled: boolean; tempo_map_imported: boolean }>(apiPath`/api/projects/${projectId}/import-score-files`, { method: 'POST', body })
  },
  importArrangementFiles: (projectId: string, files: File[], startTicks: number, splitPolyphony = false) => {
    const body = new FormData()
    for (const file of files) body.append('files', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (splitPolyphony) body.append('split_polyphony', 'true')
    return request<{ project: Project; tracks: Track[]; clips: AudioClip[]; file_results: any[]; files_imported: number; vocal_tracks_imported: number; vocal_notes_imported: number; instrumental_parts_imported: number; instrumental_tracks_imported: number; instrumental_clips_imported: number; audio_files_imported: number; ppq_scaled: boolean; tempo_map_imported: boolean }>(apiPath`/api/projects/${projectId}/import-arrangement-files`, { method: 'POST', body })
  },
  importAudioFiles: (projectId: string, files: File[], startTicks: number, trackId?: string) => {
    const body = new FormData()
    for (const file of files) body.append('files', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (trackId) body.append('track_id', trackId)
    return request<{ project: Project; tracks: Track[]; clips: AudioClip[]; file_results: any[]; files_imported: number }>(apiPath`/api/projects/${projectId}/import-audio-files`, { method: 'POST', body })
  },
  importVocalUfdata: (projectId: string, file: File, startTicks: number, trackId?: string) => {
    const body = new FormData()
    body.append('file', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    if (trackId) body.append('track_id', trackId)
    return request<{ project: Project; tracks: Track[]; track_results: any[]; vocal_tracks_imported: number; vocal_notes_imported: number; ppq_scaled: boolean; tempo_map_imported: boolean }>(apiPath`/api/projects/${projectId}/import-vocal-ufdata`, { method: 'POST', body })
  },
  importVideoTrack: (projectId: string, file: File, startTicks: number) => {
    const body = new FormData()
    body.append('file', file)
    body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
    return request<{ project: Project; clip: import('./types').VideoClip }>(apiPath`/api/projects/${projectId}/video-track/import`, { method: 'POST', body })
  },
  replaceVideoTrack: (projectId: string, file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<{ project: Project; clip: import('./types').VideoClip }>(apiPath`/api/projects/${projectId}/video-track/replace`, { method: 'POST', body })
  },
  detachVideoAudio: (projectId: string) => request<{ project: Project; clip: AudioClip }>(apiPath`/api/projects/${projectId}/video-track/detach-audio`, json({ method: 'POST', body: JSON.stringify({}) })),
  reattachVideoAudio: (projectId: string) => request<{ project: Project; clip: any }>(apiPath`/api/projects/${projectId}/video-track/reattach-audio`, json({ method: 'POST', body: JSON.stringify({}) })),
  pluginCapabilities: () => request<PluginHostCapabilities>('/api/plugins/capabilities'),
  scanPlugins: (paths: string[] = []) => request<PluginScanResult>('/api/plugins/scan', json({ method: 'POST', body: JSON.stringify({ paths }) })),
  addExternalPluginEffect: (projectId: string, payload: { path: string; plugin_name?: string; owner: 'track' | 'bus' | 'master'; owner_id?: string }) => request<EffectInstance>(apiPath`/api/projects/${projectId}/external-plugin-effects`, json({ method: 'POST', body: JSON.stringify(payload) })),
  fxLibrary: () => request<FxLibraryState>('/api/fx-library'),
  setFxLike: (effectType: string, liked: boolean) => request<FxLibraryState>(apiPath`/api/fx-library/likes/${encodeURIComponent(effectType)}`, json({ method: 'PUT', body: JSON.stringify({ liked }) })),
  recordFxRecent: (effectType: string) => request<FxLibraryState>(apiPath`/api/fx-library/recent/${encodeURIComponent(effectType)}`, json({ method: 'POST' })),
  saveFxChain: (name: string, effects: EffectInstance[]) => request<any>('/api/fx-library/chains', json({ method: 'POST', body: JSON.stringify({ name, effects }) })),
  renameFxChain: (chainId: string, name: string) => request<any>(apiPath`/api/fx-library/chains/${encodeURIComponent(chainId)}`, json({ method: 'PATCH', body: JSON.stringify({ name }) })),
  deleteFxChain: (chainId: string) => request<any>(apiPath`/api/fx-library/chains/${encodeURIComponent(chainId)}`, { method: 'DELETE' }),
  mvTimeline: async (projectId: string, signal?: AbortSignal, analysis = true): Promise<{ scene: Record<string, unknown>; timeline: import('./mv/types').MvTimeline; assets: import('./mv/types').MvAssetUrls; analyzed: boolean }> => {
    const response = await authedFetch(`${apiPath`/api/projects/${projectId}/mv/timeline`}?analysis=${analysis ? 'true' : 'false'}`, { signal })
    if (!response.ok) {
      const text = await response.text()
      throw new Error(`${response.status}: ${text}`)
    }
    return response.json()
  },
  exportUrl: (projectId: string, fmt: string, range?: { start: number; end: number } | null, extraParams?: Record<string, string | number | boolean>) => {
    const params = new URLSearchParams()
    if (range) {
      params.set('start_ticks', String(Math.round(range.start)))
      params.set('end_ticks', String(Math.round(range.end)))
    }
    for (const [key, value] of Object.entries(extraParams || {})) params.set(key, String(value))
    const query = params.toString()
    return `${apiPath`/api/projects/${projectId}/export/${fmt}`}${query ? `?${query}` : ''}`
  },
  createVideoComposerSession: (projectId: string, title = '') => request<any>(apiPath`/api/projects/${projectId}/video-composer/sessions`, json({ method: 'POST', body: JSON.stringify({ title }) })),
  generateVideoComposerMusic: (projectId: string, sessionId: string, prompt: string, useLoop: boolean, backend: 'auto' | 'acestep' | 'flash' = 'auto') => request<any>(apiPath`/api/projects/${projectId}/video-composer/sessions/${sessionId}/generate-music`, json({ method: 'POST', body: JSON.stringify({ prompt, use_loop: useLoop, backend }) })),
  exportVideoUrl: (projectId: string, settings: Record<string, string | number | boolean | undefined>) => {
    const params = new URLSearchParams()
    for (const [key, value] of Object.entries(settings)) {
      if (value !== undefined && value !== '') params.set(key, String(value))
    }
    return `${apiPath`/api/projects/${projectId}/export/video`}?${params.toString()}`
  },
}

export async function uploadFile(file: File): Promise<{ path: string; name: string }> {
  const body = new FormData()
  body.append('file', file)
  const response = await authedFetch('/api/upload', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function uploadVoice(file: File): Promise<VoiceProfile> {
  const body = new FormData()
  body.append('file', file)
  const response = await authedFetch('/api/voices', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function importAudio(file: File): Promise<Project> {
  const body = new FormData()
  body.append('file', file)
  const response = await authedFetch('/api/import/audio', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function importMidi(file: File, generalMidi = false): Promise<Project> {
  const body = new FormData()
  body.append('file', file)
  if (generalMidi) body.append('general_midi', 'true')
  const response = await authedFetch('/api/import/midi', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function importMusicXML(file: File, mode: 'auto' | 'vocal' | 'midi' = 'auto'): Promise<Project> {
  const body = new FormData()
  body.append('file', file)
  body.append('mode', mode)
  const response = await authedFetch('/api/import/musicxml', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function importUfdata(file: File): Promise<Project> {
  const body = new FormData()
  body.append('file', file)
  const response = await authedFetch('/api/import/ufdata', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function importUstx(file: File): Promise<Project> {
  const body = new FormData()
  body.append('file', file)
  const response = await authedFetch('/api/import/ustx', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export async function importSvp(file: File): Promise<Project> {
  const body = new FormData()
  body.append('file', file)
  const response = await authedFetch('/api/import/svp', { method: 'POST', body })
  if (!response.ok) throw new Error(await response.text())
  return response.json()
}

export function voiceAudioUrl(voiceId?: string | null): string | null {
  return voiceId ? String(apiPath`/api/voices/${encodeURIComponent(voiceId)}/audio`) : null
}

export function renderFileUrl(path?: string | null): string | null {
  if (!path) return null
  const normalized = path.replace(/\\/g, '/')
  for (const marker of ['/renders/', '/uploads/']) {
    const index = normalized.lastIndexOf(marker)
    if (index >= 0) {
      const name = normalized.slice(index + marker.length)
      if (!name) return null
      if (marker === '/uploads/' && name.toLowerCase().endsWith('.ape')) return apiPath`/api/uploads/${encodeURIComponent(name)}/decoded-audio`
      const encodedName = name.split('/').map(segment => RAW_ENCODE_URI_COMPONENT(segment)).join('/')
      return marker + encodedName
    }
  }
  return null
}

export async function importAudioClip(projectId: string, file: File, startTicks: number, trackId?: string): Promise<{ project: Project; track: Track; clip: AudioClip }> {
  const body = new FormData()
  body.append('file', file)
  body.append('start_ticks', String(Math.max(0, Math.round(startTicks))))
  if (trackId) body.append('track_id', trackId)
  return request<{ project: Project; track: Track; clip: AudioClip }>(apiPath`/api/projects/${projectId}/clips/import`, { method: 'POST', body })
}
