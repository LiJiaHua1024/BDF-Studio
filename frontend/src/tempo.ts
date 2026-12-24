export interface TempoPoint {
  ticks: number
  bpm: number
  curve?: 'step' | 'linear'
  curve_mid_bpm?: number | null
}

export interface SignaturePoint {
  bar: number
  numerator: number
  denominator: number
}

interface TempoProject {
  ppq: number
  bpm: number
  tempo_map?: TempoPoint[]
  time_signature?: { numerator: number; denominator: number }
  signature_map?: SignaturePoint[]
}

export function normalizedTempoMap(project: TempoProject): TempoPoint[] {
  const deduped = new Map<number, TempoPoint>()
  for (const point of project.tempo_map || []) {
    if (point.ticks > 0 && point.bpm > 0) deduped.set(Math.round(point.ticks), { ...point, ticks: Math.round(point.ticks), bpm: Math.min(360, Math.max(1, point.bpm)), curve: point.curve || 'step' })
  }
  const later = Array.from(deduped.values()).sort((a, b) => a.ticks - b.ticks)
  return [{ ticks: 0, bpm: Math.min(360, Math.max(1, project.bpm || 120)), curve: 'step' }, ...later]
}

function rawCurveBpmAt(startBpm: number, endBpm: number, ratio: number, curveMidBpm: number): number {
  const x = Math.max(0, Math.min(1, ratio))
  const control = Math.max(1, Math.min(360, 2 * curveMidBpm - 0.5 * (startBpm + endBpm)))
  const curved = (1 - x) ** 2 * startBpm + 2 * (1 - x) * x * control + x ** 2 * endBpm
  return Math.max(1, Math.min(360, curved))
}

export function curveBpmAt(startBpm: number, endBpm: number, ratio: number, curveMidBpm?: number | null): number {
  const x = Math.max(0, Math.min(1, ratio))
  const linear = startBpm + (endBpm - startBpm) * x
  if (curveMidBpm == null) return linear
  // The public curve is the same 64-piece linear approximation that timing
  // integrates, so BPM display/export and seconds conversion cannot diverge.
  const pieces = 64
  const position = x * pieces
  const index = Math.min(pieces - 1, Math.floor(position))
  const local = position - index
  const pieceStart = rawCurveBpmAt(startBpm, endBpm, index / pieces, curveMidBpm)
  const pieceEnd = rawCurveBpmAt(startBpm, endBpm, (index + 1) / pieces, curveMidBpm)
  return pieceStart + (pieceEnd - pieceStart) * local
}

export function bpmAt(project: TempoProject, ticks: number): number {
  const points = normalizedTempoMap(project)
  if (ticks <= points[0].ticks) return points[0].bpm
  for (let index = 1; index < points.length; index++) {
    const point = points[index]
    if (ticks <= point.ticks) {
      const previous = points[index - 1]
      if (ticks < point.ticks) {
        if (point.curve === 'linear' && point.ticks > previous.ticks) {
          const ratio = Math.max(0, Math.min(1, (ticks - previous.ticks) / (point.ticks - previous.ticks)))
          return curveBpmAt(previous.bpm, point.bpm, ratio, point.curve_mid_bpm)
        }
        return previous.bpm
      }
      return point.bpm
    }
  }
  return points[points.length - 1].bpm
}

function safePpq(project: TempoProject): number {
  const raw = Number(project?.ppq)
  return Number.isFinite(raw) && raw > 0 ? raw : 480
}

function clampExpArg(arg: number): number {
  if (!Number.isFinite(arg)) return 0
  return Math.max(-50, Math.min(50, arg))
}

function linearPieceSeconds(project: TempoProject, tickSpan: number, startBpm: number, endBpm: number): number {
  const ppq = safePpq(project)
  if (!tickSpan) return 0
  if (Math.abs(endBpm - startBpm) < 1e-9) return tickSpan / ppq * 60 / startBpm
  return 60 / ppq * tickSpan / (endBpm - startBpm) * Math.log(endBpm / startBpm)
}

