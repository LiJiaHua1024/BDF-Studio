import { Fragment, type ReactNode, useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, ChevronLeft, ChevronRight, ExternalLink, Headphones, Heart, Info, Power, Redo2, Undo2, X } from 'lucide-react'
import type { BuiltInEffectType, BusTrack, EffectInstance, FxChainPreset, FxLibraryState, LoudnessReading, PluginDescriptor, ExternalPluginParameterMetadata, PluginHostCapabilities, PluginScanResult, Project, SendRoute, Track } from '../types'
import { projectMasterVolume } from '../types'
import LevelMeter from './LevelMeter'
import LoudnessMeter from './LoudnessMeter'
import { api } from '../api'
import { subscribeServerEvent } from '../eventStream'
import { tr, useI18n } from '../i18n'
import { DawCheckbox, DawDisclosure, DawKnob, DawSelect, DawSlider, DraftNumberInput } from './daw'
import { isImeComposing } from '../shortcuts'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { MASTER_OUTPUT_TARGET, activeSends, routingOutputTarget, routingPatchCreatesCycle } from '../routing'

const FX_CLIPBOARD_STORAGE_KEY = 'bdf_studio_fx_chain_clipboard'

interface Props {
  project: Project
  playing?: boolean
  selectedTrackId?: string
  onSelect(trackId: string): void
  onPatchTrack(trackId: string, patch: Partial<Track>): void
  onPatchBus?(busId: string, patch: Partial<BusTrack>): void
  onAddBus?(): void
  onDeleteBus?(busId: string): void
  onUndo?(): void
  onRedo?(): void
  canUndo?: boolean
  canRedo?: boolean
  onMasterVolume(volume: number): void
  onChordTrackPatch?(patch: { mute?: boolean; volume?: number }): void
  onVideoTrackPatch?(patch: { mute?: boolean; solo?: boolean; volume?: number }): void
  onMasterEffects?(effects: EffectInstance[]): void
  onRoomSizeChange?(roomSize: 'studio_8' | 'choir_16' | 'church_30'): void
  onSoloTrack(trackId: string, additive: boolean): void
  getTrackLevel?(trackId: string): number
  getMasterLevel?(): number
  getMasterStereoLevels?(): [number, number]
  getLoudness?(): LoudnessReading
  onResetLoudness?(): void
  getCompressorMeter?(effectId: string): { active: boolean; inputDb: number; gainReductionDb: number }
  getLimiterMeter?(effectId: string): { active: boolean; outputDb: number; gainReductionDb: number }
  getEqSpectrum?(effectId: string): { active: boolean; data: Uint8Array; sampleRate: number }
  audioInputDevices?: MediaDeviceInfo[]
  midiInputDevices?: { id: string; name: string }[]
  midiAccessState?: 'idle' | 'connecting' | 'connected' | 'denied'
  onConnectMidi?(): void
  audioInputForTrack?(trackId: string): string
  audioInputChannelForTrack?(trackId: string): number
  onAudioInputChange?(trackId: string, deviceId: string): void
  onAudioInputChannelChange?(trackId: string, channel: number): void
  inputMonitorActive?(trackId: string): boolean
  inputMonitorError?(trackId: string): string
  onInputMonitorToggle?(trackId: string): void
  onPopOut?(): void
  onClose?(): void
  onProjectAdopted?(project: Project, undoBase?: Project): void
  onFlushSave?: () => Promise<boolean>
  isSubWindow?: boolean
  layoutSyncKey?: string
  /** Main-window dock only: true while the Studio Inspector drawer owns the right edge. */
  studioDrawerOpen?: boolean
  /** Main-window dock only: collapse the Studio Inspector before a docked FX/routing panel takes the right edge. */
  onDockedPanelOpen?(): void
}

function defaultEq3(): EffectInstance {
  return {
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    type: 'eq3',
    active: true,
    bypassed: false,
    eq3: {
      low: { frequency_hz: 200, gain_db: 0, q: 0.707 },
      mid: { frequency_hz: 1000, gain_db: 0, q: 0.9 },
      high: { frequency_hz: 6000, gain_db: 0, q: 0.707 },
    },
  }
}

function defaultCompressor(): EffectInstance {
  return {
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    type: 'vocal_compressor',
    active: true,
    bypassed: false,
    vocal_compressor: { threshold_db: -18, ratio: 3, attack_ms: 12, release_ms: 180, makeup_db: 0, knee_db: 12 },
  }
}


function defaultReverb(): EffectInstance {
  return {
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    type: 'studio_reverb',
    active: true,
    bypassed: false,
    studio_reverb: { preset: 'room', wet_percent: 20 },
  }
}


function defaultDeEsser(): EffectInstance {
  return {
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    type: 'vocal_deesser',
    active: true,
    bypassed: false,
    vocal_deesser: { threshold_db: -30, frequency_hz: 6000, listen: false },
  }
}


function defaultVocalEq(): EffectInstance {
  return {
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    type: 'vocal_eq',
    active: true,
    bypassed: false,
    vocal_eq: { preset: 'lead' },
  }
}

function defaultLimiter(): EffectInstance {
  return {
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    type: 'master_limiter',
    active: true,
    bypassed: false,
    master_limiter: { gain_db: 0, ceiling_db: -0.3, attack_ms: 1, release_ms: 100 },
  }
}

const effectFactories: Record<BuiltInEffectType, () => EffectInstance> = {
  eq3: defaultEq3,
  vocal_compressor: defaultCompressor,
  studio_reverb: defaultReverb,
  vocal_deesser: defaultDeEsser,
  vocal_eq: defaultVocalEq,
  master_limiter: defaultLimiter,
}

const vocalEqPresets = ['choir', 'backing', 'lead', 'bright'] as const

const reverbPresets = ['room', 'hall', 'church', 'cinematic'] as const

let effectChainClipboard: EffectInstance[] = []

function readEffectChainClipboard(): EffectInstance[] {
  const raw = safeStorageGet(FX_CLIPBOARD_STORAGE_KEY)
  if (raw) {
    try {
      const parsed = JSON.parse(raw)
      if (Array.isArray(parsed)) {
        effectChainClipboard = parsed as EffectInstance[]
        return effectChainClipboard
      }
    } catch {
      // Fall back to in-memory clipboard when stored payload is invalid.
    }
  }
  return effectChainClipboard
}

function writeEffectChainClipboard(effects: EffectInstance[]) {
  const cloned = JSON.parse(JSON.stringify(effects)) as EffectInstance[]
  effectChainClipboard = cloned
  safeStorageSet(FX_CLIPBOARD_STORAGE_KEY, JSON.stringify(cloned))
}

function numberValue(value: string, min: number, max: number, fallback: number): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? Math.max(min, Math.min(max, parsed)) : fallback
}

type EqBandKey = 'low' | 'mid' | 'high'

function rbjCoefficients(kind: EqBandKey, frequencyHz: number, gainDb: number, q: number, sampleRate: number) {
  const frequency = Math.min(frequencyHz, sampleRate * 0.45)
  const amplitude = Math.pow(10, gainDb / 40)
  const omega = 2 * Math.PI * frequency / sampleRate
  const sine = Math.sin(omega)
  const cosine = Math.cos(omega)
  if (kind === 'mid') {
    const alpha = sine / (2 * q)
    const b0 = 1 + alpha * amplitude
    const b1 = -2 * cosine
    const b2 = 1 - alpha * amplitude
    const a0 = 1 + alpha / amplitude
    const a1 = -2 * cosine
    const a2 = 1 - alpha / amplitude
    return [b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0]
  }
  const alpha = sine / Math.sqrt(2)
  const beta = 2 * Math.sqrt(amplitude) * alpha
  let b0: number, b1: number, b2: number, a0: number, a1: number, a2: number
  if (kind === 'high') {
    b0 = amplitude * ((amplitude + 1) + (amplitude - 1) * cosine + beta)
    b1 = -2 * amplitude * ((amplitude - 1) + (amplitude + 1) * cosine)
    b2 = amplitude * ((amplitude + 1) + (amplitude - 1) * cosine - beta)
    a0 = (amplitude + 1) - (amplitude - 1) * cosine + beta
    a1 = 2 * ((amplitude - 1) - (amplitude + 1) * cosine)
    a2 = (amplitude + 1) - (amplitude - 1) * cosine - beta
  } else {
    b0 = amplitude * ((amplitude + 1) - (amplitude - 1) * cosine + beta)
    b1 = 2 * amplitude * ((amplitude - 1) - (amplitude + 1) * cosine)
    b2 = amplitude * ((amplitude + 1) - (amplitude - 1) * cosine - beta)
    a0 = (amplitude + 1) + (amplitude - 1) * cosine + beta
    a1 = -2 * ((amplitude - 1) + (amplitude + 1) * cosine)
    a2 = (amplitude + 1) + (amplitude - 1) * cosine - beta
  }
  return [b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0]
}

function biquadDbAt(coefficients: number[], frequencyHz: number, sampleRate: number): number {
  const [b0, b1, b2, a1, a2] = coefficients
  const omega = 2 * Math.PI * frequencyHz / sampleRate
  const c1 = Math.cos(omega)
  const s1 = Math.sin(omega)
  const c2 = Math.cos(2 * omega)
  const s2 = Math.sin(2 * omega)
  const nr = b0 + b1 * c1 + b2 * c2
  const ni = -b1 * s1 - b2 * s2
  const dr = 1 + a1 * c1 + a2 * c2
  const di = -a1 * s1 - a2 * s2
  const magnitude = Math.sqrt((nr * nr + ni * ni) / Math.max(1e-12, dr * dr + di * di))
  return 20 * Math.log10(Math.max(1e-8, magnitude))
}

function EqGraph(props: {
  effect: EffectInstance
  focusedBand: EqBandKey
  active?: boolean
  onFocus(band: EqBandKey): void
  onPatchValues(band: EqBandKey, values: Partial<{ frequency_hz: number; gain_db: number; q: number }>): void
  getSpectrum?(effectId: string): { active: boolean; data: Uint8Array; sampleRate: number }
}) {
  const { t } = useI18n()
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const dragBand = useRef<{ band: EqBandKey; pointerId: number; dx: number; dy: number; startX: number; startY: number; startFreq: number; startGain: number; moved: boolean } | null>(null)
  const dragBandOrigin = useRef<{ band: EqBandKey; pointerId: number; startFreq: number; startGain: number; moved: boolean } | null>(null)
  const drawRef = useRef<() => void>(() => {})
  const propsRef = useRef(props)
  propsRef.current = props
  const defaults: Record<EqBandKey, { frequency_hz: number; gain_db: number; q: number }> = {
    low: { frequency_hz: 200, gain_db: 0, q: 0.707 },
    mid: { frequency_hz: 1000, gain_db: 0, q: 0.9 },
    high: { frequency_hz: 6000, gain_db: 0, q: 0.707 },
  }
  const eqPadY = 6
  const eqDisplayMaxDb = 28
  const freqForX = (x: number, width: number) => 20 * Math.pow(1000, Math.max(0, Math.min(1, x / Math.max(1, width))))
  const xForFreq = (frequency: number, width: number) => Math.log(frequency / 20) / Math.log(1000) * width
  const gainForY = (y: number, height: number) => {
    const usable = Math.max(1, height - eqPadY * 2)
    return Math.max(-24, Math.min(24, eqDisplayMaxDb - ((y - eqPadY) / usable) * (eqDisplayMaxDb * 2)))
  }
  const yForGain = (gain: number, height: number) => {
    const usable = Math.max(1, height - eqPadY * 2)
    return eqPadY + ((eqDisplayMaxDb - gain) / (eqDisplayMaxDb * 2)) * usable
  }
  const hitBand = (x: number, y: number, width: number, height: number): EqBandKey | null => {
    const eq = propsRef.current.effect.eq3
    if (!eq) return null
    let best: { band: EqBandKey; distance: number } | null = null
    for (const band of ['low', 'mid', 'high'] as const) {
      const hx = xForFreq(eq[band].frequency_hz, width)
      const hy = yForGain(eq[band].gain_db, height)
      const distance = Math.hypot(x - hx, y - hy)
      if (distance < 13 && (!best || distance < best.distance)) best = { band, distance }
    }
    return best?.band || null
  }

  useEffect(() => {
    let raf = 0
    const draw = () => {
      const canvas = canvasRef.current
      const eq = propsRef.current.effect.eq3
      if (canvas && eq) {
        const width = Math.max(1, canvas.clientWidth || 220)
        const height = 108
        const dpr = Math.max(1, window.devicePixelRatio || 1)
        if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
          canvas.width = Math.round(width * dpr)
          canvas.height = Math.round(height * dpr)
        }
        const ctx = canvas.getContext('2d')
        if (ctx) {
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
          ctx.clearRect(0, 0, width, height)
          ctx.fillStyle = '#0d1522'
          ctx.fillRect(0, 0, width, height)
          ctx.strokeStyle = 'rgba(226, 238, 255, 0.08)'
          ctx.lineWidth = 1
          const freqTicks: [number, string][] = [[50, '50'], [100, '100'], [200, '200'], [500, '500'], [1000, '1k'], [2000, '2k'], [5000, '5k'], [10000, '10k']]
          for (const [frequency] of freqTicks) {
            const x = xForFreq(frequency, width)
            ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, height); ctx.stroke()
          }
          for (const gain of [-18, -12, -6, 0, 6, 12, 18]) {
            const y = yForGain(gain, height)
            ctx.strokeStyle = gain === 0 ? 'rgba(226, 238, 255, 0.18)' : 'rgba(226, 238, 255, 0.07)'
            ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke()
          }
          const spectrum = propsRef.current.getSpectrum?.(propsRef.current.effect.id)
          if (spectrum?.active && spectrum.data.length) {
            ctx.fillStyle = 'rgba(64,142,255,.24)'
            for (let x = 0; x < width; x += 2) {
              const frequency = freqForX(x, width)
              const bin = Math.max(0, Math.min(spectrum.data.length - 1, Math.round(frequency / (spectrum.sampleRate / 2) * (spectrum.data.length - 1))))
              const amount = spectrum.data[bin] / 255
              const barHeight = amount * height * 0.82
              ctx.fillRect(x, height - barHeight, 1.5, barHeight)
            }
          }
          const sampleRate = spectrum?.sampleRate || 48000
          const coefficients = (['low', 'mid', 'high'] as const).map(band => rbjCoefficients(band, eq[band].frequency_hz, eq[band].gain_db, eq[band].q, sampleRate))
          ctx.strokeStyle = '#60c3ff'
          ctx.lineWidth = 1.9
          ctx.beginPath()
          for (let x = 0; x <= width; x += 2) {
            const frequency = freqForX(x, width)
            const db = coefficients.reduce((sum, item) => sum + biquadDbAt(item, frequency, sampleRate), 0)
            const y = yForGain(Math.max(-eqDisplayMaxDb, Math.min(eqDisplayMaxDb, db)), height)
            if (x === 0) ctx.moveTo(x, y)
            else ctx.lineTo(x, y)
          }
          ctx.stroke()
          ctx.fillStyle = 'rgba(180, 198, 224, 0.68)'
          ctx.font = '500 8.5px Inter, system-ui, sans-serif'
          for (const [frequency, label] of freqTicks) {
            const x = xForFreq(frequency, width)
            if (x > 20 && x < width - 14) ctx.fillText(label, x - 6, height - 3)
          }
          for (const gain of [18, 0, -18]) {
            const y = yForGain(gain, height)
            ctx.fillText(gain > 0 ? `+${gain}` : String(gain), 3, Math.max(9, Math.min(height - 11, y + 3)))
          }
          for (const band of ['low', 'mid', 'high'] as const) {
            const x = xForFreq(eq[band].frequency_hz, width)
            const y = yForGain(eq[band].gain_db, height)
            ctx.fillStyle = band === 'low' ? '#75d69c' : band === 'mid' ? '#ffd36e' : '#9fc7ff'
            ctx.strokeStyle = propsRef.current.focusedBand === band ? '#ffffff' : 'rgba(0,0,0,.7)'
            ctx.lineWidth = propsRef.current.focusedBand === band ? 2 : 1
            ctx.beginPath(); ctx.arc(x, y, 5.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke()
          }
        }
      }
      if (propsRef.current.active && typeof document !== 'undefined' && !document.hidden) {
        raf = requestAnimationFrame(draw)
      }
    }
    drawRef.current = draw
    draw()
    return () => cancelAnimationFrame(raf)
  }, [props.active, props.effect.eq3, props.focusedBand])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  const cancelEqDrag = (restoreValues: boolean, fallbackPointerId?: number) => {
    const drag = dragBand.current || dragBandOrigin.current
    dragBand.current = null
    dragBandOrigin.current = null
    const pointerId = drag?.pointerId ?? fallbackPointerId
    const canvas = canvasRef.current
    if (pointerId !== undefined) {
      try {
        if (canvas?.hasPointerCapture?.(pointerId)) {
          canvas.releasePointerCapture(pointerId)
        }
      } catch {
        // Ignore already-released pointer captures.
      }
    }
    if (drag && restoreValues && drag.moved) {
      propsRef.current.onPatchValues(drag.band, {
        frequency_hz: drag.startFreq,
        gain_db: drag.startGain,
      })
    }
  }

  useEffect(() => {
    const onBlur = () => cancelEqDrag(true)
    window.addEventListener('blur', onBlur)
    return () => window.removeEventListener('blur', onBlur)
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const onWheel = (event: WheelEvent) => {
      const rect = canvas.getBoundingClientRect()
      const band = hitBand(event.clientX - rect.left, event.clientY - rect.top, rect.width, rect.height)
      if (!band) return
      event.preventDefault()
      propsRef.current.onFocus(band)
      if (band === 'mid') {
        const current = propsRef.current.effect.eq3!.mid.q
        propsRef.current.onPatchValues('mid', { q: Math.max(0.1, Math.min(18, Math.round((current + (event.deltaY < 0 ? 0.1 : -0.1)) * 10) / 10)) })
      }
    }
    canvas.addEventListener('wheel', onWheel, { passive: false })
    return () => canvas.removeEventListener('wheel', onWheel)
  }, [])

  const patchFromPointer = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragBand.current
    if (!drag) return
    const rect = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - rect.left - drag.dx
    const y = event.clientY - rect.top - drag.dy
    props.onPatchValues(drag.band, {
      frequency_hz: Math.round(freqForX(x, rect.width)),
      gain_db: Math.round(gainForY(y, rect.height) * 10) / 10,
    })
  }
  return (
    <canvas
      ref={canvasRef}
      className="eq-graph"
      aria-label={t('interactive EQ spectrum graph')}
      onPointerDown={event => {
        if (event.button !== 0) return
        const rect = event.currentTarget.getBoundingClientRect()
        const band = hitBand(event.clientX - rect.left, event.clientY - rect.top, rect.width, rect.height)
        if (!band) return
        props.onFocus(band)
        const eq = props.effect.eq3!
        const handleX = xForFreq(eq[band].frequency_hz, rect.width)
        const handleY = yForGain(eq[band].gain_db, rect.height)
        dragBand.current = {
          band,
          pointerId: event.pointerId,
          dx: (event.clientX - rect.left) - handleX,
          dy: (event.clientY - rect.top) - handleY,
          startX: event.clientX,
          startY: event.clientY,
          startFreq: eq[band].frequency_hz,
          startGain: eq[band].gain_db,
          moved: false,
        }
        dragBandOrigin.current = {
          band,
          pointerId: event.pointerId,
          startFreq: eq[band].frequency_hz,
          startGain: eq[band].gain_db,
          moved: false,
        }
        event.currentTarget.setPointerCapture(event.pointerId)
      }}
      onPointerMove={event => {
        const drag = dragBand.current
        if (!drag || !(event.buttons & 1)) return
        if (!drag.moved && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) <= 1.5) return
        drag.moved = true
        if (dragBandOrigin.current) dragBandOrigin.current.moved = true
        patchFromPointer(event)
      }}
      onPointerUp={event => {
        if (event.button !== 0) return
        dragBand.current = null
        dragBandOrigin.current = null
        try {
          if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
            event.currentTarget.releasePointerCapture(event.pointerId)
          }
        } catch {
          // Ignore already-released pointer captures.
        }
      }}
      onPointerCancel={event => {
        dragBand.current = null
        cancelEqDrag(true, event.pointerId)
      }}
      onLostPointerCapture={() => cancelEqDrag(true)}
      onDoubleClick={event => {
        const rect = event.currentTarget.getBoundingClientRect()
        const band = hitBand(event.clientX - rect.left, event.clientY - rect.top, rect.width, rect.height)
        if (!band) return
        props.onFocus(band)
        props.onPatchValues(band, defaults[band])
      }}
      data-eq-graph="true"
    />
  )
}

