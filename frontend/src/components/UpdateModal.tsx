import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { useI18n } from '../i18n'
import type { SystemUpdateCheckState } from '../types'
import { ReleaseNotesMarkdown } from './ReleaseNotesMarkdown'

interface Props {
  open: boolean
  updateState: SystemUpdateCheckState
  hasUnsavedChanges: boolean
  projectTitle: string
  hasBusyTasks: boolean
  busyTaskLabel?: string
  launchError: string
  actionError?: string
  onClose(): void
  onIgnoreVersion(version: string): void
  onStartDownload(): void
  onPauseDownload(): void
  onCancelDownload(): void
  onSaveBeforeInstall(): Promise<boolean>
  onInstallNow(options: { forceInterrupt?: boolean; forceDiscardSubwindows?: boolean }): Promise<boolean>
  onRevealCacheDir(): void
}

function formatBytesMb(bytes: number | null | undefined): string {
  if (!bytes || !Number.isFinite(bytes) || bytes <= 0) return ''
  const mb = bytes / (1024 * 1024)
  if (mb >= 100) return `${mb.toFixed(0)} MB`
  if (mb >= 10) return `${mb.toFixed(1)} MB`
  return `${mb.toFixed(2)} MB`
}

function formatSpeed(bps: number | null | undefined): string {
  if (!bps || !Number.isFinite(bps) || bps <= 0) return ''
  const mbps = bps / (1024 * 1024)
  if (mbps >= 1) return `${mbps.toFixed(1)} MB/s`
  return `${Math.max(1, Math.round(bps / 1024))} KB/s`
}

function formatDateOnly(iso: string | null | undefined): string {
  const raw = String(iso || '').trim()
  if (!raw) return ''
  const match = /^(\d{4}-\d{2}-\d{2})/.exec(raw)
  return match ? match[1] : raw.slice(0, 10)
}

