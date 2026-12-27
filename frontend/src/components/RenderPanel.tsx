import { memo, type MouseEvent, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, ArrowDown, ArrowUp, Check, ChevronDown, ChevronRight, Copy, ExternalLink, FolderOpen, MoreHorizontal, Pin, Plus, RefreshCw, Sliders, X } from 'lucide-react'
import { copyTextToClipboard } from '../clipboard'
import SoundPool from './SoundPool'
import SpeechStoryboard, { type SpeechVoiceOption } from './SpeechStoryboard'
import { VideoComposerSection } from './VideoMonitor'
import type { SpeechStoryboardRowPayload } from '../api'
import { api, importAudioClip, renderFileUrl, uploadFile, uploadVoice, voiceAudioUrl } from '../api'
import { subscribeServerEvents } from '../eventStream'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import { barForTick, bpmAt, secondsToTicks, tickDurationSeconds, ticksToSeconds } from '../tempo'
import type { ArrangementScoreSelection, BootstrapInstallState, DesktopExportResult, DesktopLocalFile, DiffSingerVoicebank, DiffSingerVocoder, MediaFile, Note, Project, RenderJob, RuntimeDiagnostics, SmartMediaCollection, SmartMediaRule, Track, UnisonPreset, InstrumentUnisonPreset, VoiceProfile } from '../types'
import { hasFreshIndependentVocalGenerationMix, hasFreshIndependentVocalRender, vocalRenderIsStale } from '../renderFingerprint'
import { analyzeTrackPitchFit, midiToNoteLabel, pitchComfortBand, resolveEffectiveControlMode } from '../vocalAssist'
import { classifyRenderFailure, preferredDefaultVoiceForTrack } from '../vocalGuidePreview'
import { DawAudioPlayer, DawCheckbox, DawColorSwatch, DawDisclosure, DawFileTrigger, DawModal, DawSelect, DawSlider, DraftNumberInput, dawConfirm, dawPrompt } from './daw'
import type { StudioDrawerTab } from './StudioDock'
import SystemDiagnosticsPanel from './SystemDiagnosticsPanel'
import HandoffPanel from './HandoffPanel'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { desktopSessionToken, isDesktopWebView, openDesktopFileDialog, revealDesktopPath, saveDesktopFileDialog } from '../desktopBridge'
import { isImeComposing } from '../shortcuts'

interface Props {
  project: Project
  track?: Track
  playheadTicks: number
  jobs: RenderJob[]
  soundPoolSyncVersion?: number
  speechStoryboardSyncVersion?: number
  repaintRange: { start: number; end: number }
  onRepaintRange(range: { start: number; end: number }): void
  onPatchTrack(trackId: string, patch: Partial<Track>): void
  updateProject(mutator: (project: Project) => void, transient?: boolean): void
  beginTransaction?(): void
  endTransaction?(): void
  onJobCreated(job: RenderJob): void
  arrangementScoreSelection?: ArrangementScoreSelection | null
  sourceAudio: string
  sourceClipId?: string
  onSourceAudioChange(path: string, clipId?: string): void
  activeTab?: StudioDrawerTab
  onTabChange?(tab: StudioDrawerTab): void
  onClose?(): void
  autoRender?: boolean
  onAutoRenderChange?(enabled: boolean): void
  diagnostics?: RuntimeDiagnostics | null
  vocalEngineReady?: boolean
  installState?: BootstrapInstallState | null
  onStartInstall?(options: { profile: 'vocal' | 'full'; useChinaMirror: boolean }): Promise<void> | void
  onCancelInstall?(): Promise<void> | void
  onDiagnosticsUpdated?(diagnostics: RuntimeDiagnostics): void
  onTriggerVocalRender?(trackId: string): Promise<RenderJob | null>
  onFlushSave?: () => Promise<boolean>
  drawerPinned?: boolean
  onToggleDrawerPinned?(): void
  onPopOutTab?(kind: 'setup' | 'jobs'): void
  uiZoom?: number
  onUiZoomChange?(zoom: number): void
  showFlashEntry?: boolean
  loopRange?: { start: number; end: number } | null
}

function isAudioTargetTrack(track?: Track): boolean {
  return track?.type === 'audio' || track?.type === 'accompaniment'
}

function sourceClipForPath(project: Project, path: string, playheadTicks: number) {
  if (!path) return null
  const matches = project.tracks.flatMap(track => track.clips).filter(clip => clip.path === path)
  if (!matches.length) return null
  return matches.find(clip => clip.duration_ticks && playheadTicks >= clip.start_ticks && playheadTicks < clip.start_ticks + clip.duration_ticks) || matches[0]
}

function overlappingRepaintClip(project: Project, startS: number, endS: number, preferredPath: string) {
  let best: { clip: import('../types').AudioClip; overlap: number; pathMatch: boolean } | null = null
  for (const track of project.tracks) {
    if (track.type !== 'accompaniment') continue
    for (const clip of track.clips) {
      if (!clip.duration_ticks) continue
      const clipStart = ticksToSeconds(project, clip.start_ticks)
      const clipEnd = clipStart + tickDurationSeconds(project, clip.start_ticks, clip.duration_ticks)
      const overlap = Math.min(endS, clipEnd) - Math.max(startS, clipStart)
      if (overlap <= 0) continue
      const pathMatch = Boolean(preferredPath) && clip.path === preferredPath
      if (!best || (pathMatch && !best.pathMatch) || (pathMatch === best.pathMatch && overlap > best.overlap)) {
        best = { clip, overlap, pathMatch }
      }
    }
  }
  return best?.clip || null
}

function normalizeSpeakerMix(speakers: string[], raw: Record<string, number>): Record<string, number> {
  const positive: [string, number][] = []
  let total = 0
  for (const speaker of speakers) {
    const val = Number(raw[speaker] ?? 0)
    if (Number.isFinite(val) && val > 0) {
      positive.push([speaker, val])
      total += val
    }
  }
  if (!positive.length || total <= 1e-9) {
    return speakers.length ? { [speakers[0]]: 1 } : {}
  }
  const normalized: Record<string, number> = {}
  for (const [speaker, val] of positive) {
    const rounded = Number((val / total).toFixed(4))
    if (rounded > 0) normalized[speaker] = rounded
  }
  return Object.keys(normalized).length ? normalized : { [speakers[0]]: 1 }
}

const ACESTEP_TRACK_NAMES = ['woodwinds', 'brass', 'fx', 'synth', 'strings', 'percussion', 'keyboard', 'guitar', 'bass', 'drums', 'backing_vocals', 'vocals']
const DEFAULT_BGM_TRACKS = ['drums', 'bass', 'keyboard', 'guitar']
const ACESTEP_LAYER_TRACKS = ACESTEP_TRACK_NAMES
const SOUND_PROMPT_EXAMPLES = [
  'Heavy rain falling on a cobblestone street',
  'A distant thunderstorm rolling over empty hills',
  'Metallic impact with a short industrial echo',
  'Cold wind moving through pine trees',
  'Granular texture rising into a bright shimmer',
  'Soft room ambience with occasional cloth movement',
]

const PIPER_SPEECH_VOICES = [
  { id: 'zh_CN-huayan-medium', label: 'Huayan (Mandarin)' },
  { id: 'zh_CN-xiao_ya-medium', label: 'Xiao Ya (Mandarin)' },
  { id: 'zh_CN-chaowen-medium', label: 'Chaowen (Mandarin)' },
  { id: 'en_US-lessac-medium', label: 'Lessac (US English)' },
  { id: 'en_US-ryan-medium', label: 'Ryan (US English)' },
  { id: 'en_US-amy-medium', label: 'Amy (US English)' },
]

const KARAOKE_FONT_PRESETS = [
  'Noto Sans CJK SC',
  'Microsoft YaHei',
  'PingFang SC',
  'Source Han Sans SC',
  'SimHei',
  'Inter',
]

