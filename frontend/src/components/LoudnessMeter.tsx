import { useEffect, useRef } from 'react'
import { tr, useI18n } from '../i18n'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import type { LoudnessReading } from '../types'

interface Props {
  getReading(): LoudnessReading
  onReset(): void
  active?: boolean
}

function format(value: number) {
  return value <= -119.5 ? '−∞' : value.toFixed(1)
}

function formatCompact(value: number) {
  return value <= -119.5 ? '−∞' : String(Math.round(value))
}

function panelTitle(reading: LoudnessReading, translate: (key: string) => string) {
  if (!reading.available) return translate('Realtime loudness measurement is unavailable until the browser audio monitor starts')
  return reading.exact48k
    ? translate('K-weighted BS.1770-style momentary/short-term/integrated loudness at the 48 kHz host monitor rate; true peak is interpolated and approximate')
    : translate('K-weighted loudness approximation: host monitor rate is not exactly 48 kHz; true peak is also approximate')
}

export default function LoudnessMeter(props: Props) {
  const { locale, t } = useI18n()
  const panelRef = useRef<HTMLDivElement | null>(null)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const momentaryRef = useRef<HTMLSpanElement | null>(null)
  const shortTermRef = useRef<HTMLSpanElement | null>(null)
  const integratedRef = useRef<HTMLSpanElement | null>(null)
  const truePeakRef = useRef<HTMLSpanElement | null>(null)
  const maximumRef = useRef<HTMLSpanElement | null>(null)
  const unitRef = useRef<HTMLSpanElement | null>(null)
  const getReadingRef = useRef(props.getReading)
  getReadingRef.current = props.getReading
  const paintRef = useRef<() => void>(() => {})

  const cssWidthRef = useRef(190)

  useEffect(() => {
    let raf = 0
    let timer = 0
    let lastPaint = 0
    const draw = (time = performance.now(), force = false) => {
      if (!force && time - lastPaint < 80) return
      lastPaint = time
      const canvas = canvasRef.current
      const reading = getReadingRef.current()
      if (panelRef.current) panelRef.current.title = panelTitle(reading, t)
      if (canvas) {
        const width = Math.max(120, Math.round(cssWidthRef.current || 190))
        const height = 48
        const dpr = window.devicePixelRatio || 1
        const targetW = Math.round(width * dpr)
        const targetH = Math.round(height * dpr)
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW
          canvas.height = targetH
          canvas.style.width = `${width}px`
          canvas.style.height = `${height}px`
        }
        const ctx = canvas.getContext('2d')
        if (ctx) {
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
          ctx.clearRect(0, 0, width, height)
          ctx.fillStyle = '#08090c'
          ctx.fillRect(0, 0, width, height)
          const yFor = (loudness: number) => height - 4 - Math.max(0, Math.min(1, (Math.max(-60, loudness) + 60) / 60)) * (height - 8)
          ctx.strokeStyle = '#252934'
          ctx.lineWidth = 1
          const refs: Array<{ target: number; labelY: number }> = [
            { target: -14, labelY: 9 },
            { target: -23, labelY: 23 },
            { target: -40, labelY: 38 },
          ]
          for (const { target, labelY } of refs) {
            const y = Math.floor(yFor(target)) + 0.5
            ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke()
            ctx.fillStyle = '#6e778c'
            ctx.font = '8px sans-serif'
            ctx.fillText(String(target), 3, labelY)
          }
          const points = reading.history.slice(-120)
          const drawLine = (key: 'momentary' | 'shortTerm', color: string) => {
            if (points.length < 2) return
            ctx.strokeStyle = color
            ctx.lineWidth = key === 'shortTerm' ? 1.8 : 1
            ctx.beginPath()
            points.forEach((point, index) => {
              const x = 4 + (index / Math.max(1, points.length - 1)) * (width - 8)
              const y = yFor(point[key])
              if (index === 0) ctx.moveTo(x, y)
              else ctx.lineTo(x, y)
            })
            ctx.stroke()
          }
          drawLine('momentary', '#3b82f699')
          drawLine('shortTerm', '#f59e0b')
          if (momentaryRef.current) momentaryRef.current.textContent = `M ${format(reading.momentary)}`
          if (shortTermRef.current) shortTermRef.current.textContent = `S ${format(reading.shortTerm)}`
          if (integratedRef.current) integratedRef.current.textContent = `I ${format(reading.integrated)}`
          if (truePeakRef.current) truePeakRef.current.textContent = `TP≈ ${format(reading.truePeakDb)}`
          if (maximumRef.current) maximumRef.current.textContent = `${tr('max')} ${format(reading.maxShortTerm)}`
          if (unitRef.current) unitRef.current.textContent = `${tr('Loudness')} ${reading.available ? (reading.exact48k ? 'LUFS' : 'LUFS≈') : tr('unavailable')}`
          if (!points.length) {
            ctx.fillStyle = '#6e778c'
            ctx.font = '9px sans-serif'
            ctx.fillText(tr('No playback loudness history'), 32, 27)
          }
        }
      }
    }
    paintRef.current = () => draw(performance.now(), true)
    const tick = (time: number) => {
      draw(time)
      raf = requestAnimationFrame(tick)
    }
    const panel = panelRef.current
    if (panel) {
      const measured = Math.floor(panel.clientWidth - 16)
      if (measured >= 120) cssWidthRef.current = measured
    }
    const ro = typeof ResizeObserver !== 'undefined' && panel
      ? new ResizeObserver(entries => {
          const w = Math.floor((entries[0]?.contentRect.width ?? 190))
          if (w >= 120 && Math.abs(w - cssWidthRef.current) >= 2) {
            cssWidthRef.current = w
            draw(performance.now(), true)
          }
        })
      : null
    if (ro && panel) ro.observe(panel)
    draw(performance.now(), true)
    if (props.active !== false) {
      raf = requestAnimationFrame(tick)
      timer = window.setInterval(() => draw(), 250)
    }
    return () => {
      paintRef.current = () => {}
      ro?.disconnect()
      if (raf) cancelAnimationFrame(raf)
      if (timer) window.clearInterval(timer)
    }
  }, [locale, props.active])

  useDevicePixelRatioChange(() => {
    paintRef.current()
  })

  useEffect(() => {
    const onReset = () => paintRef.current()
    window.addEventListener('bdf-loudness-reset', onReset)
    return () => window.removeEventListener('bdf-loudness-reset', onReset)
  }, [])

  const reading = props.getReading()
  const unit = reading.exact48k ? 'LUFS' : 'LUFS≈'
  return (
    <div ref={panelRef} className="loudness-panel" title={panelTitle(reading, t)}>
      <div className="loudness-head"><span ref={unitRef}>{t('Loudness')} {reading.available ? unit : t('unavailable')}</span><button type="button" onClick={() => { props.onReset(); paintRef.current() }}>{t('Reset')}</button></div>
      <canvas ref={canvasRef} />
      <div className="loudness-values">
        <span ref={momentaryRef}>M {format(reading.momentary)}</span>
        <span ref={shortTermRef}>S {format(reading.shortTerm)}</span>
        <span ref={integratedRef}>I {format(reading.integrated)}</span>
        <span ref={truePeakRef}>TP≈ {format(reading.truePeakDb)}</span>
        <span ref={maximumRef}>{t('max')} {format(reading.maxShortTerm)}</span>
      </div>
    </div>
  )
}