function segmentShapeSeconds(project: TempoProject, startTicks: number, endTicks: number, startBpm: number, endBpm: number, linear: boolean, curveMidBpm?: number | null, startRatio = 0, endRatio = 1): number {
  const ppq = safePpq(project)
  const fullSpan = endTicks - startTicks
  if (!fullSpan || endRatio <= startRatio) return 0
  if (!linear) return fullSpan * (endRatio - startRatio) / ppq * 60 / startBpm
  const ratioSpan = endRatio - startRatio
  if (curveMidBpm == null) {
    const pieceStart = startBpm + (endBpm - startBpm) * startRatio
    const pieceEnd = startBpm + (endBpm - startBpm) * endRatio
    return linearPieceSeconds(project, fullSpan * ratioSpan, pieceStart, pieceEnd)
  }
  const pieces = 64
  let total = 0
  for (let index = 0; index < pieces; index++) {
    const pieceStartRatio = index / pieces
    const pieceEndRatio = (index + 1) / pieces
    const overlapStart = Math.max(startRatio, pieceStartRatio)
    const overlapEnd = Math.min(endRatio, pieceEndRatio)
    if (overlapEnd <= overlapStart) continue
    const boundaryStart = curveBpmAt(startBpm, endBpm, pieceStartRatio, curveMidBpm)
    const boundaryEnd = curveBpmAt(startBpm, endBpm, pieceEndRatio, curveMidBpm)
    const localStart = (overlapStart - pieceStartRatio) * pieces
    const localEnd = (overlapEnd - pieceStartRatio) * pieces
    const pieceStartBpm = boundaryStart + (boundaryEnd - boundaryStart) * localStart
    const pieceEndBpm = boundaryStart + (boundaryEnd - boundaryStart) * localEnd
    total += linearPieceSeconds(project, fullSpan * (overlapEnd - overlapStart), pieceStartBpm, pieceEndBpm)
  }
  return total
}

function segmentSeconds(project: TempoProject, startTicks: number, endTicks: number, startBpm: number, endBpm: number, linear: boolean, curveMidBpm?: number | null): number {
  return segmentShapeSeconds(project, startTicks, endTicks, startBpm, endBpm, linear, curveMidBpm)
}

function invertLinearSegment(project: TempoProject, seconds: number, startTicks: number, endTicks: number, startBpm: number, endBpm: number): number {
  const ppq = safePpq(project)
  const span = endTicks - startTicks
  if (span <= 0) return startTicks
  if (Math.abs(endBpm - startBpm) < 1e-9) return startTicks + seconds * startBpm / 60 * ppq
  const bpm = startBpm * Math.exp(clampExpArg(seconds * ppq / 60 * (endBpm - startBpm) / span))
  return Math.max(startTicks, Math.min(endTicks, startTicks + span * (bpm - startBpm) / (endBpm - startBpm)))
}

function invertCurvedSegment(project: TempoProject, seconds: number, startTicks: number, endTicks: number, startBpm: number, endBpm: number, curveMidBpm: number): number {
  const ppq = safePpq(project)
  const pieces = 64
  const fullSpan = endTicks - startTicks
  if (fullSpan <= 0) return startTicks
  let elapsed = 0
  let previousBpm = curveBpmAt(startBpm, endBpm, 0, curveMidBpm)
  for (let index = 1; index <= pieces; index++) {
    const ratio = index / pieces
    const bpm = curveBpmAt(startBpm, endBpm, ratio, curveMidBpm)
    const pieceSeconds = linearPieceSeconds(project, fullSpan / pieces, previousBpm, bpm)
    if (seconds <= elapsed + pieceSeconds + 1e-12) {
      let offset: number
      if (Math.abs(bpm - previousBpm) < 1e-9) offset = (seconds - elapsed) * previousBpm / 60 * ppq
      else {
        const localBpm = previousBpm * Math.exp(clampExpArg((seconds - elapsed) * ppq / 60 * (bpm - previousBpm) / (fullSpan / pieces)))
        offset = (fullSpan / pieces) * (localBpm - previousBpm) / (bpm - previousBpm)
      }
      return Math.max(startTicks, Math.min(endTicks, startTicks + fullSpan * (index - 1) / pieces + offset))
    }
    elapsed += pieceSeconds
    previousBpm = bpm
  }
  return endTicks
}

