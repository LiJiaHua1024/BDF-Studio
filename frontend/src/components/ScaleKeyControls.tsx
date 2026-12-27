import { useRef, useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { useI18n } from '../i18n'
import { SCALE_TYPES, rootNamesForKey, scaleTypeLabel } from '../scales'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { DawCheckbox, DawSelect } from './daw'

interface Props {
  enabled: boolean
  mode: string
  root: number
  scaleType: string
  onToggleEnabled(): void
  onModeChange(value: string): void
  onRootChange(value: number): void
  onScaleTypeChange(value: string): void
  foldEnabled?: boolean
  foldDisabled?: boolean
  foldDisabledTitle?: string
  onToggleFold?(): void
}

export default function ScaleKeyControls(props: Props) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement | null>(null)

  useDismissibleLayer(open, () => setOpen(false), rootRef)

  const rootNames = rootNamesForKey(props.root, props.scaleType)
  const label = props.mode === 'chord' ? t('Chord') : `${rootNames[props.root] || 'C'} ${scaleTypeLabel(props.scaleType)}`
  return (
    <div className="scale-key-controls" ref={rootRef}>
      <button type="button" aria-label={t('Scale background')} className={props.enabled ? 'scale-key-toggle active' : 'scale-key-toggle'} title={t('Toggle scale/chord background highlighting')} onClick={props.onToggleEnabled}>{label}</button>
      <button type="button" aria-label={t('Scale background settings')} className={open ? 'scale-settings-toggle active' : 'scale-settings-toggle'} title={t('Open scale/chord background settings')} onClick={() => setOpen(current => !current)}>{open ? <ChevronDown size={10} aria-hidden="true" /> : <ChevronRight size={10} aria-hidden="true" />}</button>
      {open && (
        <div className="scale-settings-popover">
          <label>{t('View')}
            <DawSelect
              compact
              ariaLabel={t('Scale mode')}
              value={props.mode}
              options={[
                { value: 'scale', label: t('Scale') },
                { value: 'chord', label: t('Chord') },
              ]}
              onChange={value => props.onModeChange(value)}
            />
          </label>
          {props.mode === 'scale' && (
            <>
              <label>{t('Key')}
                <DawSelect
                  compact
                  ariaLabel={t('Scale root')}
                  value={String(props.root)}
                  options={rootNames.map((name, index) => ({ value: String(index), label: name }))}
                  onChange={value => props.onRootChange(Number(value))}
                />
              </label>
              <label>{t('Scale')}
                <DawSelect
                  compact
                  ariaLabel={t('Scale type')}
                  value={props.scaleType}
                  options={SCALE_TYPES.map(([id, name]) => ({ value: id, label: t(name) }))}
                  onChange={value => props.onScaleTypeChange(value)}
                />
              </label>
            </>
          )}
          {props.onToggleFold && (
            <DawCheckbox
              className="scale-fold-row"
              title={props.foldDisabled ? props.foldDisabledTitle || t('Folding is unavailable') : t('Compress visible rows to the active scale/chord pitch classes')}
              ariaLabel={t('Fold scale rows')}
              checked={!!props.foldEnabled}
              disabled={!!props.foldDisabled}
              onChange={() => props.onToggleFold?.()}
              label={t('Fold')}
            />
          )}
        </div>
      )}
    </div>
  )
}
