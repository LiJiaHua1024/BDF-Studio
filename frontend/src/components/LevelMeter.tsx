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
    const paint = (time = performance.now()) => {
      if (time - lastPaint < 24) return
      lastPaint = time
      const raw = Math.max(0, Math.min(1, getLevelRef.current()))
      smoothed = raw > smoothed ? raw : smoothed * 0.84
      const width = Math.pow(smoothed, 0.68)
      const isHot = smoothed > 0.88
      const isWarm = smoothed > 0.62 && !isHot
      for (const fill of [fillLeftRef.current, fillRightRef.current]) {
        if (!fill) continue
        fill.style.transform = `scaleX(${width})`
        fill.classList.toggle('hot', isHot)
        fill.classList.toggle('warm', isWarm)
      }
    }
    const tick = (time: number) => {
      paint(time)
      raf = requestAnimationFrame(tick)
    }
    paint()
    raf = requestAnimationFrame(tick)
    // Popup windows can lose rAF delivery when focus returns to the main window.
    // The interval fallback keeps mirrored meters truthful there; the paint gate
    // prevents duplicate work while the window is active.
    const timer = window.setInterval(() => paint(), 100)
    return () => {
      cancelAnimationFrame(raf)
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
