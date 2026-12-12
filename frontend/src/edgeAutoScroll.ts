export const ARRANGEMENT_EDGE_SCROLL_ZONE_PX = 28
export const ARRANGEMENT_EDGE_SCROLL_MAX_PX_PER_SECOND = 540

export interface EdgeAxisScrollOptions {
  zonePx?: number
  maxSpeedPxPerSecond?: number
}

/** Eased per-axis edge-scroll velocity in CSS pixels per second. */
export function edgeAxisScrollVelocity(positionPx: number, sizePx: number, options: EdgeAxisScrollOptions = {}): number {
  if (!Number.isFinite(positionPx) || !Number.isFinite(sizePx) || sizePx <= 0) return 0
  const zone = Math.max(1, Math.min(options.zonePx ?? ARRANGEMENT_EDGE_SCROLL_ZONE_PX, sizePx / 2))
  const maximum = Math.max(0, options.maxSpeedPxPerSecond ?? ARRANGEMENT_EDGE_SCROLL_MAX_PX_PER_SECOND)
  if (!maximum) return 0
  if (positionPx < zone) {
    const intensity = Math.min(1, Math.max(0, (zone - positionPx) / zone))
    return -maximum * Math.pow(intensity, 1.2)
  }
  if (positionPx > sizePx - zone) {
    const intensity = Math.min(1, Math.max(0, (positionPx - (sizePx - zone)) / zone))
    return maximum * Math.pow(intensity, 1.2)
  }
  return 0
}

export function edgeScrollDistancePx(velocityPxPerSecond: number, elapsedMs: number): number {
  if (!Number.isFinite(velocityPxPerSecond) || !Number.isFinite(elapsedMs) || elapsedMs <= 0) return 0
  return velocityPxPerSecond * Math.min(100, elapsedMs) / 1000
}
