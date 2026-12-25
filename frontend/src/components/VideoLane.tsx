import { useEffect, useRef, useState } from 'react'
import { Scaling } from 'lucide-react'
import { useI18n } from '../i18n'
import type { DesktopLocalFile, Project, TimelineState } from '../types'
import { barForTick, tickDurationSeconds, ticksForBar } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import { videoTrack } from '../video'
import { api } from '../api'
import { desktopSessionToken, isDesktopWebView, openDesktopFileDialog } from '../desktopBridge'
import { isImeComposing } from '../shortcuts'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import { DawDisclosure, DawSlider, DraftNumberInput } from './daw'
import VideoPictureControls from './VideoPictureControls'

const HEIGHT = 58
const LABEL_WIDTH = 64
const CLIP_TOP = 14
const CLIP_HEIGHT = 34

interface Props {
  project: Project
  timeline: TimelineState
  playheadTicks: number
  onTimelineChange(timeline: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }): void
  beginTransaction(): void
  endTransaction(): void
  cancelTransaction?(): void
  updateProject(mutator: (project: Project) => void, transient?: boolean, skipSave?: boolean, undoKey?: string): void
  onOpenMonitor(): void
  onProjectAdopted(project: Project, undoBase?: Project): boolean | void
  onFlushSave?: () => Promise<boolean>
}

