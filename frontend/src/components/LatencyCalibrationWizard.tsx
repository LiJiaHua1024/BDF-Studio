import { useEffect, useRef, useState } from 'react'
import { Activity, AlertTriangle, CheckCircle2, Mic, Speaker } from 'lucide-react'
import { useI18n } from '../i18n'
import { DawModal } from './daw/DawModal'
import {
  analyzeLatencyCapture,
  calibrationCaptureFrames,
  calibrationEmissions,
  createCalibrationChirp,
  LATENCY_CALIBRATION_CAPTURE_SECONDS,
  LATENCY_CALIBRATION_MAX_LATENCY_MS,
  type CalibrationEmission,
  type LatencyCalibrationAnalysis,
} from '../latencyCalibration'

export interface LatencyCalibrationMeasurement extends LatencyCalibrationAnalysis {
  sampleRate: number
  measuredAt: string
  deviceId?: string
  inputChannel?: number
}

interface Props {
  open: boolean
  inputDeviceId?: string
  inputChannel?: number
  inputDeviceLabel?: string
  outputDeviceLabel?: string
  onClose(): void
  onApply(milliseconds: number, measurement: LatencyCalibrationMeasurement): void
}

type Phase = 'prepare' | 'measuring' | 'result'

function timeout<T>(promise: Promise<T>, milliseconds: number, message: string): Promise<T> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error(message)), milliseconds)
    promise.then(
      value => {
        window.clearTimeout(timer)
        resolve(value)
      },
      error => {
        window.clearTimeout(timer)
        reject(error)
      },
    )
  })
}

export function qualityLabelKey(quality: LatencyCalibrationAnalysis['quality']): string {
  return quality === 'high' ? 'High confidence' : quality === 'medium' ? 'Medium confidence' : 'Low confidence'
}

