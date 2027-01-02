export type TrackType = 'vocal' | 'accompaniment' | 'audio' | 'midi' | 'ai_instrument'

export interface Phoneme {
  symbol: string
  start_ms: number
  duration_ms: number
  is_vowel: boolean
  locked: boolean
}

export interface PronunciationCandidate {
  syllable: string
  label: string
  token: string
  is_default: boolean
  source: string
  renderable: boolean
}

export interface PronunciationNotePayload {
  note_id: string
  lyric: string
  phonemes: Phoneme[]
  symbols: string[]
}

export type HarmonyMode = 'third_up' | 'third_down' | 'fifth_up' | 'fifth_down' | 'octave_up' | 'octave_down'

export interface HarmonyGenerateOptions {
  mode: HarmonyMode
  delay_ticks: number
  volume: number
  scale_root: number
  scale_type: string
}

export interface Note {
  id: string
  start_ticks: number
  duration_ticks: number
  pitch: number
  lyric: string
  lyric_verses?: Record<string, string>
  language?: string | null
  velocity: number
  phonemes: Phoneme[]
  pitch_curve: { offset_ms: number; cents: number }[]
  pitch_snap_first?: boolean
  pitch_modulation?: number
  vibrato?: { start_ratio: number; depth_cents: number; frequency_hz: number; phase: number; attack_ratio?: number; release_ratio?: number } | null
  techniques: string[]
  clip_id?: string | null
}

export interface EnvelopePoint {
  ticks: number
  value: number
  curve: string
  voiced?: boolean | null
  absolute_pitch?: number | null
}

export interface VocalAutomation {
  pitch_cents: EnvelopePoint[]
  dynamic: EnvelopePoint[]
  air: EnvelopePoint[]
  falsetto: EnvelopePoint[]
  tension: EnvelopePoint[]
  energy: EnvelopePoint[]
  gender?: EnvelopePoint[]
  volume: EnvelopePoint[]
  pan: EnvelopePoint[]
}


export interface TimedLyric {
  text: string
  start: number
  end: number
}

export interface WarpMarker {
  id: string
  source_seconds: number
  target_seconds: number
  target_ticks?: number | null
}

export interface AudioClip {
  id: string
  path: string
  start_ticks: number
  duration_ticks?: number | null
  offset_ticks?: number
  fade_in_ticks?: number
  fade_out_ticks?: number
  gain_db?: number
  disabled?: boolean
  label?: string
  color?: string | null
  transcribed_lyrics?: TimedLyric[]
  analyzed_bpm?: number | null
  beat_times?: number[]
  downbeat_times?: number[]
  processing_history?: Record<string, unknown>[]
  warp_active?: boolean
  warp_mode?: string
  warp_slide_seconds?: number
  warp_slide_ticks?: number | null
  warp_markers?: WarpMarker[]
  warp_source?: Record<string, unknown> | null
  created_by_job_id?: string | null
  updated_by_job_id?: string | null
}

export type MidiArticulation = 'smart' | 'general' | 'legato' | 'glissando' | 'pizzicato' | 'tremolo' | 'scoop' | 'arp-fall' | 'mute'

export interface MidiNote {
  id: string
  start_ticks: number
  duration_ticks: number
  pitch: number
  velocity: number
  articulation?: MidiArticulation
}

export interface MidiControlPoint {
  id: string
  tick: number
  value: number
}

export interface VocalClip {
  id: string
  name: string
  start_ticks: number
  duration_ticks: number
  disabled?: boolean
  color?: string | null
  render_path?: string | null
  render_revision?: number
  render_fingerprint?: string | null
  render_preroll_seconds?: number
  automation?: VocalAutomation
}

export interface MidiClip {
  id: string
  name: string
  start_ticks: number
  duration_ticks: number
  notes: MidiNote[]
  controller_curves?: Record<string, MidiControlPoint[]>
  disabled?: boolean
  color?: string | null
  fade_in_ticks?: number
  fade_out_ticks?: number
}

export function cloneMidiControllerCurves(curves: Record<string, MidiControlPoint[]> | undefined) {
  const output: Record<string, MidiControlPoint[]> = {}
  for (const [key, points] of Object.entries(curves || {})) {
    output[key] = (points || []).map(point => ({ ...point, id: `midicc_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}` })).sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
  }
  return output
}

