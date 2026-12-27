import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { tr, useI18n } from '../i18n'
import type { Breath, BreathTimbre, EnvelopePoint, Note, Phoneme, Project, TimelineState, Track } from '../types'
import { gridStepTicks, snapTicksToStep } from '../types'
import { barTicks as musicalBarTicks, isBeatStart, isMeasureStart, tickDurationSeconds } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import { vocalAutomationPointsForLane, vocalClipAutomationBounds, writeVocalAutomationLanePoints } from '../vocalAutomation'
import { DawKnob, DawSelect, DawSlider } from './daw'
import { isImeComposing, isShortcutCaptureEvent, matchesShortcut } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'
import { readSystemClipboardTextSafe } from '../clipboard'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'

const KEY_WIDTH = 74

function hexChannels(color: string): [number, number, number] {
  const normalized = color.trim().replace('#', '')
  const value = normalized.length === 3 ? normalized.split('').map(ch => ch + ch).join('') : normalized.padEnd(6, '0').slice(0, 6)
  return [parseInt(value.slice(0, 2), 16) || 0, parseInt(value.slice(2, 4), 16) || 0, parseInt(value.slice(4, 6), 16) || 0]
}

function colorAlpha(color: string, alpha: number) {
  const [r, g, b] = hexChannels(color)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

type LaneKey = 'pitch_cents' | 'dynamic' | 'air' | 'falsetto' | 'tension' | 'energy' | 'gender' | 'volume' | 'pan'
type Tab = 'breath' | 'dynamic' | 'advanced' | 'pitch'

const AUTOMATION_CLIPBOARD_STORAGE_KEY = 'bdf-studio-vocal-automation-clipboard-v1'
const AUTOMATION_CLIPBOARD_KIND = 'bdf-studio-vocal-automation-clipboard'
const VALID_AUTOMATION_LANES = new Set<LaneKey>(['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender', 'volume', 'pan'])
const VALID_AUTOMATION_CURVES = new Set(['linear', 'step'])

type AutomationClipboard = {
  lane: LaneKey
  trackId?: string
  clipId?: string
  spanTicks: number
  points: { deltaTicks: number; value: number; curve: string; voiced?: boolean | null; absolute_pitch?: number | null }[]
}

function automationLaneRange(key: LaneKey): [number, number] {
  if (key === 'pitch_cents') return [-600, 600]
  if (key === 'pan') return [-1, 1]
  if (key === 'volume') return [0, 2]
  return [0, 1]
}

function validClipboardNumber(value: unknown, low: number, high: number, integer = false) {
  return typeof value === 'number' && Number.isFinite(value) && value >= low && value <= high && (!integer || Number.isInteger(value))
}

function validateAutomationClipboard(raw: unknown): AutomationClipboard | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const item = raw as any
  if (!VALID_AUTOMATION_LANES.has(item.lane) || !validClipboardNumber(item.spanTicks, 1, 100000000, true) || !Array.isArray(item.points) || !item.points.length) return null
  const [low, high] = automationLaneRange(item.lane)
  const points: AutomationClipboard['points'] = []
  for (const rawPoint of item.points) {
    if (!rawPoint || typeof rawPoint !== 'object' || Array.isArray(rawPoint)) return null
    if (!validClipboardNumber(rawPoint.deltaTicks, 0, item.spanTicks, true) || !validClipboardNumber(rawPoint.value, low, high) || !VALID_AUTOMATION_CURVES.has(rawPoint.curve || 'linear')) return null
    if (rawPoint.voiced !== undefined && rawPoint.voiced !== null && typeof rawPoint.voiced !== 'boolean') return null
    if (rawPoint.absolute_pitch !== undefined && rawPoint.absolute_pitch !== null && !validClipboardNumber(rawPoint.absolute_pitch, 0, 127)) return null
    const cleanPoint: AutomationClipboard['points'][number] = {
      deltaTicks: rawPoint.deltaTicks,
      value: rawPoint.value,
      curve: rawPoint.curve || 'linear',
    }
    if (rawPoint.voiced !== undefined && rawPoint.voiced !== null) cleanPoint.voiced = rawPoint.voiced
    if (rawPoint.absolute_pitch !== undefined && rawPoint.absolute_pitch !== null) cleanPoint.absolute_pitch = rawPoint.absolute_pitch
    points.push(cleanPoint)
  }
  points.sort((a, b) => a.deltaTicks - b.deltaTicks)
  if (points[0].deltaTicks < 0 || points[points.length - 1].deltaTicks > item.spanTicks) return null
  const result: AutomationClipboard = { lane: item.lane, spanTicks: item.spanTicks, points }
  if (typeof item.trackId === 'string' && item.trackId) result.trackId = item.trackId
  if (typeof item.clipId === 'string' && item.clipId) result.clipId = item.clipId
  return result
}

function parseAutomationClipboardText(text: string): { clipboard: AutomationClipboard | null; error: string } {
  if (!text.includes(AUTOMATION_CLIPBOARD_KIND)) return { clipboard: null, error: '' }
  try {
    const parsed = JSON.parse(text)
    if (parsed?.application !== 'bdf-studio' || parsed.kind !== AUTOMATION_CLIPBOARD_KIND || parsed.version !== 1) return { clipboard: null, error: tr('system clipboard contains invalid BDF Studio automation data; paste was not changed') }
    const clipboard = validateAutomationClipboard(parsed.clipboard)
    if (!clipboard) return { clipboard: null, error: tr('system clipboard contains invalid BDF Studio automation data; paste was not changed') }
    return { clipboard, error: '' }
  } catch {
    return { clipboard: null, error: tr('system clipboard contains invalid BDF Studio automation data; paste was not changed') }
  }
}

interface Props {
  project: Project
  track?: Track
  clipId?: string
  playheadTicks: number
  collapsed?: boolean
  onToggleCollapsed?(): void
  beginTransaction(): void
  endTransaction(): void
  cancelTransaction?(): void
  updateProject(mutator: (project: Project) => void, transient?: boolean): void
  timeline: TimelineState
  onTimelineChange(timeline: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }): void
}

function clonePoints(points: EnvelopePoint[]) {
  return points.map(p => ({ ...p }))
}