export function CompactLoudnessMeter(props: Props) {
  const { locale, t } = useI18n()
  const integratedRef = useRef<HTMLSpanElement | null>(null)
  const peakRef = useRef<HTMLSpanElement | null>(null)
  const barFillRef = useRef<HTMLSpanElement | null>(null)
  const unitRef = useRef<HTMLSpanElement | null>(null)
  const getReadingRef = useRef(props.getReading)
  getReadingRef.current = props.getReading
  const paintRef = useRef<() => void>(() => {})

  useEffect(() => {
    let lastInt = ''
    let lastPeak = ''
    let lastUnit = ''
    let lastPct = -1
    const paint = () => {
      const reading = getReadingRef.current()
      const nextInt = formatCompact(reading.integrated)
      const nextPeak = formatCompact(reading.truePeakDb)
      const nextUnit = 'LUFS'
      const levelNorm = reading.available && reading.shortTerm > -60
        ? Math.max(0, Math.min(1, (reading.shortTerm + 60) / 60))
        : 0
      const nextPct = Math.round(levelNorm * 100)
      if (nextInt !== lastInt && integratedRef.current) {
        lastInt = nextInt
        integratedRef.current.textContent = nextInt
      }
      if (nextPeak !== lastPeak && peakRef.current) {
        lastPeak = nextPeak
        peakRef.current.textContent = nextPeak
      }
      if (nextUnit !== lastUnit && unitRef.current) {
        lastUnit = nextUnit
        unitRef.current.textContent = nextUnit
      }
      if (nextPct !== lastPct && barFillRef.current) {
        lastPct = nextPct
        barFillRef.current.style.width = `${nextPct}%`
        barFillRef.current.dataset.zone = reading.truePeakDb > -1 ? 'clip' : reading.shortTerm > -14 ? 'hot' : 'ok'
      }
    }
    paintRef.current = paint
    paint()
    const timer = props.active !== false ? window.setInterval(() => paint(), 250) : 0
    return () => {
      paintRef.current = () => {}
      if (timer) window.clearInterval(timer)
    }
  }, [locale, props.active])

  useEffect(() => {
    const onReset = () => paintRef.current()
    window.addEventListener('bdf-loudness-reset', onReset)
    return () => window.removeEventListener('bdf-loudness-reset', onReset)
  }, [])

  const reading = props.getReading()
  return (
    <button
      type="button"
      className="transport-loudness-pill"
      title={t('Realtime master loudness monitor. Click to reset the measurement; open the Mixer for the full M/S/I history graph. True peak is approximate.')}
      aria-label={t('Reset realtime loudness measurement')}
      onClick={() => {
        props.onReset()
        paintRef.current()
      }}
    >
      <span ref={unitRef} className="transport-loudness-unit">LUFS</span>
      <span className="transport-loudness-metric"><em>I</em><b ref={integratedRef}>{formatCompact(reading.integrated)}</b></span>
      <span className="transport-loudness-metric"><em>TP</em><b ref={peakRef}>{formatCompact(reading.truePeakDb)}</b></span>
      <span className="transport-loudness-bar" aria-hidden="true"><span ref={barFillRef} className="transport-loudness-bar-fill" /></span>
    </button>
  )
}