export function midiControllerValueAt(points: MidiControlPoint[] | undefined, tick: number) {
  const ordered = (points || []).slice().sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
  if (!ordered.length) return 0
  if (tick <= ordered[0].tick) return ordered[0].value
  if (tick >= ordered[ordered.length - 1].tick) return ordered[ordered.length - 1].value
  let before = ordered[0]
  let after = ordered[ordered.length - 1]
  for (const point of ordered) {
    if (point.tick <= tick) before = point
    if (point.tick >= tick) { after = point; break }
  }
  if (after.tick === before.tick) return after.value
  return before.value + (after.value - before.value) * ((tick - before.tick) / (after.tick - before.tick))
}

export function sliceMidiControllerCurves(curves: Record<string, MidiControlPoint[]> | undefined, startTick: number, endTick: number) {
  const output: Record<string, MidiControlPoint[]> = {}
  const start = Math.max(0, Math.round(startTick))
  const end = Math.max(start, Math.round(endTick))
  if (end <= start) return output
  for (const [key, rawPoints] of Object.entries(curves || {})) {
    const byTick = new Map<number, number>()
    byTick.set(0, Math.round(midiControllerValueAt(rawPoints, start)))
    byTick.set(end - start, Math.round(midiControllerValueAt(rawPoints, end)))
    for (const point of rawPoints || []) {
      if (point.tick >= start && point.tick <= end) byTick.set(point.tick - start, point.value)
    }
    const points = [...byTick.entries()]
      .filter(([tick]) => tick >= 0 && tick <= end - start)
      .sort((a, b) => a[0] - b[0])
      .map(([tick, value]) => ({ id: `midicc_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`, tick, value }))
    if (points.length) output[key] = points
  }
  return output
}

export type BreathTimbre = 'soft' | 'natural' | 'strong'

export interface Breath {
  id: string
  start_ticks: number
  duration_ticks: number
  intensity: number
  timbre: BreathTimbre
}

export interface EQ3Band {
  frequency_hz: number
  gain_db: number
  q: number
}

export interface EQ3Settings {
  low: EQ3Band
  mid: EQ3Band
  high: EQ3Band
}

export interface CompressorSettings {
  threshold_db: number
  ratio: number
  attack_ms: number
  release_ms: number
  makeup_db: number
  knee_db: number
}

export interface LimiterSettings {
  gain_db: number
  ceiling_db: number
  attack_ms: number
  release_ms: number
}

export interface VocalEQSettings {
  preset: 'choir' | 'backing' | 'lead' | 'bright'
}

export interface DeEsserSettings {
  threshold_db: number
  frequency_hz: number
  listen: boolean
}

export interface ReverbSettings {
  preset: 'room' | 'hall' | 'church' | 'cinematic'
  wet_percent: number
}

export type BuiltInEffectType = 'eq3' | 'vocal_compressor' | 'studio_reverb' | 'vocal_deesser' | 'vocal_eq' | 'master_limiter'
export type PluginParameterScalar = number | boolean | string

export interface ExternalPluginParameterMetadata {
  name: string
  label?: string
  units?: string
  minimum?: number | null
  maximum?: number | null
  default_value?: PluginParameterScalar | null
  default_raw_value?: number | null
  step_size?: number | null
  discrete?: boolean
  boolean?: boolean
  type?: 'number' | 'boolean' | 'string'
  options?: string[]
}

export interface ExternalPluginSettings {
  path: string
  format: 'vst3' | 'audio_unit'
  name: string
  plugin_name?: string
  kind: 'effect' | 'instrument' | 'unknown'
  vendor?: string
  category?: string
  version?: string
  parameters: Record<string, PluginParameterScalar>
  parameter_metadata?: ExternalPluginParameterMetadata[]
}

export interface PluginDescriptor {
  id: string
  path: string
  format: 'vst3' | 'audio_unit'
  name: string
  plugin_name?: string
  kind: 'effect' | 'instrument' | 'unknown'
  vendor?: string
  category?: string
  version?: string
  parameters: ExternalPluginParameterMetadata[]
  parameter_errors?: string[]
}

