import { useEffect, useRef, useState } from 'react'
import { Piano, Trash2, Volume2, VolumeX, X } from 'lucide-react'
import { useI18n } from '../i18n'
import type { ChordClip, ChordEvent, Project, TimelineState } from '../types'
import { DawSelect, DawSlider } from './daw'
import { gridStepTicks, snapTicksToStep } from '../types'
import { barForTick, ticksForBar } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import { chordLabel, chordTrack, chordVoicing, makeDefaultChordClip, CHORD_QUALITY_INTERVALS } from '../chords'
import { projectKeySignature, rootNamesForKey } from '../scales'
import { isImeComposing, isShortcutCaptureEvent, matchesShortcut } from '../shortcuts'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'

const HEIGHT = 42
const CLIP_TOP = 5
const CLIP_HEIGHT = 32

const CHORD_QUALITY_LABELS: Record<string, string> = {
  major: 'Major',
  minor: 'Minor',
  dominant7: 'Dominant 7 (7)',
  major7: 'Major 7 (maj7)',
  minor7: 'Minor 7 (m7)',
  diminished: 'Diminished (dim)',
  augmented: 'Augmented (aug)',
  sus2: 'Sus2',
  sus4: 'Sus4',
  major6: 'Major 6 (6)',
  minor6: 'Minor 6 (m6)',
  half_diminished7: 'Half-diminished 7 (m7♭5)',
  diminished7: 'Diminished 7 (dim7)',
  dominant7sus4: '7sus4',
  add9: 'Add9',
  minor_add9: 'Minor add9 (madd9)',
  dominant9: 'Dominant 9 (9)',
  major9: 'Major 9 (maj9)',
  minor9: 'Minor 9 (m9)',
}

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

function auditionChordEvent(chord: ChordEvent) {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) return
    const ctx = new AudioCtx()
    const now = ctx.currentTime + 0.01
    const notes = chordVoicing(chord)
    const master = ctx.createGain()
    master.gain.setValueAtTime(0.001, now)
    master.gain.linearRampToValueAtTime(0.18 / Math.max(1, Math.sqrt(notes.length)), now + 0.02)
    master.gain.exponentialRampToValueAtTime(0.0008, now + 0.95)
    master.connect(ctx.destination)
    for (const midi of notes) {
      const osc = ctx.createOscillator()
      osc.type = 'triangle'
      osc.frequency.value = 440 * Math.pow(2, (midi - 69) / 12)
      osc.connect(master)
      osc.start(now)
      osc.stop(now + 1.0)
    }
    window.setTimeout(() => { void ctx.close().catch(() => {}) }, 1150)
  } catch {
    // Ignore audio context autoplay errors in restricted contexts.
  }
}

function gainToDbText(volume: number): string {
  if (volume <= 0.0001) return '-∞ dB'
  const db = 20 * Math.log10(volume)
  return `${db >= 0 ? '+' : ''}${db.toFixed(1)} dB`
}

interface DragState {
  kind: 'chord-end' | 'clip-end' | 'loop-end' | 'clip-move'
  clipId: string
  chordId?: string
  startX: number
  originalDuration: number
  originalStart: number
  originalLoops: number
  moved: boolean
}

function sortedChords(clip: ChordClip) {
  return [...clip.chords].sort((a, b) => a.start_ticks - b.start_ticks)
}

function clipEnd(clip: ChordClip) {
  return clip.start_ticks + clip.duration_ticks * ((clip.loop_count || 0) + 1)
}

