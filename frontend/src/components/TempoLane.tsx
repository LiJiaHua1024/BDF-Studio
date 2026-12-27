import { useEffect, useMemo, useRef, useState } from 'react'
import { useI18n } from '../i18n'
import { barForTick, barTicks as musicalBarTicks, beatUnitTicks, bpmAt, curveBpmAt, isBeatStart, isMeasureStart, normalizedTempoMap, ticksForBar } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import type { Project, TimelineState } from '../types'
import { gridStepTicks, snapTicksToStep } from '../types'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import { DawSelect, PitchCurveIcon } from './daw'
import { isImeComposing, isShortcutCaptureEvent, matchesShortcut } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'

const HEIGHT = 42
const MIN_BPM = 1
const MAX_BPM = 360
const DEFAULT_MIN_DISPLAY = 60
const DEFAULT_MAX_DISPLAY = 180

type CurveKind = 'step' | 'linear'

interface Props {
  project: Project
  timeline: TimelineState
  playheadTicks: number
  labelWidth?: number
  onTimelineChange(timeline: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }): void
  beginTransaction(): void
  endTransaction(): void
  cancelTransaction?(): void
  updateProject(mutator: (project: Project) => void, transient?: boolean, skipSave?: boolean, undoKey?: string): void
}

interface LanePoint {
  ticks: number
  bpm: number
  curve: CurveKind
  curve_mid_bpm?: number | null
}

interface DragState {
  kind: 'point' | 'curve' | 'brush'
  originalTick: number
  originalBpm: number
  originalCurve: CurveKind
  originalCurveMid?: number | null
  startX: number
  startY: number
  anchor?: boolean
  minTick?: number
  maxTick?: number
  endTick?: number
  currentTick?: number
  lastBrushTick?: number
  lastBrushBpm?: number
}

interface CurveHandle {
  endTick: number
  midTick: number
  x: number
  y: number
}

function clampBpm(value: number) {
  return Math.max(MIN_BPM, Math.min(MAX_BPM, Math.round(value * 10) / 10))
}

function sortedPositivePoints(project: Project): LanePoint[] {
  return (project.tempo_map || [])
    .filter(point => point.ticks > 0 && point.bpm > 0)
    .map(point => ({ ticks: Math.round(point.ticks), bpm: point.bpm, curve: point.curve || 'step', curve_mid_bpm: point.curve_mid_bpm ?? null }))
    .sort((a, b) => a.ticks - b.ticks)
}

function writePositivePoints(project: Project, points: LanePoint[]) {
  const deduped = new Map<number, LanePoint>()
  for (const point of points) {
    if (point.ticks > 0 && point.bpm > 0) {
      deduped.set(Math.round(point.ticks), {
        ticks: Math.round(point.ticks),
        bpm: clampBpm(point.bpm),
        curve: point.curve || 'step',
        curve_mid_bpm: point.curve_mid_bpm ?? null,
      })
    }
  }
  project.tempo_map = Array.from(deduped.values()).sort((a, b) => a.ticks - b.ticks)
}