export interface PluginHostCapabilities {
  host: string
  available: boolean
  version?: string | null
  fixture: boolean
  host_error?: string
  install_hint: string
  formats: string[]
  supports_effects: boolean
  supports_instruments: boolean
  instrument_insert_support: boolean
  scan_environment_variable: string
  standard_directories: { path: string; exists: boolean; source: string }[]
  limitations: string[]
}

export interface PluginScanResult {
  host: PluginHostCapabilities
  directories: { path: string; exists: boolean }[]
  plugins: PluginDescriptor[]
  errors: { path: string; error: string }[]
  candidate_count: number
  truncated: boolean
  timed_out: boolean
  elapsed_seconds: number
}

export interface EffectInstance {
  id: string
  type: BuiltInEffectType | 'external_plugin'
  active: boolean
  bypassed: boolean
  eq3?: EQ3Settings | null
  vocal_compressor?: CompressorSettings | null
  studio_reverb?: ReverbSettings | null
  vocal_deesser?: DeEsserSettings | null
  vocal_eq?: VocalEQSettings | null
  master_limiter?: LimiterSettings | null
  external_plugin?: ExternalPluginSettings | null
}

export interface SendRoute {
  id: string
  target_bus_id: string
  level: number
}

export interface BusTrack {
  id: string
  type: 'bus'
  name: string
  color: string
  mute: boolean
  volume: number
  pan: number
  output_target?: string
  sends?: SendRoute[]
  effects?: EffectInstance[]
}

export interface UnisonVoice {
  id: string
  voice_id: string
  reference_voice_path?: string | null
  gain: number
}

export interface InstrumentUnisonLayer {
  id: string
  instrument_name: string
  gain: number
}

export interface FrozenTrackState {
  audio_path: string
  audio_clip_id: string
  sample_rate: number
  duration_ticks: number
  source_hash: string
  context_hash: string
  frozen_at: number
  baked?: string[]
  not_baked?: string[]
}

export interface Track {
  id: string
  name: string
  type: TrackType
  color: string
  voice_id: string
  reference_voice_path?: string | null
  unison_enabled?: boolean
  unison_offset_ms?: number
  unison_spread?: number
  unison_voices?: UnisonVoice[]
  openutau_singer?: string
  openutau_phonemizer?: string
  language: string
  notes: Note[]
  clips: AudioClip[]
  midi_clips?: MidiClip[]
  vocal_clips?: VocalClip[]
  automation: VocalAutomation
  breaths: Breath[]
  mute: boolean
  solo: boolean
  volume: number
  pan: number
  output_target?: string
  sends?: SendRoute[]
  effects?: EffectInstance[]
  midi_channel?: number | null
  midi_program?: number | null
  midi_input_device_id?: string | null
  midi_input_device_name?: string | null
  midi_input_channel?: number | null
  midi_input_mode?: 'monophonic' | 'polyphonic'
  midi_monitor_enabled?: boolean
  instrument_name?: string
  instrument_backend?: string
  instrument_unison_enabled?: boolean
  instrument_unison_offset_ms?: number
  instrument_unison_spread?: number
  instrument_unison_layers?: InstrumentUnisonLayer[]
  room_x?: number
  room_distance?: number
  created_by_job_id?: string | null
  render_path?: string | null
  render_revision: number
  render_fingerprint?: string | null
  vocal_render_mode?: 'clip_local' | 'whole_track' | null
  vocal_control_mode?: 'auto' | 'score' | 'melody'
  vocal_pitch_shift?: number
  vocal_auto_shift?: boolean
  vocal_engine?: 'auto' | 'soulx' | 'diffsinger'
  diffsinger_voicebank_id?: string
  diffsinger_vocoder_id?: string
  diffsinger_speaker_mix?: Record<string, number>
  diffsinger_steps?: number
  diffsinger_depth?: number
  diffsinger_language?: string
  frozen?: FrozenTrackState | null
}

export type GridSnapMode = 'fixed' | 'auto-narrow' | 'auto-medium' | 'auto-wide' | 'off'

