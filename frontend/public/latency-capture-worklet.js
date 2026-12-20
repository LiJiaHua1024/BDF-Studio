class BdfStudioLatencyCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super()
    const requested = Number((options && options.processorOptions && options.processorOptions.frames) || sampleRate * 3.2)
    this.maximumFrames = Math.max(1, Math.round(requested))
    this.samples = new Float32Array(this.maximumFrames)
    this.filled = 0
    this.started = false
    this.done = false
  }

  process(inputs) {
    if (this.done) return false
    if (!this.started) {
      this.started = true
      this.port.postMessage({ type: 'start', frame: currentFrame, sampleRate })
    }
    const input = inputs[0]
    if (!input || !input.length) return true
    const frames = input[0].length
    for (let frame = 0; frame < frames && this.filled < this.maximumFrames; frame++) {
      let sum = 0
      for (let channel = 0; channel < input.length; channel++) sum += input[channel][frame] || 0
      this.samples[this.filled] = sum / input.length
      this.filled += 1
    }
    if (this.filled >= this.maximumFrames) {
      this.done = true
      this.port.postMessage({ type: 'done', frame: currentFrame, sampleRate, samples: this.samples })
      return false
    }
    return true
  }
}

registerProcessor('bdf-studio-latency-capture', BdfStudioLatencyCaptureProcessor)
