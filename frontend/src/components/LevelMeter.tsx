import { useEffect, useRef } from 'react'

interface Props {
  getLevel(): number
  getStereoLevels?(): [number, number]
  compact?: boolean
  active?: boolean
  orientation?: 'horizontal' | 'vertical'
}

const activeMeterCallbacks = new Set<() => void>()
let sharedMeterInterval: number | null = null

function registerActiveMeter(cb: () => void): () => void {
  activeMeterCallbacks.add(cb)
  if (sharedMeterInterval === null && typeof window !== 'undefined') {
    const paint = () => {
      for (const fn of activeMeterCallbacks) fn()
    }
    sharedMeterInterval = window.setInterval(() => paint(), 100)
  }
  return () => {
    activeMeterCallbacks.delete(cb)
    if (activeMeterCallbacks.size === 0 && sharedMeterInterval !== null && typeof window !== 'undefined') {
      window.clearInterval(sharedMeterInterval)
      sharedMeterInterval = null
    }
  }
}

export default function LevelMeter(props: Props) {
  const vertical = props.orientation === 'vertical'
  const fillLeftRef = useRef<HTMLDivElement | null>(null)
  const fillRightRef = useRef<HTMLDivElement | null>(null)
  const getLevelRef = useRef(props.getLevel)
  getLevelRef.current = props.getLevel
  const getStereoRef = useRef(props.getStereoLevels)
  getStereoRef.current = props.getStereoLevels

  useEffect(() => {
    let raf = 0
    let smoothedL = 0
    let smoothedR = 0
    let lastPaint = 0
    let lastWidthL = -1
    let lastWidthR = -1
    let lastHotL = false
    let lastWarmL = false
    let lastHotR = false
    let lastWarmR = false

    const readLevels = (): [number, number] => {
      if (getStereoRef.current) {
        const [l, r] = getStereoRef.current()
        return [Math.max(0, Math.min(1, Number(l) || 0)), Math.max(0, Math.min(1, Number(r) || 0))]
      }
      const mono = Math.max(0, Math.min(1, Number(getLevelRef.current()) || 0))
      return [mono, mono]
    }

    const toMeterWidth = (val: number) => {
      const normalized = val <= 0.0005 ? 0 : Math.max(0, Math.min(1, (20 * Math.log10(val) + 54) / 54))
      return normalized === 0 ? 0 : Math.round(normalized * 200) / 200
    }

    const tick = (time: number) => {
      raf = 0
      paint(time)
    }

    const paint = (time = performance.now()) => {
      if (time - lastPaint < 24) {
        if (!raf && (smoothedL > 0 || smoothedR > 0)) raf = requestAnimationFrame(tick)
        return
      }
      lastPaint = time
      const [rawL, rawR] = readLevels()
      smoothedL = rawL > smoothedL ? rawL : (smoothedL < 0.0005 ? 0 : smoothedL * 0.84)
      smoothedR = rawR > smoothedR ? rawR : (smoothedR < 0.0005 ? 0 : smoothedR * 0.84)
      const widthL = toMeterWidth(smoothedL)
      const widthR = toMeterWidth(smoothedR)
      const isHotL = smoothedL > 0.88
      const isWarmL = smoothedL > 0.62 && !isHotL
      const isHotR = smoothedR > 0.88
      const isWarmR = smoothedR > 0.62 && !isHotR

      if (fillLeftRef.current && (widthL !== lastWidthL || isHotL !== lastHotL || isWarmL !== lastWarmL)) {
        lastWidthL = widthL
        lastHotL = isHotL
        lastWarmL = isWarmL
        if (vertical) {
          fillLeftRef.current.style.clipPath = `inset(${Math.max(0, (1 - widthL) * 100).toFixed(1)}% 0 0 0)`
        } else {
          fillLeftRef.current.style.transform = `scaleX(${widthL})`
        }
        fillLeftRef.current.classList.toggle('hot', isHotL)
        fillLeftRef.current.classList.toggle('warm', isWarmL)
      }
      if (fillRightRef.current && (widthR !== lastWidthR || isHotR !== lastHotR || isWarmR !== lastWarmR)) {
        lastWidthR = widthR
        lastHotR = isHotR
        lastWarmR = isWarmR
        if (vertical) {
          fillRightRef.current.style.clipPath = `inset(${Math.max(0, (1 - widthR) * 100).toFixed(1)}% 0 0 0)`
        } else {
          fillRightRef.current.style.transform = `scaleX(${widthR})`
        }
        fillRightRef.current.classList.toggle('hot', isHotR)
        fillRightRef.current.classList.toggle('warm', isWarmR)
      }
      if (!raf && (smoothedL > 0 || smoothedR > 0 || rawL > 0 || rawR > 0)) {
        raf = requestAnimationFrame(tick)
      }
    }

    paint()
    const unsub = props.active ? registerActiveMeter(() => paint()) : undefined
    return () => {
      if (raf) cancelAnimationFrame(raf)
      unsub?.()
    }
  }, [props.active, vertical])

  if (props.compact) {
    return (
      <div className={`level-meter compact ${vertical ? 'vertical' : ''}`} aria-hidden="true">
        <div ref={fillLeftRef} className="level-meter-fill" />
      </div>
    )
  }

  return (
    <div className={`level-meter stereo ${vertical ? 'vertical' : ''}`} aria-hidden="true">
      <div className="level-meter-channel">
        <div ref={fillLeftRef} className="level-meter-fill" />
      </div>
      <div className="level-meter-channel">
        <div ref={fillRightRef} className="level-meter-fill" />
      </div>
    </div>
  )
}