export default function UpdateModal(props: Props) {
  const { t, locale } = useI18n()
  const [guardView, setGuardView] = useState<'none' | 'unsaved' | 'busy'>('none')
  const [installing, setInstalling] = useState(false)
  const [pendingControl, setPendingControl] = useState<'pause' | 'cancel' | null>(null)
  const discardUnsavedRef = useRef(false)
  const dlStatusRaw = props.updateState.download?.status || 'idle'

  useEffect(() => {
    if (!props.open) {
      setGuardView('none')
      setInstalling(false)
      setPendingControl(null)
      discardUnsavedRef.current = false
    }
  }, [props.open])

  useEffect(() => {
    setPendingControl(null)
  }, [dlStatusRaw])

  useEffect(() => {
    if ((props.launchError || props.actionError) && guardView !== 'none') {
      setGuardView('none')
    }
  }, [props.launchError, props.actionError, guardView])

  useEffect(() => {
    if (!props.open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !installing) {
        event.preventDefault()
        if (guardView !== 'none') {
          setGuardView('none')
        } else {
          props.onClose()
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [props.open, installing, guardView, props.onClose])

  if (!props.open) return null

  const { updateState } = props
  const dl = updateState.download
  const dlStatus = dl?.status || 'idle'
  const currentVer = `v${String(updateState.current_version || '').replace(/^v/i, '')}`
  const latestRaw = String(updateState.latest_version || updateState.tag_name || dl?.version || '').replace(/^v/i, '')
  const latestVer = latestRaw ? `v${latestRaw}` : ''
  const sizeLabel = formatBytesMb(dl?.total_bytes || updateState.asset_size)
  const dateLabel = formatDateOnly(updateState.published_at)
  const safeHtmlUrl = updateState.html_url && /^https:\/\//i.test(updateState.html_url.trim())
    ? updateState.html_url.trim()
    : null
  const canAutoInstall = Boolean(updateState.can_auto_install && updateState.asset_url && updateState.asset_sha256)

  const pct = dl && dl.total_bytes > 0
    ? Math.min(100, Math.round((dl.downloaded_bytes / dl.total_bytes) * 100))
    : 0

  const handleRequestInstall = async () => {
    if (installing) return
    discardUnsavedRef.current = false
    if (props.hasUnsavedChanges) {
      setGuardView('unsaved')
      return
    }
    if (props.hasBusyTasks) {
      setGuardView('busy')
      return
    }
    setInstalling(true)
    try {
      await props.onInstallNow({ forceDiscardSubwindows: false })
    } finally {
      setInstalling(false)
    }
  }

  const handleGuardProceed = async (options: { saveFirst?: boolean; forceInterrupt?: boolean }) => {
    if (installing) return
    if (guardView === 'unsaved') {
      if (options.saveFirst) {
        setInstalling(true)
        let saved = false
        try {
          saved = await props.onSaveBeforeInstall()
        } finally {
          setInstalling(false)
        }
        if (!saved) {
          setGuardView('none')
          return
        }
        discardUnsavedRef.current = false
        if (props.hasBusyTasks) {
          setGuardView('busy')
          return
        }
      } else {
        discardUnsavedRef.current = true
        if (props.hasBusyTasks) {
          setGuardView('busy')
          return
        }
      }
    }
    setInstalling(true)
    try {
      const ok = await props.onInstallNow({
        forceInterrupt: Boolean(options.forceInterrupt),
        forceDiscardSubwindows: discardUnsavedRef.current,
      })
      if (!ok) setGuardView('none')
    } finally {
      setInstalling(false)
    }
  }

  const handlePauseClick = () => {
    if (pendingControl) return
    setPendingControl('pause')
    props.onPauseDownload()
  }

  const handleCancelClick = () => {
    if (pendingControl) return
    setPendingControl('cancel')
    props.onCancelDownload()
  }

  const formatEta = (sec: number | null | undefined): string => {
    if (sec == null || !Number.isFinite(sec) || sec <= 0) return ''
    if (sec < 60) return t('{seconds}s left', { seconds: Math.round(sec) })
    const mins = Math.ceil(sec / 60)
    return t('{minutes}m left', { minutes: mins })
  }

  // Unsaved project guard view (in-place, no nested modal)
  if (guardView === 'unsaved') {
    return (
      <div className="upd-modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget && !installing) setGuardView('none') }}>
        <div className="upd-modal-shell upd-modal-compact" role="dialog" aria-modal="true" aria-labelledby="upd-guard-title">
          <div className="upd-modal-guard-body">
            <h3 id="upd-guard-title" className="upd-modal-title">{t('Save changes before updating?')}</h3>
            <p className="upd-modal-guard-text">
              {t('"{name}" has unsaved changes.', { name: props.projectTitle || t('Current project') })}
            </p>
          </div>
          <div className="upd-modal-footer">
            <button type="button" className="upd-btn-ghost" disabled={installing} onClick={() => void handleGuardProceed({ saveFirst: false, forceInterrupt: true })}>
              {t('Update without saving')}
            </button>
            <div className="upd-btn-group">
              <button type="button" className="upd-btn-secondary" disabled={installing} onClick={() => setGuardView('none')}>
                {t('Cancel')}
              </button>
              <button type="button" className="upd-btn-primary" disabled={installing} onClick={() => void handleGuardProceed({ saveFirst: true, forceInterrupt: true })}>
                {t('Save and update')}
              </button>
            </div>
          </div>
        </div>
      </div>
    )
  }

  // Busy task guard view (in-place, no nested modal)
  if (guardView === 'busy') {
    return (
      <div className="upd-modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget && !installing) setGuardView('none') }}>
        <div className="upd-modal-shell upd-modal-compact" role="dialog" aria-modal="true" aria-labelledby="upd-busy-title">
          <div className="upd-modal-guard-body">
            <h3 id="upd-busy-title" className="upd-modal-title">{props.busyTaskLabel || t('Background task in progress')}</h3>
            <p className="upd-modal-guard-text">{t('Updating now will interrupt the active task.')}</p>
          </div>
          <div className="upd-modal-footer upd-modal-footer-end">
            <button type="button" className="upd-btn-secondary" disabled={installing} onClick={() => setGuardView('none')}>
              {t('Cancel')}
            </button>
            <button type="button" className="upd-btn-danger" disabled={installing} onClick={() => void handleGuardProceed({ forceInterrupt: true })}>
              {t('Interrupt and update')}
            </button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div
      className="upd-modal-backdrop"
      data-testid="update-modal-backdrop"
      onMouseDown={e => {
        if (e.target === e.currentTarget && !installing) props.onClose()
      }}
    >
      <div className="upd-modal-shell" role="dialog" aria-modal="true" aria-labelledby="upd-modal-title" data-testid="update-modal">
        <div className="upd-modal-header">
          <div className="upd-modal-title-group">
            <h2 id="upd-modal-title" className="upd-modal-title">{t('Update available')}</h2>
            <div className="upd-modal-meta">
              <span className="upd-modal-ver-pair">{currentVer} → {latestVer}</span>
              {sizeLabel && <span>{sizeLabel}</span>}
              {dateLabel && <span>{dateLabel}</span>}
            </div>
          </div>
          <button
            type="button"
            className="upd-modal-close"
            aria-label={t('Close')}
            disabled={installing}
            onClick={props.onClose}
          >
            <X size={15} aria-hidden="true" />
          </button>
        </div>

        <div className="upd-modal-notes-wrap">
          <div className="upd-modal-notes-scroll">
            {updateState.release_notes ? (
              <ReleaseNotesMarkdown content={updateState.release_notes} locale={locale} />
            ) : (
              <p className="upd-md-p">{t('A new version of BDF Studio is ready.')}</p>
            )}
            {safeHtmlUrl && (
              <div className="upd-modal-ext-row">
                <a className="upd-md-link" href={safeHtmlUrl} target="_blank" rel="noopener noreferrer">
                  {t('View release notes on GitHub')}
                </a>
              </div>
            )}
          </div>
        </div>

        <div className="upd-modal-footer-area">
          {props.actionError && !props.launchError && (
            <p className="upd-dl-err-note upd-status-err" role="alert">{props.actionError}</p>
          )}
          {props.launchError ? (
            <div className="upd-dl-stack">
              <div className="upd-dl-meta-row">
                <span className="upd-status-err">{t('Failed to start installer')}</span>
              </div>
              <p className="upd-dl-err-note">{props.launchError}</p>
              <div className="upd-modal-footer">
                <button type="button" className="upd-btn-ghost" onClick={props.onRevealCacheDir}>
                  {t('Open installer folder')}
                </button>
                <div className="upd-btn-group">
                  <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                    {t('Close')}
                  </button>
                </div>
              </div>
            </div>
          ) : dlStatus === 'probing' ? (
            <div className="upd-dl-stack">
              <div className="upd-dl-meta-row">
                <span>{t('Selecting fastest download source')}</span>
              </div>
              <div className="upd-prog-track">
                <div className="upd-prog-fill is-indeterminate" />
              </div>
              <div className="upd-modal-footer">
                <button type="button" className="upd-btn-ghost" disabled={pendingControl !== null} onClick={handleCancelClick}>
                  {t('Cancel')}
                </button>
                <div className="upd-btn-group">
                  <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                    {t('Download in background')}
                  </button>
                </div>
              </div>
            </div>
          ) : dlStatus === 'downloading' || dlStatus === 'paused' ? (
            <div className="upd-dl-stack">
              <div className="upd-dl-meta-row">
                <span className="upd-mono">
                  {formatBytesMb(dl?.downloaded_bytes || 0) || '0 MB'} / {formatBytesMb(dl?.total_bytes || updateState.asset_size) || '0 MB'}
                </span>
                <span className="upd-dl-right-meta">
                  {dlStatus === 'paused' ? (
                    t('Paused')
                  ) : (
                    <>
                      {formatSpeed(dl?.speed_bps) && <span>{formatSpeed(dl?.speed_bps)}</span>}
                      {formatEta(dl?.eta_seconds) && <span>{formatEta(dl?.eta_seconds)}</span>}
                    </>
                  )}
                </span>
              </div>
              <div className="upd-prog-track">
                <div
                  className={`upd-prog-fill ${dlStatus === 'paused' ? 'is-paused' : ''}`}
                  style={{ width: `${pct}%` }}
                />
              </div>
              <div className="upd-modal-footer">
                <button type="button" className="upd-btn-ghost" disabled={pendingControl !== null} onClick={handleCancelClick}>
                  {t('Cancel')}
                </button>
                <div className="upd-btn-group">
                  <button
                    type="button"
                    className="upd-btn-secondary"
                    disabled={dlStatus !== 'paused' && pendingControl !== null}
                    onClick={dlStatus === 'paused' ? props.onStartDownload : handlePauseClick}
                  >
                    {dlStatus === 'paused' ? t('Resume') : t('Pause')}
                  </button>
                  <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                    {t('Download in background')}
                  </button>
                </div>
              </div>
            </div>
          ) : dlStatus === 'verifying' ? (
            <div className="upd-dl-stack">
              <div className="upd-dl-meta-row">
                <span>{t('Verifying installer integrity')}</span>
                <span className="upd-mono upd-muted">SHA-256</span>
              </div>
              <div className="upd-prog-track">
                <div className="upd-prog-fill" style={{ width: '100%' }} />
              </div>
              <div className="upd-modal-footer upd-modal-footer-end">
                <button type="button" className="upd-btn-primary" disabled>
                  {t('Verifying')}
                </button>
              </div>
            </div>
          ) : dlStatus === 'ready' ? (
            <div className="upd-dl-stack">
              <div className="upd-dl-meta-row">
                <span className="upd-status-ok">{t('Installer verified and ready')}</span>
                {sizeLabel && <span className="upd-mono upd-muted">{sizeLabel}</span>}
              </div>
              <div className="upd-prog-track">
                <div className="upd-prog-fill is-done" style={{ width: '100%' }} />
              </div>
              <div className="upd-modal-footer">
                <button type="button" className="upd-btn-secondary" disabled={installing} onClick={props.onClose}>
                  {t('Restart later')}
                </button>
                <button type="button" className="upd-btn-primary" disabled={installing} onClick={() => void handleRequestInstall()}>
                  {installing ? t('Restarting…') : t('Restart and install')}
                </button>
              </div>
            </div>
          ) : dlStatus === 'error' ? (
            <div className="upd-dl-stack">
              {dl?.error_code === 'insufficient_disk_space' ? (
                <>
                  <div className="upd-dl-meta-row">
                    <span className="upd-status-warn">{t('Insufficient disk space')}</span>
                  </div>
                  <p className="upd-dl-err-note">
                    {t('Requires {required} free space, {available} available.', {
                      required: formatBytesMb(dl.required_bytes) || '512 MB',
                      available: formatBytesMb(dl.available_bytes) || '0 MB',
                    })}
                  </p>
                  <div className="upd-modal-footer upd-modal-footer-end">
                    <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                      {t('Close')}
                    </button>
                    <button type="button" className="upd-btn-primary" onClick={props.onStartDownload}>
                      {t('Retry')}
                    </button>
                  </div>
                </>
              ) : dl?.error_code === 'io_error' ? (
                <>
                  <div className="upd-dl-meta-row">
                    <span className="upd-status-err">{t('Failed to save installer file')}</span>
                  </div>
                  <p className="upd-dl-err-note">
                    {t('Unable to write the installer to disk. Check permissions or disk space and try again.')}
                  </p>
                  <div className="upd-modal-footer">
                    <button type="button" className="upd-btn-ghost" onClick={props.onRevealCacheDir}>
                      {t('Open installer folder')}
                    </button>
                    <div className="upd-btn-group">
                      <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                        {t('Close')}
                      </button>
                      <button type="button" className="upd-btn-primary" onClick={props.onStartDownload}>
                        {t('Retry')}
                      </button>
                    </div>
                  </div>
                </>
              ) : dl?.error_code === 'checksum_mismatch' ? (
                <>
                  <div className="upd-dl-meta-row">
                    <span className="upd-status-err">{t('Installer verification failed')}</span>
                    <span className="upd-mono upd-muted">SHA-256</span>
                  </div>
                  <div className="upd-prog-track">
                    <div className="upd-prog-fill is-error" style={{ width: '100%' }} />
                  </div>
                  <p className="upd-dl-err-note">{t('The downloaded file did not match the release checksum and was removed.')}</p>
                  <div className="upd-modal-footer">
                    {safeHtmlUrl ? (
                      <a className="upd-btn-ghost upd-btn-link" href={safeHtmlUrl} target="_blank" rel="noopener noreferrer">
                        {t('Download manually')}
                      </a>
                    ) : <span />}
                    <div className="upd-btn-group">
                      <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                        {t('Close')}
                      </button>
                      <button type="button" className="upd-btn-primary" onClick={props.onStartDownload}>
                        {t('Download again')}
                      </button>
                    </div>
                  </div>
                </>
              ) : (
                <>
                  <div className="upd-dl-meta-row">
                    <span className="upd-mono">
                      {formatBytesMb(dl?.downloaded_bytes || 0) || '0 MB'} / {formatBytesMb(dl?.total_bytes || updateState.asset_size) || '0 MB'}
                    </span>
                    <span className="upd-status-warn">{t('Download interrupted')}</span>
                  </div>
                  <div className="upd-prog-track">
                    <div className="upd-prog-fill is-paused" style={{ width: `${pct}%` }} />
                  </div>
                  <p className="upd-dl-err-note">{t('Network connection was interrupted. Progress has been saved.')}</p>
                  <div className="upd-modal-footer">
                    {safeHtmlUrl ? (
                      <a className="upd-btn-ghost upd-btn-link" href={safeHtmlUrl} target="_blank" rel="noopener noreferrer">
                        {t('Download manually')}
                      </a>
                    ) : <span />}
                    <div className="upd-btn-group">
                      <button type="button" className="upd-btn-secondary" onClick={props.onCancelDownload}>
                        {t('Cancel')}
                      </button>
                      <button type="button" className="upd-btn-primary" onClick={props.onStartDownload}>
                        {t('Continue download')}
                      </button>
                    </div>
                  </div>
                </>
              )}
            </div>
          ) : (
            <div className="upd-modal-footer">
              {latestRaw ? (
                <button
                  type="button"
                  className="upd-btn-ghost"
                  onClick={() => props.onIgnoreVersion(latestRaw)}
                >
                  {t('Skip this version')}
                </button>
              ) : <span />}
              <div className="upd-btn-group">
                <button type="button" className="upd-btn-secondary" onClick={props.onClose}>
                  {t('Later')}
                </button>
                {canAutoInstall ? (
                  <button type="button" className="upd-btn-primary" onClick={props.onStartDownload}>
                    {t('Download update')}
                  </button>
                ) : safeHtmlUrl ? (
                  <a className="upd-btn-primary upd-btn-link" href={safeHtmlUrl} target="_blank" rel="noopener noreferrer">
                    {t('Open download page')}
                  </a>
                ) : null}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
