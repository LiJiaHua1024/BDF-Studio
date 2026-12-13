import { useI18n } from '../i18n'
import { tickDurationSeconds } from '../tempo'
import type { Project, VideoClip } from '../types'

interface Props {
  project: Project
  clip: VideoClip
  onPatch(patch: Record<string, number>): void
}

export default function VideoPictureControls(props: Props) {
  const { t } = useI18n()
  const { clip } = props

  function patchBounded(field: 'scale' | 'offset_x' | 'offset_y', value: number, minimum: number, maximum: number) {
    if (!Number.isFinite(value)) return
    props.onPatch({ [field]: Math.max(minimum, Math.min(maximum, value)) })
  }

  function patchVisualFade(field: 'fade_in_ms' | 'fade_out_ms', value: number) {
    if (!Number.isFinite(value)) return
    const bounded = Math.max(0, Math.min(600000, Math.round(value)))
    const durationMs = tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks) * 1000
    if (field === 'fade_in_ms') {
      props.onPatch({ fade_in_ms: bounded, fade_out_ms: Math.min(clip.fade_out_ms || 0, Math.max(0, durationMs - bounded)) })
    } else {
      props.onPatch({ fade_out_ms: bounded, fade_in_ms: Math.min(clip.fade_in_ms || 0, Math.max(0, durationMs - bounded)) })
    }
  }

  return (
    <div className="video-picture-grid">
      <label>{t('scale')}<input aria-label={t('Video picture scale')} title={t('Non-destructive picture scale')} type="number" min="0.25" max="4" step="0.05" value={clip.scale ?? 1} onChange={event => patchBounded('scale', Number(event.target.value), 0.25, 4)} /></label>
      <label>{t('x')}<input aria-label={t('Video picture offset X')} title={t('Normalized horizontal picture offset')} type="number" min="-1" max="1" step="0.01" value={clip.offset_x ?? 0} onChange={event => patchBounded('offset_x', Number(event.target.value), -1, 1)} /></label>
      <label>{t('y')}<input aria-label={t('Video picture offset Y')} title={t('Normalized vertical picture offset')} type="number" min="-1" max="1" step="0.01" value={clip.offset_y ?? 0} onChange={event => patchBounded('offset_y', Number(event.target.value), -1, 1)} /></label>
      <label>{t('v-in')}<input aria-label={t('Video visual fade in milliseconds')} title={t('Visual alpha fade in milliseconds')} type="number" min="0" max="600000" step="20" value={clip.fade_in_ms || 0} onChange={event => patchVisualFade('fade_in_ms', Number(event.target.value))} /></label>
      <label>{t('v-out')}<input aria-label={t('Video visual fade out milliseconds')} title={t('Visual alpha fade out milliseconds')} type="number" min="0" max="600000" step="20" value={clip.fade_out_ms || 0} onChange={event => patchVisualFade('fade_out_ms', Number(event.target.value))} /></label>
    </div>
  )
}
