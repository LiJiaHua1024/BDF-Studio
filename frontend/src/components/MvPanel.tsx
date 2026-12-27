import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ImageIcon, RefreshCw, Shuffle, Sliders, X } from 'lucide-react'
import { api, authedFetch, uploadFile } from '../api'
import { useI18n } from '../i18n'
import { ticksToSeconds } from '../tempo'
import type { Project } from '../types'
import { MvRenderer } from '../mv/renderer'
import { DEFAULT_MV_SCENE, MV_ARCHETYPES, normalizeMvScene, type MvAssetUrls, type MvScene, type MvTimeline } from '../mv/types'
import { DawCheckbox, DawColorSwatch, DawFileTrigger, DawModal, DawSelect, DawSlider, SegmentedControl } from './daw'

interface Props {
  project: Project
  playing: boolean
  playheadTicks: number
  active: boolean
  updateProject(mutator: (project: Project) => void, transient?: boolean): void
}

const ARCHETYPE_LABELS: Record<MvScene['archetype'], string> = {
  cover_lyrics: 'Cover lyrics',
  portrait: 'Vertical short',
  kinetic: 'Kinetic type',
  cinema: 'Cinema subtitles',
  vinyl: 'Vinyl',
  visualizer: 'Music visualizer',
}

const PREVIEW_SIZE: Record<MvScene['aspect'], [number, number]> = {
  '16:9': [768, 432],
  '9:16': [405, 720],
  '1:1': [600, 600],
}

function newSeed() {
  return Math.floor(Math.random() * 2_000_000_000) + 1
}

function fileName(path: string | null) {
  return path ? path.split(/[\\/]/).pop() || path : ''
}

