class BdfStudioLimiterProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super()
    const settings = (options && options.processorOptions) || {}
    const gainDb = Number.isFinite(Number(settings.gain_db)) ? Number(settings.gain_db) : 0
    this.inputGain = Math.pow(10, Math.max(-60, Math.min(60, gainDb)) / 20)
    this.ceilingDb = Number.isFinite(Number(settings.ceiling_db))
      ? Math.max(-60, Math.min(0, Number(settings.ceiling_db)))
      : -0.3
    this.ceilingLinear = Math.pow(10, this.ceilingDb / 20)
    const rawAttack = Number(settings.attack_ms)
    const rawRelease = Number(settings.release_ms)
    const rawLookahead = Number(settings.lookahead_ms)
    const attackMs = Math.max(0.1, Number.isFinite(rawAttack) && rawAttack > 0 ? rawAttack : 1)
    const releaseMs = Math.max(10, Number.isFinite(rawRelease) && rawRelease > 0 ? rawRelease : 100)
    const lookaheadMs = Math.max(0.1, Math.min(50, Number.isFinite(rawLookahead) && rawLookahead > 0 ? rawLookahead : 5))
    const sr = Number.isFinite(sampleRate) && sampleRate > 0 ? sampleRate : 48000
    this.attackCoeff = Math.exp(-1 / Math.max(1, sr * attackMs / 1000))
    this.releaseCoeff = Math.exp(-1 / Math.max(1, sr * releaseMs / 1000))
    this.lookahead = Math.max(1, Math.round(sr * lookaheadMs / 1000))
    this.size = 1
    while (this.size < this.lookahead + 256) this.size <<= 1
    this.mask = this.size - 1
    this.ring = [new Float32Array(this.size), new Float32Array(this.size)]
    this.dequeIdx = new Float64Array(this.size)
    this.dequeReq = new Float32Array(this.size)
    this.dequeHead = 0
    this.dequeTail = 0
    this.totalWritten = 0
    this.writeIndex = 0
    this.reductionDb = 0
    this.blockIndex = 0
    this.attackPowers = new Float32Array(this.lookahead + 1)
    for (let index = 0; index <= this.lookahead; index++) this.attackPowers[index] = Math.pow(this.attackCoeff, index)
  }

  ensureCapacity(channels, frames) {
    const minSize = this.lookahead + frames + 4
    if (minSize > this.size) {
      let nextSize = this.size
      while (nextSize < minSize) nextSize <<= 1
      const nextMask = nextSize - 1
      const nextRing = this.ring.map(buf => {
        const grown = new Float32Array(nextSize)
        const history = Math.min(this.size, this.lookahead + 1)
        for (let offset = 1; offset <= history; offset++) {
          const oldPos = (this.writeIndex - offset) & this.mask
          const newPos = (this.writeIndex - offset) & nextMask
          grown[newPos] = buf[oldPos]
        }
        return grown
      })
      const nextDequeIdx = new Float64Array(nextSize)
      const nextDequeReq = new Float32Array(nextSize)
      let count = 0
      while (this.dequeHead !== this.dequeTail) {
        nextDequeIdx[count] = this.dequeIdx[this.dequeHead]
        nextDequeReq[count] = this.dequeReq[this.dequeHead]
        this.dequeHead = (this.dequeHead + 1) & this.mask
        count += 1
      }
      this.size = nextSize
      this.mask = nextMask
      this.ring = nextRing
      this.dequeIdx = nextDequeIdx
      this.dequeReq = nextDequeReq
      this.dequeHead = 0
      this.dequeTail = count & this.mask
    }
    while (this.ring.length < channels) {
      this.ring.push(new Float32Array(this.size))
    }
  }

  process(inputs, outputs) {
    const input = inputs[0] || []
    const output = outputs[0] || []
    const frames = (output[0] && output[0].length) || (input[0] && input[0].length) || 128
    const outputChannels = Math.max(1, output.length)
    const inputChannels = input.length
    this.ensureCapacity(outputChannels, frames)

    let meterPeak = 0
    for (let frame = 0; frame < frames; frame++) {
      const writePos = (this.writeIndex + frame) & this.mask
      const sampleIndex = this.totalWritten + frame
      let framePeak = 0

      if (inputChannels === 0) {
        for (let channel = 0; channel < outputChannels; channel++) {
          this.ring[channel][writePos] = 0
        }
      } else if (inputChannels <= outputChannels) {
        for (let channel = 0; channel < outputChannels; channel++) {
          const srcBuf = input[Math.min(channel, inputChannels - 1)]
          const raw = srcBuf ? srcBuf[frame] : 0
          const scaled = (Number.isFinite(raw) ? raw : 0) * this.inputGain
          const value = Number.isFinite(scaled) ? scaled : 0
          this.ring[channel][writePos] = value
          const absVal = Math.abs(value)
          if (absVal > framePeak) framePeak = absVal
        }
      } else {
        // Fold excess channels cleanly into output channels while tracking peak across all input channels.
        for (let channel = 0; channel < outputChannels; channel++) {
          this.ring[channel][writePos] = 0
        }
        const foldScale = outputChannels === 1 ? 1 / inputChannels : 1
        const extraScale = outputChannels > 1 ? 1 / Math.sqrt(outputChannels) : 1
        for (let srcCh = 0; srcCh < inputChannels; srcCh++) {
          const srcBuf = input[srcCh]
          const raw = srcBuf ? srcBuf[frame] : 0
          const scaled = (Number.isFinite(raw) ? raw : 0) * this.inputGain
          const value = Number.isFinite(scaled) ? scaled : 0
          const absVal = Math.abs(value)
          if (absVal > framePeak) framePeak = absVal
          if (outputChannels === 1) {
            this.ring[0][writePos] += value * foldScale
          } else if (srcCh < outputChannels) {
            this.ring[srcCh][writePos] += value
          } else {
            const folded = value * extraScale
            for (let dstCh = 0; dstCh < outputChannels; dstCh++) {
              this.ring[dstCh][writePos] += folded
            }
          }
        }
        for (let channel = 0; channel < outputChannels; channel++) {
          const foldedAbs = Math.abs(this.ring[channel][writePos])
          if (foldedAbs > framePeak) framePeak = foldedAbs
        }
      }

      const required = framePeak > this.ceilingLinear
        ? Math.min(120, 20 * Math.log10(framePeak / this.ceilingLinear))
        : 0
      const outputSampleIndex = sampleIndex - this.lookahead

      while (this.dequeHead !== this.dequeTail && this.dequeIdx[this.dequeHead] < outputSampleIndex) {
        this.dequeHead = (this.dequeHead + 1) & this.mask
      }
      if (required > 0) {
        while (this.dequeHead !== this.dequeTail) {
          const back = (this.dequeTail - 1) & this.mask
          const diff = sampleIndex - this.dequeIdx[back]
          if (diff > this.lookahead || this.dequeReq[back] <= required * this.attackPowers[diff]) {
            this.dequeTail = back
          } else {
            break
          }
        }
        this.dequeIdx[this.dequeTail] = sampleIndex
        this.dequeReq[this.dequeTail] = required
        this.dequeTail = (this.dequeTail + 1) & this.mask
      }

      let backwardReduction = 0
      if (this.dequeHead !== this.dequeTail) {
        const offset = this.dequeIdx[this.dequeHead] - outputSampleIndex
        if (offset >= 0 && offset <= this.lookahead) {
          backwardReduction = this.dequeReq[this.dequeHead] * this.attackPowers[offset]
        }
      }

      const released = this.reductionDb * this.releaseCoeff
      const nextReduction = Math.max(backwardReduction, Number.isFinite(released) ? released : 0)
      this.reductionDb = Number.isFinite(nextReduction) ? Math.max(0, Math.min(120, nextReduction)) : 0
      const gain = Math.pow(10, -this.reductionDb / 20)
      const outputPosition = (writePos - this.lookahead) & this.mask
      for (let channel = 0; channel < outputChannels; channel++) {
        const outBuf = output[channel]
        if (!outBuf) continue
        const rawOut = this.ring[channel][outputPosition] * gain
        const safeOut = Number.isFinite(rawOut) ? rawOut : 0
        outBuf[frame] = safeOut
        const peak = Math.abs(safeOut)
        if (peak > meterPeak) meterPeak = peak
      }
    }

    this.writeIndex = (this.writeIndex + frames) & this.mask
    this.totalWritten += frames
    this.blockIndex += 1
    if (this.blockIndex % 4 === 0) {
      this.port.postMessage({
        reductionDb: Number.isFinite(this.reductionDb) ? this.reductionDb : 0,
        outputPeak: Number.isFinite(meterPeak) ? meterPeak : 0,
      })
    }
    return true
  }
}

registerProcessor('bdf-studio-limiter', BdfStudioLimiterProcessor)
