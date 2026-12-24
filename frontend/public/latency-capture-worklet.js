class BdfStudioLatencyCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super()
    const sr = Number.isFinite(sampleRate) && sampleRate > 0 ? sampleRate : 48000
    const rawRequested = Number(options && options.processorOptions && options.processorOptions.frames)
    const requested = Number.isFinite(rawRequested) && rawRequested > 0 ? rawRequested : sr * 3.2
    this.maximumFrames = Math.max(1, Math.round(requested))
    this.samples = new Float32Array(this.maximumFrames)
    this.refSamples = new Float32Array(this.maximumFrames)
    this.refChannel = -1
    this.monoEnergy = 0
    this.refEnergy = 0
    this.filled = 0
    this.started = false
    this.startFrame = 0
    this.done = false
  }

  process(inputs) {
    if (this.done) return false
    const input = inputs[0]
    if (!input || !input.length || !input[0] || !input[0].length) return true
    if (!this.started) {
      this.started = true
      this.startFrame = currentFrame
      this.port.postMessage({ type: 'start', frame: currentFrame, sampleRate })
    }
    const frames = input[0].length
    const channels = input.length
    for (let frame = 0; frame < frames && this.filled < this.maximumFrames; frame++) {
      let sum = 0
      let refSample = 0
      for (let channel = 0; channel < channels; channel++) {
        const raw = input[channel] ? input[channel][frame] : 0
        const value = Number.isFinite(raw) ? raw : 0
        sum += value
        if (this.refChannel < 0 && Math.abs(value) > 1e-7) {
          this.refChannel = channel
        }
        if (channel === (this.refChannel >= 0 ? this.refChannel : 0)) {
          refSample = value
        }
      }
      const mono = sum / channels
      this.samples[this.filled] = mono
      this.refSamples[this.filled] = refSample
      this.monoEnergy += mono * mono
      this.refEnergy += refSample * refSample
      this.filled += 1
    }
    if (this.filled >= this.maximumFrames) {
      this.done = true
      const phaseCancelled = channels > 1 && this.refEnergy > 1e-10 && this.monoEnergy < this.refEnergy * 0.05
      const payloadSamples = phaseCancelled ? this.refSamples : this.samples
      this.port.postMessage(
        {
          type: 'done',
          frame: currentFrame,
          startFrame: this.startFrame,
          sampleRate,
          samples: payloadSamples,
          phaseCancelled,
        },
        [payloadSamples.buffer],
      )
      return false
    }
    return true
  }
}

registerProcessor('bdf-studio-latency-capture', BdfStudioLatencyCaptureProcessor)