function formatConsistentAudioDuration(seconds: number): string {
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

function localizedBuiltInVoiceName(voice: VoiceProfile | null | undefined, locale: string): string {
  if (!voice) return ''
  if (locale === 'zh-CN' && voice.origin === 'premade-open-demo') {
    const raw = voice.name || ''
    if (/female.*clear/i.test(raw)) return '内置清亮女声'
    if (/female.*warm/i.test(raw)) return '内置温暖女声'
    if (/male.*clear/i.test(raw)) return '内置清亮男声'
    if (/male.*warm/i.test(raw)) return '内置温暖男声'
    return raw.replace(/\s*·\s*/g, ' ')
  }
  return (voice.name || '').replace(/\s*·\s*/g, ' ')
}

const KARAOKE_SCENE_TEMPLATES = [
  {
    id: 'stage-lights',
    label: 'Stage lights',
    settings: { scene_template: 'stage-lights', aspect_ratio: '16:9', primary_color: '#080c18', accent_color: '#67d8ff', background_theme: 'midnight', background_effect: 'stage', background_motion: true, sung_color: '#ffd166', unsung_color: '#eaf4ff', font_size: 72, lane_spacing: 82, lyric_position: 'bottom', lyric_bold: true, outline_width: 5, shadow_depth: 2, letter_spacing: 1, visualizer: 'waveform', visualizer_color: '#67d8ff', visualizer_height: 170, visualizer_opacity: 0.38, visualizer_position: 'center', show_title: true, show_brand: true },
  },
  {
    id: 'aurora-pop',
    label: 'Aurora pop',
    settings: { scene_template: 'aurora-pop', aspect_ratio: '16:9', primary_color: '#06130d', accent_color: '#7aa8ff', background_theme: 'forest', background_effect: 'aurora', background_motion: true, sung_color: '#8cffd6', unsung_color: '#edf7ff', font_size: 64, lane_spacing: 78, lyric_position: 'bottom', lyric_bold: true, outline_width: 4, shadow_depth: 2, letter_spacing: 2, visualizer: 'spectrum', visualizer_color: '#7aa8ff', visualizer_height: 150, visualizer_opacity: 0.44, visualizer_position: 'top', show_title: true, show_brand: true },
  },
  {
    id: 'broadcast-clean',
    label: 'Broadcast clean',
    settings: { scene_template: 'broadcast-clean', aspect_ratio: '16:9', primary_color: '#080808', accent_color: '#ffffff', background_theme: 'monochrome', background_effect: 'broadcast', background_motion: true, sung_color: '#ffffff', unsung_color: '#d5d9e0', font_size: 58, lane_spacing: 64, lyric_position: 'bottom', lyric_bold: false, outline_width: 3, shadow_depth: 1, letter_spacing: 0, visualizer: 'off', visualizer_color: '#58a6ff', visualizer_height: 140, visualizer_opacity: 0.55, visualizer_position: 'bottom', show_title: true, show_brand: true },
  },
  {
    id: 'minimal-focus',
    label: 'Minimal focus',
    settings: { scene_template: 'minimal-focus', aspect_ratio: '16:9', primary_color: '#080c18', accent_color: '#58a6ff', background_theme: 'midnight', background_effect: 'clean', background_motion: false, sung_color: '#ffffff', unsung_color: '#aeb8c8', font_size: 64, lane_spacing: 76, lyric_position: 'center', lyric_bold: true, outline_width: 0, shadow_depth: 0, letter_spacing: 1, visualizer: 'off', visualizer_color: '#58a6ff', visualizer_height: 140, visualizer_opacity: 0.55, visualizer_position: 'bottom', show_title: false, show_brand: false },
  },
  {
    id: 'minimal-lyric-card',
    label: 'Minimal Lyric Card',
    settings: { scene_template: 'minimal-lyric-card', aspect_ratio: '16:9', primary_color: '#111722', accent_color: '#7dd3fc', background_theme: 'midnight', background_effect: 'minimal_card', background_motion: true, sung_color: '#ffffff', unsung_color: '#b9c4d4', font_size: 70, lane_spacing: 78, lyric_position: 'center', lyric_bold: true, outline_width: 0, shadow_depth: 1, letter_spacing: 1, visualizer: 'off', visualizer_color: '#7dd3fc', visualizer_height: 140, visualizer_opacity: 0.55, visualizer_position: 'bottom', show_title: true, show_brand: false },
  },
  {
    id: 'vertical-karaoke',
    label: 'Vertical Karaoke 9:16',
    settings: { scene_template: 'vertical-karaoke', aspect_ratio: '9:16', primary_color: '#090d18', accent_color: '#54e6c7', background_theme: 'midnight', background_effect: 'vertical_card', background_motion: true, sung_color: '#54ffd9', unsung_color: '#edf4ff', font_size: 76, lane_spacing: 90, lyric_position: 'bottom', lyric_bold: true, outline_width: 4, shadow_depth: 2, letter_spacing: 1, visualizer: 'waveform', visualizer_color: '#54e6c7', visualizer_height: 150, visualizer_opacity: 0.34, visualizer_position: 'top', show_title: true, show_brand: true },
  },
  {
    id: 'vinyl-spectrum',
    label: 'Vinyl Spectrum',
    settings: { scene_template: 'vinyl-spectrum', aspect_ratio: '16:9', primary_color: '#17111f', accent_color: '#e0aa54', background_theme: 'ember', background_effect: 'vinyl', background_motion: true, sung_color: '#ffd98a', unsung_color: '#f0e8dc', font_size: 68, lane_spacing: 78, lyric_position: 'bottom', lyric_bold: true, outline_width: 4, shadow_depth: 2, letter_spacing: 1, visualizer: 'off', visualizer_color: '#e0aa54', visualizer_height: 150, visualizer_opacity: 0.55, visualizer_position: 'bottom', show_title: true, show_brand: true },
  },
  {
    id: 'live-stage-pulse',
    label: 'Live Stage Pulse',
    settings: { scene_template: 'live-stage-pulse', aspect_ratio: '16:9', primary_color: '#101426', accent_color: '#ff5f9e', background_theme: 'midnight', background_effect: 'stage_pulse', background_motion: true, sung_color: '#ffffff', unsung_color: '#cbd5ea', font_size: 76, lane_spacing: 82, lyric_position: 'bottom', lyric_bold: true, outline_width: 5, shadow_depth: 2, letter_spacing: 1, visualizer: 'off', visualizer_color: '#ff5f9e', visualizer_height: 170, visualizer_opacity: 0.5, visualizer_position: 'center', show_title: true, show_brand: true },
  },
]

function RenderPanel(props: Props) {
  const { locale, t } = useI18n()
  const sourceAudio = props.sourceAudio
  const [caption, setCaption] = useState('lush modern pop accompaniment, tight drums, warm bass, cinematic polish')
  const [repaintLyrics, setRepaintLyrics] = useState('')
  const [repaintConsistency, setRepaintConsistency] = useState(0.5)
  const [soundPrompt, setSoundPrompt] = useState('')
  const [soundExampleOffset, setSoundExampleOffset] = useState(0)
  const [soundReferenceAudio, setSoundReferenceAudio] = useState('')
  const [soundReferenceName, setSoundReferenceName] = useState('')
  const [soundPitch, setSoundPitch] = useState('0')
  const [soundLoudness, setSoundLoudness] = useState('1')
  const [soundLoopReady, setSoundLoopReady] = useState(false)
  const [soundLoopCrossfade, setSoundLoopCrossfade] = useState('250')
  const [soundDurationPreset, setSoundDurationPreset] = useState(0)
  const [soundPoolRefresh, setSoundPoolRefresh] = useState(0)
  const seenCompletedSoundJobs = useRef<Set<string>>(new Set())
  const speechRowsRef = useRef<SpeechStoryboardRowPayload[]>([])
  const [speechRowCount, setSpeechRowCount] = useState(0)
  const [speechHasBlankRow, setSpeechHasBlankRow] = useState(false)
  const [speechVoice, setSpeechVoice] = useState(() => (locale === 'zh-CN' ? 'zh_CN-huayan-medium' : 'en_US-lessac-medium'))
  const [speechPitch, setSpeechPitch] = useState('0')
  const [speechLoudness, setSpeechLoudness] = useState('1')
  const [speechModalOpen, setSpeechModalOpen] = useState(false)
  const [aiAccordion, setAiAccordion] = useState<'bgm' | 'stems' | 'cover' | 'text2music' | 'sound' | 'speech' | 'video'>('bgm')
  const [sampleFormOpen, setSampleFormOpen] = useState(false)
  const [moreMediaFiltersOpen, setMoreMediaFiltersOpen] = useState(false)
  const [mediaMenuFile, setMediaMenuFile] = useState('')
  const [jobStatusFilter, setJobStatusFilter] = useState<'all' | 'active' | 'failed'>('all')
  const [dismissedJobIds, setDismissedJobIds] = useState<string[]>([])
  const [karaokeModalOpen, setKaraokeModalOpen] = useState(false)
  const [customKaraokeFontMode, setCustomKaraokeFontMode] = useState(false)
  const [coverPreviewTimedOut, setCoverPreviewTimedOut] = useState(false)
  const [coverPreviewRetryNonce, setCoverPreviewRetryNonce] = useState(0)
  const [exportProgressPhase, setExportProgressPhase] = useState<'idle' | 'preparing' | 'rendering' | 'writing'>('idle')
  const [samples, setSamples] = useState<any[]>([])
  const [sampleSearch, setSampleSearch] = useState('')
  const [sampleSource, setSampleSource] = useState('')
  const [sampleName, setSampleName] = useState('')
  const [sampleDescription, setSampleDescription] = useState('')
  const [sampleTags, setSampleTags] = useState('')
  const [sampleTargetTrackId, setSampleTargetTrackId] = useState('')
  const [sampleMessage, setSampleMessage] = useState('')
  const [auditionSampleId, setAuditionSampleId] = useState('')
  const sampleAuditionAudio = useRef<HTMLAudioElement | null>(null)
  const repaintStart = props.repaintRange.start
  const repaintEnd = props.repaintRange.end
  const [busy, setBusy] = useState<string | null>(null)
  const [polishNotice, setPolishNotice] = useState('')
  const [error, setError] = useState('')
  const [voices, setVoices] = useState<VoiceProfile[]>([])
  const [dsVoicebanks, setDsVoicebanks] = useState<DiffSingerVoicebank[]>([])
  const [dsVocoders, setDsVocoders] = useState<DiffSingerVocoder[]>([])
  const [dsCatalog, setDsCatalog] = useState<import('../types').OpenCatalogItem[]>([])
  const [dsRuntimeStatus, setDsRuntimeStatus] = useState<{ active_provider?: string; gpu_accelerated?: boolean; available_providers?: string[] } | null>(null)
  const [dsCatalogMirror, setDsCatalogMirror] = useState(() => locale === 'zh-CN')
  const [dsNotice, setDsNotice] = useState('')
  const [dsBusy, setDsBusy] = useState<'import' | 'predict' | 'bake' | null>(null)
  const [dsCatalogBusyIds, setDsCatalogBusyIds] = useState<string[]>([])
  const [unisonPresets, setUnisonPresets] = useState<UnisonPreset[]>([])
  const [instrumentUnisonPresets, setInstrumentUnisonPresets] = useState<InstrumentUnisonPreset[]>([])
  const [presetName, setPresetName] = useState('')
  const [presetTags, setPresetTags] = useState('')
  const [presetLanguage, setPresetLanguage] = useState('')
  const [presetMessage, setPresetMessage] = useState('')
  const [presetError, setPresetError] = useState('')
  const [instrumentCatalog, setInstrumentCatalog] = useState<any | null>(null)
  const [mediaFiles, setMediaFiles] = useState<MediaFile[]>([])
  const [smartMediaCollections, setSmartMediaCollections] = useState<SmartMediaCollection[]>([])
  const [smartEditor, setSmartEditor] = useState<{ id?: string; name: string; match: 'all' | 'any'; rules: SmartMediaRule[] } | null>(null)
  const [mediaSearch, setMediaSearch] = useState('')
  const [mediaFolderFilter, setMediaFolderFilter] = useState('')
  const [mediaCollection, setMediaCollection] = useState('all')
  const [batchLyrics, setBatchLyrics] = useState('')
  const [trimStart, setTrimStart] = useState(0)
  const [trimEnd, setTrimEnd] = useState(0)
  const [lyricsError, setLyricsError] = useState('')
  const [lyricsNotice, setLyricsNotice] = useState('')
  const [lyricScrollTop, setLyricScrollTop] = useState(0)
  const [clockNow, setClockNow] = useState(() => Date.now())
  const [fallbackAutoRender, setFallbackAutoRender] = useState(() => safeStorageGet('bdf_studio.autoRender') === '1')
  const autoRender = props.autoRender !== undefined ? props.autoRender : fallbackAutoRender
  const setAutoRender = (enabled: boolean) => {
    if (props.onAutoRenderChange) props.onAutoRenderChange(enabled)
    else {
      safeStorageSet('bdf_studio.autoRender', enabled ? '1' : '0')
      setFallbackAutoRender(enabled)
    }
  }
  const [exportRangeMode, setExportRangeMode] = useState<'full' | 'loop' | 'arrangement'>('full')
  const [ufdataIncludeLyrics, setUfdataIncludeLyrics] = useState(true)
  const [ufdataIncludePhonemes, setUfdataIncludePhonemes] = useState(true)
  const [ufdataMergeTracks, setUfdataMergeTracks] = useState(false)
  const [videoRangeMode, setVideoRangeMode] = useState<'whole' | 'loop' | 'video'>('video')
  const [videoFileType, setVideoFileType] = useState<'mp4' | 'mov' | 'webm'>('mp4')
  const [videoCodec, setVideoCodec] = useState('h264')
  const [videoAudioCodec, setVideoAudioCodec] = useState('aac')
  const [videoResolution, setVideoResolution] = useState('source')
  const [videoFrameRate, setVideoFrameRate] = useState('source')
  const [videoBitrate, setVideoBitrate] = useState('8M')
  const [videoAudioBitrate, setVideoAudioBitrate] = useState('320k')
  const [useSourceCodecs, setUseSourceCodecs] = useState(false)
  const [coverPreviewUrl, setCoverPreviewUrl] = useState('')
  const [coverPreviewBusy, setCoverPreviewBusy] = useState(false)
  const [coverPreviewError, setCoverPreviewError] = useState('')
  const coverPreviewRequestRef = useRef(0)
  const [desktopExportBusy, setDesktopExportBusy] = useState('')
  const [desktopExportResult, setDesktopExportResult] = useState<DesktopExportResult | null>(null)
  const activeProjectIdRef = useRef(props.project.id)
  activeProjectIdRef.current = props.project.id
  const activeProjectRef = useRef(props.project)
  activeProjectRef.current = props.project
  const activeTrackIdRef = useRef(props.track?.id)
  activeTrackIdRef.current = props.track?.id
  const desktopExportSeqRef = useRef(0)
  const actionSeqRef = useRef(0)
  const dsSeqRef = useRef(0)
  const dsCatalogRefreshSeqRef = useRef(0)
  const libraryRefreshSeqRef = useRef(0)
  const projectEpochRef = useRef(0)
  const txSeqRef = useRef(0)
  const soundRefUploadSeqRef = useRef(0)
  const sourceUploadSeqRef = useRef(0)
  const referenceUploadSeqRef = useRef(0)
  useEffect(() => {
    desktopExportSeqRef.current += 1
    actionSeqRef.current += 1
    dsSeqRef.current += 1
    projectEpochRef.current += 1
    txSeqRef.current += 1
    soundRefUploadSeqRef.current += 1
    sourceUploadSeqRef.current += 1
    referenceUploadSeqRef.current += 1
    setSoundReferenceAudio('')
    setSoundReferenceName('')
    setCoverPreviewUrl('')
    setCoverPreviewError('')
    setBusy(null)
    setDsBusy(null)
    setPolishNotice('')
    setDsNotice('')
    setDesktopExportBusy('')
    setDesktopExportResult(null)
  }, [props.project.id])
  useEffect(() => {
    setPresetError('')
    setPresetMessage('')
  }, [props.project.id])
  const [svcTransposeMode, setSvcTransposeMode] = useState<'preserve' | 'auto' | 'manual'>('preserve')
  const [svcPitchShift, setSvcPitchShift] = useState('0')
  const [instrumentalDuration, setInstrumentalDuration] = useState('8')
  const [inspireLyrics, setInspireLyrics] = useState('')
  const [inspireInstrumental, setInspireInstrumental] = useState(true)
  const [selectedBgmTracks, setSelectedBgmTracks] = useState<string[]>(DEFAULT_BGM_TRACKS)
  const [instrumentLayerTrack, setInstrumentLayerTrack] = useState('drums')
  const [instrumentLayerLyrics, setInstrumentLayerLyrics] = useState('')
  const [extractTrack, setExtractTrack] = useState('vocals')
  const [coverStrength, setCoverStrength] = useState('1.0')
  const [copiedErrorKey, setCopiedErrorKey] = useState('')
  const referenceInput = useRef<HTMLInputElement | null>(null)
  const dsArchiveInput = useRef<HTMLInputElement | null>(null)
  const lyricListRef = useRef<HTMLDivElement | null>(null)
  const audioInput = useRef<HTMLInputElement | null>(null)
  const clipInput = useRef<HTMLInputElement | null>(null)
  const mountedRef = useRef(true)
  const dsPollTimerRef = useRef<number | null>(null)
  const dsPollGenRef = useRef(0)
  const dsCatalogTrackedRef = useRef<Map<string, { primaryGrace: number; vocoderGrace: number }>>(new Map())
  const ensureDsCatalogPollingRef = useRef<(mountGen: number) => void>(() => {})

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      dsPollGenRef.current += 1
      dsCatalogTrackedRef.current.clear()
      if (dsPollTimerRef.current !== null) {
        window.clearInterval(dsPollTimerRef.current)
        dsPollTimerRef.current = null
      }
      if (sampleAuditionAudio.current) {
        sampleAuditionAudio.current.pause()
        sampleAuditionAudio.current.src = ''
        sampleAuditionAudio.current = null
      }
    }
  }, [])

  useEffect(() => {
    let disposed = false
    const refresh = () => {
      const refreshSeq = ++libraryRefreshSeqRef.current
      const isFresh = () => !disposed && mountedRef.current && libraryRefreshSeqRef.current === refreshSeq
      api.listVoices().then(next => { if (isFresh()) setVoices(next) }).catch(() => {})
      api.listDiffSingerVoicebanks?.().then(next => { if (isFresh()) setDsVoicebanks(next) }).catch(() => {})
      api.listDiffSingerVocoders?.().then(next => { if (isFresh()) setDsVocoders(next) }).catch(() => {})
      const catalogSeq = ++dsCatalogRefreshSeqRef.current
      api.listDiffSingerCatalog?.().then(res => {
        if (disposed || !mountedRef.current || dsCatalogRefreshSeqRef.current !== catalogSeq) return
        const items = res.items || []
        setDsCatalog(items)
        const isActive = (state?: string) => state === 'downloading' || state === 'verifying' || state === 'installing' || state === 'queued'
        const activeDsIds = items
          .filter(item => {
            if (isActive(item.job?.state)) return true
            if (item.installed && item.recommended_vocoder_id) {
              const voc = items.find(candidate => candidate.id === item.recommended_vocoder_id)
              return Boolean(voc && isActive(voc.job?.state))
            }
            return false
          })
          .filter(item => item.category !== 'diffsinger_vocoder' || !items.some(vb => vb.recommended_vocoder_id === item.id && (isActive(vb.job?.state) || vb.installed)))
          .map(item => item.id)
        if (activeDsIds.length) {
          for (const id of activeDsIds) {
            if (!dsCatalogTrackedRef.current.has(id)) dsCatalogTrackedRef.current.set(id, { primaryGrace: 0, vocoderGrace: 0 })
          }
          setDsCatalogBusyIds(ids => [...new Set([...ids, ...activeDsIds])])
          ensureDsCatalogPollingRef.current(dsPollGenRef.current)
        }
      }).catch(() => {})
      api.diffsingerStatus?.().then(next => { if (isFresh()) setDsRuntimeStatus(next) }).catch(() => {})
      api.instruments().then(next => { if (isFresh()) setInstrumentCatalog(next) }).catch(() => { if (isFresh()) setInstrumentCatalog(null) })
      api.listUnisonPresets().then(next => { if (isFresh()) setUnisonPresets(next) }).catch(() => {})
      api.listInstrumentUnisonPresets().then(next => { if (isFresh()) setInstrumentUnisonPresets(next) }).catch(() => {})
      api.listMedia().then(next => { if (isFresh()) setMediaFiles(next) }).catch(() => {})
      api.listSmartMediaCollections().then(next => { if (isFresh()) setSmartMediaCollections(next) }).catch(() => {})
      api.listSamples().then(next => { if (isFresh()) setSamples(next) }).catch(() => {})
    }
    refresh()
    const unsubscribe = subscribeServerEvents({
      voice_library: refresh,
      diffsinger_library: refresh,
      instrument_library: refresh,
      media_library: refresh,
      sample_library: refresh,
    })
    return () => {
      disposed = true
      unsubscribe()
    }
  }, [])

  const instrumentOptions = instrumentCatalog?.instruments?.length ? instrumentCatalog.instruments : [{ name: 'violin', category: 'Strings' }]
  const projectJobs = props.jobs.filter(j => j.project_id === props.project.id)
  const liveProjectJobs = projectJobs.filter(j => j.status === 'queued' || j.status === 'running')
  const finishedProjectJobs = projectJobs.filter(j => j.status !== 'queued' && j.status !== 'running')
  const activeJobs = [...liveProjectJobs, ...finishedProjectJobs.slice(0, Math.max(8, 24 - liveProjectJobs.length))]
  const hiddenJobsCount = Math.max(0, projectJobs.length - activeJobs.length)
  const latestDiagnostic = projectJobs.find(j => j.diagnostic_path)?.diagnostic_path
  const hasActiveJobs = liveProjectJobs.length > 0
  const hasFailedJobs = projectJobs.some(job => job.status === 'failed')
  const selectedTrackVocalJob = props.track?.type === 'vocal'
    ? props.jobs.find(j => j.project_id === props.project.id && j.track_id === props.track!.id && j.mode === 'svs_score')
    : undefined
  const queuedPositions = new Map(props.jobs.filter(job => job.status === 'queued').sort((a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id)).map((job, index) => [job.id, index + 1]))

  useEffect(() => {
    if (!hasActiveJobs) return
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hasActiveJobs])

  function jobTiming(job: RenderJob) {
    const end = job.finished_at || clockNow / 1000
    const seconds = Math.max(0, end - job.created_at)
    const formatted = seconds < 10 ? seconds.toFixed(1) : Math.round(seconds).toString()
    if (job.status === 'queued') return t('Queued {seconds}s (#{position})', { seconds: formatted, position: queuedPositions.get(job.id) || 1 })
    if (job.status === 'running') return t('Running {seconds}s', { seconds: formatted })
    return t('Duration {seconds}s', { seconds: formatted })
  }
  function jobStartTimeLabel(job: RenderJob) {
    if (!job.created_at) return ''
    try {
      return new Date(job.created_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    } catch {
      return ''
    }
  }
  function jobTrackLabel(job: RenderJob) {
    if (!job.track_id) return ''
    return props.project.tracks.find(item => item.id === job.track_id)?.name || ''
  }
  const musicEngineReady = useMemo(() => {
    if (!props.diagnostics) return true
    if (props.diagnostics.fixture_mode) return true
    return props.diagnostics.models?.find(m => m.id === 'acestep_15')?.status === 'ready'
  }, [props.diagnostics])
  const staleRender = useMemo(() => (props.track ? vocalRenderIsStale(props.project, props.track) : false), [props.project, props.track])
  const independentVocalFresh = useMemo(() => (props.track ? hasFreshIndependentVocalRender(props.project, props.track) : false), [props.project, props.track])
  const independentVocalGenerationFresh = useMemo(() => (props.track ? hasFreshIndependentVocalGenerationMix(props.project, props.track) : false), [props.project, props.track])
  const repaintClip = overlappingRepaintClip(props.project, repaintStart, repaintEnd, sourceAudio)
  const selectedVocalRender = props.track?.type === 'vocal' ? (props.track.render_path || '') : ''
  const usesSelectedVocalRender = !sourceAudio && Boolean(selectedVocalRender)
  const effectiveSourceAudio = sourceAudio || selectedVocalRender
  const selectedVocalRenderBlocked = usesSelectedVocalRender && staleRender && !independentVocalGenerationFresh
  const explicitSourceClip = props.sourceClipId ? props.project.tracks.flatMap(track => track.clips).find(clip => clip.id === props.sourceClipId) || null : null
  const vocal2bgmClip = explicitSourceClip || (sourceAudio ? sourceClipForPath(props.project, sourceAudio, props.playheadTicks) : null)
  const layerTimeSelection = repaintEnd > repaintStart ? { startS: repaintStart, endS: repaintEnd } : undefined
  const playheadSeconds = ticksToSeconds(props.project, Math.max(0, props.playheadTicks))
  const soundPositionSeconds = layerTimeSelection ? layerTimeSelection.startS : playheadSeconds
  const soundPositionTicks = layerTimeSelection ? Math.max(0, Math.round(secondsToTicks(props.project, layerTimeSelection.startS))) : Math.max(0, Math.round(props.playheadTicks))
  const soundPresetSeconds = soundDurationPreset > 0 ? soundDurationPreset * (60 / bpmAt(props.project, soundPositionTicks)) : 0
  const soundGenerationSelection = soundDurationPreset > 0
    ? { startS: soundPositionSeconds, endS: soundPositionSeconds + soundPresetSeconds }
    : layerTimeSelection
  const soundDurationSeconds = soundGenerationSelection ? soundGenerationSelection.endS - soundGenerationSelection.startS : 0
  const vocalLayerSelected = instrumentLayerTrack === 'vocals' || instrumentLayerTrack === 'backing_vocals'
  const layerLyricsMissing = vocalLayerSelected && !instrumentLayerLyrics.trim()

  useEffect(() => {
    let newlyCompleted = false
    for (const job of props.jobs) {
      if (job.mode !== 'sound_generate' || job.status !== 'completed') continue
      if (!seenCompletedSoundJobs.current.has(job.id)) {
        seenCompletedSoundJobs.current.add(job.id)
        newlyCompleted = true
      }
    }
    if (newlyCompleted) setSoundPoolRefresh(count => count + 1)
  }, [props.jobs])

  function renderVocalManually() {
    if (!props.track) return
    if (props.onTriggerVocalRender) {
      const targetProjectId = props.project.id
      const seq = ++actionSeqRef.current
      setBusy('vocal')
      setError('')
      void props.onTriggerVocalRender(props.track.id)
        .catch((e: any) => {
          if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setError(readableError(e))
        })
        .finally(() => {
          if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setBusy(null)
        })
      return
    }
    const targetProject = props.project
    const targetTrackId = props.track.id
    void run('vocal', () => api.renderVocal(targetProject.id, targetTrackId))
  }

  async function flushOrSaveProject(targetProject: Project, errorMessage: string) {
    if (props.onFlushSave) {
      const ok = await props.onFlushSave()
      if (!ok) throw new Error(errorMessage)
      return
    }
    await api.saveProject(targetProject)
  }

  async function applyVocalPolishChain() {
    if (!props.track) return
    const targetProject = props.project
    const targetProjectId = targetProject.id
    const targetTrackId = props.track.id
    const seq = ++actionSeqRef.current
    setBusy('polish')
    setPolishNotice('')
    setError('')
    try {
      await flushOrSaveProject(targetProject, t('Please save the project before applying effects.'))
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      const result = await api.applyFxChain(targetProjectId, 'bdf_vocal_polish', targetTrackId)
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      const returnedTrack = result?.project?.tracks?.find(item => item.id === targetTrackId)
      const returnedEffects = returnedTrack?.effects ?? (Array.isArray(result?.effects) ? result.effects : null)
      if (returnedEffects) {
        props.updateProject(project => {
          if (project.id !== targetProjectId) return
          const target = project.tracks.find(item => item.id === targetTrackId)
          if (!target) return
          if (returnedTrack) {
            target.effects = returnedTrack.effects
          } else {
            const existingIds = new Set((target.effects || []).map(effect => effect.id))
            const additions = returnedEffects.filter(effect => !existingIds.has(effect.id))
            target.effects = [...(target.effects || []), ...additions]
          }
        }, false)
      }
      setPolishNotice(t('Applied BDF Studio Vocal Polish FX chain'))
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setError(readableError(e))
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setBusy(null)
    }
  }

  function renderInstrumentManually() {
    if (!props.track) return
    const targetProject = props.project
    const targetTrackId = props.track.id
    void run('instrument', () => api.renderInstrument(targetProject.id, targetTrackId))
  }

  async function run(name: string, fn: () => Promise<RenderJob>) {
    const targetProjectId = props.project.id
    const seq = ++actionSeqRef.current
    setBusy(name); setError('')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before rendering.'))
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      const created = await fn()
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || actionSeqRef.current !== seq) return
      props.onJobCreated(created)
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setError(readableError(e))
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && actionSeqRef.current === seq) setBusy(null)
    }
  }

  function handleExportLinkClick(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (!props.onFlushSave || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    const targetProjectId = props.project.id
    const seq = ++desktopExportSeqRef.current
    void (async () => {
      try {
        const ok = await props.onFlushSave?.()
        if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || desktopExportSeqRef.current !== seq) return
        if (!ok) {
          setError(t('Please save the project before exporting.'))
          return
        }
        setError('')
        const anchor = document.createElement('a')
        anchor.href = href
        anchor.style.display = 'none'
        document.body.appendChild(anchor)
        anchor.click()
        anchor.remove()
      } catch (e: any) {
        if (mountedRef.current && activeProjectIdRef.current === targetProjectId && desktopExportSeqRef.current === seq) setError(readableError(e))
      }
    })()
  }


  function transposeNotes(semitones: number) {
    if (!props.track?.notes.length) return
    props.onPatchTrack(props.track.id, {
      notes: props.track.notes.map(note => ({ ...note, pitch: note.pitch + semitones })),
    })
  }

  async function uploadReference(file: File) {
    if (!props.track) return
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const epoch = projectEpochRef.current
    const uploadSeq = ++referenceUploadSeqRef.current
    setError('')
    try {
      const voice = await uploadVoice(file)
      if (!mountedRef.current) return
      libraryRefreshSeqRef.current += 1
      setVoices(current => [voice, ...current])
      api.recordVoiceUse(voice.id).catch(() => {})
      if (referenceUploadSeqRef.current !== uploadSeq || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch || activeTrackIdRef.current !== targetTrackId) return
      props.onPatchTrack(targetTrackId, { reference_voice_path: voice.path, voice_id: voice.id })
    } catch (e: any) {
      if (mountedRef.current && referenceUploadSeqRef.current === uploadSeq && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setError(readableError(e))
    }
  }

  async function importDiffSingerPackage(file: File) {
    const targetProjectId = props.project.id
    const targetTrackId = props.track?.id
    const seq = ++dsSeqRef.current
    setError('')
    setDsNotice('')
    setDsBusy('import')
    try {
      const result = await api.importDiffSingerArchive(file)
      const [vbs, vocs] = await Promise.all([
        api.listDiffSingerVoicebanks?.().catch(() => dsVoicebanks) ?? Promise.resolve(dsVoicebanks),
        api.listDiffSingerVocoders?.().catch(() => dsVocoders) ?? Promise.resolve(dsVocoders),
      ])
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || dsSeqRef.current !== seq) return
      libraryRefreshSeqRef.current += 1
      setDsVoicebanks(vbs)
      setDsVocoders(vocs)
      const firstVb = result.voicebanks?.[0]
      if (targetTrackId && activeTrackIdRef.current === targetTrackId && firstVb?.id) {
        props.onPatchTrack(targetTrackId, {
          vocal_engine: 'diffsinger',
          diffsinger_voicebank_id: firstVb.id,
        })
      }
      const importedName = firstVb?.name || result.vocoders?.[0]?.name || file.name
      setDsNotice(t('Imported DiffSinger package: {name}', { name: importedName }))
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && dsSeqRef.current === seq) setError(readableError(e))
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && dsSeqRef.current === seq) setDsBusy(null)
    }
  }

  async function predictDiffSingerAiPitch() {
    if (!props.track) return
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const seq = ++dsSeqRef.current
    setError('')
    setDsNotice('')
    setDsBusy('predict')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before predicting pitch.'))
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || dsSeqRef.current !== seq) return
      const payload = await api.predictDiffSingerPitch(targetProjectId, targetTrackId, {
        voicebank_id: props.track.diffsinger_voicebank_id || '',
        steps: Math.max(1, Math.min(200, Math.round(props.track.diffsinger_steps ?? 12))),
      })
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || dsSeqRef.current !== seq) return
      window.dispatchEvent(new CustomEvent('bdf-studio:predicted-f0-updated', {
        detail: { projectId: targetProjectId, trackId: targetTrackId, payload },
      }))
      setDsNotice(t('AI pitch predicted ({count} frames)', { count: payload.times.length }))
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && dsSeqRef.current === seq) setError(readableError(e))
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && dsSeqRef.current === seq) setDsBusy(null)
    }
  }

  async function bakeDiffSingerAiPitch() {
    if (!props.track) return
    const targetProject = props.project
    const targetProjectId = targetProject.id
    const targetTrackId = props.track.id
    const seq = ++dsSeqRef.current
    setError('')
    setDsNotice('')
    setDsBusy('bake')
    try {
      await flushOrSaveProject(targetProject, t('Please save the project before baking pitch.'))
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || dsSeqRef.current !== seq) return
      const result = await api.bakeDiffSingerPitch(targetProjectId, targetTrackId, {
        voicebank_id: props.track.diffsinger_voicebank_id || '',
        steps: Math.max(1, Math.min(200, Math.round(props.track.diffsinger_steps ?? 12))),
        recalculate: false,
      })
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || dsSeqRef.current !== seq) return
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        const index = project.tracks.findIndex(item => item.id === result.track.id)
        if (index >= 0) project.tracks[index] = result.track
      }, false)
      setDsNotice(t('Baked {count} editable AI pitch points', { count: result.baked_points }))
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && dsSeqRef.current === seq) setError(readableError(e))
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && dsSeqRef.current === seq) setDsBusy(null)
    }
  }

  const stopDsCatalogPolling = () => {
    if (dsPollTimerRef.current !== null) {
      window.clearInterval(dsPollTimerRef.current)
      dsPollTimerRef.current = null
    }
  }

  const ensureDsCatalogPolling = (mountGen: number) => {
    if (dsPollTimerRef.current !== null) return
    const isRunningState = (state?: string) => state === 'downloading' || state === 'verifying' || state === 'installing' || state === 'queued'
    const hasFailedState = (entry?: import('../types').OpenCatalogItem) => Boolean(entry?.job?.error || entry?.job?.state === 'error' || entry?.job?.state === 'failed')
    let pollInFlight = false
    dsPollTimerRef.current = window.setInterval(() => {
      if (!mountedRef.current || dsPollGenRef.current !== mountGen || dsCatalogTrackedRef.current.size === 0) {
        stopDsCatalogPolling()
        return
      }
      if (pollInFlight) return
      pollInFlight = true
      const pollSeq = ++dsCatalogRefreshSeqRef.current
      api.listDiffSingerCatalog().then(res => {
        if (!mountedRef.current || dsPollGenRef.current !== mountGen || dsCatalogRefreshSeqRef.current !== pollSeq) return
        const items = res.items || []
        setDsCatalog(items)
        const completedIds: string[] = []
        let refreshLibrary = false
        let installedLabel = ''
        for (const [trackedId, meta] of [...dsCatalogTrackedRef.current.entries()]) {
          const finished = items.find(entry => entry.id === trackedId)
          if (isRunningState(finished?.job?.state)) {
            meta.primaryGrace = 0
            continue
          }
          if (hasFailedState(finished)) {
            dsCatalogTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            setError(finished?.job?.error || t('DiffSinger installation failed'))
            continue
          }
          if (!finished?.installed) {
            if (meta.primaryGrace < 2) {
              meta.primaryGrace += 1
              continue
            }
            dsCatalogTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            continue
          }
          const recVocoderId = finished.recommended_vocoder_id || ''
          const vocEntry = recVocoderId ? items.find(entry => entry.id === recVocoderId) : undefined
          if (vocEntry) {
            if (isRunningState(vocEntry.job?.state)) {
              meta.vocoderGrace = 0
              continue
            }
            if (hasFailedState(vocEntry)) {
              dsCatalogTrackedRef.current.delete(trackedId)
              completedIds.push(trackedId)
              refreshLibrary = true
              setError(vocEntry.job?.error || t('Recommended vocoder installation failed'))
              continue
            }
            if (!vocEntry.installed && (!vocEntry.job?.state || vocEntry.job.state === 'idle') && meta.vocoderGrace < 3) {
              meta.vocoderGrace += 1
              continue
            }
            dsCatalogTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            refreshLibrary = true
            if (!vocEntry.installed) {
              setError(t('Voicebank installed, but recommended vocoder {id} did not finish installing', { id: vocEntry.id }))
            } else {
              installedLabel = locale === 'zh-CN' ? finished.name_zh : finished.name
            }
            continue
          }
          dsCatalogTrackedRef.current.delete(trackedId)
          completedIds.push(trackedId)
          refreshLibrary = true
          installedLabel = locale === 'zh-CN' ? finished.name_zh : finished.name
        }
        if (completedIds.length) {
          setDsCatalogBusyIds(ids => ids.filter(id => !completedIds.includes(id)))
        }
        if (refreshLibrary) {
          api.listDiffSingerVoicebanks().then(setDsVoicebanks).catch(() => {})
          api.listDiffSingerVocoders().then(setDsVocoders).catch(() => {})
        }
        if (installedLabel) {
          setDsNotice(t('Installed DiffSinger catalog package: {name}', { name: installedLabel }))
        }
        if (dsCatalogTrackedRef.current.size === 0) stopDsCatalogPolling()
      }).catch(err => {
        if (!mountedRef.current || dsPollGenRef.current !== mountGen || dsCatalogRefreshSeqRef.current !== pollSeq) return
        dsCatalogTrackedRef.current.clear()
        stopDsCatalogPolling()
        setDsCatalogBusyIds([])
        setError(readableError(err))
      }).finally(() => {
        pollInFlight = false
      })
    }, 1000)
  }
  ensureDsCatalogPollingRef.current = ensureDsCatalogPolling

  async function installDiffSingerCatalogPackage(itemId: string) {
    const mountGen = dsPollGenRef.current
    dsCatalogRefreshSeqRef.current += 1
    setError('')
    setDsNotice('')
    setDsCatalogBusyIds(ids => (ids.includes(itemId) ? ids : [...ids, itemId]))
    try {
      await api.installDiffSingerCatalogItem({
        item_id: itemId,
        use_mirror: dsCatalogMirror,
        include_recommended_vocoder: true,
        wait: false,
      })
      if (!mountedRef.current || dsPollGenRef.current !== mountGen) return
      setDsNotice(t('Started downloading open-source DiffSinger package…'))
      dsCatalogTrackedRef.current.set(itemId, { primaryGrace: 0, vocoderGrace: 0 })
      ensureDsCatalogPolling(mountGen)
    } catch (e: any) {
      if (mountedRef.current && dsPollGenRef.current === mountGen) {
        setError(readableError(e))
        setDsCatalogBusyIds(ids => ids.filter(id => id !== itemId))
      }
    }
  }

  function assignVoice(voiceId: string) {
    if (!props.track) return
    const voice = voices.find(item => item.id === voiceId)
    if (voice) api.recordVoiceUse(voice.id).catch(() => {})
    props.onPatchTrack(props.track.id, {
      reference_voice_path: voice?.path || null,
      voice_id: voice?.id || '',
    })
  }

  function parsePresetTags(raw: string) {
    return raw.split(/[,，]/).map(item => item.trim()).filter(Boolean)
  }

  async function saveCurrentUnisonPreset() {
    if (!props.track || !presetName.trim()) {
      setPresetError(t('Enter a preset name before saving.'))
      return
    }
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const targetLanguage = presetLanguage || props.track.language || 'zh'
    const epoch = projectEpochRef.current
    const isCurrentProject = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch
    setPresetError('')
    setPresetMessage('')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before syncing presets.'))
      if (!isCurrentProject()) return
      const preset = await api.saveUnisonPreset(targetProjectId, targetTrackId, {
        name: presetName.trim(),
        tags: parsePresetTags(presetTags),
        language: targetLanguage,
      })
      if (mountedRef.current) { libraryRefreshSeqRef.current += 1; setUnisonPresets(current => [preset, ...current.filter(item => item.id !== preset.id)]) }
      if (!isCurrentProject()) return
      setPresetName('')
      setPresetMessage(t('Saved local Unison preset “{name}”.', { name: preset.name }))
    } catch (error: any) {
      if (isCurrentProject()) setPresetError(readableError(error))
    }
  }

  async function applySavedUnisonPreset(presetId: string) {
    if (!props.track) return
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const epoch = projectEpochRef.current
    const txSeq = ++txSeqRef.current
    const isCurrentTx = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch && txSeqRef.current === txSeq
    setPresetError('')
    setPresetMessage('')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before syncing presets.'))
    } catch (error: any) {
      if (isCurrentTx()) setPresetError(readableError(error))
      return
    }
    if (!isCurrentTx()) return
    props.beginTransaction?.()
    let txActive = true
    try {
      const result = await api.applyUnisonPreset(targetProjectId, targetTrackId, presetId)
      if (!isCurrentTx()) return
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        const index = project.tracks.findIndex(item => item.id === result.track.id)
        if (index >= 0) project.tracks[index] = result.track
      }, true)
      txActive = false
      props.endTransaction?.()
      setPresetMessage(t('Applied local Unison preset “{name}”.', { name: result.preset.name }))
    } catch (error: any) {
      if (isCurrentTx()) setPresetError(readableError(error))
    } finally {
      if (txActive && projectEpochRef.current === epoch && txSeqRef.current === txSeq) props.endTransaction?.()
    }
  }

  async function renameSavedUnisonPreset(preset: UnisonPreset) {
    const name = (await dawPrompt(t('Rename local Unison preset'), preset.name))?.trim()
    if (!name || name === preset.name) return
    setPresetError('')
    try {
      const updated = await api.updateUnisonPreset(preset.id, { name })
      libraryRefreshSeqRef.current += 1
      setUnisonPresets(current => current.map(item => item.id === preset.id ? updated : item))
      setPresetMessage(t('Renamed local Unison preset to “{name}”.', { name: updated.name }))
    } catch (error: any) {
      setPresetError(readableError(error))
    }
  }

  async function deleteSavedUnisonPreset(preset: UnisonPreset) {
    if (!await dawConfirm(t('Delete local Unison preset “{name}”? Tracks already using it are unchanged.', { name: preset.name }), { danger: true })) return
    setPresetError('')
    try {
      await api.deleteUnisonPreset(preset.id)
      libraryRefreshSeqRef.current += 1
      setUnisonPresets(current => current.filter(item => item.id !== preset.id))
      setPresetMessage(t('Deleted local Unison preset “{name}”.', { name: preset.name }))
    } catch (error: any) {
      setPresetError(readableError(error))
    }
  }

  async function saveCurrentInstrumentUnisonPreset() {
    if (!props.track || !presetName.trim()) {
      setPresetError(t('Enter a preset name before saving.'))
      return
    }
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const epoch = projectEpochRef.current
    const isCurrentProject = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch
    setPresetError(''); setPresetMessage('')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before syncing presets.'))
      if (!isCurrentProject()) return
      const preset = await api.saveInstrumentUnisonPreset(targetProjectId, targetTrackId, { name: presetName.trim(), tags: parsePresetTags(presetTags) })
      if (mountedRef.current) { libraryRefreshSeqRef.current += 1; setInstrumentUnisonPresets(current => [preset, ...current.filter(item => item.id !== preset.id)]) }
      if (!isCurrentProject()) return
      setPresetName('')
      setPresetMessage(t('Saved local instrument Unison preset “{name}”.', { name: preset.name }))
    } catch (error: any) {
      if (isCurrentProject()) setPresetError(readableError(error))
    }
  }

  async function applySavedInstrumentUnisonPreset(presetId: string) {
    if (!props.track) return
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const epoch = projectEpochRef.current
    const txSeq = ++txSeqRef.current
    const isCurrentTx = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch && txSeqRef.current === txSeq
    setPresetError(''); setPresetMessage('')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before syncing presets.'))
    } catch (error: any) {
      if (isCurrentTx()) setPresetError(readableError(error))
      return
    }
    if (!isCurrentTx()) return
    props.beginTransaction?.()
    let txActive = true
    try {
      const result = await api.applyInstrumentUnisonPreset(targetProjectId, targetTrackId, presetId)
      if (!isCurrentTx()) return
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        const index = project.tracks.findIndex(item => item.id === result.track.id)
        if (index >= 0) project.tracks[index] = result.track
      }, true)
      txActive = false
      props.endTransaction?.()
      setPresetMessage(t('Applied local instrument Unison preset “{name}”.', { name: result.preset.name }))
    } catch (error: any) {
      if (isCurrentTx()) setPresetError(readableError(error))
    } finally {
      if (txActive && projectEpochRef.current === epoch && txSeqRef.current === txSeq) props.endTransaction?.()
    }
  }

  async function renameSavedInstrumentUnisonPreset(preset: InstrumentUnisonPreset) {
    const name = (await dawPrompt(t('Rename local instrument Unison preset'), preset.name))?.trim()
    if (!name || name === preset.name) return
    try {
      const updated = await api.updateInstrumentUnisonPreset(preset.id, { name })
      libraryRefreshSeqRef.current += 1
      setInstrumentUnisonPresets(current => current.map(item => item.id === preset.id ? updated : item))
    } catch (error: any) { setPresetError(readableError(error)) }
  }

  async function deleteSavedInstrumentUnisonPreset(preset: InstrumentUnisonPreset) {
    if (!await dawConfirm(t('Delete local instrument Unison preset “{name}”? Tracks already using it are unchanged.', { name: preset.name }), { danger: true })) return
    try {
      await api.deleteInstrumentUnisonPreset(preset.id)
      libraryRefreshSeqRef.current += 1
      setInstrumentUnisonPresets(current => current.filter(item => item.id !== preset.id))
    } catch (error: any) { setPresetError(readableError(error)) }
  }

  function patchUnison(mutator: (track: Track) => void) {
    if (!props.track) return
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === props.track!.id)
      if (track) mutator(track)
    }, false)
  }

  function setUnisonEnabled(enabled: boolean) {
    patchUnison(track => {
      track.unison_enabled = enabled
      if (enabled) {
        if (!track.unison_voices?.length) {
          track.unison_voices = [{ id: `uv_${crypto.randomUUID().slice(0, 12)}`, voice_id: track.voice_id || 'zero-shot-reference', reference_voice_path: track.reference_voice_path || null, gain: 1 }]
        }
      } else {
        // Disabling Unison clears its per-layer settings.
        track.unison_voices = []
        track.unison_offset_ms = 12
        track.unison_spread = 0.5
      }
    })
  }

  function addUnisonVoice() {
    const fallback = voices[0]
    patchUnison(track => {
      const voicesList = track.unison_voices || []
      if (voicesList.length >= 8) return
      voicesList.push({ id: `uv_${crypto.randomUUID().slice(0, 12)}`, voice_id: fallback?.id || track.voice_id || 'zero-shot-reference', reference_voice_path: fallback?.path || track.reference_voice_path || null, gain: 1 })
      track.unison_voices = voicesList
      track.unison_enabled = true
    })
  }

  function patchUnisonVoice(rowId: string, patch: Record<string, unknown>) {
    patchUnison(track => {
      track.unison_voices = (track.unison_voices || []).map(voice => voice.id === rowId ? { ...voice, ...patch } : voice)
    })
  }

  function assignUnisonVoice(rowId: string, voiceId: string) {
    const voice = voices.find(item => item.id === voiceId)
    if (voice) api.recordVoiceUse(voice.id).catch(() => {})
    patchUnisonVoice(rowId, { voice_id: voice?.id || 'zero-shot-reference', reference_voice_path: voice?.path || null })
  }

  function moveUnisonVoice(rowId: string, direction: -1 | 1) {
    patchUnison(track => {
      const list = [...(track.unison_voices || [])]
      const index = list.findIndex(voice => voice.id === rowId)
      const target = index + direction
      if (index < 0 || target < 0 || target >= list.length) return
      ;[list[index], list[target]] = [list[target], list[index]]
      track.unison_voices = list
    })
  }

  function duplicateUnisonVoice(rowId: string) {
    patchUnison(track => {
      const list = [...(track.unison_voices || [])]
      const index = list.findIndex(voice => voice.id === rowId)
      if (index < 0 || list.length >= 8) return
      const source = list[index]
      list.splice(index + 1, 0, { ...source, id: `uv_${crypto.randomUUID().slice(0, 12)}` })
      track.unison_voices = list
    })
  }

  function deleteUnisonVoice(rowId: string) {
    patchUnison(track => {
      track.unison_voices = (track.unison_voices || []).filter(voice => voice.id !== rowId)
      if (!track.unison_voices.length) track.unison_enabled = false
    })
  }

  function setInstrumentUnisonEnabled(enabled: boolean) {
    patchUnison(track => {
      track.instrument_unison_enabled = enabled
      if (enabled) {
        if (!track.instrument_unison_layers?.length) {
          track.instrument_unison_layers = [{ id: `iul_${crypto.randomUUID().slice(0, 12)}`, instrument_name: track.instrument_name || 'violin', gain: 1 }]
        }
      } else {
        // Disabling Unison clears its per-layer settings.
        track.instrument_unison_layers = []
        track.instrument_unison_offset_ms = 12
        track.instrument_unison_spread = 0.5
      }
    })
  }

  function addInstrumentUnisonLayer() {
    patchUnison(track => {
      const layers = [...(track.instrument_unison_layers || [])]
      if (layers.length >= 8) return
      layers.push({ id: `iul_${crypto.randomUUID().slice(0, 12)}`, instrument_name: layers[layers.length - 1]?.instrument_name || track.instrument_name || 'violin', gain: 1 })
      track.instrument_unison_layers = layers
      track.instrument_unison_enabled = true
    })
  }

  function patchInstrumentLayer(rowId: string, patch: Record<string, unknown>) {
    patchUnison(track => {
      track.instrument_unison_layers = (track.instrument_unison_layers || []).map(layer => layer.id === rowId ? { ...layer, ...patch } : layer)
    })
  }

  function moveInstrumentLayer(rowId: string, direction: -1 | 1) {
    patchUnison(track => {
      const layers = [...(track.instrument_unison_layers || [])]
      const index = layers.findIndex(layer => layer.id === rowId)
      const target = index + direction
      if (index < 0 || target < 0 || target >= layers.length) return
      ;[layers[index], layers[target]] = [layers[target], layers[index]]
      track.instrument_unison_layers = layers
    })
  }

  function duplicateInstrumentLayer(rowId: string) {
    patchUnison(track => {
      const layers = [...(track.instrument_unison_layers || [])]
      const index = layers.findIndex(layer => layer.id === rowId)
      if (index < 0 || layers.length >= 8) return
      layers.splice(index + 1, 0, { ...layers[index], id: `iul_${crypto.randomUUID().slice(0, 12)}` })
      track.instrument_unison_layers = layers
    })
  }

  function deleteInstrumentLayer(rowId: string) {
    patchUnison(track => {
      track.instrument_unison_layers = (track.instrument_unison_layers || []).filter(layer => layer.id !== rowId)
      if (!track.instrument_unison_layers.length) track.instrument_unison_enabled = false
    })
  }

  async function renameSelectedVoice() {
    const voice = selectedVoice
    if (!voice) return
    const name = (await dawPrompt(t('Rename reference voice'), voice.name))?.trim()
    if (!name) return
    setError('')
    try {
      const updated = await api.renameVoice(voice.id, name)
      libraryRefreshSeqRef.current += 1
      setVoices(current => current.map(item => item.id === updated.id ? updated : item))
    } catch (e: any) { setError(readableError(e)) }
  }

  async function trimSelectedVoice() {
    const voice = selectedVoice
    if (!voice || !props.track) return
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const epoch = projectEpochRef.current
    setError('')
    try {
      const trimmed = await api.trimVoice(voice.id, trimStart, trimEnd)
      if (!mountedRef.current) return
      libraryRefreshSeqRef.current += 1
      setVoices(current => [trimmed, ...current.filter(item => item.id !== trimmed.id)])
      if (activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch || activeTrackIdRef.current !== targetTrackId) return
      props.onPatchTrack(targetTrackId, { reference_voice_path: trimmed.path, voice_id: trimmed.id })
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setError(readableError(e))
    }
  }

  async function deleteSelectedVoice() {
    const voice = selectedVoice
    if (!voice || !await dawConfirm(t('Delete reference voice "{name}" and unassign it from projects?', { name: voice.name }), { danger: true })) return
    setError('')
    try {
      await api.deleteVoice(voice.id, true)
      libraryRefreshSeqRef.current += 1
      setVoices(current => current.filter(item => item.id !== voice.id))
    } catch (e: any) { setError(readableError(e)) }
  }

  async function uploadSource(file: File) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const uploadSeq = ++sourceUploadSeqRef.current
    setError('')
    try {
      const result = await uploadFile(file)
      if (!mountedRef.current || sourceUploadSeqRef.current !== uploadSeq || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      props.onSourceAudioChange(result.path)
    } catch (e: any) {
      if (mountedRef.current && sourceUploadSeqRef.current === uploadSeq && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setError(readableError(e))
    }
  }


  const mediaFolders = Array.from(new Set(mediaFiles.flatMap(item => item.folders || []))).sort((a, b) => a.localeCompare(b))
  const sampleSourceOptions = (() => {
    const track = props.track
    const videoClip = props.project.video_track?.clip
    const videoOptions = videoClip ? [{ id: 'video:lane', kind: 'video' as const, label: `${videoClip.label || t('Video clip')} (${t('video lane')})` }] : []
    if (!track) return videoOptions as { id: string; kind: 'midi' | 'vocal' | 'audio' | 'video'; label: string }[]
    if (track.type === 'vocal') return [...(track.vocal_clips || []).map(clip => ({ id: `vocal:${clip.id}`, kind: 'vocal' as const, label: `${clip.name || t('Vocal Clip')} (${t('vocal')})` })), ...videoOptions]
    if (track.type === 'midi' || track.type === 'ai_instrument') return [...(track.midi_clips || []).map(clip => ({ id: `midi:${clip.id}`, kind: 'midi' as const, label: `${clip.name || t('MIDI Clip')} (${track.type === 'midi' ? t('General MIDI') : t('AI instrument')})` })), ...videoOptions]
    if (track.type === 'audio' || track.type === 'accompaniment') return [...(track.clips || []).map(clip => ({ id: `audio:${clip.id}`, kind: 'audio' as const, label: `${clip.label || t('Audio clip')} (${t('audio')})` })), ...videoOptions]
    return videoOptions as { id: string; kind: 'midi' | 'vocal' | 'audio' | 'video'; label: string }[]
  })()
  const activeSampleSource = sampleSourceOptions.find(item => item.id === sampleSource) || sampleSourceOptions[0] || null
  const sampleTargetOptions = props.project.tracks.filter(track => track.type === 'vocal' || track.type === 'midi' || track.type === 'ai_instrument')
  const activeSampleTarget = sampleTargetOptions.find(track => track.id === sampleTargetTrackId) || (props.track && sampleTargetOptions.some(track => track.id === props.track.id) ? props.track : sampleTargetOptions[0]) || null
  const visibleSamples = samples.filter(item => {
    const query = sampleSearch.trim().toLowerCase()
    return !query || String(item.name || '').toLowerCase().includes(query) || String(item.description || '').toLowerCase().includes(query) || (item.tags || []).some((tag: string) => tag.toLowerCase().includes(query))
  })

  async function saveSelectedSample() {
    if (!activeSampleSource || (activeSampleSource.kind !== 'video' && !props.track)) {
      setSampleMessage(t('Select a vocal, MIDI/AI-instrument, audio, or video-lane source clip'))
      return
    }
    const targetProjectId = props.project.id
    const targetTrackId = props.track?.id
    const targetSource = activeSampleSource
    const epoch = projectEpochRef.current
    const isCurrentProject = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch
    const name = sampleName.trim() || targetSource.label.replace(/\s*\([^)]*\)$/, '')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before saving or inserting samples.'))
      if (!isCurrentProject()) return
      const common = { name, description: sampleDescription, tags: sampleTags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean) }
      const clipId = targetSource.id.slice(targetSource.id.indexOf(':') + 1)
      const selection = layerTimeSelection
      const selectionTicks = selection ? { start_ticks: Math.max(0, Math.round(secondsToTicks(props.project, selection.startS))), end_ticks: Math.max(0, Math.round(secondsToTicks(props.project, selection.endS))) } : {}
      const saved = targetSource.kind === 'vocal'
        ? await api.saveVocalSample(targetProjectId, { ...common, track_id: targetTrackId!, clip_id: clipId })
        : targetSource.kind === 'audio'
          ? await api.saveAudioSample(targetProjectId, { ...common, clip_id: clipId, ...selectionTicks })
          : targetSource.kind === 'video'
            ? await api.saveVideoSample(targetProjectId, { ...common })
            : await api.saveMidiSample(targetProjectId, { ...common, clip_id: clipId })
      const nextSamples = await api.listSamples()
      if (mountedRef.current) { libraryRefreshSeqRef.current += 1; setSamples(nextSamples) }
      if (!isCurrentProject()) return
      setSampleName(''); setSampleDescription(''); setSampleTags('')
      setSampleMessage(t('Saved local sample “{name}”', { name: saved.name }))
    } catch (sampleError: any) {
      if (isCurrentProject()) setSampleMessage(sampleError?.message || String(sampleError))
    }
  }

  async function saveArrangementSelectionSample() {
    const selection = props.arrangementScoreSelection
    if (!selection || selection.endTicks <= selection.startTicks) {
      setSampleMessage(t('Drag an arrangement score marquee selection before saving a range sample'))
      return
    }
    const coveredTrackIds = selection.coveredTrackIds?.length ? selection.coveredTrackIds : selection.trackIds
    if (coveredTrackIds.length !== 1) {
      setSampleMessage(t('Bounded local range samples currently require exactly one vocal or MIDI/AI-instrument track; multi-track/audio/video capture is not flattened'))
      return
    }
    if (!selection.trackIds.length) {
      setSampleMessage(t('Arrangement range samples support only vocal or MIDI/AI-instrument score tracks; audio/video content is unsupported'))
      return
    }
    const track = props.project.tracks.find(item => item.id === selection.trackIds[0])
    if (!track || (track.type !== 'vocal' && track.type !== 'midi' && track.type !== 'ai_instrument')) {
      setSampleMessage(t('Arrangement range samples support only vocal or MIDI/AI-instrument score tracks; audio/video content is unsupported'))
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const isCurrentProject = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch
    try {
      await flushOrSaveProject(props.project, t('Please save the project before saving or inserting samples.'))
      if (!isCurrentProject()) return
      const saved = await api.saveArrangementSample(targetProjectId, {
        track_id: track.id,
        start_ticks: selection.startTicks,
        end_ticks: selection.endTicks,
        name: sampleName.trim() || `${track.name} selection ${selection.startTicks}–${selection.endTicks}`,
        description: sampleDescription,
        tags: sampleTags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean),
      })
      const nextSamples = await api.listSamples()
      if (mountedRef.current) { libraryRefreshSeqRef.current += 1; setSamples(nextSamples) }
      if (!isCurrentProject()) return
      setSampleName(''); setSampleDescription(''); setSampleTags('')
      setSampleMessage(t('Saved arrangement range sample “{name}”', { name: saved.name }))
    } catch (sampleError: any) {
      if (isCurrentProject()) setSampleMessage(sampleError?.message || String(sampleError))
    }
  }

  async function auditionSample(sample: any) {
    if (auditionSampleId === sample.id) {
      sampleAuditionAudio.current?.pause()
      sampleAuditionAudio.current = null
      setAuditionSampleId('')
      return
    }
    sampleAuditionAudio.current?.pause()
    const mediaUrl = api.sampleMediaUrl(sample.id)
    if (sample.kind === 'video') {
      setSampleMessage(t('Video samples audition through the arrangement video preview after insertion; the library copy is the identical file'))
      sampleAuditionAudio.current = null
      setAuditionSampleId('')
      return
    }
    const audio = new Audio(mediaUrl)
    sampleAuditionAudio.current = audio
    setAuditionSampleId(sample.id)
    audio.onended = () => { if (sampleAuditionAudio.current === audio) { sampleAuditionAudio.current = null; setAuditionSampleId('') } }
    audio.onerror = () => { if (sampleAuditionAudio.current === audio) { sampleAuditionAudio.current = null; setAuditionSampleId(''); setSampleMessage(t('sample audio could not be decoded by this browser')) } }
    try {
      await audio.play()
      if (!mountedRef.current) {
        audio.pause()
        audio.src = ''
        if (sampleAuditionAudio.current === audio) sampleAuditionAudio.current = null
      }
    } catch {
      if (sampleAuditionAudio.current === audio) { sampleAuditionAudio.current = null; setAuditionSampleId('') }
      if (mountedRef.current) setSampleMessage(t('sample audio playback was blocked or failed'))
    }
  }

  async function insertMediaSampleAtPlayhead(sample: any) {
    const targetProject = props.project
    const targetProjectId = targetProject.id
    const epoch = projectEpochRef.current
    const txSeq = ++txSeqRef.current
    const isCurrentTx = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch && txSeqRef.current === txSeq
    try {
      await flushOrSaveProject(targetProject, t('Please save the project before saving or inserting samples.'))
    } catch (insertError: any) {
      if (isCurrentTx()) {
        setSampleMessage(insertError?.message || String(insertError))
      }
      return
    }
    if (!isCurrentTx()) return
    props.beginTransaction?.()
    let txActive = true
    try {
      const result = sample.kind === 'video'
        ? await api.insertVideoSample(targetProjectId, sample.id, Math.max(0, Math.round(props.playheadTicks)))
        : await api.insertAudioSample(targetProjectId, sample.id, Math.max(0, Math.round(props.playheadTicks)))
      if (!isCurrentTx()) return
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        for (const key of Object.keys(project)) delete (project as any)[key]
        Object.assign(project, result.project)
      }, true)
      txActive = false
      props.endTransaction?.()
      setSampleMessage(sample.kind === 'video' ? t('Inserted video sample into the lane at the playhead') : t('Inserted audio sample on a fresh track at the playhead'))
    } catch (insertError: any) {
      if (isCurrentTx()) {
        setSampleMessage(insertError?.message || String(insertError))
      }
    } finally {
      if (txActive && projectEpochRef.current === epoch && txSeqRef.current === txSeq) props.endTransaction?.()
    }
  }

  async function insertSampleAtPlayhead(sample: any) {
    if (sample.kind === 'audio' || sample.kind === 'video') {
      await insertMediaSampleAtPlayhead(sample)
      return
    }
    if (!activeSampleTarget) {
      setSampleMessage(t('No compatible vocal or MIDI/AI-instrument target track exists'))
      return
    }
    const vocalSample = sample.kind === 'vocal' || sample.kind === 'vocal_arrangement'
    const compatible = vocalSample ? activeSampleTarget.type === 'vocal' : activeSampleTarget.type === 'midi' || activeSampleTarget.type === 'ai_instrument'
    if (!compatible) {
      setSampleMessage(vocalSample ? t('Choose a vocal target track for this vocal sample') : t('Choose a MIDI or AI-instrument target track for this MIDI sample'))
      return
    }
    const targetProject = props.project
    const targetProjectId = targetProject.id
    const epoch = projectEpochRef.current
    const txSeq = ++txSeqRef.current
    const isCurrentTx = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch && txSeqRef.current === txSeq
    try {
      await flushOrSaveProject(targetProject, t('Please save the project before saving or inserting samples.'))
    } catch (sampleError: any) {
      if (isCurrentTx()) {
        setSampleMessage(sampleError?.message || String(sampleError))
      }
      return
    }
    if (!isCurrentTx()) return
    props.beginTransaction?.()
    let txActive = true
    try {
      const result = await api.insertSample(targetProjectId, sample.id, { target_track_id: activeSampleTarget.id, start_ticks: Math.max(0, Math.round(props.playheadTicks)) })
      if (!isCurrentTx()) return
      // The server may publish this mutation over SSE before the POST continuation
      // resumes. Adopt the exact server project transiently, then close the
      // transaction so the undo snapshot is the pre-insertion project rather than
      // the already-inserted SSE state.
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        for (const key of Object.keys(project)) delete (project as any)[key]
        Object.assign(project, result.project)
      }, true)
      txActive = false
      props.endTransaction?.()
      setSampleMessage(t('Inserted “{name}” at the playhead', { name: sample.name }))
    } catch (sampleError: any) {
      if (isCurrentTx()) {
        setSampleMessage(sampleError?.message || String(sampleError))
      }
    } finally {
      if (txActive && projectEpochRef.current === epoch && txSeqRef.current === txSeq) props.endTransaction?.()
    }
  }

  async function deleteSample(sample: any) {
    if (!await dawConfirm(t('Delete local sample “{name}”? Inserted project clips are not affected.', { name: sample.name }), { danger: true })) return
    try {
      await api.deleteSample(sample.id)
      libraryRefreshSeqRef.current += 1
      setSamples(await api.listSamples())
      setSampleMessage(t('Local sample deleted'))
    } catch (sampleError: any) {
      setSampleMessage(sampleError?.message || String(sampleError))
    }
  }

  const usedMediaPaths = new Set(props.project.tracks.flatMap(track => (track.clips || []).map(clip => clip.path)))
  const mediaInUse = (item: MediaFile) => usedMediaPaths.has(item.path)
  const mediaRuleMatches = (item: MediaFile, rule: SmartMediaRule): boolean => {
    if (rule.field === 'name' || rule.field === 'file_name') {
      const actual = String(item[rule.field] || '').toLowerCase()
      const expected = rule.value.toLowerCase()
      if (rule.operator === 'contains') return actual.includes(expected)
      if (rule.operator === 'not_contains') return !actual.includes(expected)
      return actual === expected
    }
    if (rule.field === 'tag' || rule.field === 'folder') {
      const values = (rule.field === 'tag' ? item.tags : item.folders) || []
      const present = values.some(value => value.toLowerCase() === rule.value.toLowerCase())
      return rule.operator === 'includes' ? present : !present
    }
    if (rule.field === 'valid') return item.valid === (rule.value.toLowerCase() === 'true')
    const actual = Number(item[rule.field] || 0)
    const expected = Number(rule.value)
    if (!Number.isFinite(expected)) return false
    if (rule.operator === 'eq') return actual === expected
    if (rule.operator === 'gt') return actual > expected
    if (rule.operator === 'gte') return actual >= expected
    if (rule.operator === 'lt') return actual < expected
    return actual <= expected
  }
  const smartRuleCollectionMatches = (item: MediaFile, collection: SmartMediaCollection): boolean => {
    const results = collection.rules.map(rule => mediaRuleMatches(item, rule))
    return collection.match === 'any' ? results.some(Boolean) : results.every(Boolean)
  }
  const builtInSmartCollections = [
    { id: 'all', label: t('All media'), match: (_item: MediaFile) => true },
    { id: 'valid', label: t('Valid audio'), match: (item: MediaFile) => item.valid },
    { id: 'invalid', label: t('Invalid files'), match: (item: MediaFile) => !item.valid },
    { id: 'in-use', label: t('In use'), match: mediaInUse },
    { id: 'unused', label: t('Unused'), match: (item: MediaFile) => !mediaInUse(item) },
    { id: 'long', label: t('Long-form ≥60s'), match: (item: MediaFile) => item.valid && (item.duration_seconds || 0) >= 60 },
    { id: 'short', label: t('Short clips <60s'), match: (item: MediaFile) => item.valid && (item.duration_seconds || 0) < 60 },
    { id: 'tagged', label: t('Tagged'), match: (item: MediaFile) => Boolean(item.tags?.length) },
    { id: 'untagged', label: t('Untagged'), match: (item: MediaFile) => !item.tags?.length },
  ]
  const userSmartCollections = smartMediaCollections.map(collection => ({
    id: `custom:${collection.id}`,
    label: collection.name,
    match: (item: MediaFile) => smartRuleCollectionMatches(item, collection),
    source: collection,
  }))
  const smartCollections = [...builtInSmartCollections, ...userSmartCollections]
  const activeCollection = smartCollections.find(item => item.id === mediaCollection) || smartCollections[0]
  const activeUserCollection = (activeCollection as { source?: SmartMediaCollection }).source || null
  const collectionMedia = mediaFiles.filter(item => activeCollection.match(item))
  const visibleMedia = collectionMedia.filter(item => {
    const query = mediaSearch.trim().toLowerCase()
    const matchesFolder = !mediaFolderFilter || (item.folders || []).includes(mediaFolderFilter)
    return matchesFolder && (!query || item.name.toLowerCase().includes(query) || item.file_name.toLowerCase().includes(query) || (item.tags || []).some(tag => tag.toLowerCase().includes(query)) || (item.folders || []).some(folder => folder.toLowerCase().includes(query)))
  })

  async function renameMedia(item: MediaFile) {
    const name = await dawPrompt(t('Media display name (blank restores file name)'), item.name)
    if (name === null) return
    setError('')
    try {
      const updated = await api.updateMediaOrganization(item.file_name, { display_name: name.trim() })
      libraryRefreshSeqRef.current += 1
      setMediaFiles(current => current.map(candidate => candidate.file_name === item.file_name ? updated : candidate))
    } catch (e: any) { setError(readableError(e)) }
  }

  async function editMediaOrganization(item: MediaFile) {
    const tags = await dawPrompt(t('Comma-separated media tags'), (item.tags || []).join(', '))
    if (tags === null) return
    const folders = await dawPrompt(t('Comma-separated media folders'), (item.folders || []).join(', '))
    if (folders === null) return
    setError('')
    try {
      const updated = await api.updateMediaOrganization(item.file_name, {
        tags: tags.split(/[,，]/).map(value => value.trim()).filter(Boolean),
        folders: folders.split(/[,，]/).map(value => value.trim()).filter(Boolean),
      })
      libraryRefreshSeqRef.current += 1
      setMediaFiles(current => current.map(candidate => candidate.file_name === item.file_name ? updated : candidate))
    } catch (e: any) { setError(readableError(e)) }
  }

  function newSmartEditor() {
    setSmartEditor({ name: '', match: 'all', rules: [{ field: 'duration_seconds', operator: 'gte', value: '60' }] })
  }

  function editSmartCollection(collection: SmartMediaCollection) {
    setSmartEditor({ id: collection.id, name: collection.name, match: collection.match, rules: collection.rules.map(rule => ({ ...rule })) })
  }

  async function saveSmartEditor() {
    if (!smartEditor) return
    setError('')
    try {
      const saved = await api.saveSmartMediaCollection({ name: smartEditor.name, match: smartEditor.match, rules: smartEditor.rules.filter(rule => rule.value.trim()) }, smartEditor.id)
      setSmartMediaCollections(current => smartEditor.id ? current.map(item => item.id === saved.id ? saved : item) : [...current, saved])
      setMediaCollection(`custom:${saved.id}`)
      setSmartEditor(null)
    } catch (e: any) { setError(readableError(e)) }
  }

  async function deleteActiveSmartCollection() {
    if (!activeUserCollection || !await dawConfirm(t('Delete smart collection "{name}"?', { name: activeUserCollection.name }), { danger: true })) return
    setError('')
    try {
      await api.deleteSmartMediaCollection(activeUserCollection.id)
      setSmartMediaCollections(current => current.filter(item => item.id !== activeUserCollection.id))
      setMediaCollection('all')
    } catch (e: any) { setError(readableError(e)) }
  }

  function updateSmartRule(index: number, patch: Partial<SmartMediaRule>) {
    setSmartEditor(current => current ? { ...current, rules: current.rules.map((rule, ruleIndex) => ruleIndex === index ? { ...rule, ...patch } : rule) } : current)
  }

  function toggleBgmTrack(name: string) {
    setSelectedBgmTracks(current => current.includes(name) ? current.filter(item => item !== name) : [...current, name])
  }

  function readableError(error: unknown): string {
    const raw = error instanceof Error ? error.message : String(error)
    const jsonStart = raw.indexOf('{')
    if (jsonStart >= 0) {
      try {
        const parsed = JSON.parse(raw.slice(jsonStart))
        if (parsed && typeof parsed.detail === 'string' && parsed.detail) return parsed.detail
      } catch {}
    }
    const match = raw.match(/"detail":"((?:\\.|[^"])*)"/)
    if (match?.[1]) {
      try { return JSON.parse(`"${match[1]}"`) } catch { return match[1] }
    }
    return raw.replace(/^\d+: /, '')
  }

  async function placeMedia(item: MediaFile) {
    const targetProjectId = props.project.id
    const targetTrackId = isAudioTargetTrack(props.track) ? props.track?.id : undefined
    const targetPlayheadTicks = props.playheadTicks
    const epoch = projectEpochRef.current
    const isCurrentProject = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch
    setError('')
    try {
      await flushOrSaveProject(props.project, t('Please save the project before saving or inserting samples.'))
      if (!isCurrentProject()) return
      await api.placeMediaClip(targetProjectId, item.file_name, targetPlayheadTicks, targetTrackId)
    } catch (e: any) {
      if (isCurrentProject()) setError(readableError(e))
    }
  }

  async function cancelRenderJob(job: RenderJob) {
    setError('')
    try {
      await api.cancelJob(job.id)
    } catch (e: any) { setError(readableError(e)) }
  }

  async function deleteMedia(item: MediaFile) {
    if (!await dawConfirm(t('Delete media file "{name}"?', { name: item.name }), { danger: true })) return
    setError('')
    try {
      await api.deleteMedia(item.file_name)
      libraryRefreshSeqRef.current += 1
      setMediaFiles(current => current.filter(candidate => candidate.file_name !== item.file_name))
    } catch (e: any) { setError(readableError(e)) }
  }

  const sortedNotes = useMemo(
    () => (props.track?.type === 'vocal' ? [...props.track.notes].sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch) : []),
    [props.track?.type, props.track?.notes],
  )
  const missingLyrics = useMemo(() => sortedNotes.filter(note => !note.lyric.trim()).length, [sortedNotes])
  const hasCustomPhonemes = useMemo(() => sortedNotes.some(note => (note.phonemes || []).length > 0), [sortedNotes])
  const lyricRowHeight = 36
  const lyricViewportHeight = 560
  const lyricStart = Math.max(0, Math.floor(lyricScrollTop / lyricRowHeight) - 6)
  const lyricEnd = Math.min(sortedNotes.length, lyricStart + Math.ceil(lyricViewportHeight / lyricRowHeight) + 12)
  const visibleLyricNotes = sortedNotes.slice(lyricStart, lyricEnd)

  function commitPhonemes(note: Note, value: string) {
    if (!props.track) return
    const symbols = value.trim().split(/\s+/).filter(Boolean)
    const current = (note.phonemes || []).map(item => item.symbol).join(' ')
    if (symbols.join(' ') === current) return
    const noteId = note.id
    props.onPatchTrack(props.track.id, {
      notes: props.track.notes.map(item => item.id === noteId
        ? {
            ...item,
            phonemes: symbols.map((symbol, idx) => {
              const existing = item.phonemes?.[idx]
              return {
                symbol,
                start_ms: existing?.start_ms ?? idx * 80,
                duration_ms: existing?.duration_ms ?? 80,
                is_vowel: existing?.is_vowel ?? false,
                locked: true,
              }
            }),
          }
        : item),
    })
  }

  function resetAllPhonemes() {
    if (!props.track) return
    props.onPatchTrack(props.track.id, {
      notes: props.track.notes.map(item => ({ ...item, phonemes: [] })),
    })
    setLyricsNotice(t('Reset pronunciation to default for all notes.'))
  }

  useEffect(() => {
    setLyricScrollTop(0)
    if (lyricListRef.current) lyricListRef.current.scrollTop = 0
  }, [props.project.id, props.track?.id, sortedNotes.length])

  function lyricTokens(text: string): string[] {
    const source = text.replace(/\r/g, ' ').trim()
    if (!source) return []
    if (props.track?.language.toLowerCase().startsWith('en')) return source.split(/\s+/).filter(Boolean)
    const tokens: string[] = []
    let latin = ''
    const flushLatin = () => {
      if (latin) tokens.push(latin)
      latin = ''
    }
    for (const char of Array.from(source)) {
      if (/\s/u.test(char)) {
        flushLatin()
        continue
      }
      if (char === '-' || char === '_') {
        flushLatin()
        tokens.push(char)
        continue
      }
      if (/[\u3400-\u9fff]/u.test(char)) {
        flushLatin()
        tokens.push(char)
        continue
      }
      if (/[\p{Script=Latin}\p{Number}']/u.test(char)) {
        latin += char
        continue
      }
      flushLatin()
    }
    flushLatin()
    return tokens
  }

  function commitLyric(note: Note, value: string) {
    if (!props.track || value.trim() === note.lyric) return
    const noteId = note.id
    const lyric = value.trim()
    props.onPatchTrack(props.track.id, {
      notes: props.track.notes.map(item => item.id === noteId ? { ...item, lyric, phonemes: [] } : item),
    })
    setLyricsError('')
  }

  function applyBatchLyrics() {
    if (!props.track) return
    const tokens = lyricTokens(batchLyrics)
    if (!tokens.length) {
      setLyricsError(t('Paste lyrics before applying line-by-line correction.'))
      setLyricsNotice('')
      return
    }
    const syllabicTargets = sortedNotes.filter(note => note.lyric !== '-')
    const melismaticTargets = sortedNotes.filter(note => note.lyric === '-')
    const targets = [...syllabicTargets, ...melismaticTargets]
    if (!targets.length) return
    const targetIds = new Map(targets.map((note, index) => [note.id, index]))
    const trackId = props.track.id
    props.onPatchTrack(trackId, {
      notes: props.track.notes.map(note => {
        const targetIndex = targetIds.get(note.id)
        return targetIndex !== undefined && targetIndex < tokens.length
          ? { ...note, lyric: tokens[targetIndex] === '_' ? '' : tokens[targetIndex], phonemes: [] }
          : note
      }),
    })
    const discarded = Math.max(0, tokens.length - targets.length)
    setBatchLyrics('')
    setLyricsError('')
    setLyricsNotice(discarded
      ? (discarded === 1
        ? t('1 excess syllable discarded after using all syllabic and existing melismatic notes.')
        : t('{count} excess syllables discarded after using all syllabic and existing melismatic notes.', { count: discarded }))
      : '')
  }

  function updateClipLyric(clipId: string, index: number, patch: Partial<{ text: string; start: number; end: number }>) {
    if (!props.track) return
    const trackId = props.track.id
    let invalid = ''
    const clips = props.track.clips.map(clip => {
      if (clip.id !== clipId) return clip
      const words = (clip.transcribed_lyrics || []).map((word, wordIndex) => {
        if (wordIndex !== index) return word
        const next = { ...word, ...patch }
        if (!next.text.trim()) invalid = t('Lyric text cannot be empty.')
        if (!(next.end > next.start)) invalid = t('Lyric end must be after its start.')
        return next
      })
      return { ...clip, transcribed_lyrics: words }
    })
    if (invalid) {
      setLyricsError(invalid)
      return
    }
    props.onPatchTrack(trackId, { clips })
    setLyricsError('')
  }

  function deleteClipLyric(clipId: string, index: number) {
    if (!props.track) return
    props.onPatchTrack(props.track.id, {
      clips: props.track.clips.map(clip => clip.id === clipId ? {
        ...clip,
        transcribed_lyrics: (clip.transcribed_lyrics || []).filter((_word, wordIndex) => wordIndex !== index),
      } : clip),
    })
  }

  async function convertCorrectedClipToMidi(clipId: string) {
    if (!props.track) return
    const targetProject = props.project
    const targetProjectId = targetProject.id
    const targetTrackId = props.track.id
    const epoch = projectEpochRef.current
    const seq = ++actionSeqRef.current
    const txSeq = ++txSeqRef.current
    const isCurrent = () => mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch && actionSeqRef.current === seq
    const isCurrentTx = () => isCurrent() && txSeqRef.current === txSeq
    setBusy('corrected-vocal-midi')
    setLyricsError('')
    setLyricsNotice('')
    try {
      await flushOrSaveProject(targetProject, t('Please save the project before converting.'))
    } catch (error: any) {
      if (isCurrent()) {
        setLyricsError(error?.message || String(error))
        setBusy(null)
      }
      return
    }
    if (!isCurrentTx()) {
      if (isCurrent()) setBusy(null)
      return
    }
    props.beginTransaction?.()
    let txActive = true
    try {
      const result = await api.clipVocalToMidi(targetProjectId, targetTrackId, clipId)
      if (!isCurrentTx()) return
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        project.metadata = result.project.metadata
        const index = project.tracks.findIndex(item => item.id === result.track.id)
        if (index >= 0) project.tracks[index] = result.track
        else project.tracks.push(result.track)
      }, true)
      txActive = false
      props.endTransaction?.()
      const noteCount = Number(result.provenance.note_count || result.track.notes.length)
      const assigned = Number(result.provenance.assigned_word_count || 0)
      const source = String(result.provenance.lyric_source || '')
      setLyricsNotice(source === 'corrected_clip_words'
        ? (assigned === 1
          ? t('Created {count} editable notes from corrected clip words; 1 word assigned and phonemes will regenerate from the corrected lyrics.', { count: noteCount })
          : t('Created {count} editable notes from corrected clip words; {assigned} words assigned and phonemes will regenerate from the corrected lyrics.', { count: noteCount, assigned }))
        : t('Created {count} editable notes; corrected words were unavailable, so fresh ASR was used.', { count: noteCount }))
    } catch (error: any) {
      if (isCurrent()) setLyricsError(error?.message || String(error))
    } finally {
      if (txActive && projectEpochRef.current === epoch && txSeqRef.current === txSeq) props.endTransaction?.()
      if (isCurrent()) setBusy(null)
    }
  }

  async function addClipLyric(clipId: string, index: number) {
    if (!props.track) return
    const targetProjectId = props.project.id
    const targetTrackId = props.track.id
    const text = (await dawPrompt(t('New lyric word')))?.trim()
    if (!text) return
    if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || activeTrackIdRef.current !== targetTrackId) return
    const liveTrack = activeProjectRef.current.tracks.find(item => item.id === targetTrackId)
    if (!liveTrack) return
    props.onPatchTrack(liveTrack.id, {
      clips: liveTrack.clips.map(clip => {
        if (clip.id !== clipId) return clip
        const words = [...(clip.transcribed_lyrics || [])]
        const anchor = words[index]
        const start = anchor ? anchor.end + 0.02 : 0
        words.splice(index + 1, 0, { text, start, end: start + 0.3 })
        return { ...clip, transcribed_lyrics: words }
      }),
    })
  }

  function isDesktopLocalImport(file: File | DesktopLocalFile): file is DesktopLocalFile {
    return Boolean((file as DesktopLocalFile).desktop_local_file)
  }

  async function importClipFile(file: File | DesktopLocalFile) {
    const targetProject = props.project
    const targetProjectId = targetProject.id
    const epoch = projectEpochRef.current
    setError('')
    try {
      await flushOrSaveProject(targetProject, t('Please save the project before importing.'))
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const targetTrackId = isAudioTargetTrack(props.track) ? props.track?.id : undefined
      const imported = isDesktopLocalImport(file)
        ? await api.importDesktopAudioClip({ project_id: targetProjectId, path: file.path, start_ticks: props.playheadTicks, track_id: targetTrackId }, desktopSessionToken())
        : await importAudioClip(targetProjectId, file, props.playheadTicks, targetTrackId)
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      props.onSourceAudioChange(imported.clip.path, imported.clip.id)
    } catch (e: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setError(readableError(e))
    }
  }

  async function chooseClipImportFile() {
    if (!isDesktopWebView()) {
      clipInput.current?.click()
      return
    }
    const dialog = await openDesktopFileDialog({
      file_types: [t('Audio files (*.wav;*.mp3;*.flac;*.ogg;*.m4a;*.aac;*.aiff;*.aif;*.ape)')],
      allow_multiple: false,
    })
    const selected = dialog?.ok && !dialog.canceled ? dialog.path : ''
    if (!selected) {
      if (!dialog) clipInput.current?.click()
      return
    }
    await importClipFile({
      desktop_local_file: true,
      path: selected,
      name: selected.split(/[\\/]/).pop() || selected,
    })
  }

  const transcribedClips = props.track?.clips.filter(clip => (clip.transcribed_lyrics || []).length) || []
  const selectedVoice = voices.find(voice => voice.id === props.track?.voice_id) || voices.find(voice => voice.path === props.track?.reference_voice_path) || null
  const defaultFallbackVoice = props.track?.type === 'vocal' ? preferredDefaultVoiceForTrack(props.track, voices) : null

  useEffect(() => {
    setTrimStart(0)
    setTrimEnd(selectedVoice?.duration_seconds || 0)
  }, [selectedVoice?.id, selectedVoice?.duration_seconds])


  useEffect(() => {
    if (!presetLanguage && props.track?.language) setPresetLanguage(props.track.language)
  }, [presetLanguage, props.track?.language])

  const karaokeStyle = {
    font_size: 66,
    lane_spacing: 76,
    sung_color: '#ffb000',
    unsung_color: '#d9d9d9',
    aspect_ratio: '16:9',
    primary_color: '#151a2a',
    accent_color: '#58a6ff',
    background_theme: 'midnight',
    background_motion: true,
    show_title: true,
    show_brand: true,
    font_family: 'Noto Sans CJK SC',
    lyric_position: 'bottom',
    lyric_bold: true,
    outline_width: 4,
    shadow_depth: 1,
    letter_spacing: 1,
    lane_font_step: 5,
    background_effect: 'clean',
    visualizer: 'off',
    visualizer_color: '#58a6ff',
    visualizer_height: 140,
    visualizer_opacity: 0.55,
    visualizer_position: 'bottom',
    ...((props.project.metadata?.karaoke_style && typeof props.project.metadata.karaoke_style === 'object') ? props.project.metadata.karaoke_style : {}),
  }

  const coverPreviewStyle = Object.fromEntries(Object.entries(karaokeStyle).sort(([left], [right]) => left.localeCompare(right)))
  const coverPreviewSignature = JSON.stringify(coverPreviewStyle)

  function updateKaraokeStyle(patch: Record<string, unknown>) {
    const truthfulPatch = 'scene_template' in patch ? patch : { ...patch, scene_template: 'custom' }
    props.updateProject(project => {
      project.metadata = { ...(project.metadata || {}) }
      project.metadata.karaoke_style = { ...karaokeStyle, ...truthfulPatch }
    }, false)
  }

  const playbackLoop = (() => {
    const raw = props.project.metadata?.playback_loop
    if (!raw || typeof raw.start !== 'number' || typeof raw.end !== 'number' || raw.end <= raw.start) return null
    return { start: Math.round(raw.start), end: Math.round(raw.end) }
  })()
  const arrangementScoreRange = props.arrangementScoreSelection && props.arrangementScoreSelection.endTicks > props.arrangementScoreSelection.startTicks && props.arrangementScoreSelection.trackIds.length
    ? { start: props.arrangementScoreSelection.startTicks, end: props.arrangementScoreSelection.endTicks }
    : null
  const scoreExportRange = exportRangeMode === 'arrangement' && arrangementScoreRange ? arrangementScoreRange : exportRangeMode === 'loop' && playbackLoop ? playbackLoop : null
  const audioExportRange = exportRangeMode === 'loop' && playbackLoop ? playbackLoop : null
  const rangeAudioFormats = new Set(['wav', 'mp3', 'flac', 'ogg', 'stems', 'mid', 'ufdata'])
  const rangeForExportFormat = (fmt: string) => {
    if (!rangeAudioFormats.has(fmt)) return null
    return fmt === 'mid' || fmt === 'ufdata' ? scoreExportRange : audioExportRange
  }
  const scoreTrackParam = exportRangeMode === 'arrangement' && props.arrangementScoreSelection?.trackIds.length ? props.arrangementScoreSelection.trackIds.join(',') : undefined
  const videoClip = props.project.video_track?.clip || null

  function changeVideoFileType(value: 'mp4' | 'mov' | 'webm') {
    setVideoFileType(value)
    if (value === 'webm') {
      setVideoCodec('vp9')
      setVideoAudioCodec('opus')
    } else {
      setVideoCodec('h264')
      setVideoAudioCodec('aac')
    }
  }

  function videoExportParams() {
    const [width, height] = videoResolution === 'source' ? [undefined, undefined] : videoResolution.split('x').map(Number)
    return {
      range_mode: videoRangeMode,
      file_type: videoFileType,
      video_codec: videoCodec,
      audio_codec: videoAudioCodec,
      width,
      height,
      frame_rate: videoFrameRate === 'source' ? undefined : Number(videoFrameRate),
      video_bitrate: videoBitrate,
      audio_bitrate: videoAudioBitrate,
      use_source_codecs: useSourceCodecs,
    }
  }

  function exportVideoHref() {
    return api.exportVideoUrl(props.project.id, videoExportParams())
  }

  function desktopExportExtension(fmt: string) {
    if (fmt === 'video') return `.${videoFileType}`
    if (fmt === 'stems') return '.zip'
    return `.${fmt}`
  }

  function desktopExportFilename(fmt: string) {
    const stem = (props.project.title || 'bdf-studio').trim().replace(/[\\/:*?"<>|]+/g, '_') || 'bdf-studio'
    if (fmt === 'video') return `${stem}_video${desktopExportExtension(fmt)}`
    if (fmt === 'stems') return `${stem}_stems.zip`
    return `${stem}${desktopExportExtension(fmt)}`
  }

  function desktopExportFileTypes(fmt: string) {
    const extension = desktopExportExtension(fmt)
    const label = fmt === 'video' ? 'Video file' : fmt === 'stems' ? 'Stems archive' : `${fmt.toUpperCase()} file`
    return [`${label} (*${extension})`]
  }

  function exportParamsForFormat(fmt: string) {
    const range = rangeForExportFormat(fmt)
    return {
      ...(range ? { start_ticks: Math.round(range.start), end_ticks: Math.round(range.end) } : {}),
      ...(fmt === 'ufdata' ? { include_lyrics: ufdataIncludeLyrics, include_phonemes: ufdataIncludePhonemes, merge_tracks: ufdataMergeTracks } : {}),
      ...((fmt === 'mid' || fmt === 'ufdata') && scoreTrackParam ? { track_ids: scoreTrackParam } : {}),
    }
  }

  async function revealOutputPath(path: string) {
    const result = await revealDesktopPath(path)
    if (!result?.ok) setError(result?.error || t('Unable to reveal the file in the file manager'))
  }

  async function runDesktopExport(fmt: string) {
    const isVideo = fmt === 'video'
    const targetProjectId = props.project.id
    const seq = ++desktopExportSeqRef.current
    const browserUrl = isVideo ? exportVideoHref() : api.exportUrl(targetProjectId, fmt, rangeForExportFormat(fmt), exportParamsForFormat(fmt))
    setError('')
    if (!isDesktopWebView()) {
      setDesktopExportBusy(fmt)
      setExportProgressPhase('preparing')
      try {
        await flushOrSaveProject(props.project, t('Please save the project before exporting.'))
        if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || desktopExportSeqRef.current !== seq) return
        setExportProgressPhase('rendering')
        window.location.href = browserUrl
      } catch (exportError: any) {
        if (mountedRef.current && activeProjectIdRef.current === targetProjectId && desktopExportSeqRef.current === seq) {
          setError(readableError(exportError))
        }
      } finally {
        if (mountedRef.current && activeProjectIdRef.current === targetProjectId && desktopExportSeqRef.current === seq) {
          setDesktopExportBusy('')
          setExportProgressPhase('idle')
        }
      }
      return
    }
    const extension = desktopExportExtension(fmt)
    setDesktopExportBusy(fmt)
    setExportProgressPhase('preparing')
    setDesktopExportResult(null)
    try {
      await flushOrSaveProject(props.project, t('Please save the project before exporting.'))
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || desktopExportSeqRef.current !== seq) return
      const dialog = await saveDesktopFileDialog({
        save_filename: desktopExportFilename(fmt),
        file_types: desktopExportFileTypes(fmt),
      })
      if (!mountedRef.current || activeProjectIdRef.current !== targetProjectId || desktopExportSeqRef.current !== seq) return
      if (!dialog) {
        setExportProgressPhase('rendering')
        window.location.href = browserUrl
        return
      }
      if (!dialog.ok) {
        setError(dialog.error || t('Native save dialog failed'))
        return
      }
      if (dialog.canceled || !dialog.path) return
      let targetPath = dialog.path
      if (!targetPath.toLowerCase().endsWith(extension.toLowerCase())) targetPath += extension
      setExportProgressPhase('rendering')
      const result = await api.exportDesktopProject({
        project_id: targetProjectId,
        fmt,
        target_path: targetPath,
        ...(isVideo ? videoExportParams() : exportParamsForFormat(fmt)),
      }, desktopSessionToken())
      setExportProgressPhase('writing')
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && desktopExportSeqRef.current === seq) {
        setDesktopExportResult(result)
      }
    } catch (exportError: any) {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && desktopExportSeqRef.current === seq) {
        setError(readableError(exportError))
      }
    } finally {
      if (mountedRef.current && activeProjectIdRef.current === targetProjectId && desktopExportSeqRef.current === seq) {
        setDesktopExportBusy('')
        setExportProgressPhase('idle')
      }
    }
  }

  useEffect(() => {
    if (exportRangeMode === 'loop' && !playbackLoop) setExportRangeMode('full')
    if (exportRangeMode === 'arrangement' && !arrangementScoreRange) setExportRangeMode('full')
    if (videoRangeMode === 'loop' && !playbackLoop) setVideoRangeMode('video')
  }, [exportRangeMode, videoRangeMode, playbackLoop?.start, playbackLoop?.end, arrangementScoreRange?.start, arrangementScoreRange?.end])

  const [internalTab, setInternalTab] = useState<StudioDrawerTab>('voice')
  const currentTab = props.activeTab ?? internalTab

  useEffect(() => {
    if (currentTab !== 'export') return
    const requestId = ++coverPreviewRequestRef.current
    setCoverPreviewTimedOut(false)
    let timeoutHandle: number | null = null
    const timer = window.setTimeout(() => {
      setCoverPreviewBusy(true)
      setCoverPreviewError('')
      timeoutHandle = window.setTimeout(() => {
        if (coverPreviewRequestRef.current === requestId) setCoverPreviewTimedOut(true)
      }, 8000)
      api.lyricsCoverFrame(props.project.id, coverPreviewStyle)
        .then(blob => {
          if (coverPreviewRequestRef.current !== requestId) return
          setCoverPreviewTimedOut(false)
          setCoverPreviewUrl(URL.createObjectURL(blob))
        })
        .catch(previewError => {
          if (coverPreviewRequestRef.current !== requestId) return
          setCoverPreviewUrl('')
          setCoverPreviewError(readableError(previewError))
        })
        .finally(() => {
          if (timeoutHandle !== null) window.clearTimeout(timeoutHandle)
          if (coverPreviewRequestRef.current === requestId) setCoverPreviewBusy(false)
        })
    }, 520)
    return () => {
      window.clearTimeout(timer)
      if (timeoutHandle !== null) window.clearTimeout(timeoutHandle)
      coverPreviewRequestRef.current += 1
    }
  }, [currentTab, props.project.id, props.project.updated_at, coverPreviewSignature, coverPreviewRetryNonce])

  useEffect(() => {
    return () => {
      if (coverPreviewUrl) URL.revokeObjectURL(coverPreviewUrl)
    }
  }, [coverPreviewUrl])

  const setTab = (tab: StudioDrawerTab) => {
    setInternalTab(tab)
    props.onTabChange?.(tab)
  }

  const isGlobalTab = currentTab === 'library' || currentTab === 'jobs' || currentTab === 'export' || currentTab === 'system'
  const visibleTrackVoiceEngine = (() => {
    if (!props.track || props.track.type !== 'vocal') return 'diffsinger'
    const configuredEngine = props.track.vocal_engine || 'auto'
    const effectiveLang = (props.track.diffsinger_language || props.track.language || 'zh').toLowerCase()
    const readyVbs = dsVoicebanks.filter(vb => vb.ready)
    const diffsingerReadyForAuto = Boolean(readyVbs.length > 0 && dsVocoders.length > 0) || Boolean(props.diagnostics?.diffsinger?.ready)
    const soulxInstalled = Boolean(props.diagnostics?.fixture_mode || props.diagnostics?.models?.find(m => m.id === 'soulx_singer')?.status === 'ready')
    if (configuredEngine === 'diffsinger') return 'diffsinger'
    if (configuredEngine === 'soulx') return 'soulx'
    if (props.track.diffsinger_voicebank_id || diffsingerReadyForAuto || (['ja', 'jp', 'japanese'].includes(effectiveLang) && readyVbs.length > 0)) return 'diffsinger'
    return soulxInstalled ? 'soulx' : 'diffsinger'
  })()

  return (
    <aside className={`right-panel studio-drawer ${props.track?.type === 'vocal' ? 'vocal-track-panel' : 'no-vocal-track'}`}>
      <div className="studio-drawer-header">
        <div className="studio-drawer-title">
          <strong>{t('Studio Inspector')}</strong>
          {props.track && !isGlobalTab && <span className="studio-drawer-track">{props.track.name}</span>}
        </div>
        <div className="studio-drawer-header-actions">
          {props.onPopOutTab && (currentTab === 'system' || currentTab === 'jobs') && (
            <button
              type="button"
              className="studio-drawer-popout"
              aria-label={t('Pop out into standalone window')}
              title={t('Pop out into standalone window')}
              onClick={() => props.onPopOutTab!(currentTab === 'system' ? 'setup' : 'jobs')}
            >
              <ExternalLink size={13} aria-hidden="true" />
            </button>
          )}
          {props.onToggleDrawerPinned && (
            <button
              type="button"
              className={`studio-drawer-pin ${props.drawerPinned ? 'active' : ''}`}
              aria-pressed={Boolean(props.drawerPinned)}
              aria-label={props.drawerPinned ? t('Unpin drawer (auto-collapse when clicking canvas)') : t('Pin drawer open when editing')}
              title={props.drawerPinned ? t('Unpin drawer (auto-collapse when clicking canvas)') : t('Pin drawer open when editing')}
              onClick={props.onToggleDrawerPinned}
            >
              <Pin size={13} aria-hidden="true" />
            </button>
          )}
          {props.onClose && (
            <button type="button" className="studio-drawer-close" aria-label={t('Close studio drawer')} title={t('Close (Esc)')} onClick={props.onClose}>
              <X size={14} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
      <nav className="inspector-nav v2-drawer-tabs" role="tablist" aria-label={t('Inspector sections')}>
        {(['voice', 'lyrics', 'ai', 'library', 'jobs', 'export', 'system'] as const).map(tab => {
          const dotClass = tab === 'jobs'
            ? (hasActiveJobs ? 'is-running' : hasFailedJobs ? 'is-err' : '')
            : tab === 'system'
              ? (props.installState?.status === 'running' ? 'is-running' : props.vocalEngineReady === false ? 'is-warn' : '')
              : ''
          return (
            <button key={tab} type="button" role="tab" aria-selected={currentTab === tab} className={currentTab === tab ? 'active' : ''} onClick={() => setTab(tab)}>
              <span>
                {tab === 'voice'
                  ? t('Voice')
                  : tab === 'lyrics'
                    ? t('Lyrics')
                    : tab === 'ai'
                      ? t('AI')
                      : tab === 'library'
                        ? t('Library')
                        : tab === 'jobs'
                          ? t('Jobs')
                          : tab === 'export'
                            ? t('Export')
                            : t('Setup')}
              </span>
              {dotClass && <span className={`v2-tab-dot ${dotClass}`} aria-hidden="true" />}
            </button>
          )
        })}
      </nav>
      <div className="studio-drawer-body">
      {currentTab === 'voice' && (
      <div className="inspector-tab-shell">
      <div className="inspector-tab-scroll">
      <section id="inspector-voice" className="side-section inspector-group">
        <div className="panel-title">{t('Singer & Voice')}</div>
        {props.track?.type === 'vocal' ? (
          <>
            <label className="field-label">{t('Reference singer')}
              <DawSelect
                compact
                className="voice-select-wrap"
                selectClassName="voice-select"
                ariaLabel={t('Reference voice')}
                value={selectedVoice?.id || ''}
                onChange={value => assignVoice(value)}
                options={[
                  {
                    value: '',
                    label: defaultFallbackVoice
                      ? t('Auto (Default: {name})', { name: localizedBuiltInVoiceName(defaultFallbackVoice, locale) })
                      : t('No reference assigned'),
                  },
                  ...voices.map(voice => ({
                    value: voice.id,
                    label: `${localizedBuiltInVoiceName(voice, locale)} (${voice.duration_seconds.toFixed(1)}s)`,
                  })),
                ]}
              />
            </label>
            <input ref={referenceInput} hidden type="file" accept="audio/*" onChange={e => { const file = e.target.files?.[0]; if (file) uploadReference(file); e.target.value = '' }} />
            <div className="voice-actions">
              <button type="button" onClick={() => referenceInput.current?.click()}>{t('Upload reference')}</button>
              {selectedVoice && selectedVoice.origin !== 'premade-open-demo' && (
                <>
                  <button type="button" onClick={renameSelectedVoice}>{t('Rename')}</button>
                  <button type="button" className="danger" onClick={deleteSelectedVoice}>{t('Delete')}</button>
                </>
              )}
            </div>
            {selectedVoice && (
              <div className="voice-quality">
                <DawAudioPlayer preload="metadata" fallbackDurationSeconds={selectedVoice.duration_seconds} src={voiceAudioUrl(selectedVoice.id) || undefined} ariaLabel={t('Reference voice preview')} />
                <div className="voice-metrics mono">
                  <span>{formatConsistentAudioDuration(selectedVoice.duration_seconds)}</span>
                  <span>{(selectedVoice.sample_rate / 1000).toFixed(1)} kHz</span>
                  <span>{selectedVoice.rms_dbfs.toFixed(1)} dBFS</span>
                </div>
                {(() => {
                  const comfort = pitchComfortBand(selectedVoice)
                  if (!comfort) return null
                  return (
                    <div className="voice-metrics">
                      {t('Comfort range: {low}–{high} (center {med})', {
                        low: midiToNoteLabel(comfort.lowMidi),
                        high: midiToNoteLabel(comfort.highMidi),
                        med: midiToNoteLabel(comfort.medianMidi),
                      })}
                    </div>
                  )
                })()}
                {selectedVoice.quality_warnings.map((warning, index) => <div key={index} className="voice-warning">{warning}</div>)}
                <div className="voice-trim-row">
                  <label>{t('Start')}
                    <span className="bdf-unit-input">
                      <DraftNumberInput min={0} max={Math.max(0, selectedVoice.duration_seconds)} value={trimStart} onCommit={setTrimStart} />
                      <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                    </span>
                  </label>
                  <label>{t('End')}
                    <span className="bdf-unit-input">
                      <DraftNumberInput min={0} max={Math.max(0, selectedVoice.duration_seconds)} value={trimEnd} onCommit={setTrimEnd} />
                      <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                    </span>
                  </label>
                  <button type="button" disabled={trimEnd <= trimStart || trimEnd - trimStart <= 0.05} onClick={trimSelectedVoice}>{t('Trim copy')}</button>
                </div>
              </div>
            )}

            <div className="inspector-divider" />

            <div className="inspector-subblock">
              <div className="inspector-subhead">{t('Language & Pitch')}</div>
              <label className="field-label">{t('Language')}
                <DawSelect
                  compact
                  ariaLabel={t('Track language')}
                  value={props.track.language}
                  onChange={value => props.onPatchTrack(props.track!.id, { language: value })}
                  options={[
                    { value: 'zh', label: t('Mandarin') },
                    { value: 'en', label: t('English') },
                    { value: 'mixed', label: t('Mixed Mandarin/English') },
                    { value: 'mixed-yue', label: t('Mixed Cantonese/English') },
                    { value: 'yue', label: t('Cantonese') },
                    { value: 'ja', label: t('Japanese (DiffSinger)') },
                  ]}
                />
              </label>
              <label className="field-label">{t('Pitch control')}
                <DawSelect
                  compact
                  ariaLabel={t('Vocal pitch control mode')}
                  value={props.track.vocal_control_mode || 'auto'}
                  onChange={value => patchUnison(track => { track.vocal_control_mode = value as 'auto' | 'score' | 'melody' })}
                  options={[
                    { value: 'auto', label: t('Auto (Score + F0 edits)') },
                    { value: 'score', label: t('Score (Natural singing)') },
                    { value: 'melody', label: t('Melody (Follow pitch curve)') },
                  ]}
                />
              </label>
              {(() => {
                const activeNotes = (() => {
                  const disabledClips = new Set((props.track.vocal_clips || []).filter(clip => clip.disabled).map(clip => clip.id))
                  return (props.track.notes || []).filter(note => !note.clip_id || !disabledClips.has(note.clip_id))
                })()
                const activeVoice = selectedVoice || defaultFallbackVoice
                const pitchShift = props.track.vocal_pitch_shift ?? 0
                const pitchFit = analyzeTrackPitchFit(activeNotes, activeVoice, pitchShift)
                return (
                  <div className="inspector-pitch-group">
                    <label className="unison-slider">
                      <span>{t('Vocal pitch shift')}</span>
                      <span className="mono">{pitchShift > 0 ? `+${pitchShift}` : pitchShift} {t('st')}</span>
                    </label>
                    <DawSlider
                      ariaLabel={t('Vocal pitch shift')}
                      min={-12}
                      max={12}
                      step={1}
                      defaultValue={0}
                      bipolar
                      value={pitchShift}
                      showValue={false}
                      onChange={value => patchUnison(track => {
                        const rounded = Math.round(value)
                        track.vocal_pitch_shift = rounded
                        if (rounded !== 0) track.vocal_auto_shift = false
                      })}
                    />
                    <div className="transpose-row">
                      <span>{t('Transpose notes')}</span>
                      <div className="transpose-btns">
                        <button type="button" onClick={() => transposeNotes(-12)}>-12</button>
                        <button type="button" onClick={() => transposeNotes(-1)}>-1</button>
                        <button type="button" onClick={() => transposeNotes(1)}>+1</button>
                        <button type="button" onClick={() => transposeNotes(12)}>+12</button>
                      </div>
                    </div>
                    <DawCheckbox
                      className="unison-toggle"
                      checked={Boolean(props.track.vocal_auto_shift)}
                      onChange={checked => patchUnison(track => {
                        track.vocal_auto_shift = checked
                        if (checked) track.vocal_pitch_shift = 0
                      })}
                      label={t('Auto-shift to singer comfort range')}
                    />
                    {pitchFit && (
                      <div className={`vocal-pitch-fit-inline ${pitchFit.outOfRangeCount > 0 ? 'is-warn' : 'is-ok'}`}>
                        <span>
                          {pitchFit.outOfRangeCount > 0
                            ? t('{count}/{total} notes sit outside singer range ({low}–{high}). Suggested shift: {shift} st.', {
                                count: pitchFit.outOfRangeCount,
                                total: pitchFit.totalNotes,
                                low: midiToNoteLabel(pitchFit.band.lowMidi),
                                high: midiToNoteLabel(pitchFit.band.highMidi),
                                shift: pitchFit.recommendedShift > 0 ? `+${pitchFit.recommendedShift}` : pitchFit.recommendedShift,
                              })
                            : t('Melody fits inside singer comfort range ({low}–{high}).', {
                                low: midiToNoteLabel(pitchFit.band.lowMidi),
                                high: midiToNoteLabel(pitchFit.band.highMidi),
                              })}
                        </span>
                        {pitchFit.outOfRangeCount > 0 && pitchFit.recommendedShift !== pitchShift && (
                          <button
                            type="button"
                            className="wide-action secondary"
                            onClick={() => patchUnison(track => {
                              track.vocal_pitch_shift = pitchFit.recommendedShift
                              track.vocal_auto_shift = false
                            })}
                          >
                            {t('Apply suggested shift ({shift} st)', {
                              shift: pitchFit.recommendedShift > 0 ? `+${pitchFit.recommendedShift}` : pitchFit.recommendedShift,
                            })}
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )
              })()}
            </div>

            <div className="inspector-divider" />

            <section className="unison-panel" aria-label={t('Vocal unison controls')}>
              <DawCheckbox
                className="unison-toggle"
                checked={Boolean(props.track.unison_enabled)}
                onChange={checked => setUnisonEnabled(checked)}
                label={t('Unison voices')}
              />
              {props.track.unison_enabled && (
                <div className="unison-expanded-body">
                  <label className="unison-slider">
                    <span>{t('Offset')}</span>
                    <span className="mono">{(props.track.unison_offset_ms ?? 12).toFixed(0)} ms</span>
                  </label>
                  <DawSlider ariaLabel={t('Unison offset')} min={0} max={50} step={1} defaultValue={12} value={props.track.unison_offset_ms ?? 12} showValue={false} onChange={value => patchUnison(track => { track.unison_offset_ms = value })} />
                  <label className="unison-slider">
                    <span>{t('Spread')}</span>
                    <span className="mono">{Math.round((props.track.unison_spread ?? 0.5) * 100)}%</span>
                  </label>
                  <DawSlider ariaLabel={t('Unison spread')} min={0} max={1} step={0.01} defaultValue={0.5} value={props.track.unison_spread ?? 0.5} showValue={false} onChange={value => patchUnison(track => { track.unison_spread = value })} />
                  {(props.track.unison_voices || []).map((voice, index) => (
                    <div className="unison-voice-row" key={voice.id}>
                      <DawSelect
                        compact
                        ariaLabel={t('Unison voice {index}', { index: index + 1 })}
                        value={voice.voice_id}
                        onChange={value => assignUnisonVoice(voice.id, value)}
                        options={[
                          ...(!voices.some(item => item.id === voice.voice_id) ? [{ value: voice.voice_id, label: t('Project reference') }] : []),
                          ...voices.map(item => ({ value: item.id, label: localizedBuiltInVoiceName(item, locale) })),
                        ]}
                      />
                      <DawSlider ariaLabel={t('Unison voice {index} gain', { index: index + 1 })} title={t('Gain {gain}', { gain: voice.gain.toFixed(2) })} min={0} max={2} step={0.01} defaultValue={1} value={voice.gain} showValue={false} onChange={value => patchUnisonVoice(voice.id, { gain: value })} />
                      <button type="button" title={t('Move voice up')} disabled={index === 0} onClick={() => moveUnisonVoice(voice.id, -1)}><ArrowUp size={11} aria-hidden="true" /></button>
                      <button type="button" title={t('Move voice down')} disabled={index === (props.track!.unison_voices || []).length - 1} onClick={() => moveUnisonVoice(voice.id, 1)}><ArrowDown size={11} aria-hidden="true" /></button>
                      <button type="button" className="icon-duplicate" aria-label={t('Duplicate voice')} title={t('Duplicate voice')} disabled={(props.track!.unison_voices || []).length >= 8} onClick={() => duplicateUnisonVoice(voice.id)}><Copy size={11} aria-hidden="true" /></button>
                      <button type="button" title={t('Delete voice')} onClick={() => deleteUnisonVoice(voice.id)}><X size={11} aria-hidden="true" /></button>
                    </div>
                  ))}
                  <button type="button" className="wide-action secondary" disabled={(props.track.unison_voices || []).length >= 8} onClick={addUnisonVoice}>{t('Add unison voice')}</button>

                  <DawDisclosure className="unison-preset-library unison-presets-disclosure" summary={t('Local unison presets ({count})', { count: unisonPresets.length })}>
                    <div className="unison-preset-save-grid">
                      <input aria-label={t('Unison preset name')} placeholder={t('Preset name')} value={presetName} onChange={event => setPresetName(event.target.value)} />
                      <input aria-label={t('Unison preset tags')} placeholder={t('Tags (comma-separated)')} value={presetTags} onChange={event => setPresetTags(event.target.value)} />
                      <DawSelect
                        compact
                        ariaLabel={t('Unison preset language')}
                        value={presetLanguage || props.track.language || 'zh'}
                        onChange={setPresetLanguage}
                        options={[
                          { value: 'zh', label: t('Mandarin') },
                          { value: 'en', label: t('English') },
                          { value: 'mixed', label: t('Mixed Mandarin/English') },
                          { value: 'mixed-yue', label: t('Mixed Cantonese/English') },
                          { value: 'yue', label: t('Cantonese') },
                          { value: 'ja', label: t('Japanese (DiffSinger)') },
                        ]}
                      />
                      <button type="button" className="unison-preset-save" disabled={!presetName.trim()} onClick={() => void saveCurrentUnisonPreset()}>{t('Save preset')}</button>
                    </div>
                    {presetError && <div className="inline-error unison-preset-error" role="alert">{formatRuntimeMessage(presetError, locale)}</div>}
                    {presetMessage && <div className="batch-lyric-warning unison-preset-message">{formatRuntimeMessage(presetMessage, locale)}</div>}
                    <div className="unison-preset-list">
                      {unisonPresets.map(preset => (
                        <div className="unison-preset-row" key={preset.id}>
                          <div className="unison-preset-meta">
                            <strong>{preset.name}</strong>
                            <span>{t('{count} voices', { count: preset.voices.length })} {preset.offset_ms.toFixed(0)}ms {Math.round(preset.spread * 100)}%</span>
                          </div>
                          <button type="button" onClick={() => void applySavedUnisonPreset(preset.id)}>{t('Apply')}</button>
                          <button type="button" onClick={() => void renameSavedUnisonPreset(preset)}>{t('Rename')}</button>
                          <button type="button" className="danger" onClick={() => void deleteSavedUnisonPreset(preset)}>{t('Delete')}</button>
                        </div>
                      ))}
                      {!unisonPresets.length && <div className="unison-hint">{t('No saved presets yet.')}</div>}
                    </div>
                  </DawDisclosure>
                </div>
              )}
            </section>

            <div className="inspector-divider" />

            <div className="inspector-subblock">
              <div className="inspector-subhead">{t('Synthesis Engine')}</div>
              <label className="field-label">{t('Vocal engine')}
                <DawSelect
                  compact
                  ariaLabel={t('Vocal synthesis engine')}
                  value={props.track.vocal_engine || 'auto'}
                  onChange={value => props.onPatchTrack(props.track!.id, { vocal_engine: value as 'auto' | 'soulx' | 'diffsinger' })}
                  options={[
                    { value: 'auto', label: t('Auto (DiffSinger preferred)') },
                    { value: 'diffsinger', label: t('DiffSinger (ONNX)') },
                    { value: 'soulx', label: t('SoulX-Singer (Zero-shot)') },
                  ]}
                />
              </label>
              {(() => {
                const configuredEngine = props.track!.vocal_engine || 'auto'
                const effectiveLang = (props.track!.diffsinger_language || props.track!.language || 'zh').toLowerCase()
                const readyVbs = dsVoicebanks.filter(vb => vb.ready)
                const effectiveEngine = visibleTrackVoiceEngine
                const selectedVb = dsVoicebanks.find(vb => vb.id === (props.track!.diffsinger_voicebank_id || ''))
                  || readyVbs.find(vb => vb.languages.some(l => l === effectiveLang || l.startsWith(effectiveLang.split('-')[0])))
                  || readyVbs[0]
                const caps = (selectedVb?.variance_capabilities || {}) as Record<string, any>
                const maxDepth = Math.max(0.05, Math.min(1, Number(caps.use_variable_depth ? (caps.max_depth || 1) : 1)))
                const currentSteps = Math.max(1, Math.min(200, Math.round(props.track!.diffsinger_steps ?? 20)))
                const currentDepth = Math.max(0.01, Math.min(maxDepth, Number(props.track!.diffsinger_depth ?? maxDepth)))
                const showDsControls = effectiveEngine === 'diffsinger' || configuredEngine === 'diffsinger'
                const speakers = selectedVb?.speakers || []
                const rawSpeakerMix = props.track!.diffsinger_speaker_mix || {}
                const displaySpeakerMix = speakers.length >= 2 ? normalizeSpeakerMix(speakers, rawSpeakerMix) : {}
                const patchSpeakerMix = (raw: Record<string, number>) => {
                  if (speakers.length < 2) return
                  props.onPatchTrack(props.track!.id, { diffsinger_speaker_mix: normalizeSpeakerMix(speakers, raw) })
                }
                return (
                  <div className="inspector-engine-fields">
                    <input
                      ref={dsArchiveInput}
                      hidden
                      type="file"
                      accept=".zip,.ouvb,.oudep"
                      onChange={event => {
                        const file = event.target.files?.[0]
                        if (file) void importDiffSingerPackage(file)
                        event.target.value = ''
                      }}
                    />
                    {showDsControls && (
                      <>
                        <label className="field-label">{t('Voicebank')}
                          <DawSelect
                            compact
                            ariaLabel={t('DiffSinger voicebank')}
                            value={props.track!.diffsinger_voicebank_id || ''}
                            onChange={value => props.onPatchTrack(props.track!.id, { diffsinger_voicebank_id: value, diffsinger_speaker_mix: {} })}
                            options={[
                              {
                                value: '',
                                label: selectedVb
                                  ? t('Auto ({name})', { name: selectedVb.name })
                                  : t('No DiffSinger voicebank installed'),
                              },
                              ...dsVoicebanks.map(vb => ({
                                value: vb.id,
                                label: `${vb.name} (${vb.languages.join(', ')})`,
                              })),
                            ]}
                          />
                        </label>
                        <label className="field-label">{t('Vocoder')}
                          <DawSelect
                            compact
                            ariaLabel={t('DiffSinger vocoder')}
                            value={props.track!.diffsinger_vocoder_id || ''}
                            onChange={value => props.onPatchTrack(props.track!.id, { diffsinger_vocoder_id: value })}
                            options={[
                              { value: '', label: t('Auto (Bundled or compatible)') },
                              ...dsVocoders.map(voc => ({
                                value: voc.id,
                                label: `${voc.name} (${Math.round(voc.mel_spec.sample_rate / 1000)} kHz)`,
                              })),
                            ]}
                          />
                        </label>
                        <div className="field-label">
                          <span>{t('Render quality preset')}</span>
                          <div className="bdf-segmented" role="group" aria-label={t('DiffSinger quality preset')}>
                            {[
                              { id: 'draft', steps: 8, label: t('Draft (8)') },
                              { id: 'balanced', steps: 12, label: t('Balanced (12)') },
                              { id: 'hq', steps: 20, label: t('HQ (20)') },
                            ].map(preset => (
                              <button
                                key={preset.id}
                                type="button"
                                className={`bdf-segmented-item ${currentSteps === preset.steps ? 'active' : ''}`}
                                onClick={() => props.onPatchTrack(props.track!.id, { diffsinger_steps: preset.steps })}
                              >
                                {preset.label}
                              </button>
                            ))}
                          </div>
                        </div>
                        <label className="unison-slider">
                          <span>{t('Diffusion steps')}</span>
                          <span className="mono">{currentSteps}</span>
                        </label>
                        <DawSlider
                          ariaLabel={t('DiffSinger steps')}
                          min={1}
                          max={200}
                          step={1}
                          defaultValue={20}
                          value={currentSteps}
                          showValue={false}
                          onChange={value => props.onPatchTrack(props.track!.id, { diffsinger_steps: Math.round(value) })}
                        />
                        <label className="unison-slider">
                          <span>{t('Depth')}</span>
                          <span className="mono">{Math.round(currentDepth * 100)}%</span>
                        </label>
                        <DawSlider
                          ariaLabel={t('DiffSinger depth')}
                          min={0.05}
                          max={maxDepth}
                          step={0.05}
                          defaultValue={Math.min(1, maxDepth)}
                          value={currentDepth}
                          showValue={false}
                          onChange={value => props.onPatchTrack(props.track!.id, { diffsinger_depth: Number(value.toFixed(2)) })}
                        />
                        {effectiveEngine === 'diffsinger' && speakers.length >= 2 && (
                          <div className="ds-voicemix-box">
                            <div className="ds-voicemix-header">
                              <span className="field-label">{t('VoiceMix')}</span>
                              <div className="ds-voicemix-actions">
                                <button
                                  type="button"
                                  className="tiny-button"
                                  onClick={() => {
                                    const eq: Record<string, number> = {}
                                    for (const spk of speakers) eq[spk] = 1 / speakers.length
                                    patchSpeakerMix(eq)
                                  }}
                                >
                                  {t('Equal')}
                                </button>
                                <button
                                  type="button"
                                  className="tiny-button"
                                  onClick={() => props.onPatchTrack(props.track!.id, { diffsinger_speaker_mix: {} })}
                                >
                                  {t('Reset')}
                                </button>
                              </div>
                            </div>
                            {speakers.map(speaker => {
                              const weight = displaySpeakerMix[speaker] ?? 0
                              const pct = Math.round(weight * 100)
                              return (
                                <div key={speaker} className="ds-voicemix-row">
                                  <div className="ds-voicemix-meta">
                                    <span>{speaker}</span>
                                    <span className="mono">{pct}%</span>
                                    <button
                                      type="button"
                                      className="tiny-button"
                                      onClick={() => props.onPatchTrack(props.track!.id, { diffsinger_speaker_mix: { [speaker]: 1 } })}
                                    >
                                      {t('Solo')}
                                    </button>
                                  </div>
                                  <DawSlider
                                    ariaLabel={`${t('VoiceMix')} ${speaker}`}
                                    min={0}
                                    max={100}
                                    step={1}
                                    value={pct}
                                    showValue={false}
                                    onChange={value => {
                                      const next = { ...displaySpeakerMix, [speaker]: Math.max(0, Math.round(value)) / 100 }
                                      const sum = speakers.reduce((acc, s) => acc + Math.max(0, Number(next[s] || 0)), 0)
                                      patchSpeakerMix(sum > 1e-6 ? next : { [speaker]: 1 })
                                    }}
                                  />
                                </div>
                              )
                            })}
                          </div>
                        )}
                      </>
                    )}
                    <div className="voice-actions ds-voice-actions">
                      <button
                        type="button"
                        disabled={dsBusy === 'import'}
                        onClick={() => dsArchiveInput.current?.click()}
                      >
                        {t('Import package')}
                      </button>
                      {showDsControls && (
                        <>
                          <button
                            type="button"
                            disabled={!props.track!.notes.length || dsBusy === 'predict'}
                            onClick={() => void predictDiffSingerAiPitch()}
                          >
                            {dsBusy === 'predict' ? t('Predicting…') : t('Predict AI Pitch')}
                          </button>
                          <button
                            type="button"
                            disabled={!props.track!.notes.length || dsBusy === 'bake'}
                            onClick={() => void bakeDiffSingerAiPitch()}
                          >
                            {dsBusy === 'bake' ? t('Baking…') : t('Bake AI Pitch')}
                          </button>
                        </>
                      )}
                    </div>
                    <button
                      type="button"
                      className="inspector-link-row-btn"
                      onClick={() => setTab('system')}
                    >
                      <span>{t('Download more voicebanks in Setup')}</span>
                      <ChevronRight size={13} aria-hidden="true" />
                    </button>
                    {dsNotice && <div className="batch-lyric-warning">{dsNotice}</div>}
                  </div>
                )
              })()}
            </div>

            <div className="inspector-divider" />

            <DawDisclosure className="inspector-svc-disclosure" summary={t('Voice Conversion (SVC)')}>
              <div className="inspector-svc-body">
                <div className="path-readout">{sourceAudio ? sourceAudio.split(/[\\/]/).pop() : (usesSelectedVocalRender ? t('Selected vocal render') : t('No source audio selected'))}</div>
                <div className="svc-transpose-row">
                  <label className="field-label">{t('SVC pitch mapping')}
                    <DawSelect
                      compact
                      ariaLabel={t('SVC key and transposition')}
                      value={svcTransposeMode}
                      onChange={value => setSvcTransposeMode(value as 'preserve' | 'auto' | 'manual')}
                      options={[
                        { value: 'preserve', label: t('Preserve source key') },
                        { value: 'auto', label: t('Auto-match reference voice') },
                        { value: 'manual', label: t('Manual semitone shift') },
                      ]}
                    />
                  </label>
                  {svcTransposeMode === 'manual' && (
                    <label className="field-label svc-semitone-field">{t('Shift')}
                      <span className="bdf-unit-input">
                        <DraftNumberInput min={-24} max={24} integer value={Number(svcPitchShift) || 0} onCommit={val => setSvcPitchShift(String(val))} />
                        <span className="bdf-unit-suffix" aria-hidden="true">{t('st')}</span>
                      </span>
                    </label>
                  )}
                </div>
                <button
                  type="button"
                  disabled={!effectiveSourceAudio || !props.track?.reference_voice_path || selectedVocalRenderBlocked || busy === 'svc'}
                  className="wide-action secondary"
                  title={!effectiveSourceAudio
                    ? t('Upload a source audio clip or render the selected vocal track first')
                    : !props.track?.reference_voice_path
                      ? t('Upload a reference voice before SVC conversion')
                      : selectedVocalRenderBlocked
                        ? t('Selected vocal render is stale; render it first')
                        : t('Convert vocal timbre using SoulX-Singer SVC')}
                  onClick={() => {
                    if (!props.track?.reference_voice_path || !effectiveSourceAudio) {
                      setError(t('Select a vocal track with an uploaded reference voice before SVC conversion'))
                      return
                    }
                    void run('svc', () => api.svc(props.project.id, effectiveSourceAudio, props.track!.reference_voice_path!, vocal2bgmClip?.id, { pitchShift: svcTransposeMode === 'manual' ? Math.max(-24, Math.min(24, Math.round(Number(svcPitchShift) || 0))) : 0, autoShift: svcTransposeMode === 'auto' }))
                  }}
                >
                  {t('Run SVC conversion')}
                </button>
              </div>
            </DawDisclosure>

            <div className="vocal-polish-row">
              <button
                type="button"
                className="wide-action secondary"
                disabled={busy === 'polish'}
                onClick={() => void applyVocalPolishChain()}
              >
                {busy === 'polish' ? t('Applying Polish…') : t('Apply Vocal Polish FX')}
              </button>
              {polishNotice && <div className="batch-lyric-warning">{polishNotice}</div>}
            </div>

            {staleRender && (
              <div className="stale-render-warning">
                {independentVocalFresh || independentVocalGenerationFresh
                  ? t('Track score changed; playback uses updated clip renders.')
                  : t('Score or voice changed since last render.')}
              </div>
            )}
            {props.vocalEngineReady === false && (
              <button
                type="button"
                className="v2-track-job-status is-warn"
                onClick={() => setTab('system')}
              >
                {t('No vocal engine installed — click to install DiffSinger in Setup')}
              </button>
            )}
            {selectedTrackVocalJob && (selectedTrackVocalJob.status === 'queued' || selectedTrackVocalJob.status === 'running') && (
              <div className="v2-track-job-status is-running" aria-label={t('Active render job')}>
                <div className="v2-track-job-row">
                  <span>
                    {selectedTrackVocalJob.status === 'queued'
                      ? t('Vocal render queued ({percent}%)…', { percent: Math.round(selectedTrackVocalJob.progress * 100) })
                      : t('Rendering vocal ({percent}%)…', { percent: Math.round(selectedTrackVocalJob.progress * 100) })}
                  </span>
                </div>
                <div className="progress"><div style={{ width: `${Math.max(5, Math.round(selectedTrackVocalJob.progress * 100))}%` }} /></div>
              </div>
            )}
            {selectedTrackVocalJob?.status === 'failed' && (() => {
              const classified = classifyRenderFailure(selectedTrackVocalJob.error, { vocalEngineReady: props.vocalEngineReady })
              const actionTab = classified.actionKind === 'open_jobs' ? 'jobs' : 'system'
              const actionLabel = classified.actionKind === 'install_vocal'
                ? t('Install AI Vocal')
                : actionTab === 'system'
                  ? t('Open Setup')
                  : t('View Jobs')
              return (
                <div className="v2-track-job-status is-error">
                  <div className="v2-track-job-error-text">{t('Vocal render failed: {error}', { error: formatRuntimeMessage(selectedTrackVocalJob.error || selectedTrackVocalJob.message, locale) })}</div>
                  <div className="v2-track-job-actions">
                    <button type="button" onClick={() => setTab(actionTab)}>{actionLabel}</button>
                    <button
                      type="button"
                      className="v2-copy-inline-btn"
                      onClick={() => {
                        const raw = selectedTrackVocalJob.error || selectedTrackVocalJob.message
                        void copyTextToClipboard(raw).then(ok => {
                          if (!ok) return
                          const key = `vocal:${selectedTrackVocalJob.id}`
                          setCopiedErrorKey(key)
                          window.setTimeout(() => setCopiedErrorKey(cur => (cur === key ? '' : cur)), 1800)
                        })
                      }}
                    >
                      {copiedErrorKey === `vocal:${selectedTrackVocalJob.id}` ? <Check size={11} aria-hidden="true" /> : <Copy size={11} aria-hidden="true" />}
                      <span>{copiedErrorKey === `vocal:${selectedTrackVocalJob.id}` ? t('Copied') : t('Copy error')}</span>
                    </button>
                  </div>
                </div>
              )
            })()}
          </>
        ) : <div className="empty-state">{t('Select a vocal track')}</div>}
      </section>

      {props.track && props.track.type !== 'vocal' && (
        <section className="side-section track-context-section">
          <div className="panel-title">{props.track.type === 'midi' ? t('MIDI track') : props.track.type === 'ai_instrument' ? t('AI instrument track') : props.track.type === 'audio' ? t('Audio track') : t('Accompaniment track')}</div>
          <div className="track-context-card">
            <strong>{props.track.name}</strong>
            <span>{props.track.type === 'midi' || props.track.type === 'ai_instrument' ? t('{clips} MIDI clips, {notes} notes', { clips: (props.track.midi_clips || []).length, notes: (props.track.midi_clips || []).reduce((count, clip) => count + (clip.notes || []).length, 0) }) : t('{clips} audio clips', { clips: (props.track.clips || []).length })}</span>
          </div>
          {props.track.type === 'ai_instrument' && (
            <>
              {!props.track.instrument_unison_enabled && (
                <label className="field-label">{t('Open instrument')}
                  <DawSelect
                    compact
                    ariaLabel={t('Open instrument')}
                    value={props.track.instrument_name || 'violin'}
                    onChange={value => props.onPatchTrack(props.track!.id, { instrument_name: value } as Partial<Track>)}
                    options={instrumentOptions.map((instrument: any) => ({ value: instrument.name, label: instrument.name }))}
                  />
                </label>
              )}
              <section className="unison-panel instrument-unison-panel" aria-label={t('Instrument unison controls')}>
                <DawCheckbox
                  className="unison-toggle"
                  checked={Boolean(props.track.instrument_unison_enabled)}
                  onChange={checked => setInstrumentUnisonEnabled(checked)}
                  label={t('Unison instruments')}
                />
                {props.track.instrument_unison_enabled && (
                  <div className="unison-expanded-body">
                    <label className="unison-slider"><span>{t('Offset')}</span><span className="mono">{(props.track.instrument_unison_offset_ms ?? 12).toFixed(0)} ms</span></label>
                    <DawSlider ariaLabel={t('Instrument unison offset')} min={0} max={50} step={1} defaultValue={12} value={props.track.instrument_unison_offset_ms ?? 12} showValue={false} onChange={value => patchUnison(track => { track.instrument_unison_offset_ms = value })} />
                    <label className="unison-slider"><span>{t('Spread')}</span><span className="mono">{Math.round((props.track.instrument_unison_spread ?? 0.5) * 100)}%</span></label>
                    <DawSlider ariaLabel={t('Instrument unison spread')} min={0} max={1} step={0.01} defaultValue={0.5} value={props.track.instrument_unison_spread ?? 0.5} showValue={false} onChange={value => patchUnison(track => { track.instrument_unison_spread = value })} />
                    {(props.track.instrument_unison_layers || []).map((layer, index) => (
                      <div className="unison-voice-row" key={layer.id}>
                        <DawSelect
                          compact
                          ariaLabel={t('Instrument unison layer {index}', { index: index + 1 })}
                          value={layer.instrument_name}
                          onChange={value => patchInstrumentLayer(layer.id, { instrument_name: value })}
                          options={instrumentOptions.map((instrument: any) => ({ value: instrument.name, label: instrument.name }))}
                        />
                        <DawSlider ariaLabel={t('Instrument layer {index} gain', { index: index + 1 })} title={t('Gain {gain}', { gain: layer.gain.toFixed(2) })} min={0} max={2} step={0.01} defaultValue={1} value={layer.gain} showValue={false} onChange={value => patchInstrumentLayer(layer.id, { gain: value })} />
                        <button type="button" title={t('Move instrument up')} disabled={index === 0} onClick={() => moveInstrumentLayer(layer.id, -1)}><ArrowUp size={11} aria-hidden="true" /></button>
                        <button type="button" title={t('Move instrument down')} disabled={index === (props.track!.instrument_unison_layers || []).length - 1} onClick={() => moveInstrumentLayer(layer.id, 1)}><ArrowDown size={11} aria-hidden="true" /></button>
                        <button type="button" className="icon-duplicate" aria-label={t('Duplicate instrument layer {index}', { index: index + 1 })} title={t('Duplicate instrument')} disabled={(props.track!.instrument_unison_layers || []).length >= 8} onClick={() => duplicateInstrumentLayer(layer.id)}><Copy size={11} aria-hidden="true" /></button>
                        <button type="button" title={t('Delete instrument')} onClick={() => deleteInstrumentLayer(layer.id)}><X size={11} aria-hidden="true" /></button>
                      </div>
                    ))}
                    <button type="button" className="wide-action secondary" disabled={(props.track.instrument_unison_layers || []).length >= 8} onClick={addInstrumentUnisonLayer}>{t('Add unison instrument')}</button>
                    <DawDisclosure className="unison-presets-disclosure" summary={t('Instrument unison presets ({count})', { count: instrumentUnisonPresets.length })}>
                      <div className="unison-preset-save-grid instrument-preset-grid">
                        <input aria-label={t('Instrument unison preset name')} placeholder={t('Preset name')} value={presetName} onChange={event => setPresetName(event.target.value)} />
                        <input aria-label={t('Instrument unison preset tags')} placeholder={t('Tags (comma-separated)')} value={presetTags} onChange={event => setPresetTags(event.target.value)} />
                        <button type="button" className="unison-preset-save" disabled={!presetName.trim()} onClick={() => void saveCurrentInstrumentUnisonPreset()}>{t('Save preset')}</button>
                      </div>
                      {presetError && <div className="inline-error unison-preset-error" role="alert">{formatRuntimeMessage(presetError, locale)}</div>}
                      {presetMessage && <div className="batch-lyric-warning unison-preset-message">{formatRuntimeMessage(presetMessage, locale)}</div>}
                      <div className="unison-preset-list">
                        {instrumentUnisonPresets.map(preset => (
                          <div className="unison-preset-row" key={preset.id}>
                            <div className="unison-preset-meta">
                              <strong>{preset.name}</strong>
                              <span>{t('{count} instruments', { count: preset.layers.length })} {preset.offset_ms.toFixed(0)}ms</span>
                            </div>
                            <button type="button" onClick={() => void applySavedInstrumentUnisonPreset(preset.id)}>{t('Apply')}</button>
                            <button type="button" onClick={() => void renameSavedInstrumentUnisonPreset(preset)}>{t('Rename')}</button>
                            <button type="button" className="danger" onClick={() => void deleteSavedInstrumentUnisonPreset(preset)}>{t('Delete')}</button>
                          </div>
                        ))}
                      </div>
                    </DawDisclosure>
                  </div>
                )}
              </section>
              <button type="button" className="render-button" disabled={busy === 'instrument' || !(props.track.midi_clips || []).some(clip => !clip.disabled && (clip.notes || []).length)} onClick={renderInstrumentManually}>
                {busy === 'instrument' ? t('Rendering…') : t('Render instrument')}
              </button>
              {instrumentCatalog?.available === false && <div className="inline-error">{t('Backend unavailable: {error}', { error: instrumentCatalog.availability_error })}</div>}
            </>
          )}
        </section>
      )}
      </div>
      {props.track?.type === 'vocal' && (
        <div className="inspector-sticky-footer">
          <DawCheckbox
            className="auto-render-toggle"
            title={t('Automatically queue vocal render after edits settle')}
            checked={autoRender}
            onChange={setAutoRender}
            label={t('Auto render edits')}
          />
          <button type="button" disabled={!props.track.notes.length || busy === 'vocal'} className="render-button" onClick={renderVocalManually}>
            {busy === 'vocal' ? t('Rendering…') : t('Render vocal')}
          </button>
        </div>
      )}
      </div>
      )}

      {currentTab === 'lyrics' && (
      <div className="inspector-tab-shell inspector-lyrics-shell">
      {props.track?.type === 'vocal' && (
      <section className="side-section lyric-correction-section">
        <div className="panel-title-row">
          <div className="panel-title">{t('Lyric correction')}</div>
          {sortedNotes.length > 0 && (
            <span className="lyric-summary-badge">
              {missingLyrics === 0
                ? t('{notes} notes, lyrics complete', { notes: sortedNotes.length })
                : t('{notes} notes, {missing} missing', { notes: sortedNotes.length, missing: missingLyrics })}
            </span>
          )}
        </div>
        {props.track?.type === 'vocal' && sortedNotes.length ? (
          <>
            <textarea
              className="batch-lyrics-input"
              rows={2}
              value={batchLyrics}
              placeholder={t('Paste lyrics to fill notes in sequence')}
              title={t('Syllables fill notes in sequence; use - for sustained notes and _ for blank notes')}
              onChange={event => setBatchLyrics(event.target.value)}
            />
            <div className="lyric-toolbar-actions">
              <button type="button" className="wide-action secondary" onClick={applyBatchLyrics}>{t('Apply line lyrics')}</button>
              {hasCustomPhonemes && visibleTrackVoiceEngine !== 'soulx' && (
                <button type="button" className="lyric-reset-phonemes-btn" onClick={resetAllPhonemes}>{t('Reset pronunciation')}</button>
              )}
            </div>
            {visibleTrackVoiceEngine === 'soulx' && hasCustomPhonemes && (
              <div className="lyric-compat-notice">
                <span>{t('Current engine does not use custom split phonemes. Reset to restore default pronunciation.')}</span>
                <button type="button" className="lyric-reset-phonemes-btn" onClick={resetAllPhonemes}>{t('Reset pronunciation')}</button>
              </div>
            )}
            {lyricsError && <div className="inline-error">{lyricsError}</div>}
            {lyricsNotice && <div className="batch-lyric-warning">{lyricsNotice}</div>}
            <div className="lyric-table-header" aria-hidden="true">
              <span>#</span>
              <span>{t('Pos / Pitch')}</span>
              <span>{t('Lyric')}</span>
              <span>{t('Phonemes')}</span>
            </div>
            <div ref={lyricListRef} className="lyric-correction-list" onScroll={event => setLyricScrollTop((event.target as HTMLDivElement).scrollTop)}>
              <div style={{ height: sortedNotes.length * lyricRowHeight, position: 'relative' }}>
                <div className="lyric-correction-window" style={{ transform: `translateY(${lyricStart * lyricRowHeight}px)` }}>
                  {visibleLyricNotes.map((note, visibleIndex) => {
                    const index = lyricStart + visibleIndex
                    const bar = barForTick(props.project, note.start_ticks) + 1
                    const noteName = midiToNoteLabel(note.pitch)
                    const phonemeText = (note.phonemes || []).map(item => item.symbol).join(' ')
                    return (
                      <div key={`${note.id}:${note.lyric}:${phonemeText}`} className={`lyric-correction-row ${note.lyric.trim() ? '' : 'missing'}`}>
                        <span className="lyric-index mono">{index + 1}</span>
                        <span className="lyric-position mono" title={`${ticksToSeconds(props.project, note.start_ticks).toFixed(2)}s`}>B{bar} {noteName}</span>
                        <input
                          className="lyric-cell-input"
                          aria-label={t('Note {index} lyric', { index: index + 1 })}
                          defaultValue={note.lyric}
                          placeholder={t('missing')}
                          onBlur={event => commitLyric(note, event.target.value)}
                          onKeyDown={event => { if (!isImeComposing(event) && event.key === 'Enter') (event.target as HTMLInputElement).blur() }}
                        />
                        <input
                          className="lyric-phoneme-input mono"
                          aria-label={t('Note {index} phonemes', { index: index + 1 })}
                          defaultValue={phonemeText}
                          placeholder="—"
                          title={t('Click to edit phonemes')}
                          onBlur={event => commitPhonemes(note, event.target.value)}
                          onKeyDown={event => { if (!isImeComposing(event) && event.key === 'Enter') (event.target as HTMLInputElement).blur() }}
                        />
                      </div>
                    )
                  })}
                </div>
              </div>
            </div>
          </>
        ) : <div className="empty-state">{t('Select a vocal track with notes')}</div>}
      </section>
      )}

      {transcribedClips.length > 0 && (
        <section className="side-section clip-lyrics-section">
          <div className="panel-title">{t('SVC clip lyrics')}</div>
          {lyricsError && <div className="inline-error">{lyricsError}</div>}
          {lyricsNotice && <div className="batch-lyric-warning clip-lyrics-notice">{lyricsNotice}</div>}
          {transcribedClips.map(clip => (
            <div className="clip-lyrics-card" key={clip.id}>
              <div className="lyric-summary">{t('{count} lyric words ({label})', { count: clip.transcribed_lyrics!.length, label: clip.label || t('audio clip') })}</div>
              <button type="button" className="wide-action secondary corrected-vocal-midi" disabled={busy === 'corrected-vocal-midi'} title={t('Convert clip words and timings into editable vocal notes')} onClick={() => void convertCorrectedClipToMidi(clip.id)}>{busy === 'corrected-vocal-midi' ? t('Converting…') : t('Convert words to Vocal MIDI')}</button>
              <div className="clip-lyrics-list">
                {clip.transcribed_lyrics!.map((word, index) => (
                  <div className="clip-lyric-row" key={`${clip.id}:${index}:${word.text}:${word.start}:${word.end}`}>
                    <input className="clip-lyric-text" defaultValue={word.text} onBlur={event => { const trimmed = event.target.value.trim(); if (!trimmed) { event.currentTarget.value = word.text; setLyricsError(''); return } updateClipLyric(clip.id, index, { text: trimmed }) }} onKeyDown={event => { if (!isImeComposing(event) && event.key === 'Enter') (event.target as HTMLInputElement).blur() }} />
                    <span className="bdf-unit-input">
                      <DraftNumberInput className="clip-lyric-time" min={0} max={86400} value={word.start} format={val => String(Number(val.toFixed(2)))} onCommit={val => updateClipLyric(clip.id, index, { start: val })} />
                      <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                    </span>
                    <span className="bdf-unit-input">
                      <DraftNumberInput className="clip-lyric-time" min={0} max={86400} value={word.end} format={val => String(Number(val.toFixed(2)))} onCommit={val => updateClipLyric(clip.id, index, { end: val })} />
                      <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                    </span>
                    <button type="button" title={t('Add word after')} onClick={() => void addClipLyric(clip.id, index)}><Plus size={11} aria-hidden="true" /></button>
                    <button type="button" title={t('Delete word')} onClick={() => deleteClipLyric(clip.id, index)}><X size={11} aria-hidden="true" /></button>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </section>
      )}

      {props.track?.type !== 'vocal' && !transcribedClips.length && (
        <section className="side-section">
          <div className="panel-title">{t('Lyrics')}</div>
          <div className="empty-state">{t('Select a vocal track or transcribed clip to edit lyrics.')}</div>
        </section>
      )}
      </div>
      )}

      {currentTab === 'ai' && (
      <section id="inspector-ai" className="side-section inspector-ai-workshop">
        <div className="panel-title">{t('AI Music Workshop')}</div>

        {!musicEngineReady && (
          <div className="inspector-missing-model-banner" role="status">
            <AlertTriangle size={13} aria-hidden="true" />
            <span>{t('ACE-Step 1.5 music engine is not installed yet.')}</span>
            <button type="button" className="inspector-banner-action" onClick={() => setTab('system')}>{t('Open Setup')}</button>
          </div>
        )}

        <div className="ai-source-bar">
          <input ref={audioInput} hidden type="file" accept="audio/*" onChange={e => e.target.files?.[0] && uploadSource(e.target.files[0])} />
          <input ref={clipInput} hidden type="file" accept="audio/*,.wav,.mp3,.flac,.ogg,.aiff,.aif,.ape" onChange={e => { const file = e.target.files?.[0]; if (file) void importClipFile(file); e.target.value = '' }} />
          <div className="ai-source-actions">
            <button type="button" onClick={() => audioInput.current?.click()}>{t('Upload source')}</button>
            <button type="button" onClick={() => void chooseClipImportFile()}>{t('Import to playhead')}</button>
          </div>
          <div className="path-readout">
            {sourceAudio
              ? sourceAudio.split(/[\\/]/).pop()
              : usesSelectedVocalRender
                ? t('Using selected vocal render')
                : t('No source audio selected')}
          </div>
        </div>

        <label className="field-label">
          <span className="field-label-row">
            <span>{t('Style prompt')}</span>
            <span className="field-label-tip">{t('English tags work more reliably')}</span>
          </span>
          <textarea value={caption} onChange={e => setCaption(e.target.value)} rows={2} placeholder="lush modern pop accompaniment, tight drums, warm bass" />
        </label>

        {/* Accordion 1: Accompaniment & Layers */}
        <div className={`ai-accordion-card ${aiAccordion === 'bgm' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'bgm'} onClick={() => setAiAccordion('bgm')}>
            <span>{t('Accompaniment & Layers')}</span>
            {aiAccordion === 'bgm' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'bgm' && (
            <div className="ai-accordion-body">
              <div className="bgm-track-picker" aria-label={t('Accompaniment instruments')}>
                {ACESTEP_TRACK_NAMES.map(name => (
                  <button
                    key={name}
                    type="button"
                    className={`bgm-track-chip ${selectedBgmTracks.includes(name) ? 'active' : ''}`}
                    onClick={() => toggleBgmTrack(name)}
                  >{t(name.replace('_', ' '))}</button>
                ))}
              </div>
              <button
                type="button"
                disabled={!musicEngineReady || !effectiveSourceAudio || !selectedBgmTracks.length || selectedVocalRenderBlocked || busy === 'bgm'}
                className="wide-action"
                onClick={() => run('bgm', () => api.vocal2bgm(props.project.id, effectiveSourceAudio, caption, usesSelectedVocalRender ? props.track?.id : undefined, vocal2bgmClip?.id, selectedBgmTracks))}
              >
                {busy === 'bgm' ? t('Generating…') : t('Generate Accompaniment')}
              </button>

              <div className="inspector-divider" />

              <label className="field-label">{t('Single layer instrument')}
                <DawSelect
                  compact
                  selectClassName="instrument-layer-select"
                  ariaLabel={t('Layer type')}
                  value={instrumentLayerTrack}
                  onChange={setInstrumentLayerTrack}
                  options={ACESTEP_LAYER_TRACKS.map(name => ({ value: name, label: t(name.replace('_', ' ')) }))}
                />
              </label>
              {vocalLayerSelected && (
                <label className="field-label instrument-layer-lyrics-label">{t('Layer lyrics')}
                  <textarea className="instrument-layer-lyrics-input" rows={2} maxLength={4096} value={instrumentLayerLyrics} onChange={event => setInstrumentLayerLyrics(event.target.value)} placeholder={t('Required for vocal layer')} />
                </label>
              )}
              <div className="ai-inline-btn-pair">
                <button
                  type="button"
                  disabled={!musicEngineReady || !effectiveSourceAudio || layerLyricsMissing || selectedVocalRenderBlocked || busy === 'instrument-layer'}
                  className="wide-action secondary instrument-layer-button"
                  onClick={() => run('instrument-layer', () => api.instrumentLayer(props.project.id, effectiveSourceAudio, instrumentLayerTrack, caption, usesSelectedVocalRender ? props.track?.id : undefined, vocal2bgmClip?.id, undefined, vocalLayerSelected ? instrumentLayerLyrics : ''))}
                >{t(vocalLayerSelected ? 'Generate vocal layer' : 'Generate layer')}</button>
                <button
                  type="button"
                  disabled={!musicEngineReady || !vocal2bgmClip || !layerTimeSelection || layerLyricsMissing || selectedVocalRenderBlocked || busy === 'instrument-layer-selection'}
                  className="wide-action secondary add-layer-selection-button"
                  onClick={() => vocal2bgmClip && layerTimeSelection && run('instrument-layer-selection', () => api.instrumentLayer(props.project.id, effectiveSourceAudio, instrumentLayerTrack, caption, usesSelectedVocalRender ? props.track?.id : undefined, vocal2bgmClip.id, layerTimeSelection, vocalLayerSelected ? instrumentLayerLyrics : ''))}
                >{t('Add to selection')}</button>
              </div>
              {layerTimeSelection && <div className="hint layer-selection-source mono">{t('Selection')}: {layerTimeSelection.startS.toFixed(1)}–{layerTimeSelection.endS.toFixed(1)}s</div>}
            </div>
          )}
        </div>

        {/* Accordion 2: Stem Separation (merged) */}
        <div className={`ai-accordion-card ${aiAccordion === 'stems' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'stems'} onClick={() => setAiAccordion('stems')}>
            <span>{t('Stem Separation')}</span>
            {aiAccordion === 'stems' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'stems' && (
            <div className="ai-accordion-body">
              <button
                type="button"
                disabled={!sourceAudio || busy === 'separate'}
                className="wide-action"
                onClick={() => run('separate', () => api.separate(props.project.id, sourceAudio, vocal2bgmClip?.id))}
              >
                {busy === 'separate' ? t('Separating…') : t('Separate vocal & instrumental')}
              </button>
              <div className="inspector-divider" />
              <div className="ai-inline-select-action">
                <DawSelect
                  compact
                  selectClassName="extract-stem-select"
                  ariaLabel={t('Extract stem')}
                  value={extractTrack}
                  onChange={setExtractTrack}
                  options={ACESTEP_TRACK_NAMES.map(name => ({ value: name, label: t(name.replace('_', ' ')) }))}
                />
                <button
                  type="button"
                  disabled={!musicEngineReady || !effectiveSourceAudio || selectedVocalRenderBlocked || busy === 'extract-stem'}
                  className="wide-action secondary extract-stem-button"
                  onClick={() => run('extract-stem', () => api.extractStem(props.project.id, effectiveSourceAudio, extractTrack, usesSelectedVocalRender ? props.track?.id : undefined, vocal2bgmClip?.id))}
                >
                  {t('Extract stem')}
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Accordion 3: Cover & Repaint */}
        <div className={`ai-accordion-card ${aiAccordion === 'cover' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'cover'} onClick={() => setAiAccordion('cover')}>
            <span>{t('Cover & Repaint')}</span>
            {aiAccordion === 'cover' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'cover' && (
            <div className="ai-accordion-body">
              <label className="unison-slider">
                <span>{t('Cover strength')}</span>
                <span className="mono">{Math.round((Number(coverStrength) || 0) * 100)}%</span>
              </label>
              <DawSlider
                inputClassName="cover-strength-input"
                ariaLabel={t('Cover strength')}
                min={0}
                max={1}
                step={0.05}
                defaultValue={1}
                value={Math.max(0, Math.min(1, Number(coverStrength) || 0))}
                showValue={false}
                onChange={value => setCoverStrength(String(Number(value.toFixed(2))))}
              />
              <div className="enhancer-consistency-labels">
                <span>{t('Creative')}</span>
                <span>{t('Faithful')}</span>
              </div>
              <button
                type="button"
                disabled={!musicEngineReady || !effectiveSourceAudio || !caption.trim() || selectedVocalRenderBlocked || busy === 'cover'}
                className="wide-action cover-button"
                onClick={() => run('cover', () => api.coverGenerate(props.project.id, effectiveSourceAudio, caption, Math.max(0, Math.min(1, Number(coverStrength) || 0)), usesSelectedVocalRender ? props.track?.id : undefined, vocal2bgmClip?.id))}
              >
                {t('Generate cover')}
              </button>

              <div className="inspector-divider" />

              <div className="repaint-grid">
                <label>{t('Start')}
                  <span className="bdf-unit-input">
                    <DraftNumberInput min={0} max={3600} value={repaintStart} format={val => String(Number(val.toFixed(2)))} onCommit={val => props.onRepaintRange({ start: val, end: repaintEnd })} />
                    <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                  </span>
                </label>
                <label>{t('End')}
                  <span className="bdf-unit-input">
                    <DraftNumberInput min={0} max={3600} value={repaintEnd} format={val => String(Number(val.toFixed(2)))} onCommit={val => props.onRepaintRange({ start: repaintStart, end: val })} />
                    <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                  </span>
                </label>
              </div>
              <label className="unison-slider">
                <span>{t('Original similarity')}</span>
                <span className="mono">{Math.round(repaintConsistency * 100)}%</span>
              </label>
              <DawSlider
                inputClassName="repaint-consistency-slider"
                ariaLabel={t('Repaint consistency')}
                min={0}
                max={1}
                step={0.05}
                defaultValue={0.5}
                value={repaintConsistency}
                showValue={false}
                onChange={setRepaintConsistency}
              />
              <label className="field-label">{t('Target lyrics (optional)')}
                <textarea className="repaint-lyrics-input" rows={2} maxLength={4096} value={repaintLyrics} onChange={event => setRepaintLyrics(event.target.value)} placeholder={t('Leave blank for instrumental repaint')} />
              </label>
              <button
                type="button"
                disabled={!musicEngineReady || !repaintClip || repaintEnd <= repaintStart || busy === 'repaint'}
                className="wide-action secondary repaint-selection-button"
                onClick={() => repaintClip && run('repaint', () => api.repaint(props.project.id, repaintClip.path, repaintStart, repaintEnd, caption, repaintClip.id, { lyrics: repaintLyrics, repaintStrength: repaintConsistency }))}
              >
                {t('Repaint selection')}
              </button>
              {repaintClip && <div className="hint repaint-target">{t('Target')}: {repaintClip.label || repaintClip.path.split(/[\\/]/).pop()}</div>}
            </div>
          )}
        </div>

        {/* Accordion 4: Text to Music */}
        <div className={`ai-accordion-card ${aiAccordion === 'text2music' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'text2music'} onClick={() => setAiAccordion('text2music')}>
            <span>{t('Text to Music')}</span>
            {aiAccordion === 'text2music' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'text2music' && (
            <div className="ai-accordion-body">
              <div className="ai-text2music-row">
                <label className="field-label">{t('Duration')}
                  <span className="bdf-unit-input">
                    <DraftNumberInput className="instrumental-duration-input" min={1} max={180} integer value={Number(instrumentalDuration) || 8} onCommit={val => setInstrumentalDuration(String(val))} />
                    <span className="bdf-unit-suffix" aria-hidden="true">{t('sec')}</span>
                  </span>
                </label>
                <DawCheckbox
                  className="inspire-instrumental-check"
                  inputClassName="inspire-instrumental-input"
                  checked={inspireInstrumental}
                  onChange={setInspireInstrumental}
                  label={t('Instrumental')}
                />
              </div>
              {!inspireInstrumental && (
                <textarea
                  className="inspire-lyrics-input"
                  rows={3}
                  placeholder={t('Enter lyrics for song generation')}
                  value={inspireLyrics}
                  onChange={event => setInspireLyrics(event.target.value)}
                />
              )}
              <button
                type="button"
                disabled={!musicEngineReady || !caption.trim() || (!inspireInstrumental && !inspireLyrics.trim()) || busy === 'text2music'}
                className="wide-action instrumental-generate-button"
                onClick={() => run('text2music', () => api.text2music(props.project.id, caption, Math.max(1, Math.min(180, Number(instrumentalDuration) || 8)), props.playheadTicks, inspireInstrumental ? '[Instrumental]' : inspireLyrics))}
              >
                {inspireInstrumental ? t('Generate instrumental at playhead') : t('Generate song at playhead')}
              </button>
            </div>
          )}
        </div>

        {/* Accordion 5: Sound Effects */}
        <div className={`ai-accordion-card ${aiAccordion === 'sound' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'sound'} onClick={() => setAiAccordion('sound')}>
            <span>{t('Sound Generator')}</span>
            {aiAccordion === 'sound' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'sound' && (
            <div className="ai-accordion-body sound-generator-panel">
              <textarea
                className="sound-prompt-input"
                rows={3}
                maxLength={1000}
                placeholder={t('Describe the sound effect, ambience, or texture')}
                value={soundPrompt}
                onChange={event => setSoundPrompt(event.target.value)}
              />
              {!soundPrompt.trim() && (
                <div className="sound-examples">
                  {[0, 1, 2].map(index => {
                    const example = SOUND_PROMPT_EXAMPLES[(soundExampleOffset + index) % SOUND_PROMPT_EXAMPLES.length]
                    return <button type="button" key={example} className="sound-example-button" onClick={() => setSoundPrompt(example)}>{t(example)}</button>
                  })}
                  <button type="button" className="sound-example-shuffle" onClick={() => setSoundExampleOffset((soundExampleOffset + 3) % SOUND_PROMPT_EXAMPLES.length)}>{t('Shuffle examples')}</button>
                </div>
              )}
              <div className="field-label">{t('Reference audio (optional, ≤30s)')}
                <DawFileTrigger
                  inputClassName="sound-reference-input"
                  accept="audio/*,.wav,.mp3,.flac,.ogg,.aiff,.aif,.ape"
                  label={t('Choose audio file')}
                  fileName={soundReferenceName}
                  onFile={file => {
                    const MAX_REF_BYTES = 10 * 1024 * 1024
                    if (file.size > MAX_REF_BYTES) {
                      setError(t('Reference audio must be 10 MB or smaller'))
                      return
                    }
                    const targetProjectId = props.project.id
                    const epoch = projectEpochRef.current
                    const uploadSeq = ++soundRefUploadSeqRef.current
                    setError('')
                    const probeDuration = (): Promise<number | null> => new Promise(resolve => {
                      if (typeof Audio === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
                        resolve(null)
                        return
                      }
                      const objectUrl = URL.createObjectURL(file)
                      const audio = new Audio()
                      let settled = false
                      const finish = (duration: number | null) => {
                        if (settled) return
                        settled = true
                        audio.onloadedmetadata = null
                        audio.onerror = null
                        URL.revokeObjectURL(objectUrl)
                        resolve(duration)
                      }
                      const timer = window.setTimeout(() => finish(null), 1500)
                      audio.preload = 'metadata'
                      audio.onloadedmetadata = () => {
                        window.clearTimeout(timer)
                        finish(Number.isFinite(audio.duration) ? audio.duration : null)
                      }
                      audio.onerror = () => {
                        window.clearTimeout(timer)
                        finish(null)
                      }
                      audio.src = objectUrl
                    })
                    void probeDuration().then(duration => {
                      if (!mountedRef.current || soundRefUploadSeqRef.current !== uploadSeq || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
                      if (duration !== null && duration > 30.05) {
                        setError(t('Reference audio must be 30 seconds or shorter'))
                        return
                      }
                      return uploadFile(file).then(uploaded => {
                        if (!mountedRef.current || soundRefUploadSeqRef.current !== uploadSeq || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
                        setSoundReferenceAudio(uploaded.path)
                        setSoundReferenceName(file.name)
                      })
                    }).catch(exc => {
                      if (!mountedRef.current || soundRefUploadSeqRef.current !== uploadSeq || activeProjectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
                      setError(t('Reference upload failed: {error}', { error: exc instanceof Error ? exc.message : String(exc) }))
                    })
                  }}
                />
              </div>
              {soundReferenceAudio && <div className="hint sound-reference-chip">{soundReferenceName || soundReferenceAudio.split(/[\\/]/).pop()} <button type="button" className="sound-reference-clear" onClick={() => { soundRefUploadSeqRef.current += 1; setSoundReferenceAudio(''); setSoundReferenceName('') }}>{t('Remove')}</button></div>}
              <div className="repaint-grid sound-settings-grid">
                <label>{t('Pitch')} <span className="hint-inline mono">{Number(soundPitch) || 0} {t('st')}</span>
                  <DawSlider
                    inputClassName="sound-pitch-slider"
                    ariaLabel={t('Sound pitch')}
                    min={-12}
                    max={12}
                    step={1}
                    defaultValue={0}
                    bipolar
                    value={Number(soundPitch) || 0}
                    showValue={false}
                    onChange={value => setSoundPitch(String(value))}
                  />
                </label>
                <label>{t('Loudness')} <span className="hint-inline mono">{Math.round((Number(soundLoudness) || 1) * 100)}%</span>
                  <DawSlider
                    inputClassName="sound-loudness-slider"
                    ariaLabel={t('Sound loudness')}
                    min={0.5}
                    max={2}
                    step={0.05}
                    defaultValue={1}
                    value={Number(soundLoudness) || 1}
                    showValue={false}
                    onChange={value => setSoundLoudness(String(value))}
                  />
                </label>
              </div>
              <div className="sound-duration-presets" role="group" aria-label={t('Sound duration preset')}>
                <span className="hint-inline">{t('Length')}</span>
                {[{ beats: 0, label: t('Selection') }, { beats: 4, label: t('4 beats') }, { beats: 8, label: t('8 beats') }, { beats: 16, label: t('16 beats') }].map(preset => (
                  <button
                    type="button"
                    key={preset.beats}
                    className={`sound-preset-chip${soundDurationPreset === preset.beats ? ' active' : ''}`}
                    onClick={() => setSoundDurationPreset(preset.beats)}
                  >{preset.label}</button>
                ))}
                {soundDurationPreset > 0 && <span className="hint-inline sound-preset-seconds mono">{soundPresetSeconds.toFixed(1)}s</span>}
              </div>
              <div className="sound-loop-row">
                <DawCheckbox
                  className="sound-loop-toggle"
                  inputClassName="sound-loop-checkbox"
                  checked={soundLoopReady}
                  onChange={setSoundLoopReady}
                  label={t('Loop-ready seamless output')}
                />
                {soundLoopReady && (
                  <label className="sound-loop-crossfade">{t('Crossfade')} <span className="hint-inline mono">{Number(soundLoopCrossfade) || 250} ms</span>
                    <DawSlider
                      inputClassName="sound-loop-crossfade-slider"
                      ariaLabel={t('Loop crossfade milliseconds')}
                      min={10}
                      max={2000}
                      step={10}
                      defaultValue={250}
                      value={Number(soundLoopCrossfade) || 250}
                      showValue={false}
                      onChange={value => setSoundLoopCrossfade(String(value))}
                    />
                  </label>
                )}
              </div>
              <button
                type="button"
                disabled={!musicEngineReady || !soundGenerationSelection || !soundPrompt.trim() || soundDurationSeconds < 1 || soundDurationSeconds > 120 || busy === 'sound-generate'}
                className="wide-action sound-generate-button"
                onClick={() => soundGenerationSelection && run('sound-generate', () => api.soundGenerate(props.project.id, soundGenerationSelection, soundPrompt, { referenceAudio: soundReferenceAudio || undefined, pitch: Math.max(-12, Math.min(12, Number(soundPitch) || 0)), loudness: Math.max(0.5, Math.min(2, Number(soundLoudness) || 1)), loopReady: soundLoopReady, loopCrossfadeMs: Math.max(10, Math.min(2000, Number(soundLoopCrossfade) || 250)) }))}
              >
                {t('Generate sound')}
              </button>
              {soundGenerationSelection && <div className="hint sound-selection-source mono">{soundGenerationSelection.startS.toFixed(1)}–{soundGenerationSelection.endS.toFixed(1)}s ({soundDurationSeconds.toFixed(1)}s)</div>}
            </div>
          )}
        </div>

        {/* Accordion 6: Speech & Narration */}
        <div className={`ai-accordion-card ${aiAccordion === 'speech' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'speech'} onClick={() => setAiAccordion('speech')}>
            <span>{t('Speech & Narration')}</span>
            {aiAccordion === 'speech' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'speech' && (
            <div className="ai-accordion-body speech-generator-panel">
              <label className="field-label">{t('Default speaker')}
                <DawSelect
                  compact
                  selectClassName="speech-voice-select"
                  ariaLabel={t('Speech default speaker')}
                  value={speechVoice}
                  onChange={setSpeechVoice}
                  options={PIPER_SPEECH_VOICES.map(voice => ({ value: voice.id, label: t(voice.label) }))}
                />
              </label>
              <SpeechStoryboard
                projectId={props.project.id}
                voices={PIPER_SPEECH_VOICES as SpeechVoiceOption[]}
                defaultVoice={speechVoice}
                rowsRef={speechRowsRef}
                refreshToken={props.speechStoryboardSyncVersion || 0}
                onOpenWideEditor={() => setSpeechModalOpen(true)}
                onRowsChange={rows => {
                  setSpeechRowCount(rows.length)
                  setSpeechHasBlankRow(rows.some(row => !row.text.trim()))
                }}
              />
              <div className="repaint-grid sound-settings-grid speech-settings-grid">
                <label>{t('Global pitch shift')} <span className="hint-inline mono">{Number(speechPitch) || 0} {t('st')}</span>
                  <DawSlider
                    inputClassName="speech-pitch-slider"
                    ariaLabel={t('Global pitch shift')}
                    min={-12}
                    max={12}
                    step={1}
                    defaultValue={0}
                    bipolar
                    value={Number(speechPitch) || 0}
                    showValue={false}
                    onChange={value => setSpeechPitch(String(value))}
                  />
                </label>
                <label>{t('Global loudness')} <span className="hint-inline mono">{Math.round((Number(speechLoudness) || 1) * 100)}%</span>
                  <DawSlider
                    inputClassName="speech-loudness-slider"
                    ariaLabel={t('Global loudness')}
                    min={0.5}
                    max={2}
                    step={0.05}
                    defaultValue={1}
                    value={Number(speechLoudness) || 1}
                    showValue={false}
                    onChange={value => setSpeechLoudness(String(value))}
                  />
                </label>
              </div>
              <button
                type="button"
                disabled={!speechRowCount || speechHasBlankRow || busy === 'speech-generate'}
                className="wide-action speech-generate-button"
                onClick={() => {
                  const rows = speechRowsRef.current
                  if (!rows.length) return
                  const captionText = rows.map(row => `@${row.voice} ${row.text}`).join('\n')
                  run('speech-generate', () => api.speechGenerate(props.project.id, props.playheadTicks, captionText, { voice: speechVoice, speed: 1, pitch: Math.max(-12, Math.min(12, Number(speechPitch) || 0)), loudness: Math.max(0.5, Math.min(2, Number(speechLoudness) || 1)), rows }))
                }}
              >
                {t('Generate speech at playhead')}
              </button>
              <div className="hint speech-selection-source mono">
                {t('Playhead Bar {bar} ({count} lines)', { bar: barForTick(props.project, props.playheadTicks) + 1, count: speechRowCount })}
              </div>
            </div>
          )}
        </div>

        {/* Accordion 7: Video Scoring (PD-11) */}
        <div className={`ai-accordion-card ${aiAccordion === 'video' ? 'is-open' : ''}`}>
          <button type="button" className="ai-accordion-head" aria-expanded={aiAccordion === 'video'} onClick={() => setAiAccordion('video')}>
            <span>{t('Video Scoring')}</span>
            {aiAccordion === 'video' ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
          {aiAccordion === 'video' && (
            <div className="ai-accordion-body">
              {videoClip ? (
                <VideoComposerSection
                  project={props.project}
                  loopRange={props.loopRange}
                  jobs={props.jobs}
                  showFlashEntry={props.showFlashEntry}
                  onJobCreated={props.onJobCreated}
                  onFlushSave={props.onFlushSave}
                />
              ) : (
                <div className="empty-state">{t('Import a video clip to generate synchronized background cues.')}</div>
              )}
            </div>
          )}
        </div>
      </section>
      )}

      {currentTab === 'library' && (
      <div className="inspector-library-stack">
      <section id="inspector-library" className="side-section sample-library-section">
        <div className="panel-title-row">
          <div className="panel-title">{t('Sample clips')}</div>
          <button
            type="button"
            className={`inspector-compact-toggle ${sampleFormOpen ? 'active' : ''}`}
            onClick={() => setSampleFormOpen(open => !open)}
          >
            <Plus size={12} aria-hidden="true" />
            <span>{t('Save as sample')}</span>
          </button>
        </div>
        {sampleFormOpen && (
          <div className="sample-save-drawer">
            <label className="field-label">{t('Source clip')}
              <DawSelect
                compact
                selectClassName="sample-source-select"
                ariaLabel={t('Sample source clip')}
                disabled={!sampleSourceOptions.length}
                value={activeSampleSource?.id || ''}
                onChange={value => setSampleSource(value)}
                options={
                  sampleSourceOptions.length
                    ? sampleSourceOptions.map(item => ({ value: item.id, label: item.label.replace(/\s*·\s*/g, ' / ') }))
                    : [{ value: '', label: t('No clip on selected track') }]
                }
              />
            </label>
            <input className="sample-name-input" placeholder={t('Sample name')} value={sampleName} onChange={event => setSampleName(event.target.value)} />
            <input className="sample-description-input" placeholder={t('Description (optional)')} value={sampleDescription} onChange={event => setSampleDescription(event.target.value)} />
            <input className="sample-tags-input" placeholder={t('Tags (comma-separated)')} value={sampleTags} onChange={event => setSampleTags(event.target.value)} />
            <div className="ai-inline-btn-pair">
              <button type="button" className="wide-action secondary sample-save-button" disabled={!activeSampleSource} onClick={() => void saveSelectedSample()}>{t('Save clip')}</button>
              <button type="button" className="wide-action secondary sample-save-range-button" onClick={() => void saveArrangementSelectionSample()}>{t('Save selection')}</button>
            </div>
          </div>
        )}
        <div className="sample-browser-row inspector-equal-row">
          <input className="sample-search-input" placeholder={t('Search local samples')} value={sampleSearch} onChange={event => setSampleSearch(event.target.value)} />
          <DawSelect
            compact
            selectClassName="sample-target-select"
            ariaLabel={t('Sample target track')}
            title={t('Insertion target track')}
            value={activeSampleTarget?.id || ''}
            onChange={value => setSampleTargetTrackId(value)}
            options={sampleTargetOptions.map(track => ({ value: track.id, label: track.name }))}
          />
        </div>
        {sampleMessage && <div className="hint sample-message">{sampleMessage}</div>}
        <div className="sample-list">
          {visibleSamples.map(sample => {
            const mediaSample = sample.kind === 'audio' || sample.kind === 'video'
            return (
            <div
              className="sample-row"
              key={sample.id}
              draggable
              data-testid={`sample-row-${sample.id}`}
              data-sample-kind={sample.kind}
              onDragStart={event => {
                event.dataTransfer.setData('application/x-bdf-studio-sample', `${sample.kind}:${sample.id}`)
                event.dataTransfer.effectAllowed = 'copy'
              }}
              title={t('Drag into the arrangement to insert')}
            >
              <div className="sample-summary">
                <strong>{sample.name}</strong>
                <span className="sample-meta-row">
                  <span>{t(sample.kind)}</span>
                  {mediaSample
                    ? (sample.duration_seconds ? <span className="mono">{formatConsistentAudioDuration(Number(sample.duration_seconds))}</span> : null)
                    : <span className="mono">{t('{count} notes', { count: sample.note_count ?? 0 })}</span>}
                  {(sample.tags || []).map((tag: string) => <span key={tag} className="media-tag">#{tag}</span>)}
                </span>
              </div>
              {mediaSample && <button type="button" className={`sample-audition-button${auditionSampleId === sample.id ? ' active' : ''}`} onClick={() => void auditionSample(sample)}>{auditionSampleId === sample.id ? t('Stop') : t('Play')}</button>}
              <button type="button" className="sample-insert-button" onClick={() => void insertSampleAtPlayhead(sample)}>{t('Insert')}</button>
              <button type="button" className="danger sample-delete-button" onClick={() => void deleteSample(sample)}>{t('Delete')}</button>
            </div>
            )
          })}
          {!visibleSamples.length && <div className="empty-state">{t('No local sample clips')}</div>}
        </div>
      </section>

      <section className="side-section media-bin-section">
        <div className="panel-title-row">
          <div className="panel-title">{t('Media bin')}</div>
          <button type="button" className="inspector-compact-toggle" onClick={newSmartEditor}>
            <Plus size={12} aria-hidden="true" />
            <span>{t('New smart')}</span>
          </button>
        </div>
        <div className="media-filter-row inspector-equal-row">
          <input className="media-search" placeholder={t('Search uploaded audio')} value={mediaSearch} onChange={event => setMediaSearch(event.target.value)} />
          <DawSelect compact ariaLabel={t('Filter media folder')} title={t('Filter media folder')} value={mediaFolderFilter} onChange={setMediaFolderFilter} options={[{ value: '', label: t('All folders') }, ...mediaFolders.map(folder => ({ value: folder, label: folder }))]} />
        </div>
        <div className="media-smart-collections">
          {smartCollections
            .filter(collection => moreMediaFiltersOpen || ['all', 'in-use', 'tagged'].includes(collection.id) || collection.id === mediaCollection || collection.id.startsWith('custom:'))
            .map(collection => (
              <button type="button" key={collection.id} className={mediaCollection === collection.id ? 'active' : ''} onClick={() => setMediaCollection(collection.id)}>
                <span>{collection.label}</span>
                <b className="mono">{mediaFiles.filter(collection.match).length}</b>
              </button>
            ))}
          <button type="button" className="media-more-filters-btn" onClick={() => setMoreMediaFiltersOpen(open => !open)}>
            {moreMediaFiltersOpen ? t('Less') : t('More filters')}
          </button>
        </div>
        {activeUserCollection && (
          <div className="media-smart-actions">
            <button type="button" onClick={() => editSmartCollection(activeUserCollection)}>{t('Edit rules')}</button>
            <button type="button" className="danger" onClick={() => void deleteActiveSmartCollection()}>{t('Delete smart')}</button>
          </div>
        )}
        {smartEditor && (
          <div className="media-smart-editor">
            <div className="media-smart-editor-head">
              <input placeholder={t('Smart collection name')} value={smartEditor.name} onChange={event => setSmartEditor({ ...smartEditor, name: event.target.value })} />
              <DawSelect compact ariaLabel={t('Smart collection match')} value={smartEditor.match} onChange={value => setSmartEditor({ ...smartEditor, match: value as 'all' | 'any' })} options={[{ value: 'all', label: t('Match all rules') }, { value: 'any', label: t('Match any rule') }]} />
            </div>
            {smartEditor.rules.map((rule, index) => (
              <div className="media-smart-rule" key={index}>
                <DawSelect
                  compact
                  ariaLabel={t('Rule {index} field', { index: index + 1 })}
                  value={rule.field}
                  onChange={value => {
                    const field = value as SmartMediaRule['field']
                    const operator = field === 'valid' ? 'is' : (field === 'tag' || field === 'folder') ? 'includes' : (field === 'name' || field === 'file_name') ? 'contains' : 'gte'
                    updateSmartRule(index, { field, operator, value: field === 'valid' ? 'true' : rule.value })
                  }}
                  options={[
                    { value: 'name', label: t('Name') },
                    { value: 'file_name', label: t('File name') },
                    { value: 'tag', label: t('Tag') },
                    { value: 'folder', label: t('Folder') },
                    { value: 'duration_seconds', label: t('Duration seconds') },
                    { value: 'sample_rate', label: t('Sample rate') },
                    { value: 'channels', label: t('Channels') },
                    { value: 'size', label: t('File bytes') },
                    { value: 'valid', label: t('Valid audio') },
                  ]}
                />
                <DawSelect
                  compact
                  ariaLabel={t('Rule {index} operator', { index: index + 1 })}
                  value={rule.operator}
                  onChange={value => updateSmartRule(index, { operator: value })}
                  options={
                    (rule.field === 'name' || rule.field === 'file_name')
                      ? [{ value: 'contains', label: t('contains') }, { value: 'not_contains', label: t('does not contain') }, { value: 'equals', label: t('equals') }]
                      : (rule.field === 'tag' || rule.field === 'folder')
                        ? [{ value: 'includes', label: t('includes') }, { value: 'excludes', label: t('excludes') }]
                        : rule.field === 'valid'
                          ? [{ value: 'is', label: t('is') }]
                          : [{ value: 'gte', label: '≥' }, { value: 'gt', label: '>' }, { value: 'lte', label: '≤' }, { value: 'lt', label: '<' }, { value: 'eq', label: '=' }]
                  }
                />
                {rule.field === 'valid'
                  ? <DawSelect compact ariaLabel={t('Rule {index} value', { index: index + 1 })} value={rule.value} onChange={value => updateSmartRule(index, { value })} options={[{ value: 'true', label: t('true') }, { value: 'false', label: t('false') }]} />
                  : <input value={rule.value} onChange={event => updateSmartRule(index, { value: event.target.value })} />}
                <button type="button" aria-label={t('Remove rule')} disabled={smartEditor.rules.length <= 1} onClick={() => setSmartEditor({ ...smartEditor, rules: smartEditor.rules.filter((_item, ruleIndex) => ruleIndex !== index) })}><X size={11} aria-hidden="true" /></button>
              </div>
            ))}
            <div className="media-smart-editor-actions">
              <button type="button" disabled={smartEditor.rules.length >= 8} onClick={() => setSmartEditor({ ...smartEditor, rules: [...smartEditor.rules, { field: 'tag', operator: 'includes', value: '' }] })}>{t('Add rule')}</button>
              <button type="button" disabled={!smartEditor.name.trim() || !smartEditor.rules.some(rule => rule.value.trim())} onClick={() => void saveSmartEditor()}>{t('Save smart collection')}</button>
              <button type="button" onClick={() => setSmartEditor(null)}>{t('Cancel')}</button>
            </div>
          </div>
        )}
        {!visibleMedia.length && <div className="empty-state">{t('No uploaded audio')}</div>}
        <div className="media-list">
          {visibleMedia.map(item => {
            const url = renderFileUrl(item.path)
            const khz = Math.round((item.sample_rate || 0) / 100) / 10
            return (
              <div
                className={`media-row ${item.valid ? '' : 'invalid'}`}
                key={item.file_name}
                draggable={item.valid}
                onDragStart={event => {
                  event.dataTransfer.setData('application/x-bdf-studio-media', item.file_name)
                  event.dataTransfer.effectAllowed = 'copy'
                }}
              >
                <div className="media-row-head">
                  <strong title={item.file_name}>{item.name}</strong>
                  <span className="media-row-meta mono">
                    {item.valid ? `${formatConsistentAudioDuration(item.duration_seconds || 0)}  ${khz} kHz` : t('invalid')}
                  </span>
                </div>
                {(!!item.tags?.length || !!item.folders?.length) && (
                  <div className="media-labels">
                    {(item.folders || []).map(folder => <span key={`f${folder}`} className="media-folder">{folder}</span>)}
                    {(item.tags || []).map(tag => <span key={`t${tag}`} className="media-tag">#{tag}</span>)}
                  </div>
                )}
                {url && <DawAudioPlayer compact preload="metadata" fallbackDurationSeconds={item.duration_seconds || undefined} src={url} ariaLabel={item.name} />}
                <div className="media-actions-bar">
                  <button type="button" className="media-primary-insert-btn" disabled={!item.valid} onClick={() => void placeMedia(item)}>{t('Insert at playhead')}</button>
                  <div className="sound-pool-more-wrap">
                    <button
                      type="button"
                      className="sound-pool-more-btn"
                      aria-label={t('More actions')}
                      aria-expanded={mediaMenuFile === item.file_name}
                      onClick={() => setMediaMenuFile(cur => (cur === item.file_name ? '' : item.file_name))}
                    >
                      <MoreHorizontal size={13} aria-hidden="true" />
                    </button>
                    {mediaMenuFile === item.file_name && (
                      <div className="sound-pool-more-menu" role="menu">
                        <button type="button" role="menuitem" onClick={() => { setMediaMenuFile(''); void renameMedia(item) }}>{t('Rename')}</button>
                        <button type="button" role="menuitem" onClick={() => { setMediaMenuFile(''); void editMediaOrganization(item) }}>{t('Tags & folders')}</button>
                        <button type="button" role="menuitem" className="danger" onClick={() => { setMediaMenuFile(''); void deleteMedia(item) }}>{t('Delete')}</button>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      </section>

      <section className="side-section library-sound-pool-section">
        <SoundPool
          project={props.project}
          playheadTicks={props.playheadTicks}
          selectionStartTicks={layerTimeSelection ? soundPositionTicks : null}
          selectedAudioTrackId={isAudioTargetTrack(props.track) ? props.track?.id : undefined}
          refreshToken={soundPoolRefresh + (props.soundPoolSyncVersion || 0)}
          onFlushSave={props.onFlushSave}
        />
      </section>
      </div>
      )}

      {currentTab === 'jobs' && (() => {
        const visibleJobs = activeJobs.filter(job => {
          if (dismissedJobIds.includes(job.id) && job.status !== 'queued' && job.status !== 'running') return false
          if (jobStatusFilter === 'active') return job.status === 'queued' || job.status === 'running'
          if (jobStatusFilter === 'failed') return job.status === 'failed'
          return true
        })
        const clearableIds = activeJobs.filter(job => job.status !== 'queued' && job.status !== 'running' && !dismissedJobIds.includes(job.id)).map(j => j.id)
        return (
      <>
      <section id="inspector-jobs" className="side-section jobs-section">
        <div className="panel-title-row">
          <div className="panel-title">{t('Render jobs')}</div>
          {clearableIds.length > 0 && (
            <button type="button" className="inspector-compact-toggle" onClick={() => setDismissedJobIds(ids => [...new Set([...ids, ...clearableIds])])}>
              {t('Clear finished')}
            </button>
          )}
        </div>
        <div className="jobs-filter-bar" role="group" aria-label={t('Filter jobs')}>
          {([
            { id: 'all', label: t('All') },
            { id: 'active', label: t('Active') },
            { id: 'failed', label: t('Failed') },
          ] as const).map(item => (
            <button key={item.id} type="button" className={`jobs-filter-chip ${jobStatusFilter === item.id ? 'active' : ''}`} onClick={() => setJobStatusFilter(item.id)}>
              {item.label}
            </button>
          ))}
        </div>
        {visibleJobs.length === 0 && <div className="empty-state">{t('No matching render jobs')}</div>}
        {visibleJobs.map(job => {
          const isRunning = job.status === 'running'
          const isQueued = job.status === 'queued'
          const isFailed = job.status === 'failed'
          const jobPercent = isRunning ? Math.min(99, Math.round(job.progress * 100)) : Math.round(job.progress * 100)
          const trackLabel = jobTrackLabel(job)
          const startTimeLabel = jobStartTimeLabel(job)
          return (
          <div key={job.id} className={`job-card ${job.status}`}>
            <div className="job-row">
              <div className="job-title-stack">
                <strong>{t(job.mode)}</strong>
                {(trackLabel || startTimeLabel) && (
                  <span className="job-submeta">
                    {trackLabel && <span>{trackLabel}</span>}
                    {startTimeLabel && <span className="mono">{startTimeLabel}</span>}
                  </span>
                )}
              </div>
              <span className={`job-status-badge is-${job.status}`}>
                {tStatus(job.status, locale)}
                {(isRunning || isQueued) && <span className="mono"> {jobPercent}%</span>}
              </span>
            </div>
            {(isRunning || isQueued) && (
              <div className="progress"><div style={{ width: `${Math.max(4, jobPercent)}%` }} /></div>
            )}
            <div className="job-message">{formatRuntimeMessage(job.error || job.message, locale)}</div>
            {(isFailed || Boolean(job.error)) && (
              <div className="job-error-actions">
                {job.mode === 'svs_score' && job.track_id && props.onTriggerVocalRender && (
                  <button type="button" className="v2-copy-inline-btn" onClick={() => void props.onTriggerVocalRender!(job.track_id!)}>
                    <RefreshCw size={11} aria-hidden="true" />
                    <span>{t('Retry')}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="v2-copy-inline-btn"
                  onClick={() => {
                    const raw = job.error || job.message
                    void copyTextToClipboard(raw).then(ok => {
                      if (!ok) return
                      const key = `job:${job.id}`
                      setCopiedErrorKey(key)
                      window.setTimeout(() => setCopiedErrorKey(cur => (cur === key ? '' : cur)), 1800)
                    })
                  }}
                >
                  {copiedErrorKey === `job:${job.id}` ? <Check size={11} aria-hidden="true" /> : <Copy size={11} aria-hidden="true" />}
                  <span>{copiedErrorKey === `job:${job.id}` ? t('Copied') : t('Copy error')}</span>
                </button>
              </div>
            )}
            {job.mode === 'svc' && <div className="job-message svc-key-mode">{t('Key')}: {job.auto_shift ? t('Auto-match reference') : ((job.pitch_shift || 0) === 0 ? t('Preserve source') : t('{shift} semitones', { shift: `${(job.pitch_shift || 0) > 0 ? '+' : ''}${job.pitch_shift}` }))}</div>}
            {job.mode === 'vocal2bgm' && !!job.music_track_classes?.length && <div className="job-message bgm-job-tracks">{t('Instruments')}: {job.music_track_classes.map(name => t(name.replace('_', ' '))).join(', ')}</div>}
            {job.mode === 'instrument_layer' && !!job.music_track && <div className="job-message bgm-job-tracks">{t('Layer')}: {t(job.music_track.replace('_', ' '))}</div>}
            {job.mode === 'extract_stem' && !!job.music_track && <div className="job-message bgm-job-tracks">{t('Stem')}: {t(job.music_track.replace('_', ' '))}</div>}
            <div className="job-timing mono">{jobTiming(job)}</div>
            {(isQueued || isRunning) && <button type="button" className="job-cancel danger" onClick={() => void cancelRenderJob(job)}>{isQueued ? t('Cancel queued job') : t('Cancel running job')}</button>}
            {job.output_path && renderFileUrl(job.output_path) && <DawAudioPlayer compact src={renderFileUrl(job.output_path)!} ariaLabel={t('Render output preview')} />}
            {isDesktopWebView() && job.output_path && (
              <button type="button" className="job-reveal-button" title={t('Reveal output in file manager')} onClick={() => void revealOutputPath(job.output_path!)}>
                <FolderOpen size={12} aria-hidden="true" />
                <span>{t('Reveal')}</span>
              </button>
            )}
          </div>
          )
        })}
        {hiddenJobsCount > 0 && (
          <div className="unison-hint">{t('+{count} older jobs hidden', { count: hiddenJobsCount })}</div>
        )}
      </section>

      {latestDiagnostic && renderFileUrl(latestDiagnostic) && (
        <section className="side-section">
          <div className="panel-title">{t('Acoustic X-ray')}</div>
          <img className="diagnostic-image" src={renderFileUrl(latestDiagnostic)!} alt={t('diagnostic')} />
        </section>
      )}
      </>
        )
      })()}

      {currentTab === 'export' && (
      <div className="inspector-tab-shell">
      <div className="inspector-tab-scroll">
      <section id="inspector-export" className="side-section">
        <div className="panel-title">{t('Export')}</div>

        {/* 1. Range first (PD-24) */}
        <label className="export-range-control field-label">{t('Export range')}
          <DawSelect
            compact
            ariaLabel={t('Export range')}
            value={exportRangeMode}
            onChange={value => setExportRangeMode(value as 'full' | 'loop' | 'arrangement')}
            options={[
              { value: 'full', label: t('Full project') },
              { value: 'loop', label: t('Playback loop range'), disabled: !playbackLoop },
              { value: 'arrangement', label: t('Arrangement score selection'), disabled: !arrangementScoreRange },
            ]}
          />
        </label>
        {exportRangeMode === 'loop' && playbackLoop && <div className="export-range-hint">{t('Loop range active for audio, stems, MIDI, and UFDATA.')}</div>}
        {exportRangeMode === 'arrangement' && arrangementScoreRange && <div className="export-range-hint">{t('Arrangement marquee selection active for MIDI and UFDATA.')}</div>}

        {/* 2. Semantic format groups (PD-24, Curated #37) */}
        {[
          {
            id: 'audio',
            title: t('Audio'),
            items: [
              { fmt: 'wav', label: 'WAV', tip: t('Uncompressed WAV mix') },
              { fmt: 'mp3', label: 'MP3', tip: t('Compressed MP3 audio') },
              { fmt: 'flac', label: 'FLAC', tip: t('Lossless FLAC audio') },
              { fmt: 'ogg', label: 'OGG', tip: t('Ogg Vorbis audio') },
              { fmt: 'stems', label: t('Stems (ZIP)'), tip: t('Per-track WAV stems packaged in ZIP') },
            ],
          },
          {
            id: 'video',
            title: t('Video'),
            items: [
              { fmt: 'mp4', label: t('Lyric Video (MP4)'), tip: t('Rendered MP4 lyric video using selected template below') },
            ],
          },
          {
            id: 'score',
            title: t('Score & Lyrics'),
            items: [
              { fmt: 'mid', label: 'MID', tip: t('Standard MIDI file') },
              { fmt: 'abc', label: 'ABC', tip: t('ABC text notation') },
              { fmt: 'lrc', label: 'LRC', tip: t('Time-synced lyric file') },
            ],
          },
          {
            id: 'vocal_project',
            title: t('Vocal Project'),
            items: [
              { fmt: 'ustx', label: 'USTX', tip: t('OpenUtau project format') },
              { fmt: 'ufdata', label: 'UFDATA', tip: t('UtaFormatix universal singing format (VOCALOID / CeVIO / Synthesizer V)') },
              { fmt: 'svp', label: 'SVP', tip: t('Synthesizer V Studio project') },
              { fmt: 'vpr', label: 'VPR', tip: t('VOCALOID 5/6 project') },
            ],
          },
        ].map(group => (
          <div key={group.id} className="export-format-group">
            <div className="export-group-label">{group.title}</div>
            <div className="export-grid">
              {group.items.map(({ fmt, label, tip }) => {
                if (isDesktopWebView()) {
                  return <button key={fmt} type="button" className="export-button" title={tip} disabled={Boolean(desktopExportBusy)} onClick={() => void runDesktopExport(fmt)}>{desktopExportBusy === fmt ? t('Exporting…') : label}</button>
                }
                const href = api.exportUrl(props.project.id, fmt, rangeForExportFormat(fmt), exportParamsForFormat(fmt))
                return <a key={fmt} className="export-button" title={tip} href={href} onClick={event => handleExportLinkClick(event, href)}>{label}</a>
              })}
            </div>
          </div>
        ))}

        {/* In-place export progress bar (PD-24) */}
        {(Boolean(desktopExportBusy) || exportProgressPhase !== 'idle') && (
          <div className="export-progress-inline" role="status" aria-live="polite">
            <div className="export-progress-head">
              <span>
                {exportProgressPhase === 'preparing'
                  ? t('Preparing project…')
                  : exportProgressPhase === 'writing'
                    ? t('Writing file…')
                    : t('Rendering export…')}
              </span>
              <span className="mono">{(desktopExportBusy || '').toUpperCase()}</span>
            </div>
            <div className="export-progress-track">
              <div className={`export-progress-bar is-${exportProgressPhase}`} />
            </div>
          </div>
        )}

        {desktopExportResult && (
          <div className="desktop-export-result" aria-live="polite">
            <span>{t('Exported: {name}', { name: desktopExportResult.file_name })}</span>
            <button type="button" onClick={() => void revealOutputPath(desktopExportResult.path)}>
              <FolderOpen size={12} aria-hidden="true" />
              <span>{t('Reveal in folder')}</span>
            </button>
          </div>
        )}

        {/* Proximity-grouped UFDATA switches (preserving sleek pill toggle style!) */}
        <div className="ufdata-export-options" title={t('UtaFormatix export options')}>
          <span className="export-group-label">{t('UFDATA options')}</span>
          <div className="ufdata-switches-row">
            <DawCheckbox checked={ufdataIncludeLyrics} onChange={setUfdataIncludeLyrics} label={t('Lyrics')} />
            <DawCheckbox checked={ufdataIncludePhonemes} onChange={setUfdataIncludePhonemes} label={t('Phonemes')} />
            <DawCheckbox checked={ufdataMergeTracks} onChange={setUfdataMergeTracks} label={t('Merge tracks')} />
          </div>
        </div>

        <div className="handoff-export-section">
          <HandoffPanel project={props.project} playheadTicks={props.playheadTicks} onFlushSave={props.onFlushSave} />
        </div>

        {videoClip && (
          <div className="video-export-editor">
            <div className="panel-subtitle">{t('Export Video')}</div>
            <div className="export-range-hint mono">{videoClip.width}×{videoClip.height}  {formatConsistentAudioDuration(videoClip.duration_seconds)}  {(videoClip.path.split('.').pop() || 'video').toUpperCase()}</div>
            <label>{t('Range')}
              <DawSelect
                compact
                ariaLabel={t('Video export range')}
                value={videoRangeMode}
                onChange={value => setVideoRangeMode(value as 'whole' | 'loop' | 'video')}
                options={[
                  { value: 'whole', label: t('Whole Project') },
                  { value: 'loop', label: t('Loop'), disabled: !playbackLoop },
                  { value: 'video', label: t('Video Range') },
                ]}
              />
            </label>
            <label>{t('File Type')}
              <DawSelect
                compact
                ariaLabel={t('Video file type')}
                value={videoFileType}
                onChange={value => changeVideoFileType(value as 'mp4' | 'mov' | 'webm')}
                options={[
                  { value: 'mp4', label: 'MP4' },
                  { value: 'mov', label: 'MOV' },
                  { value: 'webm', label: 'WebM' },
                ]}
              />
            </label>
            <label>{t('Video Codec')}
              <DawSelect
                compact
                ariaLabel={t('Video codec')}
                value={videoCodec}
                onChange={setVideoCodec}
                options={
                  videoFileType === 'webm'
                    ? [{ value: 'vp9', label: 'VP9' }, { value: 'vp8', label: 'VP8' }]
                    : [{ value: 'h264', label: 'H.264' }, { value: 'hevc', label: 'HEVC' }]
                }
              />
            </label>
            <label>{t('Audio Codec')}
              <DawSelect
                compact
                ariaLabel={t('Audio codec')}
                value={videoAudioCodec}
                onChange={setVideoAudioCodec}
                options={
                  videoFileType === 'webm'
                    ? [{ value: 'opus', label: 'Opus' }, { value: 'vorbis', label: 'Vorbis' }]
                    : videoFileType === 'mov'
                      ? [{ value: 'aac', label: 'AAC' }, { value: 'mp3', label: 'MP3' }, { value: 'pcm_s16le', label: t('PCM 16-bit') }]
                      : [{ value: 'aac', label: 'AAC' }, { value: 'mp3', label: 'MP3' }]
                }
              />
            </label>
            <label>{t('Resolution')}
              <DawSelect
                compact
                ariaLabel={t('Video resolution')}
                value={videoResolution}
                onChange={setVideoResolution}
                options={[
                  { value: 'source', label: t('Source') },
                  { value: '1920x1080', label: '1920×1080' },
                  { value: '1280x720', label: '1280×720' },
                  { value: '854x480', label: '854×480' },
                  { value: '640x360', label: '640×360' },
                ]}
              />
            </label>
            <label>{t('Frame Rate')}
              <DawSelect
                compact
                ariaLabel={t('Video frame rate')}
                value={videoFrameRate}
                onChange={setVideoFrameRate}
                options={[
                  { value: 'source', label: t('Source') },
                  { value: '24', label: '24 fps' },
                  { value: '25', label: '25 fps' },
                  { value: '30', label: '30 fps' },
                  { value: '60', label: '60 fps' },
                ]}
              />
            </label>
            <label>{t('Video Bitrate')}
              <DawSelect
                compact
                ariaLabel={t('Video bitrate')}
                value={videoBitrate}
                onChange={setVideoBitrate}
                options={[
                  { value: '4M', label: '4 Mbps' },
                  { value: '8M', label: '8 Mbps' },
                  { value: '12M', label: '12 Mbps' },
                ]}
              />
            </label>
            <label>{t('Audio Bitrate')}
              <DawSelect
                compact
                ariaLabel={t('Audio bitrate')}
                value={videoAudioBitrate}
                onChange={setVideoAudioBitrate}
                disabled={videoAudioCodec === 'pcm_s16le'}
                options={[
                  { value: '192k', label: '192 kbps' },
                  { value: '256k', label: '256 kbps' },
                  { value: '320k', label: '320 kbps' },
                ]}
              />
            </label>
            <DawCheckbox
              className="video-export-copy"
              checked={useSourceCodecs}
              onChange={setUseSourceCodecs}
              label={t('Use source codecs when possible')}
            />
            {isDesktopWebView() ? (
              <button type="button" className="export-button video-export-button" disabled={Boolean(desktopExportBusy)} onClick={() => void runDesktopExport('video')}>{desktopExportBusy === 'video' ? t('Exporting…') : t('Export video')}</button>
            ) : (() => {
              const videoHref = exportVideoHref()
              return <a className="export-button video-export-button" href={videoHref} onClick={event => handleExportLinkClick(event, videoHref)}>{t('Export video')}</a>
            })()}
          </div>
        )}

        {/* 3. Lyric Video: 2x4 equal grid + Cover preview + Wide customize modal (PD-24, Curated #38-40) */}
        <div className="karaoke-style-editor">
          <div className="panel-title-row">
            <div className="panel-subtitle">{t('Karaoke video style')}</div>
            <button type="button" className="karaoke-customize-btn" onClick={() => setKaraokeModalOpen(true)}>
              <Sliders size={12} aria-hidden="true" />
              <span>{t('Customize style')}</span>
            </button>
          </div>
          <div className="karaoke-template-grid" title={t('Apply lyric video visual preset')}>
            {KARAOKE_SCENE_TEMPLATES.map(template => (
              <button
                type="button"
                key={template.id}
                className={karaokeStyle.scene_template === template.id ? 'active' : ''}
                onClick={() => updateKaraokeStyle(template.settings)}
              >
                {t(template.label)}
              </button>
            ))}
          </div>
          <div className="karaoke-cover-preview" data-testid="karaoke-cover-preview" title={t('Real ffmpeg-rendered static cover frame')}>
            <div className={karaokeStyle.aspect_ratio === '9:16' ? 'karaoke-cover-frame vertical' : 'karaoke-cover-frame'}>
              {coverPreviewUrl ? (
                <img src={coverPreviewUrl} alt={t('Real rendered karaoke cover preview')} />
              ) : (
                <div className="karaoke-cover-loading">
                  {coverPreviewBusy && !coverPreviewTimedOut && <span className="karaoke-spinner" aria-hidden="true" />}
                  <span>
                    {coverPreviewError
                      ? t('Cover preview failed')
                      : coverPreviewTimedOut
                        ? t('Cover preview timed out')
                        : coverPreviewBusy
                          ? t('Generating cover preview…')
                          : t('Preview renders from project audio and lyrics')}
                  </span>
                  {(coverPreviewTimedOut || coverPreviewError) && (
                    <button
                      type="button"
                      className="karaoke-retry-btn"
                      onClick={() => {
                        setCoverPreviewError('')
                        setCoverPreviewTimedOut(false)
                        setCoverPreviewRetryNonce(n => n + 1)
                      }}
                    >
                      <RefreshCw size={11} aria-hidden="true" />
                      <span>{t('Retry preview')}</span>
                    </button>
                  )}
                </div>
              )}
            </div>
            {coverPreviewBusy && coverPreviewUrl && (
              <div className="karaoke-cover-meta"><em>{t('Refreshing preview…')}</em></div>
            )}
          </div>
        </div>
      </section>
      </div>
      <div className="inspector-sticky-footer export-sticky-footer">
        {isDesktopWebView() ? (
          <button type="button" className="render-button" disabled={Boolean(desktopExportBusy)} onClick={() => void runDesktopExport('wav')}>
            {desktopExportBusy === 'wav' ? t('Exporting…') : t('Export WAV Mix')}
          </button>
        ) : (() => {
          const wavHref = api.exportUrl(props.project.id, 'wav', rangeForExportFormat('wav'), exportParamsForFormat('wav'))
          return <a className="render-button export-primary-link" href={wavHref} onClick={event => handleExportLinkClick(event, wavHref)}>{t('Export WAV Mix')}</a>
        })()}
      </div>
      </div>
      )}

      {currentTab === 'system' && (
        <SystemDiagnosticsPanel
          installState={props.installState}
          onStartInstall={props.onStartInstall}
          onCancelInstall={props.onCancelInstall}
          onDiagnosticsUpdated={props.onDiagnosticsUpdated}
          uiZoom={props.uiZoom}
          onUiZoomChange={props.onUiZoomChange}
        />
      )}
      {error && <div className="error-banner" role="alert"><span>{formatRuntimeMessage(error, locale)}</span><button type="button" className="mini-btn" aria-label={t('Dismiss error')} onClick={() => setError('')}>×</button></div>}
      </div>

      {/* Wide Speech Storyboard Modal (PD-20, Screen 18/27) */}
      <DawModal
        open={speechModalOpen}
        title={t('Speech Storyboard Editor')}
        width={760}
        className="speech-wide-modal"
        onClose={() => setSpeechModalOpen(false)}
      >
        <SpeechStoryboard
          projectId={props.project.id}
          voices={PIPER_SPEECH_VOICES as SpeechVoiceOption[]}
          defaultVoice={speechVoice}
          rowsRef={speechRowsRef}
          refreshToken={props.speechStoryboardSyncVersion || 0}
          expanded
          onRowsChange={rows => {
            setSpeechRowCount(rows.length)
            setSpeechHasBlankRow(rows.some(row => !row.text.trim()))
          }}
        />
      </DawModal>

      {/* Centered Wide Lyric Video Customizer Modal (PD-24, Curated #40) */}
      <DawModal
        open={karaokeModalOpen}
        title={t('Customize Lyric Video Style')}
        width={720}
        className="karaoke-customizer-modal"
        onClose={() => setKaraokeModalOpen(false)}
      >
        <div className="karaoke-modal-grid">
          <div className="karaoke-modal-group">
            <div className="karaoke-modal-group-title">{t('Typography & Layout')}</div>
            <label>{t('Lyric font')}
              <DawSelect
                compact
                ariaLabel={t('Lyric font')}
                value={KARAOKE_FONT_PRESETS.includes(karaokeStyle.font_family) && !customKaraokeFontMode ? karaokeStyle.font_family : '__custom__'}
                onChange={value => {
                  if (value === '__custom__') {
                    setCustomKaraokeFontMode(true)
                  } else {
                    setCustomKaraokeFontMode(false)
                    updateKaraokeStyle({ font_family: value })
                  }
                }}
                options={[
                  ...KARAOKE_FONT_PRESETS.map(font => ({ value: font, label: font })),
                  { value: '__custom__', label: t('Custom font…') },
                ]}
              />
            </label>
            {(customKaraokeFontMode || !KARAOKE_FONT_PRESETS.includes(karaokeStyle.font_family)) && (
              <label>{t('Custom font name')}
                <input value={karaokeStyle.font_family} onChange={event => updateKaraokeStyle({ font_family: event.target.value })} />
              </label>
            )}
            <label>{t('Aspect')}
              <DawSelect
                compact
                ariaLabel={t('Karaoke aspect ratio')}
                value={karaokeStyle.aspect_ratio}
                onChange={value => updateKaraokeStyle({ aspect_ratio: value })}
                options={[
                  { value: '16:9', label: t('Landscape 16:9') },
                  { value: '9:16', label: t('Vertical 9:16') },
                ]}
              />
            </label>
            <label>{t('Position')}
              <DawSelect
                compact
                ariaLabel={t('Karaoke lyric position')}
                value={karaokeStyle.lyric_position}
                onChange={value => updateKaraokeStyle({ lyric_position: value })}
                options={[
                  { value: 'bottom', label: t('Bottom') },
                  { value: 'center', label: t('Center') },
                  { value: 'top', label: t('Top') },
                ]}
              />
            </label>
            <label>{t('Font size')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={36} max={96} integer value={karaokeStyle.font_size} onCommit={val => updateKaraokeStyle({ font_size: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
            <label>{t('Lane spacing')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={52} max={112} integer value={karaokeStyle.lane_spacing} onCommit={val => updateKaraokeStyle({ lane_spacing: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
            <label>{t('Outline')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={0} max={8} integer value={karaokeStyle.outline_width} onCommit={val => updateKaraokeStyle({ outline_width: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
            <label>{t('Shadow')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={0} max={6} integer value={karaokeStyle.shadow_depth} onCommit={val => updateKaraokeStyle({ shadow_depth: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
            <label>{t('Letter spacing')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={0} max={8} integer value={karaokeStyle.letter_spacing} onCommit={val => updateKaraokeStyle({ letter_spacing: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
            <label>{t('Multi-track font step')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={0} max={12} integer value={karaokeStyle.lane_font_step} onCommit={val => updateKaraokeStyle({ lane_font_step: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
          </div>

          <div className="karaoke-modal-group">
            <div className="karaoke-modal-group-title">{t('Colors & Background')}</div>
            <label>{t('Sung')}<DawColorSwatch showHex value={karaokeStyle.sung_color} onChange={val => updateKaraokeStyle({ sung_color: val })} ariaLabel={t('Sung')} /></label>
            <label>{t('Unsung')}<DawColorSwatch showHex value={karaokeStyle.unsung_color} onChange={val => updateKaraokeStyle({ unsung_color: val })} ariaLabel={t('Unsung')} /></label>
            <label>{t('Primary')}<DawColorSwatch showHex ariaLabel={t('Karaoke primary color')} value={karaokeStyle.primary_color} onChange={val => updateKaraokeStyle({ primary_color: val })} /></label>
            <label>{t('Accent')}<DawColorSwatch showHex ariaLabel={t('Karaoke accent color')} value={karaokeStyle.accent_color} onChange={val => updateKaraokeStyle({ accent_color: val })} /></label>
            <label>{t('Theme')}
              <DawSelect
                compact
                ariaLabel={t('Karaoke background theme')}
                value={karaokeStyle.background_theme}
                onChange={value => updateKaraokeStyle({ background_theme: value })}
                options={[
                  { value: 'midnight', label: t('Midnight') },
                  { value: 'ember', label: t('Ember') },
                  { value: 'forest', label: t('Forest') },
                  { value: 'monochrome', label: t('Monochrome') },
                ]}
              />
            </label>
            <label>{t('Effect')}
              <DawSelect
                compact
                ariaLabel={t('Karaoke background effect')}
                value={karaokeStyle.background_effect}
                onChange={value => updateKaraokeStyle({ background_effect: value })}
                options={[
                  { value: 'clean', label: t('Clean gradient') },
                  { value: 'texture', label: t('Animated texture') },
                  { value: 'grid', label: t('Studio grid') },
                  { value: 'stage', label: t('Stage light beams') },
                  { value: 'aurora', label: t('Aurora ribbons') },
                  { value: 'broadcast', label: t('Broadcast scanline') },
                  { value: 'minimal_card', label: t('Minimal lyric card') },
                  { value: 'vertical_card', label: t('Vertical lyric card') },
                  { value: 'vinyl', label: t('Vinyl spectrum') },
                  { value: 'stage_pulse', label: t('Live stage pulse') },
                ]}
              />
            </label>
            <label>{t('Visualizer')}
              <DawSelect
                compact
                ariaLabel={t('Karaoke visualizer')}
                value={karaokeStyle.visualizer}
                onChange={value => updateKaraokeStyle({ visualizer: value })}
                options={[
                  { value: 'off', label: t('Off') },
                  { value: 'waveform', label: t('Audio waveform') },
                  { value: 'spectrum', label: t('Frequency spectrum') },
                ]}
              />
            </label>
            <label>{t('Visual color')}<DawColorSwatch showHex value={karaokeStyle.visualizer_color} onChange={val => updateKaraokeStyle({ visualizer_color: val })} ariaLabel={t('Visual color')} /></label>
            <label>{t('Visual height')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={72} max={240} integer value={karaokeStyle.visualizer_height} onCommit={val => updateKaraokeStyle({ visualizer_height: val })} />
                <span className="bdf-unit-suffix" aria-hidden="true">px</span>
              </span>
            </label>
            <label>{t('Visual opacity')}
              <span className="bdf-unit-input">
                <DraftNumberInput min={20} max={90} integer value={Math.round(karaokeStyle.visualizer_opacity * 100)} onCommit={val => updateKaraokeStyle({ visualizer_opacity: Number((val / 100).toFixed(2)) })} />
                <span className="bdf-unit-suffix" aria-hidden="true">%</span>
              </span>
            </label>
            <label>{t('Visual position')}
              <DawSelect
                compact
                ariaLabel={t('Karaoke visual position')}
                value={karaokeStyle.visualizer_position}
                onChange={value => updateKaraokeStyle({ visualizer_position: value })}
                options={[
                  { value: 'bottom', label: t('Bottom') },
                  { value: 'center', label: t('Center') },
                  { value: 'top', label: t('Top') },
                ]}
              />
            </label>
          </div>
        </div>
        <div className="karaoke-modal-toggles">
          <DawCheckbox className="check-row" checked={karaokeStyle.lyric_bold} onChange={checked => updateKaraokeStyle({ lyric_bold: checked })} label={t('Bold')} />
          <DawCheckbox className="check-row" checked={karaokeStyle.background_motion} onChange={checked => updateKaraokeStyle({ background_motion: checked })} label={t('Motion')} />
          <DawCheckbox className="check-row" checked={karaokeStyle.show_title} onChange={checked => updateKaraokeStyle({ show_title: checked })} label={t('Title')} />
          <DawCheckbox className="check-row" checked={karaokeStyle.show_brand} onChange={checked => updateKaraokeStyle({ show_brand: checked })} label={t('Brand')} />
        </div>
      </DawModal>
    </aside>
  )
}

export default memo(RenderPanel)