function LimiterMonitor(props: {
  effect: EffectInstance
  active?: boolean
  getMeter?(effectId: string): { active: boolean; outputDb: number; gainReductionDb: number }
}) {
  const { locale, t } = useI18n()
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const drawRef = useRef<() => void>(() => {})
  const propsRef = useRef(props)
  propsRef.current = props

  useEffect(() => {
    let raf = 0
    const outputHistory: number[] = []
    const reductionHistory: number[] = []
    const draw = () => {
      const canvas = canvasRef.current
      if (!canvas) return
      const width = Math.max(1, canvas.clientWidth || 180)
      const height = 74
      const dpr = Math.max(1, window.devicePixelRatio || 1)
      if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
        canvas.width = Math.round(width * dpr)
        canvas.height = Math.round(height * dpr)
      }
      const ctx = canvas.getContext('2d')
      if (!ctx) return
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, width, height)
      ctx.fillStyle = '#0d1522'
      ctx.fillRect(0, 0, width, height)
      const reading = propsRef.current.getMeter?.(propsRef.current.effect.id) || { active: false, outputDb: -60, gainReductionDb: 0 }
      outputHistory.push(Math.max(-60, Math.min(0, reading.outputDb)))
      reductionHistory.push(Math.max(0, Math.min(24, reading.gainReductionDb)))
      const maxPoints = Math.max(12, Math.floor(width / 3))
      while (outputHistory.length > maxPoints) outputHistory.shift()
      while (reductionHistory.length > maxPoints) reductionHistory.shift()
      const yForDb = (db: number) => (0 - Math.max(-60, Math.min(0, db))) / 60 * height
      ctx.strokeStyle = 'rgba(226, 238, 255, 0.08)'
      ctx.lineWidth = 1
      ctx.fillStyle = 'rgba(176, 194, 222, 0.6)'
      ctx.font = '500 8px Inter, system-ui, sans-serif'
      for (const db of [-48, -36, -24, -12, 0]) {
        const y = yForDb(db)
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke()
        if (db < 0) ctx.fillText(String(db), width - 19, Math.max(9, y - 2))
      }
      const step = width / Math.max(1, maxPoints - 1)
      const offset = width - (outputHistory.length - 1) * step
      for (let index = 0; index < outputHistory.length; index++) {
        const x = offset + index * step
        const outputY = yForDb(outputHistory[index])
        ctx.fillStyle = 'rgba(87,157,255,.34)'
        ctx.fillRect(x, outputY, Math.max(1, step - 0.5), height - outputY)
        const reductionHeight = reductionHistory[index] / 24 * height
        ctx.fillStyle = 'rgba(255,190,73,.36)'
        ctx.fillRect(x, height - reductionHeight, Math.max(1, step - 0.5), reductionHeight)
      }
      const ceiling = propsRef.current.effect.master_limiter?.ceiling_db ?? -0.3
      const ceilingY = yForDb(ceiling)
      ctx.strokeStyle = '#ff6f8e'
      ctx.lineWidth = 1.4
      ctx.beginPath(); ctx.moveTo(0, ceilingY); ctx.lineTo(width, ceilingY); ctx.stroke()
      ctx.fillStyle = '#ffc2cf'
      ctx.font = '9px Inter, sans-serif'
      ctx.fillText(tr('{value}dB ceiling', { value: ceiling.toFixed(1) }), 4, Math.max(10, ceilingY + 10))
      ctx.fillStyle = reading.active ? '#bfe0ff' : '#7b8aa4'
      const reduction = reading.gainReductionDb
      ctx.fillText(reading.active ? `${tr('out')} ${reading.outputDb.toFixed(1)} dB  GR ${reduction.toFixed(1)} dB` : tr('inactive'), 4, height - 5)
      if (propsRef.current.active && typeof document !== 'undefined' && !document.hidden) {
        raf = requestAnimationFrame(draw)
      }
    }
    drawRef.current = draw
    draw()
    return () => cancelAnimationFrame(raf)
  }, [locale, props.active, props.effect.master_limiter?.ceiling_db])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  return <canvas ref={canvasRef} className="limiter-monitor" aria-label={t('limiter output and gain reduction monitor')} />
}

function CompressorMonitor(props: {
  effect: EffectInstance
  active?: boolean
  getMeter?(effectId: string): { active: boolean; inputDb: number; gainReductionDb: number }
  onThreshold(value: number): void
}) {
  const { t } = useI18n()
  const inputFill = useRef<HTMLDivElement | null>(null)
  const reductionFill = useRef<HTMLDivElement | null>(null)
  const inputText = useRef<HTMLElement | null>(null)
  const reductionText = useRef<HTMLElement | null>(null)
  const laneRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<{ pointerId: number; startThreshold: number } | null>(null)
  const onThresholdRef = useRef(props.onThreshold)
  onThresholdRef.current = props.onThreshold
  const getMeterRef = useRef(props.getMeter)
  getMeterRef.current = props.getMeter

  const cancelThresholdDrag = () => {
    const drag = dragRef.current
    if (!drag) return
    dragRef.current = null
    const lane = laneRef.current
    try {
      if (lane?.hasPointerCapture?.(drag.pointerId)) {
        lane.releasePointerCapture(drag.pointerId)
      }
    } catch {
      // Ignore already-released pointer captures.
    }
    onThresholdRef.current(drag.startThreshold)
  }

  useEffect(() => {
    const onBlur = () => cancelThresholdDrag()
    window.addEventListener('blur', onBlur)
    return () => window.removeEventListener('blur', onBlur)
  }, [])

  useEffect(() => {
    let raf = 0
    const tick = () => {
      const reading = getMeterRef.current?.(props.effect.id) || { active: false, inputDb: -60, gainReductionDb: 0 }
      const inputRatio = Math.max(0, Math.min(1, (reading.inputDb + 60) / 60))
      const reductionRatio = Math.max(0, Math.min(1, reading.gainReductionDb / 24))
      if (inputFill.current) inputFill.current.style.transform = `scaleY(${inputRatio})`
      if (reductionFill.current) reductionFill.current.style.transform = `scaleY(${reductionRatio})`
      if (inputText.current) inputText.current.textContent = reading.inputDb <= -59.95 ? '-∞' : `${reading.inputDb.toFixed(1)}dB`
      if (reductionText.current) reductionText.current.textContent = `-${reading.gainReductionDb.toFixed(1)}dB`
      if (props.active && typeof document !== 'undefined' && !document.hidden) {
        raf = requestAnimationFrame(tick)
      }
    }
    tick()
    return () => cancelAnimationFrame(raf)
  }, [props.active, props.effect.id])

  const threshold = props.effect.type === 'vocal_deesser'
    ? props.effect.vocal_deesser?.threshold_db ?? -30
    : props.effect.vocal_compressor?.threshold_db ?? -18
  const thresholdRatio = Math.max(0, Math.min(1, (threshold + 60) / 60))
  const updateFromPointer = (event: React.PointerEvent<HTMLDivElement>) => {
    const lane = event.currentTarget.getBoundingClientRect()
    const ratio = Math.max(0, Math.min(1, 1 - ((event.clientY - lane.top) / Math.max(1, lane.height))))
    props.onThreshold(Math.round((-60 + ratio * 60) * 2) / 2)
  }
  return (
    <div className="comp-monitor" aria-label={t('compressor input and gain reduction monitor')}>
      <div className="comp-monitor-copy">
        <span>{t('In')}</span>
        <em ref={inputText}>-∞</em>
      </div>
      <div className="comp-scale-ticks" aria-hidden="true">
        <span>0</span>
        <span>-12</span>
        <span>-24</span>
        <span>-36</span>
        <span>-48</span>
      </div>
      <div
        ref={laneRef}
        className="comp-meter-lane input"
        title={t('Drag vertically to set compressor threshold')}
        onPointerDown={event => {
          if (event.button !== 0) return
          dragRef.current = { pointerId: event.pointerId, startThreshold: threshold }
          event.currentTarget.setPointerCapture(event.pointerId)
          updateFromPointer(event)
        }}
        onPointerMove={event => {
          if (dragRef.current && (event.buttons & 1)) updateFromPointer(event)
        }}
        onPointerUp={event => {
          if (event.button !== 0) return
          dragRef.current = null
          try {
            if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
              event.currentTarget.releasePointerCapture(event.pointerId)
            }
          } catch {
            // Ignore already-released pointer captures.
          }
        }}
        onPointerCancel={() => cancelThresholdDrag()}
        onLostPointerCapture={() => cancelThresholdDrag()}
      >
        <div ref={inputFill} className="comp-meter-fill input" />
        <div className="comp-threshold-line" style={{ bottom: `${thresholdRatio * 100}%` }} />
      </div>
      <div className="comp-meter-lane reduction" title={t('Gain reduction — live compressor reduction in dB')}>
        <div ref={reductionFill} className="comp-meter-fill reduction" />
      </div>
      <div className="comp-monitor-copy">
        <div className="comp-monitor-stat">
          <span>GR</span>
          <em ref={reductionText}>-0.0dB</em>
        </div>
        <div className="comp-monitor-stat">
          <span>{t('Thresh')}</span>
          <em className="mono">{threshold.toFixed(1)}dB</em>
        </div>
      </div>
    </div>
  )
}