function MvPanel(props: Props) {
  const { t } = useI18n()
  const scene = useMemo(() => normalizeMvScene(props.project.metadata?.mv), [props.project.metadata?.mv])
  const [data, setData] = useState<{ timeline: MvTimeline; assets: MvAssetUrls } | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [uploading, setUploading] = useState<'' | 'cover' | 'background'>('')
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const rendererRef = useRef<MvRenderer | null>(null)
  const [rendererKey, setRendererKey] = useState('')
  const [ready, setReady] = useState(false)
  const anchorRef = useRef({ seconds: 0, at: 0 })

  const patch = useCallback((change: Partial<MvScene>) => {
    props.updateProject(project => {
      const current = normalizeMvScene(project.metadata?.mv)
      project.metadata = { ...(project.metadata || {}), mv: { ...current, ...change } }
      if (project.metadata.karaoke_style) delete project.metadata.karaoke_style
    }, false)
  }, [props.updateProject])

  // Fetch the music timeline; the server caches audio analysis per project content.
  useEffect(() => {
    if (!props.active) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      setLoading(true)
      const apply = (result: Awaited<ReturnType<typeof api.mvTimeline>>) => {
        setData({ timeline: result.timeline, assets: result.assets })
        setError('')
      }
      // Lyrics first (fast), then the version with audio analysis (needs a master render).
      api.mvTimeline(props.project.id, controller.signal, false)
        .then(result => {
          apply(result)
          return result.analyzed ? result : api.mvTimeline(props.project.id, controller.signal, true).then(full => {
            apply(full)
            return full
          })
        })
        .catch(err => {
          if (controller.signal.aborted) return
          setError(err instanceof Error ? err.message : String(err))
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false)
        })
    }, 700)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [props.active, props.project.id, props.project.updated_at])

  // (Re)create the renderer when the canvas size changes.
  const [pw, ph] = PREVIEW_SIZE[scene.aspect]
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !props.active) return
    let renderer: MvRenderer
    try {
      renderer = new MvRenderer(canvas, pw, ph)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      return
    }
    rendererRef.current = renderer
    setRendererKey(`${pw}x${ph}:${Date.now()}`)
    return () => {
      renderer.dispose()
      rendererRef.current = null
      setReady(false)
    }
  }, [pw, ph, props.active])

  const sceneKey = JSON.stringify(scene)
  useEffect(() => {
    const renderer = rendererRef.current
    if (!renderer || !data) return
    let cancelled = false
    setReady(false)
    renderer.load(scene, data.timeline, data.assets, url => authedFetch(url)).then(() => {
      if (!cancelled) setReady(true)
    }).catch(err => {
      if (!cancelled) setError(err instanceof Error ? err.message : String(err))
    })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rendererKey, data, sceneKey])

  const playheadSeconds = ticksToSeconds(props.project, props.playheadTicks)
  useEffect(() => {
    anchorRef.current = { seconds: playheadSeconds, at: performance.now() }
  }, [playheadSeconds, props.playing])

  // Draw: animate while the transport plays, otherwise show a representative still.
  useEffect(() => {
    const renderer = rendererRef.current
    if (!renderer || !ready || !data) return
    const firstLine = data.timeline.lines[0]
    const stillTime = () => (playheadSeconds < 0.05 && firstLine ? firstLine.start + Math.min(1.2, (firstLine.end - firstLine.start) * 0.6) : playheadSeconds)
    if (!props.playing) {
      renderer.syncPreviewVideo(stillTime(), false)
      renderer.render(stillTime())
      return
    }
    let raf = 0
    const tick = () => {
      const anchor = anchorRef.current
      const now = anchor.seconds + (performance.now() - anchor.at) / 1000
      renderer.syncPreviewVideo(now, true)
      renderer.render(now)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [ready, data, props.playing, playheadSeconds])

  async function upload(kind: 'cover' | 'background', file: File) {
    setUploading(kind)
    try {
      const uploaded = await uploadFile(file)
      patch(kind === 'cover' ? { cover: uploaded.path } : { background_media: uploaded.path, background: 'media' })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setUploading('')
    }
  }

  const aspectOptions = [
    { value: '16:9', label: '16:9' },
    { value: '9:16', label: '9:16' },
    { value: '1:1', label: '1:1' },
  ] as { value: MvScene['aspect']; label: string }[]
  const motionOptions = [
    { value: 'calm', label: t('Calm') },
    { value: 'groove', label: t('Groove') },
    { value: 'stage', label: t('Stage') },
  ] as { value: MvScene['intensity']; label: string }[]

  const status = error ? t('Preview unavailable') : !ready ? t('Preparing preview') : ''
  return (
    <div className="mv-panel">
      <div className="panel-subtitle">{t('Lyric video')}</div>
      <div className={`mv-preview aspect-${scene.aspect.replace(':', 'x')}`}>
        <canvas ref={canvasRef} aria-label={t('Lyric video preview')} />
        {status && (
          <div className="mv-preview-status" title={error || undefined}>
            {loading && !error && <RefreshCw size={12} className="mv-spin" aria-hidden="true" />}
            <span>{status}</span>
          </div>
        )}
      </div>
      <div className="mv-archetypes" role="group" aria-label={t('Lyric video style')}>
        {MV_ARCHETYPES.map(id => (
          <button
            type="button"
            key={id}
            className={scene.archetype === id ? 'active' : ''}
            aria-pressed={scene.archetype === id}
            onClick={() => patch({ archetype: id, ...(id === 'portrait' ? { aspect: '9:16' as const } : scene.archetype === 'portrait' && scene.aspect === '9:16' ? { aspect: '16:9' as const } : {}) })}
          >
            {t(ARCHETYPE_LABELS[id])}
          </button>
        ))}
      </div>
      <div className="mv-row">
        <SegmentedControl ariaLabel={t('Aspect')} value={scene.aspect} options={aspectOptions} onChange={value => patch({ aspect: value })} />
        <SegmentedControl ariaLabel={t('Motion intensity')} value={scene.intensity} options={motionOptions} onChange={value => patch({ intensity: value })} />
      </div>
      <div className="mv-row">
        <div className="mv-cover">
          <ImageIcon size={13} aria-hidden="true" />
          <DawFileTrigger
            accept="image/png,image/jpeg,image/webp"
            label={uploading === 'cover' ? t('Uploading…') : scene.cover ? fileName(scene.cover) : t('Choose cover image')}
            ariaLabel={t('Cover image')}
            onFile={file => void upload('cover', file)}
          />
          {scene.cover && (
            <button type="button" className="mini-btn" aria-label={t('Remove cover image')} onClick={() => patch({ cover: null })}>
              <X size={12} aria-hidden="true" />
            </button>
          )}
        </div>
        <button type="button" className="mv-action" onClick={() => patch({ seed: newSeed() })} title={t('Same style, new layout and color variation')}>
          <Shuffle size={12} aria-hidden="true" />
          <span>{t('New variation')}</span>
        </button>
        <button type="button" className="mv-action" onClick={() => setSettingsOpen(true)}>
          <Sliders size={12} aria-hidden="true" />
          <span>{t('More settings')}</span>
        </button>
      </div>

      <DawModal open={settingsOpen} title={t('Lyric video settings')} width={640} className="mv-settings-modal" onClose={() => setSettingsOpen(false)}>
        <div className="mv-settings-grid">
          <label>{t('Background')}
            <DawSelect compact ariaLabel={t('Background')} value={scene.background} onChange={value => patch({ background: value as MvScene['background'] })} options={[
              { value: 'auto', label: t('Auto') },
              { value: 'cover_blur', label: t('Blurred cover') },
              { value: 'fluid', label: t('Flowing color') },
              { value: 'stardust', label: t('Stardust') },
              { value: 'rain', label: t('Rain') },
              { value: 'grid', label: t('Flat grid') },
              { value: 'media', label: t('Background image or video') },
            ]} />
          </label>
          <label>{t('Lyric display')}
            <DawSelect compact ariaLabel={t('Lyric display')} value={scene.lyrics} onChange={value => patch({ lyrics: value as MvScene['lyrics'] })} options={[
              { value: 'auto', label: t('Auto') },
              { value: 'scroll', label: t('Scrolling list') },
              { value: 'focus', label: t('Current and next line') },
              { value: 'subtitle', label: t('Subtitle') },
              { value: 'kinetic', label: t('Kinetic type') },
            ]} />
          </label>
          <label>{t('Audio visual')}
            <DawSelect compact ariaLabel={t('Audio visual')} value={scene.visualizer} onChange={value => patch({ visualizer: value as MvScene['visualizer'] })} options={[
              { value: 'auto', label: t('Auto') },
              { value: 'none', label: t('Off') },
              { value: 'bars', label: t('Spectrum bars') },
              { value: 'wave', label: t('Waveform') },
              { value: 'ring', label: t('Spectrum ring') },
              { value: 'melody', label: t('Melody line') },
            ]} />
          </label>
          <label>{t('Colors')}
            <DawSelect compact ariaLabel={t('Colors')} value={scene.palette} onChange={value => patch({ palette: value as MvScene['palette'] })} options={[
              { value: 'auto', label: t('Auto') },
              { value: 'cover', label: t('From cover') },
              { value: 'dusk', label: t('Dusk') },
              { value: 'ocean', label: t('Ocean') },
              { value: 'forest', label: t('Forest') },
              { value: 'ember', label: t('Ember') },
              { value: 'sakura', label: t('Sakura') },
              { value: 'mono', label: t('Black & white') },
              { value: 'paper', label: t('Paper') },
              { value: 'custom', label: t('Custom colors') },
            ]} />
          </label>
          {scene.palette === 'custom' && (
            <div className="mv-colors">
              {[t('Background color'), t('Secondary color'), t('Accent color'), t('Text color')].map((label, index) => (
                <label key={label}>{label}
                  <DawColorSwatch showHex ariaLabel={label} value={scene.colors[index] || ['#15121f', '#4a3152', '#eaa77e', '#f7f2ec'][index]} onChange={value => {
                    const colors = [...scene.colors]
                    while (colors.length < index) colors.push(['#15121f', '#4a3152', '#eaa77e', '#f7f2ec'][colors.length])
                    colors[index] = value
                    patch({ colors: colors.slice(0, 4) })
                  }} />
                </label>
              ))}
            </div>
          )}
          <label>{t('Font')}
            <DawSelect compact ariaLabel={t('Font')} value={scene.font} onChange={value => patch({ font: value as MvScene['font'] })} options={[
              { value: 'auto', label: t('Auto') },
              { value: 'sans', label: t('Sans serif') },
              { value: 'serif', label: t('Serif') },
              { value: 'custom', label: t('Installed font') },
            ]} />
          </label>
          {scene.font === 'custom' && (
            <label>{t('Font name')}
              <input value={scene.font_family} maxLength={80} onChange={event => patch({ font_family: event.target.value.replace(/[\u0000-\u001f]/g, '') })} />
            </label>
          )}
          <label>{t('Finish')}
            <DawSelect compact ariaLabel={t('Finish')} value={scene.finish} onChange={value => patch({ finish: value as MvScene['finish'] })} options={[
              { value: 'auto', label: t('Auto') },
              { value: 'clean', label: t('Clean') },
              { value: 'soft', label: t('Soft') },
              { value: 'film', label: t('Film grain') },
            ]} />
          </label>
          <label>{t('Lyric size')}
            <DawSlider ariaLabel={t('Lyric size')} min={0.7} max={1.4} step={0.05} defaultValue={1} value={scene.lyric_scale} formatValue={v => `${Math.round(v * 100)}%`} onChange={value => patch({ lyric_scale: Math.round(value * 100) / 100 })} />
          </label>
          <label>{t('Song title')}
            <input value={scene.title ?? ''} placeholder={props.project.title} maxLength={120} onChange={event => patch({ title: event.target.value || null })} />
          </label>
          <label>{t('Artist')}
            <input value={scene.artist ?? ''} maxLength={120} onChange={event => patch({ artist: event.target.value || null })} />
          </label>
          <label>{t('Background image or video')}
            <span className="mv-media-row">
              <DawFileTrigger
                accept="image/png,image/jpeg,image/webp,video/mp4,video/webm,video/quicktime"
                label={uploading === 'background' ? t('Uploading…') : scene.background_media ? fileName(scene.background_media) : t('Choose file')}
                onFile={file => void upload('background', file)}
              />
              {scene.background_media && (
                <button type="button" className="mini-btn" aria-label={t('Remove background media')} onClick={() => patch({ background_media: null, background: scene.background === 'media' ? 'auto' : scene.background })}>
                  <X size={12} aria-hidden="true" />
                </button>
              )}
            </span>
          </label>
          <label>{t('Resolution')}
            <DawSelect compact ariaLabel={t('Resolution')} value={scene.resolution} onChange={value => patch({ resolution: value as MvScene['resolution'] })} options={[
              { value: '720p', label: '720p' },
              { value: '1080p', label: '1080p' },
              { value: '1440p', label: '1440p' },
              { value: '2160p', label: '4K' },
            ]} />
          </label>
          <label>{t('Frame rate')}
            <DawSelect compact ariaLabel={t('Frame rate')} value={String(scene.fps)} onChange={value => patch({ fps: Number(value) as MvScene['fps'] })} options={[
              { value: '24', label: '24 fps' },
              { value: '25', label: '25 fps' },
              { value: '30', label: '30 fps' },
              { value: '60', label: '60 fps' },
            ]} />
          </label>
        </div>
        <div className="mv-settings-footer">
          <DawCheckbox className="check-row" checked={scene.show_title} onChange={checked => patch({ show_title: checked })} label={t('Show song title')} />
          <button type="button" className="mv-action" onClick={() => patch({ ...DEFAULT_MV_SCENE, archetype: scene.archetype, aspect: scene.aspect, seed: scene.seed, cover: scene.cover, background_media: scene.background_media, title: scene.title, artist: scene.artist })}>
            {t('Reset to style defaults')}
          </button>
        </div>
      </DawModal>
    </div>
  )
}

export default memo(MvPanel)