function readFiniteTempoLimit(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function displayLimits(project: Project, points: LanePoint[]): { minimum: number; maximum: number; manual: boolean } {
  const rawMin = readFiniteTempoLimit(project.metadata?.tempo_display_min)
  const rawMax = readFiniteTempoLimit(project.metadata?.tempo_display_max)
  let minimum = DEFAULT_MIN_DISPLAY
  let maximum = DEFAULT_MAX_DISPLAY
  const allPoints = [{ ticks: 0, bpm: project.bpm, curve: 'step' as const, curve_mid_bpm: null }, ...points]
  for (const point of allPoints) {
    minimum = Math.min(minimum, point.bpm)
    maximum = Math.max(maximum, point.bpm)
    if (point.curve_mid_bpm != null) {
      minimum = Math.min(minimum, point.curve_mid_bpm)
      maximum = Math.max(maximum, point.curve_mid_bpm)
    }
  }
  for (let index = 0; index < allPoints.length - 1; index++) {
    const start = allPoints[index]
    const end = allPoints[index + 1]
    if (end.curve !== 'linear') continue
    for (let sample = 0; sample <= 16; sample++) {
      const bpm = curveBpmAt(start.bpm, end.bpm, sample / 16, end.curve_mid_bpm)
      minimum = Math.min(minimum, bpm)
      maximum = Math.max(maximum, bpm)
    }
  }
  minimum = Math.max(MIN_BPM, Math.floor(minimum))
  maximum = Math.min(MAX_BPM, Math.ceil(maximum))
  if (maximum <= minimum) maximum = Math.min(MAX_BPM, minimum + 20)
  if (rawMin !== null && rawMax !== null) {
    const boundedMin = Math.max(MIN_BPM, Math.min(MAX_BPM, rawMin))
    const boundedMax = Math.max(MIN_BPM, Math.min(MAX_BPM, rawMax))
    if (boundedMax > boundedMin) return { minimum: boundedMin, maximum: boundedMax, manual: true }
  } else if (rawMin !== null) {
    const boundedMin = Math.max(MIN_BPM, Math.min(MAX_BPM - 1, rawMin))
    const boundedMax = Math.max(boundedMin + 1, Math.min(MAX_BPM, maximum))
    return { minimum: boundedMin, maximum: boundedMax, manual: true }
  } else if (rawMax !== null) {
    const boundedMax = Math.max(MIN_BPM + 1, Math.min(MAX_BPM, rawMax))
    const boundedMin = Math.min(boundedMax - 1, Math.max(MIN_BPM, minimum))
    return { minimum: boundedMin, maximum: boundedMax, manual: true }
  }
  return { minimum, maximum, manual: false }
}

export default function TempoLane(props: Props) {
  const { locale, t } = useI18n()
  const LABEL_WIDTH = props.labelWidth ?? 64
  const labelWidthRef = useRef(LABEL_WIDTH)
  labelWidthRef.current = LABEL_WIDTH
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const wrapSizeRef = useRef({ width: 0, height: 0 })
  const [wrapResizeVersion, setWrapResizeVersion] = useState(0)
  const dragRef = useRef<DragState | null>(null)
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
  useEffect(() => {
    if (dragRef.current) {
      dragRef.current = null
      endTransactionRef.current()
    }
    setSelectedTicks([])
    selectionAnchorRef.current = null
    setMenu(null)
    setRangeOpen(false)
    setTempoNotice('')
  }, [props.project.id])
  const clipboardRef = useRef<{ deltaTicks: number; bpm: number; curve: CurveKind; curveMid?: number | null }[]>([])
  const [clipboardVersion, setClipboardVersion] = useState(0)
  const [selectedTicks, setSelectedTicks] = useState<number[]>([])
  const selectionAnchorRef = useRef<number | null>(null)
  const preserveTempoNoticeRef = useRef(false)
  const [brushActive, setBrushActive] = useState(false)
  const [rangeOpen, setRangeOpen] = useState(false)
  const rangeToggleRef = useRef<HTMLButtonElement | null>(null)
  const rangePopoverRef = useRef<HTMLDivElement | null>(null)
  const [menu, setMenu] = useState<{ x: number; y: number; tick: number } | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)
  const tempoLaneRef = useRef<HTMLDivElement | null>(null)
  const tempoEditorRef = useRef<HTMLDivElement | null>(null)
  const tempoHoverRef = useRef(false)
  const [hoverHandleTick, setHoverHandleTick] = useState<number | null>(null)
  const [tempoNotice, setTempoNotice] = useState('')
  const [tickDraft, setTickDraft] = useState('')
  const [selectedBpmDraft, setSelectedBpmDraft] = useState('')
  const selectedBpmFocusedRef = useRef(false)
  const [menuBpmDraft, setMenuBpmDraft] = useState('')
  const menuBpmFocusedRef = useRef(false)
  useDismissibleLayer(rangeOpen, () => setRangeOpen(false), [rangeToggleRef, rangePopoverRef])
  useDismissibleLayer(Boolean(menu), () => setMenu(null), menuRef)
  useDismissibleLayer(selectedTicks.length > 0, () => {
    setSelectedTicks([])
    selectionAnchorRef.current = null
  }, [tempoLaneRef, tempoEditorRef, menuRef])
  const ppq = props.project.ppq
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
  const grid = gridStepTicks(props.timeline, ppq, false) ?? Math.max(1, Math.round(ppq / 4))
  const musicalSnapStep = gridStepTicks(props.timeline, ppq, true)
  const minimumPointStep = musicalSnapStep ?? 1
  const brushStep = Math.max(1, Math.round(ppq / 16))
  const snap = (value: number) => snapTicksToStep(value, musicalSnapStep)

  const points = useMemo(() => normalizedTempoMap(props.project), [props.project])
  const lanePoints = useMemo(() => sortedPositivePoints(props.project), [props.project])
  const limits = useMemo(() => displayLimits(props.project, lanePoints), [props.project, lanePoints])
  const minimum = limits.minimum
  const maximum = limits.maximum
  const yForBpm = (bpm: number) => 8 + (maximum - bpm) / Math.max(1, maximum - minimum) * (HEIGHT - 18)
  const bpmForY = (y: number) => clampBpm(maximum - ((Math.max(3, Math.min(HEIGHT - 5, y)) - 8) / (HEIGHT - 18)) * Math.max(1, maximum - minimum))

  function curveHandles(): CurveHandle[] {
    const handles: CurveHandle[] = []
    for (let index = 0; index < points.length - 1; index++) {
      const start = points[index]
      const end = points[index + 1]
      if (end.curve !== 'linear' || end.ticks <= start.ticks) continue
      const midTick = (start.ticks + end.ticks) / 2
      const x = xForTick(midTick)
      const y = yForBpm(curveBpmAt(start.bpm, end.bpm, 0.5, end.curve_mid_bpm))
      if (x > LABEL_WIDTH - 8) handles.push({ endTick: end.ticks, midTick, x, y })
    }
    return handles
  }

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
      ctx.fillStyle = '#121316'; ctx.fillRect(0, 0, width, HEIGHT)
      const liveScroll = scrollTicksRef.current
      const visibleEnd = liveScroll + ((width - LABEL_WIDTH) / pxPerBeat) * ppq + ppq
      const barTicks = musicalBarTicks(props.project, liveScroll)
      for (let t = Math.floor(liveScroll / grid) * grid; t < visibleEnd; t += grid) {
        if (isMeasureStart(props.project, t) || isBeatStart(props.project, t)) continue
        const x = Math.floor(xForTick(t)) + 0.5
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.02)'
        ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, HEIGHT); ctx.stroke()
      }
      const firstBar = Math.max(0, barForTick(props.project, liveScroll))
      for (let bar = firstBar; ; bar++) {
        const barStart = ticksForBar(props.project, bar)
        if (barStart >= visibleEnd) break
        if (barStart >= liveScroll - barTicks) {
          const x = Math.floor(xForTick(barStart)) + 0.5
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.09)'
          ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, HEIGHT); ctx.stroke()
        }
        const unit = beatUnitTicks(props.project, barStart)
        const nextBarStart = ticksForBar(props.project, bar + 1)
        for (let bt = barStart + unit; bt < nextBarStart - 0.5; bt += unit) {
          if (bt >= visibleEnd) break
          if (bt >= liveScroll - unit) {
            const bx = Math.floor(xForTick(bt)) + 0.5
            ctx.strokeStyle = 'rgba(255, 255, 255, 0.04)'
            ctx.beginPath(); ctx.moveTo(bx, 0); ctx.lineTo(bx, HEIGHT); ctx.stroke()
          }
        }
      }
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'
      ctx.setLineDash([3, 4])
      for (const bpm of [minimum, maximum]) {
        const y = Math.floor(yForBpm(bpm)) + 0.5
        ctx.beginPath(); ctx.moveTo(LABEL_WIDTH, y); ctx.lineTo(width, y); ctx.stroke()
      }
      ctx.setLineDash([])
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'
      ctx.beginPath(); ctx.moveTo(0, HEIGHT - .5); ctx.lineTo(width, HEIGHT - .5); ctx.stroke()

      const start = Math.max(0, liveScroll - ppq)
      const end = visibleEnd
      ctx.strokeStyle = '#3b82f6'
      ctx.lineWidth = 2
      ctx.beginPath()
      const pointsByTick = new Map(points.map(point => [point.ticks, point]))
      let segIndex = 0
      const bpmAtFast = (tick: number): number => {
        while (segIndex + 1 < points.length && points[segIndex + 1].ticks <= tick) segIndex += 1
        while (segIndex > 0 && points[segIndex].ticks > tick) segIndex -= 1
        const segStart = points[segIndex]
        const segEnd = points[segIndex + 1]
        if (!segEnd || segEnd.curve !== 'linear' || segEnd.ticks <= segStart.ticks) return segStart.bpm
        const tNorm = Math.max(0, Math.min(1, (tick - segStart.ticks) / (segEnd.ticks - segStart.ticks)))
        return curveBpmAt(segStart.bpm, segEnd.bpm, tNorm, segEnd.curve_mid_bpm)
      }
      const boundaries = [start, ...points.map(point => point.ticks).filter(tick => tick > start && tick < end), end]
      for (let index = 0; index < boundaries.length - 1; index++) {
        const segmentStart = boundaries[index]
        const segmentEnd = boundaries[index + 1]
        const steps = Math.max(2, Math.ceil((segmentEnd - segmentStart) / Math.max(1, ppq / 16)))
        for (let step = 0; step <= steps; step++) {
          const tick = segmentStart + (segmentEnd - segmentStart) * step / steps
          const x = xForTick(tick)
          const y = yForBpm(bpmAtFast(Math.min(tick, segmentEnd - 0.001)))
          if (index === 0 && step === 0) ctx.moveTo(x, y)
          else ctx.lineTo(x, y)
        }
      }
      ctx.stroke()
      ctx.lineWidth = 1

      for (const handle of curveHandles()) {
        const active = hoverHandleTick === handle.endTick || dragRef.current?.endTick === handle.endTick || pointsByTick.get(handle.endTick)?.curve_mid_bpm != null
        if (!active) continue
        ctx.fillStyle = '#eff6ff'
        ctx.strokeStyle = '#3b82f6'
        ctx.beginPath()
        ctx.moveTo(handle.x, handle.y - 5); ctx.lineTo(handle.x + 5, handle.y); ctx.lineTo(handle.x, handle.y + 5); ctx.lineTo(handle.x - 5, handle.y); ctx.closePath()
        ctx.fill(); ctx.stroke()
      }

      let lastLabelX = Number.NEGATIVE_INFINITY
      for (const point of points) {
        const x = xForTick(point.ticks)
        if (x < LABEL_WIDTH - 8 || x > width + 8) continue
        const y = yForBpm(point.bpm)
        const selected = selectedTicks.includes(point.ticks)
        ctx.fillStyle = point.ticks === 0 ? '#60a5fa' : '#3b82f6'
        ctx.strokeStyle = selected ? '#ffffff' : '#14161b'
        ctx.beginPath(); ctx.arc(x, y, selected ? 5 : 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke()
        if (selected || x - lastLabelX > 48) {
          const labelText = `${point.bpm.toFixed(1)}`
          ctx.save()
          ctx.font = '600 9px Inter, system-ui, sans-serif'
          const textWidth = ctx.measureText(labelText).width
          const pillW = Math.ceil(textWidth) + 8
          const pillH = 13
          const pillX = x + 7
          const pillY = y >= 19 ? Math.max(2, y - pillH - 4) : Math.min(HEIGHT - pillH - 2, y + 5)
          ctx.fillStyle = 'rgba(13, 17, 26, 0.92)'
          ctx.strokeStyle = selected ? '#93c5fd' : 'rgba(59, 130, 246, 0.45)'
          ctx.lineWidth = 1
          ctx.beginPath()
          ctx.roundRect(pillX, pillY, pillW, pillH, 4)
          ctx.fill()
          ctx.stroke()
          ctx.fillStyle = selected ? '#ffffff' : '#dbeafe'
          ctx.textBaseline = 'middle'
          ctx.fillText(labelText, pillX + 4, pillY + pillH / 2 + 0.5)
          ctx.restore()
          lastLabelX = x
        }
      }

      ctx.fillStyle = '#15161a'; ctx.fillRect(0, 0, LABEL_WIDTH, HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'; ctx.beginPath(); ctx.moveTo(LABEL_WIDTH - .5, 0); ctx.lineTo(LABEL_WIDTH - .5, HEIGHT); ctx.stroke()
      ctx.fillStyle = '#9da3b0'; ctx.font = '600 10.5px Inter, system-ui, sans-serif'; ctx.fillText(t('Tempo'), 10, 15)
      ctx.save()
      ctx.fillStyle = '#6c7280'; ctx.font = '600 10px ui-monospace, Consolas, monospace'; ctx.textAlign = 'right'
      ctx.fillText(`${props.project.bpm.toFixed(0)} BPM`, LABEL_WIDTH - 10, 15)
      ctx.restore()
      ctx.restore()
    }
    drawRef.current = draw
    draw()
  }, [props.project, pxPerBeat, selectedTicks, ppq, grid, points, minimum, maximum, hoverHandleTick, brushActive, wrapResizeVersion, locale, t, LABEL_WIDTH])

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
        const lw = labelWidthRef.current
        const px = Math.floor(lw + ((playheadTicksRef.current - nextScroll) / ppqRef.current) * pxPerBeatRef.current)
        el.style.transform = `translateX(${px}px)`
        el.style.display = px >= lw ? '' : 'none'
      }
    })
  }, [])

  function pointer(event: React.PointerEvent | React.MouseEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top }
  }

  function pointHit(x: number, y: number): (LanePoint & { distance: number }) | null {
    let best: (LanePoint & { distance: number }) | null = null
    for (const point of normalizedTempoMap(props.project)) {
      const lanePoint = { ticks: point.ticks, bpm: point.bpm, curve: point.curve || 'step' as CurveKind, curve_mid_bpm: point.curve_mid_bpm ?? null }
      const distance = Math.hypot(xForTick(point.ticks) - x, yForBpm(point.bpm) - y)
      if (distance <= 9 && (!best || distance < best.distance)) best = { ...lanePoint, distance }
    }
    return best
  }

  function curveHandleHit(x: number, y: number) {
    let best: (CurveHandle & { distance: number }) | null = null
    for (const handle of curveHandles()) {
      const distance = Math.hypot(handle.x - x, handle.y - y)
      if (distance <= 8 && (!best || distance < best.distance)) best = { ...handle, distance }
    }
    return best
  }

  function curveLineHit(x: number, y: number) {
    if (x < LABEL_WIDTH) return null
    let best: { endTick: number; distance: number } | null = null
    for (let index = 0; index < points.length - 1; index++) {
      const start = points[index]
      const end = points[index + 1]
      if (end.curve !== 'linear') continue
      const sx = xForTick(start.ticks)
      const ex = xForTick(end.ticks)
      if (x < Math.min(sx, ex) - 2 || x > Math.max(sx, ex) + 2 || Math.abs(ex - sx) < 18) continue
      for (let sample = 0; sample <= 12; sample++) {
        const tick = start.ticks + (end.ticks - start.ticks) * sample / 12
        const distance = Math.hypot(xForTick(tick) - x, yForBpm(bpmAt(props.project, Math.min(tick, end.ticks - .001))) - y)
        if (distance < 5 && (!best || distance < best.distance)) best = { endTick: end.ticks, distance }
      }
    }
    return best?.endTick ?? null
  }

  function upsertPoint(project: Project, originalTick: number | null, ticks: number, bpm: number, curve?: CurveKind, curveMid?: number | null) {
    const prior = sortedPositivePoints(project).find(point => point.ticks === (originalTick ?? ticks))
    const next = sortedPositivePoints(project).filter(point => point.ticks !== originalTick && point.ticks !== ticks)
    next.push({
      ticks,
      bpm: clampBpm(bpm),
      curve: curve || prior?.curve || 'linear',
      curve_mid_bpm: curveMid !== undefined ? curveMid : prior?.curve_mid_bpm ?? null,
    })
    writePositivePoints(project, next)
  }

  function deleteTicks(project: Project, targets: number[]) {
    writePositivePoints(project, sortedPositivePoints(project).filter(point => !targets.includes(point.ticks)))
  }

  function writeBrushPoints(samples: { tick: number; bpm: number }[]) {
    if (!samples.length) return
    props.updateProject(project => {
      for (const { tick, bpm } of samples) {
        if (tick <= 0) project.bpm = clampBpm(bpm)
        else upsertPoint(project, null, tick, bpm, 'linear', null)
      }
    }, true)
  }

  function writeBrushPoint(tick: number, bpm: number) {
    writeBrushPoints([{ tick, bpm }])
  }

  function onPointerDown(event: React.PointerEvent) {
    const pos = pointer(event)
    if (pos.x < LABEL_WIDTH) return
    if (dragRef.current) return
    setMenu(null)
    const activeEl = document.activeElement
    if (activeEl instanceof HTMLInputElement && tempoEditorRef.current?.contains(activeEl)) {
      const trimmed = activeEl.value.trim()
      const parsed = Number(trimmed)
      const isDirty = Boolean(
        selectedPoint && trimmed && (
          activeEl.inputMode === 'numeric'
            ? (selectedPoint.ticks > 0 && Number.isFinite(parsed) && parsed !== selectedPoint.ticks)
            : (Number.isFinite(parsed) && (clampBpm(parsed) !== selectedPoint.bpm || trimmed.endsWith('.')))
        ),
      )
      activeEl.blur()
      selectedBpmFocusedRef.current = false
      if (isDirty) return
    }
    const hit = pointHit(pos.x, pos.y)
    const curveHit = curveHandleHit(pos.x, pos.y)
    if (event.button === 2) {
      if (hit) {
        if (!selectedTicks.includes(hit.ticks)) {
          setSelectedTicks([hit.ticks])
          selectionAnchorRef.current = hit.ticks
        }
        setMenu({ x: event.clientX, y: event.clientY, tick: hit.ticks })
      }
      return
    }
    if (event.button !== 0) return

    if (brushActive) {
      const tick = Math.max(0, Math.round(tickForX(pos.x)))
      const bpm = clampBpm(bpmForY(pos.y))
      props.beginTransaction()
      writeBrushPoint(tick, bpm)
      dragRef.current = { kind: 'brush', originalTick: tick, originalBpm: bpm, originalCurve: 'linear', startX: pos.x, startY: pos.y, lastBrushTick: tick, lastBrushBpm: bpm }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }

    if (curveHit) {
      props.beginTransaction()
      dragRef.current = { kind: 'curve', originalTick: curveHit.endTick, originalBpm: 0, originalCurve: 'linear', startX: pos.x, startY: pos.y, endTick: curveHit.endTick }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }

    if (hit && hit.ticks > 0 && (event.ctrlKey || event.metaKey)) {
      setSelectedTicks(current => {
        const without = current.filter(tick => tick !== hit.ticks)
        return current.includes(hit.ticks) ? without : [...without, hit.ticks]
      })
      selectionAnchorRef.current = hit.ticks
      return
    }
    if (hit && hit.ticks > 0 && event.shiftKey) {
      const anchor = selectionAnchorRef.current ?? selectedTicks[selectedTicks.length - 1] ?? hit.ticks
      const low = Math.min(anchor, hit.ticks)
      const high = Math.max(anchor, hit.ticks)
      const range = sortedPositivePoints(props.project).map(point => point.ticks).filter(tick => tick >= low && tick <= high)
      setSelectedTicks([...range.filter(tick => tick !== hit.ticks), hit.ticks])
      return
    }

    props.beginTransaction()
    if (hit) {
      const ordered = sortedPositivePoints(props.project)
      const index = ordered.findIndex(point => point.ticks === hit.ticks)
      const previous = index > 0 ? ordered[index - 1] : null
      const next = index >= 0 && index < ordered.length - 1 ? ordered[index + 1] : null
      dragRef.current = {
        kind: 'point', originalTick: hit.ticks, originalBpm: hit.bpm, originalCurve: hit.curve, originalCurveMid: hit.curve_mid_bpm,
        startX: pos.x, startY: pos.y, anchor: hit.ticks === 0, currentTick: hit.ticks,
        minTick: hit.ticks === 0 ? 0 : Math.max(1, (previous?.ticks ?? 0) + 1),
        maxTick: next ? next.ticks - 1 : Number.MAX_SAFE_INTEGER,
      }
      setSelectedTicks([hit.ticks])
      selectionAnchorRef.current = hit.ticks
    } else {
      const ticks = Math.max(minimumPointStep, snap(tickForX(pos.x)))
      const ordered = sortedPositivePoints(props.project)
      const existingIndex = ordered.findIndex(point => point.ticks === ticks)
      if (existingIndex >= 0) {
        const existing = ordered[existingIndex]
        const previous = existingIndex > 0 ? ordered[existingIndex - 1] : null
        const next = existingIndex < ordered.length - 1 ? ordered[existingIndex + 1] : null
        dragRef.current = {
          kind: 'point', originalTick: existing.ticks, originalBpm: existing.bpm, originalCurve: existing.curve, originalCurveMid: existing.curve_mid_bpm,
          startX: pos.x, startY: pos.y, anchor: false, currentTick: existing.ticks,
          minTick: Math.max(1, (previous?.ticks ?? 0) + 1),
          maxTick: next ? next.ticks - 1 : Number.MAX_SAFE_INTEGER,
        }
        setSelectedTicks([existing.ticks])
        selectionAnchorRef.current = existing.ticks
      } else {
        const bpm = clampBpm(bpmForY(pos.y))
        props.updateProject(project => upsertPoint(project, null, ticks, bpm, 'linear', null), true)
        dragRef.current = { kind: 'point', originalTick: ticks, originalBpm: bpm, originalCurve: 'linear', originalCurveMid: null, startX: pos.x, startY: pos.y, currentTick: ticks, minTick: 1, maxTick: Number.MAX_SAFE_INTEGER }
        setSelectedTicks([ticks])
        selectionAnchorRef.current = ticks
      }
    }
    canvasRef.current?.setPointerCapture(event.pointerId)
  }

  function onPointerMove(event: React.PointerEvent) {
    const pos = pointer(event)
    const drag = dragRef.current
    if (!drag) {
      const handle = curveHandleHit(pos.x, pos.y)
      const line = handle?.endTick ?? curveLineHit(pos.x, pos.y)
      setHoverHandleTick(line)
      if (canvasRef.current) canvasRef.current.style.cursor = brushActive ? 'crosshair' : pointHit(pos.x, pos.y) || handle ? 'grab' : pos.x >= LABEL_WIDTH ? 'copy' : 'default'
      return
    }
    if (canvasRef.current) canvasRef.current.style.cursor = drag.kind === 'brush' ? 'crosshair' : 'grabbing'
    if (drag.kind === 'brush') {
      const targetTick = Math.max(0, Math.round(tickForX(pos.x)))
      const targetBpm = clampBpm(bpmForY(pos.y))
      const lastTick = drag.lastBrushTick ?? targetTick
      const lastBpm = drag.lastBrushBpm ?? targetBpm
      if (targetTick !== lastTick) {
        const direction = targetTick > lastTick ? 1 : -1
        const step = brushStep * direction
        const count = Math.min(512, Math.floor(Math.abs(targetTick - lastTick) / Math.abs(step)))
        const samples: { tick: number; bpm: number }[] = []
        for (let index = 1; index <= count; index++) {
          const tick = lastTick + step * index
          const ratio = (tick - lastTick) / (targetTick - lastTick)
          samples.push({ tick, bpm: lastBpm + (targetBpm - lastBpm) * ratio })
        }
        samples.push({ tick: targetTick, bpm: targetBpm })
        writeBrushPoints(samples)
        drag.lastBrushTick = targetTick
        drag.lastBrushBpm = targetBpm
      } else {
        writeBrushPoint(targetTick, targetBpm)
        drag.lastBrushBpm = targetBpm
      }
      return
    }
    if (drag.kind === 'curve') {
      const endTick = drag.endTick || drag.originalTick
      const endPoint = normalizedTempoMap(props.project).find(point => point.ticks === endTick)
      if (!endPoint) return
      const mid = clampBpm(bpmForY(pos.y))
      props.updateProject(project => {
        upsertPoint(project, endTick, endTick, endPoint.bpm, 'linear', mid)
      }, true)
      return
    }

    const deltaTicks = ((pos.x - drag.startX) / pxPerBeat) * ppq
    const deltaBpm = -((pos.y - drag.startY) / Math.max(1, HEIGHT - 18)) * Math.max(1, maximum - minimum)
    const nextBpm = clampBpm(drag.originalBpm + deltaBpm)
    let nextSelectedTick: number | null = null
    props.updateProject(project => {
      if (drag.anchor) {
        project.bpm = nextBpm
        writePositivePoints(project, sortedPositivePoints(project))
      } else {
        const currentTick = drag.currentTick ?? drag.originalTick
        const ordered = sortedPositivePoints(project).filter(point => point.ticks !== currentTick)
        const previous = ordered.filter(point => point.ticks < currentTick).pop()
        const nextNeighbor = ordered.find(point => point.ticks > currentTick)
        const rawTick = drag.originalTick + deltaTicks
        const snapped = event.ctrlKey || event.metaKey ? Math.round(rawTick) : snap(rawTick)
        const bypassingSnap = event.ctrlKey || event.metaKey
        let minTick = Math.max(1, (previous?.ticks ?? 0) + 1)
        let maxTick = nextNeighbor ? nextNeighbor.ticks - 1 : Number.MAX_SAFE_INTEGER
        if (!bypassingSnap) {
          minTick = Math.ceil(minTick / minimumPointStep) * minimumPointStep
          if (Number.isFinite(maxTick)) maxTick = Math.floor(maxTick / minimumPointStep) * minimumPointStep
        }
        const ticks = maxTick < minTick ? currentTick : Math.max(minTick, Math.min(maxTick, snapped))
        upsertPoint(project, currentTick, ticks, nextBpm, drag.originalCurve, drag.originalCurveMid)
        drag.currentTick = ticks
        nextSelectedTick = ticks
      }
    }, true)
    if (nextSelectedTick !== null) {
      setSelectedTicks([nextSelectedTick])
      selectionAnchorRef.current = nextSelectedTick
    }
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

  function onDoubleClick(event: React.MouseEvent) {
    const pos = pointer(event)
    if (pos.x < LABEL_WIDTH) return
    const curveHit = curveHandleHit(pos.x, pos.y)
    if (curveHit) {
      props.updateProject(project => {
        const point = sortedPositivePoints(project).find(item => item.ticks === curveHit.endTick)
        if (point) upsertPoint(project, point.ticks, point.ticks, point.bpm, 'linear', null)
      }, false)
      return
    }
    const hit = pointHit(pos.x, pos.y)
    if (hit && hit.ticks > 0) {
      props.updateProject(project => deleteTicks(project, [hit.ticks]), false)
      setSelectedTicks(current => current.filter(tick => tick !== hit.ticks))
    }
  }

  const selectedTick = selectedTicks.length ? selectedTicks[selectedTicks.length - 1] : null
  const positiveSelectedPoints = sortedPositivePoints(props.project).filter(point => selectedTicks.includes(point.ticks))
  const selectedPoint = selectedTick === 0
    ? { ticks: 0, bpm: props.project.bpm, curve: 'step' as CurveKind, curve_mid_bpm: null }
    : sortedPositivePoints(props.project).find(point => point.ticks === selectedTick) || null

  useEffect(() => {
    setTickDraft(selectedPoint ? String(selectedPoint.ticks) : '')
    if (preserveTempoNoticeRef.current) {
      preserveTempoNoticeRef.current = false
    } else {
      setTempoNotice('')
    }
  }, [selectedPoint?.ticks])

  function copySelectedPoints() {
    if (!positiveSelectedPoints.length) return
    const baseTick = positiveSelectedPoints[0].ticks
    clipboardRef.current = positiveSelectedPoints.map(point => ({ deltaTicks: point.ticks - baseTick, bpm: point.bpm, curve: point.curve, curveMid: point.curve_mid_bpm }))
    setClipboardVersion(version => version + 1)
  }

  function pasteCopiedPoints() {
    const clipboard = clipboardRef.current
    if (!clipboard.length) return
    const existingTicks = new Set(sortedPositivePoints(props.project).map(point => point.ticks))
    const baseTargetTick = Math.max(minimumPointStep, snap(props.playheadTicks))
    let shift = 0
    while (clipboard.some(item => existingTicks.has(Math.max(minimumPointStep, baseTargetTick + item.deltaTicks) + shift))) {
      shift += 1
    }
    const pasted = clipboard.map(item => ({
      ticks: Math.max(minimumPointStep, baseTargetTick + item.deltaTicks) + shift,
      bpm: clampBpm(item.bpm),
      curve: item.curve,
      curve_mid_bpm: item.curveMid ?? null,
    }))
    const pastedTicks = pasted.map(point => point.ticks)
    props.updateProject(project => {
      const next = sortedPositivePoints(project).filter(point => !pastedTicks.includes(point.ticks))
      next.push(...pasted)
      writePositivePoints(project, next)
    }, false)
    preserveTempoNoticeRef.current = shift > 0
    setSelectedTicks(pastedTicks)
    selectionAnchorRef.current = pastedTicks[pastedTicks.length - 1] ?? null
    setTempoNotice(shift > 0 ? t('Offset pasted tempo points by +{ticks}t to avoid overwriting existing points', { ticks: shift }) : '')
  }

  function editSelectedCurve(curve: CurveKind) {
    if (!selectedPoint || selectedPoint.ticks === 0) return
    props.updateProject(project => {
      upsertPoint(project, selectedPoint.ticks, selectedPoint.ticks, selectedPoint.bpm, curve, curve === 'linear' ? selectedPoint.curve_mid_bpm ?? null : null)
    }, false)
  }

  function editSelected(ticks: number, bpm: number) {
    if (!selectedPoint) return
    const originalTick = selectedPoint.ticks
    const nextTick = originalTick === 0 ? 0 : ticks === originalTick ? originalTick : Math.max(minimumPointStep, snap(ticks))
    if (originalTick !== 0 && nextTick !== originalTick) {
      const collision = sortedPositivePoints(props.project).some(point => point.ticks === nextTick)
      if (collision) {
        setTempoNotice(t('A tempo point already exists at tick {tick}; choose a different tick', { tick: nextTick }))
        setTickDraft(String(originalTick))
        return
      }
    }
    setTempoNotice('')
    props.updateProject(project => {
      if (selectedPoint.ticks === 0) project.bpm = clampBpm(bpm)
      else upsertPoint(project, selectedPoint.ticks, nextTick, clampBpm(bpm), selectedPoint.curve, selectedPoint.curve_mid_bpm ?? null)
    }, false, undefined, `tempo-edit-${originalTick}`)
    if (originalTick !== 0) {
      setSelectedTicks(current => current.map(tick => tick === originalTick ? nextTick : tick))
      selectionAnchorRef.current = nextTick
      setTickDraft(String(nextTick))
    }
  }

  function deleteSelectedPoints() {
    if (!positiveSelectedPoints.length) return
    const targets = positiveSelectedPoints.map(point => point.ticks)
    props.updateProject(project => deleteTicks(project, targets), false)
    setSelectedTicks([])
    selectionAnchorRef.current = null
    setMenu(null)
  }

  function writeDisplayLimit(key: 'tempo_display_min' | 'tempo_display_max', value: number): boolean {
    if (!Number.isFinite(value)) return false
    const bounded = Math.max(MIN_BPM, Math.min(MAX_BPM, value))
    if (key === 'tempo_display_min' && bounded >= maximum) return false
    if (key === 'tempo_display_max' && bounded <= minimum) return false
    props.updateProject(project => {
      project.metadata = { ...(project.metadata || {}), [key]: bounded }
    }, false)
    return true
  }

  function resetDisplayLimits() {
    props.updateProject(project => {
      const metadata = { ...(project.metadata || {}) }
      delete metadata.tempo_display_min
      delete metadata.tempo_display_max
      project.metadata = metadata
    }, false)
  }

  const tempoKeyHandlerRef = useRef<(event: KeyboardEvent) => void>(() => {})
  tempoKeyHandlerRef.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="dialog"]')) return
    const inTempoLane = tempoHoverRef.current || Boolean(target?.closest('.tempo-lane, .tempo-editor, .tempo-context-menu'))
    if (!inTempoLane) return
    const fixedPasteChord = matchesShortcut(event, 'arrangement.paste')
    if (matchesShortcut(event, 'arrangement.copy') && !hasActiveTextSelection() && positiveSelectedPoints.length) {
      event.preventDefault()
      event.stopImmediatePropagation()
      copySelectedPoints()
    } else if (fixedPasteChord && clipboardRef.current.length) {
      event.preventDefault()
      event.stopImmediatePropagation()
      pasteCopiedPoints()
    } else if (matchesShortcut(event, 'arrangement.delete') && positiveSelectedPoints.length) {
      event.preventDefault()
      event.stopImmediatePropagation()
      deleteSelectedPoints()
    }
  }

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => tempoKeyHandlerRef.current(event)
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [])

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
      props.onTimelineChange(zoomTimelineAt({ ...props.timeline, scrollTicks: getLiveScrollTicks() }, event.clientX - rect.left, LABEL_WIDTH, deltaY > 0 ? .9 : 1.1, props.project.ppq))
    } else {
      props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaY * 2 + deltaX * 2) }, { sourceId: 'tempo' })
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    canvas.addEventListener('wheel', listener, { passive: false })
    return () => canvas.removeEventListener('wheel', listener)
  }, [])

  const laneWidth = canvasRef.current?.parentElement?.clientWidth || 800
  const editorOnLeft = selectedPoint ? xForTick(selectedPoint.ticks) > laneWidth / 2 : false
  const menuPoint = menu ? (menu.tick === 0 ? { ticks: 0, bpm: props.project.bpm, curve: 'step' as CurveKind, curve_mid_bpm: null } : sortedPositivePoints(props.project).find(point => point.ticks === menu.tick) || null) : null

  const suppressMenuBpmBlurRef = useRef(false)
  const suppressSelectedBpmBlurRef = useRef(false)

  useEffect(() => {
    if (!selectedBpmFocusedRef.current) {
      setSelectedBpmDraft(selectedPoint ? String(selectedPoint.bpm) : '')
    }
  }, [selectedPoint?.ticks, selectedPoint?.bpm])

  useEffect(() => {
    if (!menuBpmFocusedRef.current) {
      setMenuBpmDraft(menuPoint ? String(menuPoint.bpm) : '')
    }
  }, [menuPoint?.ticks, menuPoint?.bpm])

  return (
    <div
      ref={tempoLaneRef}
      className="tempo-lane"
      onPointerEnter={() => { tempoHoverRef.current = true }}
      onPointerLeave={() => { tempoHoverRef.current = false }}
      onContextMenu={event => event.preventDefault()}
    >
      <canvas ref={canvasRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onLostPointerCapture={onPointerCancel} onDoubleClick={onDoubleClick} />
      {(() => {
        const px = Math.floor(xForTick(props.playheadTicks))
        return <div ref={playheadOverlayRef} className="global-lane-playhead" style={{ transform: `translateX(${px}px)`, display: px >= LABEL_WIDTH ? undefined : 'none' }} aria-hidden="true" />
      })()}
      <div className="tempo-track-controls">
        <button className={brushActive ? 'active' : ''} title={t('Tempo Brush — draw fine-grained tempo points')} aria-label={t('Tempo Brush')} onClick={() => setBrushActive(active => !active)}><PitchCurveIcon size={10} /></button>
        <button ref={rangeToggleRef} title={t('Tempo display range')} aria-label={t('Tempo display range')} onClick={() => setRangeOpen(open => !open)}>{Math.round(minimum)}-{Math.round(maximum)}</button>
      </div>
      {rangeOpen && (
        <div ref={rangePopoverRef} className="tempo-range-popover">
          <label>{t('Min')}<input key={`min-${minimum}`} aria-label={t('Tempo display minimum')} type="text" inputMode="decimal" defaultValue={minimum} onBlur={event => { const raw = event.target.value.trim(); if (!raw) { event.currentTarget.value = String(minimum); return } if (!writeDisplayLimit('tempo_display_min', Number(raw))) event.currentTarget.value = String(minimum) }} onKeyDown={event => { if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur() }} /></label>
          <label>{t('Max')}<input key={`max-${maximum}`} aria-label={t('Tempo display maximum')} type="text" inputMode="decimal" defaultValue={maximum} onBlur={event => { const raw = event.target.value.trim(); if (!raw) { event.currentTarget.value = String(maximum); return } if (!writeDisplayLimit('tempo_display_max', Number(raw))) event.currentTarget.value = String(maximum) }} onKeyDown={event => { if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur() }} /></label>
          <button onClick={resetDisplayLimits}>{t('Auto')}</button>
        </div>
      )}
      {menu && menuPoint && (
        <>
          <div className="tempo-menu-backdrop" onClick={() => setMenu(null)} />
          <div
            ref={menuRef}
            className="tempo-context-menu"
            style={{
              left: Math.max(8, Math.min(menu.x, Math.max(8, window.innerWidth - 180))),
              top: Math.max(8, Math.min(menu.y, Math.max(8, window.innerHeight - 120))),
            }}
            onClick={event => event.stopPropagation()}
          >
            <label>BPM<input
              aria-label={t('Context tempo BPM')}
              type="text"
              inputMode="decimal"
              value={menuBpmDraft}
              onFocus={() => { menuBpmFocusedRef.current = true }}
              onChange={event => {
                const raw = event.target.value
                setMenuBpmDraft(raw)
              }}
              onBlur={() => {
                menuBpmFocusedRef.current = false
                if (suppressMenuBpmBlurRef.current) {
                  suppressMenuBpmBlurRef.current = false
                  return
                }
                const trimmed = menuBpmDraft.trim()
                const parsed = Number(trimmed)
                if (!trimmed || !Number.isFinite(parsed)) {
                  setMenuBpmDraft(String(menuPoint.bpm))
                  return
                }
                const value = clampBpm(parsed)
                if (value !== menuPoint.bpm) {
                  props.updateProject(project => {
                    if (menuPoint.ticks === 0) project.bpm = value
                    else upsertPoint(project, menuPoint.ticks, menuPoint.ticks, value, menuPoint.curve, menuPoint.curve_mid_bpm ?? null)
                  }, false, undefined, `tempo-menu-bpm-${menuPoint.ticks}`)
                }
                setMenuBpmDraft(String(value))
              }}
              onKeyDown={event => {
                if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur()
                if (!isImeComposing(event) && event.key === 'Escape') {
                  event.preventDefault()
                  event.stopPropagation()
                  suppressMenuBpmBlurRef.current = true
                  setMenuBpmDraft(String(menuPoint.bpm))
                  event.currentTarget.blur()
                }
              }}
            /></label>
            {menuPoint.ticks > 0 && <button className="danger" onClick={deleteSelectedPoints}>{positiveSelectedPoints.length > 1 ? t('Delete {count}', { count: positiveSelectedPoints.length }) : t('Delete')}</button>}
          </div>
        </>
      )}
      {selectedPoint && (
        <div ref={tempoEditorRef} className={`tempo-editor ${editorOnLeft ? 'left' : ''}`}>
          <label>{t('Tick')}<input key={`tick-${selectedPoint.ticks}`} type="text" inputMode="numeric" value={selectedPoint.ticks === 0 ? 0 : tickDraft} disabled={selectedPoint.ticks === 0} onChange={event => { setTickDraft(event.target.value); setTempoNotice('') }} onBlur={() => {
            if (!selectedPoint || selectedPoint.ticks === 0) return
            const parsed = Number(tickDraft.trim())
            if (!tickDraft.trim() || !Number.isFinite(parsed)) {
              setTickDraft(String(selectedPoint.ticks))
              return
            }
            editSelected(parsed, selectedPoint.bpm)
          }} onKeyDown={event => {
            if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur()
          }} /></label>
          <label>BPM<input
            key={`bpm-${selectedPoint.ticks}`}
            type="text"
            inputMode="decimal"
            value={selectedBpmDraft}
            onFocus={() => { selectedBpmFocusedRef.current = true }}
            onChange={event => {
              const raw = event.target.value
              setSelectedBpmDraft(raw)
            }}
            onBlur={() => {
              selectedBpmFocusedRef.current = false
              if (suppressSelectedBpmBlurRef.current) {
                suppressSelectedBpmBlurRef.current = false
                return
              }
              const trimmed = selectedBpmDraft.trim()
              const parsed = Number(trimmed)
              if (!trimmed || !Number.isFinite(parsed)) {
                setSelectedBpmDraft(String(selectedPoint.bpm))
                return
              }
              const value = clampBpm(parsed)
              if (value !== selectedPoint.bpm) {
                editSelected(selectedPoint.ticks, value)
              }
              setSelectedBpmDraft(String(value))
            }}
            onKeyDown={event => {
              if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur()
              if (!isImeComposing(event) && event.key === 'Escape') {
                event.preventDefault()
                event.stopPropagation()
                suppressSelectedBpmBlurRef.current = true
                setSelectedBpmDraft(String(selectedPoint.bpm))
                event.currentTarget.blur()
              }
            }}
          /></label>
          {selectedPoint.ticks > 0 && (
            <label>{t('Curve')}<DawSelect compact ariaLabel={t('Tempo point curve')} value={selectedPoint.curve || 'step'} options={[{ value: 'step', label: t('step') }, { value: 'linear', label: t('linear') }]} onChange={val => editSelectedCurve(val as CurveKind)} /></label>
          )}
          {positiveSelectedPoints.length > 1 && <div className="tempo-selection-count">{t('{count} selected', { count: positiveSelectedPoints.length })}</div>}
          {positiveSelectedPoints.length > 0 && <button onClick={copySelectedPoints}>{positiveSelectedPoints.length > 1 ? t('Copy {count}', { count: positiveSelectedPoints.length }) : t('Copy')}</button>}
          {positiveSelectedPoints.length > 0 && <button disabled={!clipboardRef.current.length && clipboardVersion >= 0} onClick={pasteCopiedPoints}>{t('Paste at playhead')}</button>}
          {positiveSelectedPoints.length > 0 && <button onClick={deleteSelectedPoints}>{positiveSelectedPoints.length > 1 ? t('Delete {count}', { count: positiveSelectedPoints.length }) : t('Delete')}</button>}
          {tempoNotice && <div className="tempo-notice" role="status" onClick={() => setTempoNotice('')}>{tempoNotice}</div>}
        </div>
      )}
    </div>
  )
}