export default function ChordLane(props: Props) {
  const { locale, t } = useI18n()
  const LABEL_WIDTH = props.labelWidth ?? 64
  const labelWidthRef = useRef(LABEL_WIDTH)
  labelWidthRef.current = LABEL_WIDTH
  const keySig = projectKeySignature(props.project)
  const keyRootNames = rootNamesForKey(keySig.root, keySig.scale)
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
    setSelected(null)
    setMenu(null)
    setError('')
    setShowBassKeyboard(false)
  }, [props.project.id])
  const [selected, setSelected] = useState<{ clipId: string; chordId: string } | null>(null)
  const [showBassKeyboard, setShowBassKeyboard] = useState(false)
  const [error, setError] = useState('')
  const [menu, setMenu] = useState<{ x: number; y: number; clipId: string | null; ticks: number } | null>(null)
  const laneRef = useRef<HTMLDivElement | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)
  const chordEditorRef = useRef<HTMLDivElement | null>(null)
  useDismissibleLayer(Boolean(menu), () => setMenu(null), menuRef)
  useDismissibleLayer(Boolean(selected), () => setSelected(null), [chordEditorRef, canvasRef])
  const chordClipboardRef = useRef<ChordClip | null>(null)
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
  const snapTick = (ticks: number) => snapTicksToStep(ticks, gridStepTicks(props.timeline, ppq))
  const state = props.project.chord_track || { visible: true, mute: false, volume: 0.8, clips: [] }

  useEffect(() => {
    setShowBassKeyboard(false)
  }, [selected?.clipId, selected?.chordId])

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
        const x = Math.floor(xForTick(ticksForBar(props.project, bar))) + 0.5
        if (x < LABEL_WIDTH) continue
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'
        ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, HEIGHT); ctx.stroke()
      }
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'
      ctx.beginPath(); ctx.moveTo(0, HEIGHT - .5); ctx.lineTo(width, HEIGHT - .5); ctx.stroke()
      for (const clip of state.clips) {
        const repetitions = (clip.loop_count || 0) + 1
        const baseX = xForTick(clip.start_ticks)
        const cycleW = Math.max(8, (clip.duration_ticks / ppq) * pxPerBeat)
        const totalW = cycleW * repetitions
        if (baseX + totalW < LABEL_WIDTH || baseX > width) continue
        const boxTop = CLIP_TOP
        const boxH = CLIP_HEIGHT
        const topBarH = 11
        for (let repeat = 0; repeat < repetitions; repeat++) {
          const x = baseX + repeat * cycleW
          const r = Math.min(4, cycleW / 2)
          ctx.save()
          ctx.beginPath(); ctx.rect(LABEL_WIDTH, 0, Math.max(0, width - LABEL_WIDTH), HEIGHT); ctx.clip()
          ctx.beginPath(); ctx.roundRect(x + 1, boxTop, cycleW - 2, boxH, r); ctx.clip()
          ctx.fillStyle = repeat ? 'rgba(236, 114, 198, 0.50)' : '#ec72c6'
          ctx.fillRect(x + 1, boxTop, cycleW - 2, topBarH)
          ctx.fillStyle = '#17181d'
          ctx.fillRect(x + 1, boxTop + topBarH, cycleW - 2, boxH - topBarH)
          if (cycleW > 28 && repeat === 0) {
            ctx.fillStyle = '#101216'
            ctx.font = '700 8px Inter, system-ui, sans-serif'
            ctx.fillText(t('Chord'), Math.max(LABEL_WIDTH + 6, x + 6), boxTop + 8.5)
          }
          for (const chord of sortedChords(clip)) {
            const cx = x + (chord.start_ticks / clip.duration_ticks) * cycleW
            const cw = Math.max(3, (chord.duration_ticks / clip.duration_ticks) * cycleW)
            const isSelected = selected?.clipId === clip.id && selected.chordId === chord.id
            ctx.fillStyle = isSelected ? 'rgba(0, 200, 255, 0.28)' : 'rgba(255, 255, 255, 0.03)'
            ctx.fillRect(cx + 1, boxTop + topBarH + 1, Math.max(1, cw - 2), boxH - topBarH - 2)
            ctx.strokeStyle = isSelected ? '#ffffff' : 'rgba(255, 255, 255, 0.12)'
            ctx.strokeRect(Math.floor(cx) + .5, boxTop + topBarH + 1.5, Math.max(1, cw - 1), boxH - topBarH - 3)
            if (cw > 26 && repeat === 0) {
              ctx.fillStyle = isSelected ? '#ffffff' : '#d6dae2'
              ctx.font = '600 9.5px Inter, system-ui, sans-serif'
              ctx.textBaseline = 'middle'
              ctx.fillText(chordLabel(chord, keySig.root, keySig.scale), Math.max(LABEL_WIDTH + 6, cx + 6), boxTop + topBarH + (boxH - topBarH) / 2 + 0.5, cw - 10)
              ctx.textBaseline = 'alphabetic'
            }
            const chordEndTicks = chord.start_ticks + chord.duration_ticks
            const boundary = cx + cw
            const next = sortedChords(clip).find(item => item.start_ticks >= chordEndTicks)
            if (cw > 18 && chordEndTicks < clip.duration_ticks - 1 && (!next || next.start_ticks > chordEndTicks + 1) && repeat === 0) {
              ctx.fillStyle = '#9ba1ae'; ctx.font = '600 10px Inter, system-ui, sans-serif'; ctx.fillText('+', boundary + 2, boxTop + topBarH + 12)
            }
          }
          ctx.restore()
          ctx.save()
          ctx.beginPath(); ctx.rect(LABEL_WIDTH, 0, Math.max(0, width - LABEL_WIDTH), HEIGHT); ctx.clip()
          ctx.strokeStyle = repeat ? 'rgba(236, 114, 198, 0.45)' : 'rgba(236, 114, 198, 0.78)'
          ctx.lineWidth = 1
          ctx.beginPath(); ctx.roundRect(x + 1.5, boxTop + 0.5, Math.max(1, cycleW - 3), boxH - 1, r); ctx.stroke()
          ctx.restore()
        }
        const loopBtnW = 58
        const loopX = Math.max(LABEL_WIDTH + 6, Math.min(baseX + totalW - loopBtnW - 4, width - loopBtnW - 8))
        if ((clip.loop_count || 0) === 0 && totalW > 86) {
          ctx.fillStyle = '#191a1f'; ctx.strokeStyle = 'rgba(236, 114, 198, 0.55)'
          ctx.beginPath(); ctx.roundRect(loopX, 2, loopBtnW, 13, 3); ctx.fill(); ctx.stroke()
          ctx.fillStyle = '#f5bce6'; ctx.font = '600 8px Inter, system-ui, sans-serif'; ctx.fillText(t('Chord loop'), loopX + 5, 11)
        } else if ((clip.loop_count || 0) > 0) {
          ctx.fillStyle = '#f5bce6'; ctx.font = '600 8px Inter, system-ui, sans-serif'; ctx.fillText(`×${(clip.loop_count || 0) + 1}`, Math.min(baseX + totalW - 22, width - 24), 11)
        }
      }
      ctx.fillStyle = '#15161a'; ctx.fillRect(0, 0, LABEL_WIDTH, HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'; ctx.beginPath(); ctx.moveTo(LABEL_WIDTH - .5, 0); ctx.lineTo(LABEL_WIDTH - .5, HEIGHT); ctx.stroke()
      ctx.fillStyle = '#9da3b0'; ctx.font = '600 10.5px Inter, system-ui, sans-serif'; ctx.fillText(t('Chord'), 10, 16)
      ctx.restore()
    }
    drawRef.current = draw
    draw()
  }, [props.project, pxPerBeat, selected, ppq, state.clips, wrapResizeVersion, locale, t, LABEL_WIDTH, keySig.root, keySig.scale])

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

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  function pointer(event: React.PointerEvent | React.MouseEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top }
  }

  function findClipAt(x: number, y: number) {
    if (y > 14 && (y < CLIP_TOP - 5 || y > CLIP_TOP + CLIP_HEIGHT + 6)) return null
    for (const clip of state.clips) {
      const x1 = xForTick(clip.start_ticks)
      const x2 = xForTick(clipEnd(clip))
      if (x >= x1 - 3 && x <= x2 + 3) return clip
    }
    return null
  }

  function findChordAt(clip: ChordClip, x: number) {
    const tick = tickForX(x)
    const cycle = Math.max(1, clip.duration_ticks)
    if (tick < clip.start_ticks || tick >= clipEnd(clip)) return null
    const local = (tick - clip.start_ticks) % cycle
    return sortedChords(clip).find(chord => chord.start_ticks <= local && local < chord.start_ticks + chord.duration_ticks) || null
  }

  function hitTest(x: number, y: number): { kind: 'loop-button' | 'chord-end' | 'clip-end' | 'loop-end' | 'insert' | 'chord' | 'clip'; clip: ChordClip; chord?: ChordEvent } | null {
    const clip = findClipAt(x, y)
    if (!clip) return null
    const baseX = xForTick(clip.start_ticks)
    const cycleW = Math.max(8, (clip.duration_ticks / ppq) * pxPerBeat)
    const totalW = cycleW * ((clip.loop_count || 0) + 1)
    const laneWidth = canvasRef.current?.getBoundingClientRect().width || 0
    const loopBtnW = 58
    const loopX = Math.max(LABEL_WIDTH + 6, Math.min(baseX + totalW - loopBtnW - 4, laneWidth - loopBtnW - 8))
    if ((clip.loop_count || 0) === 0 && totalW > 86 && y <= 16 && x >= loopX && x <= loopX + loopBtnW) return { kind: 'loop-button', clip }
    if (Math.abs(x - (baseX + totalW)) <= 6) return { kind: (clip.loop_count || 0) ? 'loop-end' : 'clip-end', clip }
    const chord = findChordAt(clip, x)
    if (chord) {
      const repeatIndex = Math.floor((tickForX(x) - clip.start_ticks) / clip.duration_ticks)
      const occurrenceX = baseX + repeatIndex * cycleW
      const chordEndX = occurrenceX + ((chord.start_ticks + chord.duration_ticks) / clip.duration_ticks) * cycleW
      if (repeatIndex === 0 && Math.abs(x - chordEndX) <= 5) return { kind: 'chord-end', clip, chord }
      const next = sortedChords(clip).find(item => item.start_ticks >= chord.start_ticks + chord.duration_ticks)
      if (repeatIndex === 0 && (!next || next.start_ticks > chord.start_ticks + chord.duration_ticks + 1) && x >= chordEndX && x <= chordEndX + 16) return { kind: 'insert', clip, chord }
      return { kind: 'chord', clip, chord }
    }
    const ordered = sortedChords(clip)
    for (let index = 0; index < ordered.length; index++) {
      const item = ordered[index]
      const chordEndTicks = item.start_ticks + item.duration_ticks
      const chordEndX = baseX + (chordEndTicks / clip.duration_ticks) * cycleW
      if (Math.abs(x - chordEndX) <= 5) return { kind: 'chord-end', clip, chord: item }
      const next = ordered[index + 1]
      if (chordEndTicks < clip.duration_ticks - 1 && (!next || next.start_ticks > chordEndTicks + 1) && x >= chordEndX && x <= chordEndX + 16) {
        return { kind: 'insert', clip, chord: item }
      }
    }
    return { kind: 'clip', clip }
  }

  function cloneChordClip(clip: ChordClip): ChordClip {
    return JSON.parse(JSON.stringify(clip))
  }

  function freshChordClip(clip: ChordClip, startTicks: number): ChordClip {
    return {
      ...cloneChordClip(clip),
      id: `chordclip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
      start_ticks: Math.max(0, Math.round(startTicks)),
      chords: clip.chords.map(chord => ({ ...JSON.parse(JSON.stringify(chord)), id: `chord_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}` })),
    }
  }

  function chordClipOverlaps(candidate: ChordClip, ignoreId = '') {
    const candidateEnd = candidate.start_ticks + candidate.duration_ticks * ((candidate.loop_count || 0) + 1)
    return state.clips.some(clip => clip.id !== ignoreId && candidate.start_ticks < clipEnd(clip) && candidateEnd > clip.start_ticks)
  }

  function copyChordClip(clipId: string) {
    const clip = state.clips.find(item => item.id === clipId)
    if (!clip) return
    chordClipboardRef.current = cloneChordClip(clip)
    setMenu(null)
  }

  function pasteChordClip(ticks: number) {
    const clipboard = chordClipboardRef.current
    if (!clipboard) return
    const candidate = freshChordClip(clipboard, snapTick(ticks))
    if (chordClipOverlaps(candidate)) {
      setError(t('Chord clips cannot overlap; choose an empty timeline range'))
      setMenu(null)
      return
    }
    setError('')
    props.updateProject(project => {
      const track = chordTrack(project)
      track.clips.push(candidate)
      track.clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
    }, false, false, `chord-paste-${candidate.id}`)
    setSelected({ clipId: candidate.id, chordId: candidate.chords[0]?.id || '' })
    setMenu(null)
  }

  function duplicateChordClipAtEnd(clipId: string) {
    const source = state.clips.find(item => item.id === clipId)
    if (!source) return
    const candidate = freshChordClip(source, clipEnd(source))
    if (chordClipOverlaps(candidate, source.id)) {
      setError(t('Chord clips cannot overlap; choose an empty timeline range'))
      return
    }
    setError('')
    props.updateProject(project => {
      const track = chordTrack(project)
      track.clips.push(candidate)
      track.clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
    }, false, false, `chord-duplicate-${source.id}`)
    setSelected({ clipId: candidate.id, chordId: candidate.chords[0]?.id || '' })
    setMenu(null)
  }

  function deleteChordClipById(clipId: string) {
    props.updateProject(project => {
      const track = chordTrack(project)
      track.clips = track.clips.filter(clip => clip.id !== clipId)
    }, false, false, `chord-delete-${clipId}`)
    if (selected?.clipId === clipId) setSelected(null)
    setMenu(null)
  }

  function createClipAt(x: number) {
    const measure = ticksForBar(props.project, barForTick(props.project, tickForX(x)))
    const candidate = makeDefaultChordClip(props.project, measure)
    const overlap = state.clips.some(clip => measure < clipEnd(clip) && measure + candidate.duration_ticks > clip.start_ticks)
    if (overlap) {
      setError(t('Chord clips cannot overlap; choose an empty timeline range'))
      return
    }
    setError('')
    props.updateProject(project => {
      chordTrack(project).clips.push(candidate)
    }, false)
    setSelected({ clipId: candidate.id, chordId: candidate.chords[0].id })
  }

  function onPointerDown(event: React.PointerEvent) {
    if (dragRef.current) return
    setMenu(null)
    const pos = pointer(event)
    if (pos.x < LABEL_WIDTH || event.button !== 0) return
    const hit = hitTest(pos.x, pos.y)
    if (!hit) {
      setSelected(null)
      return
    }
    if (hit.kind === 'loop-button') {
      props.updateProject(project => {
        const clip = chordTrack(project).clips.find(item => item.id === hit.clip.id)
        if (!clip) return
        const nextLoops = Math.max(1, (clip.loop_count || 0) + 1)
        const nextEnd = clip.start_ticks + clip.duration_ticks * (nextLoops + 1)
        const overlaps = chordTrack(project).clips.some(other => other.id !== clip.id && clip.start_ticks < clipEnd(other) && nextEnd > other.start_ticks)
        if (!overlaps) clip.loop_count = nextLoops
      }, false)
      return
    }
    if (hit.kind === 'insert' && hit.chord) {
      let insertedChordId = ''
      props.updateProject(project => {
        const clip = chordTrack(project).clips.find(item => item.id === hit.clip.id)
        if (!clip) return
        const ordered = sortedChords(clip)
        const index = ordered.findIndex(item => item.id === hit.chord!.id)
        const anchor = ordered[index]
        const start = anchor.start_ticks + anchor.duration_ticks
        const nextStart = index + 1 < ordered.length ? ordered[index + 1].start_ticks : clip.duration_ticks
        let insertStart = start
        let duration = Math.min(anchor.duration_ticks, nextStart - start)
        if (duration <= 0) {
          if (anchor.duration_ticks >= 2) {
            const original = anchor.duration_ticks
            anchor.duration_ticks = Math.floor(original / 2)
            insertStart = anchor.start_ticks + anchor.duration_ticks
            duration = original - anchor.duration_ticks
          } else if (index + 1 === ordered.length) {
            const nextNeighborStart = chordTrack(project).clips
              .filter(other => other.id !== clip.id && other.start_ticks >= clip.start_ticks)
              .reduce((minStart, other) => Math.min(minStart, other.start_ticks), Infinity)
            const maxSingleDuration = Number.isFinite(nextNeighborStart)
              ? Math.floor((nextNeighborStart - clip.start_ticks) / ((clip.loop_count || 0) + 1))
              : Infinity
            const room = maxSingleDuration - start
            if (room < 1) return
            duration = Math.min(project.ppq, room)
            clip.duration_ticks = Math.max(clip.duration_ticks, start + duration)
          } else return
        }
        const chord = { ...JSON.parse(JSON.stringify(anchor)), id: `chord_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`, start_ticks: insertStart, duration_ticks: duration }
        clip.chords.push(chord)
        insertedChordId = chord.id
      }, false)
      if (insertedChordId) setSelected({ clipId: hit.clip.id, chordId: insertedChordId })
      return
    }
    if ((hit.kind === 'chord-end' || hit.kind === 'clip-end' || hit.kind === 'loop-end')) {
      props.beginTransaction()
      dragRef.current = {
        kind: hit.kind,
        clipId: hit.clip.id,
        chordId: hit.chord?.id,
        startX: pos.x,
        originalDuration: hit.kind === 'chord-end' ? hit.chord!.duration_ticks : hit.clip.duration_ticks,
        originalStart: hit.clip.start_ticks,
        originalLoops: hit.clip.loop_count || 0,
        moved: false,
      }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    if (hit.chord) setSelected({ clipId: hit.clip.id, chordId: hit.chord.id })
    else setSelected({ clipId: hit.clip.id, chordId: '' })
    props.beginTransaction()
    dragRef.current = {
      kind: 'clip-move',
      clipId: hit.clip.id,
      startX: pos.x,
      originalDuration: hit.clip.duration_ticks,
      originalStart: hit.clip.start_ticks,
      originalLoops: hit.clip.loop_count || 0,
      moved: false,
    }
    canvasRef.current?.setPointerCapture(event.pointerId)
  }

  function onDoubleClick(event: React.MouseEvent) {
    const pos = pointer(event)
    if (pos.x < LABEL_WIDTH) return
    if (!findClipAt(pos.x, pos.y)) createClipAt(pos.x)
  }

  function onPointerMove(event: React.PointerEvent) {
    const pos = pointer(event)
    const drag = dragRef.current
    if (!drag) {
      const hit = hitTest(pos.x, pos.y)
      if (canvasRef.current) canvasRef.current.style.cursor = hit?.kind.endsWith('end') ? 'ew-resize' : hit?.kind === 'insert' || hit?.kind === 'loop-button' ? 'copy' : hit ? 'grab' : 'default'
      return
    }
    const rawDeltaTicks = ((pos.x - drag.startX) / pxPerBeat) * ppq
    const step = gridStepTicks(props.timeline, ppq)
    const deltaTicks = drag.kind === 'clip-move'
      ? (step === null ? Math.round(rawDeltaTicks) : Math.round(rawDeltaTicks / step) * step)
      : Math.round(rawDeltaTicks)
    if (Math.abs(rawDeltaTicks) > 2) drag.moved = true
    if (!drag.moved) return
    props.updateProject(project => {
      const clip = chordTrack(project).clips.find(item => item.id === drag.clipId)
      if (!clip) return
      if (drag.kind === 'clip-move') {
        const start = Math.max(0, drag.originalStart + deltaTicks)
        const end = start + clip.duration_ticks * ((clip.loop_count || 0) + 1)
        const overlaps = chordTrack(project).clips.some(other => other.id !== clip.id && start < other.start_ticks + other.duration_ticks * ((other.loop_count || 0) + 1) && end > other.start_ticks)
        if (!overlaps) clip.start_ticks = start
        return
      }
      if (drag.kind === 'chord-end' && drag.chordId) {
        const ordered = sortedChords(clip)
        const index = ordered.findIndex(item => item.id === drag.chordId)
        const chord = ordered[index]
        if (!chord) return
        const nextStart = index + 1 < ordered.length ? ordered[index + 1].start_ticks : clip.duration_ticks
        const maxDuration = Math.max(1, nextStart - chord.start_ticks)
        chord.duration_ticks = Math.max(1, Math.min(maxDuration, drag.originalDuration + deltaTicks))
      } else if (drag.kind === 'clip-end') {
        const lastEnd = Math.max(1, ...clip.chords.map(chord => chord.start_ticks + chord.duration_ticks))
        const nextNeighborStart = chordTrack(project).clips
          .filter(other => other.id !== clip.id && other.start_ticks >= clip.start_ticks)
          .reduce((minStart, other) => Math.min(minStart, other.start_ticks), Infinity)
        const maxDuration = Number.isFinite(nextNeighborStart)
          ? Math.max(lastEnd, Math.floor((nextNeighborStart - clip.start_ticks) / ((clip.loop_count || 0) + 1)))
          : Infinity
        clip.duration_ticks = Math.max(lastEnd, Math.min(maxDuration, drag.originalDuration + deltaTicks))
      } else if (drag.kind === 'loop-end') {
        const nextNeighborStart = chordTrack(project).clips
          .filter(other => other.id !== clip.id && other.start_ticks >= clip.start_ticks)
          .reduce((minStart, other) => Math.min(minStart, other.start_ticks), Infinity)
        const maxLoops = Number.isFinite(nextNeighborStart)
          ? Math.max(0, Math.floor((nextNeighborStart - clip.start_ticks) / Math.max(1, clip.duration_ticks)) - 1)
          : 128
        clip.loop_count = Math.min(Math.min(128, maxLoops), Math.max(0, drag.originalLoops + Math.round(deltaTicks / Math.max(1, clip.duration_ticks))))
      }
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

  function onContextMenu(event: React.MouseEvent) {
    event.preventDefault()
    const pos = pointer(event)
    if (pos.x < LABEL_WIDTH) return
    const hit = hitTest(pos.x, pos.y)
    setMenu({ x: event.clientX, y: event.clientY, clipId: hit?.clip.id || null, ticks: tickForX(pos.x) })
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
      props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaY * 2 + deltaX * 2) }, { sourceId: 'chord' })
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    canvas.addEventListener('wheel', listener, { passive: false })
    return () => canvas.removeEventListener('wheel', listener)
  }, [])

  const chordKeyHandlerRef = useRef<(event: KeyboardEvent) => void>(() => {})
  chordKeyHandlerRef.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
    const target = event.target instanceof Element ? event.target : null
    if (
      target?.closest('input,textarea,select,button,[role="button"],[role="listbox"],[role="option"],[contenteditable]:not([contenteditable="false"]),[role="dialog"],.chord-editor-panel,.chord-lane-controls,.chord-context-menu')
      || !selected
    ) return
    if (!matchesShortcut(event, 'arrangement.delete')) return
    const active = document.activeElement
    const focusedInsideLane = Boolean(active && laneRef.current?.contains(active))
    const hoveringOtherPanel = Boolean(
      document.querySelector(
        '.piano-roll-shell:hover, .general-midi-editor:hover, .automation-panel:hover, .tempo-lane:hover, .signature-lane:hover, .video-lane:hover, .track-list:hover, .mixer-panel:hover',
      ),
    )
    const hoveredArrangement = document.querySelector('.arrangement-view:hover') as HTMLElement | null
    const hoveringArrangementBody = Boolean(hoveredArrangement && !laneRef.current?.matches(':hover'))
    if ((hoveringOtherPanel || hoveringArrangementBody) && !focusedInsideLane) return
    if (selected.chordId) {
      const clip = state.clips.find(item => item.id === selected.clipId)
      if (!clip) return
      if (clip.chords.length <= 1) {
        event.preventDefault()
        event.stopImmediatePropagation()
        return
      }
      props.updateProject(project => {
        const targetClip = chordTrack(project).clips.find(item => item.id === selected.clipId)
        if (targetClip && targetClip.chords.length > 1) {
          targetClip.chords = targetClip.chords.filter(chord => chord.id !== selected.chordId)
        }
      }, false, false, `chord-event-delete-${selected.clipId}-${selected.chordId}`)
      setSelected(null)
      event.preventDefault(); event.stopImmediatePropagation()
      return
    }
    props.updateProject(project => {
      const track = chordTrack(project)
      track.clips = track.clips.filter(clip => clip.id !== selected.clipId)
    }, false, false, `chord-delete-${selected.clipId}`)
    setSelected(null)
    event.preventDefault(); event.stopImmediatePropagation()
  }

  useEffect(() => {
    const listener = (event: KeyboardEvent) => chordKeyHandlerRef.current(event)
    window.addEventListener('keydown', listener, true)
    return () => window.removeEventListener('keydown', listener, true)
  }, [])

  const selectedClip = selected ? state.clips.find(clip => clip.id === selected.clipId) : undefined
  const selectedChord = selectedClip?.chords.find(chord => chord.id === selected?.chordId)
  const chordEditorStyle = (() => {
    if (!selectedClip || !selectedChord) return undefined
    const laneRect = laneRef.current?.getBoundingClientRect()
    if (!laneRect) return undefined
    const chordStartTicks = selectedClip.start_ticks + selectedChord.start_ticks
    const chordCenterX = laneRect.left + xForTick(chordStartTicks + selectedChord.duration_ticks * 0.5)
    const popW = 470
    const left = Math.max(12, Math.min(window.innerWidth - popW - 12, chordCenterX - popW * 0.35))
    const top = Math.min(window.innerHeight - 150, laneRect.bottom + 6)
    return { left: `${Math.round(left)}px`, top: `${Math.round(top)}px`, bottom: 'auto', transform: 'none' } as React.CSSProperties
  })()

  return (
    <div className="chord-lane" ref={laneRef} style={{ '--lane-label-w': `${LABEL_WIDTH}px` } as React.CSSProperties}>
      <canvas ref={canvasRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onLostPointerCapture={onPointerCancel} onDoubleClick={onDoubleClick} onContextMenu={onContextMenu} />
      {(() => {
        const px = Math.floor(xForTick(props.playheadTicks))
        return <div ref={playheadOverlayRef} className="global-lane-playhead" style={{ transform: `translateX(${px}px)`, display: px >= LABEL_WIDTH ? undefined : 'none' }} aria-hidden="true" />
      })()}
      <div className="chord-lane-controls" style={{ width: Math.max(56, LABEL_WIDTH - 12) }} onPointerDown={event => event.stopPropagation()}>
        <button className={state.mute ? 'toggle active' : 'toggle'} title={t('Mute chord track')} onClick={() => props.updateProject(project => { chordTrack(project).mute = !chordTrack(project).mute }, false)}>M</button>
        <span className="lane-vol-icon" aria-hidden="true">{state.mute || state.volume <= 0.001 ? <VolumeX size={11} /> : <Volume2 size={11} />}</span>
        <DawSlider
          title={`${t('Chord volume')} ${gainToDbText(state.volume)}`}
          min={0}
          max={2}
          step={0.01}
          defaultValue={0.8}
          value={state.volume}
          showValue={false}
          onChange={value => props.updateProject(project => { chordTrack(project).volume = value }, false, undefined, 'chord-volume')}
        />
        <span className="lane-vol-db mono">{gainToDbText(state.volume)}</span>
      </div>
      {menu && (() => {
        const menuClip = menu.clipId ? state.clips.find(item => item.id === menu.clipId) : null
        return (
          <div ref={menuRef} className="piano-context-menu chord-context-menu" style={{ left: Math.min(menu.x, window.innerWidth - 190), top: Math.min(menu.y, window.innerHeight - 150) }} onClick={event => event.stopPropagation()}>
            {menu.clipId && <button onClick={() => copyChordClip(menu.clipId!)}>{t('Copy chord clip')}</button>}
            <button disabled={!chordClipboardRef.current} onClick={() => pasteChordClip(menu.ticks)}>{t('Paste chord clip here')}</button>
            {menu.clipId && <button onClick={() => duplicateChordClipAtEnd(menu.clipId!)}>{t('Duplicate chord clip')}</button>}
            {menuClip && (menuClip.loop_count || 0) > 0 && (
              <button onClick={() => {
                props.updateProject(project => {
                  const target = chordTrack(project).clips.find(item => item.id === menuClip.id)
                  if (target) target.loop_count = 0
                }, false)
                setMenu(null)
              }}>{t('Remove loop')}</button>
            )}
            {menu.clipId && <button className="danger" onClick={() => deleteChordClipById(menu.clipId!)}>{t('Delete chord clip')}</button>}
          </div>
        )
      })()}
      {error && <div className="chord-lane-error" onClick={() => setError('')}>{error}</div>}
      {selectedClip && selectedChord && (
        <div ref={chordEditorRef} className="chord-editor-panel chord-editor-popover" style={chordEditorStyle} onClick={event => event.stopPropagation()}>
          <div className="chord-editor-head">
            <div className="chord-editor-title">
              <strong>{t('Chord')}</strong>
              <span className="chord-editor-symbol">{chordLabel(selectedChord, keySig.root, keySig.scale)}</span>
            </div>
            <div className="chord-editor-head-actions">
              <button type="button" className="chord-audition-btn" title={t('Audition chord')} onClick={() => auditionChordEvent(selectedChord)}>
                <Volume2 size={12} aria-hidden="true" />
                <span>{t('Audition')}</span>
              </button>
              <button
                type="button"
                className="chord-delete-btn"
                disabled={selectedClip.chords.length <= 1}
                title={selectedClip.chords.length <= 1 ? t('Keep at least one chord in clip') : t('Delete chord')}
                onClick={() => {
                  if (selectedClip.chords.length <= 1) return
                  props.updateProject(project => {
                    const targetClip = chordTrack(project).clips.find(item => item.id === selectedClip.id)
                    if (targetClip && targetClip.chords.length > 1) {
                      targetClip.chords = targetClip.chords.filter(chord => chord.id !== selectedChord.id)
                    }
                  }, false, false, `chord-event-delete-${selectedClip.id}-${selectedChord.id}`)
                  setSelected(null)
                }}
              >
                <Trash2 size={12} aria-hidden="true" />
                <span>{t('Delete')}</span>
              </button>
              <button type="button" className="chord-close-btn" aria-label={t('Close chord editor')} onClick={() => setSelected(null)}><X size={13} /></button>
            </div>
          </div>
          <div className="chord-editor-controls">
            <label>{t('Root')}
              <DawSelect
                compact
                ariaLabel={t('Chord root')}
                value={String(selectedChord.root)}
                options={keyRootNames.map((name, index) => ({ value: String(index), label: name }))}
                onChange={value => props.updateProject(project => {
                  const chord = chordTrack(project).clips.find(item => item.id === selectedClip.id)?.chords.find(item => item.id === selectedChord.id)
                  if (chord) chord.root = Number(value)
                }, false)}
              />
            </label>
            <label>{t('Quality')}
              <DawSelect
                compact
                ariaLabel={t('Chord quality')}
                value={selectedChord.quality}
                options={Object.keys(CHORD_QUALITY_INTERVALS).map(quality => ({ value: quality, label: t(CHORD_QUALITY_LABELS[quality] || quality.replace(/_/g, ' ')) }))}
                onChange={value => props.updateProject(project => {
                  const chord = chordTrack(project).clips.find(item => item.id === selectedClip.id)?.chords.find(item => item.id === selectedChord.id)
                  if (chord) chord.quality = value
                }, false)}
              />
            </label>
            <label>{t('Bass')}
              <DawSelect
                compact
                ariaLabel={t('Chord bass')}
                value={String(selectedChord.bass_pc ?? '')}
                options={[
                  { value: '', label: t('Root position') },
                  ...keyRootNames.map((name, index) => ({ value: String(index), label: name })),
                ]}
                onChange={value => props.updateProject(project => {
                  const chord = chordTrack(project).clips.find(item => item.id === selectedClip.id)?.chords.find(item => item.id === selectedChord.id)
                  if (chord) chord.bass_pc = value === '' ? null : Number(value)
                }, false)}
              />
            </label>
            <button type="button" className={showBassKeyboard ? 'toggle active chord-bass-toggle' : 'toggle chord-bass-toggle'} aria-expanded={showBassKeyboard} onClick={() => setShowBassKeyboard(value => !value)}>
              <Piano size={12} aria-hidden="true" />
              <span>{t('Key picker')}</span>
            </button>
          </div>
          {showBassKeyboard && <div className="chord-bass-picker" aria-label={t('Bass keyboard')}>
            <div className="chord-bass-keyboard" role="group" aria-label={t('Bass pitch-class keyboard')}>
              {[0, 2, 4, 5, 7, 9, 11].map((pc, index) => <button
                key={pc}
                aria-label={t('Bass pitch {pitch}', { pitch: keyRootNames[pc] })}
                className={`chord-bass-key white${selectedChord.bass_pc === pc ? ' selected' : ''}${selectedChord.root === pc ? ' root' : ''}`}
                style={{ left: index * 28 }}
                onClick={() => props.updateProject(project => {
                  const chord = chordTrack(project).clips.find(item => item.id === selectedClip.id)?.chords.find(item => item.id === selectedChord.id)
                  if (chord) chord.bass_pc = pc
                }, false)}
              ><span>{keyRootNames[pc]}</span></button>)}
              {[1, 3, 6, 8, 10].map((pc, index) => <button
                key={pc}
                aria-label={t('Bass pitch {pitch}', { pitch: keyRootNames[pc] })}
                className={`chord-bass-key black black-${index}${selectedChord.bass_pc === pc ? ' selected' : ''}${selectedChord.root === pc ? ' root' : ''}`}
                onClick={() => props.updateProject(project => {
                  const chord = chordTrack(project).clips.find(item => item.id === selectedClip.id)?.chords.find(item => item.id === selectedChord.id)
                  if (chord) chord.bass_pc = pc
                }, false)}
              />
              )}
            </div>
            <button aria-label={t('Clear bass inversion')} onClick={() => props.updateProject(project => {
              const chord = chordTrack(project).clips.find(item => item.id === selectedClip.id)?.chords.find(item => item.id === selectedChord.id)
              if (chord) chord.bass_pc = null
            }, false)}>{t('Root position')}</button>
          </div>}
        </div>
      )}
    </div>
  )
}
