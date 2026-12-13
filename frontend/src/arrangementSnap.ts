export interface ArrangementSnapEdge {
  ticks: number
}

export type ArrangementSnapSource = 'object' | 'grid' | 'raw'

export interface ArrangementSnapResult {
  deltaTicks: number
  guideTicks: number | null
  source: ArrangementSnapSource
}

export interface ArrangementSnapOptions {
  rawDeltaTicks: number
  gridDeltaTicks: number
  thresholdTicks: number
  snappingEnabled: boolean
  movingEdges: ArrangementSnapEdge[]
  referenceEdges: ArrangementSnapEdge[]
}

/**
 * Resolve one horizontal arrangement drag delta. Object edges compete with the
 * musical grid only inside the pixel-derived threshold; the target closer to
 * the user's raw pointer movement wins. When snapping is bypassed/off the raw
 * pointer movement is authoritative.
 */
export function chooseArrangementSnapDelta(options: ArrangementSnapOptions): ArrangementSnapResult {
  if (!options.snappingEnabled) {
    return { deltaTicks: Math.round(options.rawDeltaTicks), guideTicks: null, source: 'raw' }
  }

  let best: { deltaTicks: number; guideTicks: number; error: number } | null = null
  for (const reference of options.referenceEdges) {
    if (!Number.isFinite(reference.ticks)) continue
    for (const moving of options.movingEdges) {
      if (!Number.isFinite(moving.ticks)) continue
      const deltaTicks = reference.ticks - moving.ticks
      const error = Math.abs(deltaTicks - options.rawDeltaTicks)
      if (!best || error < best.error) best = { deltaTicks, guideTicks: reference.ticks, error }
    }
  }

  const gridError = Math.abs(options.gridDeltaTicks - options.rawDeltaTicks)
  if (best && best.error <= Math.max(0, options.thresholdTicks) && best.error <= gridError) {
    return { deltaTicks: best.deltaTicks, guideTicks: best.guideTicks, source: 'object' }
  }
  return { deltaTicks: options.gridDeltaTicks, guideTicks: null, source: 'grid' }
}
