let auditionContext: AudioContext | null = null

interface ActiveAuditionNode {
  osc: OscillatorNode
  gain: GainNode
  timer: ReturnType<typeof setTimeout>
  cleanup: () => void
}

const MAX_ACTIVE_AUDITION_NODES = 12
const activeNodes = new Set<ActiveAuditionNode>()

export function auditionNotePitch(pitch: number) {
  if (!Number.isFinite(pitch)) return
  const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext
  if (!AudioContextClass) return
  if (!auditionContext || auditionContext.state === 'closed') auditionContext = new AudioContextClass() as AudioContext
  if (auditionContext.state === 'suspended') {
    void auditionContext.resume().catch(() => {})
  }
  if (auditionContext.state !== 'running') return

  while (activeNodes.size >= MAX_ACTIVE_AUDITION_NODES) {
    const oldest = activeNodes.values().next().value as ActiveAuditionNode | undefined
    if (!oldest) break
    try { oldest.osc.stop() } catch {}
    oldest.cleanup()
  }

  const now = auditionContext.currentTime
  const osc = auditionContext.createOscillator()
  const gain = auditionContext.createGain()
  osc.type = 'triangle'
  osc.frequency.setValueAtTime(440 * Math.pow(2, (pitch - 69) / 12), now)
  gain.gain.setValueAtTime(0.0001, now)
  gain.gain.exponentialRampToValueAtTime(0.075, now + 0.012)
  gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.22)
  osc.connect(gain).connect(auditionContext.destination)

  let cleaned = false
  const entry: ActiveAuditionNode = {
    osc,
    gain,
    timer: setTimeout(() => entry.cleanup(), 500),
    cleanup: () => {
      if (cleaned) return
      cleaned = true
      clearTimeout(entry.timer)
      activeNodes.delete(entry)
      osc.onended = null
      try { osc.disconnect() } catch {}
      try { gain.disconnect() } catch {}
    },
  }
  activeNodes.add(entry)
  osc.onended = entry.cleanup
  osc.start(now)
  osc.stop(now + 0.24)
}
