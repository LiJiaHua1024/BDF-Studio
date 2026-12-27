import { useEffect, useRef, useState } from 'react'
import { Pause, Play, Volume2, VolumeX } from 'lucide-react'
import { useI18n } from '../../i18n'

export interface DawAudioPlayerProps {
  src?: string
  ariaLabel?: string
  className?: string
  preload?: 'none' | 'metadata' | 'auto'
  fallbackDurationSeconds?: number
  compact?: boolean
}

const activeAudioElements = new Set<HTMLAudioElement>()

function formatTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00'
  if (seconds > 0 && seconds < 60) {
    const rounded = Math.round(seconds * 10) / 10
    if (rounded >= 60) return '1:00'
    const whole = Math.floor(rounded)
    const tenths = Math.round((rounded - whole) * 10)
    return `0:${whole.toString().padStart(2, '0')}.${tenths}`
  }
  const total = Math.round(seconds)
  const mins = Math.floor(total / 60)
  const secs = total % 60
  return `${mins}:${secs.toString().padStart(2, '0')}`
}

/**
 * Custom dark DAW mini audio player replacing native `<audio controls>`.
 * Enforces single-instance audition playback across the workstation.
 */
export function DawAudioPlayer(props: DawAudioPlayerProps) {
  const { t } = useI18n()
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const trackRef = useRef<HTMLDivElement | null>(null)
  const [playing, setPlaying] = useState(false)
  const [muted, setMuted] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [mediaDuration, setMediaDuration] = useState(0)
  const seekingPointerIdRef = useRef<number | null>(null)
  const [seeking, setSeeking] = useState(false)

  useEffect(() => {
    const el = audioRef.current
    if (!el) return
    activeAudioElements.add(el)
    const onPlay = () => {
      for (const other of activeAudioElements) {
        if (other !== el && !other.paused) {
          other.pause()
        }
      }
      setPlaying(true)
    }
    const onPause = () => setPlaying(false)
    const onEnded = () => {
      setPlaying(false)
      setCurrentTime(0)
    }
    const syncDuration = () => {
      if (Number.isFinite(el.duration) && el.duration > 0) {
        setMediaDuration(el.duration)
      }
    }
    const onLoadedMetadata = syncDuration
    const onDurationChange = syncDuration
    const onTimeUpdate = () => {
      if (seekingPointerIdRef.current === null) setCurrentTime(el.currentTime || 0)
    }
    if (el.readyState >= 1) syncDuration()
    el.addEventListener('play', onPlay)
    el.addEventListener('pause', onPause)
    el.addEventListener('ended', onEnded)
    el.addEventListener('loadedmetadata', onLoadedMetadata)
    el.addEventListener('durationchange', onDurationChange)
    el.addEventListener('timeupdate', onTimeUpdate)
    return () => {
      el.pause()
      activeAudioElements.delete(el)
      el.removeEventListener('play', onPlay)
      el.removeEventListener('pause', onPause)
      el.removeEventListener('ended', onEnded)
      el.removeEventListener('loadedmetadata', onLoadedMetadata)
      el.removeEventListener('durationchange', onDurationChange)
      el.removeEventListener('timeupdate', onTimeUpdate)
    }
  }, [])

  useEffect(() => {
    setPlaying(false)
    setMuted(false)
    if (audioRef.current) audioRef.current.muted = false
    setCurrentTime(0)
    setMediaDuration(0)
    seekingPointerIdRef.current = null
    setSeeking(false)
  }, [props.src])

  useEffect(() => {
    const onWindowBlur = () => {
      if (seekingPointerIdRef.current !== null) {
        seekingPointerIdRef.current = null
        setSeeking(false)
      }
    }
    window.addEventListener('blur', onWindowBlur)
    return () => window.removeEventListener('blur', onWindowBlur)
  }, [])

  const fallbackDuration = Number.isFinite(props.fallbackDurationSeconds) && (props.fallbackDurationSeconds || 0) > 0
    ? Number(props.fallbackDurationSeconds)
    : 0
  const duration = mediaDuration > 0 ? mediaDuration : fallbackDuration
  const effectiveDuration = duration
  const disabled = !props.src
  const pct = duration > 0 ? Math.max(0, Math.min(100, (currentTime / duration) * 100)) : 0

  function togglePlay() {
    const el = audioRef.current
    if (!el || !props.src) return
    if (el.paused) {
      void el.play().catch(() => setPlaying(false))
    } else {
      el.pause()
    }
  }

  function toggleMute() {
    const el = audioRef.current
    if (!el) return
    const next = !muted
    el.muted = next
    setMuted(next)
  }

  function seekToClientX(clientX: number) {
    const el = audioRef.current
    const track = trackRef.current
    if (!el || !track || !effectiveDuration) return
    const rect = track.getBoundingClientRect()
    if (rect.width <= 0) return
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
    const nextTime = ratio * effectiveDuration
    try { el.currentTime = nextTime } catch {}
    setCurrentTime(nextTime)
  }

  function onTrackPointerDown(event: React.PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || disabled || !duration || seekingPointerIdRef.current !== null) return
    event.currentTarget.setPointerCapture(event.pointerId)
    seekingPointerIdRef.current = event.pointerId
    setSeeking(true)
    seekToClientX(event.clientX)
  }

  function onTrackPointerMove(event: React.PointerEvent<HTMLDivElement>) {
    if (seekingPointerIdRef.current !== event.pointerId) return
    seekToClientX(event.clientX)
  }

  function onTrackPointerUp(event: React.PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || seekingPointerIdRef.current !== event.pointerId) return
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    seekingPointerIdRef.current = null
    setSeeking(false)
  }

  function onTrackPointerCancel(event: React.PointerEvent<HTMLDivElement>) {
    if (seekingPointerIdRef.current !== event.pointerId) return
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    seekingPointerIdRef.current = null
    setSeeking(false)
  }

  function onTrackKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    const el = audioRef.current
    if (!el || !effectiveDuration) return
    if (event.key === 'ArrowRight') {
      event.preventDefault()
      const next = Math.min(effectiveDuration, (Number.isFinite(el.currentTime) ? el.currentTime : currentTime) + 2)
      try { el.currentTime = next } catch {}
      setCurrentTime(next)
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault()
      const next = Math.max(0, (Number.isFinite(el.currentTime) ? el.currentTime : currentTime) - 2)
      try { el.currentTime = next } catch {}
      setCurrentTime(next)
    } else if (event.key === 'Home') {
      event.preventDefault()
      try { el.currentTime = 0 } catch {}
      setCurrentTime(0)
    } else if (event.key === 'End') {
      event.preventDefault()
      try { el.currentTime = effectiveDuration } catch {}
      setCurrentTime(effectiveDuration)
    }
  }

  const classes = [
    'bdf-audio-player',
    props.compact ? 'compact' : '',
    playing ? 'playing' : '',
    disabled ? 'disabled' : '',
    props.className || '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <div className={classes} role="group" aria-label={props.ariaLabel || t('Audio preview')}>
      <audio ref={audioRef} src={props.src} preload={props.preload ?? 'metadata'} controls={false} className="bdf-audio-hidden" />
      <button
        type="button"
        className="bdf-audio-btn bdf-audio-play"
        disabled={disabled}
        aria-label={playing ? t('Pause') : t('Play')}
        onClick={togglePlay}
      >
        {playing ? <Pause size={11} aria-hidden="true" /> : <Play size={11} aria-hidden="true" />}
      </button>
      <span className="bdf-audio-time">
        {formatTime(currentTime)} / {formatTime(effectiveDuration)}
      </span>
      <div
        ref={trackRef}
        className="bdf-audio-track"
        role="slider"
        tabIndex={disabled ? -1 : 0}
        aria-label={t('Seek audio')}
        aria-valuemin={0}
        aria-valuemax={Math.round(effectiveDuration)}
        aria-valuenow={Math.round(currentTime)}
        onPointerDown={onTrackPointerDown}
        onPointerMove={onTrackPointerMove}
        onPointerUp={onTrackPointerUp}
        onPointerCancel={onTrackPointerCancel}
        onLostPointerCapture={onTrackPointerCancel}
        onKeyDown={onTrackKeyDown}
      >
        <div className="bdf-audio-track-bg" aria-hidden="true">
          <div className="bdf-audio-track-fill" style={{ width: `${pct}%` }} />
          <div className="bdf-audio-track-thumb" style={{ left: `${pct}%` }} />
        </div>
      </div>
      <button
        type="button"
        className={`bdf-audio-btn bdf-audio-mute ${muted ? 'muted' : ''}`}
        disabled={disabled}
        aria-label={muted ? t('Unmute') : t('Mute')}
        onClick={toggleMute}
      >
        {muted ? <VolumeX size={11} aria-hidden="true" /> : <Volume2 size={11} aria-hidden="true" />}
      </button>
    </div>
  )
}
