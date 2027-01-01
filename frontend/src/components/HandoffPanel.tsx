import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, Download, FolderOpen, RefreshCw } from 'lucide-react'
import { api, authedFetch, importAudioClip } from '../api'
import { subscribeServerConnection, subscribeServerEvent, subscribeServerReconnect } from '../eventStream'
import { useI18n } from '../i18n'
import type { HandoffArtifact, HandoffSettings, HandoffStatus, Project } from '../types'
import { desktopSessionToken, isDesktopWebView, openDesktopFolderDialog, revealDesktopPath } from '../desktopBridge'
import { DawCheckbox, DawDisclosure, DawSelect } from './daw'
import { copyTextToClipboard } from '../clipboard'

interface Props {
  project: Project
  playheadTicks: number
  onFlushSave?: () => Promise<boolean>
}

interface ClipOption {
  key: string
  label: string
  trackId: string
  kind: 'audio' | 'midi' | 'vocal' | 'video'
  clipId: string
}

function errorText(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error)
  const jsonStart = raw.indexOf('{')
  if (jsonStart >= 0) {
    try {
      const parsed = JSON.parse(raw.slice(jsonStart))
      if (typeof parsed?.detail === 'string' && parsed.detail) return parsed.detail
    } catch {
      const detail = raw.match(/"detail"\s*:\s*"((?:\\.|[^"\\])*)"/)?.[1]
      if (detail) {
        try { return JSON.parse(`"${detail}"`) } catch { return detail.replace(/\\"/g, '"') }
      }
    }
  }
  return raw.replace(/^\d+:\s*/, '')
}

function fileStem(path: string): string {
  const normalized = String(path || '').replace(/\\/g, '/')
  return normalized.split('/').pop() || normalized
}


function artifactPrimaryFile(artifact: HandoffArtifact): string {
  const preferred = artifact.files.find(file => file.role === 'master_wav')
    || artifact.files.find(file => file.path === artifact.primary_path)
    || artifact.files.find(file => file.role !== 'metadata' && file.role !== 'manifest')
  return preferred?.path || artifact.primary_path
}

function audioMimeForName(name: string): string {
  const suffix = name.split('.').pop()?.toLowerCase() || ''
  if (suffix === 'wav') return 'audio/wav'
  if (suffix === 'mp3') return 'audio/mpeg'
  if (suffix === 'flac') return 'audio/flac'
  if (suffix === 'ogg') return 'audio/ogg'
  if (suffix === 'm4a' || suffix === 'aac') return 'audio/aac'
  return 'application/octet-stream'
}