export interface TimelineState {
  scrollTicks: number
  pxPerBeat: number
  gridDivision?: number
  gridMode?: GridSnapMode
}

export function manualGridDivision(timeline: TimelineState): number {
  return Math.max(1, Math.min(16, Math.round(timeline.gridDivision ?? 4)))
}

export function effectiveGridDivision(timeline: TimelineState, forSnapping = true): number | null {
  const manual = manualGridDivision(timeline)
  const mode = timeline.gridMode ?? 'fixed'
  if (mode === 'off') return forSnapping ? null : manual
  if (mode === 'fixed') return manual
  const targetPx = mode === 'auto-narrow' ? 12 : mode === 'auto-wide' ? 48 : 24
  const candidates = [1, 2, 3, 4, 6, 8, 12, 16]
  return candidates.reduce((best, division) => {
    const spacing = timeline.pxPerBeat / division
    const bestSpacing = timeline.pxPerBeat / best
    return Math.abs(spacing - targetPx) < Math.abs(bestSpacing - targetPx) ? division : best
  }, candidates[0])
}

export function gridStepTicks(timeline: TimelineState, ppq: number, forSnapping = true): number | null {
  const division = effectiveGridDivision(timeline, forSnapping)
  return division === null ? null : Math.max(1, Math.round(ppq / division))
}

export function snapTicksToStep(ticks: number, step: number | null): number {
  if (step === null) return Math.max(0, Math.round(ticks))
  return Math.max(0, Math.round(ticks / step) * step)
}


export interface ChordEvent {
  id: string
  start_ticks: number
  duration_ticks: number
  root: number
  quality: string
  bass_pc?: number | null
}

export interface ChordClip {
  id: string
  start_ticks: number
  duration_ticks: number
  chords: ChordEvent[]
  loop_count: number
}

export interface ChordTrackState {
  visible: boolean
  mute: boolean
  solo?: boolean
  volume: number
  clips: ChordClip[]
}

export interface VideoClip {
  id: string
  path: string
  start_ticks: number
  offset_ticks?: number
  duration_ticks: number
  fade_in_ticks?: number
  fade_out_ticks?: number
  gain_db?: number
  scale?: number
  offset_x?: number
  offset_y?: number
  fade_in_ms?: number
  fade_out_ms?: number
  audio_detached?: boolean
  detached_clip_id?: string | null
  duration_seconds?: number
  width?: number
  height?: number
  has_audio?: boolean
  label?: string
}

export interface VideoTrackState {
  visible: boolean
  mute: boolean
  solo: boolean
  volume: number
  clip?: VideoClip | null
}

export interface Project {
  id: string
  schema_version: number
  title: string
  ppq: number
  bpm: number
  tempo_map?: { ticks: number; bpm: number; curve?: 'step' | 'linear'; curve_mid_bpm?: number | null }[]
  time_signature: { numerator: number; denominator: number }
  signature_map?: { bar: number; numerator: number; denominator: number }[]
  chord_track?: ChordTrackState
  video_track?: VideoTrackState
  tracks: Track[]
  buses?: BusTrack[]
  master_effects?: EffectInstance[]
  room_size?: 'studio_8' | 'choir_16' | 'church_30'
  created_at: number
  updated_at: number
  render_job_awareness?: Record<string, number>
  metadata: Record<string, any>
}


export interface UnisonPresetVoice {
  voice_id: string
  reference_voice_path?: string | null
  gain: number
}

export interface InstrumentUnisonPresetLayer {
  instrument_name: string
  gain: number
}

export interface InstrumentUnisonPreset {
  id: string
  name: string
  tags: string[]
  offset_ms: number
  spread: number
  layers: InstrumentUnisonPresetLayer[]
  created_at: number
  updated_at: number
  storage_scope: string
}

export interface UnisonPreset {
  id: string
  name: string
  tags: string[]
  language: string
  created_at: number
  updated_at: number
  offset_ms: number
  spread: number
  voices: UnisonPresetVoice[]
  storage_scope: string
}

export interface BuiltinProjectTemplate {
  id: string
  name: string
  name_zh: string
  description: string
  description_zh: string
  tags: string[]
  track_count: number
  duration_bars: number
  bpm: number
  license_label: string
  provenance: string
  local_only: boolean
}

