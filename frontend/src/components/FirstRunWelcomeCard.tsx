import { X } from 'lucide-react'
import { useEffect } from 'react'
import { useI18n } from '../i18n'
import { isImeComposing } from '../shortcuts'
import type { BuiltinProjectTemplate } from '../types'
import { builtinTemplateDescription, builtinTemplateName } from '../welcomeTemplates'
import { BdfStudioMark } from './DesktopWindowChrome'

interface Props {
  open: boolean
  templates: BuiltinProjectTemplate[]
  busy: string
  error: string
  onBlank(): void
  onDemo(): void
  onFlashScore?: () => void
  onTemplate(templateId: string): void
  onDismiss(): void
}

export default function FirstRunWelcomeCard(props: Props) {
  const { t, locale } = useI18n()
  useEffect(() => {
    if (!props.open) return
    const closeOnEscape = (event: KeyboardEvent) => {
      if (isImeComposing(event) || event.defaultPrevented) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        props.onDismiss()
      }
    }
    window.addEventListener('keydown', closeOnEscape)
    return () => window.removeEventListener('keydown', closeOnEscape)
  }, [props.open, props.onDismiss])
  if (!props.open) return null
  const busy = Boolean(props.busy)
  return (
    <aside className="first-run-welcome" role="dialog" aria-modal="false" aria-labelledby="first-run-welcome-title">
      <div className="first-run-welcome-head">
        <div className="first-run-welcome-brand"><BdfStudioMark size={22} /><span>BDF Studio</span></div>
        <button type="button" className="first-run-welcome-close" aria-label={t('Close welcome guide')} title={t('Close welcome guide')} onClick={props.onDismiss}><X size={14} /></button>
      </div>
      <h2 id="first-run-welcome-title">{t('Start your first BDF Studio project')}</h2>
      <p>{t('Choose a clean starting point. These original starter templates stay local and fully editable.')}</p>
      <div className="first-run-primary-actions">
        <button type="button" className="bdf-btn primary" disabled={busy} onClick={props.onDemo}>{props.busy === 'demo' ? t('Working…') : t('Open Studio Demo')}</button>
        <button type="button" className="bdf-btn" disabled={busy} onClick={props.onBlank}>{props.busy === 'blank' ? t('Working…') : t('Start blank project')}</button>
        {props.onFlashScore && (
          <button type="button" className="bdf-btn" disabled={busy} onClick={props.onFlashScore}>{props.busy === 'flash' ? t('Working…') : t('Flash Score')}</button>
        )}
      </div>
      <div className="first-run-template-grid">
        {props.templates.map(template => {
          const name = builtinTemplateName(template, locale)
          return (
            <button type="button" className="first-run-template-card" key={template.id} disabled={busy} onClick={() => props.onTemplate(template.id)}>
              <strong>{props.busy === template.id ? t('Working…') : name}</strong>
              <span>{builtinTemplateDescription(template, locale)}</span>
              <small>{template.duration_bars} {t('bars')} · {template.track_count} {t('tracks')} · {Math.round(template.bpm)} BPM</small>
            </button>
          )
        })}
      </div>
      <div className="first-run-license">{t('Original starter templates · CC0-style BDF Studio content · offline local workflow')}</div>
      {props.error && <div className="inline-error" role="alert">{props.error}</div>}
    </aside>
  )
}