export default function VideoLane(props: Props) {
  const { locale, t } = useI18n()
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const wrapSizeRef = useRef({ width: 0, height: 0 })
  const [wrapResizeVersion, setWrapResizeVersion] = useState(0)
  const dragRef = useRef<{ startX: number; originalStart: number; moved: boolean } | null>(null)
  const importInput = useRef<HTMLInputElement | null>(null)
  const replaceInput = useRef<HTMLInputElement | null>(null)
  const [actionError, setActionError] = useState('')
  const [busy, setBusy] = useState(false)
  const ppq = props.project.ppq
  const projectRef = useRef(props.project)
  projectRef.current = props.project
  const projectEpochRef = useRef(0)
  const prevProjectIdRef = useRef(props.project.id)
  const scrollTicksRef = useRef(props.timeline.scrollTicks)
  const prevPropScrollRef = useRef(props.timeline.scrollTicks)
  if (prevPropScrollRef.current !== props.timeline.scrollTicks) {
    prevPropScrollRef.current = props.timeline.scrollTicks
    scrollTicksRef.current = props.timeline.scrollTicks
  }
  const pxPerBeat = props.timeline.pxPerBeat
  const drawRef = useRef<() => void>(() => {})
  const playheadOverlayRef = useRef<HTMLDivElement | null>(null)
  const playheadTicksRef = useRef(props.playheadTicks)
  playheadTicksRef.current = props.playheadTicks
  const ppqRef = useRef(ppq)
  ppqRef.current = ppq
  const pxPerBeatRef = useRef(pxPerBeat)
  pxPerBeatRef.current = pxPerBeat
  const xForTick = (ticks: number) => LABEL_WIDTH + ((ticks - scrollTicksRef.current) / ppq) * pxPerBeat
  const tickForX = (x: number) => Math.max(0, scrollTicksRef.current + ((x - LABEL_WIDTH) / pxPerBeat) * ppq)
  const state = videoTrack(props.project)
  const clip = state.clip
  const [gainDraft, setGainDraft] = useState(clip ? String(clip.gain_db || 0) : '0')
  const gainFocusedRef = useRef(false)

  useEffect(() => {
    gainFocusedRef.current = false
  }, [clip?.id])

  useEffect(() => {
    if (!gainFocusedRef.current) {
      setGainDraft(clip ? String(clip.gain_db || 0) : '0')
    }
  }, [clip?.id, clip?.gain_db])

  useEffect(() => {
    const canvas = canvasRef.current
    const parent = canvas?.parentElement
    if (!canvas || !parent) return
    const syncSize = () => {
      const rect = parent.getBoundingClientRect()
      if (rect.width !== wrapSizeRef.current.width || rect.height !== wrapSizeRef.current.height) {
        wrapSizeRef.current = { width: rect.width, height: rect.height }
        setWrapResizeVersion(version => version + 1)
      }
    }
    syncSize()
    const observer = new ResizeObserver(syncSize)
    observer.observe(parent)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const parent = canvas.parentElement!
    const draw = () => {
      const cached = wrapSizeRef.current
      const rect = cached.width > 0 && cached.height > 0 ? cached : parent.getBoundingClientRect()
      if (cached.width <= 0 || cached.height <= 0) wrapSizeRef.current = { width: rect.width, height: rect.height }
      const dpr = window.devicePixelRatio || 1
      const pixelWidth = Math.max(1, Math.floor(rect.width * dpr))
      const pixelHeight = Math.max(1, Math.floor(HEIGHT * dpr))
      if (canvas.width !== pixelWidth) canvas.width = pixelWidth
      if (canvas.height !== pixelHeight) canvas.height = pixelHeight
      if (canvas.style.width !== `${rect.width}px`) canvas.style.width = `${rect.width}px`
      if (canvas.style.height !== `${HEIGHT}px`) canvas.style.height = `${HEIGHT}px`
      const ctx = canvas.getContext('2d')
      if (!ctx) return
      ctx.save(); ctx.scale(dpr, dpr)
      const width = rect.width
      const liveScroll = scrollTicksRef.current
      ctx.fillStyle = '#121316'; ctx.fillRect(0, 0, width, HEIGHT)
      const endTick = liveScroll + ((width - LABEL_WIDTH) / pxPerBeat) * ppq + ppq * 4
      for (let bar = Math.max(0, barForTick(props.project, liveScroll) - 1); ticksForBar(props.project, bar) < endTick; bar++) {
        const x = Math.floor(xForTick(ticksForBar(props.project, bar))) + 0.5
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, HEIGHT); ctx.stroke()
        ctx.fillStyle = '#6c7280'; ctx.font = '500 8px Inter, system-ui, sans-serif'; ctx.fillText(String(bar + 1), x + 3, 10)
      }
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'
      ctx.beginPath(); ctx.moveTo(0, HEIGHT - .5); ctx.lineTo(width, HEIGHT - .5); ctx.stroke()
      if (clip) {
        const x = xForTick(clip.start_ticks)
        const w = Math.max(8, (clip.duration_ticks / ppq) * pxPerBeat)
        if (x + w >= LABEL_WIDTH && x <= width) {
          ctx.save()
          ctx.beginPath()
          ctx.rect(LABEL_WIDTH, 0, Math.max(0, width - LABEL_WIDTH), HEIGHT)
          ctx.clip()
          ctx.beginPath()
          ctx.roundRect(x + 1, CLIP_TOP, w - 2, CLIP_HEIGHT, 5)
          ctx.fillStyle = clip.audio_detached ? '#1c1e24cc' : '#242736cc'
          ctx.fill()
          ctx.strokeStyle = clip.audio_detached ? '#525866' : '#818cf8'
          ctx.lineWidth = 1.1
          ctx.stroke()
          ctx.clip()
          const labelX = Math.max(LABEL_WIDTH + 8, x + 8)
          const maxLabelW = Math.max(0, x + w - labelX - 6)
          if (maxLabelW > 6) {
            ctx.fillStyle = '#e2e5ec'; ctx.font = '600 10px Inter, system-ui, sans-serif'
            ctx.fillText(`▸ ${clip.label || t('Video')}`, labelX, CLIP_TOP + 14, maxLabelW)
            ctx.fillStyle = '#9298a6'; ctx.font = '500 8px Inter, system-ui, sans-serif'
            ctx.fillText(`${clip.width}×${clip.height} · ${clip.has_audio ? (clip.audio_detached ? t('audio detached') : t('embedded audio')) : t('no audio')}`, labelX, CLIP_TOP + 26, maxLabelW)
          }
          if ((clip.fade_in_ticks || 0) > 0) {
            const fw = Math.min(Math.max(0, w - 2), (clip.fade_in_ticks! / ppq) * pxPerBeat)
            ctx.fillStyle = '#ffffff22'; ctx.beginPath(); ctx.moveTo(x + 1, CLIP_TOP + CLIP_HEIGHT); ctx.lineTo(x + 1 + fw, CLIP_TOP); ctx.lineTo(x + 1 + fw, CLIP_TOP + CLIP_HEIGHT); ctx.closePath(); ctx.fill()
          }
          if ((clip.fade_out_ticks || 0) > 0) {
            const fw = Math.min(Math.max(0, w - 2), (clip.fade_out_ticks! / ppq) * pxPerBeat)
            ctx.fillStyle = '#ffffff22'; ctx.beginPath(); ctx.moveTo(x + w - 1, CLIP_TOP + CLIP_HEIGHT); ctx.lineTo(x + w - 1 - fw, CLIP_TOP); ctx.lineTo(x + w - 1 - fw, CLIP_TOP + CLIP_HEIGHT); ctx.closePath(); ctx.fill()
          }
          ctx.restore()
        }
      } else {
        ctx.fillStyle = '#6c7280'; ctx.font = '500 10px Inter, system-ui, sans-serif'; ctx.fillText(t('Import a video file onto the Video Track'), LABEL_WIDTH + 108, 30)
      }
      ctx.fillStyle = '#15161a'; ctx.fillRect(0, 0, LABEL_WIDTH, HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'; ctx.beginPath(); ctx.moveTo(LABEL_WIDTH - .5, 0); ctx.lineTo(LABEL_WIDTH - .5, HEIGHT); ctx.stroke()
      if (!clip) {
        ctx.fillStyle = '#9da3b0'; ctx.font = '600 9.5px Inter, system-ui, sans-serif'; ctx.fillText(t('Video'), 7, 11)
      } else {
        ctx.fillStyle = '#9da3b0'; ctx.font = '600 9.5px Inter, system-ui, sans-serif'; ctx.fillText(t('Video'), 7, 11)
      }
      ctx.restore()
    }
    drawRef.current = draw
    draw()
  }, [props.project, pxPerBeat, clip, ppq, wrapResizeVersion, locale, t])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    return subscribeTimelineScroll((nextScroll, sourceId) => {
      if (sourceId === 'piano-roll') return
      scrollTicksRef.current = nextScroll
      drawRef.current()
      const el = playheadOverlayRef.current
      if (el) {
        const px = Math.floor(LABEL_WIDTH + ((playheadTicksRef.current - nextScroll) / ppqRef.current) * pxPerBeatRef.current)
        el.style.transform = `translateX(${px}px)`
        el.style.display = px >= LABEL_WIDTH ? '' : 'none'
      }
    })
  }, [])

  function clipHit(x: number, y: number) {
    if (!clip || y < CLIP_TOP || y > CLIP_TOP + CLIP_HEIGHT) return false
    const cx = xForTick(clip.start_ticks)
    const cw = Math.max(8, (clip.duration_ticks / ppq) * pxPerBeat)
    return x >= cx && x <= cx + cw
  }

  const endTransactionRef = useRef(props.endTransaction)
  endTransactionRef.current = props.endTransaction
  const cancelTransactionRef = useRef(props.cancelTransaction)
  cancelTransactionRef.current = props.cancelTransaction
  useEffect(() => {
    const onBlur = () => {
      if (dragRef.current) {
        dragRef.current = null
        if (cancelTransactionRef.current) cancelTransactionRef.current()
        else endTransactionRef.current()
      }
    }
    window.addEventListener('blur', onBlur)
    return () => window.removeEventListener('blur', onBlur)
  }, [])
  useEffect(() => () => {
    if (dragRef.current) {
      dragRef.current = null
      endTransactionRef.current()
    }
  }, [])
  function onPointerDown(event: React.PointerEvent) {
    if (event.button !== 0) return
    if (dragRef.current) return
    const rect = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - rect.left, y = event.clientY - rect.top
    if (x < LABEL_WIDTH) return
    if (!clip || !clipHit(x, y)) return
    dragRef.current = { startX: x, originalStart: clip.start_ticks, moved: false }
    canvasRef.current?.setPointerCapture(event.pointerId)
    props.beginTransaction()
  }

  function onPointerMove(event: React.PointerEvent) {
    const drag = dragRef.current
    if (!drag) return
    const rect = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - rect.left
    const deltaTicks = Math.round(((x - drag.startX) / pxPerBeat) * ppq)
    if (Math.abs(deltaTicks) > 2) drag.moved = true
    if (!drag.moved) return
    props.updateProject(project => {
      const target = videoTrack(project).clip
      if (target) target.start_ticks = Math.max(0, drag.originalStart + deltaTicks)
    }, true)
  }

  function releasePointerCaptureSafe(pointerId: number) {
    try {
      if (canvasRef.current?.hasPointerCapture?.(pointerId)) {
        canvasRef.current.releasePointerCapture(pointerId)
      }
    } catch {
      // Ignore already-released or uncaptured pointers.
    }
  }

  function onPointerUp(event: React.PointerEvent) {
    if (event.button !== 0) {
      if (!dragRef.current && event.buttons === 0) releasePointerCaptureSafe(event.pointerId)
      return
    }
    if (dragRef.current) {
      dragRef.current = null
      props.endTransaction()
    }
    releasePointerCaptureSafe(event.pointerId)
  }

  function onPointerCancel(event: React.PointerEvent) {
    if (dragRef.current) {
      dragRef.current = null
      if (props.cancelTransaction) props.cancelTransaction()
      else props.endTransaction()
    }
    releasePointerCaptureSafe(event.pointerId)
  }

  const wheelHandlerRef = useRef<(event: WheelEvent) => void>(() => {})
  wheelHandlerRef.current = (event: WheelEvent) => {
    event.preventDefault()
    const canvas = canvasRef.current
    if (!canvas) return
    const unitScale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1
    const deltaX = event.deltaX * unitScale
    const deltaY = event.deltaY * unitScale
    if (event.ctrlKey || event.metaKey) {
      const rect = canvas.getBoundingClientRect()
      props.onTimelineChange(zoomTimelineAt({ ...props.timeline, scrollTicks: getLiveScrollTicks() }, event.clientX - rect.left, LABEL_WIDTH, deltaY > 0 ? .9 : 1.1, ppq))
    } else {
      props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaY * 2 + deltaX * 2) }, { sourceId: 'video' })
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    canvas.addEventListener('wheel', listener, { passive: false })
    return () => canvas.removeEventListener('wheel', listener)
  }, [])

  function readableError(error: unknown) {
    const raw = error instanceof Error ? error.message : String(error)
    return raw.match(/"detail":"([^"]+)"/)?.[1] || raw.replace(/^\d+: /, '')
  }

  useEffect(() => {
    if (prevProjectIdRef.current !== props.project.id) {
      prevProjectIdRef.current = props.project.id
      projectEpochRef.current += 1
    }
  }, [props.project.id])

  const suppressGainBlurRef = useRef(false)

  useEffect(() => {
    setActionError('')
    setBusy(false)
    dragRef.current = null
    gainFocusedRef.current = false
    setGainDraft(clip ? String(clip.gain_db || 0) : '0')
  }, [props.project.id])

  function isDesktopLocalImport(file: File | DesktopLocalFile): file is DesktopLocalFile {
    return Boolean((file as DesktopLocalFile).desktop_local_file)
  }

  async function importVideo(file: File | DesktopLocalFile, startTicks = props.playheadTicks) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setBusy(true); setActionError('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) return
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = isDesktopLocalImport(file)
        ? await api.importDesktopVideo({ project_id: targetProjectId, path: file.path, start_ticks: startTicks }, desktopSessionToken())
        : await api.importVideoTrack(targetProjectId, file, startTicks)
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      if (props.onProjectAdopted(result.project, undoBase) !== false) props.onOpenMonitor()
    } catch (error: any) { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setActionError(readableError(error)) }
    finally { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setBusy(false) }
  }

  async function replaceVideo(file: File | DesktopLocalFile) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setBusy(true); setActionError('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) return
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = isDesktopLocalImport(file)
        ? await api.importDesktopVideo({ project_id: targetProjectId, path: file.path, replace: true }, desktopSessionToken())
        : await api.replaceVideoTrack(targetProjectId, file)
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      props.onProjectAdopted(result.project, undoBase)
    } catch (error: any) { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setActionError(readableError(error)) }
    finally { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setBusy(false) }
  }

  async function chooseVideoFile(replace: boolean) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const input = replace ? replaceInput.current : importInput.current
    if (!isDesktopWebView()) {
      input?.click()
      return
    }
    const dialog = await openDesktopFileDialog({
      file_types: ['Video files (*.mp4;*.webm;*.mov;*.m4v)'],
      allow_multiple: false,
    })
    if (projectRef.current.id !== targetProjectId) return
    if (projectEpochRef.current !== epoch) return
    const selected = dialog?.ok && !dialog.canceled ? dialog.path : ''
    if (!selected) {
      if (!dialog) input?.click()
      return
    }
    const localFile: DesktopLocalFile = {
      desktop_local_file: true,
      path: selected,
      name: selected.split(/[\\/]/).pop() || selected,
    }
    if (replace) await replaceVideo(localFile)
    else await importVideo(localFile)
  }

  async function detachAudio() {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setBusy(true); setActionError('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) return
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.detachVideoAudio(targetProjectId)
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      props.onProjectAdopted(result.project, undoBase)
    } catch (error: any) { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setActionError(readableError(error)) }
    finally { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setBusy(false) }
  }


  async function reattachAudio() {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setBusy(true); setActionError('')
    try {
      if (props.onFlushSave && !(await props.onFlushSave())) return
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.reattachVideoAudio(targetProjectId)
      if (projectRef.current.id !== targetProjectId) return
      if (projectEpochRef.current !== epoch) return
      props.onProjectAdopted(result.project, undoBase)
    } catch (error: any) { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setActionError(readableError(error)) }
    finally { if (projectRef.current.id === targetProjectId && projectEpochRef.current === epoch) setBusy(false) }
  }

  function patchClip(patch: Record<string, number | string>) {
    const patchKey = `video-clip-patch-${Object.keys(patch).sort().join(',')}`
    props.updateProject(project => {
      const target = videoTrack(project).clip
      if (!target) return
      const sanitized: Record<string, number | string> = {}
      const durationTicks = Math.max(0, Math.round(Number(target.duration_ticks) || 0))
      const durationMs = Math.max(0, Math.floor(tickDurationSeconds(project, target.start_ticks, target.duration_ticks) * 1000))
      for (const [key, value] of Object.entries(patch)) {
        if (key === 'gain_db') {
          const num = Number(value)
          if (!Number.isFinite(num)) continue
          sanitized.gain_db = Math.max(-60, Math.min(12, num))
        } else if (key === 'fade_in_ticks') {
          const num = Number(value)
          if (!Number.isFinite(num)) continue
          const fadeOut = Math.max(0, Math.round(Number(sanitized.fade_out_ticks ?? target.fade_out_ticks) || 0))
          sanitized.fade_in_ticks = Math.max(0, Math.min(Math.max(0, durationTicks - fadeOut), Math.round(num)))
        } else if (key === 'fade_out_ticks') {
          const num = Number(value)
          if (!Number.isFinite(num)) continue
          const fadeIn = Math.max(0, Math.round(Number(sanitized.fade_in_ticks ?? target.fade_in_ticks) || 0))
          sanitized.fade_out_ticks = Math.max(0, Math.min(Math.max(0, durationTicks - fadeIn), Math.round(num)))
        } else if (key === 'fade_in_ms') {
          const num = Number(value)
          if (!Number.isFinite(num)) continue
          sanitized.fade_in_ms = Math.max(0, Math.min(durationMs, Math.round(num)))
        } else if (key === 'fade_out_ms') {
          const num = Number(value)
          if (!Number.isFinite(num)) continue
          sanitized.fade_out_ms = Math.max(0, Math.min(durationMs, Math.round(num)))
        } else {
          if (typeof value === 'number' && !Number.isFinite(value)) continue
          sanitized[key] = value
        }
      }
      if ('fade_in_ms' in sanitized || 'fade_out_ms' in sanitized) {
        const nextIn = Math.max(0, Math.min(durationMs, Math.round(Number(sanitized.fade_in_ms ?? target.fade_in_ms) || 0)))
        const nextOutRaw = Math.max(0, Math.min(durationMs, Math.round(Number(sanitized.fade_out_ms ?? target.fade_out_ms) || 0)))
        if ('fade_in_ms' in sanitized && 'fade_out_ms' in sanitized) {
          sanitized.fade_in_ms = nextIn
          sanitized.fade_out_ms = Math.min(nextOutRaw, Math.max(0, durationMs - nextIn))
        } else if ('fade_in_ms' in sanitized) {
          sanitized.fade_in_ms = nextIn
          sanitized.fade_out_ms = Math.min(nextOutRaw, Math.max(0, durationMs - nextIn))
        } else {
          sanitized.fade_out_ms = nextOutRaw
          sanitized.fade_in_ms = Math.min(nextIn, Math.max(0, durationMs - nextOutRaw))
        }
      }
      if (Object.keys(sanitized).length) Object.assign(target, sanitized)
    }, false, undefined, patchKey)
  }

  function onDragOver(event: React.DragEvent) {
    if (Array.from(event.dataTransfer.types).includes('Files')) {
      event.preventDefault()
      event.dataTransfer.dropEffect = 'copy'
    }
  }

  function onDrop(event: React.DragEvent) {
    const file = Array.from(event.dataTransfer.files).find(item => /\.(mp4|webm|mov|m4v)$/i.test(item.name))
    if (!file) return
    event.preventDefault()
    const rect = event.currentTarget.getBoundingClientRect()
    // ACE documents dragging video onto the Canvas but not exact placement semantics;
    // BDF Studio uses the musical drop position explicitly.
    void importVideo(file, tickForX(event.clientX - rect.left))
  }

  return (
    <div className="video-lane" onDragOver={onDragOver} onDrop={onDrop}>
      <canvas ref={canvasRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onLostPointerCapture={onPointerCancel} onContextMenu={event => event.preventDefault()} onDoubleClick={() => clip && props.onOpenMonitor()} />
      {(() => {
        const px = Math.floor(xForTick(props.playheadTicks))
        return <div ref={playheadOverlayRef} className="global-lane-playhead" style={{ transform: `translateX(${px}px)`, display: px >= LABEL_WIDTH ? undefined : 'none' }} aria-hidden="true" />
      })()}
      <div className="video-lane-controls" onPointerDown={event => event.stopPropagation()}>
        <button className={state.mute ? 'toggle active' : 'toggle'} title={t('Mute video audio')} onClick={() => props.updateProject(project => { videoTrack(project).mute = !videoTrack(project).mute }, false)}>M</button>
        <button className={state.solo ? 'toggle active solo' : 'toggle solo'} title={t('Solo video audio')} onClick={() => props.updateProject(project => { const state = videoTrack(project); state.solo = !state.solo; if (state.solo) project.tracks.forEach(track => { track.solo = false }) }, false)}>S</button>
        <DawSlider
          title={t('Video volume')}
          min={0}
          max={2}
          step={0.01}
          defaultValue={0.8}
          value={state.volume}
          showValue={false}
          onChange={value => props.updateProject(project => { videoTrack(project).volume = value }, false, undefined, 'video-volume')}
        />
        {clip && (
          <DawDisclosure
            className="video-picture-mini"
            hideChevron
            ariaLabel={t('Video picture transform controls')}
            title={t('Picture transform and visual fades')}
            summary={<Scaling size={11} aria-hidden="true" />}
          >
            <div className="video-picture-popover">
              <div className="video-picture-popover-title"><span>{t('Picture transform')}</span><em>{t('non-destructive')}</em></div>
              <VideoPictureControls key={clip.id} project={props.project} clip={clip} onPatch={patchClip} />
            </div>
          </DawDisclosure>
        )}
      </div>
      <input ref={importInput} hidden type="file" accept="video/mp4,video/webm,video/quicktime,.mp4,.webm,.mov,.m4v" onChange={event => { const file = event.target.files?.[0]; if (file) importVideo(file); event.target.value = '' }} />
      <input ref={replaceInput} hidden type="file" accept="video/mp4,video/webm,video/quicktime,.mp4,.webm,.mov,.m4v" onChange={event => { const file = event.target.files?.[0]; if (file) replaceVideo(file); event.target.value = '' }} />
      {!clip && <button className="video-import-button" disabled={busy} onClick={() => void chooseVideoFile(false)}>{busy ? t('Importing…') : t('Import video')}</button>}
      {clip && (
        <div className="video-clip-controls" onPointerDown={event => event.stopPropagation()}>
          <label>{t('gain')}<input
            key={clip.id}
            aria-label={t('Video clip gain')}
            type="text"
            inputMode="decimal"
            value={gainDraft}
            onFocus={() => { gainFocusedRef.current = true }}
            onChange={event => {
              const raw = event.target.value
              setGainDraft(raw)
              const trimmed = raw.trim()
              if (!trimmed || trimmed === '-' || trimmed === '.' || trimmed === '-.' || trimmed.endsWith('.')) return
              // Defer committing gain_db until blur/Enter so slow typing creates a single Undo step.
            }}
            onBlur={() => {
              gainFocusedRef.current = false
              if (suppressGainBlurRef.current) {
                suppressGainBlurRef.current = false
                return
              }
              const trimmed = gainDraft.trim()
              if (!trimmed) {
                if ((clip.gain_db || 0) !== 0) patchClip({ gain_db: 0 })
                setGainDraft('0')
                return
              }
              const parsed = Number(trimmed)
              if (Number.isFinite(parsed)) {
                const clamped = Math.max(-60, Math.min(12, parsed))
                if (clamped !== (clip.gain_db || 0)) patchClip({ gain_db: clamped })
                setGainDraft(String(clamped))
              } else {
                setGainDraft(String(clip.gain_db || 0))
              }
            }}
            onKeyDown={event => {
              if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur()
              if (!isImeComposing(event) && event.key === 'Escape') {
                event.preventDefault()
                event.stopPropagation()
                suppressGainBlurRef.current = true
                setGainDraft(String(clip.gain_db || 0))
                event.currentTarget.blur()
              }
            }}
          /></label>
          <label>{t('in')}<DraftNumberInput
            ariaLabel={t('Video fade in ticks')}
            min={0}
            max={Math.max(0, clip.duration_ticks - (clip.fade_out_ticks || 0))}
            integer
            allowEmpty
            emptyValue={0}
            value={clip.fade_in_ticks || 0}
            onCommit={value => patchClip({ fade_in_ticks: value })}
          /></label>
          <label>{t('out')}<DraftNumberInput
            ariaLabel={t('Video fade out ticks')}
            min={0}
            max={Math.max(0, clip.duration_ticks - (clip.fade_in_ticks || 0))}
            integer
            allowEmpty
            emptyValue={0}
            value={clip.fade_out_ticks || 0}
            onCommit={value => patchClip({ fade_out_ticks: value })}
          /></label>
          <button disabled={busy} onClick={() => void chooseVideoFile(true)}>{t('Replace')}</button>
          {!clip.audio_detached && <button disabled={busy || !clip.has_audio} title={t('Detach embedded audio to an audio track')} onClick={detachAudio}>{t('Detach')}</button>}
          {clip.audio_detached && <button disabled={busy} title={t('Reattach only while the generated separated clip is unmodified; edited detached audio is rejected rather than silently discarded')} onClick={reattachAudio}>{t('Reattach')}</button>}
        </div>
      )}
      {actionError && <div className="video-lane-error" onClick={() => setActionError('')}>{actionError}</div>}
    </div>
  )
}
