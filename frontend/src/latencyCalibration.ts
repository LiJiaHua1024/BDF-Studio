export const LATENCY_CALIBRATION_CAPTURE_SECONDS = 3.2
export const LATENCY_CALIBRATION_FIRST_CHIRP_SECONDS = 0.35
export const LATENCY_CALIBRATION_CHIRP_SPACING_SECONDS: readonly number[] = [0.43, 0.51, 0.47, 0.56]
export const LATENCY_CALIBRATION_MAX_LATENCY_MS = 500
export const LATENCY_CALIBRATION_SEARCH_PADDING_MS = 30

export interface CalibrationEmission {
  time: number
  variant: number
}

export interface LatencyCalibrationAnalysis {
  applicable: boolean
  reason: 'ok' | 'invalid-input' | 'no-signal' | 'low-confidence' | 'out-of-range'
  latencyMs: number
  latencyFrames: number
  confidence: number
  quality: 'low' | 'medium' | 'high'
  correlationCoefficient: number
  peakRatio: number
  correlationSnrDb: number
  peakCorrelation: number
  capturePeak: number
  captureRms: number
}

const CHIRP_VARIANTS: Array<[number, number]> = [
  [500, 5200],
  [5600, 700],
  [700, 6200],
  [6500, 900],
  [900, 7000],
]

function clamp01(value: number): number {
  return Math.max(0, Math.min(1, value))
}

export function calibrationChirpCount(): number {
  return CHIRP_VARIANTS.length
}

export function calibrationChirpDurationSeconds(sampleRate: number): number {
  return Math.max(1, Math.round(sampleRate * 0.024)) / sampleRate
}

export function createCalibrationChirp(sampleRate: number, variant: number): Float32Array<ArrayBuffer> {
  const [startHz, endHz] = CHIRP_VARIANTS[Math.abs(Math.round(variant)) % CHIRP_VARIANTS.length]
  const length = Math.max(1, Math.round(sampleRate * 0.024))
  const duration = length / sampleRate
  const output = new Float32Array(length)
  for (let index = 0; index < length; index++) {
    const time = index / sampleRate
    const phase = 2 * Math.PI * (startHz * time + ((endHz - startHz) * time * time) / (2 * duration))
    const envelope = 0.5 - 0.5 * Math.cos((2 * Math.PI * index) / Math.max(1, length - 1))
    output[index] = 0.32 * envelope * Math.sin(phase)
  }
  return output
}

export function calibrationEmissions(startTime: number): CalibrationEmission[] {
  let time = startTime
  return CHIRP_VARIANTS.map((_, variant) => {
    const emission = { time, variant }
    time += LATENCY_CALIBRATION_CHIRP_SPACING_SECONDS[variant % LATENCY_CALIBRATION_CHIRP_SPACING_SECONDS.length]
    return emission
  })
}

export function calibrationCaptureFrames(sampleRate: number): number {
  return Math.max(1, Math.round(sampleRate * LATENCY_CALIBRATION_CAPTURE_SECONDS))
}

export function buildCalibrationTemplate(frameCount: number, sampleRate: number, captureStartTime: number, emissions: CalibrationEmission[]): {
  template: Float32Array
  nonzeroIndexes: number[]
  energy: number
} {
  const template = new Float32Array(frameCount)
  const nonzeroIndexes: number[] = []
  let energy = 0
  for (const emission of emissions) {
    const chirp = createCalibrationChirp(sampleRate, emission.variant)
    const startFrame = Math.round((emission.time - captureStartTime) * sampleRate)
    for (let index = 0; index < chirp.length; index++) {
      const at = startFrame + index
      if (at < 0 || at >= frameCount) continue
      const value = chirp[index]
      template[at] = value
      nonzeroIndexes.push(at)
      energy += value * value
    }
  }
  nonzeroIndexes.sort((a, b) => a - b)
  return { template, nonzeroIndexes, energy }
}

function nextPowerOfTwo(value: number): number {
  let output = 1
  while (output < value) output <<= 1
  return output
}