export interface VoiceProfile {
  id: string
  name: string
  path: string
  created_at: number
  duration_seconds: number
  sample_rate: number
  channels: number
  size_bytes: number
  peak_level: number
  clipping_ratio: number
  rms_dbfs: number
  silence_ratio: number
  voiced_seconds: number
  quality_warnings: string[]
  source_voice_id?: string | null
  trim_start_seconds?: number | null
  trim_end_seconds?: number | null
  origin?: string
  native_language?: string | null
  tags?: string[]
  license_label?: string | null
  pitch_range_low_midi?: number | null
  pitch_range_high_midi?: number | null
  pitch_median_midi?: number | null
}

export interface VoiceRecentEntry {
  voice_id: string
  at: number
}

export interface VoiceLibraryState {
  voices: VoiceProfile[]
  likes: string[]
  recent: VoiceRecentEntry[]
  path: string
  truth: string
}

export interface MediaFile {
  id: string
  name: string
  file_name: string
  path: string
  size: number
  modified_at: number
  valid: boolean
  duration_seconds?: number
  sample_rate?: number
  channels?: number
  error?: string
  tags?: string[]
  folders?: string[]
  display_name?: string
}

export interface FxLibraryEffect {
  key: BuiltInEffectType
  name: string
  vendor: string
  category: string
}

export interface FxChainPreset {
  id: string
  name: string
  vendor: string
  source: 'bdf_studio' | 'user'
  description?: string
  created_at?: number
  updated_at?: number
  effects: EffectInstance[]
}

export interface FxLibraryState {
  effects: FxLibraryEffect[]
  likes: string[]
  recent: { key: BuiltInEffectType; at: number }[]
  chains: FxChainPreset[]
  truth?: string
  path?: string
}

export interface SmartMediaRule {
  field: 'name' | 'file_name' | 'tag' | 'folder' | 'duration_seconds' | 'sample_rate' | 'channels' | 'size' | 'valid'
  operator: string
  value: string
}

export interface SmartMediaCollection {
  id: string
  name: string
  match: 'all' | 'any'
  rules: SmartMediaRule[]
  created_at?: number
  updated_at?: number
}

export interface SoundPoolEntry {
  id: string
  name: string
  prompt: string
  duration_seconds: number
  loop_ready: boolean
  loop_crossfade_ms: number
  loop_beats: number
  pitch: number
  loudness: number
  reference_used: boolean
  file: string
  source_job_id: string
  created_at: number
}

export type RenderMode =
  | 'svs_score'
  | 'svs_melody'
  | 'svc'
  | 'separate'
  | 'vocal2bgm'
  | 'repaint'
  | 'text2music'
  | 'instrument_layer'
  | 'add_layer'
  | 'instrument_render'
  | 'extract_stem'
  | 'cover'
  | 'music_enhance'
  | 'sound_generate'
  | 'speech_generate'