function FxLibraryModal(props: {
  library: FxLibraryState | null
  error: string
  canInsertExternalPlugin?: boolean
  onClose(): void
  onInsertEffect(kind: BuiltInEffectType): void
  onInsertExternalPlugin(plugin: PluginDescriptor): Promise<void>
  onApplyChain(chain: FxChainPreset): void
  onToggleLike(kind: BuiltInEffectType, liked: boolean): void
  onRenameChain(chain: FxChainPreset, name: string): void
  onDeleteChain(chain: FxChainPreset): void
}) {
  const { t } = useI18n()
  const [tab, setTab] = useState<'all' | 'likes' | 'recent' | 'chains' | 'plugins'>('all')
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('all')
  const [vendor, setVendor] = useState('all')
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const modalRef = useRef<HTMLElement | null>(null)
  const [pluginCapabilities, setPluginCapabilities] = useState<PluginHostCapabilities | null>(null)
  const [pluginScan, setPluginScan] = useState<PluginScanResult | null>(null)
  const [pluginScanPath, setPluginScanPath] = useState('')
  const [pluginScanning, setPluginScanning] = useState(false)
  const [pluginError, setPluginError] = useState('')
  const [pluginInsertingId, setPluginInsertingId] = useState('')
  useDismissibleLayer(true, props.onClose, modalRef)
  useEffect(() => {
    setConfirmDeleteId(null)
  }, [tab, vendor, category, query])
  useEffect(() => {
    if (confirmDeleteId === null) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopImmediatePropagation()
      setConfirmDeleteId(null)
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [confirmDeleteId])
  useEffect(() => {
    let cancelled = false
    api.pluginCapabilities().then(capabilities => {
      if (!cancelled) setPluginCapabilities(capabilities)
    }).catch(error => {
      if (!cancelled) setPluginError(error?.message || String(error))
    })
    return () => { cancelled = true }
  }, [])
  const scanPlugins = (paths: string[] = []) => {
    if (pluginScanning) return
    setPluginScanning(true)
    setPluginError('')
    api.scanPlugins(paths).then(result => {
      setPluginScan(result)
      if (!result.host.available) setPluginError(result.host.install_hint)
    }).catch(error => {
      setPluginError(error?.message || String(error))
    }).finally(() => setPluginScanning(false))
  }
  const insertPlugin = (plugin: PluginDescriptor) => {
    if (pluginInsertingId) return
    setPluginInsertingId(plugin.id)
    setPluginError('')
    props.onInsertExternalPlugin(plugin).catch(error => {
      setPluginError(error?.message || String(error))
    }).finally(() => setPluginInsertingId(''))
  }
  const effects = props.library?.effects || []
  const chains = props.library?.chains || []
  const likes = new Set(props.library?.likes || [])
  const categories = Array.from(new Set(effects.map(effect => effect.category)))
  const normalized = query.trim().toLowerCase()
  const recentRank = new Map((props.library?.recent || []).map((item, index) => [item.key, index]))
  let visibleEffects = effects.filter(effect => {
    if (vendor !== 'all' && effect.vendor !== vendor) return false
    if (category !== 'all' && effect.category !== category) return false
    if (normalized && !`${effect.name} ${effect.vendor} ${effect.category}`.toLowerCase().includes(normalized)) return false
    if (tab === 'likes' && !likes.has(effect.key)) return false
    if (tab === 'recent' && !recentRank.has(effect.key)) return false
    return true
  })
  if (tab === 'recent') visibleEffects = [...visibleEffects].sort((a, b) => (recentRank.get(a.key) ?? 999) - (recentRank.get(b.key) ?? 999))
  const visibleChains = chains.filter(chain => {
    if (vendor !== 'all' && chain.vendor !== vendor) return false
    if (normalized && !`${chain.name} ${chain.vendor} ${chain.description || ''}`.toLowerCase().includes(normalized)) return false
    return true
  })
  const visiblePlugins = (pluginScan?.plugins || []).filter(plugin => {
    if (vendor !== 'all' && (plugin.vendor || t('Unknown vendor')) !== vendor) return false
    return !normalized || `${plugin.name} ${plugin.vendor || ''} ${plugin.category || ''} ${plugin.path}`.toLowerCase().includes(normalized)
  })
  const showEffects = tab !== 'chains' && tab !== 'plugins'
  const showChains = tab === 'all' || tab === 'chains'
  return (
    <div className="fx-library-backdrop" role="presentation" onClick={props.onClose}>
      <section ref={modalRef} className="fx-library-modal" role="dialog" aria-label={t('FX Library')} onClick={event => event.stopPropagation()}>
        <header className="fx-library-head">
          <div>
            <strong>{t('FX Library')}</strong>
            <span>{t('Inserts process in series from top to bottom.')}</span>
          </div>
          <button type="button" aria-label={t('Close FX library')} className="fx-icon-button" onClick={props.onClose}>
            <X size={13} aria-hidden="true" />
          </button>
        </header>
        <div className="fx-library-toolbar">
          <input aria-label={t('Search FX library')} placeholder={t('Search effects and chains')} value={query} onChange={event => setQuery(event.target.value)} autoFocus />
          <DawSelect
            compact
            ariaLabel={t('FX type filter')}
            value={category}
            onChange={setCategory}
            disabled={tab === 'chains' || tab === 'plugins'}
            options={[
              { value: 'all', label: t('All types') },
              ...categories.map(item => ({ value: item, label: t(item) })),
            ]}
          />
        </div>
        <div className="fx-library-tabs" role="tablist">
          {(['all', 'likes', 'recent', 'chains', 'plugins'] as const).map(item => (
            <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? 'active' : ''} onClick={() => setTab(item)}>{item === 'chains' ? t('FX Chain') : item === 'plugins' ? t('Native Plugins') : t(item[0].toUpperCase() + item.slice(1))}</button>
          ))}
        </div>
        <div className="fx-library-body">
          <nav className="fx-library-vendors" aria-label={t('FX vendors')}>
            {tab === 'plugins' ? (() => {
              const plugins = pluginScan?.plugins || []
              const vendorCounts = new Map<string, number>()
              for (const plugin of plugins) {
                const name = plugin.vendor || t('Unknown vendor')
                vendorCounts.set(name, (vendorCounts.get(name) || 0) + 1)
              }
              return (
                <>
                  <button className={vendor === 'all' ? 'active' : ''} onClick={() => setVendor('all')}><span>{t('All')}</span><em>{plugins.length}</em></button>
                  {Array.from(vendorCounts.entries()).map(([name, count]) => (
                    <button key={name} className={vendor === name ? 'active' : ''} onClick={() => setVendor(name)}><span>{name}</span><em>{count}</em></button>
                  ))}
                  <button onClick={() => { setVendor('all'); setTab('chains') }}><span>{t('FX Chain')}</span><em>{chains.length}</em></button>
                </>
              )
            })() : (
              <>
                <button className={vendor === 'all' && tab !== 'chains' ? 'active' : ''} onClick={() => { setVendor('all'); if (tab === 'chains') setTab('all') }}><span>{t('All')}</span><em>{effects.length + chains.length}</em></button>
                <button className={vendor === 'BDF Studio' ? 'active' : ''} onClick={() => setVendor('BDF Studio')}><span>BDF Studio</span><em>{effects.filter(effect => effect.vendor === 'BDF Studio').length + chains.filter(chain => chain.vendor === 'BDF Studio').length}</em></button>
                <button className={tab === 'chains' ? 'active' : ''} onClick={() => { setVendor('all'); setTab('chains') }}><span>{t('FX Chain')}</span><em>{chains.length}</em></button>
              </>
            )}
          </nav>
          <div className="fx-library-results">
            {props.error && <div className="fx-library-error">{props.error}</div>}
            {!props.library && !props.error && <div className="fx-library-empty">{t('Loading FX library…')}</div>}
            {showEffects && visibleEffects.map(effect => (
              <article className="fx-library-card" key={effect.key} data-effect-key={effect.key}>
                <button className="fx-card-main" onClick={() => props.onInsertEffect(effect.key)}>
                  <span className="fx-card-icon">{effect.name.split(/\s+/).map(part => part[0]).join('').slice(0, 2)}</span>
                  <span className="fx-card-copy"><strong>{t(effect.name)}</strong><em>{effect.vendor} / {t(effect.category)}</em></span>
                </button>
                <button
                  type="button"
                  aria-label={likes.has(effect.key) ? t('Unlike {name}', { name: t(effect.name) }) : t('Like {name}', { name: t(effect.name) })}
                  className={likes.has(effect.key) ? 'fx-like active' : 'fx-like'}
                  onClick={() => props.onToggleLike(effect.key, !likes.has(effect.key))}
                >
                  <Heart size={12} fill={likes.has(effect.key) ? 'currentColor' : 'none'} aria-hidden="true" />
                </button>
              </article>
            ))}
            {showChains && visibleChains.map(chain => (
              <article className="fx-library-card chain" key={chain.id} data-chain-id={chain.id}>
                {renamingId === chain.id ? (
                  <div className="fx-chain-rename">
                    <input aria-label={t('Rename FX chain')} value={renameValue} onChange={event => setRenameValue(event.target.value)} onKeyDown={event => { if (isImeComposing(event)) return; if (event.key === 'Enter') { const trimmed = renameValue.trim(); if (trimmed) props.onRenameChain(chain, trimmed); setRenamingId(null) } if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setRenamingId(null) } }} autoFocus />
                    <button type="button" disabled={!renameValue.trim()} onClick={() => { const trimmed = renameValue.trim(); if (trimmed) props.onRenameChain(chain, trimmed); setRenamingId(null) }}>{t('Save')}</button>
                    <button type="button" onClick={() => setRenamingId(null)}>{t('Cancel')}</button>
                  </div>
                ) : (
                  <button className="fx-card-main" onClick={() => props.onApplyChain(chain)}>
                    <span className="fx-card-icon chain">FX</span>
                    <span className="fx-card-copy"><strong>{t(chain.name)}</strong><em>{chain.vendor} / {chain.effects.length === 1 ? t('{count} insert', { count: 1 }) : t('{count} inserts', { count: chain.effects.length })}</em><small>{chain.description ? t(chain.description) : t('User-saved chain preset')}</small></span>
                  </button>
                )}
                {chain.source === 'user' && renamingId !== chain.id && (
                  <div className="fx-chain-actions">
                    <button aria-label={t('Rename {name}', { name: chain.name })} onClick={() => { setRenamingId(chain.id); setRenameValue(chain.name); setConfirmDeleteId(null) }}>{t('Rename')}</button>
                    <button
                      aria-label={t('Delete {name}', { name: chain.name })}
                      className={confirmDeleteId === chain.id ? 'danger confirm' : 'danger'}
                      onBlur={() => setConfirmDeleteId(current => (current === chain.id ? null : current))}
                      onClick={() => {
                        if (confirmDeleteId === chain.id) {
                          setConfirmDeleteId(null)
                          props.onDeleteChain(chain)
                        } else {
                          setConfirmDeleteId(chain.id)
                        }
                      }}
                    >{confirmDeleteId === chain.id ? t('Confirm') : t('Delete')}</button>
                  </div>
                )}
              </article>
            ))}
            {tab === 'plugins' && (
              <section className="plugin-browser" aria-label={t('Native plugin browser')}>
                <div className="plugin-browser-status">
                  <strong>{pluginCapabilities ? (pluginCapabilities.available ? `${pluginCapabilities.host} ${pluginCapabilities.version || ''}`.trim() : t('Native plugin host unavailable')) : t('Checking native plugin host…')}</strong>
                  <span>{t('Native plugins cannot run inside WebAudio realtime preview; they are bypassed live, rendered by Freeze/offline export, and kept editable downstream by Bounce.')}</span>
                  {pluginCapabilities?.fixture && <em className="plugin-fixture-warning">{t('CI fixture host — orchestration evidence only, not production plugin proof.')}</em>}
                  {!pluginCapabilities?.available && pluginCapabilities?.host_error && <code>{pluginCapabilities.host_error}</code>}
                  {!pluginCapabilities?.available && pluginCapabilities?.install_hint && <code>{pluginCapabilities.install_hint}</code>}
                </div>
                <div className="plugin-scan-controls">
                  <input
                    aria-label={t('Plugin folder path')}
                    placeholder={t('Absolute VST3/AU folder path')}
                    value={pluginScanPath}
                    onChange={event => setPluginScanPath(event.target.value)}
                  />
                  <button type="button" disabled={!pluginCapabilities?.available || pluginScanning} onClick={() => scanPlugins([])}>{pluginScanning ? t('Scanning plugins…') : t('Scan default folders')}</button>
                  <button type="button" disabled={!pluginCapabilities?.available || pluginScanning || !pluginScanPath.trim()} onClick={() => scanPlugins([pluginScanPath.trim()])}>{t('Scan folder')}</button>
                </div>
                {pluginCapabilities && (
                  <div className="plugin-standard-dirs" aria-label={t('Standard plugin folders')}>
                    {pluginCapabilities.standard_directories.map(directory => (
                      <span key={directory.path} className={directory.exists ? 'exists' : 'missing'} title={directory.exists ? t('Folder exists') : t('Folder not present')}>{directory.path}</span>
                    ))}
                  </div>
                )}
                {pluginError && <div className="fx-library-error plugin-error">{pluginError}</div>}
                {pluginScan?.truncated && <div className="plugin-scan-warning">{t('Scan stopped at the safety limit; narrow the folder to inspect additional plugins.')}</div>}
                {pluginScan && pluginScan.errors.length > 0 && (
                  <DawDisclosure
                    className="plugin-scan-errors"
                    summary={t('Some plugins could not be inspected ({count})', { count: pluginScan.errors.length })}
                  >
                    {pluginScan.errors.map((item, index) => <code key={`${item.path}-${index}`}>{item.path}: {item.error}</code>)}
                  </DawDisclosure>
                )}
                {!pluginScan && !pluginScanning && <div className="fx-library-empty plugin-empty">{t('Scan a folder to discover VST3/AU plugins. Nothing is mounted automatically.')}</div>}
                {pluginScan && visiblePlugins.length === 0 && !pluginScanning && <div className="fx-library-empty plugin-empty">{pluginScan.plugins.length ? t('No native plugins match the search.') : t('No native plugins found in the scanned folders.')}</div>}
                {visiblePlugins.map(plugin => (
                  <article className="fx-library-card plugin-card" key={plugin.id} data-plugin-path={plugin.path}>
                    <div className="fx-card-main plugin-card-main">
                      <span className="fx-card-icon plugin">{plugin.format === 'vst3' ? 'V3' : 'AU'}</span>
                      <span className="fx-card-copy">
                        <strong>{plugin.name}</strong>
                        <em>{plugin.vendor || t('Unknown vendor')} / {plugin.kind === 'effect' ? t('Effect') : plugin.kind === 'instrument' ? t('Instrument') : t('Unknown type')}</em>
                        <small>{plugin.path}</small>
                      </span>
                    </div>
                    {plugin.kind === 'effect' ? (
                      <button
                        type="button"
                        className="plugin-insert"
                        aria-label={t('Insert {name}', { name: plugin.name })}
                        disabled={Boolean(pluginInsertingId) || props.canInsertExternalPlugin === false}
                        title={props.canInsertExternalPlugin === false ? t('Native plugin insertion is available in the main mixer window.') : undefined}
                        onClick={() => insertPlugin(plugin)}
                      >
                        {pluginInsertingId === plugin.id ? t('Inserting…') : t('Insert')}
                      </button>
                    ) : (
                      <span className="plugin-unavailable" title={t('Instrument plugins require MIDI routing and cannot be inserted yet.')}>{t('Instrument')}</span>
                    )}
                  </article>
                ))}
                <p className="plugin-metadata-note">{t('Parameter names and ranges come from the plugin host. Missing plugins remain listed until removed.')}</p>
              </section>
            )}
            {props.library && ((showEffects && !showChains && visibleEffects.length === 0) || (tab === 'chains' && visibleChains.length === 0) || (tab === 'all' && visibleEffects.length + visibleChains.length === 0)) && (
              <div className="fx-library-empty">{t('No matching effects or chains.')}</div>
            )}
          </div>
        </div>
        <footer className="fx-library-truth">{t('BDF Studio built-in effects and starting-point chains. User chains are stored locally in')} <code>{(() => { const raw = String(props.library?.path || 'data/fx_library').replace(/\\/g, '/'); return (/^[A-Za-z]:\//.test(raw) || raw.startsWith('/')) ? `data/${raw.split('/').filter(Boolean).pop() || 'fx_library'}` : raw })()}</code>. {t('Built-in DSP and offline host plug-ins run locally.')}</footer>
      </section>
    </div>
  )
}

function formatPluginParamValue(value: number, step?: number | null): string {
  if (!Number.isFinite(value)) return '0'
  if (Math.abs(value - Math.round(value)) < 1e-4) return String(Math.round(value))
  const decimals = (typeof step === 'number' && Number.isFinite(step) && step > 0 && step < 0.01) ? 2 : (Math.abs(value) >= 10 ? 1 : 2)
  return Number(value.toFixed(decimals)).toString()
}

function ExternalPluginEffectControls(props: {
  effect: EffectInstance
  onPatchParameter(name: string, value: number | boolean | string): void
}) {
  const { t } = useI18n()
  const settings = props.effect.external_plugin
  if (!settings) return null
  const discovered = settings.parameter_metadata || []
  const rows: ExternalPluginParameterMetadata[] = discovered
  const valueFor = (parameter: ExternalPluginParameterMetadata): number | boolean | string => {
    const stored = settings.parameters?.[parameter.name]
    if (stored !== undefined) return stored
    if (parameter.default_value !== undefined && parameter.default_value !== null) return parameter.default_value
    if (parameter.boolean || parameter.type === 'boolean') return false
    if (parameter.type === 'string') return parameter.options?.[0] || ''
    return parameter.minimum ?? 0
  }
  return (
    <div className="fx-band external-plugin-band" data-external-plugin={settings.path}>
      <span className="fx-band-name">{settings.vendor ? `${settings.vendor} (${settings.format.toUpperCase()})` : settings.format.toUpperCase()}</span>
      <div className="external-plugin-realtime-note" role="note">
        {t('Offline render only: applied during Freeze and export.')}
      </div>
      {!rows.length && <div className="external-plugin-empty-params">{t('This plugin did not expose public parameters through the host. It can still render with its saved defaults.')}</div>}
      {rows.length > 0 && (
        <div className="external-plugin-params">
      {rows.map(parameter => {
        const value = valueFor(parameter)
        const label = parameter.label || parameter.name
        if (parameter.boolean || parameter.type === 'boolean') {
          return (
            <div className="external-plugin-param boolean" data-plugin-parameter={parameter.name} key={parameter.name}>
              <span>{label}</span>
              <DawCheckbox
                ariaLabel={label}
                checked={Boolean(value)}
                onChange={next => props.onPatchParameter(parameter.name, next)}
              />
              {parameter.units && <em>{parameter.units}</em>}
            </div>
          )
        }
        if (parameter.type === 'string' || (parameter.options?.length && typeof value === 'string')) {
          return (
            <label className="external-plugin-param string" data-plugin-parameter={parameter.name} key={parameter.name}>
              <span>{label}</span>
              {parameter.options?.length ? (
                <DawSelect
                  compact
                  ariaLabel={label}
                  value={String(value)}
                  onChange={next => props.onPatchParameter(parameter.name, next)}
                  options={parameter.options.map(option => ({ value: option, label: option }))}
                />
              ) : (
                <input aria-label={label} value={String(value)} onChange={event => props.onPatchParameter(parameter.name, event.target.value)} />
              )}
            </label>
          )
        }
        const numeric = typeof value === 'number' && Number.isFinite(value) ? value : Number(value) || 0
        const discreteNumericOptions = parameter.discrete && (parameter.options || []).length && (parameter.options || []).every(option => Number.isFinite(Number(option)))
          ? parameter.options || []
          : []
        if (discreteNumericOptions.length) {
          return (
            <label className="external-plugin-param string" data-plugin-parameter={parameter.name} key={parameter.name}>
              <span>{label}</span>
              <DawSelect
                compact
                ariaLabel={label}
                value={String(numeric)}
                onChange={next => props.onPatchParameter(parameter.name, Number(next))}
                options={discreteNumericOptions.map(option => ({ value: String(Number(option)), label: `${formatPluginParamValue(Number(option), parameter.step_size)}${parameter.units || ''}` }))}
              />
            </label>
          )
        }
        const minimum = typeof parameter.minimum === 'number' && Number.isFinite(parameter.minimum) ? parameter.minimum : Math.min(0, numeric)
        const maximum = typeof parameter.maximum === 'number' && Number.isFinite(parameter.maximum) ? parameter.maximum : Math.max(1, numeric, minimum + 1)
        const upper = maximum > minimum ? maximum : minimum + 1
        const step = typeof parameter.step_size === 'number' && Number.isFinite(parameter.step_size) && parameter.step_size > 0 ? parameter.step_size : (upper - minimum) / 100
        return (
          <label className="external-plugin-param number" data-plugin-parameter={parameter.name} key={parameter.name}>
            <span>{label}</span>
            <DraftNumberInput
              ariaLabel={`${label} value`}
              min={minimum}
              max={upper}
              value={numeric}
              format={val => formatPluginParamValue(val, parameter.step_size)}
              onCommit={next => props.onPatchParameter(parameter.name, next)}
            />
            {parameter.units ? <em>{parameter.units}</em> : <em />}
            <DawSlider
              ariaLabel={label}
              min={minimum}
              max={upper}
              step={step}
              defaultValue={typeof parameter.default_value === 'number' ? parameter.default_value : numeric}
              value={numeric}
              onChange={next => props.onPatchParameter(parameter.name, Math.max(minimum, Math.min(upper, Number(next))))}
            />
          </label>
        )
      })}
        </div>
      )}
      <DawDisclosure className="external-plugin-details" summary={t('Plugin details')}>
        <code>{settings.path}</code>
        <span>{t('Parameters are saved with this project.')}</span>
      </DawDisclosure>
    </div>
  )
}

function EffectsEditor(props: { project: Project; title: string; ownerKind: 'track' | 'bus' | 'master'; ownerId?: string; locked?: boolean; activeMeters?: boolean; effects: EffectInstance[]; onChange(effects: EffectInstance[]): void; onClose(): void; onFlushSave?: () => Promise<boolean>; onProjectAdopted?(project: Project, undoBase?: Project): void; roomSection?: ReactNode; getCompressorMeter?(effectId: string): { active: boolean; inputDb: number; gainReductionDb: number }; getLimiterMeter?(effectId: string): { active: boolean; outputDb: number; gainReductionDb: number }; getEqSpectrum?(effectId: string): { active: boolean; data: Uint8Array; sampleRate: number } }) {
  const { locale, t } = useI18n()
  const [focusedEqBands, setFocusedEqBands] = useState<Record<string, EqBandKey>>({})
  const [selectedFxIds, setSelectedFxIds] = useState<string[]>([])
  const [selectionAnchorId, setSelectionAnchorId] = useState<string | null>(null)
  const [chipMenu, setChipMenu] = useState<{ x: number; y: number; effectId: string } | null>(null)
  const [dropIndex, setDropIndex] = useState<number | null>(null)
  const [collapsedFx, setCollapsedFx] = useState<Record<string, boolean>>({})
  const [eqGraphExpanded, setEqGraphExpanded] = useState(false)
  const [libraryOpen, setLibraryOpen] = useState(false)
  const [fxLibrary, setFxLibrary] = useState<FxLibraryState | null>(null)
  const [libraryError, setLibraryError] = useState('')
  const [saveChainDraft, setSaveChainDraft] = useState<{ name: string; effects: EffectInstance[]; error: string; saving: boolean } | null>(null)
  const dragEffectId = useRef<string | null>(null)
  const chipMenuRef = useRef<HTMLDivElement | null>(null)
  const saveChainDialogRef = useRef<HTMLElement | null>(null)
  useDismissibleLayer(Boolean(chipMenu), () => setChipMenu(null), chipMenuRef)
  useEffect(() => {
    if (!chipMenu) return
    const menu = chipMenuRef.current
    if (!menu) return
    const firstEnabled = menu.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')
    ;(firstEnabled || menu).focus({ preventScroll: true })
  }, [chipMenu])
  useDismissibleLayer(Boolean(saveChainDraft), () => { if (!saveChainDraft?.saving) setSaveChainDraft(null) }, saveChainDialogRef)
  const projectIdRef = useRef(props.project.id)
  projectIdRef.current = props.project.id
  const projectEpochRef = useRef(0)
  useEffect(() => {
    projectEpochRef.current += 1
    setSelectedFxIds([])
    setSelectionAnchorId(null)
    setChipMenu(null)
    setDropIndex(null)
  }, [props.ownerKind, props.ownerId])
  useEffect(() => {
    projectEpochRef.current += 1
    setSaveChainDraft(null)
    return () => {
      projectEpochRef.current += 1
    }
  }, [props.project.id])
  useEffect(() => {
    if (!libraryOpen) return
    let cancelled = false
    setLibraryError('')
    const loadLibrary = () => {
      api.fxLibrary().then(library => {
        if (!cancelled) setFxLibrary(library)
      }).catch(error => {
        if (!cancelled) setLibraryError(error?.message || String(error))
      })
    }
    loadLibrary()
    const unsubscribe = subscribeServerEvent('fx_library', loadLibrary)
    return () => {
      cancelled = true
      unsubscribe()
    }
  }, [libraryOpen])
  const blurLibraryFocus = () => {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
  }
  const commitEffects = (effects: EffectInstance[]) => {
    if (props.locked) return
    props.onChange(effects)
  }
  const insertLibraryEffect = (kind: BuiltInEffectType) => {
    if (props.locked) return
    commitEffects([...props.effects, effectFactories[kind]()])
    blurLibraryFocus()
    setLibraryOpen(false)
    api.recordFxRecent(kind).then(setFxLibrary).catch(() => {})
  }
  const insertExternalPlugin = async (plugin: PluginDescriptor) => {
    if (props.locked) throw new Error(t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: props.title }))
    if (!props.onProjectAdopted) throw new Error(t('Native plugin insertion is available in the main mixer window.'))
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const undoBase = JSON.parse(JSON.stringify(props.project)) as Project
    if (props.onFlushSave) {
      if (!(await props.onFlushSave())) throw new Error(t('Save failed; please retry saving before inserting a native plugin.'))
    } else {
      await api.saveProject(props.project)
    }
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    await api.addExternalPluginEffect(targetProjectId, {
      path: plugin.path,
      plugin_name: plugin.plugin_name || '',
      owner: props.ownerKind,
      owner_id: props.ownerId || '',
    })
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    let fresh: Project
    try {
      fresh = await api.getProject(targetProjectId)
    } catch (error) {
      await api.saveProject(undoBase).catch(() => {})
      throw error
    }
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    props.onProjectAdopted(fresh, undoBase)
    blurLibraryFocus()
    setLibraryOpen(false)
  }
  const applyLibraryChain = (chain: FxChainPreset) => {
    if (props.locked) return
    const additions = chain.effects.map(effect => ({
      ...(JSON.parse(JSON.stringify(effect)) as EffectInstance),
      id: `fx_${crypto.randomUUID().slice(0, 12)}`,
    }))
    commitEffects([...props.effects, ...additions])
    blurLibraryFocus()
    setLibraryOpen(false)
  }
  const toggleLibraryLike = (kind: BuiltInEffectType, liked: boolean) => {
    api.setFxLike(kind, liked).then(setFxLibrary).catch(error => setLibraryError(error?.message || String(error)))
  }
  const renameLibraryChain = (chain: FxChainPreset, name: string) => {
    api.renameFxChain(chain.id, name).then(() => api.fxLibrary()).then(setFxLibrary).catch(error => setLibraryError(error?.message || String(error)))
  }
  const deleteLibraryChain = (chain: FxChainPreset) => {
    api.deleteFxChain(chain.id).then(() => api.fxLibrary()).then(setFxLibrary).catch(error => setLibraryError(error?.message || String(error)))
  }
  const saveSelectedChain = () => {
    if (!saveChainDraft || saveChainDraft.saving) return
    const name = saveChainDraft.name.trim()
    if (!name) {
      setSaveChainDraft({ ...saveChainDraft, error: t('Name the FX chain before saving.') })
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setSaveChainDraft({ ...saveChainDraft, saving: true, error: '' })
    api.saveFxChain(name, saveChainDraft.effects).then(() => api.fxLibrary()).then(library => {
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      setFxLibrary(library)
      setSaveChainDraft(null)
    }).catch(error => {
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      setSaveChainDraft(current => current ? { ...current, saving: false, error: error?.message || String(error) } : current)
    })
  }

  const patchEffect = (effectId: string, patch: Partial<EffectInstance>) => {
    commitEffects(props.effects.map(effect => effect.id === effectId ? { ...effect, ...patch } : effect))
  }
  const patchBand = (effect: EffectInstance, band: 'low' | 'mid' | 'high', key: 'frequency_hz' | 'gain_db' | 'q', value: number) => {
    if (!effect.eq3) return
    patchEffect(effect.id, { eq3: { ...effect.eq3, [band]: { ...effect.eq3[band], [key]: value } } })
  }
  const patchBandValues = (effect: EffectInstance, band: 'low' | 'mid' | 'high', values: Partial<{ frequency_hz: number; gain_db: number; q: number }>) => {
    if (!effect.eq3) return
    patchEffect(effect.id, { eq3: { ...effect.eq3, [band]: { ...effect.eq3[band], ...values } } })
  }
  const patchCompressor = (effect: EffectInstance, key: 'threshold_db' | 'ratio' | 'attack_ms' | 'release_ms' | 'makeup_db', value: number) => {
    if (!effect.vocal_compressor) return
    patchEffect(effect.id, { vocal_compressor: { ...effect.vocal_compressor, [key]: value } })
  }
  const patchReverb = (effect: EffectInstance, key: 'preset' | 'wet_percent', value: string | number) => {
    if (!effect.studio_reverb) return
    patchEffect(effect.id, { studio_reverb: { ...effect.studio_reverb, [key]: value } })
  }
  const patchDeEsser = (effect: EffectInstance, key: 'threshold_db' | 'frequency_hz' | 'listen', value: number | boolean) => {
    if (!effect.vocal_deesser) return
    patchEffect(effect.id, { vocal_deesser: { ...effect.vocal_deesser, [key]: value } })
  }
  const patchVocalEq = (effect: EffectInstance, preset: 'choir' | 'backing' | 'lead' | 'bright') => {
    if (!effect.vocal_eq) return
    patchEffect(effect.id, { vocal_eq: { preset } })
  }
  const patchLimiter = (effect: EffectInstance, key: 'gain_db' | 'ceiling_db' | 'attack_ms' | 'release_ms', value: number) => {
    if (!effect.master_limiter) return
    patchEffect(effect.id, { master_limiter: { ...effect.master_limiter, [key]: value } })
  }
  const patchPluginParameter = (effect: EffectInstance, name: string, value: number | boolean | string) => {
    if (!effect.external_plugin) return
    patchEffect(effect.id, {
      external_plugin: {
        ...effect.external_plugin,
        parameters: { ...(effect.external_plugin.parameters || {}), [name]: value },
      },
    })
  }
  const orderedSelectedEffects = () => {
    const selected = new Set(selectedFxIds)
    return props.effects.filter(effect => selected.has(effect.id))
  }
  const selectEffect = (effect: EffectInstance, index: number, event: React.MouseEvent) => {
    if (event.shiftKey && selectionAnchorId) {
      const anchorIndex = props.effects.findIndex(item => item.id === selectionAnchorId)
      if (anchorIndex >= 0) {
        const [start, end] = anchorIndex <= index ? [anchorIndex, index] : [index, anchorIndex]
        setSelectedFxIds(props.effects.slice(start, end + 1).map(item => item.id))
        return
      }
    }
    if (event.ctrlKey || event.metaKey) {
      const selected = new Set(selectedFxIds)
      if (selected.has(effect.id)) selected.delete(effect.id)
      else selected.add(effect.id)
      const ordered = props.effects.filter(item => selected.has(item.id)).map(item => item.id)
      setSelectedFxIds(ordered)
    } else {
      setSelectedFxIds([effect.id])
    }
    setSelectionAnchorId(effect.id)
  }
  const cloneWithFreshIds = (effects: EffectInstance[]) => effects.map(effect => ({
    ...JSON.parse(JSON.stringify(effect)) as EffectInstance,
    id: `fx_${crypto.randomUUID().slice(0, 12)}`,
  }))
  const copySelection = () => {
    writeEffectChainClipboard(orderedSelectedEffects())
  }
  const pasteClipboard = () => {
    const clipboard = readEffectChainClipboard()
    if (props.locked || !clipboard.length) return
    const clones = cloneWithFreshIds(clipboard)
    const selected = new Set(selectedFxIds)
    const lastSelectedIndex = Math.max(...props.effects.map((effect, index) => selected.has(effect.id) ? index : -1), -1)
    const next = [...props.effects]
    next.splice(lastSelectedIndex >= 0 ? lastSelectedIndex + 1 : next.length, 0, ...clones)
    commitEffects(next)
    setSelectedFxIds(clones.map(effect => effect.id))
    setSelectionAnchorId(clones[0]?.id || null)
  }
  const mutateSelection = (mutator: (effect: EffectInstance) => EffectInstance) => {
    if (props.locked) return
    const selected = new Set(selectedFxIds)
    commitEffects(props.effects.map(effect => selected.has(effect.id) ? mutator({ ...effect }) : effect))
  }
  const deleteSelection = () => {
    if (props.locked) return
    const selected = new Set(selectedFxIds)
    commitEffects(props.effects.filter(effect => !selected.has(effect.id)))
    setSelectedFxIds([])
    setSelectionAnchorId(null)
  }
  const moveTo = (fromIndex: number, rawInsertIndex: number) => {
    if (props.locked || fromIndex < 0) return
    const next = [...props.effects]
    const [item] = next.splice(fromIndex, 1)
    const insertIndex = rawInsertIndex > fromIndex ? rawInsertIndex - 1 : rawInsertIndex
    next.splice(Math.max(0, Math.min(next.length, insertIndex)), 0, item)
    commitEffects(next)
  }
  const move = (index: number, delta: number) => {
    if (props.locked) return
    const target = index + delta
    if (target < 0 || target >= props.effects.length) return
    const next = [...props.effects]
    const [item] = next.splice(index, 1)
    next.splice(target, 0, item)
    commitEffects(next)
  }
  const eqEffect = props.effects.find(item => item.type === 'eq3' && item.eq3)
  const verbEffect = props.effects.find(item => item.type === 'studio_reverb' && item.studio_reverb)
  const upsertEqGain = (band: EqBandKey, value: number) => {
    if (props.locked) return
    if (eqEffect && eqEffect.eq3) {
      patchBand(eqEffect, band, 'gain_db', value)
      return
    }
    const created = defaultEq3()
    created.eq3![band].gain_db = value
    commitEffects([...props.effects, created])
  }
  const upsertReverb = (key: 'preset' | 'wet_percent', value: string | number) => {
    if (props.locked) return
    if (verbEffect && verbEffect.studio_reverb) {
      patchReverb(verbEffect, key, value)
      return
    }
    const created = defaultReverb()
    if (key === 'preset') created.studio_reverb!.preset = value as EffectInstance['studio_reverb'] extends infer R ? R extends { preset: infer P } ? P : never : never
    else created.studio_reverb!.wet_percent = Number(value)
    commitEffects([...props.effects, created])
  }
  const basicEffectsActive = Boolean(
    (eqEffect && eqEffect.active && !eqEffect.bypassed) ||
    (verbEffect && verbEffect.active && !verbEffect.bypassed),
  )

  return (
    <div className="mixer-fx-drawer v2-fx-panel" onClick={event => event.stopPropagation()}>
      <div className="mixer-fx-head">
        <strong>{t('FX panel: {title}', { title: props.title })}</strong>
        <button type="button" className="icon-button" title={t('Close FX panel')} aria-label={t('Close FX panel')} onClick={props.onClose}>
          <ChevronLeft size={14} aria-hidden="true" />
        </button>
      </div>
      {props.locked && (
        <div className="fx-locked-notice" role="status">
          {t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: props.title })}
        </div>
      )}
      {!props.getCompressorMeter && !props.getLimiterMeter && !props.getEqSpectrum && (
        <div className="fx-subwindow-meter-notice" role="status">
          {t('Realtime FX meters and EQ spectrum are active in the main studio window.')}
        </div>
      )}
      <div className={props.locked ? 'fx-editor-body is-locked' : 'fx-editor-body'} aria-disabled={props.locked || undefined}>
      <section className="fx-basic-card fx-unified-eq-card" aria-label={t('Parametric EQ')}>
        <div className="fx-basic-card-head">
          <button
            type="button"
            className={`fx-card-power ${eqEffect?.active && !eqEffect.bypassed ? 'active' : ''}`}
            title={eqEffect ? t('Toggle Parametric EQ') : t('Enable Parametric EQ')}
            disabled={Boolean(props.locked)}
            onClick={() => {
              if (eqEffect) {
                const eqOn = Boolean(eqEffect.active && !eqEffect.bypassed)
                patchEffect(eqEffect.id, eqOn ? { active: false } : { active: true, bypassed: false })
              } else commitEffects([...props.effects, defaultEq3()])
            }}
          >
            <Power size={12} aria-hidden="true" />
          </button>
          <strong>{t('Parametric EQ')}</strong>
          <button
            type="button"
            className="fx-mini fx-eq-expand-btn"
            disabled={Boolean(props.locked)}
            onClick={() => {
              if (!eqEffect) commitEffects([...props.effects, defaultEq3()])
              setEqGraphExpanded(v => !v)
            }}
          >
            {eqGraphExpanded ? t('Knobs') : t('Curve View')}
          </button>
        </div>
        {!eqGraphExpanded ? (
          <div className="fx-basic-row fx-unified-eq-knobs">
            <div className="fx-basic-knobs">
              {(['low', 'mid', 'high'] as const).map(band => (
                <DawKnob
                  key={band}
                  size={30}
                  bipolar
                  min={-24}
                  max={24}
                  step={0.1}
                  defaultValue={0}
                  label={t(band[0].toUpperCase() + band.slice(1))}
                  ariaLabel={t(`EQ ${band} gain`)}
                  value={eqEffect?.eq3?.[band].gain_db ?? 0}
                  onChange={val => upsertEqGain(band, numberValue(String(val), -24, 24, 0))}
                  formatValue={v => `${v >= 0 ? '+' : ''}${v.toFixed(1)} dB`}
                />
              ))}
            </div>
          </div>
        ) : eqEffect && eqEffect.eq3 && (() => {
          const band = focusedEqBands[eqEffect.id] || 'mid'
          return (
            <div className="fx-unified-eq-graph-wrap">
              <EqGraph
                effect={eqEffect}
                focusedBand={band}
                onFocus={nextBand => setFocusedEqBands(current => ({ ...current, [eqEffect.id]: nextBand }))}
                onPatchValues={(targetBand, values) => patchBandValues(eqEffect, targetBand, values)}
                getSpectrum={props.getEqSpectrum}
                active={props.activeMeters}
              />
              <div className="fx-band eq-focused-controls">
                <span className="fx-band-name">{band === 'low' ? t('Low shelf') : band === 'mid' ? t('Mid bell') : t('High shelf')}</span>
                <label>
                  <span>{t('Freq')}</span>
                  <DraftNumberInput
                    wrapperClassName="compact"
                    unit="Hz"
                    ariaLabel={t(`${band} frequency`)}
                    min={20}
                    max={20000}
                    value={eqEffect.eq3[band].frequency_hz}
                    format={val => String(Math.round(val))}
                    onCommit={val => patchBand(eqEffect, band, 'frequency_hz', val)}
                  />
                </label>
                <label className="fx-gain-row">
                  <span>{t('Gain')}</span>
                  <DawSlider
                    ariaLabel={t(`${band} gain`)}
                    min={-24}
                    max={24}
                    step={0.1}
                    defaultValue={0}
                    bipolar
                    value={eqEffect.eq3[band].gain_db}
                    onChange={val => patchBand(eqEffect, band, 'gain_db', numberValue(String(val), -24, 24, 0))}
                  />
                  <em>{eqEffect.eq3[band].gain_db.toFixed(1)} dB</em>
                </label>
                {band === 'mid' && (
                  <label>
                    <span>Q</span>
                    <DraftNumberInput
                      wrapperClassName="compact"
                      ariaLabel={t('mid Q')}
                      min={0.1}
                      max={18}
                      value={eqEffect.eq3.mid.q}
                      onCommit={val => patchBand(eqEffect, band, 'q', val)}
                      onDoubleClick={() => patchBand(eqEffect, band, 'q', 0.9)}
                    />
                  </label>
                )}
              </div>
            </div>
          )
        })()}
        <div className="fx-basic-row fx-verb-row">
          <button
            type="button"
            className={`fx-basic-badge ${verbEffect?.active && !verbEffect.bypassed ? 'active' : ''}`}
            disabled={Boolean(props.locked)}
            onClick={() => {
              if (verbEffect) {
                const verbOn = Boolean(verbEffect.active && !verbEffect.bypassed)
                patchEffect(verbEffect.id, verbOn ? { active: false } : { active: true, bypassed: false })
              } else commitEffects([...props.effects, defaultReverb()])
            }}
          >
            <span>VERB</span>
          </button>
          <div className="fx-verb-stepper">
            <button
              type="button"
              aria-label={t('previous basic reverb preset')}
              disabled={Boolean(props.locked)}
              onClick={() => {
                const current = verbEffect?.studio_reverb?.preset || 'room'
                const idx = reverbPresets.indexOf(current)
                upsertReverb('preset', reverbPresets[(idx + reverbPresets.length - 1) % reverbPresets.length])
              }}
            >
              <ChevronLeft size={12} aria-hidden="true" />
            </button>
            <span>{t((verbEffect?.studio_reverb?.preset || 'room')[0].toUpperCase() + (verbEffect?.studio_reverb?.preset || 'room').slice(1))}</span>
            <button
              type="button"
              aria-label={t('next basic reverb preset')}
              disabled={Boolean(props.locked)}
              onClick={() => {
                const current = verbEffect?.studio_reverb?.preset || 'room'
                const idx = reverbPresets.indexOf(current)
                upsertReverb('preset', reverbPresets[(idx + 1) % reverbPresets.length])
              }}
            >
              <ChevronRight size={12} aria-hidden="true" />
            </button>
          </div>
          <DawKnob
            size={28}
            min={0}
            max={100}
            step={1}
            defaultValue={20}
            label={t('Dry/wet')}
            ariaLabel={t('Basic reverb dry wet')}
            value={verbEffect?.studio_reverb?.wet_percent ?? 20}
            onChange={val => upsertReverb('wet_percent', numberValue(String(val), 0, 100, 20))}
            formatValue={v => `${Math.round(v)}%`}
          />
        </div>
        <div className="fx-quick-tiles">
          <button type="button" className="fx-quick-tile" title={t('Insert Vocal EQ')} disabled={Boolean(props.locked)} onClick={() => commitEffects([...props.effects, effectFactories.vocal_eq()])}>
            <span className="fx-tile-code">VEQ</span>
            <span className="fx-tile-plus">+</span>
          </button>
          <button type="button" className="fx-quick-tile" title={t('Insert Compressor')} disabled={Boolean(props.locked)} onClick={() => commitEffects([...props.effects, effectFactories.vocal_compressor()])}>
            <span className="fx-tile-code">COMP</span>
            <span className="fx-tile-plus">+</span>
          </button>
          <button type="button" className="fx-quick-tile" title={t('Insert De-Esser')} disabled={Boolean(props.locked)} onClick={() => commitEffects([...props.effects, effectFactories.vocal_deesser()])}>
            <span className="fx-tile-code">DEES</span>
            <span className="fx-tile-plus">+</span>
          </button>
          <button type="button" className="fx-quick-tile" title={t('Insert Peak Limiter')} disabled={Boolean(props.locked)} onClick={() => commitEffects([...props.effects, effectFactories.master_limiter()])}>
            <span className="fx-tile-code">LIM</span>
            <span className="fx-tile-plus">+</span>
          </button>
        </div>
      </section>
      <div
        className="mixer-fx-chain"
        onDragOver={event => {
          if (!props.locked && dragEffectId.current && event.target === event.currentTarget) {
            event.preventDefault()
            setDropIndex(props.effects.length)
          }
        }}
        onDrop={event => {
          if (!props.locked && dragEffectId.current && event.target === event.currentTarget) {
            event.preventDefault()
            const fromIndex = props.effects.findIndex(item => item.id === dragEffectId.current)
            moveTo(fromIndex, props.effects.length)
            dragEffectId.current = null
            setDropIndex(null)
          }
        }}
      >
        {props.effects
          .map((effect, realIndex) => ({ effect, realIndex }))
          .filter(({ effect }) => !(eqEffect && effect.id === eqEffect.id))
          .map(({ effect, realIndex: index }) => (
          <Fragment key={effect.id}>
            <div className={dropIndex === index ? 'fx-drop-line active' : 'fx-drop-line'} aria-hidden="true" />
            <div
              className={`fx-chip ${selectedFxIds.includes(effect.id) ? 'selected' : ''} ${effect.active ? effect.bypassed ? 'bypassed' : 'active' : 'deactivated'}`}
              onClick={event => { selectEffect(effect, index, event); setChipMenu(null) }}
              onContextMenu={event => {
                event.preventDefault()
                event.stopPropagation()
                if (props.locked) return
                if (!selectedFxIds.includes(effect.id)) {
                  setSelectedFxIds([effect.id])
                  setSelectionAnchorId(effect.id)
                }
                setChipMenu({ x: event.clientX, y: event.clientY, effectId: effect.id })
              }}
              onDragOver={event => {
                if (props.locked || !dragEffectId.current) return
                event.preventDefault()
                const rect = event.currentTarget.getBoundingClientRect()
                setDropIndex(event.clientY < rect.top + rect.height / 2 ? index : index + 1)
              }}
              onDrop={event => {
                if (props.locked) return
                event.preventDefault()
                const fromIndex = props.effects.findIndex(item => item.id === dragEffectId.current)
                if (dropIndex !== null) moveTo(fromIndex, dropIndex)
                dragEffectId.current = null
                setDropIndex(null)
              }}
            >
            <div
              className="fx-chip-head"
              draggable={!props.locked}
              onDragStart={event => {
                if (props.locked) {
                  event.preventDefault()
                  return
                }
                dragEffectId.current = effect.id
                event.dataTransfer.effectAllowed = 'move'
                event.dataTransfer.setData('text/plain', effect.id)
              }}
              onDragEnd={() => { dragEffectId.current = null; setDropIndex(null) }}
            >
              <button
                type="button"
                className="fx-power"
                disabled={Boolean(props.locked)}
                title={effect.active ? t('Deactivate — removes the effect from the signal path') : t('Activate effect')}
                onClick={event => { event.stopPropagation(); patchEffect(effect.id, { active: !effect.active }) }}
              >
                <Power size={10} aria-hidden="true" />
              </button>
              <button
                type="button"
                className="fx-mini fx-collapse"
                title={collapsedFx[effect.id] ? t('Expand effect controls') : t('Collapse effect controls')}
                onClick={event => { event.stopPropagation(); setCollapsedFx(current => ({ ...current, [effect.id]: !current[effect.id] })) }}
              >
                {collapsedFx[effect.id] ? <ChevronRight size={11} aria-hidden="true" /> : <ChevronDown size={11} aria-hidden="true" />}
              </button>
              <span className="fx-name">{effect.type === 'external_plugin' ? (effect.external_plugin?.name || t('Native Plugin')) : t(effect.type === 'vocal_compressor' ? 'Vocal Comp' : effect.type === 'studio_reverb' ? 'Studio Reverb' : effect.type === 'vocal_deesser' ? 'De-Esser' : effect.type === 'vocal_eq' ? 'Vocal EQ' : effect.type === 'master_limiter' ? (props.ownerKind === 'master' ? 'Master Limiter' : 'Peak Limiter') : 'Parametric EQ')}</span>
              <button type="button" className={effect.bypassed ? 'fx-mini active' : 'fx-mini'} disabled={Boolean(props.locked)} title={t('Bypass — keep settings but skip processing')} onClick={event => { event.stopPropagation(); patchEffect(effect.id, { bypassed: !effect.bypassed }) }}>{t('Byp')}</button>
              <button type="button" className="fx-mini" disabled={Boolean(props.locked) || index === 0} title={t('Move earlier in series')} onClick={event => { event.stopPropagation(); move(index, -1) }}>
                <ArrowUp size={10} aria-hidden="true" />
              </button>
              <button type="button" className="fx-mini" disabled={Boolean(props.locked) || index === props.effects.length - 1} title={t('Move later in series')} onClick={event => { event.stopPropagation(); move(index, 1) }}>
                <ArrowDown size={10} aria-hidden="true" />
              </button>
              <button type="button" className="fx-mini danger" disabled={Boolean(props.locked)} title={t('Delete effect')} onClick={event => { event.stopPropagation(); commitEffects(props.effects.filter(item => item.id !== effect.id)) }}>
                <X size={10} aria-hidden="true" />
              </button>
            </div>
            {!collapsedFx[effect.id] && effect.type === 'eq3' && effect.eq3 && (() => {
              const band = focusedEqBands[effect.id] || 'mid'
              return (
                <>
                  <EqGraph
                    effect={effect}
                    focusedBand={band}
                    onFocus={nextBand => setFocusedEqBands(current => ({ ...current, [effect.id]: nextBand }))}
                    onPatchValues={(targetBand, values) => patchBandValues(effect, targetBand, values)}
                    getSpectrum={props.getEqSpectrum}
                    active={props.activeMeters}
                  />
                  <div className="fx-band eq-focused-controls">
                    <span className="fx-band-name">{band === 'low' ? t('Low shelf') : band === 'mid' ? t('Mid bell') : t('High shelf')}</span>
                    <label>
                      <span>{t('Freq')}</span>
                      <DraftNumberInput
                        ariaLabel={t(`${band} frequency`)}
                        min={20}
                        max={20000}
                        value={effect.eq3[band].frequency_hz}
                        format={val => String(Math.round(val))}
                        onCommit={val => patchBand(effect, band, 'frequency_hz', val)}
                      />
                    </label>
                    <label className="fx-gain-row">
                      <span>{t('Gain')}</span>
                      <DawSlider
                        ariaLabel={t(`${band} gain`)}
                        min={-24}
                        max={24}
                        step={0.1}
                        defaultValue={0}
                        bipolar
                        value={effect.eq3[band].gain_db}
                        onChange={val => patchBand(effect, band, 'gain_db', numberValue(String(val), -24, 24, 0))}
                      />
                      <em>{effect.eq3[band].gain_db.toFixed(1)}dB</em>
                    </label>
                    {band === 'mid' && (
                      <label>
                        <span>Q</span>
                        <DraftNumberInput
                          ariaLabel={t('mid Q')}
                          min={0.1}
                          max={18}
                          value={effect.eq3.mid.q}
                          onCommit={val => patchBand(effect, band, 'q', val)}
                          onDoubleClick={() => patchBand(effect, band, 'q', 0.9)}
                        />
                      </label>
                    )}
                  </div>
                </>
              )
            })()}
            {!collapsedFx[effect.id] && effect.type === 'vocal_compressor' && effect.vocal_compressor && (
              <div className="fx-band compressor-band">
                <span className="fx-band-name">{t('Dynamics')}</span>
                <CompressorMonitor
                  effect={effect}
                  getMeter={props.getCompressorMeter}
                  active={props.activeMeters}
                  onThreshold={value => patchCompressor(effect, 'threshold_db', value)}
                />
                {([
                  ['Threshold', 'threshold_db', -60, 0, 0.5, 'dB'],
                  ['Ratio', 'ratio', 1, 20, 0.1, ':1'],
                  ['Attack', 'attack_ms', 0.1, 250, 0.1, 'ms'],
                  ['Release', 'release_ms', 10, 1000, 1, 'ms'],
                  ['Gain', 'makeup_db', 0, 24, 0.1, 'dB'],
                ] as const).map(([label, key, min, max, step, unit]) => (
                  <label className="fx-gain-row" key={key}>
                    <span>{label === 'Attack' && locale === 'zh-CN' ? '启动时间' : t(label)}</span>
                    <DawSlider
                      ariaLabel={t(`compressor ${label.toLowerCase()}`)}
                      min={min}
                      max={max}
                      step={step}
                      value={effect.vocal_compressor![key]}
                      onChange={val => patchCompressor(effect, key, numberValue(String(val), min, max, effect.vocal_compressor![key]))}
                    />
                    <em>{effect.vocal_compressor![key].toFixed(key === 'release_ms' ? 0 : 1)}{unit}</em>
                  </label>
                ))}
              </div>
            )}
            {!collapsedFx[effect.id] && effect.type === 'studio_reverb' && effect.studio_reverb && (
              <div className="fx-band reverb-band">
                <span className="fx-band-name">{t('Space')}</span>
                <div className="reverb-preset-row">
                  <button type="button" aria-label={t('previous reverb preset')} className="fx-mini" onClick={() => {
                    const index = reverbPresets.indexOf(effect.studio_reverb!.preset)
                    patchReverb(effect, 'preset', reverbPresets[(index + reverbPresets.length - 1) % reverbPresets.length])
                  }}>
                    <ChevronLeft size={11} aria-hidden="true" />
                  </button>
                  <strong>{t(effect.studio_reverb.preset[0].toUpperCase() + effect.studio_reverb.preset.slice(1))}</strong>
                  <button type="button" aria-label={t('next reverb preset')} className="fx-mini" onClick={() => {
                    const index = reverbPresets.indexOf(effect.studio_reverb!.preset)
                    patchReverb(effect, 'preset', reverbPresets[(index + 1) % reverbPresets.length])
                  }}>
                    <ChevronRight size={11} aria-hidden="true" />
                  </button>
                </div>
                <label className="fx-gain-row">
                  <span>{t('Dry/wet')}</span>
                  <DawSlider ariaLabel={t('reverb dry wet')} min={0} max={100} step={1} defaultValue={20} value={effect.studio_reverb.wet_percent} onChange={val => patchReverb(effect, 'wet_percent', numberValue(String(val), 0, 100, 20))} />
                  <em>{effect.studio_reverb.wet_percent.toFixed(0)}%</em>
                </label>
              </div>
            )}
            {!collapsedFx[effect.id] && effect.type === 'vocal_deesser' && effect.vocal_deesser && (
              <div className="fx-band deesser-band">
                <span className="fx-band-name">{t('Sibilance')}</span>
                <CompressorMonitor
                  effect={effect}
                  getMeter={props.getCompressorMeter}
                  active={props.activeMeters}
                  onThreshold={value => patchDeEsser(effect, 'threshold_db', value)}
                />
                <label className="fx-gain-row">
                  <span>{t('Freq')}</span>
                  <DawSlider ariaLabel={t('deesser frequency')} min={2000} max={12000} step={10} defaultValue={6000} value={effect.vocal_deesser.frequency_hz} onChange={val => patchDeEsser(effect, 'frequency_hz', numberValue(String(val), 2000, 12000, 6000))} />
                  <em>{(effect.vocal_deesser.frequency_hz / 1000).toFixed(1)}k</em>
                </label>
                <button className={effect.vocal_deesser.listen ? 'fx-mini active deesser-listen' : 'fx-mini deesser-listen'} title={t('Listen — solo the sibilance after the crossover')} onClick={() => patchDeEsser(effect, 'listen', !effect.vocal_deesser!.listen)}>{t('Listen Sibilance')}</button>
              </div>
            )}
            {!collapsedFx[effect.id] && effect.type === 'master_limiter' && effect.master_limiter && (
              <div className="fx-band limiter-band">
                <span className="fx-band-name">{t('Peak ceiling')}</span>
                <LimiterMonitor effect={effect} getMeter={props.getLimiterMeter} active={props.activeMeters} />
                {([
                  ['Gain', 'gain_db', 0, 24, 0.1, 'dB'],
                  ['Ceiling', 'ceiling_db', -12, 0, 0.1, 'dB'],
                  ['Attack', 'attack_ms', 0.1, 30, 0.1, 'ms'],
                  ['Release', 'release_ms', 10, 1000, 1, 'ms'],
                ] as const).map(([label, key, min, max, step, unit]) => (
                  <label className="fx-gain-row" key={key}>
                    <span>{label === 'Attack' && locale === 'zh-CN' ? '启动时间' : t(label)}</span>
                    <DawSlider
                      ariaLabel={t(`limiter ${label.toLowerCase()}`)}
                      min={min}
                      max={max}
                      step={step}
                      value={effect.master_limiter![key]}
                      onChange={val => patchLimiter(effect, key, numberValue(String(val), min, max, effect.master_limiter![key]))}
                    />
                    <em>{effect.master_limiter![key].toFixed(key === 'release_ms' ? 0 : 1)}{unit}</em>
                  </label>
                ))}
              </div>
            )}
            {!collapsedFx[effect.id] && effect.type === 'vocal_eq' && effect.vocal_eq && (
              <div className="fx-band vocal-eq-band">
                <span className="fx-band-name">{t('Voice shape')}</span>
                <div className="vocal-eq-grid">
                  {vocalEqPresets.map(preset => (
                    <button
                      key={preset}
                      aria-label={t(`vocal eq ${preset}`)}
                      className={effect.vocal_eq!.preset === preset ? 'vocal-eq-preset active' : 'vocal-eq-preset'}
                      onClick={() => patchVocalEq(effect, preset)}
                    >{t(preset[0].toUpperCase() + preset.slice(1))}</button>
                  ))}
                </div>
              </div>
            )}
            {!collapsedFx[effect.id] && effect.type === 'external_plugin' && effect.external_plugin && (
              <ExternalPluginEffectControls effect={effect} onPatchParameter={(name, value) => patchPluginParameter(effect, name, value)} />
            )}
          </div>
          </Fragment>
        ))}
        <div className={dropIndex === props.effects.length ? 'fx-drop-line active end' : 'fx-drop-line end'} aria-hidden="true" />
        {!props.effects.length && <div className="fx-empty fx-empty-subtle">{t('No inserts. Audio passes through unchanged.')}</div>}
      </div>
      <div className="fx-add-row">
        <button className="fx-add insert-library" disabled={Boolean(props.locked)} aria-label={t('Open FX library')} onClick={() => { if (!props.locked) setLibraryOpen(true) }}>{t('+ Insert')}</button>
      </div>
      {props.roomSection}
      </div>
      {libraryOpen && !props.locked && (
        <FxLibraryModal
          library={fxLibrary}
          error={libraryError}
          onClose={() => { blurLibraryFocus(); setLibraryOpen(false) }}
          onInsertEffect={insertLibraryEffect}
          canInsertExternalPlugin={Boolean(props.onProjectAdopted)}
          onInsertExternalPlugin={insertExternalPlugin}
          onApplyChain={applyLibraryChain}
          onToggleLike={toggleLibraryLike}
          onRenameChain={renameLibraryChain}
          onDeleteChain={deleteLibraryChain}
        />
      )}
      {saveChainDraft && (
        <div className="fx-save-backdrop" role="presentation" onClick={() => !saveChainDraft.saving && setSaveChainDraft(null)}>
          <section ref={saveChainDialogRef} className="fx-save-dialog" role="dialog" aria-label={t('Save FX Chain')} onClick={event => event.stopPropagation()}>
            <strong>{t('Save FX Chain')}</strong>
            <span>{saveChainDraft.effects.length === 1 ? t('{count} selected insert will be stored locally and shared across projects.', { count: 1 }) : t('{count} selected inserts will be stored locally and shared across projects.', { count: saveChainDraft.effects.length })}</span>
            <input
              aria-label={t('FX chain name')}
              placeholder={t('Chain name')}
              value={saveChainDraft.name}
              disabled={saveChainDraft.saving}
              onChange={event => setSaveChainDraft({ ...saveChainDraft, name: event.target.value, error: '' })}
              onKeyDown={event => { if (isImeComposing(event)) return; if (event.key === 'Enter') saveSelectedChain(); if (event.key === 'Escape' && !saveChainDraft.saving) { event.preventDefault(); event.stopPropagation(); setSaveChainDraft(null) } }}
              autoFocus
            />
            {saveChainDraft.error && <div className="fx-library-error">{saveChainDraft.error}</div>}
            <div className="fx-save-actions">
              <button disabled={saveChainDraft.saving} onClick={() => setSaveChainDraft(null)}>{t('Cancel')}</button>
              <button className="primary" disabled={saveChainDraft.saving} onClick={saveSelectedChain}>{saveChainDraft.saving ? t('Saving…') : t('Save Chain')}</button>
            </div>
          </section>
        </div>
      )}
      {chipMenu && (() => {
        const target = props.effects.find(effect => effect.id === chipMenu.effectId)
        const hasSelection = orderedSelectedEffects().length > 0
        const hasClipboard = readEffectChainClipboard().length > 0
        const nextBypassed = target ? !target.bypassed : true
        const nextActive = target ? !target.active : true
        const onMenuKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
          if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
          const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'))
          if (!items.length) return
          event.preventDefault()
          const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement)
          if (event.key === 'Home') { items[0].focus(); return }
          if (event.key === 'End') { items[items.length - 1].focus(); return }
          const step = event.key === 'ArrowDown' ? 1 : -1
          const nextIndex = currentIndex < 0 ? (step > 0 ? 0 : items.length - 1) : (currentIndex + step + items.length) % items.length
          items[nextIndex].focus()
        }
        return (
          <div ref={chipMenuRef} tabIndex={-1} className="fx-chip-menu" style={{ left: Math.max(8, Math.min(chipMenu.x, Math.max(8, window.innerWidth - 176))), top: Math.max(8, Math.min(chipMenu.y, Math.max(8, window.innerHeight - 230))) }} role="menu" onKeyDown={onMenuKeyDown} onClick={event => event.stopPropagation()}>
            <button type="button" role="menuitem" disabled={!hasSelection} onClick={() => { copySelection(); setChipMenu(null) }}>{t('Copy')}</button>
            <button type="button" role="menuitem" disabled={!hasClipboard} onClick={() => { pasteClipboard(); setChipMenu(null) }}>{t('Paste')}</button>
            <button type="button" role="menuitem" disabled={!hasSelection} onClick={() => { deleteSelection(); setChipMenu(null) }}>{t('Delete')}</button>
            <button type="button" role="menuitem" onClick={() => { setSelectedFxIds(props.effects.map(effect => effect.id)); setSelectionAnchorId(props.effects[0]?.id || null); setChipMenu(null) }}>{t('Select All')}</button>
            <button type="button" role="menuitem" disabled={!hasSelection} onClick={() => { mutateSelection(effect => ({ ...effect, bypassed: nextBypassed })); setChipMenu(null) }}>{nextBypassed ? t('Bypass') : t('Clear Bypass')}</button>
            <button type="button" role="menuitem" disabled={!hasSelection} onClick={() => { mutateSelection(effect => ({ ...effect, active: nextActive })); setChipMenu(null) }}>{nextActive ? t('Activate') : t('Deactivate')}</button>
            <button type="button" role="menuitem" disabled={!hasSelection} onClick={() => {
              const selected = orderedSelectedEffects().map(effect => JSON.parse(JSON.stringify(effect)) as EffectInstance)
              setSaveChainDraft({ name: '', effects: selected, error: '', saving: false })
              setChipMenu(null)
            }}>{t('Save FX Chain')}</button>
          </div>
        )
      })()}
      <DawDisclosure
        className="fx-truth-details"
        summary={(
          <span className="fx-truth-icon-trigger" title={t('DSP notes')} aria-label={t('DSP notes')}>
            <Info size={12} aria-hidden="true" />
          </span>
        )}
      >
        <div className="fx-truth-note">{t('Shelf filters use WebAudio/export slopes and compressor uses a smooth internal knee. Native plug-ins run during offline host render. Reverb spaces, Vocal EQ curves, and de-esser processing run inside BDF Studio DSP; Master Limiter uses a 5ms lookahead with delay compensation and live output/reduction metering.')}</div>
      </DawDisclosure>
    </div>
  )
}

