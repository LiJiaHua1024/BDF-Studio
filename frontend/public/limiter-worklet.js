class BdfStudioLimiterProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super()
    const settings = (options && options.processorOptions) || {}
    this.inputGain = Math.pow(10, (Number(settings.gain_db) || 0) / 20)
    this.ceilingDb = Number.isFinite(Number(settings.ceiling_db)) ? Number(settings.ceiling_db) : -0.3
    this.ceilingLinear = Math.pow(10, this.ceilingDb / 20)
    const attackMs = Math.max(0.1, Number(settings.attack_ms) || 1)
    const releaseMs = Math.max(10, Number(settings.release_ms) || 100)
    this.attackCoeff = Math.exp(-1 / Math.max(1, sampleRate * attackMs / 1000))
    this.releaseCoeff = Math.exp(-1 / Math.max(1, sampleRate * releaseMs / 1000))
    this.lookahead = Math.max(1, Math.round(sampleRate * (Number(settings.lookahead_ms) || 5) / 1000))
    this.size = 1
    while (this.size < this.lookahead + 256) this.size <<= 1
    this.mask = this.size - 1
    this.ring = [new Float32Array(this.size), new Float32Array(this.size)]
    this.writeIndex = 0
    this.reductionDb = 0
    this.blockIndex = 0
    this.attackPowers = new Float32Array(this.lookahead + 1)
    for (let index = 0; index <= this.lookahead; index++) this.attackPowers[index] = Math.pow(this.attackCoeff, index)
  }

  process(inputs, outputs) {
    const input = inputs[0] || []
    const output = outputs[0] || []
    const frames = (output[0] && output[0].length) || (input[0] && input[0].length) || 128
    const outputChannels = Math.max(1, output.length)
    const inputChannels = Math.max(1, input.length)

    for (let frame = 0; frame < frames; frame++) {
      const position = (this.writeIndex + frame) & this.mask
      for (let channel = 0; channel < outputChannels; channel++) {
        const source = input[Math.min(channel, inputChannels - 1)]
        this.ring[channel][position] = (source ? source[frame] : 0) * this.inputGain
      }
    }

    let meterPeak = 0
    for (let frame = 0; frame < frames; frame++) {
      const outputPosition = (this.writeIndex + frame - this.lookahead) & this.mask
      let backwardReduction = 0
      for (let offset = 0; offset <= this.lookahead; offset++) {
        const detectPosition = (outputPosition + offset) & this.mask
        let peak = 0
        for (let channel = 0; channel < outputChannels; channel++) {
          const value = Math.abs(this.ring[channel][detectPosition])
          if (value > peak) peak = value
        }
        if (peak > this.ceilingLinear) {
          const required = 20 * Math.log10(peak / this.ceilingLinear)
          const contribution = required * this.attackPowers[offset]
          if (contribution > backwardReduction) backwardReduction = contribution
        }
      }
      this.reductionDb = Math.max(backwardReduction, this.reductionDb * this.releaseCoeff)
      const gain = Math.pow(10, -this.reductionDb / 20)
      for (let channel = 0; channel < outputChannels; channel++) {
        const value = this.ring[channel][outputPosition] * gain
        output[channel][frame] = value
        const peak = Math.abs(value)
        if (peak > meterPeak) meterPeak = peak
      }
    }

    this.writeIndex = (this.writeIndex + frames) & this.mask
    this.blockIndex += 1
    if (this.blockIndex % 4 === 0) {
      this.port.postMessage({ reductionDb: this.reductionDb, outputPeak: meterPeak })
    }
    return true
  }
}

registerProcessor('bdf-studio-limiter', BdfStudioLimiterProcessor)