export function ticksToSeconds(project: TempoProject, ticks: number): number {
  const ppq = safePpq(project)
  const points = normalizedTempoMap(project)
  const first = points[0]
  if (ticks <= first.ticks) return (ticks - first.ticks) / ppq * 60 / first.bpm
  let elapsed = 0
  let previous = first
  for (const point of points.slice(1)) {
    if (ticks <= point.ticks) {
      if (point.curve === 'linear') {
        const ratio = (ticks - previous.ticks) / Math.max(1e-9, point.ticks - previous.ticks)
        return elapsed + segmentShapeSeconds(project, previous.ticks, point.ticks, previous.bpm, point.bpm, true, point.curve_mid_bpm, 0, ratio)
      }
      return elapsed + (ticks - previous.ticks) / ppq * 60 / previous.bpm
    }
    elapsed += segmentSeconds(project, previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve === 'linear', point.curve_mid_bpm)
    previous = point
  }
  return elapsed + (ticks - previous.ticks) / ppq * 60 / previous.bpm
}

export function secondsToTicks(project: TempoProject, seconds: number): number {
  const ppq = safePpq(project)
  const points = normalizedTempoMap(project)
  const first = points[0]
  if (seconds <= 0) return first.ticks + seconds * first.bpm / 60 * ppq
  let elapsed = 0
  let previous = first
  for (const point of points.slice(1)) {
    const segment = segmentSeconds(project, previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve === 'linear', point.curve_mid_bpm)
    if (seconds <= elapsed + segment) {
      if (point.curve === 'linear') {
        if (point.curve_mid_bpm == null) return invertLinearSegment(project, seconds - elapsed, previous.ticks, point.ticks, previous.bpm, point.bpm)
        return invertCurvedSegment(project, seconds - elapsed, previous.ticks, point.ticks, previous.bpm, point.bpm, point.curve_mid_bpm)
      }
      return previous.ticks + (seconds - elapsed) * previous.bpm / 60 * ppq
    }
    elapsed += segment
    previous = point
  }
  return previous.ticks + (seconds - elapsed) * previous.bpm / 60 * ppq
}

export function secondsBetweenTicks(project: TempoProject, startTicks: number, endTicks: number): number {
  return ticksToSeconds(project, endTicks) - ticksToSeconds(project, startTicks)
}

export function tickDurationSeconds(project: TempoProject, startTicks: number, durationTicks: number): number {
  return secondsBetweenTicks(project, startTicks, startTicks + durationTicks)
}

export function secondsToTicksFrom(project: TempoProject, startTicks: number, seconds: number): number {
  return secondsToTicks(project, ticksToSeconds(project, startTicks) + seconds) - startTicks
}

export function normalizedSignatureMap(project: TempoProject): SignaturePoint[] {
  const initial = {
    bar: 0,
    numerator: Math.max(1, project.time_signature?.numerator || 4),
    denominator: Math.max(1, project.time_signature?.denominator || 4),
  }
  const deduped = new Map<number, SignaturePoint>()
  for (const point of project.signature_map || []) {
    const bar = Math.round(point.bar)
    if (bar > 0 && point.numerator > 0 && point.denominator > 0) {
      deduped.set(bar, { bar, numerator: Math.round(point.numerator), denominator: Math.round(point.denominator) })
    }
  }
  return [initial, ...Array.from(deduped.values()).sort((a, b) => a.bar - b.bar)]
}

