import { memo } from 'react'
import {
  AudioWaveform,
  Film,
  LayersPlus,
  Library,
  Mic,
  Music2,
  Piano,
  RotateCw,
  SlidersHorizontal,
  SlidersVertical,
  Sparkles,
  Wand2,
  Zap,
} from 'lucide-react'
import { useI18n } from '../i18n'
import { formatChord, shortcutBindings } from '../shortcuts'
import { useShortcutVersion } from '../shortcutHooks'
import type { SystemUpdateCheckState } from '../types'

export type StudioDrawerTab = 'voice' | 'lyrics' | 'ai' | 'library' | 'jobs' | 'export' | 'system'

interface Props {
  studioDrawerTab: StudioDrawerTab | null
  clipEditorOpen: boolean
  mixerOpen: boolean
  videoTrackVisible: boolean
  showFlashEntry?: boolean
  onAddTrack(type: 'vocal' | 'accompaniment' | 'audio' | 'midi' | 'ai_instrument'): void
  onToggleStudioTab(tab: StudioDrawerTab): void
  addLayerOpen: boolean
  onOpenAddLayer(): void
  enhancerOpen: boolean
  onOpenEnhancer(): void
  flashOpen: boolean
  onOpenFlash(): void
  onToggleClipEditor(): void
  onToggleMixer(): void
  onToggleVideo(): void
  updateState?: SystemUpdateCheckState | null
  updateModalOpen?: boolean
  updateNotice?: string | null
  onVersionClick?(): void
}

/**
 * Clean-room floating dark obsidian dual-capsule dock anchored above the bottom edge.
 * Keeps pure-icon floating aesthetics while removing duplicate Studio entry and hiding Flash by default.
 */
