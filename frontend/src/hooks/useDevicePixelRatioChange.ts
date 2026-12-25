import { useEffect, useRef } from 'react'

/** Subscribe to dynamic browser/monitor DPR changes (`dppx` media query) with deterministic cleanup. */
export function useDevicePixelRatioChange(onChange: () => void): void {
  const callbackRef = useRef(onChange)
  callbackRef.current = onChange

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    let disposed = false
    let currentMq: MediaQueryList | null = null
    let currentListener: (() => void) | null = null

    const detach = () => {
      if (currentMq && currentListener) {
        try {
          currentMq.removeEventListener?.('change', currentListener)
        } catch {
          // Ignore legacy MediaQueryList teardown errors.
        }
      }
      currentMq = null
      currentListener = null
    }

    const watch = () => {
      detach()
      if (disposed) return
      const dpr = window.devicePixelRatio || 1
      const mq = window.matchMedia(`(resolution: ${dpr}dppx)`)
      const listener = () => {
        if (disposed) return
        callbackRef.current()
        watch()
      }
      currentMq = mq
      currentListener = listener
      mq.addEventListener?.('change', listener)
    }

    watch()
    return () => {
      disposed = true
      detach()
    }
  }, [])
}
