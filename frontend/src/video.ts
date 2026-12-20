import type { Project, VideoTrackState } from './types'
import { secondsBetweenTicks, tickDurationSeconds, ticksToSeconds } from './tempo'

export function videoTrack(project: Project): VideoTrackState {
  if (!project.video_track) project.video_track = { visible: false, mute: false, solo: false, volume: 0.8, clip: null }
  return project.video_track
}

export function anySoloActive(project: Project): boolean {
  return project.tracks.some(track => track.solo) || Boolean(project.video_track?.solo)
}

export function videoAudioAudible(project: Project): boolean {
  const state = project.video_track
  if (!state?.clip || !state.clip.has_audio || state.mute || state.clip.audio_detached) return false
  return !anySoloActive(project) || Boolean(state.solo)
}

export function videoClipTiming(project: Project) {
  const clip = project.video_track?.clip
  if (!clip) return null
  const startSeconds = ticksToSeconds(project, clip.start_ticks)
  const durationSeconds = tickDurationSeconds(project, clip.start_ticks, clip.duration_ticks)
  const fadeInSeconds = tickDurationSeconds(project, clip.start_ticks, clip.fade_in_ticks || 0)
  const fadeOutStartTicks = clip.start_ticks + clip.duration_ticks - (clip.fade_out_ticks || 0)
  const fadeOutSeconds = tickDurationSeconds(project, fadeOutStartTicks, clip.fade_out_ticks || 0)
  return { clip, startSeconds, durationSeconds, fadeInSeconds, fadeOutSeconds }
}

export function videoGainAt(project: Project, timelineSeconds: number): number {
  const timing = videoClipTiming(project)
  const state = project.video_track
  if (!timing || !state) return 0
  const local = timelineSeconds - timing.startSeconds
  if (local < 0 || local >= timing.durationSeconds) return 0
  const halfDuration = timing.durationSeconds / 2
  const fadeInSeconds = Math.min(halfDuration, timing.fadeInSeconds)
  const fadeOutSeconds = Math.min(halfDuration, timing.fadeOutSeconds)
  let envelope = 1
  if (fadeInSeconds > 0 && local < fadeInSeconds) envelope *= Math.max(0, local / fadeInSeconds)
  const beforeEnd = timing.durationSeconds - local
  if (fadeOutSeconds > 0 && beforeEnd < fadeOutSeconds) envelope *= Math.max(0, beforeEnd / fadeOutSeconds)
  return envelope * state.volume * Math.pow(10, (timing.clip.gain_db || 0) / 20)
}


export function videoVisualAlphaAt(project: Project, timelineSeconds: number): number {
  const timing = videoClipTiming(project)
  if (!timing) return 0
  const local = timelineSeconds - timing.startSeconds
  const offsetSeconds = timing.clip.offset_ticks
    ? secondsBetweenTicks(project, timing.clip.start_ticks - timing.clip.offset_ticks, timing.clip.start_ticks)
    : 0
  const sourceDuration = timing.clip.duration_seconds || (offsetSeconds + timing.durationSeconds)
  const sourceRemaining = Math.max(0, sourceDuration - offsetSeconds)
  const visibleDuration = Math.min(timing.durationSeconds, sourceRemaining)
  if (local < 0 || local >= visibleDuration) return 0
  let alpha = 1
  const fadeInSeconds = Math.min(visibleDuration / 2, Math.max(0, (timing.clip.fade_in_ms || 0) / 1000))
  const fadeOutSeconds = Math.min(visibleDuration / 2, Math.max(0, (timing.clip.fade_out_ms || 0) / 1000))
  if (fadeInSeconds > 0 && local < fadeInSeconds) alpha *= Math.max(0, local / fadeInSeconds)
  const beforeEnd = visibleDuration - local
  if (fadeOutSeconds > 0 && beforeEnd < fadeOutSeconds) alpha *= Math.max(0, beforeEnd / fadeOutSeconds)
  return Math.max(0, Math.min(1, alpha))
}

export function videoPictureTransform(clip: { scale?: number; offset_x?: number; offset_y?: number }) {
  const finite = (value: number | undefined, fallback: number) => {
    const numeric = Number(value ?? fallback)
    return Number.isFinite(numeric) ? numeric : fallback
  }
  const scale = Math.max(0.25, Math.min(4, finite(clip.scale, 1)))
  const x = Math.max(-1, Math.min(1, finite(clip.offset_x, 0)))
  const y = Math.max(-1, Math.min(1, finite(clip.offset_y, 0)))
  return { scale, x, y }
}