function fft(real: Float64Array, imag: Float64Array, inverse: boolean) {
  const length = real.length
  for (let index = 1, reverse = 0; index < length; index++) {
    let bit = length >> 1
    for (; reverse & bit; bit >>= 1) reverse ^= bit
    reverse ^= bit
    if (index < reverse) {
      const temporaryReal = real[index]
      const temporaryImag = imag[index]
      real[index] = real[reverse]
      imag[index] = imag[reverse]
      real[reverse] = temporaryReal
      imag[reverse] = temporaryImag
    }
  }
  for (let size = 2; size <= length; size <<= 1) {
    const half = size >> 1
    const angle = (inverse ? 2 : -2) * Math.PI / size
    const stepReal = Math.cos(angle)
    const stepImag = Math.sin(angle)
    for (let start = 0; start < length; start += size) {
      let factorReal = 1
      let factorImag = 0
      for (let offset = 0; offset < half; offset++) {
        const even = start + offset
        const odd = even + half
        const oddReal = real[odd] * factorReal - imag[odd] * factorImag
        const oddImag = real[odd] * factorImag + imag[odd] * factorReal
        const evenReal = real[even]
        const evenImag = imag[even]
        real[even] = evenReal + oddReal
        imag[even] = evenImag + oddImag
        real[odd] = evenReal - oddReal
        imag[odd] = evenImag - oddImag
        const nextReal = factorReal * stepReal - factorImag * stepImag
        factorImag = factorReal * stepImag + factorImag * stepReal
        factorReal = nextReal
      }
    }
  }
  if (!inverse) return
  for (let index = 0; index < length; index++) {
    real[index] /= length
    imag[index] /= length
  }
}

function crossCorrelation(capture: Float32Array, template: Float32Array): Float64Array {
  const length = nextPowerOfTwo(capture.length + template.length - 1)
  const captureReal = new Float64Array(length)
  const captureImag = new Float64Array(length)
  const templateReal = new Float64Array(length)
  const templateImag = new Float64Array(length)
  for (let index = 0; index < capture.length; index++) captureReal[index] = capture[index]
  for (let index = 0; index < template.length; index++) templateReal[index] = template[template.length - 1 - index]
  fft(captureReal, captureImag, false)
  fft(templateReal, templateImag, false)
  for (let index = 0; index < length; index++) {
    const real = captureReal[index] * templateReal[index] - captureImag[index] * templateImag[index]
    const imag = captureReal[index] * templateImag[index] + captureImag[index] * templateReal[index]
    captureReal[index] = real
    captureImag[index] = imag
  }
  fft(captureReal, captureImag, true)
  return captureReal
}

function invalidAnalysis(reason: LatencyCalibrationAnalysis['reason']): LatencyCalibrationAnalysis {
  return {
    applicable: false,
    reason,
    latencyMs: 0,
    latencyFrames: 0,
    confidence: 0,
    quality: 'low',
    correlationCoefficient: 0,
    peakRatio: 0,
    correlationSnrDb: 0,
    peakCorrelation: 0,
    capturePeak: 0,
    captureRms: 0,
  }
}