export interface RenderJob {
  id: string
  project_id: string
  track_id?: string | null
  mode: RenderMode
  status: 'queued' | 'running' | 'completed' | 'failed' | 'canceled'
  progress: number
  clip_progress?: Record<string, number>
  message: string
  output_path?: string | null
  diagnostic_path?: string | null
  acoustic_metrics_path?: string | null
  acoustic_metrics?: {
    onset?: { measured_count?: number; unmeasured_count?: number; median_abs_error_ms?: number | null; max_abs_error_ms?: number | null }
    pitch?: { measured_frame_count?: number; median_abs_error_cents?: number | null; p95_abs_error_cents?: number | null }
  } | null
  stage_timings_ms?: Record<string, number>
  error?: string | null
  engine?: string | null
  fixture?: boolean
  created_at: number
  finished_at?: number | null
  clip_id?: string | null
  start_s?: number | null
  end_s?: number | null
  source_start_s?: number | null
  source_end_s?: number | null
  arrangement_start_ticks?: number | null
  duration_seconds?: number | null
  lyrics?: string
  caption?: string
  source_audio?: string | null
  reference_voice?: string | null
  music_track_classes?: string[]
  music_track?: string
  cover_strength?: number | null
  repaint_strength?: number | null
  sound_pitch_shift?: number
  sound_loudness?: number
  sound_loop_ready?: boolean
  sound_loop_crossfade_ms?: number
  sound_loop_beats?: number
  speech_voice?: string
  speech_voices?: string[]
  speech_rows?: Array<Record<string, unknown>>
  speech_speed?: number
  speech_pitch?: number
  speech_loudness?: number
  pitch_shift?: number
  auto_shift?: boolean
  custom_instrument?: string
  use_full_project_context?: boolean
  candidate_group_id?: string
  candidate_index?: number
  add_layer_adopted_clip_id?: string | null
  enhance_key?: string
  enhance_key_confidence?: number
  enhance_key_source?: string
  enhance_bpm?: number
  enhance_adopted_clip_id?: string | null
  enhance_placement?: 'new_track' | 'replace' | ''
  enhance_source_snapshot?: {
    range_start_ticks?: number
    range_end_ticks?: number
    audio_clip_ids?: string[]
    midi_clip_ids?: string[]
    chord_clip_ids?: string[]
    vocal_notes?: Record<string, string[]>
    video_audio?: boolean
    frozen_track_ids?: string[]
    chord_looped_clip_ids?: string[]
  }
  music_backend?: 'auto' | 'acestep' | 'flash'
  auto_extract_vocal_midi?: boolean
  expression_mode?: string
  predicted_f0_path?: string | null
}

export interface LoudnessHistoryPoint {
  time: number
  momentary: number
  shortTerm: number
}

export interface LoudnessReading {
  available: boolean
  exact48k: boolean
  sampleRate: number
  momentary: number
  shortTerm: number
  integrated: number
  truePeakDb: number
  maxMomentary: number
  maxShortTerm: number
  history: LoudnessHistoryPoint[]
}

export function projectMasterVolume(project: Project): number {
  const raw = Number(project.metadata?.master_volume ?? 1)
  if (!Number.isFinite(raw)) return 1
  return Math.max(0, Math.min(2, raw))
}

export interface ArrangementScoreSelection {
  startTicks: number
  endTicks: number
  trackIds: string[]
  coveredTrackIds?: string[]
}

export interface RuntimeModelStatus {
  id: string
  name: string
  status: 'ready' | 'partial' | 'missing'
  path: string
  missing: string[]
  detail: string
  installed_voices?: string[]
}

export interface RuntimeLogTail {
  path: string
  exists: boolean
  size_bytes: number
  truncated: boolean
  content: string
}

export interface RuntimeDiagnostics {
  overall_status: 'ready' | 'degraded' | 'missing_required'
  fixture_mode: boolean
  platform: {
    os: string
    system: string
    release: string
    machine: string
    python_version: string
    python_executable: string
  }
  gpu: {
    status: 'ok' | 'warning' | 'unavailable'
    vendor?: 'nvidia' | 'amd' | 'intel' | 'other' | null
    backend?: 'cuda' | 'rocm' | 'directml' | 'cpu'
    nvidia_smi: string | null
    name: string | null
    total_gb: number | null
    free_gb: number | null
    vram_budget_gb: number
    active_engine: string | null
    torch_installed: boolean
    torch_version: string | null
    torch_cuda_version: string | null
    torch_hip_version?: string | null
    driver_version?: string | null
    min_driver_version?: string | null
    driver_ok?: boolean | null
    rocm_supported?: boolean
    directml_supported?: boolean
    compute_supported?: boolean
    driver_download_url?: string | null
    detail: string
  }
  memory: {
    status: 'ok' | 'warning' | 'unknown'
    is_windows: boolean
    physical_total_gb: number | null
    commit_limit_gb: number | null
    pagefile_headroom_gb: number | null
    detail: string
  }
  ffmpeg: {
    status: 'ok' | 'warning' | 'missing'
    ffmpeg_path: string | null
    ffprobe_path: string | null
    version: string | null
    has_rubberband: boolean
    has_subtitles: boolean
    install_hint: string
    detail: string
  }
  models: RuntimeModelStatus[]
  diffsinger?: {
    ready: boolean
    voicebanks_count: number
    vocoders_count: number
    onnxruntime_providers?: string[]
    onnxruntime_gpu_ready?: boolean
    onnxruntime_package_conflict?: boolean
    active_backend?: 'cuda' | 'directml' | 'rocm' | 'cpu'
    warning?: string
    voicebanks: { id: string; name: string; languages: string[]; ready: boolean }[]
    vocoders: { id: string; name: string; source: string; ready: boolean }[]
    error?: string
  }
  setup_commands: {
    official: string
    china_mirror: string
    vocal_official?: string
    vocal_china_mirror?: string
    ffmpeg_install: string
    fluidsynth_install?: string
    windows_msvc: string
  }
  engine_env?: EngineEnvSummary
  warnings: string[]
}

