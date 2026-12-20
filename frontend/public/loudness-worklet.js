// BS.1770-style K-weighted loudness measurement for BDF Studio's local monitor bus.
// The shelf coefficients are the published 48 kHz K-weighting constants. The UI
// labels measurements as approximate whenever the host AudioContext uses another rate.
class BdfStudioLoudnessProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    this.exact48k = sampleRate === 48000
    this.shelf = { b: [1.53512485958697, -2.69169618940638, 1.19839281085285], a: [-1.69065929318241, 0.73248077421585] }
    this.highpass = { b: [1, -2, 1], a: [-1.99004745483398, 0.99007225036621] }
    this.states = []
    this.truePeakStates = []
    this.truePeakLinear = 0
    this.momentaryLength = Math.max(1, Math.round(sampleRate * 0.4))
    this.shortLength = Math.max(1, Math.round(sampleRate * 3.0))
    this.momentaryRing = new Float32Array(this.momentaryLength)
    this.shortRing = new Float32Array(this.shortLength)
    this.momentaryIndex = 0
    this.shortIndex = 0
    this.momentaryFilled = 0
    this.shortFilled = 0
    this.momentarySum = 0
    this.shortSum = 0
    this.subblockLength = Math.max(1, Math.round(sampleRate * 0.1))
    this.subblockSums = new Float64Array(4)
    this.subblockIndex = 0
    this.subblockFilled = 0
    this.currentSubblockSum = 0
    this.currentSubblockFrames = 0
    this.integratedBlockEnergies = []
    this.framesSincePost = 0
    this.absoluteGateEnergy = Math.pow(10, (-70 + 0.691) / 10)
    this.measurementEpoch = 0
    this.postInterval = Math.max(1, Math.round(sampleRate * 0.1))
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
    state.x2 = state.x1
    state.x1 = sample
    state.y2 = state.y1
    state.y1 = shelved
    const hp = this.highpass
    const filtered = hp.b[0] * shelved + hp.b[1] * state.hx1 + hp.b[2] * state.hx2 - hp.a[0] * state.hy1 - hp.a[1] * state.hy2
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
    if (interpolated > this.truePeakLinear) this.truePeakLinear = interpolated
    interpolated = Math.abs(this.catmullRom(state.x0, state.x1, state.x2, state.x3, 0.5))
    if (interpolated > this.truePeakLinear) this.truePeakLinear = interpolated
    interpolated = Math.abs(this.catmullRom(state.x0, state.x1, state.x2, state.x3, 0.75))
    if (interpolated > this.truePeakLinear) this.truePeakLinear = interpolated
  }

  truePeakDb() {
    if (this.truePeakLinear <= 1e-12) return -120
    return Math.max(-120, 20 * Math.log10(this.truePeakLinear))
  }

  pushWindowed(value) {
    if (this.momentaryFilled === this.momentaryLength) this.momentarySum -= this.momentaryRing[this.momentaryIndex]
    else this.momentaryFilled += 1
    this.momentaryRing[this.momentaryIndex] = value
    this.momentarySum += value
    this.momentaryIndex = (this.momentaryIndex + 1) % this.momentaryLength

    if (this.shortFilled === this.shortLength) this.shortSum -= this.shortRing[this.shortIndex]
    else this.shortFilled += 1
    this.shortRing[this.shortIndex] = value
    this.shortSum += value
    this.shortIndex = (this.shortIndex + 1) % this.shortLength
  }

  pushIntegratedSample(value) {
    this.currentSubblockSum += value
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
    if (energy >= this.absoluteGateEnergy) this.integratedBlockEnergies.push(energy)
  }

  integratedLoudness() {
    if (!this.integratedBlockEnergies.length) return -120
    const absoluteGateEnergy = this.absoluteGateEnergy
    let absoluteEnergySum = 0
    let absoluteCount = 0
    for (let index = 0; index < this.integratedBlockEnergies.length; index++) {
      const energy = this.integratedBlockEnergies[index]
      if (energy >= absoluteGateEnergy) {
        absoluteEnergySum += energy
        absoluteCount += 1
      }
    }
    if (!absoluteCount) return -120
    const relativeGateEnergy = (absoluteEnergySum / absoluteCount) * 0.1
    let gatedEnergySum = 0
    let gatedCount = 0
    for (let index = 0; index < this.integratedBlockEnergies.length; index++) {
      const energy = this.integratedBlockEnergies[index]
      if (energy >= absoluteGateEnergy && energy >= relativeGateEnergy) {
        gatedEnergySum += energy
        gatedCount += 1
      }
    }
    if (!gatedCount) return -120
    return Math.max(-120, -0.691 + 10 * Math.log10(gatedEnergySum / gatedCount))
  }

  loudnessFor(sum, count) {
    if (!count) return -120
    const meanSquare = Math.max(1e-14, sum / count)
    return Math.max(-120, -0.691 + 10 * Math.log10(meanSquare))
  }

  process(inputs, outputs) {
    const input = inputs[0]
    const output = outputs[0]
    const frames = input && input.length ? input[0].length : 128
    for (let frame = 0; frame < frames; frame++) {
      let weightedSquareSum = 0
      if (input) {
        for (let channel = 0; channel < input.length; channel++) {
          const sample = input[channel][frame] || 0
          this.updateTruePeak(channel, sample)
          const filtered = this.kWeighted(sample, this.channelState(channel))
          weightedSquareSum += filtered * filtered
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