export function analyzeLatencyCapture(captureInput: Float32Array, sampleRate: number, captureStartTime: number, emissions: CalibrationEmission[]): LatencyCalibrationAnalysis {
  if (!captureInput.length || !Number.isFinite(sampleRate) || sampleRate <= 0 || !emissions.length) return invalidAnalysis('invalid-input')
  const capture = Float32Array.from(captureInput, value => Number.isFinite(value) ? value : 0)
  let capturePeak = 0
  let captureSquareSum = 0
  for (let index = 0; index < capture.length; index++) {
    const absolute = Math.abs(capture[index])
    if (absolute > capturePeak) capturePeak = absolute
    captureSquareSum += capture[index] * capture[index]
  }
  const captureRms = Math.sqrt(captureSquareSum / capture.length)
  if (capturePeak < 0.0005) {
    const result = invalidAnalysis('no-signal')
    result.capturePeak = capturePeak
    result.captureRms = captureRms
    return result
  }

  const { template, nonzeroIndexes, energy: templateEnergy } = buildCalibrationTemplate(capture.length, sampleRate, captureStartTime, emissions)
  if (!templateEnergy || !nonzeroIndexes.length) return invalidAnalysis('invalid-input')
  const correlation = crossCorrelation(capture, template)
  const baseIndex = template.length - 1
  const maxApplyFrames = Math.round(sampleRate * LATENCY_CALIBRATION_MAX_LATENCY_MS / 1000)
  const maxSearchFrames = Math.min(
    Math.round(sampleRate * (LATENCY_CALIBRATION_MAX_LATENCY_MS + LATENCY_CALIBRATION_SEARCH_PADDING_MS) / 1000),
    capture.length - 1,
  )
  const magnitudes = new Float64Array(maxSearchFrames + 1)
  let strongestLag = 0
  let strongestMagnitude = 0
  for (let lag = 0; lag <= maxSearchFrames; lag++) {
    const magnitude = Math.abs(correlation[baseIndex + lag] || 0)
    magnitudes[lag] = magnitude
    if (magnitude > strongestMagnitude) {
      strongestMagnitude = magnitude
      strongestLag = lag
    }
  }
  let peakLag = strongestLag
  const directThreshold = strongestMagnitude * 0.05
  const directWindowFrames = Math.max(1, Math.round(sampleRate * 0.0015))
  for (let lag = 0; lag <= maxSearchFrames; lag++) {
    if (magnitudes[lag] < directThreshold) continue
    const end = Math.min(maxSearchFrames, lag + directWindowFrames)
    peakLag = lag
    for (let candidate = lag + 1; candidate <= end; candidate++) {
      if (magnitudes[candidate] > magnitudes[peakLag]) peakLag = candidate
    }
    break
  }
  const peakValue = correlation[baseIndex + peakLag] || 0
  const peakMagnitude = Math.abs(peakValue)

  const chirpWidth = Math.max(1, Math.round(sampleRate * 0.002))
  let secondMagnitude = 0
  let noiseSum = 0
  let noiseCount = 0
  for (let lag = 0; lag <= maxSearchFrames; lag++) {
    if (Math.abs(lag - peakLag) <= chirpWidth) continue
    const magnitude = Math.abs(correlation[baseIndex + lag] || 0)
    if (magnitude > secondMagnitude) secondMagnitude = magnitude
    noiseSum += magnitude
    noiseCount += 1
  }
  const noiseFloor = noiseCount ? noiseSum / noiseCount : 0

  let alignedEnergy = 0
  for (const templateIndex of nonzeroIndexes) {
    const captureIndex = templateIndex + peakLag
    if (captureIndex >= 0 && captureIndex < capture.length) alignedEnergy += capture[captureIndex] * capture[captureIndex]
  }
  const correlationCoefficient = alignedEnergy > 0 ? Math.min(1, peakMagnitude / Math.sqrt(templateEnergy * alignedEnergy)) : 0
  const peakRatio = secondMagnitude > 0 ? peakMagnitude / secondMagnitude : (peakMagnitude > 0 ? 99 : 0)
  const noiseRatio = noiseFloor > 0 ? peakMagnitude / noiseFloor : (peakMagnitude > 0 ? 99 : 0)
  const correlationSnrDb = noiseRatio > 0 ? 20 * Math.log10(noiseRatio) : 0

  const coefficientScore = clamp01((correlationCoefficient - 0.04) / 0.26)
  const ratioScore = clamp01((peakRatio - 1.15) / 1.35)
  const noiseScore = clamp01((noiseRatio - 3) / 7)
  const confidence = Math.max(0, Math.min(100, Math.round(100 * (0.5 * coefficientScore + 0.3 * ratioScore + 0.2 * noiseScore))))
  let quality: LatencyCalibrationAnalysis['quality'] = confidence >= 70 ? 'high' : confidence >= 40 ? 'medium' : 'low'
  if (peakRatio < 1.2 && quality === 'high') quality = 'medium'
  const latencyMs = peakLag * 1000 / sampleRate
  const base = invalidAnalysis(quality === 'low' ? 'low-confidence' : 'ok')
  base.latencyMs = latencyMs
  base.latencyFrames = peakLag
  base.confidence = confidence
  base.quality = quality
  base.correlationCoefficient = correlationCoefficient
  base.peakRatio = peakRatio
  base.correlationSnrDb = correlationSnrDb
  base.peakCorrelation = peakValue
  base.capturePeak = capturePeak
  base.captureRms = captureRms
  if (peakLag > maxApplyFrames) {
    base.applicable = false
    base.reason = 'out-of-range'
    return base
  }
  base.applicable = quality !== 'low'
  base.reason = base.applicable ? 'ok' : 'low-confidence'
  return base
}