export interface EngineEnvSummary {
  mode: 'bundled' | 'source'
  ai_root: string
  default_ai_root: string
  is_default_ai_root: boolean
  previous_ai_root: string
  previous_ai_root_has_files: boolean
  has_installed_content: boolean
  env_dir: string
  external_dir: string
  cache_dir: string
  python_executable: string
  isolated: boolean
  installed: boolean
  installed_profile: string
  ready: boolean
  abi_compatible: boolean
  needs_upgrade: boolean
  manifest: Record<string, any> | null
  active_diffsinger_backend: string
}

export interface BootstrapInstallState {
  id: string | null
  status: 'idle' | 'running' | 'completed' | 'failed' | 'cancelled'
  profile: 'vocal' | 'full' | 'directml'
  use_china_mirror: boolean
  install_deps: boolean
  progress: number
  stage: string
  started_at: number | null
  finished_at: number | null
  exit_code: number | null
  error: string | null
  logs: string[]
  restart_recommended: boolean
  ai_root?: string
  previous_ai_root?: string
  previous_ai_root_has_files?: boolean
  engine_env_dir?: string
  external_dir?: string
  isolated_engine_env?: boolean
  installed_profile?: string
  engine_abi_compatible?: boolean
  needs_upgrade?: boolean
}

export type SubWindowKind = 'mixer' | 'video' | 'setup' | 'jobs'



export interface DesktopLocalFile {
  desktop_local_file: true
  path: string
  name: string
}

export interface DesktopFileDialogPayload {
  directory?: string
  allow_multiple?: boolean
  save_filename?: string
  file_types?: string[]
}

export interface DesktopFileDialogResult {
  ok: boolean
  canceled: boolean
  paths: string[]
  path?: string | null
  error?: string
}

export interface DesktopExportResult {
  ok: boolean
  path: string
  file_name: string
  size: number
}

export interface SystemUpdateDownloadState {
  status: 'idle' | 'probing' | 'downloading' | 'paused' | 'verifying' | 'ready' | 'error'
  version?: string | null
  file_name?: string | null
  downloaded_bytes: number
  total_bytes: number
  speed_bps: number
  eta_seconds?: number | null
  threads?: number
  active_source?: string | null
  error_code?: 'network_error' | 'checksum_mismatch' | 'insufficient_disk_space' | string | null
  error?: string | null
  required_bytes?: number | null
  available_bytes?: number | null
  has_cached_installer?: boolean
}

export interface SystemUpdateCheckState {
  status: 'idle' | 'checking' | 'current' | 'update_available' | 'unavailable'
  current_version: string
  latest_version?: string | null
  tag_name?: string | null
  html_url?: string | null
  published_at?: string | null
  release_notes?: string | null
  asset_name?: string | null
  asset_url?: string | null
  asset_size?: number | null
  asset_sha256?: string | null
  checked_at?: number | null
  last_checked_at?: number | null
  error?: string | null
  auto_check?: boolean
  ignored_version?: string | null
  is_ignored?: boolean
  can_auto_install?: boolean
  cache_dir?: string | null
  download?: SystemUpdateDownloadState
}

export interface HandoffSettings {
  enabled: boolean
  directory: string
  auto_mirror_renders: boolean
  auto_mirror_exports: boolean
  watch_enabled: boolean
  settings_error?: string
}

export interface HandoffHotfolderItem {
  path: string
  file_name: string
  size: number
  action: string
  message: string
  detected_at?: number
}

export interface HandoffEvent {
  type: string
  time: number
  payload: Record<string, unknown>
}

