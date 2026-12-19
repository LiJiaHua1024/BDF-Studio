import { useEffect, useRef } from 'react'

interface Props {
  getLevel(): number
  compact?: boolean
}

export default function LevelMeter(props: Props) {
  const fillLeftRef = useRef<HTMLDivElement | null>(null)
  const fillRightRef = useRef<HTMLDivElement | null>(null)
  const getLevelRef = useRef(props.getLevel)
  getLevelRef.current = props.getLevel

  useEffect(() => {
    let raf = 0
    let smoothed = 0
    let lastPaint = 0
    let lastWidth = -1
    let lastHot = false
    let lastWarm = false
    const tick = (time: number) => {
      raf = 0
      paint(time)
    }
    const paint = (time = performance.now()) => {
      if (time - lastPaint < 24) {
        if (!raf && (smoothed > 0 || getLevelRef.current() > 0)) raf = requestAnimationFrame(tick)
        return
      }
      lastPaint = time
      const raw = Math.max(0, Math.min(1, getLevelRef.current()))
      smoothed = raw > smoothed ? raw : (smoothed < 0.0005 ? 0 : smoothed * 0.84)
      const normalized = smoothed <= 0.0005 ? 0 : Math.max(0, Math.min(1, (20 * Math.log10(smoothed) + 54) / 54))
      const width = normalized === 0 ? 0 : Math.round(normalized * 200) / 200
      const isHot = smoothed > 0.88
      const isWarm = smoothed > 0.62 && !isHot
      if (width !== lastWidth || isHot !== lastHot || isWarm !== lastWarm) {
        lastWidth = width
        lastHot = isHot
        lastWarm = isWarm
        for (const fill of [fillLeftRef.current, fillRightRef.current]) {
          if (!fill) continue
          fill.style.transform = `scaleX(${width})`
          fill.classList.toggle('hot', isHot)
          fill.classList.toggle('warm', isWarm)
        }
      }
      if (!raf && (smoothed > 0 || raw > 0)) {
        raf = requestAnimationFrame(tick)
      }
    }
    paint()
    // Popup windows can lose rAF delivery when focus returns to the main window.
    // The interval fallback wakes active decay/playback without spinning 60Hz when idle.
    const timer = window.setInterval(() => paint(), 100)
    return () => {
      if (raf) cancelAnimationFrame(raf)
      window.clearInterval(timer)
    }
  }, [])

  if (props.compact) {
    return (
      <div className="level-meter compact" aria-hidden="true">
        <div ref={fillLeftRef} className="level-meter-fill" />
      </div>
    )
  }

  return (
    <div className="level-meter stereo" aria-hidden="true">
      <div className="level-meter-channel">
        <div ref={fillLeftRef} className="level-meter-fill" />
      </div>
      <div className="level-meter-channel">
        <div ref={fillRightRef} className="level-meter-fill" />
      </div>
    </div>
  )
}
