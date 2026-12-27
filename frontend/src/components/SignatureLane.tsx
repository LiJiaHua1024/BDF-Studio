import { useEffect, useMemo, useRef, useState } from 'react'
import { useI18n } from '../i18n'
import { barForTick, normalizedSignatureMap, signatureAtBar, ticksForBar } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import type { Project, TimelineState } from '../types'
import { isImeComposing, isShortcutCaptureEvent, matchesShortcut } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'

const HEIGHT = 34
const CARD_WIDTH = 46
const CARD_HEIGHT = 22
const CARD_TOP = 6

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

interface DragState {
  originalBar: number
  currentBar: number
  startX: number
  moved: boolean
  guard: { blockedDirection: 'backward' | 'forward'; gateBar: number; crossedTick: number } | null
}

interface EditingState {
  bar: number
  numerator: string
  denominator: string
}

function validDenominator(value: number) {
  return value >= 1 && value <= 32 && (value & (value - 1)) === 0
}

function sortedPositive(project: Project) {
  return [...(project.signature_map || [])].filter(point => point.bar > 0).sort((a, b) => a.bar - b.bar)
}

function writeMarker(project: Project, originalBar: number | null, target: { bar: number; numerator: number; denominator: number }) {
  const points = sortedPositive(project).filter(point => point.bar !== originalBar && point.bar !== target.bar)
  if (target.bar > 0) points.push({ bar: Math.round(target.bar), numerator: Math.round(target.numerator), denominator: Math.round(target.denominator) })
  else project.time_signature = { numerator: Math.round(target.numerator), denominator: Math.round(target.denominator) }
  project.signature_map = points.sort((a, b) => a.bar - b.bar)
}

