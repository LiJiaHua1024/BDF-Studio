import { memo } from 'react'
import {
  AudioWaveform,
  Film,
  Layers,
  LayersPlus,
  Library,
  Mic,
  Music2,
  Piano,
  SlidersHorizontal, SlidersVertical,
  Sparkles,
  Wand2,
  Zap,
} from 'lucide-react'
import { useI18n } from '../i18n'
import { formatChord, shortcutBindings } from '../shortcuts'
import { useShortcutVersion } from '../shortcutHooks'

export type StudioDrawerTab = 'voice' | 'lyrics' | 'ai' | 'library' | 'jobs' | 'export' | 'system'

interface Props {
  studioDrawerTab: StudioDrawerTab | null
  clipEditorOpen: boolean
  mixerOpen: boolean
  videoTrackVisible: boolean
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
}

/**
 * Clean-room floating glass capsule dock anchored at the bottom of the arrangement workspace.
 */
function StudioDock(props: Props) {
  const { t } = useI18n()
  useShortcutVersion()
  return (
    <div className="bdf-studio-dock-layer" role="toolbar" aria-label={t('Studio floating dock')} onKeyDown={event => { if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return; const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')); const idx = buttons.indexOf(document.activeElement as HTMLButtonElement); if (idx < 0 || !buttons.length) return; event.preventDefault(); buttons[(idx + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length]?.focus() }}>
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
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.studioDrawerTab === 'ai' ? 'active' : ''}`} aria-pressed={props.studioDrawerTab === 'ai'}
          title={t('AI Tools (Vocal2BGM, Repaint, Sound, Speech)')}
          aria-label={t('AI Tools')}
          onClick={() => props.onToggleStudioTab('ai')}
        >
          <Sparkles size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn add-layer-dock-button ${props.addLayerOpen ? 'active' : ''}`} aria-pressed={props.addLayerOpen}
          title={t('Add a Layer')}
          aria-label={t('Add a Layer')}
          onClick={props.onOpenAddLayer}
        >
          <LayersPlus size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn enhancer-dock-button ${props.enhancerOpen ? 'active' : ''}`} aria-pressed={props.enhancerOpen}
          title={t('Music Enhancer')}
          aria-label={t('Music Enhancer')}
          onClick={props.onOpenEnhancer}
        >
          <SlidersHorizontal size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn flash-dock-button ${props.flashOpen ? 'active' : ''}`} aria-pressed={props.flashOpen}
          title={t('ACE Music Flash · Score to Song')}
          aria-label={t('Flash Score')}
          onClick={props.onOpenFlash}
        >
          <Zap size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.studioDrawerTab === 'library' ? 'active' : ''}`} aria-pressed={props.studioDrawerTab === 'library'}
          title={t('Sample & Media Library')}
          aria-label={t('Sample & Media Library')}
          onClick={() => props.onToggleStudioTab('library')}
        >
          <Library size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>

        <span className="bdf-dock-sep" aria-hidden="true" />

        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.studioDrawerTab === 'voice' ? 'active' : ''}`} aria-pressed={props.studioDrawerTab === 'voice'}
          title={t('Voice & Vocal Render')}
          aria-label={t('Voice & Render')}
          onClick={() => props.onToggleStudioTab('voice')}
        >
          <Wand2 size={16} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.clipEditorOpen ? 'active' : ''}`} aria-pressed={props.clipEditorOpen}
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
          className={`bdf-dock-icon-btn ${props.mixerOpen ? 'active' : ''}`} aria-pressed={props.mixerOpen}
          title={t('Mixer (M)').split('(M)').join(`(${shortcutBindings('mixer.toggle').map(formatChord).join(' / ')})`)}
          aria-label={t('Dock Mixer')}
          onClick={props.onToggleMixer}
        >
          <SlidersVertical size={15} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`bdf-dock-icon-btn ${props.videoTrackVisible ? 'active' : ''}`} aria-pressed={props.videoTrackVisible}
          title={t('Video Track')}
          aria-label={t('Dock Video Track')}
          onClick={props.onToggleVideo}
        >
          <Film size={15} strokeWidth={1.75} aria-hidden="true" />
        </button>
        <span className="bdf-dock-sep" aria-hidden="true" />
        <button
          type="button"
          className={`bdf-dock-pill ${props.studioDrawerTab !== null ? 'active' : ''}`} aria-pressed={props.studioDrawerTab !== null}
          title={t('Open/close Studio Inspector drawer')}
          aria-label={t('Toggle Studio Drawer')}
          onClick={() => props.onToggleStudioTab(props.studioDrawerTab || 'voice')}
        >
          <Layers size={14} strokeWidth={1.8} aria-hidden="true" />
          <span>{t('Studio')}</span>
        </button>
      </div>
    </div>
  )
}

export default memo(StudioDock)
