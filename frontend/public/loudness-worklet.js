// BS.1770-4 K-weighted loudness measurement for BDF Studio's local monitor bus.
// Uses exact published 48 kHz constants at 48 kHz and bilinear-transformed
// K-weighting filters for other host sample rates, with O(1) histogram-based
// integrated gating and 5.1 surround channel weights.
function computeKWeightingFilters(sr) {
  if (sr === 48000) {
    return {
      shelf: {
        b: [1.53512485958697, -2.69169618940638, 1.19839281085285],
        a: [-1.69065929318241, 0.73248077421585],
      },
      highpass: {
        b: [1, -2, 1],
        a: [-1.99004745483398, 0.99007225036621],
      },
    }
  }
  const safeSr = Number.isFinite(sr) && sr >= 8000 ? sr : 48000
  // Stage 1: High-shelf acoustic head model (BS.1770-4 / De Man analytical parameters)
  const db = 3.999843853973347
  const f0 = 1681.974450955533
  const Q = 0.7071752369554196
  const K = Math.tan(Math.PI * f0 / safeSr)
  const Vh = Math.pow(10, db / 20)
  const Vb = Math.pow(Vh, 0.4996667741545416)
  const a0s = 1 + K / Q + K * K
  const shelf = {
    b: [
      (Vh + Vb * K / Q + K * K) / a0s,
      2 * (K * K - Vh) / a0s,
      (Vh - Vb * K / Q + K * K) / a0s,
    ],
    a: [
      2 * (K * K - 1) / a0s,
      (1 - K / Q + K * K) / a0s,
    ],
  }
  // Stage 2: Revised Low-frequency B-weighting (RLB) high-pass
  const hpF0 = 38.13547087602444
  const hpQ = 0.5003270373238773
  const Kh = Math.tan(Math.PI * hpF0 / safeSr)
  const a0h = 1 + Kh / hpQ + Kh * Kh
  const highpass = {
    b: [1, -2, 1],
    a: [
      2 * (Kh * Kh - 1) / a0h,
      (1 - Kh / hpQ + Kh * Kh) / a0h,
    ],
  }
  return { shelf, highpass }
}

function bs1770ChannelWeight(channel, totalChannels) {
  if (totalChannels === 6) {
    // ITU-R BS.1770-4 5.1 layout: L, R, C, LFE (excluded), Ls (+1.5 dB), Rs (+1.5 dB)
    if (channel === 3) return 0.0
    if (channel === 4 || channel === 5) return 1.41
    return 1.0
  }
  if (totalChannels === 5) {
    return channel >= 3 ? 1.41 : 1.0
  }
  if (totalChannels === 4) {
    return channel >= 2 ? 1.41 : 1.0
  }
  return 1.0
}

class BdfStudioLoudnessProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    const sr = Number.isFinite(sampleRate) && sampleRate > 0 ? sampleRate : 48000
    this.exact48k = sr === 48000
    const filters = computeKWeightingFilters(sr)
    this.shelf = filters.shelf
    this.highpass = filters.highpass
    this.states = []
    this.truePeakStates = []
    this.truePeakLinear = 0
    this.momentaryLength = Math.max(1, Math.round(sr * 0.4))
    this.shortLength = Math.max(1, Math.round(sr * 3.0))
    this.momentaryRing = new Float64Array(this.momentaryLength)
    this.shortRing = new Float64Array(this.shortLength)
    this.momentaryIndex = 0
    this.shortIndex = 0
    this.momentaryFilled = 0
    this.shortFilled = 0
    this.momentarySum = 0
    this.shortSum = 0
    this.subblockLength = Math.max(1, Math.round(sr * 0.1))
    this.subblockSums = new Float64Array(4)
    this.subblockIndex = 0
    this.subblockFilled = 0
    this.currentSubblockSum = 0
    this.currentSubblockFrames = 0
    // Bounded recent-block snapshot for diagnostics/tests; actual integrated LUFS uses O(1) histogram.
    this.maxRetainedBlocks = 256
    this.integratedBlockEnergies = []
    this.histMinLu = -70.0
    this.histStepLu = 0.05
    this.histBins = 1800
    this.histCounts = new Uint32Array(this.histBins)
    this.histEnergySums = new Float64Array(this.histBins)
    this.histTotalCount = 0
    this.histTotalEnergy = 0
    this.histMinBin = this.histBins
    this.histMaxBin = -1
    this.framesSincePost = 0
    this.absoluteGateEnergy = Math.pow(10, (-70 + 0.691) / 10)
    this.measurementEpoch = 0
    this.postInterval = Math.max(1, Math.round(sr * 0.1))
    this.port.onmessage = event => {
      if ((event.data || {}).type === 'reset') {
        const epoch = Number(event.data.epoch)
        if (Number.isFinite(epoch)) this.measurementEpoch = epoch
        this.resetMeasurementState()
      }
    }
  }

  resetMeasurementState() {
    this.states = []
    this.truePeakStates = []
    this.truePeakLinear = 0
    this.momentaryRing.fill(0)
    this.shortRing.fill(0)
    this.momentaryIndex = 0
    this.shortIndex = 0
    this.momentaryFilled = 0
    this.shortFilled = 0
    this.momentarySum = 0
    this.shortSum = 0
    this.subblockSums.fill(0)
    this.subblockIndex = 0
    this.subblockFilled = 0
    this.currentSubblockSum = 0
    this.currentSubblockFrames = 0
    this.integratedBlockEnergies = []
    this.histCounts.fill(0)
    this.histEnergySums.fill(0)
    this.histTotalCount = 0
    this.histTotalEnergy = 0
    this.histMinBin = this.histBins
    this.histMaxBin = -1
    this.framesSincePost = 0
  }

  channelState(channel) {
    while (this.states.length <= channel) {
      this.states.push({ x1: 0, x2: 0, y1: 0, y2: 0, hx1: 0, hx2: 0, hy1: 0, hy2: 0 })
    }
    return this.states[channel]
  }

  truePeakState(channel) {
    while (this.truePeakStates.length <= channel) {
      this.truePeakStates.push({ x0: 0, x1: 0, x2: 0, x3: 0, count: 0 })
    }
    return this.truePeakStates[channel]
  }

  kWeighted(sample, state) {
    const shelf = this.shelf
    const shelved = shelf.b[0] * sample + shelf.b[1] * state.x1 + shelf.b[2] * state.x2 - shelf.a[0] * state.y1 - shelf.a[1] * state.y2
    if (!Number.isFinite(shelved)) {
      state.x1 = state.x2 = state.y1 = state.y2 = state.hx1 = state.hx2 = state.hy1 = state.hy2 = 0
      return 0
    }
    state.x2 = state.x1
    state.x1 = sample
    state.y2 = state.y1
    state.y1 = shelved
    const hp = this.highpass
    const filtered = hp.b[0] * shelved + hp.b[1] * state.hx1 + hp.b[2] * state.hx2 - hp.a[0] * state.hy1 - hp.a[1] * state.hy2
    if (!Number.isFinite(filtered)) {
      state.x1 = state.x2 = state.y1 = state.y2 = state.hx1 = state.hx2 = state.hy1 = state.hy2 = 0
      return 0
    }
    state.hx2 = state.hx1
    state.hx1 = shelved
    state.hy2 = state.hy1
    state.hy1 = filtered
    return filtered
  }

  catmullRom(p0, p1, p2, p3, u) {
    const u2 = u * u
    const u3 = u2 * u
    return 0.5 * ((2 * p1) + (-p0 + p2) * u + (2 * p0 - 5 * p1 + 4 * p2 - p3) * u2 + (-p0 + 3 * p1 - 3 * p2 + p3) * u3)
  }

  updateTruePeak(channel, sample) {
    if (!Number.isFinite(sample)) return
    const absolute = Math.abs(sample)
    if (absolute > this.truePeakLinear) this.truePeakLinear = absolute
    const state = this.truePeakState(channel)
    state.x0 = state.x1
    state.x1 = state.x2
    state.x2 = state.x3
    state.x3 = sample
    state.count += 1
    if (state.count < 4) return
    let interpolated = Math.abs(this.catmullRom(state.x0, state.x1, state.x2, state.x3, 0.25))
    if (Number.isFinite(interpolated) && interpolated > this.truePeakLinear) this.truePeakLinear = interpolated
    interpolated = Math.abs(this.catmullRom(state.x0, state.x1, state.x2, state.x3, 0.5))
    if (Number.isFinite(interpolated) && interpolated > this.truePeakLinear) this.truePeakLinear = interpolated
    interpolated = Math.abs(this.catmullRom(state.x0, state.x1, state.x2, state.x3, 0.75))
    if (Number.isFinite(interpolated) && interpolated > this.truePeakLinear) this.truePeakLinear = interpolated
  }

  truePeakDb() {
    if (!Number.isFinite(this.truePeakLinear) || this.truePeakLinear <= 1e-12) return -120
    return Math.max(-120, 20 * Math.log10(this.truePeakLinear))
  }

  resyncRingSum(ring, length) {
    let total = 0
    for (let index = 0; index < length; index++) total += ring[index]
    return total
  }

  pushWindowed(value) {
    const safeValue = Number.isFinite(value) && value >= 0 ? value : 0
    if (this.momentaryFilled === this.momentaryLength) this.momentarySum -= this.momentaryRing[this.momentaryIndex]
    else this.momentaryFilled += 1
    this.momentaryRing[this.momentaryIndex] = safeValue
    this.momentarySum += safeValue
    this.momentaryIndex += 1
    if (this.momentaryIndex >= this.momentaryLength) {
      this.momentaryIndex = 0
      this.momentarySum = this.resyncRingSum(this.momentaryRing, this.momentaryFilled)
    } else if (this.momentarySum < 0) {
      this.momentarySum = 0
    }

    if (this.shortFilled === this.shortLength) this.shortSum -= this.shortRing[this.shortIndex]
    else this.shortFilled += 1
    this.shortRing[this.shortIndex] = safeValue
    this.shortSum += safeValue
    this.shortIndex += 1
    if (this.shortIndex >= this.shortLength) {
      this.shortIndex = 0
      this.shortSum = this.resyncRingSum(this.shortRing, this.shortFilled)
    } else if (this.shortSum < 0) {
      this.shortSum = 0
    }
  }

  pushIntegratedSample(value) {
    const safeValue = Number.isFinite(value) && value >= 0 ? value : 0
    this.currentSubblockSum += safeValue
    this.currentSubblockFrames += 1
    if (this.currentSubblockFrames < this.subblockLength) return
    this.subblockSums[this.subblockIndex] = this.currentSubblockSum
    this.subblockIndex = (this.subblockIndex + 1) % this.subblockSums.length
    this.subblockFilled = Math.min(this.subblockSums.length, this.subblockFilled + 1)
    this.currentSubblockSum = 0
    this.currentSubblockFrames = 0
    if (this.subblockFilled < this.subblockSums.length) return
    let squareSum = 0
    for (let index = 0; index < this.subblockSums.length; index++) squareSum += this.subblockSums[index]
    const energy = squareSum / (this.subblockLength * this.subblockSums.length)
    if (!Number.isFinite(energy) || energy < this.absoluteGateEnergy) return
    const lu = -0.691 + 10 * Math.log10(energy)
    const bin = Math.max(0, Math.min(this.histBins - 1, Math.floor((lu - this.histMinLu) / this.histStepLu)))
    this.histCounts[bin] += 1
    this.histEnergySums[bin] += energy
    this.histTotalCount += 1
    this.histTotalEnergy += energy
    if (bin < this.histMinBin) this.histMinBin = bin
    if (bin > this.histMaxBin) this.histMaxBin = bin
    if (this.integratedBlockEnergies.length >= this.maxRetainedBlocks) {
      this.integratedBlockEnergies.shift()
    }
    this.integratedBlockEnergies.push(energy)
  }

  integratedLoudness() {
    if (!this.histTotalCount || this.histMaxBin < this.histMinBin) return -120
    const relativeGateEnergy = (this.histTotalEnergy / this.histTotalCount) * 0.1
    const relativeGateLu = -0.691 + 10 * Math.log10(Math.max(1e-14, relativeGateEnergy))
    const startBin = Math.max(this.histMinBin, Math.floor((relativeGateLu - this.histMinLu) / this.histStepLu))
    let gatedEnergySum = 0
    let gatedCount = 0
    for (let bin = startBin; bin <= this.histMaxBin; bin++) {
      const count = this.histCounts[bin]
      if (!count) continue
      const energySum = this.histEnergySums[bin]
      if (bin === startBin && (energySum / count) < relativeGateEnergy) continue
      gatedEnergySum += energySum
      gatedCount += count
    }
    if (!gatedCount || !Number.isFinite(gatedEnergySum) || gatedEnergySum <= 0) return -120
    return Math.max(-120, -0.691 + 10 * Math.log10(gatedEnergySum / gatedCount))
  }

  loudnessFor(sum, count) {
    if (!count || !Number.isFinite(sum) || sum <= 0) return -120
    const meanSquare = Math.max(1e-14, sum / count)
    return Math.max(-120, -0.691 + 10 * Math.log10(meanSquare))
  }

  process(inputs, outputs) {
    const input = inputs[0]
    const output = outputs[0]
    const totalChannels = input ? input.length : 0
    const frames = (input && input.length && input[0]) ? input[0].length : 128
    for (let frame = 0; frame < frames; frame++) {
      let weightedSquareSum = 0
      if (input) {
        for (let channel = 0; channel < totalChannels; channel++) {
          const raw = input[channel] ? input[channel][frame] : 0
          const sample = Number.isFinite(raw) ? raw : 0
          this.updateTruePeak(channel, sample)
          const weight = bs1770ChannelWeight(channel, totalChannels)
          if (weight > 0) {
            const filtered = this.kWeighted(sample, this.channelState(channel))
            weightedSquareSum += weight * filtered * filtered
          }
          if (output && output[channel]) output[channel][frame] = sample
        }
      }
      this.pushWindowed(weightedSquareSum)
      this.pushIntegratedSample(weightedSquareSum)
    }
    this.framesSincePost += frames
    if (this.framesSincePost >= this.postInterval) {
      this.framesSincePost = 0
      this.port.postMessage({
        momentary: this.loudnessFor(this.momentarySum, this.momentaryFilled),
        shortTerm: this.loudnessFor(this.shortSum, this.shortFilled),
        integrated: this.integratedLoudness(),
        truePeakDb: this.truePeakDb(),
        epoch: this.measurementEpoch,
        exact48k: this.exact48k,
        sampleRate,
      })
    }
    return true
  }
}

registerProcessor('bdf-studio-loudness', BdfStudioLoudnessProcessor)