export default function LatencyCalibrationWizard(props: Props) {
  const { t } = useI18n()
  const [phase, setPhase] = useState<Phase>('prepare')
  const [measurement, setMeasurement] = useState<LatencyCalibrationMeasurement | null>(null)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState(0)
  const [applied, setApplied] = useState(false)
  const [detectedInputLabel, setDetectedInputLabel] = useState('')
  const [detectedOutputLabel, setDetectedOutputLabel] = useState('')
  const runRef = useRef(0)
  const cleanupRef = useRef<(() => void) | null>(null)
  const startedAtRef = useRef(0)

  useEffect(() => {
    if (!props.open) return
    if (props.inputDeviceLabel) setDetectedInputLabel(props.inputDeviceLabel)
    if (props.outputDeviceLabel) setDetectedOutputLabel(props.outputDeviceLabel)
    if (!navigator.mediaDevices?.enumerateDevices) return
    let cancelled = false
    navigator.mediaDevices.enumerateDevices()
      .then(devices => {
        if (cancelled) return
        const inputs = devices.filter(d => d.kind === 'audioinput')
        const outputs = devices.filter(d => d.kind === 'audiooutput')
        const matchedIn = (props.inputDeviceId ? inputs.find(d => d.deviceId === props.inputDeviceId) : null) || inputs.find(d => d.deviceId === 'default') || inputs[0]
        const matchedOut = outputs.find(d => d.deviceId === 'default') || outputs[0]
        if (!props.inputDeviceLabel && matchedIn?.label) setDetectedInputLabel(matchedIn.label)
        if (!props.outputDeviceLabel && matchedOut?.label) setDetectedOutputLabel(matchedOut.label)
      })
      .catch(() => {})
    return () => { cancelled = true }
  }, [props.open, props.inputDeviceId, props.inputDeviceLabel, props.outputDeviceLabel])

  const describeError = (captureError: any): string => {
    const name = String(captureError?.name || '')
    if (name === 'NotAllowedError') return t('Microphone permission was denied. Allow microphone access in system settings, then retry the calibration.')
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return t('No microphone input device was found for acoustic latency calibration.')
    if (name === 'NotReadableError' || name === 'AbortError') return t('The selected microphone could not be read. Check whether another application is using it, then retry.')
    if (name === 'OverconstrainedError') return t('The selected input device or channel is unavailable for raw calibration capture.')
    return captureError?.message || String(captureError)
  }

  const cancelMeasurement = () => {
    runRef.current += 1
    cleanupRef.current?.()
    cleanupRef.current = null
    startedAtRef.current = 0
    setProgress(0)
    setPhase('prepare')
  }

  const close = () => {
    cancelMeasurement()
    props.onClose()
  }

  useEffect(() => () => {
    runRef.current += 1
    cleanupRef.current?.()
    cleanupRef.current = null
  }, [])

  useEffect(() => {
    if (props.open) return
    cancelMeasurement()
    setError('')
    setMeasurement(null)
    setApplied(false)
  }, [props.open])

  useEffect(() => {
    if (!props.open || phase !== 'measuring') return
    const timer = window.setInterval(() => {
      if (!startedAtRef.current) return
      setProgress(Math.min(96, ((performance.now() - startedAtRef.current) / (LATENCY_CALIBRATION_CAPTURE_SECONDS * 1000)) * 100))
    }, 100)
    return () => window.clearInterval(timer)
  }, [phase, props.open])

  async function startMeasurement() {
    setError('')
    setMeasurement(null)
    setApplied(false)
    if (!navigator.mediaDevices?.getUserMedia) {
      setError(t('This environment does not expose microphone input for acoustic latency calibration'))
      return
    }
    const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext
    if (!AudioContextClass) {
      setError(t('This environment does not expose WebAudio for acoustic latency calibration'))
      return
    }

    cancelMeasurement()
    const run = runRef.current + 1
    runRef.current = run
    const active = () => runRef.current === run
    let stream: MediaStream | null = null
    let ctx: AudioContext | null = null
    let captureNode: AudioWorkletNode | null = null
    let sourceNode: MediaStreamAudioSourceNode | null = null
    let splitter: ChannelSplitterNode | null = null
    let merger: ChannelMergerNode | null = null
    let zeroGain: GainNode | null = null
    let outputGain: GainNode | null = null
    const chirpSources: AudioBufferSourceNode[] = []
    const cleanup = () => {
      while (chirpSources.length) {
        const node = chirpSources.pop()!
        try { node.stop(0) } catch {}
        try { node.disconnect() } catch {}
      }
      if (captureNode) {
        captureNode.port.onmessage = null
        captureNode.port.onmessageerror = null
        try { captureNode.disconnect() } catch {}
        captureNode = null
      }
      if (splitter) {
        try { splitter.disconnect() } catch {}
        splitter = null
      }
      if (merger) {
        try { merger.disconnect() } catch {}
        merger = null
      }
      if (zeroGain) {
        try { zeroGain.disconnect() } catch {}
        zeroGain = null
      }
      if (outputGain) {
        try { outputGain.disconnect() } catch {}
        outputGain = null
      }
      if (sourceNode) {
        try { sourceNode.disconnect() } catch {}
        sourceNode = null
      }
      if (stream) {
        stream.getTracks().forEach(track => track.stop())
        stream = null
      }
      if (ctx) {
        void ctx.close().catch(() => {})
        ctx = null
      }
    }
    cleanupRef.current = cleanup
    startedAtRef.current = performance.now()
    setProgress(2)
    setPhase('measuring')

    try {
      ctx = new AudioContextClass() as AudioContext
      void ctx.resume().catch(() => {})
      if (!ctx.audioWorklet?.addModule) throw new Error(t('This environment does not expose AudioWorklet capture for acoustic latency calibration'))
      const frames = calibrationCaptureFrames(ctx.sampleRate)
      await ctx.audioWorklet.addModule('/latency-capture-worklet.js')
      if (!active() || !ctx) return
      const requestedChannel = Math.max(0, Math.min(64, Math.round(props.inputChannel || 0)))
      const audioConstraints: MediaTrackConstraints = {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      }
      if (requestedChannel) audioConstraints.channelCount = { ideal: Math.max(2, requestedChannel) }
      if (props.inputDeviceId) audioConstraints.deviceId = { exact: props.inputDeviceId }
      stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints })
      if (!active() || !ctx) return
      const trackSettings = stream.getAudioTracks()[0]?.getSettings() || {}
      const settingsChannelCount = Number(trackSettings.channelCount || 0)
      if (requestedChannel && settingsChannelCount && settingsChannelCount < requestedChannel) {
        throw new Error(t('Input channel {channel} is unavailable; this device exposes {count} channels', { channel: requestedChannel, count: settingsChannelCount }))
      }

      sourceNode = ctx.createMediaStreamSource(stream)
      const inputChannelCount = sourceNode.channelCount || settingsChannelCount
      if (requestedChannel && inputChannelCount && inputChannelCount < requestedChannel) {
        throw new Error(t('Input channel {channel} is unavailable; this device exposes {count} channels', { channel: requestedChannel, count: inputChannelCount }))
      }
      let captureInput: AudioNode = sourceNode
      if (requestedChannel) {
        const splitterChannels = Math.max(requestedChannel, inputChannelCount || requestedChannel)
        splitter = ctx.createChannelSplitter(splitterChannels)
        merger = ctx.createChannelMerger(1)
        sourceNode.connect(splitter)
        splitter.connect(merger, requestedChannel - 1, 0)
        captureInput = merger
      }
      captureNode = new AudioWorkletNode(ctx, 'bdf-studio-latency-capture', {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [1],
        processorOptions: { frames },
      })
      zeroGain = ctx.createGain()
      zeroGain.gain.value = 0
      captureInput.connect(captureNode)
      captureNode.connect(zeroGain)
      zeroGain.connect(ctx.destination)

      let resolveStart!: (frame: number) => void
      let rejectStart!: (error: Error) => void
      let resolveDone!: (samples: Float32Array) => void
      let rejectDone!: (error: Error) => void
      const startPromise = new Promise<number>((resolve, reject) => { resolveStart = resolve; rejectStart = reject })
      const donePromise = new Promise<Float32Array>((resolve, reject) => { resolveDone = resolve; rejectDone = reject })
      let captureStartFrame: number | null = null
      captureNode.port.onmessage = event => {
        const data = event.data || {}
        if (data.type === 'start') {
          captureStartFrame = Number(data.frame) || 0
          resolveStart(captureStartFrame)
        } else if (data.type === 'done' && data.samples) {
          resolveDone(data.samples instanceof Float32Array ? data.samples : new Float32Array(data.samples))
        }
      }
      captureNode.port.onmessageerror = () => {
        rejectStart(new Error(t('Calibration capture data could not be read')))
        rejectDone(new Error(t('Calibration capture data could not be read')))
      }

      await ctx.resume()
      if (!active() || !ctx) return
      const firstCaptureFrame = await timeout(startPromise, 2500, t('Calibration capture did not start'))
      if (!active() || !ctx) return
      const captureStartTime = firstCaptureFrame / ctx.sampleRate
      const firstEmissionTime = ctx.currentTime + 0.22
      const emissions: CalibrationEmission[] = calibrationEmissions(firstEmissionTime)
      outputGain = ctx.createGain()
      outputGain.gain.value = 0.92
      outputGain.connect(ctx.destination)
      for (const emission of emissions) {
        const chirp = createCalibrationChirp(ctx.sampleRate, emission.variant)
        const buffer = ctx.createBuffer(1, chirp.length, ctx.sampleRate)
        buffer.copyToChannel(chirp, 0)
        const chirpSource = ctx.createBufferSource()
        chirpSource.buffer = buffer
        chirpSource.connect(outputGain)
        chirpSource.start(emission.time)
        chirpSources.push(chirpSource)
      }
      const samples = await timeout(donePromise, Math.ceil((LATENCY_CALIBRATION_CAPTURE_SECONDS + 1.5) * 1000), t('Calibration capture timed out'))
      if (!active() || !ctx) return
      const analysis = analyzeLatencyCapture(samples, ctx.sampleRate, captureStartTime, emissions)
      const result: LatencyCalibrationMeasurement = {
        ...analysis,
        sampleRate: ctx.sampleRate,
        measuredAt: new Date().toISOString(),
        deviceId: trackSettings.deviceId ? String(trackSettings.deviceId) : props.inputDeviceId || undefined,
        inputChannel: requestedChannel || undefined,
      }
      setMeasurement(result)
      setProgress(100)
      setPhase('result')
    } catch (captureError: any) {
      if (!active()) return
      setError(describeError(captureError))
      setPhase('prepare')
    } finally {
      if (runRef.current === run) cleanupRef.current = null
      cleanup()
    }
  }

  const retry = () => {
    cancelMeasurement()
    setMeasurement(null)
    setApplied(false)
    setPhase('prepare')
    setError('')
  }

  const apply = () => {
    if (!measurement?.applicable || applied) return
    const milliseconds = Math.max(0, Math.min(LATENCY_CALIBRATION_MAX_LATENCY_MS, Math.round(measurement.latencyMs)))
    props.onApply(milliseconds, measurement)
    setApplied(true)
  }

  const showMeasuredValue = measurement ? measurement.quality !== 'low' : false
  const failureText = measurement?.reason === 'no-signal'
    ? t('No usable calibration signal was captured. Check that the speakers are unmuted, the microphone is close to them, and the correct input device is selected.')
    : measurement?.reason === 'out-of-range'
      ? t('The measured delay is outside the supported 0–{max} ms compensation range and was not applied.', { max: LATENCY_CALIBRATION_MAX_LATENCY_MS })
      : measurement?.reason === 'low-confidence'
        ? t('The calibration correlation is too ambiguous to trust. Lower background noise, increase speaker volume, move the microphone closer, then retry.')
        : ''

  return (
    <DawModal
      open={props.open}
      title={t('Acoustic latency calibration')}
      ariaLabel={t('Acoustic latency calibration')}
      width={500}
      className="latency-calibration-modal"
      onClose={close}
      footer={phase === 'prepare' ? (
        <span className="latency-calibration-footer-actions">
          <button type="button" className="bdf-btn" onClick={close}>{t('Cancel')}</button>
          <button type="button" className="bdf-btn primary" onClick={() => void startMeasurement()}>{t('Start measurement')}</button>
        </span>
      ) : phase === 'measuring' ? (
        <>
          <span className="latency-calibration-footer-note">{t('Keep the room quiet while the chirps play.')}</span>
          <button type="button" className="bdf-btn danger" onClick={() => { cancelMeasurement(); setPhase('prepare') }}>{t('Cancel measurement')}</button>
        </>
      ) : (
        <>
          <button type="button" className="bdf-btn" onClick={retry}>{t('Retry')}</button>
          <span className="latency-calibration-footer-actions">
            <button type="button" className="bdf-btn" onClick={close}>{t('Close')}</button>
            <button type="button" className="bdf-btn primary" disabled={!measurement?.applicable || applied} onClick={apply}>
              {applied ? t('Applied') : t('Apply compensation')}
            </button>
          </span>
        </>
      )}
    >
      {phase === 'prepare' && (
        <div className="latency-calibration-prepare">
          <div className="latency-calibration-devices">
            <div className="latency-device-pill">
              <Mic size={13} aria-hidden="true" />
              <span>{t('Input')}: <strong>{props.inputDeviceLabel || detectedInputLabel || t('System default microphone')}</strong>{props.inputChannel ? ` (CH ${props.inputChannel})` : ''}</span>
              <span
                className="latency-raw-chip"
                title={props.inputChannel
                  ? t('Raw audio from input channel {channel} will be captured without echo cancellation or noise suppression.', { channel: props.inputChannel })
                  : t('Raw microphone audio will be captured without echo cancellation or noise suppression.')}
              >
                {t('Raw audio')}
              </span>
            </div>
            <div className="latency-device-pill">
              <Speaker size={13} aria-hidden="true" />
              <span>{t('Output')}: <strong>{props.outputDeviceLabel || detectedOutputLabel || t('System default speakers')}</strong></span>
            </div>
          </div>
          <div className="latency-calibration-step">
            <Speaker size={16} aria-hidden="true" />
            <div>
              <strong>{t('Use your recording playback path')}</strong>
              <p>{t('Keep speakers unmuted at a moderate volume using the same audio output and microphone you record with.')}</p>
            </div>
          </div>
          <div className="latency-calibration-step">
            <Mic size={16} aria-hidden="true" />
            <div>
              <strong>{t('Place the microphone near the speakers')}</strong>
              <p>{t('Keep the room quiet. BDF Studio plays short test tones and captures them to measure roundtrip recording delay.')}</p>
            </div>
          </div>
          <div className="latency-calibration-step">
            <Activity size={16} aria-hidden="true" />
            <div>
              <strong>{t('Automatic roundtrip delay measurement')}</strong>
              <p>{t('Measures audio interface, driver, and acoustic path delay accurately without changing settings until you confirm.')}</p>
            </div>
          </div>
          {error && <p className="latency-calibration-error" role="alert"><AlertTriangle size={13} aria-hidden="true" />{error}</p>}
        </div>
      )}
      {phase === 'measuring' && (
        <div className="latency-calibration-measuring" aria-live="polite">
          <strong>{t('Playing test tones and recording input…')}</strong>
          <div className="latency-calibration-progress" aria-label={t('Calibration progress')}><span style={{ width: `${progress}%` }} /></div>
          <p>{t('Keep the microphone still and system volume unchanged during measurement.')}</p>
        </div>
      )}
      {phase === 'result' && measurement && (
        <div className="latency-calibration-result" aria-live="polite">
          {measurement.applicable ? <CheckCircle2 size={18} aria-hidden="true" className="latency-result-ok" /> : <AlertTriangle size={18} aria-hidden="true" className="latency-result-warning" />}
          <div className="latency-calibration-result-grid">
            <span>{t('Measured roundtrip')}</span><strong>{showMeasuredValue ? `${measurement.latencyMs.toFixed(1)} ms` : '—'}</strong>
            <span>{t('Applied precision')}</span><strong>{measurement.applicable ? `${Math.round(measurement.latencyMs)} ms` : '—'}</strong>
            <span>{t('Confidence')}</span><strong>{t(qualityLabelKey(measurement.quality))} ({measurement.confidence}/100)</strong>
            <span>{t('Signal clarity')}</span><strong>{measurement.correlationSnrDb.toFixed(1)} dB</strong>
            <span>{t('Peak ratio')}</span><strong>{measurement.peakRatio.toFixed(2)}×</strong>
            <span>{t('Sample rate')}</span><strong>{Math.round(measurement.sampleRate)} Hz</strong>
          </div>
          {!measurement.applicable && <p className="latency-calibration-error" role="alert">{failureText}</p>}
          {measurement.applicable && measurement.quality === 'medium' && <p className="latency-calibration-warning">{t('Confidence is moderate. You may apply this result, or repeat in a quieter room.')}</p>}
          {applied && <p className="latency-calibration-success">{t('Compensation applied to future audio and MIDI recordings.')}</p>}
        </div>
      )}
    </DawModal>
  )
}