export default function SignatureLane(props: Props) {
  const { locale, t } = useI18n()
  const LABEL_WIDTH = props.labelWidth ?? 64
  const labelWidthRef = useRef(LABEL_WIDTH)
  labelWidthRef.current = LABEL_WIDTH
  const laneRef = useRef<HTMLDivElement | null>(null)
  const laneHoverRef = useRef(false)
  const signatureScopeActiveRef = useRef(false)
  const hoveringArrangementBodyRef = useRef(false)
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
  const clipboardRef = useRef<{ numerator: number; denominator: number } | null>(null)
  const [selectedBar, setSelectedBar] = useState<number | null>(null)
  const [hoverBar, setHoverBar] = useState<number | null>(null)
  const [editing, setEditing] = useState<EditingState | null>(null)
  const [editError, setEditError] = useState('')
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
  const markers = useMemo(() => normalizedSignatureMap(props.project), [props.project])
  const markerBars = useMemo(() => new Set(markers.map(point => point.bar)), [markers])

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
      const endTick = liveScroll + ((width - LABEL_WIDTH) / pxPerBeat) * ppq + ppq * 4
      for (let bar = Math.max(0, barForTick(props.project, liveScroll) - 1); ticksForBar(props.project, bar) < endTick; bar++) {
        const tick = ticksForBar(props.project, bar)
        const x = Math.floor(xForTick(tick)) + 0.5
        if (x < LABEL_WIDTH) continue
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'
        ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, HEIGHT); ctx.stroke()
      }
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'
      ctx.beginPath(); ctx.moveTo(0, HEIGHT - .5); ctx.lineTo(width, HEIGHT - .5); ctx.stroke()
      for (const point of markers) {
        const x = xForTick(ticksForBar(props.project, point.bar))
        if (x + CARD_WIDTH < LABEL_WIDTH || x > width + 8) continue
        const selected = selectedBar === point.bar
        ctx.fillStyle = point.bar === 0 ? 'rgba(255, 255, 255, 0.06)' : '#1a1b20'
        ctx.strokeStyle = selected ? '#ffffff' : 'rgba(255, 255, 255, 0.14)'
        ctx.lineWidth = selected ? 1.5 : 1
        ctx.beginPath()
        ctx.roundRect(x + 1, CARD_TOP, CARD_WIDTH, CARD_HEIGHT, 4)
        ctx.fill(); ctx.stroke()
        ctx.fillStyle = selected ? '#ffffff' : '#d6dae2'
        ctx.font = '600 10.5px ui-monospace, Consolas, monospace'
        ctx.fillText(`${point.numerator}/${point.denominator}`, x + 10, CARD_TOP + 15)
        ctx.lineWidth = 1
      }
      if (hoverBar !== null && !markerBars.has(hoverBar)) {
        const x = xForTick(ticksForBar(props.project, hoverBar))
        if (x >= LABEL_WIDTH && x < width) {
          ctx.fillStyle = 'rgba(59, 130, 246, 0.16)'
          ctx.strokeStyle = 'rgba(96, 165, 250, 0.45)'
          ctx.beginPath(); ctx.roundRect(x + 5, CARD_TOP + 1, 20, 20, 4); ctx.fill(); ctx.stroke()
          ctx.fillStyle = '#dbeafe'
          ctx.font = '600 13px Inter, system-ui, sans-serif'
          ctx.fillText('+', x + 11, CARD_TOP + 15)
        }
      }
      ctx.fillStyle = '#15161a'; ctx.fillRect(0, 0, LABEL_WIDTH, HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'; ctx.beginPath(); ctx.moveTo(LABEL_WIDTH - .5, 0); ctx.lineTo(LABEL_WIDTH - .5, HEIGHT); ctx.stroke()
      ctx.fillStyle = '#9da3b0'; ctx.font = '600 10.5px Inter, system-ui, sans-serif'; ctx.fillText(t('Signature'), 10, 21)
      ctx.save()
      ctx.fillStyle = '#6c7280'; ctx.font = '600 10px ui-monospace, Consolas, monospace'; ctx.textAlign = 'right'
      ctx.fillText(`${props.project.time_signature?.numerator ?? 4}/${props.project.time_signature?.denominator ?? 4}`, LABEL_WIDTH - 10, 21)
      ctx.restore()
      ctx.restore()
    }
    drawRef.current = draw
    draw()
  }, [props.project, pxPerBeat, selectedBar, hoverBar, markers, markerBars, ppq, wrapResizeVersion, locale, t, LABEL_WIDTH])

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

  function pointer(event: React.PointerEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top }
  }

  function markerHit(x: number, y: number) {
    if (y < CARD_TOP - 4 || y > CARD_TOP + CARD_HEIGHT + 5) return null
    let best: { bar: number; numerator: number; denominator: number; distance: number } | null = null
    for (const point of markers) {
      const mx = xForTick(ticksForBar(props.project, point.bar)) + 1
      if (x >= mx - 3 && x <= mx + CARD_WIDTH + 3) {
        const distance = Math.abs(x - (mx + CARD_WIDTH / 2))
        if (!best || distance < best.distance) best = { ...point, distance }
      }
    }
    return best
  }

  function plusHit(x: number, y: number) {
    if (x < LABEL_WIDTH || y < CARD_TOP || y > CARD_TOP + CARD_HEIGHT + 4) return null
    const bar = barForTick(props.project, tickForX(x))
    if (bar <= 0 || markerBars.has(bar)) return null
    const measureX = xForTick(ticksForBar(props.project, bar))
    return x >= measureX && x <= measureX + 30 ? bar : null
  }

  function commitEditing(state = editing): boolean {
    if (!state) return true
    const numRaw = state.numerator.trim()
    const denRaw = state.denominator.trim()
    const numerator = /^\d+$/.test(numRaw) ? Number(numRaw) : NaN
    const denominator = /^\d+$/.test(denRaw) ? Number(denRaw) : NaN
    if (!Number.isInteger(numerator) || numerator < 1 || numerator > 32 || !Number.isInteger(denominator) || !validDenominator(denominator)) {
      setEditError(t('Numerator must be 1–32; denominator must be a power of two from 1–32'))
      return false
    }
    props.updateProject(project => {
      if (state.bar === 0) project.time_signature = { numerator, denominator }
      else {
        const existing = sortedPositive(project).find(point => point.bar === state.bar)
        if (existing) {
          existing.numerator = numerator
          existing.denominator = denominator
        }
      }
    }, false, undefined, `signature-value-${state.bar}`)
    setEditing(null)
    setEditError('')
    return true
  }

  useEffect(() => {
    signatureScopeActiveRef.current = false
    hoveringArrangementBodyRef.current = false
    setSelectedBar(null)
    setEditing(null)
    setEditError('')
    if (dragRef.current) {
      dragRef.current = null
      endTransactionRef.current()
    }
  }, [props.project.id])

  useEffect(() => {
    const onOutsidePointerDown = (event: PointerEvent) => {
      const target = event.target instanceof Element ? event.target : null
      if (target && laneRef.current?.contains(target)) {
        hoveringArrangementBodyRef.current = false
        return
      }
      const arrangement = target?.closest?.('.arrangement-view') as HTMLElement | null
      if (arrangement) {
        const rect = arrangement.getBoundingClientRect()
        if (event.clientY - rect.top < 24) {
          hoveringArrangementBodyRef.current = false
          return
        }
      }
      signatureScopeActiveRef.current = false
      hoveringArrangementBodyRef.current = false
      setSelectedBar(null)
    }
    window.addEventListener('pointerdown', onOutsidePointerDown, true)
    return () => window.removeEventListener('pointerdown', onOutsidePointerDown, true)
  }, [])

  useEffect(() => {
    if (selectedBar === null) {
      hoveringArrangementBodyRef.current = false
      return
    }
    const onPointerMove = (event: PointerEvent) => {
      const target = event.target instanceof Element ? event.target : null
      const arrangement = target?.closest?.('.arrangement-view') as HTMLElement | null
      if (!arrangement) {
        hoveringArrangementBodyRef.current = false
        return
      }
      const rect = arrangement.getBoundingClientRect()
      hoveringArrangementBodyRef.current = event.clientY - rect.top >= 24
    }
    window.addEventListener('pointermove', onPointerMove, { passive: true })
    return () => window.removeEventListener('pointermove', onPointerMove)
  }, [selectedBar])

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
      const active = document.activeElement
      const focusedInsideLane = Boolean(active && laneRef.current?.contains(active))
      if (!laneHoverRef.current && !focusedInsideLane && !signatureScopeActiveRef.current) return
      const hoveringOtherPanel = Boolean(
        document.querySelector(
          '.piano-roll-shell:hover, .general-midi-editor:hover, .automation-panel:hover, .tempo-lane:hover, .chord-lane:hover, .video-lane:hover, .track-list:hover, .mixer-panel:hover',
        ),
      )
      if ((hoveringOtherPanel || hoveringArrangementBodyRef.current) && !focusedInsideLane) return
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
      const fixedPasteChord = matchesShortcut(event, 'arrangement.paste')
      if (fixedPasteChord && clipboardRef.current) {
        const bar = Math.max(1, barForTick(props.project, props.playheadTicks))
        const clip = clipboardRef.current
        props.updateProject(project => writeMarker(project, null, { bar, ...clip }), false)
        setSelectedBar(bar)
        event.preventDefault()
        event.stopImmediatePropagation()
        return
      }
      if (selectedBar === null) return
      const marker = normalizedSignatureMap(props.project).find(point => point.bar === selectedBar)
      if (!marker) return
      if (matchesShortcut(event, 'arrangement.copy') && !hasActiveTextSelection()) {
        clipboardRef.current = { numerator: marker.numerator, denominator: marker.denominator }
        event.preventDefault()
        event.stopImmediatePropagation()
      } else if (matchesShortcut(event, 'arrangement.delete') && selectedBar > 0) {
        props.updateProject(project => {
          project.signature_map = sortedPositive(project).filter(point => point.bar !== selectedBar)
        }, false)
        signatureScopeActiveRef.current = false
        setSelectedBar(null)
        event.preventDefault()
        event.stopImmediatePropagation()
      }
    }
    window.addEventListener('keydown', key, true)
    return () => window.removeEventListener('keydown', key, true)
  }, [selectedBar, props.project, props.playheadTicks, props.updateProject])

  function onPointerDown(event: React.PointerEvent) {
    const pos = pointer(event)
    if (pos.x < LABEL_WIDTH) return
    if (dragRef.current) return
    if (editing && !commitEditing()) return
    if (event.button !== 0) return
    const hit = markerHit(pos.x, pos.y)
    if (hit) {
      signatureScopeActiveRef.current = true
      setSelectedBar(hit.bar)
      props.beginTransaction()
      dragRef.current = {
        originalBar: hit.bar,
        currentBar: hit.bar,
        startX: pos.x,
        moved: false,
        guard: null,
      }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    const addBar = plusHit(pos.x, pos.y)
    if (addBar !== null) {
      const previous = signatureAtBar(props.project, addBar - 1)
      props.updateProject(project => writeMarker(project, null, { bar: addBar, numerator: previous.numerator, denominator: previous.denominator }), false)
      signatureScopeActiveRef.current = true
      setSelectedBar(addBar)
      return
    }
    signatureScopeActiveRef.current = false
    setSelectedBar(null)
  }

  function onDoubleClick(event: React.MouseEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    const pos = { x: event.clientX - rect.left, y: event.clientY - rect.top }
    if (pos.x < LABEL_WIDTH) return
    if (editing && !commitEditing()) return
    const hit = markerHit(pos.x, pos.y)
    if (!hit) return
    signatureScopeActiveRef.current = true
    setSelectedBar(hit.bar)
    setEditError('')
    setEditing({ bar: hit.bar, numerator: String(hit.numerator), denominator: String(hit.denominator) })
  }

  function onPointerMove(event: React.PointerEvent) {
    const pos = pointer(event)
    const drag = dragRef.current
    if (!drag) {
      const hit = markerHit(pos.x, pos.y)
      const addBar = plusHit(pos.x, pos.y)
      setHoverBar(hit ? null : addBar)
      if (canvasRef.current) canvasRef.current.style.cursor = hit ? 'grab' : addBar !== null ? 'copy' : 'default'
      return
    }
    if (Math.abs(pos.x - drag.startX) > 3) drag.moved = true
    if (!drag.moved || drag.originalBar === 0) return
    const tick = tickForX(pos.x)
    const targetBar = Math.max(1, barForTick(props.project, tick))
    const collision = markerBars.has(targetBar) && targetBar !== drag.currentBar
    if (collision || targetBar === drag.currentBar) return
    if (drag.guard) {
      if (drag.guard.blockedDirection === 'backward' && targetBar < drag.currentBar && tick >= drag.guard.crossedTick) {
        return
      }
      if (drag.guard.blockedDirection === 'forward' && targetBar > drag.currentBar && tick <= drag.guard.crossedTick) {
        return
      }
    }
    const boundaryBar = targetBar > drag.currentBar ? targetBar : drag.currentBar
    const crossedTick = ticksForBar(props.project, boundaryBar)
    drag.guard = targetBar > drag.currentBar
      ? { blockedDirection: 'backward', gateBar: targetBar, crossedTick }
      : { blockedDirection: 'forward', gateBar: targetBar, crossedTick }
    props.updateProject(project => {
      const original = sortedPositive(project).find(point => point.bar === drag.currentBar)
      if (!original) return
      writeMarker(project, drag.currentBar, { ...original, bar: targetBar })
    }, true)
    drag.currentBar = targetBar
    setSelectedBar(targetBar)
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
      props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaY * 2 + deltaX * 2) }, { sourceId: 'signature' })
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    canvas.addEventListener('wheel', listener, { passive: false })
    return () => canvas.removeEventListener('wheel', listener)
  }, [])

  const editX = editing ? xForTick(ticksForBar(props.project, editing.bar)) + 1 : 0

  return (
    <div
      ref={laneRef}
      className="signature-lane"
      onPointerEnter={() => { laneHoverRef.current = true; hoveringArrangementBodyRef.current = false }}
      onPointerLeave={() => { laneHoverRef.current = false }}
    >
      <canvas
        ref={canvasRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onLostPointerCapture={onPointerCancel}
        onDoubleClick={onDoubleClick}
      />
      {(() => {
        const px = Math.floor(xForTick(props.playheadTicks))
        return <div ref={playheadOverlayRef} className="global-lane-playhead" style={{ transform: `translateX(${px}px)`, display: px >= LABEL_WIDTH ? undefined : 'none' }} aria-hidden="true" />
      })()}
      {editing && (
        <div className="signature-editor" style={{ left: Math.max(LABEL_WIDTH + 2, editX), top: 8 }} onClick={event => event.stopPropagation()}>
          <input
            aria-label={t('Signature numerator')}
            autoFocus
            type="text"
            inputMode="numeric"
            value={editing.numerator}
            onChange={event => setEditing({ ...editing, numerator: event.target.value })}
            onKeyDown={event => {
              if (isImeComposing(event)) return
              if (event.key === 'Enter') commitEditing()
              if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setEditing(null); setEditError('') }
            }}
            onBlur={event => {
              const related = event.relatedTarget instanceof Element ? event.relatedTarget : null
              if (!related?.closest('.signature-editor')) commitEditing()
            }}
          />
          <span>/</span>
          <input
            aria-label={t('Signature denominator')}
            type="text"
            inputMode="numeric"
            value={editing.denominator}
            onChange={event => setEditing({ ...editing, denominator: event.target.value })}
            onKeyDown={event => {
              if (isImeComposing(event)) return
              if (event.key === 'Enter') commitEditing()
              if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setEditing(null); setEditError('') }
            }}
            onBlur={event => {
              const related = event.relatedTarget instanceof Element ? event.relatedTarget : null
              if (!related?.closest('.signature-editor')) commitEditing()
            }}
          />
          {editError && <em>{editError}</em>}
        </div>
      )}
    </div>
  )
}