export function pythonRound(value: number): number {
  if (!Number.isFinite(value)) return 0
  const floor = Math.floor(value)
  if (value - floor === 0.5) return floor % 2 === 0 ? floor : floor + 1
  return Math.round(value)
}

function signatureBarTicks(project: TempoProject, signature: SignaturePoint): number {
  return Math.max(1, pythonRound(project.ppq * 4 / Math.max(1, signature.denominator) * Math.max(1, signature.numerator)))
}

export function signatureAtBar(project: TempoProject, bar: number): SignaturePoint {
  const points = normalizedSignatureMap(project)
  let active = points[0]
  for (const point of points.slice(1)) {
    if (bar < point.bar) break
    active = point
  }
  return active
}

export function ticksForBar(project: TempoProject, bar: number): number {
  const targetBar = Math.max(0, pythonRound(bar))
  const points = normalizedSignatureMap(project)
  let elapsed = 0
  let currentBar = 0
  let current = points[0]
  for (const point of points.slice(1)) {
    if (targetBar <= point.bar) break
    elapsed += (point.bar - currentBar) * signatureBarTicks(project, current)
    currentBar = point.bar
    current = point
  }
  return pythonRound(elapsed + (targetBar - currentBar) * signatureBarTicks(project, current))
}

export function barForTick(project: TempoProject, ticks: number): number {
  if (ticks <= 0) return 0
  const points = normalizedSignatureMap(project)
  let elapsed = 0
  let currentBar = 0
  let current = points[0]
  for (const point of points.slice(1)) {
    const unit = signatureBarTicks(project, current)
    const segmentTicks = (point.bar - currentBar) * unit
    if (ticks < elapsed + segmentTicks) return currentBar + Math.floor((ticks - elapsed) / unit)
    elapsed += segmentTicks
    currentBar = point.bar
    current = point
  }
  const unit = signatureBarTicks(project, current)
  return currentBar + Math.floor((ticks - elapsed) / unit)
}

export function signatureAtTick(project: TempoProject, ticks: number): SignaturePoint {
  return signatureAtBar(project, barForTick(project, ticks))
}

export function isMeasureStart(project: TempoProject, ticks: number): boolean {
  if (ticks < 0) return false
  return ticksForBar(project, barForTick(project, ticks)) === Math.round(ticks)
}

export function isBeatStart(project: TempoProject, ticks: number): boolean {
  if (ticks < 0) return false
  const bar = barForTick(project, ticks)
  const signature = signatureAtBar(project, bar)
  const unit = project.ppq * 4 / Math.max(1, signature.denominator)
  const within = Math.round(ticks) - ticksForBar(project, bar)
  return within >= 0 && Math.abs(within / unit - Math.round(within / unit)) < 1e-7
}

export function measurePosition(project: TempoProject, ticks: number): { bar: number; beat: number; subdivision: number; signature: SignaturePoint } {
  const tick = Math.max(0, ticks)
  const barIndex = barForTick(project, tick)
  const signature = signatureAtBar(project, barIndex)
  const unit = project.ppq * 4 / Math.max(1, signature.denominator)
  const within = Math.max(0, tick - ticksForBar(project, barIndex))
  const beatIndex = Math.min(signature.numerator - 1, Math.floor(within / unit))
  const subdivision = Math.floor((within - beatIndex * unit) / Math.max(1e-9, unit / 4)) + 1
  return { bar: barIndex + 1, beat: beatIndex + 1, subdivision: Math.max(1, Math.min(4, subdivision)), signature }
}

export function beatUnitTicks(project: TempoProject, ticks = 0): number {
  return project.ppq * 4 / Math.max(1, signatureAtTick(project, ticks).denominator)
}

export function barTicks(project: TempoProject, ticks = 0): number {
  const signature = signatureAtTick(project, ticks)
  return signatureBarTicks(project, signature)
}