function AutomationLane(props: Props) {
  const { locale, t } = useI18n()
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const wrapSizeRef = useRef({ width: 0, height: 0 })
  const [wrapResizeVersion, setWrapResizeVersion] = useState(0)
  const scrollTicksRef = useRef(props.timeline.scrollTicks)
  const prevPropScrollRef = useRef(props.timeline.scrollTicks)
  if (prevPropScrollRef.current !== props.timeline.scrollTicks) {
    prevPropScrollRef.current = props.timeline.scrollTicks
    scrollTicksRef.current = props.timeline.scrollTicks
  }
  const drawRef = useRef<() => void>(() => {})
  const [tab, setTab] = useState<Tab>('dynamic')
  const [lane, setLane] = useState<LaneKey>('dynamic')
  const laneLockedByFreeze = Boolean(props.track?.frozen && (tab === 'breath' || (lane !== 'volume' && lane !== 'pan')))
  const frozenLaneMessage = () => props.track
    ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: props.track.name })
    : ''
  const [tool, setTool] = useState<'brush' | 'line' | 'erase'>('brush')
  const dragRef = useRef<{ drawing: boolean; startTick: number; startValue: number; lineStart?: EnvelopePoint; lineEnd?: { ticks: number; value: number } }>({ drawing: false, startTick: 0, startValue: 0 })
  const phonemeDragRef = useRef<{
    noteId: string
    edge: 'start' | 'between' | 'end'
    index: number
    startX: number
    originalBoundary: number
    originals: Phoneme[]
    pxPerMs: number
    durationMs: number
  } | null>(null)
  const breathDragRef = useRef<{
    id: string
    mode: 'move' | 'resize-start' | 'resize-end'
    startX: number
    originalStart: number
    originalDuration: number
  } | null>(null)
  const automationPointDragRef = useRef<{ basePoint: EnvelopePoint; otherPoints: EnvelopePoint[] } | null>(null)
  const [phonemeReadout, setPhonemeReadout] = useState('')
  const [selectedBreathId, setSelectedBreathId] = useState<string | null>(null)
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null)
  const selectionDragRef = useRef<{ anchorTicks: number; startX: number; moved: boolean } | null>(null)
  const automationClipboardRef = useRef<AutomationClipboard | null>(null)
  const pasteSeqRef = useRef(0)
  const activePasteTargetRef = useRef({ projectId: props.project.id, trackId: props.track?.id || '', clipId: props.clipId || '', lane })
  activePasteTargetRef.current = { projectId: props.project.id, trackId: props.track?.id || '', clipId: props.clipId || '', lane }
  useEffect(() => {
    pasteSeqRef.current += 1
  }, [props.project.id, props.track?.id, props.clipId, lane])
  useEffect(() => () => {
    pasteSeqRef.current += 1
  }, [])
  const [, setAutomationClipboardVersion] = useState(0)
  const [automationClipboardError, setAutomationClipboardError] = useState('')
  const [globalOffsetPct, setGlobalOffsetPct] = useState(0)
  const prevGlobalPctRef = useRef(0)
  const globalDragStartPctRef = useRef(0)
  const globalDragStartSigRef = useRef('')
  const globalDragPendingCommitRef = useRef<{ sig: string; pct: number } | null>(null)
  const currentGlobalLaneSigRef = useRef('')
  const globalOffsetSigMapRef = useRef<Map<string, number>>(new Map())
  const expectedGlobalLaneSigRef = useRef<string | null>(null)
  const automationHoverRef = useRef(false)
  const globalPointerTxRef = useRef(false)
  const globalPointerCleanupRef = useRef<(() => void) | null>(null)
  const breathPointerTxRef = useRef(false)
  const breathPointerCleanupRef = useRef<(() => void) | null>(null)
  const canvasPointerTxRef = useRef(false)
  const beginTransactionRef = useRef(props.beginTransaction)
  beginTransactionRef.current = props.beginTransaction
  const endTransactionRef = useRef(props.endTransaction)
  endTransactionRef.current = props.endTransaction

  const commitPendingGlobalSig = () => {
    const pending = globalDragPendingCommitRef.current
    globalDragPendingCommitRef.current = null
    if (!pending) return
    expectedGlobalLaneSigRef.current = pending.sig
    globalOffsetSigMapRef.current.set(pending.sig, pending.pct)
  }

  const finishGlobalPointerTx = useCallback(() => {
    globalPointerCleanupRef.current?.()
    globalPointerCleanupRef.current = null
    if (globalPointerTxRef.current) {
      commitPendingGlobalSig()
      globalPointerTxRef.current = false
      endTransactionRef.current()
    } else {
      globalDragPendingCommitRef.current = null
    }
  }, [])

  const cancelGlobalPointerTx = useCallback((startValue?: number | React.SyntheticEvent) => {
    globalPointerCleanupRef.current?.()
    globalPointerCleanupRef.current = null
    globalDragPendingCommitRef.current = null
    const restored = typeof startValue === 'number' && Number.isFinite(startValue)
      ? Math.round(startValue)
      : globalDragStartPctRef.current
    setGlobalOffsetPct(restored)
    prevGlobalPctRef.current = restored
    expectedGlobalLaneSigRef.current = globalDragStartSigRef.current
    globalOffsetSigMapRef.current.set(globalDragStartSigRef.current, restored)
    if (globalPointerTxRef.current) {
      globalPointerTxRef.current = false
      ;(cancelTransactionRef.current ?? endTransactionRef.current)()
    }
  }, [])

  const startGlobalPointerTx = useCallback((event: React.PointerEvent) => {
    if (event.button !== 0) return
    if (laneLockedByFreeze) return
    finishGlobalPointerTx()
    globalDragStartPctRef.current = prevGlobalPctRef.current
    globalDragStartSigRef.current = currentGlobalLaneSigRef.current
    globalDragPendingCommitRef.current = null
    globalOffsetSigMapRef.current.set(currentGlobalLaneSigRef.current, prevGlobalPctRef.current)
    globalPointerTxRef.current = true
    beginTransactionRef.current()
    const onRelease = (native: Event) => {
      if (native.type === 'pointerup' && (native as PointerEvent).button !== 0) return
      if (native.type === 'pointercancel' || native.type === 'blur') {
        cancelGlobalPointerTx()
        return
      }
      finishGlobalPointerTx()
    }
    window.addEventListener('pointerup', onRelease)
    window.addEventListener('pointercancel', onRelease)
    window.addEventListener('blur', onRelease)
    globalPointerCleanupRef.current = () => {
      window.removeEventListener('pointerup', onRelease)
      window.removeEventListener('pointercancel', onRelease)
      window.removeEventListener('blur', onRelease)
    }
  }, [cancelGlobalPointerTx, finishGlobalPointerTx, laneLockedByFreeze])

  const finishBreathPointerTx = useCallback(() => {
    breathPointerCleanupRef.current?.()
    breathPointerCleanupRef.current = null
    if (breathPointerTxRef.current) {
      breathPointerTxRef.current = false
      endTransactionRef.current()
    }
  }, [])

  const cancelBreathPointerTx = useCallback(() => {
    breathPointerCleanupRef.current?.()
    breathPointerCleanupRef.current = null
    if (breathPointerTxRef.current) {
      breathPointerTxRef.current = false
      ;(cancelTransactionRef.current ?? endTransactionRef.current)()
    }
  }, [])

  const startBreathPointerTx = useCallback((event: React.PointerEvent) => {
    if (event.button !== 0) return
    if (laneLockedByFreeze) return
    finishBreathPointerTx()
    breathPointerTxRef.current = true
    beginTransactionRef.current()
    const onRelease = (native: Event) => {
      if (native.type === 'pointerup' && (native as PointerEvent).button !== 0) return
      if (native.type === 'pointercancel' || native.type === 'blur') {
        cancelBreathPointerTx()
        return
      }
      finishBreathPointerTx()
    }
    window.addEventListener('pointerup', onRelease)
    window.addEventListener('pointercancel', onRelease)
    window.addEventListener('blur', onRelease)
    breathPointerCleanupRef.current = () => {
      window.removeEventListener('pointerup', onRelease)
      window.removeEventListener('pointercancel', onRelease)
      window.removeEventListener('blur', onRelease)
    }
  }, [cancelBreathPointerTx, finishBreathPointerTx, laneLockedByFreeze])

  const cancelTransactionRef = useRef(props.cancelTransaction)
  cancelTransactionRef.current = props.cancelTransaction

  const cancelActiveCanvasDrag = useCallback((rollback = true) => {
    selectionDragRef.current = null
    const hadTx = canvasPointerTxRef.current || Boolean(phonemeDragRef.current || breathDragRef.current || automationPointDragRef.current || dragRef.current.drawing)
    canvasPointerTxRef.current = false
    phonemeDragRef.current = null
    breathDragRef.current = null
    automationPointDragRef.current = null
    dragRef.current.drawing = false
    dragRef.current.lineStart = undefined
    dragRef.current.lineEnd = undefined
    if (hadTx) (rollback && cancelTransactionRef.current ? cancelTransactionRef.current : endTransactionRef.current)()
    if (canvasRef.current) canvasRef.current.style.cursor = 'crosshair'
    drawRef.current()
  }, [])

  useEffect(() => () => finishGlobalPointerTx(), [finishGlobalPointerTx])

  useEffect(() => () => finishBreathPointerTx(), [finishBreathPointerTx])

  useEffect(() => () => cancelActiveCanvasDrag(), [cancelActiveCanvasDrag])

  useEffect(() => {
    finishGlobalPointerTx()
    finishBreathPointerTx()
    cancelActiveCanvasDrag()
  }, [props.project.id, props.track?.id, props.clipId, tab, lane, finishGlobalPointerTx, finishBreathPointerTx, cancelActiveCanvasDrag])

  const lanePointsSignature = (points: EnvelopePoint[]) => points
    .map(point => `${Math.round(point.ticks)}:${point.value.toFixed(6)}:${point.curve || 'linear'}:${point.absolute_pitch == null ? '' : point.absolute_pitch.toFixed(6)}`)
    .join('|')

  const currentGlobalLaneSig = props.track && tab !== 'breath'
    ? lanePointsSignature(vocalAutomationPointsForLane(props.track, props.clipId, lane))
    : ''
  currentGlobalLaneSigRef.current = currentGlobalLaneSig

  useEffect(() => {
    setGlobalOffsetPct(0)
    prevGlobalPctRef.current = 0
    globalDragStartPctRef.current = 0
    globalDragStartSigRef.current = currentGlobalLaneSig
    globalDragPendingCommitRef.current = null
    globalOffsetSigMapRef.current = new Map([[currentGlobalLaneSig, 0]])
    expectedGlobalLaneSigRef.current = currentGlobalLaneSig
  }, [props.project.id, props.track?.id, props.clipId, lane])

  useEffect(() => {
    if (globalPointerTxRef.current) return
    if (expectedGlobalLaneSigRef.current === null) {
      const restored = globalOffsetSigMapRef.current.get(currentGlobalLaneSig) ?? 0
      expectedGlobalLaneSigRef.current = currentGlobalLaneSig
      prevGlobalPctRef.current = restored
      setGlobalOffsetPct(restored)
      return
    }
    if (currentGlobalLaneSig === expectedGlobalLaneSigRef.current) return
    const restored = globalOffsetSigMapRef.current.get(currentGlobalLaneSig) ?? 0
    expectedGlobalLaneSigRef.current = currentGlobalLaneSig
    prevGlobalPctRef.current = restored
    setGlobalOffsetPct(restored)
  }, [currentGlobalLaneSig])

  useEffect(() => {
    setSelection(null)
    setSelectedBreathId(null)
    setAutomationClipboardError('')
  }, [props.project.id, props.track?.id, props.clipId])
  const ppq = props.project.ppq
  const snapGrid = gridStepTicks(props.timeline, ppq, false) ?? Math.max(1, Math.round(ppq / 4))
  const musicalSnapStep = gridStepTicks(props.timeline, ppq, true)
  const snapMusicalTicks = (ticks: number) => snapTicksToStep(ticks, musicalSnapStep)
  const trackLanguage = (props.track?.diffsinger_language || props.track?.language || '').trim().toLowerCase()
  const isDiffSingerTrack = Boolean(
    props.track && (
      props.track.vocal_engine === 'diffsinger'
      || (
        props.track.vocal_engine !== 'soulx'
        && (Boolean(props.track.diffsinger_voicebank_id) || ['ja', 'jp', 'japanese'].includes(trackLanguage))
      )
    ),
  )

  const xForTick = useCallback((ticks: number) => KEY_WIDTH + ((ticks - scrollTicksRef.current) / ppq) * props.timeline.pxPerBeat, [props.timeline.pxPerBeat, ppq])
  const tickForX = useCallback((x: number) => Math.max(0, Math.round(scrollTicksRef.current + ((x - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq)), [props.timeline.pxPerBeat, ppq])
  function laneRange(key: LaneKey = lane): [number, number] {
    if (key === 'pitch_cents') return [-600, 600]
    if (key === 'pan') return [-1, 1]
    if (key === 'volume') return [0, 2]
    return [0, 1]
  }
  const [minValue, maxValue] = laneRange()

  function pointsFor(track: Track, key: LaneKey): EnvelopePoint[] {
    return vocalAutomationPointsForLane(track, props.clipId, key)
  }

  function automationValueAt(points: EnvelopePoint[], ticks: number) {
    if (!points.length) {
      if (lane === 'pitch_cents') return 0
      if (lane === 'pan') return props.track?.pan ?? 0
      if (lane === 'volume') return props.track?.volume ?? 0.8
      return 0.5
    }
    const ordered = [...points].sort((a, b) => a.ticks - b.ticks)
    if (ticks <= ordered[0].ticks) return ordered[0].value
    if (ticks >= ordered[ordered.length - 1].ticks) return ordered[ordered.length - 1].value
    for (let index = 0; index < ordered.length - 1; index++) {
      const left = ordered[index]
      const right = ordered[index + 1]
      if (ticks >= left.ticks && ticks <= right.ticks) {
        if (left.curve === 'step') return ticks >= right.ticks ? right.value : left.value
        const ratio = (ticks - left.ticks) / Math.max(1e-9, right.ticks - left.ticks)
        return left.value + (right.value - left.value) * ratio
      }
    }
    return ordered[ordered.length - 1].value
  }

  function laneFallbackValue() {
    if (lane === 'pitch_cents') return 0
    if (lane === 'pan') return props.track?.pan ?? 0
    if (lane === 'volume') return props.track?.volume ?? 0.8
    return 0.5
  }

  function yForLaneValue(value: number, height: number) {
    const [minimum, maximum] = laneRange()
    if (minimum < 0) {
      const scale = Math.max(Math.abs(minimum), Math.abs(maximum))
      return height / 2 - (value / scale) * (height * 0.38)
    }
    return height - 18 - ((value - minimum) / Math.max(1e-9, maximum - minimum)) * (height - 42)
  }

  function automationPointHit(x: number, y: number, height: number) {
    if (!props.track || tab === 'breath') return null
    let best: { point: EnvelopePoint; distance: number } | null = null
    for (const point of pointsFor(props.track, lane)) {
      const px = xForTick(point.ticks)
      const py = yForLaneValue(point.value, height)
      const distance = Math.hypot(x - px, y - py)
      if (distance <= 8 && (!best || distance < best.distance)) best = { point, distance }
    }
    return best
  }

  function noteDurationMs(note: Note) {
    return Math.max(1, tickDurationSeconds(props.project, note.start_ticks, note.duration_ticks) * 1000)
  }

  function noteLayout(note: Note) {
    const x = xForTick(note.start_ticks)
    const w = Math.max(14, (note.duration_ticks / ppq) * props.timeline.pxPerBeat)
    return { x, w, durationMs: noteDurationMs(note), pxPerMs: w / noteDurationMs(note) }
  }

  function breathHit(x: number, y: number) {
    if (!props.track || y < 28 || y > 68) return null
    for (let index = props.track.breaths.length - 1; index >= 0; index--) {
      const breath = props.track.breaths[index]
      const bx = xForTick(breath.start_ticks)
      const bw = Math.max(10, (breath.duration_ticks / ppq) * props.timeline.pxPerBeat)
      if (x < bx || x > bx + bw) continue
      const edgeDistance = Math.min(Math.abs(x - bx), Math.abs(x - (bx + bw)))
      return {
        breath,
        mode: edgeDistance <= 5 ? (Math.abs(x - bx) < Math.abs(x - (bx + bw)) ? 'resize-start' as const : 'resize-end' as const) : 'move' as const,
      }
    }
    return null
  }

  function phonemeBoundaryHit(x: number, y: number) {
    if (!props.track || y < 82 || y > 112) return null
    let best: { note: Note; edge: 'start' | 'between' | 'end'; index: number; boundaryMs: number; distance: number } | null = null
    for (const note of props.track.notes) {
      if (note.phonemes.length < 1) continue
      const layout = noteLayout(note)
      const candidates: { edge: 'start' | 'between' | 'end'; index: number; boundaryMs: number }[] = []
      const first = note.phonemes[0]
      const last = note.phonemes[note.phonemes.length - 1]
      candidates.push({ edge: 'start', index: 0, boundaryMs: first.start_ms })
      for (let index = 0; index < note.phonemes.length - 1; index++) {
        candidates.push({ edge: 'between', index, boundaryMs: note.phonemes[index].start_ms + note.phonemes[index].duration_ms })
      }
      candidates.push({ edge: 'end', index: note.phonemes.length - 1, boundaryMs: last.start_ms + last.duration_ms })
      for (const candidate of candidates) {
        const next = note.phonemes[candidate.index + 1]
        const anchoredVowelBoundary = !isDiffSingerTrack && (
          candidate.edge === 'start'
            ? first.is_vowel && Math.abs(first.start_ms) < 0.75
            : candidate.edge === 'between' && next?.is_vowel && Math.abs(next.start_ms) < 0.75
        )
        if (anchoredVowelBoundary) continue
        const bx = layout.x + candidate.boundaryMs * layout.pxPerMs
        const distance = Math.abs(bx - x)
        if (distance <= 7 && (!best || distance < best.distance)) {
          best = { note, edge: candidate.edge, index: candidate.index, boundaryMs: candidate.boundaryMs, distance }
        }
      }
    }
    return best
  }

  function upsertPoint(points: EnvelopePoint[], point: EnvelopePoint) {
    const existing = points.findIndex(p => Math.abs(p.ticks - point.ticks) < 20)
    if (existing >= 0) {
      const prev = points[existing]
      const merged: EnvelopePoint = { ...point }
      if (merged.voiced === undefined && prev.voiced != null) merged.voiced = prev.voiced
      if (merged.absolute_pitch === undefined && prev.absolute_pitch != null) {
        if (lane === 'pitch_cents') {
          const deltaCents = (merged.value ?? 0) - (prev.value ?? 0)
          merged.absolute_pitch = Math.max(0, Math.min(127, prev.absolute_pitch + deltaCents / 100))
          merged.value = prev.value
        } else {
          merged.absolute_pitch = prev.absolute_pitch
        }
      }
      points[existing] = merged
    } else {
      points.push(point)
    }
    points.sort((a, b) => a.ticks - b.ticks)
  }

  function writeLanePoint(tick: number, value: number, erase = false) {
    if (!props.track) return
    const trackId = props.track.id
    props.updateProject(project => {
      const track = project.tracks.find(t => t.id === trackId)
      if (!track) return
      const points = clonePoints(pointsFor(track, lane))
      const bounds = vocalClipAutomationBounds(track, props.clipId, lane)
      const boundedTick = bounds ? Math.max(bounds.start, Math.min(bounds.end, Math.round(tick))) : Math.round(tick)
      if (erase) {
        const eraseToleranceTicks = Math.max(35, Math.ceil((10 / Math.max(1, props.timeline.pxPerBeat)) * ppq))
        let bestIndex = -1
        let bestDistance = Infinity
        for (let idx = 0; idx < points.length; idx++) {
          const distance = Math.abs(points[idx].ticks - boundedTick)
          if (distance <= eraseToleranceTicks && distance < bestDistance) {
            bestDistance = distance
            bestIndex = idx
          }
        }
        if (bestIndex >= 0) points.splice(bestIndex, 1)
      } else {
        upsertPoint(points, { ticks: boundedTick, value, curve: 'linear' })
      }
      writeVocalAutomationLanePoints(track, props.clipId, lane, points)
    }, true)
  }

  function writeLineSegment(startTick: number, startValue: number, endTick: number, endValue: number) {
    if (!props.track) return
    const trackId = props.track.id
    const sTick = Math.round(startTick)
    const eTick = Math.round(endTick)
    const lo = Math.min(sTick, eTick)
    const hi = Math.max(sTick, eTick)
    props.updateProject(project => {
      const track = project.tracks.find(t => t.id === trackId)
      if (!track) return
      const bounds = vocalClipAutomationBounds(track, props.clipId, lane)
      const clampTick = (t: number) => (bounds ? Math.max(bounds.start, Math.min(bounds.end, t)) : t)
      const csTick = clampTick(sTick)
      const ceTick = clampTick(eTick)
      const clo = Math.min(csTick, ceTick)
      const chi = Math.max(csTick, ceTick)
      const existing = clonePoints(pointsFor(track, lane))
      if (clo === chi) {
        upsertPoint(existing, { ticks: clo, value: endValue, curve: 'linear' })
        writeVocalAutomationLanePoints(track, props.clipId, lane, existing)
        return
      }
      const filtered = existing.filter(point => point.ticks < clo || point.ticks > chi)
      filtered.push(
        { ticks: csTick, value: startValue, curve: 'linear' },
        { ticks: ceTick, value: endValue, curve: 'linear' },
      )
      filtered.sort((a, b) => a.ticks - b.ticks)
      writeVocalAutomationLanePoints(track, props.clipId, lane, filtered)
    }, true)
  }

  function getCssZoom(): number {
    if (typeof document === 'undefined') return 1
    const raw = Number.parseFloat(document.documentElement.style.zoom || '1')
    return Number.isFinite(raw) && raw > 0.1 ? raw : 1
  }

  useEffect(() => {
    if (props.collapsed) {
      wrapSizeRef.current = { width: 0, height: 0 }
      return
    }
    const canvas = canvasRef.current
    const parent = canvas?.parentElement
    if (!canvas || !parent) return
    const syncSize = () => {
      const cssZoom = getCssZoom()
      const rect = parent.getBoundingClientRect()
      const width = parent.clientWidth > 0 ? parent.clientWidth : rect.width / cssZoom
      const height = parent.clientHeight > 0 ? parent.clientHeight : rect.height / cssZoom
      if (width !== wrapSizeRef.current.width || height !== wrapSizeRef.current.height) {
        wrapSizeRef.current = { width, height }
        setWrapResizeVersion(version => version + 1)
      }
    }
    syncSize()
    const observer = new ResizeObserver(syncSize)
    observer.observe(parent)
    return () => observer.disconnect()
  }, [props.collapsed])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const parent = canvas.parentElement!
    const draw = () => {
      const cssZoom = getCssZoom()
      const cached = wrapSizeRef.current
      const fallbackRect = cached.width > 0 && cached.height > 0 ? null : parent.getBoundingClientRect()
      const width = cached.width > 0 ? cached.width : (parent.clientWidth > 0 ? parent.clientWidth : (fallbackRect ? fallbackRect.width / cssZoom : 0))
      const height = cached.height > 0 ? cached.height : (parent.clientHeight > 0 ? parent.clientHeight : (fallbackRect ? fallbackRect.height / cssZoom : 0))
      if (cached.width <= 0 || cached.height <= 0) wrapSizeRef.current = { width, height }
      const dpr = window.devicePixelRatio || 1
      const scale = dpr * cssZoom
      const pixelWidth = Math.max(1, Math.floor(width * scale))
      const pixelHeight = Math.max(1, Math.floor(height * scale))
      if (canvas.width !== pixelWidth) canvas.width = pixelWidth
      if (canvas.height !== pixelHeight) canvas.height = pixelHeight
      if (canvas.style.width !== `${width}px`) canvas.style.width = `${width}px`
      if (canvas.style.height !== `${height}px`) canvas.style.height = `${height}px`
      const ctx = canvas.getContext('2d')
      if (!ctx) return
      ctx.save()
      ctx.scale(scale, scale)
      ctx.fillStyle = '#0b111b'
      ctx.fillRect(0, 0, width, height)
      const liveScroll = scrollTicksRef.current
      const barTicks = musicalBarTicks(props.project, liveScroll)
      const endTick = liveScroll + ((width - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq + barTicks
      const firstTick = Math.floor(liveScroll / snapGrid) * snapGrid
      const barXs: number[] = []
      const beatXs: number[] = []
      const subXs: number[] = []
      for (let t = firstTick; t < endTick; t += snapGrid) {
        const x = Math.floor(xForTick(t)) + 0.5
        if (isMeasureStart(props.project, t)) barXs.push(x)
        else if (isBeatStart(props.project, t)) beatXs.push(x)
        else subXs.push(x)
      }
      if (subXs.length) {
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.02)'
        ctx.beginPath()
        for (const x of subXs) { ctx.moveTo(x, 0); ctx.lineTo(x, height) }
        ctx.stroke()
      }
      if (beatXs.length) {
        ctx.setLineDash([2, 3])
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.045)'
        ctx.beginPath()
        for (const x of beatXs) { ctx.moveTo(x, 0); ctx.lineTo(x, height) }
        ctx.stroke()
        ctx.setLineDash([])
      }
      if (barXs.length) {
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.09)'
        ctx.beginPath()
        for (const x of barXs) { ctx.moveTo(x, 0); ctx.lineTo(x, height) }
        ctx.stroke()
      }
      ctx.fillStyle = '#0e1623'
      ctx.fillRect(0, 0, KEY_WIDTH, height)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'
      ctx.beginPath(); ctx.moveTo(KEY_WIDTH - .5, 0); ctx.lineTo(KEY_WIDTH - .5, height); ctx.stroke()

      if (!props.track) {
        ctx.fillStyle = '#7c8392'; ctx.font = '12px Inter, system-ui, sans-serif'; ctx.fillText(t('Select a vocal track'), 76, 28)
        ctx.restore(); return
      }

      ctx.beginPath()
      ctx.rect(KEY_WIDTH, 0, Math.max(0, width - KEY_WIDTH), height)
      ctx.clip()

      if (tab === 'breath') {
        ctx.fillStyle = '#9ba1ae'; ctx.font = '600 10px Inter, system-ui, sans-serif'; ctx.fillText(t('Breath & Phoneme'), 76, 18)
        for (const breath of props.track.breaths) {
          const x = xForTick(breath.start_ticks)
          const w = Math.max(10, (breath.duration_ticks / ppq) * props.timeline.pxPerBeat)
          const intensity = Math.max(0, Math.min(2, breath.intensity ?? 1))
          const timbre = breath.timbre || 'natural'
          const color = timbre === 'soft' ? '96, 181, 255' : timbre === 'strong' ? '255, 143, 90' : '124, 77, 255'
          const selected = selectedBreathId === breath.id
          ctx.fillStyle = `rgba(${color}, ${0.42 + intensity * 0.18})`
          ctx.beginPath(); ctx.roundRect(x, 34, w, 28, 4); ctx.fill()
          if (selected) {
            ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5
            ctx.beginPath(); ctx.roundRect(x + 0.5, 34.5, w - 1, 27, 4); ctx.stroke()
            ctx.lineWidth = 1
          }
          const meterHeight = Math.max(2, intensity * 8)
          ctx.fillStyle = '#ffffffcc'; ctx.fillRect(x + w - 3, 57 - meterHeight, 2, meterHeight)
          ctx.fillStyle = 'white'; ctx.font = '10px Inter'
          if (w > 34) ctx.fillText(`BR ${Math.round(intensity * 100)}%`, x + 5, 52)
          else ctx.fillText('BR.', x + 4, 52)
        }
        const y = 82
        for (const note of props.track.notes) {
          const layout = noteLayout(note)
          const { x, w } = layout
          if (x > width || x + w < KEY_WIDTH) continue
          ctx.strokeStyle = '#3d465f'; ctx.strokeRect(x, y, w, 30)
          if (note.phonemes.length) {
            for (const ph of note.phonemes) {
              const px = x + ph.start_ms * layout.pxPerMs
              const pw = Math.max(2, ph.duration_ms * layout.pxPerMs)
              ctx.fillStyle = ph.is_vowel ? '#2f9e7a88' : '#4d8bd888'
              ctx.fillRect(px, y, pw, 30)
              ctx.fillStyle = '#eaf2ff'; ctx.font = '9px Inter'
              if (pw > 9) ctx.fillText(ph.symbol, px + 2, y + 18)
            }
            const first = note.phonemes[0]
            const last = note.phonemes[note.phonemes.length - 1]
            const outer = [
              { ms: first.start_ms, locked: !isDiffSingerTrack && first.is_vowel && Math.abs(first.start_ms) < 0.75 },
              { ms: last.start_ms + last.duration_ms, locked: false },
            ]
            for (const edge of outer) {
              const ex = x + edge.ms * layout.pxPerMs
              ctx.strokeStyle = edge.locked ? '#ffffffdd' : '#d8e7ff99'
              ctx.lineWidth = edge.locked ? 1.5 : 1
              ctx.beginPath(); ctx.moveTo(ex, y); ctx.lineTo(ex, y + 30); ctx.stroke()
              if (!edge.locked) {
                ctx.fillStyle = '#eaf2ffcc'
                ctx.fillRect(ex - 1.5, y + 25, 3, 5)
              }
            }
            for (let index = 0; index < note.phonemes.length - 1; index++) {
              const left = note.phonemes[index]
              const right = note.phonemes[index + 1]
              const boundaryMs = left.start_ms + left.duration_ms
              const bx = x + boundaryMs * layout.pxPerMs
              const locked = !isDiffSingerTrack && right.is_vowel && Math.abs(right.start_ms) < 0.75
              ctx.strokeStyle = locked ? '#ffffffdd' : '#d8e7ff99'
              ctx.lineWidth = locked ? 1.5 : 1
              ctx.beginPath(); ctx.moveTo(bx, y); ctx.lineTo(bx, y + 30); ctx.stroke()
              if (!locked) {
                ctx.fillStyle = '#eaf2ffcc'
                ctx.fillRect(bx - 1.5, y + 25, 3, 5)
              }
            }
          } else {
            ctx.fillStyle = '#7f89a8'; ctx.font = '9px Inter'; ctx.fillText(note.lyric ? t('phonemes generated on validate/render') : t('no lyric'), x + 3, y + 18)
          }
        }
      } else {
        const trackColor = props.track.color || '#0099d6'
        const points = pointsFor(props.track, lane)
        if (selection && selection.end > selection.start) {
          const sx = xForTick(selection.start)
          const ex = xForTick(selection.end)
          ctx.fillStyle = 'rgba(0, 200, 255, 0.16)'
          ctx.fillRect(sx, 0, ex - sx, height)
          ctx.strokeStyle = 'rgba(0, 245, 255, 0.72)'
          ctx.beginPath(); ctx.moveTo(sx, 0); ctx.lineTo(sx, height); ctx.moveTo(ex, 0); ctx.lineTo(ex, height); ctx.stroke()
        }
        const neutral = yForLaneValue(laneFallbackValue(), height)
        ctx.strokeStyle = 'rgba(232, 243, 255, 0.14)'; ctx.setLineDash([3, 4]); ctx.beginPath(); ctx.moveTo(KEY_WIDTH, neutral); ctx.lineTo(width, neutral); ctx.stroke(); ctx.setLineDash([])
        ctx.fillStyle = '#9db3cc'
        ctx.font = '600 9px ui-monospace, Consolas, monospace'
        if (minValue < 0) {
          ctx.fillText(lane === 'pitch_cents' ? '+600¢' : t('R'), KEY_WIDTH + 8, 13)
          ctx.fillText(lane === 'pitch_cents' ? '0¢' : t('C'), KEY_WIDTH + 8, Math.max(24, neutral - 4))
          ctx.fillText(lane === 'pitch_cents' ? '-600¢' : t('L'), KEY_WIDTH + 8, height - 6)
        } else {
          ctx.fillText('+100%', KEY_WIDTH + 8, 13)
          ctx.fillText('0%', KEY_WIDTH + 8, Math.min(height - 16, Math.max(24, neutral - 4)))
          ctx.fillText('-100%', KEY_WIDTH + 8, height - 6)
        }
        if (!points.length) {
          ctx.fillStyle = '#6f85a3'
          ctx.font = '10.5px Inter, system-ui, sans-serif'
          const autoY = Math.max(22, Math.min(height - 14, neutral - 4))
          ctx.fillText(t('AUTO'), KEY_WIDTH + 56, autoY)
        }
        const yForValue = (value: number) => yForLaneValue(value, height)
        const ordered = [...points].sort((a, b) => a.ticks - b.ticks)
        if (ordered.length >= 2) {
          const floorY = minValue < 0 ? neutral : height - 10
          const areaGrad = ctx.createLinearGradient(0, 12, 0, height - 8)
          areaGrad.addColorStop(0, colorAlpha(trackColor, 0.42))
          areaGrad.addColorStop(0.65, colorAlpha(trackColor, 0.22))
          areaGrad.addColorStop(1, colorAlpha(trackColor, 0.04))
          ctx.fillStyle = areaGrad
          ctx.beginPath()
          ctx.moveTo(xForTick(ordered[0].ticks), floorY)
          ordered.forEach((p, i) => {
            const x = xForTick(p.ticks)
            const y = yForValue(p.value)
            if (i === 0) {
              ctx.lineTo(x, y)
              return
            }
            const previous = ordered[i - 1]
            if (previous.curve === 'step') ctx.lineTo(x, yForValue(previous.value))
            ctx.lineTo(x, y)
          })
          ctx.lineTo(xForTick(ordered[ordered.length - 1].ticks), floorY)
          ctx.closePath()
          ctx.fill()
        }
        ctx.strokeStyle = trackColor
        ctx.lineWidth = 1.8
        ctx.beginPath()
        ordered.forEach((p, i) => {
          const x = xForTick(p.ticks)
          const y = yForValue(p.value)
          if (i === 0) {
            ctx.moveTo(x, y)
            return
          }
          const previous = ordered[i - 1]
          if (previous.curve === 'step') ctx.lineTo(x, yForValue(previous.value))
          ctx.lineTo(x, y)
        })
        ctx.stroke()
        ctx.lineWidth = 1
        for (const p of ordered) {
          ctx.fillStyle = '#ffffff'
          ctx.strokeStyle = trackColor
          ctx.lineWidth = 1.2
          ctx.beginPath(); ctx.arc(xForTick(p.ticks), yForValue(p.value), 3, 0, Math.PI * 2); ctx.fill(); ctx.stroke()
        }
        ctx.lineWidth = 1
        if (dragRef.current.drawing && tool === 'line' && dragRef.current.lineStart && dragRef.current.lineEnd) {
          const sx = xForTick(dragRef.current.lineStart.ticks)
          const sy = yForValue(dragRef.current.lineStart.value)
          const ex = xForTick(dragRef.current.lineEnd.ticks)
          const ey = yForValue(dragRef.current.lineEnd.value)
          ctx.save()
          ctx.strokeStyle = trackColor
          ctx.lineWidth = 2
          ctx.setLineDash([4, 3])
          ctx.beginPath()
          ctx.moveTo(sx, sy)
          ctx.lineTo(ex, ey)
          ctx.stroke()
          ctx.setLineDash([])
          ctx.fillStyle = '#ffffff'
          for (const [px, py] of [[sx, sy], [ex, ey]]) {
            ctx.beginPath()
            ctx.arc(px, py, 3.5, 0, Math.PI * 2)
            ctx.fill()
            ctx.stroke()
          }
          ctx.restore()
        }
      }
      ctx.restore()
    }
    drawRef.current = draw
    draw()
  }, [props.project, props.track, props.timeline.pxPerBeat, snapGrid, props.clipId, props.collapsed, tab, lane, ppq, xForTick, selectedBreathId, selection, wrapResizeVersion, locale, t])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  const phonemeReadoutTimerRef = useRef<number | null>(null)
  const updatePhonemeReadout = useCallback((text: string) => {
    if (phonemeReadoutTimerRef.current !== null) {
      window.clearTimeout(phonemeReadoutTimerRef.current)
      phonemeReadoutTimerRef.current = null
    }
    setPhonemeReadout(text)
  }, [])
  const scheduleClearPhonemeReadout = useCallback((ms = 1600) => {
    if (phonemeReadoutTimerRef.current !== null) {
      window.clearTimeout(phonemeReadoutTimerRef.current)
      phonemeReadoutTimerRef.current = null
    }
    phonemeReadoutTimerRef.current = window.setTimeout(() => {
      phonemeReadoutTimerRef.current = null
      setPhonemeReadout('')
    }, ms)
  }, [])
  useEffect(() => () => {
    if (phonemeReadoutTimerRef.current !== null) window.clearTimeout(phonemeReadoutTimerRef.current)
  }, [])

  useEffect(() => {
    return subscribeTimelineScroll((nextScroll, sourceId) => {
      if (sourceId && sourceId !== 'automation') return
      scrollTicksRef.current = nextScroll
      drawRef.current()
    })
  }, [])

  function pointer(event: React.PointerEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    const cssZoom = getCssZoom()
    return {
      x: (event.clientX - rect.left) / cssZoom,
      y: (event.clientY - rect.top) / cssZoom,
      height: rect.height / cssZoom,
    }
  }

  function valueForY(y: number, height: number) {
    const [minimum, maximum] = laneRange()
    let value: number
    if (minimum < 0) {
      const scale = Math.max(Math.abs(minimum), Math.abs(maximum))
      value = ((height / 2 - y) / (height * 0.38)) * scale
    } else {
      value = minimum + ((height - 18 - y) / (height - 42)) * (maximum - minimum)
    }
    return Math.max(minimum, Math.min(maximum, value))
  }

  function onPointerDown(event: React.PointerEvent) {
    if (!props.track) return
    const pos = pointer(event)
    if (pos.x < KEY_WIDTH) return
    if (canvasPointerTxRef.current || selectionDragRef.current || phonemeDragRef.current || breathDragRef.current || automationPointDragRef.current || dragRef.current.drawing) return
    const tick = tickForX(pos.x)
    if (tab !== 'breath' && event.button === 0 && event.shiftKey) {
      selectionDragRef.current = { anchorTicks: tick, startX: pos.x, moved: false }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    if (laneLockedByFreeze) {
      if (tab === 'breath' && event.button === 0) {
        const hit = breathHit(pos.x, pos.y)
        if (hit) {
          setSelectedBreathId(hit.breath.id)
          return
        }
      }
      setAutomationClipboardError(frozenLaneMessage())
      return
    }
    canvasPointerTxRef.current = true
    props.beginTransaction()
    if (tab === 'breath') {
      const boundaryHit = event.button === 0 ? phonemeBoundaryHit(pos.x, pos.y) : null
      if (boundaryHit) {
        const layout = noteLayout(boundaryHit.note)
        phonemeDragRef.current = {
          noteId: boundaryHit.note.id,
          edge: boundaryHit.edge,
          index: boundaryHit.index,
          startX: pos.x,
          originalBoundary: boundaryHit.boundaryMs,
          originals: JSON.parse(JSON.stringify(boundaryHit.note.phonemes)),
          pxPerMs: layout.pxPerMs,
          durationMs: layout.durationMs,
        }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      const hit = breathHit(pos.x, pos.y)
      if (hit && event.button === 2) {
        props.updateProject(project => {
          const track = project.tracks.find(t => t.id === props.track!.id)
          if (track) track.breaths = track.breaths.filter(item => item.id !== hit.breath.id)
        }, true)
        if (selectedBreathId === hit.breath.id) setSelectedBreathId(null)
        canvasPointerTxRef.current = false
        props.endTransaction()
        return
      }
      if (hit && event.button === 0) {
        setSelectedBreathId(hit.breath.id)
        breathDragRef.current = {
          id: hit.breath.id,
          mode: hit.mode,
          startX: pos.x,
          originalStart: hit.breath.start_ticks,
          originalDuration: hit.breath.duration_ticks,
        }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      if (event.button === 0 && pos.y > 28 && pos.y < 68) {
        const id = `br_${crypto.randomUUID().slice(0, 8)}`
        props.updateProject(project => {
          const track = project.tracks.find(t => t.id === props.track!.id)
          track?.breaths.push({ id, start_ticks: tick, duration_ticks: ppq / 4, intensity: 1, timbre: 'natural' })
        }, true)
        setSelectedBreathId(id)
      }
      canvasPointerTxRef.current = false
      props.endTransaction()
      return
    }
    const pointHit = automationPointHit(pos.x, pos.y, pos.height)
    if (pointHit && event.button === 2) {
      const target = pointHit.point
      props.updateProject(project => {
        const track = project.tracks.find(t => t.id === props.track!.id)
        if (!track) return
        writeVocalAutomationLanePoints(track, props.clipId, lane, clonePoints(pointsFor(track, lane)).filter(point => !(point.ticks === target.ticks && point.value === target.value)))
      }, true)
      canvasPointerTxRef.current = false
      props.endTransaction()
      return
    }
    if (pointHit && event.button === 0 && tool === 'brush') {
      const snapshot = clonePoints(pointsFor(props.track, lane))
      const idx = snapshot.findIndex(pt => pt.ticks === pointHit.point.ticks && pt.value === pointHit.point.value)
      const basePoint = idx >= 0 ? { ...snapshot[idx] } : { ...pointHit.point }
      const otherPoints = idx >= 0
        ? snapshot.filter((_, candidate) => candidate !== idx)
        : snapshot.filter(pt => pt.ticks !== pointHit.point.ticks || pt.value !== pointHit.point.value)
      automationPointDragRef.current = { basePoint, otherPoints }
      canvasRef.current?.setPointerCapture(event.pointerId)
      if (canvasRef.current) canvasRef.current.style.cursor = 'grabbing'
      return
    }
    if (event.button !== 0) {
      canvasPointerTxRef.current = false
      props.endTransaction()
      return
    }
    const value = valueForY(pos.y, pos.height)
    dragRef.current = { drawing: true, startTick: tick, startValue: value, lineStart: { ticks: tick, value, curve: 'linear' }, lineEnd: tool === 'line' ? { ticks: tick, value } : undefined }
    if (tool === 'line') drawRef.current()
    else writeLanePoint(tick, value, tool === 'erase')
    canvasRef.current?.setPointerCapture(event.pointerId)
  }

  function onPointerMove(event: React.PointerEvent) {
    const pos = pointer(event)
    const selectionDrag = selectionDragRef.current
    if (selectionDrag) {
      if (Math.abs(pos.x - selectionDrag.startX) > 3) {
        selectionDrag.moved = true
        const grid = musicalSnapStep ?? 1
        const snapSelectionTick = snapMusicalTicks
        const current = snapSelectionTick(tickForX(pos.x))
        const anchor = snapSelectionTick(selectionDrag.anchorTicks)
        const start = Math.min(anchor, current)
        const end = Math.max(anchor, current)
        if (end - start >= grid) setSelection({ start, end })
      }
      return
    }
    const phonemeDrag = phonemeDragRef.current
    if (phonemeDrag) {
      const deltaMs = (pos.x - phonemeDrag.startX) / phonemeDrag.pxPerMs
      const minimum = 8
      props.updateProject(project => {
        const note = project.tracks.find(t => t.id === props.track?.id)?.notes.find(item => item.id === phonemeDrag.noteId)
        if (!note) return
        const phonemes: Phoneme[] = JSON.parse(JSON.stringify(phonemeDrag.originals))
        const touched: Phoneme[] = []
        if (phonemeDrag.edge === 'between') {
          const left = phonemes[phonemeDrag.index]
          const right = phonemes[phonemeDrag.index + 1]
          if (!left || !right) return
          const rightEnd = right.start_ms + right.duration_ms
          const pairSpan = Math.max(0, rightEnd - left.start_ms)
          const effectiveMin = Math.min(minimum, pairSpan / 2)
          const boundary = Math.max(left.start_ms + effectiveMin, Math.min(rightEnd - effectiveMin, phonemeDrag.originalBoundary + deltaMs))
          left.duration_ms = boundary - left.start_ms
          right.start_ms = boundary
          right.duration_ms = rightEnd - boundary
          touched.push(left, right)
          updatePhonemeReadout(`${left.symbol}/${right.symbol} ${Math.round(boundary)} ms`)
        } else if (phonemeDrag.edge === 'start') {
          const first = phonemes[0]
          if (!first) return
          const fixedEnd = first.start_ms + first.duration_ms
          const lower = first.is_vowel && !isDiffSingerTrack ? 0 : !isDiffSingerTrack ? -90 : -120
          const rawUpper = isDiffSingerTrack ? fixedEnd - minimum : first.is_vowel ? 0 : Math.max(-90, Math.min(-40, fixedEnd - minimum))
          const effectiveUpper = Math.min(fixedEnd, Math.max(lower, rawUpper))
          const effectiveLower = Math.min(lower, effectiveUpper)
          const start = Math.max(effectiveLower, Math.min(effectiveUpper, phonemeDrag.originalBoundary + deltaMs))
          first.start_ms = start
          first.duration_ms = fixedEnd - start
          touched.push(first)
          updatePhonemeReadout(t('{symbol} onset {ms} ms', { symbol: first.symbol, ms: Math.round(start) }))
        } else {
          const last = phonemes[phonemeDrag.index]
          if (!last) return
          const maxEnd = Math.max(last.start_ms, phonemeDrag.durationMs)
          const minEnd = Math.min(maxEnd, last.start_ms + minimum)
          const end = Math.max(minEnd, Math.min(maxEnd, phonemeDrag.originalBoundary + deltaMs))
          last.duration_ms = end - last.start_ms
          touched.push(last)
          updatePhonemeReadout(t('{symbol} end {ms} ms', { symbol: last.symbol, ms: Math.round(end) }))
        }
        for (const p of touched) p.locked = true
        note.phonemes = phonemes
      }, true)
      return
    }
    if (tab === 'breath') {
      const breathDrag = breathDragRef.current
      if (breathDrag) {
        const deltaTicks = ((pos.x - breathDrag.startX) / props.timeline.pxPerBeat) * ppq
        const grid = musicalSnapStep ?? 1
        const snap = snapMusicalTicks
        props.updateProject(project => {
          const track = project.tracks.find(t => t.id === props.track?.id)
          const breath = track?.breaths.find(item => item.id === breathDrag.id)
          if (!breath) return
          const originalEnd = breathDrag.originalStart + breathDrag.originalDuration
          if (breathDrag.mode === 'move') {
            breath.start_ticks = snap(breathDrag.originalStart + deltaTicks)
          } else if (breathDrag.mode === 'resize-start') {
            const maxStart = Math.max(0, originalEnd - grid)
            breath.start_ticks = Math.max(0, Math.min(snap(breathDrag.originalStart + deltaTicks), maxStart))
            breath.duration_ticks = Math.max(grid, originalEnd - breath.start_ticks)
          } else {
            breath.duration_ticks = Math.max(grid, snap(breathDrag.originalDuration + deltaTicks))
          }
        }, true)
        if (canvasRef.current) canvasRef.current.style.cursor = breathDrag.mode === 'move' ? 'grabbing' : 'col-resize'
        return
      }
      const hit = breathHit(pos.x, pos.y)
      if (canvasRef.current) {
        canvasRef.current.style.cursor = hit ? (hit.mode === 'move' ? 'grab' : 'col-resize') : phonemeBoundaryHit(pos.x, pos.y) ? 'col-resize' : 'default'
      }
      return
    }
    const pointDrag = automationPointDragRef.current
    if (pointDrag) {
      const rawNextTicks = snapMusicalTicks(tickForX(pos.x))
      const nextValue = valueForY(pos.y, pos.height)
      props.updateProject(project => {
        const track = project.tracks.find(t => t.id === props.track?.id)
        if (!track) return
        const bounds = vocalClipAutomationBounds(track, props.clipId, lane)
        let nextTicks = bounds ? Math.max(bounds.start, Math.min(bounds.end, rawNextTicks)) : rawNextTicks
        const occupied = new Set(pointDrag.otherPoints.map(point => point.ticks))
        if (occupied.has(nextTicks)) {
          const upper = bounds ? bounds.end : Number.MAX_SAFE_INTEGER
          const lower = bounds ? bounds.start : 0
          let resolved: number | null = null
          for (let offset = 1; offset <= 4096; offset++) {
            if (nextTicks + offset <= upper && !occupied.has(nextTicks + offset)) {
              resolved = nextTicks + offset
              break
            }
            if (nextTicks - offset >= lower && !occupied.has(nextTicks - offset)) {
              resolved = nextTicks - offset
              break
            }
          }
          nextTicks = resolved !== null ? resolved : pointDrag.basePoint.ticks
        }
        const hasAbsAnchor = lane === 'pitch_cents' && pointDrag.basePoint.absolute_pitch != null
        const movedPoint: EnvelopePoint = hasAbsAnchor
          ? {
              ...pointDrag.basePoint,
              ticks: nextTicks,
              value: pointDrag.basePoint.value,
              absolute_pitch: Math.max(
                0,
                Math.min(127, (pointDrag.basePoint.absolute_pitch as number) + (nextValue - pointDrag.basePoint.value) / 100),
              ),
            }
          : {
              ...pointDrag.basePoint,
              ticks: nextTicks,
              value: nextValue,
            }
        const merged = [
          ...clonePoints(pointDrag.otherPoints).filter(point => point.ticks !== nextTicks),
          movedPoint,
        ].sort((a, b) => a.ticks - b.ticks)
        writeVocalAutomationLanePoints(track, props.clipId, lane, merged)
      }, true)
      return
    }
    if (!dragRef.current.drawing) {
      const hit = automationPointHit(pos.x, pos.y, pos.height)
      if (canvasRef.current) canvasRef.current.style.cursor = hit ? 'grab' : 'crosshair'
      return
    }
    if (tool === 'line') {
      dragRef.current.lineEnd = { ticks: tickForX(pos.x), value: valueForY(pos.y, pos.height) }
      drawRef.current()
      return
    }
    writeLanePoint(tickForX(pos.x), valueForY(pos.y, pos.height), tool === 'erase')
  }

  function onPointerUp(event: React.PointerEvent) {
    if (event.button !== 0) {
      const hasActiveDrag = Boolean(
        selectionDragRef.current
        || phonemeDragRef.current
        || breathDragRef.current
        || automationPointDragRef.current
        || dragRef.current.drawing,
      )
      if (!hasActiveDrag && event.buttons === 0) releasePointerCaptureSafe(event.pointerId)
      return
    }
    if (selectionDragRef.current) {
      if (!selectionDragRef.current.moved) setSelection(null)
      selectionDragRef.current = null
      releasePointerCaptureSafe(event.pointerId)
      return
    }
    if (phonemeDragRef.current) {
      phonemeDragRef.current = null
      canvasPointerTxRef.current = false
      props.endTransaction()
      scheduleClearPhonemeReadout(1600)
    }
    if (breathDragRef.current) {
      breathDragRef.current = null
      canvasPointerTxRef.current = false
      props.endTransaction()
    }
    if (automationPointDragRef.current) {
      automationPointDragRef.current = null
      canvasPointerTxRef.current = false
      props.endTransaction()
      if (canvasRef.current) canvasRef.current.style.cursor = 'grab'
      releasePointerCaptureSafe(event.pointerId)
      return
    }
    if (dragRef.current.drawing && tool === 'line' && dragRef.current.lineStart) {
      const pos = pointer(event)
      const endTick = tickForX(pos.x)
      const endValue = valueForY(pos.y, pos.height)
      writeLineSegment(dragRef.current.lineStart.ticks, dragRef.current.lineStart.value, endTick, endValue)
      dragRef.current.lineStart = undefined
      dragRef.current.lineEnd = undefined
    }
    if (dragRef.current.drawing) {
      canvasPointerTxRef.current = false
      props.endTransaction()
    }
    dragRef.current.drawing = false
    drawRef.current()
    releasePointerCaptureSafe(event.pointerId)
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

  function onPointerCancel(event: React.PointerEvent) {
    cancelActiveCanvasDrag()
    releasePointerCaptureSafe(event.pointerId)
  }

  function automationVoicedAt(source: { ticks: number; voiced?: boolean | null }[], tick: number) {
    let voiced: boolean | undefined = undefined
    for (const point of source) {
      if (point.ticks > tick) break
      voiced = point.voiced == null ? undefined : point.voiced
    }
    return voiced
  }

  function automationAbsolutePitchAt(source: { ticks: number; absolute_pitch?: number | null }[], tick: number): number | undefined {
    const ordered = source.filter(point => point.absolute_pitch != null).sort((a, b) => a.ticks - b.ticks)
    if (!ordered.length) return undefined
    if (tick <= ordered[0].ticks) return ordered[0].absolute_pitch ?? undefined
    if (tick >= ordered[ordered.length - 1].ticks) return ordered[ordered.length - 1].absolute_pitch ?? undefined
    for (let index = 0; index < ordered.length - 1; index++) {
      const left = ordered[index]
      const right = ordered[index + 1]
      if (left.ticks <= tick && tick <= right.ticks) {
        const ratio = (tick - left.ticks) / Math.max(1, right.ticks - left.ticks)
        return (left.absolute_pitch ?? 0) + ((right.absolute_pitch ?? 0) - (left.absolute_pitch ?? 0)) * ratio
      }
    }
    return undefined
  }

  function automationClipboardPayload(clipboard: AutomationClipboard) {
    return { application: 'bdf-studio', kind: AUTOMATION_CLIPBOARD_KIND, version: 1, clipboard }
  }

  function persistAutomationClipboard(clipboard: AutomationClipboard) {
    const payload = JSON.stringify(automationClipboardPayload(clipboard))
    safeStorageSet(AUTOMATION_CLIPBOARD_STORAGE_KEY, payload)
    if (navigator.clipboard?.writeText) void navigator.clipboard.writeText(payload).catch(() => {})
  }

  function readStoredAutomationClipboard() {
    try {
      const text = safeStorageGet(AUTOMATION_CLIPBOARD_STORAGE_KEY)
      return text ? parseAutomationClipboardText(text).clipboard : null
    } catch { return null }
  }

  useEffect(() => {
    const stored = readStoredAutomationClipboard()
    if (stored) {
      automationClipboardRef.current = stored
      setAutomationClipboardVersion(version => version + 1)
    }
  }, [])

  async function readSystemAutomationClipboard() {
    const text = await readSystemClipboardTextSafe()
    if (!text) return { clipboard: null, error: '' }
    try { return parseAutomationClipboardText(text) } catch { return { clipboard: null, error: '' } }
  }

  function copyAutomationSelection() {
    if (!props.track || !selection || selection.end <= selection.start) return
    const source = [...pointsFor(props.track, lane)].sort((a, b) => a.ticks - b.ticks)
    const copied = new Map<number, { value: number; curve: string; voiced?: boolean; absolute_pitch?: number }>()
    for (const point of source) {
      if (point.ticks >= selection.start && point.ticks <= selection.end) {
        copied.set(point.ticks - selection.start, {
          value: point.value,
          curve: point.curve || 'linear',
          voiced: point.voiced == null ? undefined : point.voiced,
          absolute_pitch: point.absolute_pitch == null ? undefined : point.absolute_pitch,
        })
      }
    }
    if (!copied.size && source.length) {
      const boundaryPoint = (tick: number) => {
        const preceding = [...source].reverse().find(point => point.ticks < tick)
        return {
          value: automationValueAt(source, tick),
          curve: preceding?.curve || 'linear',
          voiced: automationVoicedAt(source, tick),
          absolute_pitch: lane === 'pitch_cents' ? automationAbsolutePitchAt(source, tick) : undefined,
        }
      }
      copied.set(0, boundaryPoint(selection.start))
      copied.set(selection.end - selection.start, boundaryPoint(selection.end))
    }
    if (!copied.size) {
      setAutomationClipboardError(t('no automation points in selection'))
      return
    }
    automationClipboardRef.current = {
      lane,
      trackId: props.track.id,
      clipId: props.clipId,
      spanTicks: selection.end - selection.start,
      points: Array.from(copied.entries()).sort((a, b) => a[0] - b[0]).map(([deltaTicks, point]) => ({
        deltaTicks,
        value: point.value,
        curve: point.curve,
        voiced: point.voiced,
        absolute_pitch: point.absolute_pitch,
      })),
    }
    persistAutomationClipboard(automationClipboardRef.current)
    setAutomationClipboardVersion(version => version + 1)
    setAutomationClipboardError('')
  }

  function automationPasteProblem(clipboard: AutomationClipboard | null) {
    if (!props.track) return t('open a vocal automation lane first')
    if (laneLockedByFreeze) return frozenLaneMessage()
    if (!clipboard) return t('copy automation first')
    if (clipboard.lane !== lane) return t('copied automation belongs to {lane}; switch lanes before pasting', { lane: locale === 'en' ? clipboard.lane : t(clipboard.lane) })
    if (clipboard.trackId && clipboard.trackId !== props.track.id) {
      return t('copied automation belongs to a different vocal track; switch back before pasting')
    }
    if (clipboard.clipId && props.clipId && clipboard.clipId !== props.clipId) {
      return t('copied automation belongs to a different vocal clip; select that clip before pasting')
    }
    return null
  }

  function pasteAutomationClipboardData(clipboardOverride?: AutomationClipboard | null) {
    const clipboard = clipboardOverride === undefined ? automationClipboardRef.current : clipboardOverride
    const problem = automationPasteProblem(clipboard)
    if (problem || !clipboard || !props.track) {
      setAutomationClipboardError(problem || t('copy automation first'))
      return false
    }
    const rawTargetStart = snapMusicalTicks(props.playheadTicks)
    const clipBounds = vocalClipAutomationBounds(props.track, props.clipId, lane)
    if (clipBounds && (rawTargetStart < clipBounds.start || rawTargetStart >= clipBounds.end)) {
      setAutomationClipboardError(t('move the playhead inside this clip before pasting automation'))
      return false
    }
    const targetStart = clipBounds ? Math.max(clipBounds.start, Math.min(clipBounds.end, rawTargetStart)) : rawTargetStart
    const targetEnd = clipBounds ? Math.min(clipBounds.end, targetStart + clipboard.spanTicks) : targetStart + clipboard.spanTicks
    const trackId = props.track.id
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === trackId)
      if (!track) return
      const kept = clonePoints(pointsFor(track, lane)).filter(point => point.ticks < targetStart || point.ticks > targetEnd)
      const pasted = clipboard.points
        .map(point => {
          const pastedPoint: any = { ticks: Math.round(targetStart + point.deltaTicks), value: point.value, curve: point.curve || 'linear' }
          if (point.voiced !== undefined && point.voiced !== null) pastedPoint.voiced = point.voiced
          if (point.absolute_pitch !== undefined && point.absolute_pitch !== null) pastedPoint.absolute_pitch = point.absolute_pitch
          return pastedPoint
        })
        .filter(point => !clipBounds || (point.ticks >= clipBounds.start && point.ticks <= clipBounds.end))
      writeVocalAutomationLanePoints(track, props.clipId, lane, [...kept, ...pasted].sort((a, b) => a.ticks - b.ticks))
    }, false)
    setSelection({ start: targetStart, end: targetEnd })
    setAutomationClipboardError('')
    return true
  }

  async function pasteAutomationClipboard(systemOverride?: { clipboard: AutomationClipboard | null; error: string }) {
    const reqProjectId = props.project.id
    const reqTrackId = props.track?.id || ''
    const reqClipId = props.clipId || ''
    const reqLane = lane
    const reqSeq = ++pasteSeqRef.current
    const system = systemOverride ?? await readSystemAutomationClipboard()
    if (
      pasteSeqRef.current !== reqSeq
      || activePasteTargetRef.current.projectId !== reqProjectId
      || activePasteTargetRef.current.trackId !== reqTrackId
      || activePasteTargetRef.current.clipId !== reqClipId
      || activePasteTargetRef.current.lane !== reqLane
    ) return
    if (system.error) {
      setAutomationClipboardError(system.error)
      return
    }
    pasteAutomationClipboardData(system.clipboard ?? undefined)
  }

  function deleteAutomationSelection() {
    if (!props.track || !selection) return
    if (laneLockedByFreeze) {
      setAutomationClipboardError(frozenLaneMessage())
      return
    }
    const trackId = props.track.id
    const range = selection
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === trackId)
      if (!track) return
      writeVocalAutomationLanePoints(track, props.clipId, lane, clonePoints(pointsFor(track, lane)).filter(point => point.ticks < range.start || point.ticks > range.end))
    }, false)
  }

  const selectedBreath = props.track?.breaths.find(breath => breath.id === selectedBreathId) || null

  function updateSelectedBreath(mutator: (breath: Breath) => void, transient = true) {
    if (!props.track || !selectedBreath) return
    if (laneLockedByFreeze) {
      setAutomationClipboardError(frozenLaneMessage())
      return
    }
    props.updateProject(project => {
      const breath = project.tracks.find(t => t.id === props.track!.id)?.breaths.find(item => item.id === selectedBreath.id)
      if (breath) mutator(breath)
    }, transient)
  }

  function setSelectedTimbre(timbre: BreathTimbre) {
    updateSelectedBreath(breath => { breath.timbre = timbre }, false)
  }

  function addAllBreaths() {
    if (!props.track) return
    if (laneLockedByFreeze) {
      setAutomationClipboardError(frozenLaneMessage())
      return
    }
    props.beginTransaction()
    props.updateProject(project => {
      const track = project.tracks.find(t => t.id === props.track!.id)
      if (!track) return
      const existing = [...(track.breaths || [])]
      let previousEnd = 0
      for (const note of [...track.notes].sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)) {
        if (note.start_ticks - previousEnd >= ppq) {
          const gapHasBreath = existing.some(breath => {
            const bStart = breath.start_ticks
            const bEnd = bStart + Math.max(1, breath.duration_ticks)
            return bEnd > previousEnd && bStart < note.start_ticks
          })
          if (!gapHasBreath) {
            existing.push({
              id: `br_${crypto.randomUUID().replace(/-/g, '').slice(0, 8)}`,
              start_ticks: previousEnd + Math.floor((note.start_ticks - previousEnd) / 2),
              duration_ticks: ppq / 4,
              intensity: 1,
              timbre: 'natural',
            })
          }
        }
        previousEnd = Math.max(previousEnd, note.start_ticks + note.duration_ticks)
      }
      track.breaths = existing.sort((a, b) => a.start_ticks - b.start_ticks)
    }, true)
    props.endTransaction()
  }

  function smoothCurrentLane() {
    if (laneLockedByFreeze || !props.track) return
    const trackId = props.track.id
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === trackId)
      if (!track) return
      const pts = [...pointsFor(track, lane)].sort((a, b) => a.ticks - b.ticks)
      if (pts.length < 3) return
      const smoothed = pts.map((pt, idx) => {
        if (idx === 0 || idx === pts.length - 1) return { ...pt }
        if (selection && (pt.ticks < selection.start || pt.ticks > selection.end)) return { ...pt }
        const avg = (pts[idx - 1].value + pt.value * 2 + pts[idx + 1].value) / 4
        return { ...pt, value: avg }
      })
      writeVocalAutomationLanePoints(track, props.clipId, lane, smoothed)
    }, false)
  }

  function resetCurrentLane() {
    if (laneLockedByFreeze || !props.track) return
    const trackId = props.track.id
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === trackId)
      if (!track) return
      if (selection && selection.end > selection.start) {
        const remaining = pointsFor(track, lane).filter(pt => pt.ticks < selection.start || pt.ticks > selection.end)
        writeVocalAutomationLanePoints(track, props.clipId, lane, remaining)
      } else {
        writeVocalAutomationLanePoints(track, props.clipId, lane, [])
      }
    }, false)
    setGlobalOffsetPct(0)
    prevGlobalPctRef.current = 0
  }

  const advancedButton = (key: LaneKey, label: string) => {
    const hasPoints = Boolean(props.track && pointsFor(props.track, key).length > 0)
    return (
      <button
        className={`param-tab ${lane === key && tab !== 'breath' ? 'active' : ''} ${hasPoints ? 'has-points' : ''}`}
        onClick={() => {
          setTab(key === 'pitch_cents' ? 'pitch' : key === 'dynamic' ? 'dynamic' : 'advanced')
          setLane(key)
          if (props.collapsed && props.onToggleCollapsed) props.onToggleCollapsed()
        }}
      >
        <span>{label}</span>
        {hasPoints && <i className="param-tab-dot" aria-hidden="true" />}
      </button>
    )
  }


  const keyDownHandlerRef = useRef<(event: KeyboardEvent) => void>(() => {})
  keyDownHandlerRef.current = (event: KeyboardEvent) => {
    if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
    if (
      event.key === 'Escape'
      && (
        canvasPointerTxRef.current
        || phonemeDragRef.current
        || breathDragRef.current
        || automationPointDragRef.current
        || dragRef.current.drawing
      )
    ) {
      event.preventDefault()
      event.stopImmediatePropagation()
      cancelActiveCanvasDrag(true)
      return
    }
    if (event.key === 'Escape' && globalPointerTxRef.current) return
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="dialog"]')) return
    if (event.key === 'Escape' && selection) {
      event.preventDefault()
      event.stopImmediatePropagation()
      setSelection(null)
      return
    }
    if (!automationHoverRef.current || !selection || tab === 'breath' || hasActiveTextSelection()) return
    if (matchesShortcut(event, 'arrangement.copy')) {
      copyAutomationSelection()
      event.preventDefault()
      event.stopImmediatePropagation()
      return
    }
    if (matchesShortcut(event, 'arrangement.delete') || matchesShortcut(event, 'piano.delete')) {
      deleteAutomationSelection()
      event.preventDefault()
      event.stopImmediatePropagation()
    }
  }

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => keyDownHandlerRef.current(event)
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [])

  const pasteHandlerRef = useRef<(event: ClipboardEvent) => void>(() => {})
  pasteHandlerRef.current = (event: ClipboardEvent) => {
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="dialog"]')) return
    if (!automationHoverRef.current || tab === 'breath') return
    const text = event.clipboardData?.getData('text/plain') || ''
    const marked = text.includes(AUTOMATION_CLIPBOARD_KIND)
    if (!marked && !automationClipboardRef.current) return
    event.preventDefault()
    event.stopImmediatePropagation()
    void pasteAutomationClipboard(parseAutomationClipboardText(text))
  }

  useEffect(() => {
    const onPaste = (event: ClipboardEvent) => pasteHandlerRef.current(event)
    window.addEventListener('paste', onPaste, true)
    return () => window.removeEventListener('paste', onPaste, true)
  }, [])

  const wheelHandlerRef = useRef<(event: WheelEvent) => void>(() => {})
  wheelHandlerRef.current = (event: WheelEvent) => {
    event.preventDefault()
    const canvas = canvasRef.current
    if (!canvas) return
    if (event.ctrlKey || event.metaKey) {
      const rect = canvas.getBoundingClientRect()
      props.onTimelineChange(zoomTimelineAt({ ...props.timeline, scrollTicks: getLiveScrollTicks() }, event.clientX - rect.left, KEY_WIDTH, event.deltaY > 0 ? 0.9 : 1.1, props.project.ppq))
    } else {
      const modeScale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1
      props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + (event.deltaY * modeScale + event.deltaX * modeScale) * 2) }, { sourceId: 'automation' })
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    canvas.addEventListener('wheel', listener, { passive: false })
    return () => canvas.removeEventListener('wheel', listener)
  }, [])
  function applyGlobalOffset(nextPct: number) {
    if (laneLockedByFreeze) {
      setGlobalOffsetPct(0)
      prevGlobalPctRef.current = 0
      return
    }
    const rounded = Math.round(nextPct)
    const prevPct = prevGlobalPctRef.current
    const deltaPct = rounded - prevPct
    setGlobalOffsetPct(rounded)
    prevGlobalPctRef.current = rounded
    if (!deltaPct || !props.track) return
    const [minVal, maxVal] = laneRange()
    const deltaVal = (deltaPct / 100) * (maxVal - minVal) * 0.5
    const trackId = props.track.id
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === trackId)
      if (!track) return
      const beforePoints = pointsFor(track, lane)
      const beforeSig = lanePointsSignature(beforePoints)
      if (!globalOffsetSigMapRef.current.has(beforeSig)) {
        globalOffsetSigMapRef.current.set(beforeSig, prevPct)
      }
      let points = clonePoints(beforePoints)
      if (!points.length) {
        const base = laneFallbackValue()
        const clip = props.clipId ? (track.vocal_clips || []).find(item => item.id === props.clipId) : undefined
        const startTick = clip ? clip.start_ticks : 0
        const noteEnds = track.notes.map(n => n.start_ticks + n.duration_ticks)
        const endTick = clip ? clip.start_ticks + clip.duration_ticks : Math.max(ppq * 8, ...(noteEnds.length ? noteEnds : [0]))
        const seedEnd = clip && lane !== 'volume' && lane !== 'pan'
          ? endTick
          : Math.max(startTick + ppq, endTick)
        points = [
          { ticks: startTick, value: base, curve: 'linear' },
          { ticks: seedEnd, value: base, curve: 'linear' },
        ]
      }
      points = points.map(point => {
        const nextValue = Math.max(minVal, Math.min(maxVal, point.value + deltaVal))
        const appliedDelta = nextValue - point.value
        if (lane === 'pitch_cents' && point.absolute_pitch != null) {
          const nextAbs = Math.max(0, Math.min(127, point.absolute_pitch + appliedDelta / 100))
          const effectiveDelta = (nextAbs - point.absolute_pitch) * 100
          return {
            ...point,
            value: Math.max(minVal, Math.min(maxVal, point.value + effectiveDelta)),
            absolute_pitch: nextAbs,
          }
        }
        return {
          ...point,
          value: nextValue,
        }
      })
      writeVocalAutomationLanePoints(track, props.clipId, lane, points)
      const afterSig = lanePointsSignature(pointsFor(track, lane))
      expectedGlobalLaneSigRef.current = afterSig
      if (globalPointerTxRef.current) {
        globalDragPendingCommitRef.current = { sig: afterSig, pct: rounded }
      } else {
        globalOffsetSigMapRef.current.set(afterSig, rounded)
      }
    }, globalPointerTxRef.current)
  }

  return (
    <section className={`automation-panel v2-automation-panel ${props.collapsed ? 'is-collapsed' : ''}`} onPointerEnter={() => { automationHoverRef.current = true }} onPointerLeave={() => { automationHoverRef.current = false }}>
      {!props.collapsed && (
      <div className="automation-canvas-wrap">
        <canvas ref={canvasRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onLostPointerCapture={onPointerCancel} onContextMenu={e => e.preventDefault()} />
        {tab !== 'breath' && (
          <div
            className="v2-auto-left-gutter"
            onPointerDown={startGlobalPointerTx}
            onPointerUp={event => { if (event.button === 0) finishGlobalPointerTx() }}
            onPointerCancel={cancelGlobalPointerTx}
          >
            <DawKnob
              size={34}
              bipolar
              min={-100}
              max={100}
              step={1}
              defaultValue={0}
              value={globalOffsetPct}
              label={t('Global')}
              ariaLabel={t('Global expression offset')}
              disabled={laneLockedByFreeze}
              title={laneLockedByFreeze && props.track ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: props.track.name }) : t('Global expression offset (double-click to reset)')}
              formatValue={v => `${v >= 0 ? '+' : ''}${Math.round(v)}%`}
              onChange={applyGlobalOffset}
              onCommit={finishGlobalPointerTx}
              onCancel={cancelGlobalPointerTx}
            />
          </div>
        )}
        {tab === 'breath' && selectedBreath && (
          <div className="breath-inspector" title={t('Post-render breath shaping')}>
            <span>{t('Intensity')}</span>
            <span
              className="breath-slider-wrap"
              onPointerDown={startBreathPointerTx}
              onPointerUp={event => { if (event.button === 0) finishBreathPointerTx() }}
              onPointerCancel={cancelBreathPointerTx}
            >
              <DawSlider
                ariaLabel={t('Breath intensity')}
                min={0}
                max={2}
                step={0.05}
                defaultValue={1}
                disabled={laneLockedByFreeze}
                value={selectedBreath.intensity ?? 1}
                showValue={false}
                onChange={value => updateSelectedBreath(breath => { breath.intensity = value }, breathPointerTxRef.current)}
                onCommit={finishBreathPointerTx}
              />
            </span>
            <span className="breath-value mono">{Math.round((selectedBreath.intensity ?? 1) * 100)}%</span>
            <DawSelect
              compact
              ariaLabel={t('Breath timbre')}
              disabled={laneLockedByFreeze}
              value={selectedBreath.timbre || 'natural'}
              onChange={value => setSelectedTimbre(value as BreathTimbre)}
              options={[
                { value: 'soft', label: t('Soft') },
                { value: 'natural', label: t('Natural') },
                { value: 'strong', label: t('Strong') },
              ]}
            />
          </div>
        )}
      </div>
      )}
      <div className="automation-header v2-auto-bottom-bar">
        <div className="v2-auto-left-meta">
          {props.onToggleCollapsed && (
            <button
              type="button"
              className="v2-auto-collapse-btn"
              title={props.collapsed ? t('Expand expression curves') : t('Collapse expression curves')}
              aria-label={props.collapsed ? t('Expand expression curves') : t('Collapse expression curves')}
              aria-expanded={!props.collapsed}
              onClick={props.onToggleCollapsed}
            >
              {props.collapsed ? <ChevronUp size={12} aria-hidden="true" /> : <ChevronDown size={12} aria-hidden="true" />}
              <span>{t('Curves')}</span>
            </button>
          )}
          {selection && tab !== 'breath' && <span className="v2-sel-ticks mono">{Math.round(selection.end - selection.start)}t</span>}
          {automationClipboardError && <span className="automation-clipboard-error" role="alert">{automationClipboardError}</span>}
        </div>
        <div className="tool-group v2-auto-pill-dock">
          <button className={tab === 'breath' ? 'param-tab active' : 'param-tab'} onClick={() => { setTab('breath'); if (props.collapsed && props.onToggleCollapsed) props.onToggleCollapsed() }}>{t('Breath & Phoneme')}</button>
          <span className="v2-pill-sep" aria-hidden="true" />
          {advancedButton('dynamic', t('Dynamic'))}
          {advancedButton('pitch_cents', t('Pitch'))}
          {advancedButton('air', t('Air'))}
          {advancedButton('falsetto', t('Falsetto'))}
          {advancedButton('tension', t('Tension'))}
          {advancedButton('energy', t('Energy'))}
          {advancedButton('gender', t('Gender'))}
          {advancedButton('volume', t('Volume'))}
          {advancedButton('pan', t('Pan'))}
        </div>
        {!props.collapsed && (tab === 'breath' ? (
          <div className="breath-actions v2-auto-tools">
            {phonemeReadout && <span className="phoneme-readout">{phonemeReadout}</span>}
            <button className="tiny-button" disabled={laneLockedByFreeze} onClick={addAllBreaths}>{t('Add all breaths')}</button>
          </div>
        ) : (
          <div className="tool-group v2-auto-tools">
            <button className={tool === 'brush' ? 'tool active' : 'tool'} onClick={() => setTool('brush')}>{t('Brush')}</button>
            <button className={tool === 'line' ? 'tool active' : 'tool'} onClick={() => setTool('line')}>{t('Line')}</button>
            <button className={tool === 'erase' ? 'tool active' : 'tool'} onClick={() => setTool('erase')}>{t('Erase')}</button>
            <span className="v2-pill-sep" aria-hidden="true" />
            <button className="tool" disabled={!selection} title={t('Copy selected automation segment')} onClick={copyAutomationSelection}>{t('Copy')}</button>
            <button className="tool" title={automationPasteProblem(automationClipboardRef.current) || t('Paste copied automation at playhead')} onClick={() => void pasteAutomationClipboard()}>{t('Paste')}</button>
            <button className="tool" disabled={laneLockedByFreeze || !props.track || pointsFor(props.track, lane).length < 3} title={t('Smooth automation curve points')} onClick={smoothCurrentLane}>{t('Smooth')}</button>
            <button className="tool" disabled={laneLockedByFreeze || !props.track || !pointsFor(props.track, lane).length} title={t('Reset automation lane')} onClick={resetCurrentLane}>{t('Reset')}</button>
            {selection && <button className="tool" title={t('Delete points inside selected automation range')} onClick={deleteAutomationSelection}>{t('Delete')}</button>}
          </div>
        ))}
      </div>
    </section>
  )
}

export default memo(AutomationLane)
