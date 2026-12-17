import type { Note, Track, VoiceProfile } from './types'

export function activeVocalGuideNotes(track: Track): Note[] {
  if (track.type !== 'vocal') return []
  const disabled = new Set((track.vocal_clips || []).filter(clip => clip.disabled).map(clip => clip.id))
  return [...(track.notes || [])]
    .filter(note => !note.clip_id || !disabled.has(note.clip_id))
    .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
}

const REST_LYRIC_TOKENS = new Set(['', '-', '_', 'sp', 'ap', 'sil', 'pau', 'br'])

export function noteHasSingableContent(note: Pick<Note, 'lyric' | 'phonemes'>): boolean {
  const lyric = String(note.lyric || '').trim().toLowerCase()
  if (!REST_LYRIC_TOKENS.has(lyric)) return true
  return (note.phonemes || []).some(p => {
    const sym = String(p?.symbol || '').trim().toLowerCase()
    return sym !== '' && !REST_LYRIC_TOKENS.has(sym)
  })
}

export function trackHasSingableNotes(track: Track): boolean {
  return activeVocalGuideNotes(track).some(noteHasSingableContent)
}

export function vocalTrackUsesGuidePreview(track: Track, playbackSourceCount: number): boolean {
  if (track.type !== 'vocal' || playbackSourceCount > 0) return false
  return activeVocalGuideNotes(track).length > 0
}

export function preferredDefaultVoiceForTrack(
  track: Pick<Track, 'language'>,
  voices: VoiceProfile[],
): VoiceProfile | null {
  if (!voices.length) return null
  const wantId = (track.language || '').toLowerCase() === 'en' ? 'premade-soulx-demo-en' : 'premade-soulx-demo-zh'
  const byId = voices.find(voice => voice.id === wantId)
  if (byId) return byId
  const premade = voices.find(voice => voice.origin === 'premade-open-demo')
  return premade || voices[0] || null
}

export type RenderFailureKind =
  | 'missing_vocal_engine'
  | 'missing_music_engine'
  | 'missing_ffmpeg'
  | 'empty_vocal_notes'
  | 'blank_vocal_lyrics'
  | 'generic'

export interface ClassifiedRenderFailure {
  kind: RenderFailureKind
  messageKey: string
  actionKind: 'install_vocal' | 'install_full' | 'open_setup' | 'open_jobs'
}

export interface ClassifyRenderFailureOptions {
  vocalEngineReady?: boolean
  musicEngineReady?: boolean
}

const RUNTIME_CRASH_PATTERN =
  /(oserror|errno\s*\d+|invalid argument|traceback|runtimeerror|valueerror|typeerror|keyerror|attributeerror|importerror|modulenotfounderror|out of memory|cuda error|cublas|cudnn|permissionerror|brokenpipeerror|timed out|timeout)/

const MISSING_INSTALL_PATTERN =
  /(missing|not installed|not found|does not exist|no such file|bootstrap_models|install in setup|please install|winerror 2|cannot find the file|系统找不到)/

export function classifyRenderFailure(
  rawError: string | null | undefined,
  options?: ClassifyRenderFailureOptions,
): ClassifiedRenderFailure {
  const lower = String(rawError || '').toLowerCase()
  const isRuntimeCrash = RUNTIME_CRASH_PATTERN.test(lower)
  const hasMissingCue = MISSING_INSTALL_PATTERN.test(lower)
  const explicitMissingVocal =
    lower.includes('bootstrap_models')
    || lower.includes('no diffsinger voicebank')
    || lower.includes('soulx-singer source is missing')
    || ((lower.includes('soulx') || lower.includes('model.pt') || lower.includes('diffsinger')) && hasMissingCue)

  if (
    explicitMissingVocal
    && !isRuntimeCrash
    && (options?.vocalEngineReady !== true || lower.includes('no diffsinger voicebank') || lower.includes('soulx-singer source is missing'))
  ) {
    return {
      kind: 'missing_vocal_engine',
      messageKey: 'AI vocal engine not installed — click "Install AI Vocal" to install without leaving the app.',
      actionKind: 'install_vocal',
    }
  }
  const explicitMissingMusic =
    (lower.includes('ace-step') || lower.includes('acestep') || lower.includes('checkpoints'))
    && (hasMissingCue || lower.includes('checkpoint missing'))
  if (explicitMissingMusic && !isRuntimeCrash && options?.musicEngineReady !== true) {
    return {
      kind: 'missing_music_engine',
      messageKey: 'ACE-Step BGM/music engine is not installed — install the Full AI Suite in Setup.',
      actionKind: 'install_full',
    }
  }
  if ((lower.includes('ffmpeg') || lower.includes('ffprobe')) && hasMissingCue) {
    return {
      kind: 'missing_ffmpeg',
      messageKey: 'FFmpeg is missing — audio/vocal rendering needs FFmpeg installed.',
      actionKind: 'open_setup',
    }
  }
  if (lower.includes('lyrics or phonemes')) {
    return {
      kind: 'blank_vocal_lyrics',
      messageKey: 'Vocal track notes have no lyrics yet — add lyrics or phonemes before AI rendering.',
      actionKind: 'open_jobs',
    }
  }
  if (lower.includes('at least one note')) {
    return {
      kind: 'empty_vocal_notes',
      messageKey: 'Vocal track has no notes in any active clip — draw notes in the piano roll first.',
      actionKind: 'open_jobs',
    }
  }
  return {
    kind: 'generic',
    messageKey: 'Render job failed: {error}',
    actionKind: 'open_jobs',
  }
}