function RoutingEditor(props: {
  project: Project
  ownerKind: 'track' | 'bus'
  ownerId: string
  onPatchTrack(trackId: string, patch: Partial<Track>): void
  onPatchBus?(busId: string, patch: Partial<BusTrack>): void
  onClose(): void
}) {
  const { t } = useI18n()
  const [cycleNotice, setCycleNotice] = useState(false)
  useEffect(() => {
    setCycleNotice(false)
  }, [props.ownerKind, props.ownerId])
  const owner = props.ownerKind === 'track'
    ? props.project.tracks.find(track => track.id === props.ownerId)
    : (props.project.buses || []).find(bus => bus.id === props.ownerId)
  if (!owner) return null
  const buses = props.project.buses || []
  const sends = owner.sends || []
  const patchRouting = (patch: Partial<Track> & Partial<BusTrack>) => {
    if (props.ownerKind === 'track') props.onPatchTrack(owner.id, patch)
    else props.onPatchBus?.(owner.id, patch)
  }
  const replaceSends = (nextSends: SendRoute[]) => {
    patchRouting({ sends: nextSends.map(send => ({ ...send, level: Math.max(0, Math.min(2, Number(send.level) || 0)) })) })
  }
  const outputOptions = [
    { value: MASTER_OUTPUT_TARGET, label: t('Master') },
    ...buses.map(bus => ({
      value: bus.id,
      label: bus.name,
      disabled: bus.id === owner.id || routingPatchCreatesCycle(props.project, owner.id, bus.id, sends),
    })),
  ]
  const sendTargetOptions = (send?: SendRoute) => buses.map(bus => {
    const duplicated = sends.some(item => item.id !== send?.id && item.target_bus_id === bus.id)
    const candidateSends = send
      ? sends.map(item => item.id === send.id ? { ...item, target_bus_id: bus.id } : item)
      : [...sends, { id: `send_candidate_${owner.id}`, target_bus_id: bus.id, level: 0.5 }]
    return {
      value: bus.id,
      label: bus.name,
      disabled: bus.id === owner.id || duplicated || routingPatchCreatesCycle(props.project, owner.id, undefined, candidateSends),
    }
  })
  const addSend = (targetBusId: string) => {
    if (!targetBusId) return
    const options = sendTargetOptions()
    if (options.find(option => option.value === targetBusId)?.disabled) return
    setCycleNotice(false)
    replaceSends([...sends, {
      id: `send_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
      target_bus_id: targetBusId,
      level: 0.5,
    }])
  }
  const patchSendLevel = (send: SendRoute, level: number) => {
    const candidateSends = sends.map(item => item.id === send.id ? { ...item, level } : item)
    if (level > 0 && routingPatchCreatesCycle(props.project, owner.id, undefined, candidateSends)) {
      setCycleNotice(true)
      return
    }
    setCycleNotice(false)
    replaceSends(candidateSends)
  }

  return (
    <div className="mixer-fx-drawer v2-fx-panel routing-drawer" data-routing-owner={owner.id} onClick={event => event.stopPropagation()}>
      <div className="mixer-fx-head">
        <strong>{t('Routing: {title}', { title: owner.name })}</strong>
        <button type="button" className="icon-button" title={t('Close routing panel')} aria-label={t('Close routing panel')} onClick={props.onClose}>
          <ChevronLeft size={14} aria-hidden="true" />
        </button>
      </div>
      <section className="routing-card" aria-label={t('Output routing')}>
        <label className="routing-field">
          <span>{t('Output')}</span>
          <DawSelect
            ariaLabel={t('{name} output target', { name: owner.name })}
            value={routingOutputTarget(owner)}
            options={outputOptions}
            onChange={value => patchRouting({ output_target: value })}
          />
        </label>
        <div className="routing-note">{t('Direct output is exactly one target. Targets that would create a bus cycle are disabled.')}</div>
      </section>
      <section className="routing-card" aria-label={t('Send routing')}>
        <div className="routing-section-head">
          <strong>{t('Sends')}</strong>
          <span>{activeSends(owner).length ? t('{count} active', { count: activeSends(owner).length }) : t('Post-fader')}</span>
        </div>
        {sends.length === 0 && <div className="routing-empty">{t('No sends. This strip passes only to its direct output.')}</div>}
        {sends.map(send => {
          const target = buses.find(bus => bus.id === send.target_bus_id)
          return (
            <div className="send-row" key={send.id} data-send-id={send.id}>
              <DawSelect
                compact
                ariaLabel={t('{name} send target', { name: owner.name })}
                value={send.target_bus_id}
                options={sendTargetOptions(send)}
                onChange={value => replaceSends(sends.map(item => item.id === send.id ? { ...item, target_bus_id: value } : item))}
              />
              <DawKnob
                size={40}
                min={0}
                max={2}
                step={0.01}
                defaultValue={0.5}
                value={send.level}
                ariaLabel={t('{name} send level to {target}', { name: owner.name, target: target?.name || send.target_bus_id })}
                title={t('Post-fader send level — 0% disables this send; double-click resets to 50%')}
                formatValue={value => `${Math.round(value * 100)}%`}
                onChange={value => patchSendLevel(send, value)}
              />
              <button
                type="button"
                className="send-delete"
                aria-label={t('Remove send to {target}', { target: target?.name || send.target_bus_id })}
                title={t('Remove send')}
                onClick={() => replaceSends(sends.filter(item => item.id !== send.id))}
              >
                <X size={12} aria-hidden="true" />
              </button>
            </div>
          )
        })}
        {buses.length > 0 && (
          <label className="routing-field add-send-field">
            <span>{t('Add send')}</span>
            <DawSelect
              ariaLabel={t('Add send target for {name}', { name: owner.name })}
              value=""
              placeholder={t('Choose bus…')}
              options={sendTargetOptions()}
              onChange={addSend}
            />
          </label>
        )}
        {buses.length === 0 && <div className="routing-empty">{t('Create a bus before adding sends.')}</div>}
        {cycleNotice && <div className="routing-cycle-warning" role="alert">{t('This send level was not applied because it would activate a bus routing cycle. Change the target or downstream routing first.')}</div>}
        <div className="routing-note">{t('Sends are additive post-fader and post-pan stereo taps. Set level to 0% to disable.')}</div>
      </section>
    </div>
  )
}

function BusNameEditor(props: { bus: BusTrack; onPatchBus?(busId: string, patch: Partial<BusTrack>): void }) {
  const { t } = useI18n()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(props.bus.name)
  const skipBlurCommitRef = useRef(false)

  useEffect(() => {
    if (!editing) setDraft(props.bus.name)
  }, [editing, props.bus.name])

  const commit = () => {
    const name = draft.trim().slice(0, 96)
    if (name && name !== props.bus.name) props.onPatchBus?.(props.bus.id, { name })
    setDraft(name || props.bus.name)
    setEditing(false)
  }

  return (
    <input
      className="mixer-bus-name mixer-bus-name-input"
      aria-label={t('{name} bus name', { name: props.bus.name })}
      title={t('Rename bus')}
      value={editing ? draft : props.bus.name}
      onFocus={() => {
        setEditing(true)
        setDraft(props.bus.name)
      }}
      onChange={event => setDraft(event.target.value)}
      onBlur={() => {
        if (skipBlurCommitRef.current) {
          skipBlurCommitRef.current = false
          return
        }
        commit()
      }}
      onKeyDown={event => {
        if (isImeComposing(event)) return
        if (event.key === 'Enter') {
          event.preventDefault()
          event.currentTarget.blur()
        } else if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          skipBlurCommitRef.current = true
          setDraft(props.bus.name)
          setEditing(false)
          event.currentTarget.blur()
        }
      }}
      onMouseDown={event => event.stopPropagation()}
      onClick={event => event.stopPropagation()}
    />
  )
}

function volumeDb(volume: number): string {
  if (volume <= 0.0001) return '-∞ dB'
  const db = 20 * Math.log10(volume)
  return `${db >= 0 ? '+' : ''}${db.toFixed(1)} dB`
}

const MIXER_DB_SCALE_MARKS: ReadonlyArray<{ label: string; pct: number }> = [
  { label: '+6', pct: 100 },
  { label: '0', pct: 50 },
  { label: '-6', pct: 25 },
  { label: '-12', pct: 12.5 },
  { label: '-∞', pct: 0 },
]


const roomSizeShortLabels = {
  studio_8: 'StudioRoom',
  choir_16: 'ChoirHall',
  church_30: 'Church',
} as const

const roomSizeDimensions = {
  studio_8: '8m×8m',
  choir_16: '16m×16m',
  church_30: '30m×30m',
} as const

const roomSizeSpanMeters = {
  studio_8: 8,
  choir_16: 16,
  church_30: 30,
} as const

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, value))
}

function RoomEffectPanel(props: {
  project: Project
  focusedTrackId?: string
  standalone?: boolean
  onPatchTrack(trackId: string, patch: Partial<Track>): void
  onRoomSizeChange?(roomSize: 'studio_8' | 'choir_16' | 'church_30'): void
  onClose?(): void
}) {
  const { t } = useI18n()
  const [draggingId, setDraggingId] = useState<string | null>(null)
  const spaceRef = useRef<HTMLDivElement | null>(null)
  const vocalTracks = props.project.tracks.filter(track => track.type === 'vocal')
  const roomKey = props.project.room_size || 'studio_8'
  const spanM = roomSizeSpanMeters[roomKey]
  const activeTrack = vocalTracks.find(t => t.id === (draggingId || props.focusedTrackId)) || vocalTracks[0]
  const activeX = clamp(activeTrack?.room_x ?? 0, -1, 1)
  const activeDist = clamp(activeTrack?.room_distance ?? 0, 0, 1)
  const posXMeters = (activeX * (spanM / 2)).toFixed(1)
  const posYMeters = (activeDist * (spanM * 0.82)).toFixed(1)

  const updateFromPointer = (trackId: string, clientX: number, clientY: number) => {
    const targetTrack = vocalTracks.find(item => item.id === trackId)
    if (!targetTrack || targetTrack.frozen) return
    const rect = spaceRef.current?.getBoundingClientRect()
    if (!rect) return
    const x = clamp(((clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1, -1, 1)
    const micLineY = rect.top + rect.height * 0.82
    const usable = Math.max(1, rect.height * 0.82)
    const distance = clamp((micLineY - clientY) / usable, 0, 1)
    props.onPatchTrack(trackId, { room_x: Number(x.toFixed(3)), room_distance: Number(distance.toFixed(3)) })
  }

  return (
    <section className={`room-effect-panel v2-room-card ${props.standalone ? 'standalone-room-drawer' : ''}`} aria-label={t('Room Effect')} onClick={event => event.stopPropagation()}>
      <div className="room-effect-head">
        <div className="room-head-left">
          <span className="fx-card-power active" aria-hidden="true">
            <Power size={12} />
          </span>
          <div className="room-effect-title">{t('Room Effect')}</div>
        </div>
        <div className="room-head-right">
          <DawSelect
            compact
            ariaLabel={t('Room size')}
            value={roomKey}
            onChange={value => props.onRoomSizeChange?.(value as 'studio_8' | 'choir_16' | 'church_30')}
            options={Object.entries(roomSizeShortLabels).map(([value, label]) => ({ value, label: t(label) }))}
          />
          <div className="room-dim-badge">{roomSizeDimensions[roomKey]}</div>
        </div>
        {props.onClose && (
          <button type="button" className="icon-button" aria-label={t('Close Room Effect')} onClick={props.onClose}>
            <X size={12} aria-hidden="true" />
          </button>
        )}
      </div>
      <div
        ref={spaceRef}
        className="room-space"
        onPointerMove={event => { if (draggingId) updateFromPointer(draggingId, event.clientX, event.clientY) }}
        onPointerUp={event => { if (event.button !== 0) return; setDraggingId(null) }}
        onPointerCancel={() => setDraggingId(null)}
      >
        <svg className="room-stage-svg" viewBox="0 0 240 120" preserveAspectRatio="none" aria-hidden="true">
          <polygon points="34,10 206,10 232,102 8,102" fill="#1a1c22" stroke="#4d5363" strokeWidth="1.2" />
          <line x1="120" y1="10" x2="120" y2="102" stroke="rgba(255,255,255,0.12)" strokeWidth="1" />
          <line x1="15" y1="84" x2="225" y2="84" stroke="rgba(255,255,255,0.18)" strokeWidth="1" strokeDasharray="4 4" />
          <g transform="translate(120, 95)" stroke="#7b8294" fill="#23262f" strokeWidth="1.2">
            <rect x="-7" y="-11" width="14" height="20" rx="7" />
            <line x1="-4" y1="-4" x2="4" y2="-4" />
            <line x1="-4" y1="0" x2="4" y2="0" />
            <line x1="-4" y1="4" x2="4" y2="4" />
            <line x1="0" y1="9" x2="0" y2="15" />
            <ellipse cx="0" cy="17" rx="8" ry="2.5" fill="none" />
          </g>
        </svg>
        {vocalTracks.map(track => {
          const x = clamp(track.room_x ?? 0, -1, 1)
          const distance = clamp(track.room_distance ?? 0, 0, 1)
          const locked = Boolean(track.frozen)
          return (
            <button
              key={track.id}
              type="button"
              className={`room-voice-marker ${activeTrack?.id === track.id ? 'focused' : ''} ${locked ? 'locked' : ''}`.trim()}
              aria-label={t('{name} room position', { name: track.name })}
              data-track-id={track.id}
              data-room-x={x}
              data-room-distance={distance}
              disabled={locked}
              style={{
                left: `${((x + 1) / 2) * 100}%`,
                top: `${82 - distance * 82}%`,
                background: track.color,
              }}
              title={locked
                ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: track.name })
                : t('{name}: x {x}, distance {distance}', { name: track.name, x: x.toFixed(2), distance: distance.toFixed(2) })}
              onPointerDown={event => {
                if (event.button !== 0 || locked) return
                event.preventDefault()
                event.stopPropagation()
                setDraggingId(track.id)
                ;(event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId)
                updateFromPointer(track.id, event.clientX, event.clientY)
              }}
              onPointerMove={event => { if (!locked && draggingId === track.id) updateFromPointer(track.id, event.clientX, event.clientY) }}
              onPointerUp={event => {
                if (event.button !== 0) return
                setDraggingId(null)
                try {
                  if ((event.currentTarget as HTMLElement).hasPointerCapture?.(event.pointerId)) {
                    (event.currentTarget as HTMLElement).releasePointerCapture(event.pointerId)
                  }
                } catch {}
              }}
              onPointerCancel={event => {
                setDraggingId(null)
                try {
                  if ((event.currentTarget as HTMLElement).hasPointerCapture?.(event.pointerId)) {
                    (event.currentTarget as HTMLElement).releasePointerCapture(event.pointerId)
                  }
                } catch {}
              }}
              onLostPointerCapture={() => setDraggingId(null)}
              onKeyDown={event => {
                if (locked) return
                const step = event.shiftKey ? 0.1 : 0.03
                let patch: Partial<Track> | null = null
                if (event.key === 'ArrowLeft') patch = { room_x: Number(clamp(x - step, -1, 1).toFixed(3)) }
                if (event.key === 'ArrowRight') patch = { room_x: Number(clamp(x + step, -1, 1).toFixed(3)) }
                if (event.key === 'ArrowUp') patch = { room_distance: Number(clamp(distance + step, 0, 1).toFixed(3)) }
                if (event.key === 'ArrowDown') patch = { room_distance: Number(clamp(distance - step, 0, 1).toFixed(3)) }
                if (patch) {
                  event.preventDefault()
                  props.onPatchTrack(track.id, patch)
                }
              }}
            >{track.name.slice(0, 1).toUpperCase()}</button>
          )
        })}
      </div>
      <div className="room-coords-row">
        <div className="room-coord-pill">
          <span>{t('Position X')}</span>
          <strong>{posXMeters}m</strong>
        </div>
        <div className="room-coord-pill">
          <span>{t('Position Y')}</span>
          <strong>{posYMeters}m</strong>
        </div>
      </div>
      <div className="room-effect-truth">{t('BDF Studio 3D spatial room reverb.')}</div>
    </section>
  )
}

function formatPanLabel(pan: number): string {
  const pct = Math.round(pan * 100)
  if (Math.abs(pct) < 2) return 'C'
  return pct < 0 ? `L${Math.abs(pct)}` : `R${pct}`
}

function shortEffectLabel(effect: EffectInstance, ownerKind: 'track' | 'bus' | 'master'): string {
  if (effect.type === 'eq3') return 'EQ'
  if (effect.type === 'vocal_compressor') return 'COMP'
  if (effect.type === 'studio_reverb') return 'VERB'
  if (effect.type === 'vocal_deesser') return 'DEES'
  if (effect.type === 'vocal_eq') return 'VEQ'
  if (effect.type === 'master_limiter') return ownerKind === 'master' ? 'MLIM' : 'LIM'
  if (effect.type === 'external_plugin') return effect.external_plugin?.name || 'VST'
  return 'FX'
}

export default function MixerPanel(props: Props) {
  const { t } = useI18n()
  const [fxTarget, setFxTarget] = useState<{ kind: 'master' } | { kind: 'track'; trackId: string } | { kind: 'bus'; busId: string } | null>(null)
  const [routingTarget, setRoutingTarget] = useState<{ kind: 'track' | 'bus'; id: string } | null>(null)
  const [inputPopoverTrackId, setInputPopoverTrackId] = useState<string | null>(null)
  // The Studio Inspector drawer and the docked FX/routing panel share the right edge, so only
  // one of them may own it. Opening the drawer closes the panel instead of leaving it hidden.
  const dockedDrawerOpen = Boolean(props.studioDrawerOpen) && !props.isSubWindow
  const [drawerWasOpen, setDrawerWasOpen] = useState(dockedDrawerOpen)
  if (dockedDrawerOpen !== drawerWasOpen) {
    setDrawerWasOpen(dockedDrawerOpen)
    if (dockedDrawerOpen) {
      setFxTarget(null)
      setRoutingTarget(null)
    }
  }
  const [confirmDeleteBusId, setConfirmDeleteBusId] = useState<string | null>(null)
  useEffect(() => {
    setFxTarget(null)
    setRoutingTarget(null)
    setConfirmDeleteBusId(null)
    setInputPopoverTrackId(null)
  }, [props.project.id])
  useEffect(() => {
    if (fxTarget?.kind === 'track' && !props.project.tracks.some(track => track.id === fxTarget.trackId)) {
      setFxTarget(null)
    } else if (fxTarget?.kind === 'bus' && !(props.project.buses || []).some(bus => bus.id === fxTarget.busId)) {
      setFxTarget(null)
    }
    if (routingTarget?.kind === 'track' && !props.project.tracks.some(track => track.id === routingTarget.id)) {
      setRoutingTarget(null)
    } else if (routingTarget?.kind === 'bus' && !(props.project.buses || []).some(bus => bus.id === routingTarget.id)) {
      setRoutingTarget(null)
    }
  }, [props.project.tracks, props.project.buses, fxTarget, routingTarget])
  const meterActive = Boolean(props.playing || props.project.tracks.some(track => Boolean(props.inputMonitorActive?.(track.id))))
  const [roomOpen, setRoomOpen] = useState(false)
  const [loudnessOpen, setLoudnessOpen] = useState(false)

  const fxTrack = fxTarget?.kind === 'track' ? props.project.tracks.find(track => track.id === fxTarget.trackId) : undefined
  const fxBus = fxTarget?.kind === 'bus' ? (props.project.buses || []).find(bus => bus.id === fxTarget.busId) : undefined
  const fxEffects = fxTarget?.kind === 'master' ? (props.project.master_effects || []) : (fxTrack?.effects || fxBus?.effects || [])
  const changeFxEffects = (effects: EffectInstance[]) => {
    if (fxTarget?.kind === 'master') props.onMasterEffects?.(effects)
    else if (fxTrack) props.onPatchTrack(fxTrack.id, { effects })
    else if (fxBus) props.onPatchBus?.(fxBus.id, { effects })
  }
  const openFxTarget = (target: typeof fxTarget) => {
    setRoutingTarget(null)
    setFxTarget(target)
    if (target) props.onDockedPanelOpen?.()
  }
  const openRoutingTarget = (target: { kind: 'track' | 'bus'; id: string }) => {
    const closingSamePanel = routingTarget?.kind === target.kind && routingTarget.id === target.id
    setFxTarget(null)
    setRoutingTarget(current => current?.kind === target.kind && current.id === target.id ? null : target)
    if (!closingSamePanel) props.onDockedPanelOpen?.()
  }
  const hasVocalTrack = props.project.tracks.some(track => track.type === 'vocal')
  const embeddedRoomNode = fxTarget && fxTrack?.type === 'vocal' ? (
    <RoomEffectPanel
      project={props.project}
      focusedTrackId={fxTrack.id}
      onPatchTrack={props.onPatchTrack}
      onRoomSizeChange={props.onRoomSizeChange}
    />
  ) : null

  return (
    <aside className={`mixer-panel v2-mixer-panel v2-mixer-console ${props.isSubWindow ? 'is-subwindow' : ''}`} aria-label={t('Mixer')}>
      <div className="panel-title-row v2-mixer-head">
        <div className="panel-title">{t('Mixer')}</div>
        <div className="v2-mixer-head-actions">
          {props.onUndo && (
            <>
              <button type="button" className="toggle mixer-undo-toggle" title={t('Undo')} aria-label={t('Undo')} disabled={!props.canUndo} onClick={props.onUndo}><Undo2 size={11} aria-hidden="true" /></button>
              <button type="button" className="toggle mixer-undo-toggle" title={t('Redo')} aria-label={t('Redo')} disabled={!props.canRedo} onClick={props.onRedo}><Redo2 size={11} aria-hidden="true" /></button>
            </>
          )}
          {props.onAddBus && (
            <button type="button" className="toggle add-bus-toggle" title={t('Add mixer bus')} aria-label={t('Add mixer bus')} onClick={props.onAddBus}>{t('+ Bus')}</button>
          )}
          {hasVocalTrack && (
            <button className={roomOpen ? 'toggle active room-toggle' : 'toggle room-toggle'} title={t('Room Effect — shared vocal positioning')} onClick={() => setRoomOpen(open => !open)}>{t('Room')}</button>
          )}
          {props.getLoudness && props.onResetLoudness && (
            <button type="button" className={loudnessOpen ? 'toggle active loudness-toggle' : 'toggle loudness-toggle'} title={t('Show/hide Master LUFS loudness monitor')} onClick={() => setLoudnessOpen(open => !open)}>LUFS</button>
          )}
          {props.onPopOut && !props.isSubWindow && (
            <button
              type="button"
              className="v2-popout-btn"
              title={t('Pop out Mixer window')}
              aria-label={t('Pop out Mixer window')}
              onClick={props.onPopOut}
            >
              <ExternalLink size={12} aria-hidden="true" />
            </button>
          )}
          {props.onClose && !props.isSubWindow && (
            <button
              type="button"
              className="v2-popout-btn"
              title={t('Close Mixer')}
              aria-label={t('Close Mixer')}
              onClick={props.onClose}
            >
              <X size={13} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {roomOpen && !(fxTarget && fxTrack?.type === 'vocal') && (
        <RoomEffectPanel
          project={props.project}
          standalone
          focusedTrackId={props.selectedTrackId}
          onPatchTrack={props.onPatchTrack}
          onRoomSizeChange={props.onRoomSizeChange}
          onClose={() => setRoomOpen(false)}
        />
      )}

      <div className="mixer-console-body">
        <div className="mixer-strips mixer-strips-horizontal">
          {props.project.tracks.map(track => {
            const effects = track.effects || []
            const isFxOpen = fxTarget?.kind === 'track' && fxTarget.trackId === track.id
            const isAudioTrack = track.type === 'audio' || track.type === 'accompaniment'
            const isMidiCapable = track.type === 'vocal' || track.type === 'midi' || track.type === 'ai_instrument'
            const monitorOn = isAudioTrack ? Boolean(props.inputMonitorActive?.(track.id)) : track.midi_monitor_enabled !== false
            const inputOpen = inputPopoverTrackId === track.id
            return (
              <div
                key={track.id}
                data-track-id={track.id}
                className={`mixer-strip v2-channel-strip ${track.id === props.selectedTrackId ? 'selected' : ''}`}
                onClick={() => props.onSelect(track.id)}
              >
                <div className="channel-top-accent" style={{ background: track.color || '#38bdf8' }} aria-hidden="true" />
                <div className="channel-header">
                  <span className="mixer-strip-name" title={track.name}>{track.name}</span>
                </div>

                <div className="channel-fx-slots" onClick={event => event.stopPropagation()}>
                  {effects.slice(0, 2).map(fx => {
                    const fxLabel = shortEffectLabel(fx, 'track')
                    return (
                      <button
                        key={fx.id}
                        type="button"
                        className={`channel-fx-slot is-filled ${fx.active && !fx.bypassed ? 'is-active' : 'is-bypassed'}`}
                        title={fxLabel}
                        onClick={() => openFxTarget({ kind: 'track', trackId: track.id })}
                      >
                        <span className="channel-fx-slot-label">{fxLabel}</span>
                      </button>
                    )
                  })}
                  <button
                    type="button"
                    className={`channel-fx-slot is-add ${isFxOpen ? 'active' : ''}`}
                    title={t('Open track FX rack')}
                    onClick={() => openFxTarget(isFxOpen ? null : { kind: 'track', trackId: track.id })}
                  >
                    +
                  </button>
                </div>

                <div className="channel-pan-wrap" onClick={event => event.stopPropagation()}>
                  <div className="channel-pan-labels">
                    <span>L</span>
                    <em className="mono">{formatPanLabel(track.pan)}</em>
                    <span>R</span>
                  </div>
                  <DawSlider
                    className="mixer-pan-bar"
                    ariaLabel={t('{name} pan', { name: track.name })}
                    title={t('Pan — double-click resets to center')}
                    min={-1}
                    max={1}
                    step={0.01}
                    defaultValue={0}
                    bipolar
                    value={track.pan}
                    onChange={value => props.onPatchTrack(track.id, { pan: value })}
                  />
                </div>

                <div className="channel-db-readout mono" title={t('Track fader ({db}) — double-click resets to 0 dB', { db: volumeDb(track.volume) })}>
                  {volumeDb(track.volume)}
                </div>

                <div className="channel-fader-stage" onClick={event => event.stopPropagation()}>
                  <div className="channel-db-scale mono" aria-hidden="true">
                    {MIXER_DB_SCALE_MARKS.map(mark => (
                      <span key={mark.label} data-db-mark={mark.label} style={{ bottom: `${mark.pct}%` }}>{mark.label}</span>
                    ))}
                  </div>
                  <div className="channel-fader-slot">
                    <DawSlider
                      orientation="vertical"
                      className="mixer-vol-bar channel-vertical-fader"
                      inputClassName="mixer-fader"
                      ariaLabel={t('{name} volume', { name: track.name })}
                      title={t('Track fader ({db}) — double-click resets to 0 dB', { db: volumeDb(track.volume) })}
                      min={0}
                      max={2}
                      step={0.01}
                      defaultValue={1}
                      value={track.volume}
                      onChange={value => props.onPatchTrack(track.id, { volume: value })}
                    />
                  </div>
                  {props.getTrackLevel && (
                    <LevelMeter orientation="vertical" getLevel={() => props.getTrackLevel!(track.id)} active={meterActive} />
                  )}
                </div>

                <div className="channel-controls-grid" onClick={event => event.stopPropagation()}>
                  <button type="button" className={track.mute ? 'toggle active channel-mute' : 'toggle channel-mute'} title={t('Mute')} onClick={() => props.onPatchTrack(track.id, { mute: !track.mute })}>M</button>
                  <button type="button" className={track.solo ? 'toggle active solo channel-solo' : 'toggle solo channel-solo'} title={t('Solo — Ctrl/⌘ click for additive multi-solo')} onClick={event => props.onSoloTrack(track.id, event.ctrlKey || event.metaKey)}>S</button>
                  <button type="button" className={isFxOpen || effects.length ? 'toggle active fx-btn' : 'toggle fx-btn'} title={t('Track insert effects')} onClick={() => openFxTarget(isFxOpen ? null : { kind: 'track', trackId: track.id })}>FX{effects.length ? ` ${effects.length}` : ''}</button>
                  <button
                    type="button"
                    className={routingTarget?.kind === 'track' && routingTarget.id === track.id ? 'toggle active route-btn' : 'toggle route-btn'}
                    aria-label={t('{name} output routing', { name: track.name })}
                    title={t('Output routing and sends')}
                    onClick={() => openRoutingTarget({ kind: 'track', id: track.id })}
                  >{t('Out')}</button>
                </div>

                <div className="channel-io-row" onClick={event => event.stopPropagation()}>
                  {isAudioTrack && props.onInputMonitorToggle && (
                    <button
                      type="button"
                      className={monitorOn ? 'toggle active monitor' : 'toggle monitor'}
                      aria-label={t('{name} input monitor', { name: track.name })}
                      title={t('Input monitoring — off by default; enable only with headphones to avoid feedback')}
                      onClick={() => props.onInputMonitorToggle!(track.id)}
                    >
                      <Headphones size={11} aria-hidden="true" />
                    </button>
                  )}
                  {isMidiCapable && (
                    <button
                      type="button"
                      className={monitorOn ? 'toggle active monitor midi-monitor' : 'toggle monitor midi-monitor'}
                      aria-label={t('{name} MIDI monitor', { name: track.name })}
                      title={t('MIDI monitor switch — on by default for MIDI-capable tracks.')}
                      onClick={() => props.onPatchTrack(track.id, { midi_monitor_enabled: track.midi_monitor_enabled === false })}
                    >
                      <Headphones size={11} aria-hidden="true" />
                    </button>
                  )}
                  {(isMidiCapable || (isAudioTrack && props.onAudioInputChange)) && (
                    <button
                      type="button"
                      className={`toggle channel-io-btn ${inputOpen ? 'active' : ''}`}
                      aria-expanded={inputOpen}
                      onClick={() => setInputPopoverTrackId(cur => (cur === track.id ? null : track.id))}
                    >
                      {t('Input')}
                    </button>
                  )}
                </div>

                {inputOpen && (
                  <div className="channel-io-popover" onClick={event => event.stopPropagation()}>
                    {isAudioTrack && props.onAudioInputChange && (
                      <div className="mixer-input-inline audio-input" title={t('Audio input device & channel')}>
                        <DawSelect
                          compact
                          ariaLabel={t('{name} audio input', { name: track.name })}
                          value={props.audioInputForTrack?.(track.id) || ''}
                          onChange={value => props.onAudioInputChange!(track.id, value)}
                          options={[
                            { value: '', label: t('Sys') },
                            ...(props.audioInputDevices || []).map((device, index) => ({ value: device.deviceId, label: device.label || t('Mic {index}', { index: index + 1 }) })),
                            ...(props.audioInputForTrack?.(track.id) && !(props.audioInputDevices || []).some(device => device.deviceId === props.audioInputForTrack?.(track.id))
                              ? [{ value: props.audioInputForTrack(track.id), label: t('N/A') }]
                              : []),
                          ]}
                        />
                        <DraftNumberInput
                          className="mixer-audio-channel"
                          ariaLabel={t('{name} audio input channel', { name: track.name })}
                          title={t('Input channel: empty/0 = Auto; 1-64')}
                          placeholder={t('Auto')}
                          min={0}
                          max={64}
                          integer
                          allowEmpty
                          emptyValue={0}
                          value={props.audioInputChannelForTrack?.(track.id) || null}
                          onCommit={value => props.onAudioInputChannelChange?.(track.id, value)}
                        />
                      </div>
                    )}
                    {isMidiCapable && (
                      <div className="mixer-input-inline midi-input" title={t('MIDI input source')}>
                        {typeof navigator !== 'undefined' && Boolean((navigator as any).requestMIDIAccess) && props.midiAccessState !== 'connected' && (
                          <button
                            type="button"
                            data-testid="mixer-midi-connect-button"
                            className="mixer-midi-connect-button"
                            disabled={!props.onConnectMidi || props.midiAccessState === 'connecting'}
                            title={!props.onConnectMidi ? t('Connect MIDI devices in the main studio window') : t('Connect MIDI devices')}
                            onClick={() => props.onConnectMidi?.()}
                          >
                            {props.midiAccessState === 'connecting'
                              ? t('Connecting MIDI…')
                              : props.midiAccessState === 'denied'
                                ? t('MIDI permission denied')
                                : t('Connect MIDI')}
                          </button>
                        )}
                        <DawSelect
                          compact
                          ariaLabel={t('{name} MIDI input device', { name: track.name })}
                          value={track.midi_input_device_id || ''}
                          onChange={val => {
                            const deviceId = val || null
                            const device = (props.midiInputDevices || []).find(item => item.id === deviceId)
                            props.onPatchTrack(track.id, { midi_input_device_id: deviceId, midi_input_device_name: deviceId ? (device?.name || track.midi_input_device_name || t('MIDI input')) : null })
                          }}
                          options={[
                            { value: '', label: t('All ins') },
                            ...(props.midiInputDevices || []).map(device => ({ value: device.id, label: device.name })),
                            ...(track.midi_input_device_id && !(props.midiInputDevices || []).some(device => device.id === track.midi_input_device_id)
                              ? [{ value: track.midi_input_device_id, label: t('Unavailable: {name}', { name: track.midi_input_device_name || t('MIDI input') }) }]
                              : []),
                          ]}
                        />
                        <DawSelect
                          compact
                          selectClassName="mixer-midi-channel"
                          ariaLabel={t('{name} MIDI input channel', { name: track.name })}
                          value={track.midi_input_channel === null || track.midi_input_channel === undefined ? '' : String(track.midi_input_channel)}
                          onChange={val => props.onPatchTrack(track.id, { midi_input_channel: val === '' ? null : Number(val) })}
                          options={[
                            { value: '', label: t('All channels') },
                            ...Array.from({ length: 16 }, (_, index) => ({ value: String(index), label: t('Ch {index}', { index: index + 1 }) })),
                          ]}
                        />
                        {track.type === 'vocal' && (
                          <DawSelect
                            compact
                            selectClassName="mixer-midi-mode"
                            ariaLabel={t('{name} MIDI input mode', { name: track.name })}
                            value={track.midi_input_mode || 'monophonic'}
                            onChange={val => props.onPatchTrack(track.id, { midi_input_mode: val as 'monophonic' | 'polyphonic' })}
                            options={[
                              { value: 'monophonic', label: t('Mono') },
                              { value: 'polyphonic', label: t('Poly') },
                            ]}
                          />
                        )}
                      </div>
                    )}
                  </div>
                )}

                {props.inputMonitorError?.(track.id) && <div className="mixer-monitor-error">{props.inputMonitorError(track.id)}</div>}
              </div>
            )
          })}
        </div>

        <div className="mixer-console-right mixer-bus-dock" aria-label={t('Buses and Master')}>
          {props.project.chord_track && props.project.chord_track.visible !== false && (
            <div className="mixer-strip v2-channel-strip v2-utility-strip" aria-label={t('Chord mixer strip')} onClick={event => event.stopPropagation()}>
              <div className="channel-top-accent chord-color" aria-hidden="true" />
              <div className="channel-header"><span className="mixer-strip-name">{t('Chord')}</span></div>
              <div className="channel-db-readout mono">{volumeDb(props.project.chord_track.volume)}</div>
              <div className="channel-fader-stage">
                <div className="channel-fader-slot">
                  <DawSlider
                    orientation="vertical"
                    className="mixer-vol-bar channel-vertical-fader"
                    inputClassName="mixer-fader"
                    ariaLabel={t('Chord volume')}
                    title={t('Chord fader ({db}) — double-click resets', { db: volumeDb(props.project.chord_track.volume) })}
                    min={0}
                    max={2}
                    step={0.01}
                    defaultValue={0.8}
                    value={props.project.chord_track.volume}
                    onChange={value => props.onChordTrackPatch?.({ volume: value })}
                  />
                </div>
              </div>
              <div className="channel-controls-grid">
                <button type="button" className={props.project.chord_track.mute ? 'toggle active' : 'toggle'} title={t('Mute chord track')} onClick={() => props.onChordTrackPatch?.({ mute: !props.project.chord_track!.mute })}>M</button>
              </div>
            </div>
          )}

          {props.project.video_track?.clip && (
            <div className="mixer-strip v2-channel-strip v2-utility-strip" aria-label={t('Video mixer strip')} onClick={event => event.stopPropagation()}>
              <div className="channel-top-accent video-color" aria-hidden="true" />
              <div className="channel-header"><span className="mixer-strip-name">{t('Video')}</span></div>
              <div className="channel-db-readout mono">{volumeDb(props.project.video_track.volume)}</div>
              <div className="channel-fader-stage">
                <div className="channel-fader-slot">
                  <DawSlider
                    orientation="vertical"
                    className="mixer-vol-bar channel-vertical-fader"
                    inputClassName="mixer-fader"
                    ariaLabel={t('Video volume')}
                    title={t('Video audio fader ({db}) — double-click resets', { db: volumeDb(props.project.video_track.volume) })}
                    min={0}
                    max={2}
                    step={0.01}
                    defaultValue={0.8}
                    value={props.project.video_track.volume}
                    onChange={value => props.onVideoTrackPatch?.({ volume: value })}
                  />
                </div>
              </div>
              <div className="channel-controls-grid">
                <button type="button" className={props.project.video_track.mute ? 'toggle active' : 'toggle'} title={t('Mute video audio')} onClick={() => props.onVideoTrackPatch?.({ mute: !props.project.video_track!.mute })}>M</button>
                <button type="button" className={props.project.video_track.solo ? 'toggle active solo' : 'toggle solo'} title={t('Solo video audio')} onClick={() => props.onVideoTrackPatch?.({ solo: !props.project.video_track!.solo })}>S</button>
              </div>
            </div>
          )}

          {(props.project.buses || []).map(bus => {
            const isBusFxOpen = fxTarget?.kind === 'bus' && fxTarget.busId === bus.id
            return (
              <div key={bus.id} data-bus-id={bus.id} className="mixer-strip v2-channel-strip mixer-bus-strip" onClick={event => event.stopPropagation()}>
                <div className="channel-top-accent" style={{ background: bus.color || '#38bdf8' }} aria-hidden="true" />
                <div className="channel-header"><BusNameEditor bus={bus} onPatchBus={props.onPatchBus} /></div>
                <div className="channel-pan-wrap">
                  <div className="channel-pan-labels">
                    <span>L</span>
                    <em className="mono">{formatPanLabel(bus.pan)}</em>
                    <span>R</span>
                  </div>
                  <DawSlider
                    className="mixer-pan-bar"
                    ariaLabel={t('{name} pan', { name: bus.name })}
                    title={t('Pan — double-click resets to center')}
                    min={-1}
                    max={1}
                    step={0.01}
                    defaultValue={0}
                    bipolar
                    value={bus.pan}
                    onChange={value => props.onPatchBus?.(bus.id, { pan: value })}
                  />
                </div>
                <div className="channel-db-readout mono">{volumeDb(bus.volume)}</div>
                <div className="channel-fader-stage">
                  <div className="channel-fader-slot">
                    <DawSlider
                      orientation="vertical"
                      className="mixer-vol-bar channel-vertical-fader"
                      inputClassName="mixer-fader"
                      ariaLabel={t('{name} volume', { name: bus.name })}
                      title={t('Bus fader ({db}) — double-click resets to 0 dB', { db: volumeDb(bus.volume) })}
                      min={0}
                      max={2}
                      step={0.01}
                      defaultValue={1}
                      value={bus.volume}
                      onChange={value => props.onPatchBus?.(bus.id, { volume: value })}
                    />
                  </div>
                  {props.getTrackLevel && <LevelMeter orientation="vertical" getLevel={() => props.getTrackLevel!(bus.id)} active={meterActive} />}
                </div>
                <div className="channel-controls-grid">
                  <button type="button" className={bus.mute ? 'toggle active' : 'toggle'} title={t('Mute')} aria-label={t('{name} mute', { name: bus.name })} onClick={() => props.onPatchBus?.(bus.id, { mute: !bus.mute })}>M</button>
                  <button type="button" className={isBusFxOpen || (bus.effects || []).length ? 'toggle active fx-btn' : 'toggle fx-btn'} title={t('Bus insert effects')} aria-label={t('{name} bus insert effects', { name: bus.name })} onClick={() => openFxTarget(isBusFxOpen ? null : { kind: 'bus', busId: bus.id })}>FX{(bus.effects || []).length ? ` ${(bus.effects || []).length}` : ''}</button>
                  <button type="button" className={routingTarget?.kind === 'bus' && routingTarget.id === bus.id ? 'toggle active route-btn' : 'toggle route-btn'} aria-label={t('{name} output routing', { name: bus.name })} title={t('Output routing and sends')} onClick={() => openRoutingTarget({ kind: 'bus', id: bus.id })}>{t('Out')}</button>
                  {props.onDeleteBus && (
                    <button
                      type="button"
                      className={confirmDeleteBusId === bus.id ? 'toggle active danger bus-delete' : 'toggle danger bus-delete'}
                      aria-label={confirmDeleteBusId === bus.id ? t('Confirm delete bus {name}', { name: bus.name }) : t('Delete bus {name}', { name: bus.name })}
                      title={confirmDeleteBusId === bus.id ? t('Click again to delete; routed outputs return to Master') : t('Delete bus')}
                      onClick={() => {
                        if (confirmDeleteBusId === bus.id) {
                          props.onDeleteBus!(bus.id)
                          setConfirmDeleteBusId(null)
                          if (routingTarget?.kind === 'bus' && routingTarget.id === bus.id) setRoutingTarget(null)
                          if (fxTarget?.kind === 'bus' && fxTarget.busId === bus.id) setFxTarget(null)
                        } else {
                          setConfirmDeleteBusId(bus.id)
                        }
                      }}
                      onBlur={() => { if (confirmDeleteBusId === bus.id) setConfirmDeleteBusId(null) }}
                      onKeyDown={event => {
                        if (event.key === 'Escape' && confirmDeleteBusId === bus.id) {
                          event.preventDefault(); event.stopPropagation(); setConfirmDeleteBusId(null)
                        }
                      }}
                    >{confirmDeleteBusId === bus.id ? t('Sure?') : '×'}</button>
                  )}
                </div>
              </div>
            )
          })}

          {props.getMasterLevel && (
            <div className="mixer-strip v2-channel-strip mixer-master-strip v2-master-strip" onClick={event => event.stopPropagation()}>
              <div className="channel-top-accent master-accent" aria-hidden="true" />
              <div className="channel-header"><span className="mixer-strip-name">{t('Master')}</span></div>
              <div className="channel-fx-slots">
                {(props.project.master_effects || []).slice(0, 2).map(fx => {
                  const fxLabel = shortEffectLabel(fx, 'master')
                  return (
                    <button
                      key={fx.id}
                      type="button"
                      className={`channel-fx-slot is-filled ${fx.active && !fx.bypassed ? 'is-active' : 'is-bypassed'}`}
                      title={fxLabel}
                      onClick={() => openFxTarget({ kind: 'master' })}
                    >
                      <span className="channel-fx-slot-label">{fxLabel}</span>
                    </button>
                  )
                })}
                <button
                  type="button"
                  className={`channel-fx-slot is-add ${fxTarget?.kind === 'master' ? 'active' : ''}`}
                  title={t('Open Master FX rack')}
                  onClick={() => openFxTarget(fxTarget?.kind === 'master' ? null : { kind: 'master' })}
                >
                  +
                </button>
              </div>
              <div className="channel-db-readout mono">{volumeDb(projectMasterVolume(props.project))}</div>
              <div className="channel-fader-stage">
                <div className="channel-db-scale mono" aria-hidden="true">
                  {MIXER_DB_SCALE_MARKS.map(mark => (
                    <span key={mark.label} data-db-mark={mark.label} style={{ bottom: `${mark.pct}%` }}>{mark.label}</span>
                  ))}
                </div>
                <div className="channel-fader-slot">
                  <DawSlider
                    orientation="vertical"
                    className="mixer-vol-bar channel-vertical-fader"
                    inputClassName="mixer-fader"
                    ariaLabel={t('Master volume')}
                    title={t('Master fader ({db}) — double-click resets to 0 dB', { db: volumeDb(projectMasterVolume(props.project)) })}
                    min={0}
                    max={2}
                    step={0.01}
                    defaultValue={1}
                    value={projectMasterVolume(props.project)}
                    onChange={props.onMasterVolume}
                  />
                </div>
                <LevelMeter orientation="vertical" getLevel={props.getMasterLevel} getStereoLevels={props.getMasterStereoLevels} active={meterActive} />
              </div>
              <div className="channel-controls-grid master-controls-grid">
                <button type="button" className={fxTarget?.kind === 'master' ? 'toggle active fx-btn' : 'toggle fx-btn'} title={t('Master insert effects')} onClick={() => openFxTarget(fxTarget?.kind === 'master' ? null : { kind: 'master' })}>FX{(props.project.master_effects || []).length ? ` ${(props.project.master_effects || []).length}` : ''}</button>
              </div>
            </div>
          )}

          {loudnessOpen && props.getLoudness && props.onResetLoudness && (
            <div className="mixer-loudness-footer mixer-loudness-sidecard">
              <LoudnessMeter getReading={props.getLoudness} onReset={props.onResetLoudness} active={props.playing} />
            </div>
          )}
        </div>
      </div>

      {routingTarget && !dockedDrawerOpen && (
        <RoutingEditor
          project={props.project}
          ownerKind={routingTarget.kind}
          ownerId={routingTarget.id}
          onPatchTrack={props.onPatchTrack}
          onPatchBus={props.onPatchBus}
          onClose={() => setRoutingTarget(null)}
        />
      )}
      {fxTarget && !dockedDrawerOpen && (fxTarget.kind === 'master' || fxTrack || fxBus) && (
        <EffectsEditor
          project={props.project}
          ownerKind={fxTarget.kind}
          ownerId={fxTarget.kind === 'track' ? fxTarget.trackId : fxTarget.kind === 'bus' ? fxTarget.busId : undefined}
          locked={Boolean(fxTrack?.frozen)}
          activeMeters={meterActive}
          title={fxTarget.kind === 'master' ? t('Master') : (fxTrack?.name || fxBus?.name || '')}
          effects={fxEffects}
          onChange={changeFxEffects}
          onClose={() => setFxTarget(null)}
          onProjectAdopted={props.onProjectAdopted}
          onFlushSave={props.onFlushSave}
          roomSection={embeddedRoomNode}
          getCompressorMeter={props.getCompressorMeter}
          getLimiterMeter={props.getLimiterMeter}
          getEqSpectrum={props.getEqSpectrum}
        />
      )}
    </aside>
  )
}
