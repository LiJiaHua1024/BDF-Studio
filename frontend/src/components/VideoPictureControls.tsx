import { useEffect, useRef, useState } from 'react'
import { useI18n } from '../i18n'
import { isImeComposing } from '../shortcuts'
import { tickDurationSeconds } from '../tempo'
import type { Project, VideoClip } from '../types'

interface Props {
  project: Project
  clip: VideoClip
  onPatch(patch: Record<string, number>): void
}

function isIntermediateNumericInput(raw: string): boolean {
  const trimmed = raw.trim()
  if (!trimmed) return true
  if (trimmed === '-' || trimmed === '+' || trimmed === '.' || trimmed === '-.' || trimmed === '+.') return true
  if (trimmed === '-0' || trimmed === '-0.') return true
  return /[.\eE+-]$/.test(trimmed)
}

function PictureNumericInput(props: {
  ariaLabel: string
  title: string
  value: number
  min: number
  max: number
  step: number
  integer?: boolean
  onCommit(value: number): void
}) {
  const [draft, setDraft] = useState<string | null>(null)
  const [focused, setFocused] = useState(false)
  const startValueRef = useRef<number>(props.value)
  const escapedRef = useRef(false)

  useEffect(() => {
    if (!focused) setDraft(null)
  }, [props.value, focused])

  const normalize = (rawValue: number) => {
    const bounded = Math.max(props.min, Math.min(props.max, rawValue))
    return props.integer ? Math.round(bounded) : bounded
  }

  return (
    <input
      aria-label={props.ariaLabel}
      title={props.title}
      type="text"
      inputMode="decimal"
      value={draft ?? String(props.value)}
      onFocus={() => {
        escapedRef.current = false
        startValueRef.current = props.value
        setFocused(true)
        setDraft(String(props.value))
      }}
      onChange={event => {
        const raw = event.target.value
        setDraft(raw)
        if (isIntermediateNumericInput(raw)) return
        const parsed = Number(raw.trim())
        if (Number.isFinite(parsed) && parsed >= props.min && parsed <= props.max) {
          props.onCommit(props.integer ? Math.round(parsed) : parsed)
        }
      }}
      onBlur={() => {
        setFocused(false)
        if (escapedRef.current) {
          escapedRef.current = false
          setDraft(null)
          return
        }
        if (draft !== null) {
          const trimmed = draft.trim()
          if (trimmed !== '') {
            const parsed = Number(trimmed)
            if (Number.isFinite(parsed)) {
              props.onCommit(normalize(parsed))
            }
          }
        }
        setDraft(null)
      }}
      onKeyDown={event => {
        if (isImeComposing(event.nativeEvent)) return
        if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          escapedRef.current = true
          setDraft(null)
          setFocused(false)
          if (startValueRef.current !== props.value) props.onCommit(startValueRef.current)
          event.currentTarget.blur()
          return
        }
        if (event.key === 'Enter') {
          event.currentTarget.blur()
          return
        }
        if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
          event.preventDefault()
          const trimmed = draft !== null ? draft.trim() : ''
          const current = trimmed !== '' && Number.isFinite(Number(trimmed)) ? Number(trimmed) : props.value
          const delta = event.key === 'ArrowUp' ? props.step : -props.step
          const next = normalize(Number((current + delta).toFixed(6)))
          setDraft(String(next))
          props.onCommit(next)
        }
      }}
    />
  )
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
    const durationMs = Math.max(0, Math.floor(tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks) * 1000))
    const bounded = Math.max(0, Math.min(600000, durationMs, Math.round(value)))
    if (field === 'fade_in_ms') {
      props.onPatch({ fade_in_ms: bounded, fade_out_ms: Math.min(clip.fade_out_ms || 0, Math.max(0, durationMs - bounded)) })
    } else {
      props.onPatch({ fade_out_ms: bounded, fade_in_ms: Math.min(clip.fade_in_ms || 0, Math.max(0, durationMs - bounded)) })
    }
  }

  return (
    <div className="video-picture-grid">
      <label>{t('scale')}<PictureNumericInput ariaLabel={t('Video picture scale')} title={t('Non-destructive picture scale')} min={0.25} max={4} step={0.05} value={clip.scale ?? 1} onCommit={val => patchBounded('scale', val, 0.25, 4)} /></label>
      <label>{t('x')}<PictureNumericInput ariaLabel={t('Video picture offset X')} title={t('Normalized horizontal picture offset')} min={-1} max={1} step={0.01} value={clip.offset_x ?? 0} onCommit={val => patchBounded('offset_x', val, -1, 1)} /></label>
      <label>{t('y')}<PictureNumericInput ariaLabel={t('Video picture offset Y')} title={t('Normalized vertical picture offset')} min={-1} max={1} step={0.01} value={clip.offset_y ?? 0} onCommit={val => patchBounded('offset_y', val, -1, 1)} /></label>
      <label>{t('v-in')}<PictureNumericInput ariaLabel={t('Video visual fade in milliseconds')} title={t('Visual alpha fade in milliseconds')} min={0} max={600000} step={20} integer value={clip.fade_in_ms || 0} onCommit={val => patchVisualFade('fade_in_ms', val)} /></label>
      <label>{t('v-out')}<PictureNumericInput ariaLabel={t('Video visual fade out milliseconds')} title={t('Visual alpha fade out milliseconds')} min={0} max={600000} step={20} integer value={clip.fade_out_ms || 0} onCommit={val => patchVisualFade('fade_out_ms', val)} /></label>
    </div>
  )
}