function StudioDock(props: Props) {
  const { t } = useI18n()
  useShortcutVersion()

  const upd = props.updateState
  const dl = upd?.download
  const dlStatus = dl?.status || 'idle'
  const hasVisibleUpdate = Boolean(upd && upd.status === 'update_available' && !upd.is_ignored)
  const bgDownloading = !props.updateModalOpen && (dlStatus === 'probing' || dlStatus === 'downloading' || dlStatus === 'paused' || dlStatus === 'verifying')
  const bgReady = !props.updateModalOpen && dlStatus === 'ready'
  const currentVerText = upd?.current_version
    ? `v${String(upd.current_version).replace(/^v/i, '')}`
    : ''
  const latestRaw = upd?.latest_version || upd?.tag_name || dl?.version || ''
  const latestVerText = latestRaw
    ? `v${String(latestRaw).replace(/^v/i, '')}`
    : ''
  const dlPct = dl && dl.total_bytes > 0
    ? Math.min(100, Math.round((dl.downloaded_bytes / dl.total_bytes) * 100))
    : 0

  const versionTitle = bgReady
    ? t('{version} is ready to install', { version: latestVerText || '' })
    : bgDownloading
      ? t('Downloading {version}', { version: latestVerText || '' })
      : hasVisibleUpdate
        ? t('Version {version} is available', { version: latestVerText || '' })
        : t('Check for updates')

  return (
    <div className="bdf-studio-dock-layer" role="toolbar" aria-label={t('Studio floating dock')} onKeyDown={event => { if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return; const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')); const idx = buttons.indexOf(document.activeElement as HTMLButtonElement); if (idx < 0 || !buttons.length) return; event.preventDefault(); buttons[(idx + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length]?.focus() }}>
      <div className="bdf-studio-dock-left">
        {currentVerText && props.onVersionClick && (
          <div className="bdf-dock-version-wrap">
            {props.updateNotice && (
              <div className="bdf-dock-version-popover" role="status" aria-live="polite" data-testid="dock-version-notice">
                {props.updateNotice}
              </div>
            )}
            <button
              type="button"
              className={[
                'bdf-dock-version-btn',
                bgReady ? 'is-ready' : bgDownloading ? 'is-downloading' : hasVisibleUpdate ? 'is-available' : '',
              ].filter(Boolean).join(' ')}
              title={versionTitle}
              aria-label={versionTitle}
              data-testid="dock-version-trigger"
              onClick={props.onVersionClick}
            >
              {bgReady ? (
                <>
                  <RotateCw size={12} strokeWidth={2} aria-hidden="true" />
                  <span>{t('Restart to update')}</span>
                </>
              ) : bgDownloading ? (
                <>
                  <span className="bdf-dock-ver-bar-track" aria-hidden="true">
                    <span
                      className={`bdf-dock-ver-bar-fill ${dlStatus === 'paused' ? 'is-paused' : dlStatus === 'probing' ? 'is-indeterminate' : ''}`}
                      style={dlStatus === 'probing' ? undefined : { width: `${dlStatus === 'verifying' ? 100 : dlPct}%` }}
                    />
                  </span>
                  <span className="bdf-dock-ver-mono">{dlStatus === 'verifying' ? '100%' : `${dlPct}%`}</span>
                </>
              ) : (
                <>
                  {hasVisibleUpdate && <span className="bdf-dock-ver-dot" aria-hidden="true" />}
                  <span className="bdf-dock-ver-mono">{currentVerText}</span>
                </>
              )}
            </button>
          </div>
        )}
      </div>

      <div className="bdf-studio-dock-capsule bdf-studio-dock-center">
        <button
          type="button"
          className="bdf-dock-icon-btn"
          title={t('Add Vocal track')}
          aria-label={t('Add Vocal track')}
          onClick={() => props.onAddTrack('vocal')}
        >
          <Mic size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="bdf-dock-icon-btn"
          title={t('Add MIDI track')}
          aria-label={t('Add MIDI track')}
          onClick={() => props.onAddTrack('midi')}
        >
          <Music2 size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="bdf-dock-icon-btn"
          title={t('Add Audio/BGM track')}
          aria-label={t('Add Audio track')}
          onClick={() => props.onAddTrack('accompaniment')}
        >
          <AudioWaveform size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>

        <span className="bdf-dock-sep" aria-hidden="true" />

        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.studioDrawerTab === 'ai' ? 'active' : ''}`}
          aria-pressed={props.studioDrawerTab === 'ai'}
          title={t('AI Workshop')}
          aria-label={t('AI Tools')}
          onClick={() => props.onToggleStudioTab('ai')}
        >
          <Sparkles size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn add-layer-dock-button ${props.addLayerOpen ? 'active' : ''}`}
          aria-pressed={props.addLayerOpen}
          title={t('Add a Layer')}
          aria-label={t('Add a Layer')}
          onClick={props.onOpenAddLayer}
        >
          <LayersPlus size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn enhancer-dock-button ${props.enhancerOpen ? 'active' : ''}`}
          aria-pressed={props.enhancerOpen}
          title={t('Music Enhancer')}
          aria-label={t('Music Enhancer')}
          onClick={props.onOpenEnhancer}
        >
          <SlidersHorizontal size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        {props.showFlashEntry && (
          <button
            type="button"
            className={`bdf-dock-icon-btn flash-dock-button ${props.flashOpen ? 'active' : ''}`}
            aria-pressed={props.flashOpen}
            title={t('ACE Music Flash Score to Song')}
            aria-label={t('Flash Score')}
            onClick={props.onOpenFlash}
          >
            <Zap size={16} strokeWidth={1.75} aria-hidden="true" />
          </button>
        )}
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.studioDrawerTab === 'library' ? 'active' : ''}`}
          aria-pressed={props.studioDrawerTab === 'library'}
          title={t('Sample & Media Library')}
          aria-label={t('Sample & Media Library')}
          onClick={() => props.onToggleStudioTab('library')}
        >
          <Library size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>

        <span className="bdf-dock-sep" aria-hidden="true" />

        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.studioDrawerTab === 'voice' ? 'active' : ''}`}
          aria-pressed={props.studioDrawerTab === 'voice'}
          title={t('Voice & Vocal Render')}
          aria-label={t('Voice & Render')}
          onClick={() => props.onToggleStudioTab('voice')}
        >
          <Wand2 size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.clipEditorOpen ? 'active' : ''}`}
          aria-pressed={props.clipEditorOpen}
          title={t('Clip Editor (Shift+Tab)').split('Shift+Tab').join(shortcutBindings('app.toggle-clip-editor').map(formatChord).join(' / '))}
          aria-label={t('Toggle Clip Editor')}
          onClick={props.onToggleClipEditor}
        >
          <Piano size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
      </div>

      <div className="bdf-studio-dock-capsule bdf-studio-dock-right">
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.mixerOpen ? 'active' : ''}`}
          aria-pressed={props.mixerOpen}
          title={t('Mixer (M)').split('(M)').join(`(${shortcutBindings('mixer.toggle').map(formatChord).join(' / ')})`)}
          aria-label={t('Dock Mixer')}
          onClick={props.onToggleMixer}
        >
          <SlidersVertical size={15} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.videoTrackVisible ? 'active' : ''}`}
          aria-pressed={props.videoTrackVisible}
          title={t('Video Track')}
          aria-label={t('Dock Video Track')}
          onClick={props.onToggleVideo}
        >
          <Film size={15} strokeWidth={1.75} aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}

export default memo(StudioDock)