export interface HandoffStatus {
  settings: HandoffSettings
  directory_valid: boolean
  directory_error: string
  watcher_running: boolean
  events: HandoffEvent[]
  recent_hotfolder: HandoffHotfolderItem[]
  truth_boundary: string
}

export interface HandoffArtifact {
  root?: string
  directory?: string
  primary_path: string
  primary_url?: string
  files: { role: string; path: string; file_name: string; size: number; mtime_ns?: number; sha256: string }[]
  manifest_path?: string
  zip_path?: string
  copied?: boolean
  mirrored_at?: number
  kind?: string
  truth_boundary?: string
}

export interface DesktopCapabilities {
  desktop_mode: boolean
  backend: string
  supports_subwindows: boolean
  frameless: boolean
  window_chrome: 'frameless' | 'native' | 'browser'
  window_state_persistence?: boolean
  restore_subwindows?: boolean
  native_file_dialogs?: boolean
  dirty_close_guard?: boolean
  open_windows: SubWindowKind[]
  available_kinds: SubWindowKind[]
}

export interface FlashStatus {
  available: boolean
  base_url: string | null
  version: string | null
  readiness: string
  busy: boolean
  current: unknown
  queued_count: number
  lm_backend?: string | null
  flash_precision?: string | null
  audio_backend?: string | null
  audio_device?: string | null
  warmup_seconds?: number | null
  error: string
  install_url: string
  license_notice: string
}

export interface FlashAbcExport {
  abc: string
  lyrics: string
  bpm: number
  keyscale: string
  abc_key: string
  timesignature: number
  meter: string
  duration_seconds: number
  bar_count: number
  note_count: number
  chord_count: number
  track_id: string | null
  warnings: string[]
}

export interface FlashSessionEvent {
  seq: number
  event: string
  metadata?: Record<string, unknown>
  text?: string
  start?: number
  end?: number
  message?: string
}

export interface SoulxWorkerStatus {
  alive: boolean
  enabled?: boolean
  pid: number | null
  mode: string | null
  model_path: string | null
  renders_completed: number
  warm_hits: number
  idle_timeout_s: number
  last_used_at: number | null
  device: string
}

export interface DiffSingerMelSpec {
  sample_rate: number
  hop_size: number
  win_size: number
  fft_size: number
  num_mel_bins: number
  mel_fmin: number
  mel_fmax: number
  mel_base: string
  mel_scale: string
}

export interface DiffSingerVoicebank {
  id: string
  name: string
  author: string
  root_dir: string
  config_dir: string
  config_path: string
  languages: string[]
  speakers: string[]
  bundled_vocoder_id?: string | null
  has_dur: boolean
  has_linguistic: boolean
  has_pitch: boolean
  has_variance: boolean
  mel_spec: DiffSingerMelSpec
  variance_capabilities: Record<string, unknown>
  ready: boolean
  warnings: string[]
}

export interface DiffSingerVocoder {
  id: string
  name: string
  root_dir: string
  config_path: string
  model_path: string
  mel_spec: DiffSingerMelSpec
  pitch_controllable: boolean
  ready: boolean
  source: string
}

export interface DiffSingerPredictedF0 {
  voicebank_id: string
  voicebank_name: string
  frame_ms: number
  times: number[]
  f0_hz: (number | null)[]
  pitch_midi: number[]
  phoneme_timings: {
    note_id: string
    symbol: string
    start_ms: number
    duration_ms: number
    duration_frames: number
    is_vowel: boolean
  }[]
  path?: string
}

export interface OpenCatalogItem {
  id: string
  category: 'diffsinger_voicebank' | 'diffsinger_vocoder' | 'gm_soundfont'
  name: string
  name_zh: string
  version: string
  size_bytes: number
  url: string
  mirror_url?: string
  sha256?: string
  filename?: string
  license: string
  license_url?: string
  languages?: string[]
  recommended_vocoder_id?: string
  notes?: string
  notes_zh?: string
  installed: boolean
  install_path?: string
  job?: {
    state: string
    progress: number
    downloaded_bytes?: number
    total_bytes?: number
    message?: string
    error?: string
  }
}