function HandoffPanel(props: Props) {
  const { t } = useI18n()
  const [status, setStatus] = useState<HandoffStatus | null>(null)
  const [optimisticSettings, setOptimisticSettings] = useState<Partial<HandoffSettings> | null>(null)
  // null = follow handoffEnabled (enabled panels open on mount/remount); boolean = explicit user toggle.
  const [expanded, setExpanded] = useState<boolean | null>(null)
  const [directoryDraft, setDirectoryDraft] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [artifact, setArtifact] = useState<HandoffArtifact | null>(null)
  const activeProjectIdRef = useRef(props.project.id)
  activeProjectIdRef.current = props.project.id
  const actionSeqRef = useRef(0)
  const settingsSeqRef = useRef(0)
  const statusSeqRef = useRef(0)
  const suppressDirectoryBlurRef = useRef(false)
  const mountedRef = useRef(true)
  useEffect(() => () => { mountedRef.current = false }, [])
  useEffect(() => {
    setExpanded(null)
    actionSeqRef.current += 1
    settingsSeqRef.current += 1
    setBusy('')
    setError('')
    setNotice('')
    setArtifact(null)
  }, [props.project.id])
  const [vocalTrackId, setVocalTrackId] = useState('')
  const [clipChoice, setClipChoice] = useState('')
  const [sseDisconnected, setSseDisconnected] = useState(false)

  const refresh = useCallback(async () => {
    if (settingsPendingRef.current > 0) return
    const targetProjectId = activeProjectIdRef.current
    const statusSeq = ++statusSeqRef.current
    try {
      const next = await api.handoffStatus()
      if (mountedRef.current && statusSeqRef.current === statusSeq) {
        if (settingsPendingRef.current > 0) return
        statusDirectoryRef.current = next.settings.directory || ''
        setStatus(next)
      }
    } catch (err) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && statusSeqRef.current === statusSeq) setError(errorText(err))
    }
  }, [])

  useEffect(() => {
    const listener = () => { void refresh() }
    void refresh()
    const unsubEvent = subscribeServerEvent('handoff', listener)
    const unsubReconnect = subscribeServerReconnect(listener)
    const unsubConnection = subscribeServerConnection(connected => {
      if (mountedRef.current) setSseDisconnected(!connected)
    })
    return () => {
      unsubEvent()
      unsubReconnect()
      unsubConnection()
    }
  }, [refresh])

  useEffect(() => {
    setDirectoryDraft(status?.settings.directory || '')
  }, [status?.settings.directory])

  const directoryDraftRef = useRef(directoryDraft)
  directoryDraftRef.current = directoryDraft
  const statusDirectoryRef = useRef('')
  statusDirectoryRef.current = status?.settings.directory || ''
  const settingsQueueRef = useRef<Promise<void>>(Promise.resolve())
  const settingsPendingRef = useRef(0)

  const vocalTracks = useMemo(() => props.project.tracks.filter(track => track.type === 'vocal'), [props.project.tracks])
  useEffect(() => {
    if (!vocalTracks.some(track => track.id === vocalTrackId)) setVocalTrackId(vocalTracks[0]?.id || '')
  }, [vocalTracks, vocalTrackId])

  const clipOptions = useMemo<ClipOption[]>(() => {
    const rows: ClipOption[] = []
    for (const track of props.project.tracks) {
      for (const clip of track.clips || []) {
        rows.push({ key: `audio|${track.id}|${clip.id}`, label: `${t('Audio')} / ${track.name} / ${clip.label || clip.id}`, trackId: track.id, kind: 'audio', clipId: clip.id })
      }
      for (const clip of track.midi_clips || []) {
        rows.push({ key: `midi|${track.id}|${clip.id}`, label: `MIDI / ${track.name} / ${clip.name || clip.id}`, trackId: track.id, kind: 'midi', clipId: clip.id })
      }
      for (const clip of track.vocal_clips || []) {
        rows.push({ key: `vocal|${track.id}|${clip.id}`, label: `${t('Vocal')} / ${track.name} / ${clip.name || clip.id}`, trackId: track.id, kind: 'vocal', clipId: clip.id })
      }
    }
    const videoClip = props.project.video_track?.clip
    if (videoClip) rows.push({ key: `video||${videoClip.id}`, label: `${t('Video')} / ${videoClip.label || fileStem(videoClip.path)}`, trackId: '', kind: 'video', clipId: videoClip.id })
    return rows
  }, [props.project, t])

  useEffect(() => {
    if (!clipOptions.some(option => option.key === clipChoice)) setClipChoice(clipOptions[0]?.key || '')
  }, [clipOptions, clipChoice])

  function patchWithPendingDirectory(basePatch: Partial<HandoffSettings>): Partial<HandoffSettings> {
    const trimmed = directoryDraftRef.current.trim()
    if (trimmed && trimmed !== statusDirectoryRef.current && basePatch.directory === undefined) {
      return { ...basePatch, directory: trimmed }
    }
    return basePatch
  }

  function updateSettings(patch: Partial<HandoffSettings>, successMessage = '', options?: { lockControls?: boolean }) {
    const lockControls = options?.lockControls ?? true
    const targetProjectId = props.project.id
    const seq = ++settingsSeqRef.current
    settingsPendingRef.current += 1
    setBusy(current => (!current || current === 'settings' || current === 'directory' ? (lockControls ? 'settings' : 'directory') : current))
    setError('')
    setNotice('')
    setOptimisticSettings(current => ({ ...(current || {}), ...patch }))
    const queued = settingsQueueRef.current
      .catch(() => {})
      .then(async () => {
        try {
          statusSeqRef.current += 1
          const result = await api.updateHandoffSettings(patch)
          if (mountedRef.current) {
            statusSeqRef.current += 1
            statusDirectoryRef.current = result.status.settings.directory || ''
            setStatus(result.status)
          }
          if (successMessage && activeProjectIdRef.current === targetProjectId && settingsSeqRef.current === seq) {
            setNotice(successMessage)
          }
        } catch (err) {
          if (activeProjectIdRef.current === targetProjectId && settingsSeqRef.current === seq) {
            setError(errorText(err))
          }
        } finally {
          settingsPendingRef.current = Math.max(0, settingsPendingRef.current - 1)
          if (settingsPendingRef.current === 0) {
            setOptimisticSettings(null)
            if (activeProjectIdRef.current === targetProjectId) {
              setBusy(current => (current === 'settings' || current === 'directory' ? '' : current))
            }
          }
        }
      })
    settingsQueueRef.current = queued
    return queued
  }

  async function applyDirectory(directory = directoryDraftRef.current, options?: { lockControls?: boolean }) {
    await updateSettings({ directory: directory.trim() }, t('Handoff folder saved'), options)
  }

  async function browseForDirectory() {
    const targetProjectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusy('browse')
    setError('')
    try {
      const result = await openDesktopFolderDialog({ directory: directoryDraft || undefined })
      if (activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      const path = result?.path || result?.paths?.[0] || ''
      if (path) {
        setDirectoryDraft(path)
        await updateSettings({ directory: path }, t('Handoff folder saved'))
      } else if (result && result.ok === false && result.error) {
        setError(result.error)
      }
    } catch (err) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) {
        setError(errorText(err))
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) {
        setBusy(settingsPendingRef.current > 0 ? 'settings' : '')
      }
    }
  }

  async function toggleEnabled(enabled: boolean) {
    await updateSettings(patchWithPendingDirectory({ enabled }), enabled ? t('DAW handoff enabled') : t('DAW handoff disabled'))
  }

  async function revealPathTruthfully(path: string) {
    setError('')
    try {
      const result = await revealDesktopPath(path)
      if (!result?.ok) throw new Error(result?.error || t('native Reveal is unavailable in this browser/host'))
    } catch (err) {
      setError(`${t('Reveal in folder failed; copy the visible real path instead.')}: ${errorText(err)}`)
    }
  }

  async function copyArtifactPath() {
    if (!artifact) return
    setError('')
    setNotice('')
    try {
      const ok = await copyTextToClipboard(artifact.primary_path)
      if (!ok) {
        setError(t('Clipboard copy failed; select and copy the visible path manually.'))
        return
      }
      setNotice(t('Real handoff path copied to the clipboard.'))
    } catch (err) {
      setError(`${t('Clipboard copy failed; select and copy the visible path manually.')}: ${errorText(err)}`)
    }
  }

  function beginArtifactDrag(event: React.DragEvent<HTMLAnchorElement>) {
    if (!artifact) return
    const filePath = artifactPrimaryFile(artifact)
    const fileName = fileStem(filePath)
    const downloadUrl = new URL(api.handoffFileUrl(filePath), window.location.href).toString()
    // HTML5 DownloadURL is the standards-based Chromium drag-out hook. Some
    // WebView2/host shells ignore it; copy/Reveal remain visible truthful fallbacks.
    event.dataTransfer.setData('DownloadURL', `${audioMimeForName(fileName)}:${fileName}:${downloadUrl}`)
    event.dataTransfer.setData('text/plain', artifact.primary_path)
    event.dataTransfer.setData('text/uri-list', downloadUrl)
    event.dataTransfer.effectAllowed = 'copy'
  }

  async function importIncomingAudio(item: HandoffStatus['recent_hotfolder'][number]) {
    const targetProjectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusy(`import:${item.path}`)
    setError('')
    setNotice('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) {
        throw new Error(t('Please save the project before importing.'))
      }
      if (activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      if (isDesktopWebView()) {
        // Desktop uses the existing validated local-file import atom rather than
        // round-tripping bytes through a browser File object.
        await api.importDesktopAudioClip({ project_id: targetProjectId, path: item.path, start_ticks: props.playheadTicks }, desktopSessionToken())
      } else {
        const response = await authedFetch(api.handoffFileUrl(item.path))
        if (!response.ok) throw new Error(`${response.status}: ${await response.text()}`)
        const maxWebImportBytes = 256 * 1024 * 1024
        const contentLength = Number(response.headers.get('content-length') || 0)
        if (Number.isFinite(contentLength) && contentLength > maxWebImportBytes) {
          throw new Error(t('Incoming audio file exceeds the browser import size limit (256 MB); use desktop mode to import directly from disk.'))
        }
        const blob = await response.blob()
        if (blob.size > maxWebImportBytes) {
          throw new Error(t('Incoming audio file exceeds the browser import size limit (256 MB); use desktop mode to import directly from disk.'))
        }
        if (activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
        const file = new File([blob], item.file_name, { type: audioMimeForName(item.file_name) })
        await importAudioClip(targetProjectId, file, props.playheadTicks)
      }
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) {
        setNotice(t('Imported {name} at the playhead; hotfolder watching itself remains manual and non-mutating.', { name: item.file_name }))
      }
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setError(errorText(err))
    } finally {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setBusy('')
    }
  }

  async function scanNow() {
    const targetProjectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusy('scan')
    setError('')
    setNotice('')
    try {
      const scanStatusSeq = ++statusSeqRef.current
      const result = await api.scanHandoffHotfolder()
      if (mountedRef.current && actionSeqRef.current === seq && settingsPendingRef.current === 0 && statusSeqRef.current === scanStatusSeq) {
        statusSeqRef.current += 1
        statusDirectoryRef.current = result.status.settings.directory || ''
        setStatus(result.status)
      }
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) {
        setNotice(result.detected.length ? t('Detected {count} stable external audio file(s); import remains manual.', { count: result.detected.length }) : t('Hotfolder scan completed; no new stable external audio.'))
      }
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setError(errorText(err))
    } finally {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) {
        setBusy(settingsPendingRef.current > 0 ? 'settings' : '')
      }
    }
  }

  async function runArtifact(kind: 'package' | 'stems' | 'vocal' | 'clip') {
    const targetProjectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusy(kind)
    setError('')
    setNotice('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) {
        throw new Error(t('Please save the project before creating handoff artifacts.'))
      }
      if (activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      let next: HandoffArtifact
      if (kind === 'package') next = await api.createHandoffPackage(targetProjectId)
      else if (kind === 'stems') next = await api.createHandoffStems(targetProjectId)
      else if (kind === 'vocal') next = await api.prepareHandoffRenderedVocal(targetProjectId, vocalTrackId)
      else {
        const option = clipOptions.find(item => item.key === clipChoice)
        if (!option) throw new Error(t('Choose a clip first'))
        next = await api.prepareHandoffClip(targetProjectId, option.trackId, option.kind, option.clipId)
      }
      if (activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      setArtifact(next)
      setNotice(t('Handoff artifact written atomically: {name}', { name: fileStem(next.primary_path) }))
      await refresh()
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setError(errorText(err))
    } finally {
      if (activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setBusy('')
    }
  }

  const settings = status?.settings ? { ...status.settings, ...(optimisticSettings || {}) } : undefined
  const recentEvents = (status?.events || []).slice().reverse().slice(0, 4)
  const recentHotfolder = (status?.recent_hotfolder || []).slice().reverse().slice(0, 4)
  const handoffEnabled = Boolean(settings?.enabled)
  const panelOpen = expanded ?? handoffEnabled
  const handoffReady = Boolean(handoffEnabled && status?.directory_valid)
  const desktopNative = isDesktopWebView()
  const isWindowsHost = typeof navigator !== 'undefined' && /win/i.test(navigator.platform || navigator.userAgent || '')
  const directoryPlaceholder = isWindowsHost ? t('C:\\Users\\YourName\\DAW Handoff') : t('/path/to/DAW-handoff')
  const disabledActionReason = !handoffEnabled
    ? t('Enable handoff directory first')
    : !status?.directory_valid
      ? t('Set a valid local folder first')
      : undefined

  return (
    <section className={`side-section handoff-panel ${panelOpen ? 'is-expanded' : 'is-collapsed'}`} data-testid="handoff-panel">
      <div className="handoff-head-row">
        <button
          type="button"
          className="handoff-expand-btn"
          data-testid="handoff-expand-toggle"
          aria-expanded={panelOpen}
          onClick={() => setExpanded(!panelOpen)}
        >
          {panelOpen ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          <span className="panel-title">{t('DAW Handoff')}</span>
        </button>
        {panelOpen ? (
          <DawCheckbox
            className="handoff-toggle-row"
            testId="handoff-enabled-toggle"
            checked={handoffEnabled}
            disabled={Boolean(busy) && busy !== 'directory'}
            onChange={checked => void toggleEnabled(checked)}
            label={handoffEnabled ? t('Enabled') : t('Enable')}
          />
        ) : (
          <span className="handoff-collapsed-status">{t('Off')}</span>
        )}
      </div>
      {sseDisconnected && <div className="handoff-error" role="status">{t('Live server event stream disconnected; attempting to reconnect…')}</div>}
      {!panelOpen && (
        <div className="handoff-intro">{t('Share project packages, stems, or clips with an external DAW via a local folder.')}</div>
      )}

      {panelOpen && (
        <>
          <label className="handoff-directory-row">
            <span>{t('Folder')}</span>
            <input
              data-testid="handoff-directory-input"
              type="text"
              value={directoryDraft}
              placeholder={directoryPlaceholder}
              onChange={event => setDirectoryDraft(event.target.value)}
              onKeyDown={event => {
                if (event.nativeEvent.isComposing) return
                if (event.key === 'Enter') {
                  event.preventDefault()
                  suppressDirectoryBlurRef.current = true
                  if (directoryDraft.trim() !== (settings?.directory || '')) {
                    void applyDirectory(directoryDraft, { lockControls: false })
                  }
                  event.currentTarget.blur()
                } else if (event.key === 'Escape') {
                  event.preventDefault()
                  event.stopPropagation()
                  suppressDirectoryBlurRef.current = true
                  setDirectoryDraft(settings?.directory || '')
                  event.currentTarget.blur()
                }
              }}
              onBlur={() => {
                if (suppressDirectoryBlurRef.current) {
                  suppressDirectoryBlurRef.current = false
                  return
                }
                const trimmed = directoryDraft.trim()
                if (trimmed !== (settings?.directory || '')) {
                  void applyDirectory(trimmed, { lockControls: false })
                }
              }}
            />
          </label>
          <div className="handoff-button-row">
            <button type="button" data-testid="handoff-browse-button" disabled={!desktopNative || Boolean(busy)} title={desktopNative ? t('Choose the handoff folder with the native folder dialog') : t('Native folder browsing requires desktop mode; enter the folder path manually')} onClick={() => void browseForDirectory()}>{busy === 'browse' ? t('Choosing…') : t('Browse…')}</button>
            <button type="button" disabled={Boolean(busy) || (!directoryDraft.trim() && !(settings?.directory || ''))} onClick={() => void applyDirectory()}>{directoryDraft.trim() ? t('Use folder') : t('Clear folder')}</button>
            {settings?.directory && desktopNative && <button type="button" title={settings.directory} onClick={() => void revealPathTruthfully(settings.directory)}><FolderOpen size={12} aria-hidden="true" /> {t('Reveal')}</button>}
          </div>
          {status?.directory_error && <div className="handoff-error" role="alert">{status.directory_error}</div>}
          {settings?.settings_error && <div className="handoff-error" role="alert">{settings.settings_error}</div>}

          <div className="handoff-options-grid">
            <DawCheckbox testId="handoff-auto-render-toggle" checked={Boolean(settings?.auto_mirror_renders)} disabled={!settings || (Boolean(busy) && busy !== 'directory')} onChange={checked => void updateSettings(patchWithPendingDirectory({ auto_mirror_renders: checked }))} label={t('Sync completed vocal renders to folder')} />
            <DawCheckbox testId="handoff-auto-export-toggle" checked={Boolean(settings?.auto_mirror_exports)} disabled={!settings || (Boolean(busy) && busy !== 'directory')} onChange={checked => void updateSettings(patchWithPendingDirectory({ auto_mirror_exports: checked }))} label={t('Sync WAV and stem exports to folder')} />
            <DawCheckbox testId="handoff-watch-toggle" checked={Boolean(settings?.watch_enabled)} disabled={!handoffEnabled || (Boolean(busy) && busy !== 'directory')} onChange={checked => void updateSettings(patchWithPendingDirectory({ watch_enabled: checked }))} label={t('Notify when external audio arrives')} />
          </div>

          <div className="handoff-actions">
            <button type="button" data-testid="handoff-package-button" disabled={!handoffReady || Boolean(busy)} title={disabledActionReason} onClick={() => void runArtifact('package')}>{busy === 'package' ? t('Writing…') : t('Handoff project package')}</button>
            <button type="button" data-testid="handoff-stems-button" disabled={!handoffReady || Boolean(busy)} title={disabledActionReason} onClick={() => void runArtifact('stems')}>{busy === 'stems' ? t('Writing…') : t('Handoff stems ZIP')}</button>
          </div>

          <div className="handoff-target-row">
            <DawSelect
              compact
              testId="handoff-vocal-track-select"
              ariaLabel={t('Rendered vocal track')}
              value={vocalTrackId}
              onChange={setVocalTrackId}
              options={vocalTracks.length === 0 ? [{ value: '', label: t('No vocal track') }] : vocalTracks.map(track => ({ value: track.id, label: track.name }))}
            />
            <button type="button" data-testid="handoff-rendered-vocal-button" disabled={!handoffReady || !vocalTrackId || Boolean(busy)} title={disabledActionReason || (!vocalTrackId ? t('No vocal track available') : undefined)} onClick={() => void runArtifact('vocal')}>{busy === 'vocal' ? t('Copying…') : t('Handoff rendered vocal')}</button>
          </div>

          <div className="handoff-target-row">
            <DawSelect
              compact
              testId="handoff-clip-select"
              ariaLabel={t('Clip for DAW handoff')}
              value={clipChoice}
              onChange={setClipChoice}
              options={clipOptions.length === 0 ? [{ value: '', label: t('No clips in project') }] : clipOptions.map(option => ({ value: option.key, label: option.label }))}
            />
            <button type="button" data-testid="handoff-clip-button" disabled={!handoffReady || !clipChoice || Boolean(busy)} title={disabledActionReason || (!clipChoice ? t('No clips in project') : undefined)} onClick={() => void runArtifact('clip')}>{busy === 'clip' ? t('Writing…') : t('Handoff selected clip')}</button>
          </div>

          <div className="handoff-button-row">
            <button type="button" data-testid="handoff-scan-button" disabled={!handoffReady || (Boolean(busy) && busy !== 'settings' && busy !== 'directory')} title={disabledActionReason} onClick={() => void scanNow()}><RefreshCw size={12} aria-hidden="true" /> {busy === 'scan' ? t('Scanning…') : t('Scan folder now')}</button>
          </div>

          {(handoffReady || settings?.watch_enabled || (status?.recent_hotfolder?.length || 0) > 0) && (
            <div className="handoff-status" data-testid="handoff-status" aria-live="polite">
              <span className={handoffReady ? 'ok' : 'warn'}>{handoffReady ? t('Ready') : t('Folder needed')}</span>
              {settings?.watch_enabled && <span>{status?.watcher_running ? t('Monitoring active') : t('Monitoring paused')}</span>}
              {status && status.recent_hotfolder.length > 0 && <span>{t('{count} incoming audio file(s)', { count: status.recent_hotfolder.length })}</span>}
            </div>
          )}
          {notice && <div className="handoff-notice">{notice}</div>}
          {error && <div className="handoff-error" role="alert">{error}</div>}

          {artifact && (
            <div className="handoff-artifact" data-testid="handoff-artifact-result">
              <strong>{fileStem(artifact.primary_path)}</strong>
              <code className="handoff-real-path" data-testid="handoff-real-path">{artifact.primary_path}</code>
              <span>{artifact.files.length} {t('file(s)')}</span>
              <button type="button" data-testid="handoff-copy-path-button" onClick={() => void copyArtifactPath()}>{t('Copy path')}</button>
              <a
                data-testid="handoff-drag-out"
                href={api.handoffFileUrl(artifactPrimaryFile(artifact))}
                download={fileStem(artifactPrimaryFile(artifact))}
                draggable
                onDragStart={beginArtifactDrag}
                title={t('Drag into your DAW or click to save')}
              ><Download size={12} aria-hidden="true" /> {t('Download / drag out')}</a>
              {desktopNative && <button type="button" onClick={() => void revealPathTruthfully(artifact.primary_path)}><FolderOpen size={12} aria-hidden="true" /> {t('Reveal')}</button>}
            </div>
          )}

          {recentHotfolder.length > 0 && (
            <div className="handoff-recent" data-testid="handoff-hotfolder-list">
              <div className="panel-subtitle">{t('Detected external audio')}</div>
              {recentHotfolder.map(item => (
                <div key={`${item.path}:${item.detected_at || item.size}`} className="handoff-recent-row">
                  <span title={item.path}>{item.file_name}</span>
                  <button type="button" data-testid="handoff-import-incoming-button" disabled={Boolean(busy)} onClick={() => void importIncomingAudio(item)}>{busy === `import:${item.path}` ? t('Importing…') : t('Import at playhead')}</button>
                </div>
              ))}
            </div>
          )}
          {recentEvents.length > 0 && (
            <div className="handoff-recent handoff-event-log">
              <div className="panel-subtitle">{t('Recent handoff activity')}</div>
              {recentEvents.map((event, index) => <div key={`${event.time}:${index}`} className="handoff-recent-row"><span>{t(event.type)}</span><em>{String(event.payload?.file_name || event.payload?.operation || '')}</em></div>)}
            </div>
          )}
        </>
      )}
    </section>
  )
}

export default memo(HandoffPanel)
