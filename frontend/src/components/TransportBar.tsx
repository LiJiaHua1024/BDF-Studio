import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { createPortal } from 'react-dom'
import {
  ArrowRightToLine,
  Circle,
  CircleHelp,
  Copy,
  Download,
  FileAudio2,
  FileCode2,
  FileMusic,
  Folder,
  FolderOpen,
  Keyboard,
  Languages,
  Layers,
  Mic,
  MoreHorizontal,
  Pause,
  Piano,
  Play,
  Plus,
  Redo2,
  Repeat,
  Search,
  SkipBack,
  SlidersHorizontal,
  SlidersVertical,
  Square,
  Star,
  Tag,
  Trash2,
  Undo2,
  Upload,
  X,
} from 'lucide-react'
import { api, authedFetch, importAudioClip } from '../api'
import { subscribeServerEvent } from '../eventStream'
import { safeStorageGet, safeStorageGetAllowedNumber, safeStorageGetFiniteNumber, safeStorageSet } from '../safeStorage'
import {
  desktopSessionToken,
  isDesktopWebView,
  isFramelessDesktopChrome,
  isTauriDesktop,
  openDesktopFileDialog,
  saveDesktopFileDialog,
  startDesktopWindowDragging,
  toggleMaximizeCurrentDesktopWindow,
} from '../desktopBridge'
import { tr, useI18n } from '../i18n'
import type { BuiltinProjectTemplate, DesktopLocalFile, LoudnessReading, Project } from '../types'
import { builtinTemplateDescription, builtinTemplateName } from '../welcomeTemplates'
import type { StudioDrawerTab } from './StudioDock'
import { beatUnitTicks, measurePosition, normalizedTempoMap, tickDurationSeconds, ticksToSeconds } from '../tempo'
import { formatChord, isImeComposing, isShortcutCaptureEvent, matchesShortcut, shortcutBindings } from '../shortcuts'
import { useShortcutVersion } from '../shortcutHooks'
import { DawCheckbox, DawSelect, DraftNumberInput, MetronomeIcon, dawConfirm } from './daw'
import { BdfStudioMark, DesktopWindowBrand, DesktopWindowControls } from './DesktopWindowChrome'
import { CompactLoudnessMeter } from './LoudnessMeter'
import LatencyCalibrationWizard, { qualityLabelKey, type LatencyCalibrationMeasurement } from './LatencyCalibrationWizard'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { buildRecordingAudioConstraints } from '../recordingConstraints'
import type { MidiClockStatusSnapshot } from '../midiClock'

interface ProjectSummary { id: string; title: string; bpm?: number | null; track_count?: number; updated_at?: number; pinned?: boolean; tags?: string[]; folders?: string[]; corrupt?: boolean; openable?: boolean; file_name?: string; error?: string }
interface Props {
  project: Project
  projects: ProjectSummary[]
  playing: boolean
  playheadTicks: number
  loopEnabled?: boolean
  loopRange?: { start: number; end: number } | null
  followPlayback?: boolean
  metronomeEnabled?: boolean
  canUndo: boolean
  canRedo: boolean
  undoDepth: number
  onPlayToggle(continueFromPause?: boolean): void
  onStop(): void
  onBackToStart?(): void
  onSeek(ticks: number): void
  onLoopToggle?(): void
  onFollowToggle?(): void
  onMetronomeToggle?(): void
  onTitleChange(title: string): void
  onCreateBuiltinTemplate?(templateId: string): void
  builtinTemplates?: BuiltinProjectTemplate[]
  projectTransitionBusy?: boolean
  onBpmChange(bpm: number): void
  onTimeSignatureChange(numerator: number, denominator: number): void
  onUndo(): void
  onRedo(): void
  onImportMidi(file: File | DesktopLocalFile): void
  onImportUstx(file: File | DesktopLocalFile): void
  onImportAudio(file: File | DesktopLocalFile): void
  importingAudio?: boolean
  armedTrackId?: string
  recordingTrackEmpty?: boolean
  onRecordingMode?(trackId: string, mode: 'audio' | 'midi'): void
  recordingTrackId?: string
  recordingTrackType?: string
  recordingTrackName?: string
  recordingTrackFrozen?: boolean
  recordingInputDeviceId?: string
  recordingInputChannel?: number
  onAudioInputRefresh?(): void
  midiInputDevices?: { id: string; name: string }[]
  midiAccessState?: 'idle' | 'connecting' | 'connected' | 'denied'
  onConnectMidi?(): void
  midiClockEnabled?: boolean
  midiClockInputId?: string
  midiClockStatus?: MidiClockStatusSnapshot
  onMidiClockEnabledChange?(enabled: boolean): void
  onMidiClockInputChange?(inputId: string): void
  midiRecording?: boolean
  onMidiRecordToggle?(trackIdOverride?: string, punchRange?: { startTicks: number; endTicks: number }): boolean | void
  virtualKeyboardActive?: boolean
  virtualKeyboardOctave?: number
  virtualKeyboardVelocity?: number
  onVirtualKeyboardToggle?(): void
  mixerOpen?: boolean
  onMixerToggle?(): void
  saveState: 'saved' | 'saving' | 'error'
  saveError: string
  onRetrySave(): void
  onOpenProject(projectId: string): void
  onNewProject(): Promise<boolean>
  onDuplicateProject(projectId?: string): void
  onDeleteProject(projectId?: string): void
  onUpdateProjectOrganization(projectId: string, patch: { pinned?: boolean; tags?: string[]; folders?: string[] }): void
  onInstantiateTemplate(templateId: string): void
  studioDrawerOpen?: boolean
  studioDrawerTab?: StudioDrawerTab | null
  onOpenExport?(): void
  onToggleStudioDrawer?(): void
  onShortcutHelp?(): void
  getLoudness?(): LoudnessReading
  onResetLoudness?(): void
  registerRecordingController?: (ctrl: { cancelActiveRecording: () => void; onLoopBoundary: (endTicks: number) => void } | null) => void
}


async function withTimeout<T>(promise: Promise<T>, milliseconds: number, label: string): Promise<T> {
  let timeoutId = 0
  const timeout = new Promise<T>((_resolve, reject) => {
    timeoutId = window.setTimeout(() => reject(new Error(`${label} timed out`)), milliseconds)
  })
  try {
    return await Promise.race([promise, timeout])
  } finally {
    window.clearTimeout(timeoutId)
  }
}

function encodeWav(buffer: AudioBuffer): Blob {
  const channels = Math.min(2, buffer.numberOfChannels || 1)
  const sampleRate = Math.max(8000, Math.round(buffer.sampleRate || 44100))
  const frames = buffer.length
  const bytesPerSample = 2
  const dataSize = frames * channels * bytesPerSample
  const output = new ArrayBuffer(44 + dataSize)
  const view = new DataView(output)
  const writeText = (offset: number, text: string) => { for (let index = 0; index < text.length; index++) view.setUint8(offset + index, text.charCodeAt(index)) }
  writeText(0, 'RIFF')
  view.setUint32(4, 36 + dataSize, true)
  writeText(8, 'WAVE')
  writeText(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, channels, true)
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * channels * bytesPerSample, true)
  view.setUint16(32, channels * bytesPerSample, true)
  view.setUint16(34, 16, true)
  writeText(36, 'data')
  view.setUint32(40, dataSize, true)
  const channelData = Array.from({ length: channels }, (_item, index) => buffer.getChannelData(index))
  let offset = 44
  for (let frame = 0; frame < frames; frame++) {
    for (let channel = 0; channel < channels; channel++) {
      const sample = Math.max(-1, Math.min(1, channelData[channel][frame] || 0))
      view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true)
      offset += 2
    }
  }
  return new Blob([output], { type: 'audio/wav' })
}

function extractAudioBufferChannel(decoder: BaseAudioContext, buffer: AudioBuffer, channelIndex: number): AudioBuffer {
  const output = decoder.createBuffer(1, buffer.length, buffer.sampleRate)
  output.copyToChannel(buffer.getChannelData(channelIndex), 0)
  return output
}

function trimAudioBuffer(decoder: BaseAudioContext, buffer: AudioBuffer, trimSeconds: number): AudioBuffer {
  if (trimSeconds <= 0) return buffer
  const trimFrames = Math.floor(trimSeconds * buffer.sampleRate)
  if (trimFrames <= 0) return buffer
  const minimumFrames = Math.max(1, Math.floor(buffer.sampleRate * 0.05))
  if (buffer.length - trimFrames < minimumFrames) throw new Error(tr('latency compensation consumes the entire recording'))
  const output = decoder.createBuffer(buffer.numberOfChannels, buffer.length - trimFrames, buffer.sampleRate)
  for (let channel = 0; channel < buffer.numberOfChannels; channel++) {
    output.copyToChannel(buffer.getChannelData(channel).subarray(trimFrames), channel)
  }
  return output
}

function cropAudioBuffer(decoder: BaseAudioContext, buffer: AudioBuffer, startSeconds: number, endSeconds: number): AudioBuffer {
  const minimumFrames = Math.max(1, Math.floor(buffer.sampleRate * 0.05))
  const startFrame = Math.max(0, Math.min(buffer.length, Math.round(startSeconds * buffer.sampleRate)))
  const endFrame = Math.max(startFrame, Math.min(buffer.length, Math.round(endSeconds * buffer.sampleRate)))
  if (endFrame - startFrame < minimumFrames) throw new Error(tr('recording stopped before capturing a usable punch range'))
  const output = decoder.createBuffer(buffer.numberOfChannels, endFrame - startFrame, buffer.sampleRate)
  for (let channel = 0; channel < buffer.numberOfChannels; channel++) {
    output.copyToChannel(buffer.getChannelData(channel).subarray(startFrame, endFrame), channel)
  }
  return output
}

function startCountIn(project: Project, playheadTicks: number, bars: number, onBeat: (beat: number, total: number) => void): { promise: Promise<boolean>; cancel(): void } {
  const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext
  const ctx = new AudioContextClass() as AudioContext
  const unit = beatUnitTicks(project, playheadTicks)
  const activeSignature = measurePosition(project, playheadTicks).signature
  const fallbackBeatSeconds = 60 / Math.max(30, project.bpm || 120) * (4 / Math.max(1, activeSignature.denominator || 4))
  const measured = tickDurationSeconds(project, Math.max(0, playheadTicks - unit), unit)
  const beatSeconds = Number.isFinite(measured) && measured > 0.05 ? measured : fallbackBeatSeconds
  const numerator = Math.max(1, activeSignature.numerator || 4)
  const total = Math.max(1, numerator * bars)
  const startAt = ctx.currentTime + 0.06
  const oscillators: OscillatorNode[] = []
  const timers: number[] = []
  let cancelled = false
  let resolvePromise!: (completed: boolean) => void
  const promise = new Promise<boolean>(resolve => { resolvePromise = resolve })
  const finishTimer = window.setTimeout(() => {
    void ctx.close().catch(() => {})
    resolvePromise(!cancelled)
  }, Math.ceil((0.08 + total * beatSeconds + 0.1) * 1000))
  timers.push(finishTimer)
  for (let beat = 0; beat < total; beat++) {
    const at = startAt + beat * beatSeconds
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    const downbeat = beat % numerator === 0
    osc.frequency.value = downbeat ? 1760 : 1175
    gain.gain.setValueAtTime(0.0001, at)
    gain.gain.exponentialRampToValueAtTime(downbeat ? 0.22 : 0.14, at + 0.003)
    gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.055)
    osc.connect(gain).connect(ctx.destination)
    osc.start(at)
    osc.stop(at + 0.065)
    oscillators.push(osc)
    timers.push(window.setTimeout(() => { if (!cancelled) onBeat(beat + 1, total) }, Math.max(0, (at - ctx.currentTime) * 1000)))
  }
  return {
    promise,
    cancel: () => {
      if (cancelled) return
      cancelled = true
      timers.forEach(timer => window.clearTimeout(timer))
      oscillators.forEach(osc => { try { osc.stop(0) } catch {}; try { osc.disconnect() } catch {} })
      void ctx.close().catch(() => {})
      resolvePromise(false)
    },
  }
}

type LatencyEstimateInfo = {
  totalMs: number
  unclampedMs: number
  clamped: boolean
  inputMs: number
  outputMs: number
  outputSource: string
  measuredAt: string
  deviceId?: string
}

function readLatencyEstimateInfo(): LatencyEstimateInfo | null {
  try {
    const parsed = JSON.parse(safeStorageGet('bdf_studio_record_latency_estimate') || 'null')
    if (!parsed || !Number.isFinite(Number(parsed.totalMs)) || !Number.isFinite(Number(parsed.inputMs)) || !Number.isFinite(Number(parsed.outputMs))) return null
    return {
      totalMs: Number(parsed.totalMs),
      unclampedMs: Number.isFinite(Number(parsed.unclampedMs)) ? Number(parsed.unclampedMs) : Number(parsed.inputMs) + Number(parsed.outputMs),
      clamped: Boolean(parsed.clamped),
      inputMs: Number(parsed.inputMs),
      outputMs: Number(parsed.outputMs),
      outputSource: String(parsed.outputSource || ''),
      measuredAt: String(parsed.measuredAt || ''),
      deviceId: parsed.deviceId ? String(parsed.deviceId) : undefined,
    }
  } catch {
    return null
  }
}

type StoredLatencyCalibrationMeasurement = LatencyCalibrationMeasurement & { appliedMs: number }

function readLatencyCalibrationMeasurement(): StoredLatencyCalibrationMeasurement | null {
  try {
    const parsed = JSON.parse(safeStorageGet('bdf_studio_record_latency_acoustic_measurement') || 'null')
    if (!parsed || !Number.isFinite(Number(parsed.latencyMs)) || !Number.isFinite(Number(parsed.appliedMs)) || !Number.isFinite(Number(parsed.confidence))) return null
    return {
      ...parsed,
      latencyMs: Number(parsed.latencyMs),
      appliedMs: Number(parsed.appliedMs),
      confidence: Number(parsed.confidence),
      sampleRate: Number(parsed.sampleRate) || 0,
      measuredAt: String(parsed.measuredAt || ''),
    }
  } catch {
    return null
  }
}

function formatTime(project: Project, ticks: number) {
  const seconds = ticksToSeconds(project, ticks)
  const m = Math.floor(seconds / 60)
  const s = seconds - m * 60
  return `${String(m).padStart(2, '0')}:${s.toFixed(2).padStart(5, '0')}`
}

export default function TransportBar(props: Props) {
  const { locale, toggleLocale, t } = useI18n()
  useShortcutVersion()
  const bindingHint = (id: string) => shortcutBindings(id).map(formatChord).join(' / ')
  const framelessDesktopChrome = isFramelessDesktopChrome()
  const [managerOpen, setManagerOpen] = useState(false)
  const [managerTab, setManagerTab] = useState<'projects' | 'templates'>('projects')
  const [projectSort, setProjectSort] = useState<'updated' | 'title'>('updated')
  const [pinnedOnly, setPinnedOnly] = useState(false)
  const [projectRowMenuId, setProjectRowMenuId] = useState<string | null>(null)
  const [projectRowMenuPos, setProjectRowMenuPos] = useState<{ top: number; left: number } | null>(null)
  const [templates, setTemplates] = useState<any[]>([])
  const [templateName, setTemplateName] = useState('')
  const [templateDescription, setTemplateDescription] = useState('')
  const [templateTags, setTemplateTags] = useState('')
  const [templateMessage, setTemplateMessage] = useState('')
  const [templatePackageBusy, setTemplatePackageBusy] = useState('')
  const [importMenuOpen, setImportMenuOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [tagEditor, setTagEditor] = useState<{ projectId: string; value: string } | null>(null)
  const [folderEditor, setFolderEditor] = useState<{ projectId: string; value: string } | null>(null)
  const [folderFilter, setFolderFilter] = useState('')
  const [recording, setRecording] = useState(false)
  const [recordBusy, setRecordBusy] = useState(false)
  const [recordBusyPhase, setRecordBusyPhase] = useState<'idle' | 'acquiring' | 'saving'>('idle')
  const [recordError, setRecordError] = useState('')
  const [recordElapsed, setRecordElapsed] = useState(0)
  const [recordPrefsOpen, setRecordPrefsOpen] = useState(false)
  const [recordChoiceOpen, setRecordChoiceOpen] = useState(false)
  const [midiClockOpen, setMidiClockOpen] = useState(false)
  const [preCounting, setPreCounting] = useState(false)
  const [countInBeat, setCountInBeat] = useState('')
  const [preCountBars, setPreCountBars] = useState(() => safeStorageGetAllowedNumber('bdf_studio_record_precount_bars', [0, 1, 2], 0))
  const [latencyCompMs, setLatencyCompMs] = useState(() => safeStorageGetFiniteNumber('bdf_studio_record_latency_comp_ms', 0, 0, 500))
  const [latencyEstimateBusy, setLatencyEstimateBusy] = useState(false)
  const [latencyEstimateError, setLatencyEstimateError] = useState('')
  const [latencyEstimate, setLatencyEstimate] = useState<LatencyEstimateInfo | null>(() => readLatencyEstimateInfo())
  const [latencyCalibrationOpen, setLatencyCalibrationOpen] = useState(false)
  const [latencyCalibrationMeasurement, setLatencyCalibrationMeasurement] = useState<StoredLatencyCalibrationMeasurement | null>(() => readLatencyCalibrationMeasurement())
  const [autoPunchEnabled, setAutoPunchEnabled] = useState(() => safeStorageGet('bdf_studio_record_auto_punch') === 'on')
  const recorderRef = useRef<MediaRecorder | null>(null)
  const recordStreamRef = useRef<MediaStream | null>(null)
  const recordStartedAtRef = useRef(0)
  const punchSessionRef = useRef<{ outTicks: number } | null>(null)
  const punchStopTimerRef = useRef<number | null>(null)
  const countInCancelRef = useRef<(() => void) | null>(null)
  const recordingStartedPlaybackRef = useRef(false)
  const recordingDiscardedRef = useRef(false)
  const recordingSessionSeqRef = useRef(0)
  const recordListenerCleanupRef = useRef<(() => void) | null>(null)
  const recordStopRequestedRef = useRef(false)
  const punchTailTimerRef = useRef<number | null>(null)
  const prevProjectIdRef = useRef(props.project.id)
  const latencyCompMsRef = useRef(latencyCompMs)
  latencyCompMsRef.current = latencyCompMs
  const recordingRef = useRef(recording)
  recordingRef.current = recording
  const managerTriggerRef = useRef<HTMLButtonElement | null>(null)
  const managerPopoverRef = useRef<HTMLDivElement | null>(null)
  const projectRowMenuRef = useRef<HTMLDivElement | null>(null)
  const projectRowMenuTriggerRef = useRef<HTMLButtonElement | null>(null)
  const projectRowMenuLayerRef = useRef<{ contains(node: unknown): boolean }>({ contains: () => false })
  const importTriggerRef = useRef<HTMLButtonElement | null>(null)
  const importMenuRef = useRef<HTMLDivElement | null>(null)
  const recordPrefsTriggerRef = useRef<HTMLButtonElement | null>(null)
  const recordPrefsPopoverRef = useRef<HTMLDivElement | null>(null)
  const recordChoiceTriggerRef = useRef<HTMLButtonElement | null>(null)
  const recordChoicePopoverRef = useRef<HTMLDivElement | null>(null)
  const midiClockTriggerRef = useRef<HTMLButtonElement | null>(null)
  const midiClockPopoverRef = useRef<HTMLDivElement | null>(null)
  const midiImportInputRef = useRef<HTMLInputElement | null>(null)
  const templatePackageInputRef = useRef<HTMLInputElement | null>(null)
  const ustxImportInputRef = useRef<HTMLInputElement | null>(null)
  const audioImportInputRef = useRef<HTMLInputElement | null>(null)
  const propsRef = useRef(props)
  propsRef.current = props
  const tempoDragRef = useRef<{ pointerId: number; startY: number; startBpm: number; moved: boolean } | null>(null)
  const suppressTempoClickRef = useRef(false)
  const [signatureEdit, setSignatureEdit] = useState<string | null>(null)
  const [signatureEditError, setSignatureEditError] = useState('')
  // Unmounting a focused input does not dispatch focusout in Chromium, which leaves React's
  // SelectEventPlugin module-level activeElement pointing at the detached input and retains the
  // whole popover subtree. Returning focus to the trigger first clears that reference.
  function restoreManagerTriggerFocus() {
    if (typeof document === 'undefined') return
    const active = document.activeElement
    if (active instanceof HTMLElement && managerPopoverRef.current?.contains(active)) {
      managerTriggerRef.current?.focus()
    }
  }
  function closeManager() {
    restoreManagerTriggerFocus()
    setManagerOpen(false)
  }
  useDismissibleLayer(managerOpen, () => closeManager(), [managerTriggerRef, managerPopoverRef])
  projectRowMenuLayerRef.current = {
    contains: (node: unknown) => {
      if (typeof Node === 'undefined' || !(node instanceof Node)) return false
      if (projectRowMenuRef.current?.contains(node)) return true
      return Boolean(projectRowMenuTriggerRef.current?.contains(node))
    },
  }
  // Registered after the popover layer so Escape closes the row menu first, then the library.
  useDismissibleLayer(
    Boolean(projectRowMenuId),
    () => setProjectRowMenuId(null),
    [projectRowMenuLayerRef as unknown as RefObject<HTMLElement | null>],
    { ignoreSelectors: [] },
  )
  useLayoutEffect(() => {
    if (!projectRowMenuId) {
      setProjectRowMenuPos(null)
      return
    }
    const menu = projectRowMenuRef.current
    const trigger = projectRowMenuTriggerRef.current
    if (!menu || !trigger) return
    const reposition = () => {
      const currentMenu = projectRowMenuRef.current
      const currentTrigger = projectRowMenuTriggerRef.current
      if (!currentMenu || !currentTrigger) return
      const triggerRect = currentTrigger.getBoundingClientRect()
      const menuRect = currentMenu.getBoundingClientRect()
      const margin = 8
      const gap = 4
      const spaceBelow = window.innerHeight - triggerRect.bottom - margin
      const spaceAbove = triggerRect.top - margin
      const openAbove = spaceBelow < menuRect.height && spaceAbove > spaceBelow
      const rawTop = openAbove ? triggerRect.top - gap - menuRect.height : triggerRect.bottom + gap
      const top = Math.max(margin, Math.min(rawTop, Math.max(margin, window.innerHeight - menuRect.height - margin)))
      const rawLeft = triggerRect.right - menuRect.width
      const left = Math.max(margin, Math.min(rawLeft, Math.max(margin, window.innerWidth - menuRect.width - margin)))
      setProjectRowMenuPos(current => (
        current && Math.abs(current.top - top) < 0.5 && Math.abs(current.left - left) < 0.5 ? current : { top, left }
      ))
    }
    reposition()
    window.addEventListener('resize', reposition)
    window.addEventListener('scroll', reposition, true)
    return () => {
      window.removeEventListener('resize', reposition)
      window.removeEventListener('scroll', reposition, true)
    }
  }, [projectRowMenuId])
  useDismissibleLayer(importMenuOpen, () => setImportMenuOpen(false), [importTriggerRef, importMenuRef])
  useDismissibleLayer(recordPrefsOpen, () => setRecordPrefsOpen(false), [recordPrefsTriggerRef, recordPrefsPopoverRef])
  useDismissibleLayer(recordChoiceOpen, () => setRecordChoiceOpen(false), [recordChoiceTriggerRef, recordChoicePopoverRef])
  useDismissibleLayer(midiClockOpen, () => setMidiClockOpen(false), [midiClockTriggerRef, midiClockPopoverRef])

  async function chooseImport(kind: 'midi' | 'ustx' | 'audio') {
    setImportMenuOpen(false)
    const input = kind === 'midi' ? midiImportInputRef.current : kind === 'ustx' ? ustxImportInputRef.current : audioImportInputRef.current
    if (!isDesktopWebView()) {
      input?.click()
      return
    }
    const fileTypes = kind === 'midi'
      ? ['Score files (*.mid;*.midi;*.musicxml;*.xml;*.mxl)']
      : kind === 'ustx'
        ? ['Vocal project files (*.ustx;*.zip;*.ufdata;*.svp)']
        : ['Audio files (*.wav;*.mp3;*.flac;*.ogg;*.m4a;*.aac;*.aiff;*.aif;*.ape)']
    const dialog = await openDesktopFileDialog({ file_types: fileTypes, allow_multiple: false })
    const selected = dialog?.ok && !dialog.canceled ? dialog.path : ''
    if (!selected) {
      if (!dialog) input?.click()
      return
    }
    const name = selected.split(/[\\/]/).pop() || selected
    const localFile: DesktopLocalFile = { desktop_local_file: true, path: selected, name }
    if (kind === 'midi') props.onImportMidi(localFile)
    else if (kind === 'ustx') props.onImportUstx(localFile)
    else props.onImportAudio(localFile)
  }

  function handleImportFile(kind: 'midi' | 'ustx' | 'audio', event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    if (file) {
      if (kind === 'midi') props.onImportMidi(file)
      else if (kind === 'ustx') props.onImportUstx(file)
      else props.onImportAudio(file)
    }
    event.target.value = ''
  }

  const allFolders = Array.from(new Set(props.projects.flatMap(item => item.folders || []))).sort((a, b) => a.localeCompare(b))
  async function finishRecording(blob: Blob, startTicks: number, targetTrackId?: string, inputChannel = 0, punch?: { offsetSeconds: number; durationSeconds: number }, targetProjectId?: string, sessionSeq?: number) {
    const projectId = targetProjectId || propsRef.current.project.id
    const isCurrentSession = () => sessionSeq === undefined || recordingSessionSeqRef.current === sessionSeq
    setRecordBusy(true)
    setRecordError('')
    try {
      if (!blob.size) throw new Error(t('recording contained no audio data'))
      const encoded = await blob.arrayBuffer()
      const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext
      const decoder = new AudioContextClass() as AudioContext
      try {
        const decoded = await withTimeout(decoder.decodeAudioData(encoded.slice(0)), 5000, t('Recording decode'))
        if (!decoded.length || decoded.duration < 0.05) throw new Error(t('recording is too short or empty'))
        let captured = decoded
        if (inputChannel > 0) {
          if (decoded.numberOfChannels < inputChannel) {
            throw new Error(t('Input channel {channel} is unavailable; captured audio contains {count} channels', { channel: inputChannel, count: decoded.numberOfChannels || t('no') }))
          }
          captured = extractAudioBufferChannel(decoder, decoded, inputChannel - 1)
        }
        const compensated = trimAudioBuffer(decoder, captured, latencyCompMsRef.current / 1000)
        if (compensated.duration < 0.05) throw new Error(t('recording is too short after latency compensation'))
        let output = compensated
        if (punch) {
          if (compensated.duration <= punch.offsetSeconds) throw new Error(t('recording stopped before the punch-in range'))
          output = cropAudioBuffer(decoder, compensated, punch.offsetSeconds, Math.min(compensated.duration, punch.offsetSeconds + punch.durationSeconds))
        }
        const wav = encodeWav(output)
        const stamp = new Date().toISOString().replace(/[:.]/g, '-')
        const file = new File([wav], `recording-${stamp}.wav`, { type: 'audio/wav' })
        if (!isCurrentSession() || propsRef.current.project.id !== projectId) return
        await withTimeout(importAudioClip(projectId, file, startTicks, targetTrackId), 30000, t('Recording import'))
      } finally {
        void decoder.close().catch(() => {})
      }
    } catch (error: any) {
      if (isCurrentSession() && propsRef.current.project.id === projectId) {
        setRecordError(error?.message || String(error))
      }
    } finally {
      if (isCurrentSession() && propsRef.current.project.id === projectId) {
        setRecordBusy(false)
      }
    }
  }

  function applyLatencyCalibration(milliseconds: number, measurement: LatencyCalibrationMeasurement) {
    const appliedMs = Math.max(0, Math.min(500, Math.round(milliseconds)))
    const stored: StoredLatencyCalibrationMeasurement = { ...measurement, appliedMs }
    setLatencyCompMs(appliedMs)
    setLatencyCalibrationMeasurement(stored)
    try {
      window.localStorage.setItem('bdf_studio_record_latency_comp_ms', String(appliedMs))
    } catch {
      safeStorageSet('bdf_studio_record_latency_comp_ms', String(appliedMs))
    }
    safeStorageSet('bdf_studio_record_latency_acoustic_measurement', JSON.stringify(stored))
  }

  async function estimateRecordingLatency() {
    setLatencyEstimateError('')
    setRecordError('')
    if (!navigator.mediaDevices?.getUserMedia) {
      setLatencyEstimateError(t('This browser does not expose microphone input for latency estimation'))
      return
    }
    setLatencyEstimateBusy(true)
    let stream: MediaStream | null = null
    let probeContext: AudioContext | null = null
    try {
      const requestedChannel = Math.max(0, Math.min(64, Math.round(props.recordingInputChannel || 0)))
      // RECD-01: both Auto (0) and explicit channels must bypass browser call processing;
      // Chrome AEC/NS/AGC attenuates loopback and tonal recording signals (e.g. 440 Hz).
      const audioConstraints = buildRecordingAudioConstraints(requestedChannel, props.recordingInputDeviceId)
      stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints })
      props.onAudioInputRefresh?.()
      const track = stream.getAudioTracks()[0]
      const settings = track?.getSettings() || {}
      const inputLatencySeconds = Number((settings as MediaTrackSettings & { latency?: number }).latency)
      if (!Number.isFinite(inputLatencySeconds) || inputLatencySeconds < 0) {
        throw new Error(t('This browser did not expose input-device latency; enter compensation manually or use an acoustic loopback measurement'))
      }
      const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext
      probeContext = new AudioContextClass() as AudioContext
      const directOutputLatency = Number(probeContext.outputLatency)
      const outputLatencySeconds = Number.isFinite(directOutputLatency) && directOutputLatency > 0
        ? directOutputLatency
        : Number(probeContext.baseLatency)
      if (!Number.isFinite(outputLatencySeconds) || outputLatencySeconds < 0) {
        throw new Error(t('This browser did not expose output latency; enter compensation manually or use an acoustic loopback measurement'))
      }
      const inputMs = inputLatencySeconds * 1000
      const outputMs = outputLatencySeconds * 1000
      const unclampedMs = inputMs + outputMs
      const totalMs = Math.max(0, Math.min(500, Math.round(unclampedMs)))
      const info: LatencyEstimateInfo = {
        totalMs,
        unclampedMs,
        clamped: totalMs !== Math.round(unclampedMs),
        inputMs,
        outputMs,
        outputSource: Number.isFinite(directOutputLatency) && directOutputLatency > 0 ? 'AudioContext.outputLatency' : 'AudioContext.baseLatency fallback',
        measuredAt: new Date().toISOString(),
        deviceId: settings.deviceId ? String(settings.deviceId) : undefined,
      }
      setLatencyCompMs(totalMs)
      setLatencyEstimate(info)
      safeStorageSet('bdf_studio_record_latency_comp_ms', String(totalMs))
      safeStorageSet('bdf_studio_record_latency_estimate', JSON.stringify(info))
    } catch (error: any) {
      setLatencyEstimateError(error?.message || String(error))
    } finally {
      stream?.getTracks().forEach(track => track.stop())
      if (probeContext) void probeContext.close().catch(() => {})
      setLatencyEstimateBusy(false)
    }
  }

  async function startRecording(targetTrackIdOverride?: string) {
    setRecordError('')
    if (propsRef.current.recordingTrackFrozen) {
      setRecordError(t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: propsRef.current.recordingTrackName || '' }))
      return
    }
    const activePunchRange = autoPunchEnabled ? propsRef.current.loopRange : null
    if (autoPunchEnabled && (!activePunchRange || activePunchRange.end <= activePunchRange.start)) {
      setRecordError(t('Automatic punch recording requires a valid loop range'))
      return
    }
    if (activePunchRange && Math.max(0, Math.round(propsRef.current.playheadTicks)) >= Math.round(activePunchRange.end)) {
      setRecordError(t('Move the playhead before the punch-out locator to use automatic punch recording'))
      return
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setRecordError(t('This browser does not expose microphone recording.'))
      return
    }
    const captureProjectId = propsRef.current.project.id
    const sessionSeq = ++recordingSessionSeqRef.current
    recordingDiscardedRef.current = false
    setRecordBusyPhase('acquiring')
    setRecordBusy(true)
    try {
      const requestedChannel = Math.max(0, Math.min(64, Math.round(props.recordingInputChannel || 0)))
      // RECD-01: both Auto (0) and explicit channels must bypass browser call processing;
      // Chrome AEC/NS/AGC attenuates loopback and tonal recording signals (e.g. 440 Hz).
      const audioConstraints = buildRecordingAudioConstraints(requestedChannel, props.recordingInputDeviceId)
      const stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints })
      if (recordingSessionSeqRef.current !== sessionSeq || recordingDiscardedRef.current || propsRef.current.project.id !== captureProjectId) {
        stream.getTracks().forEach(track => track.stop())
        if (recordStreamRef.current === stream) recordStreamRef.current = null
        if (recordingSessionSeqRef.current === sessionSeq) setRecordBusy(false)
        return
      }
      props.onAudioInputRefresh?.()
      recordStreamRef.current = stream
      const settingsChannelCount = Number(stream.getAudioTracks()[0]?.getSettings().channelCount || 0)
      if (requestedChannel && settingsChannelCount && settingsChannelCount < requestedChannel) {
        throw new Error(t('Input channel {channel} is unavailable; this device exposes {count} channels', { channel: requestedChannel, count: settingsChannelCount }))
      }
      const captureStream = stream
      const mimeType = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'].find(candidate => MediaRecorder.isTypeSupported(candidate))
      const recorder = new MediaRecorder(captureStream, mimeType ? { mimeType } : undefined)
      const chunks: Blob[] = []
      const audioTrack = stream.getAudioTracks()[0]
      let recordingListenersDetached = false
      const detachRecordingListeners = () => {
        if (recordingListenersDetached) return
        recordingListenersDetached = true
        audioTrack?.removeEventListener('ended', handleTrackEnded)
        recorder.removeEventListener('error', handleRecorderError)
        if (recordListenerCleanupRef.current === detachRecordingListeners) recordListenerCleanupRef.current = null
      }
      const interruptRecording = (message: string) => {
        if (recordingSessionSeqRef.current !== sessionSeq) return
        const cancelCountIn = countInCancelRef.current
        countInCancelRef.current = null
        if (cancelCountIn) cancelCountIn()
        detachRecordingListeners()
        clearPunchStopTimer()
        punchSessionRef.current = null
        recordingSessionSeqRef.current += 1
        recordStopRequestedRef.current = false
        if (recorder.state !== 'inactive') {
          try { recorder.stop() } catch {}
        }
        stream.getTracks().forEach(track => { try { track.stop() } catch {} })
        if (recordStreamRef.current === stream) recordStreamRef.current = null
        if (recorderRef.current === recorder) recorderRef.current = null
        recordingStartedPlaybackRef.current = false
        setPreCounting(false)
        setCountInBeat('')
        setRecording(false)
        setRecordBusy(false)
        setRecordBusyPhase('idle')
        setRecordError(message)
      }
      function handleTrackEnded() {
        interruptRecording(t('Recording input was interrupted. Check the input device and try again.'))
      }
      function handleRecorderError() {
        interruptRecording(t('Recording failed because of an audio input error. Check the input device and try again.'))
      }
      recordListenerCleanupRef.current = detachRecordingListeners
      if (audioTrack) audioTrack.addEventListener('ended', handleTrackEnded)
      recorder.addEventListener('error', handleRecorderError)
      const preCountStartTicks = Math.max(0, Math.round(propsRef.current.playheadTicks))
      const targetTrackId = targetTrackIdOverride || props.recordingTrackId
      let captureStartTicks = preCountStartTicks
      let capturePunch: { offsetSeconds: number; durationSeconds: number } | undefined
      recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data) }
      recorder.onstop = () => {
        const isCurrent = recordingSessionSeqRef.current === sessionSeq
        const stopRequested = recordStopRequestedRef.current
        recordStopRequestedRef.current = false
        const discarded = !isCurrent || recordingDiscardedRef.current || !stopRequested
        if (isCurrent) recordingDiscardedRef.current = false
        detachRecordingListeners()
        clearPunchStopTimer()
        punchSessionRef.current = null
        stream.getTracks().forEach(track => track.stop())
        if (recordStreamRef.current === stream) recordStreamRef.current = null
        if (recorderRef.current === recorder) recorderRef.current = null
        if (isCurrent) {
          setPreCounting(false)
          setCountInBeat('')
          setRecording(false)
        }
        if (discarded || propsRef.current.project.id !== captureProjectId) {
          if (isCurrent) {
            setRecordBusy(false)
            setRecordBusyPhase('idle')
            if (!stopRequested) setRecordError(t('Recording input was interrupted. Check the input device and try again.'))
          }
          return
        }
        void finishRecording(new Blob(chunks, { type: recorder.mimeType || mimeType || 'audio/webm' }), captureStartTicks, targetTrackId, requestedChannel, capturePunch, captureProjectId, sessionSeq)
      }
      recorderRef.current = recorder
      const beginCapture = () => {
        if (recordingSessionSeqRef.current !== sessionSeq || recordingDiscardedRef.current || propsRef.current.project.id !== captureProjectId) {
          recordListenerCleanupRef.current?.()
          stream.getTracks().forEach(track => track.stop())
          if (recordStreamRef.current === stream) recordStreamRef.current = null
          if (recorderRef.current === recorder) recorderRef.current = null
          if (recordingSessionSeqRef.current === sessionSeq) {
            setPreCounting(false)
            setCountInBeat('')
            setRecording(false)
            setRecordBusy(false)
          }
          return
        }
        // Recompute live start position and punch offsets after count-in / device acquisition
        // so an already-running transport does not leave stale pre-count offsets.
        const startTicks = Math.max(0, Math.round(propsRef.current.playheadTicks))
        const livePunchRange = autoPunchEnabled ? propsRef.current.loopRange : null
        if (autoPunchEnabled && (!livePunchRange || livePunchRange.end <= livePunchRange.start)) {
          throw new Error(t('Automatic punch recording requires a valid loop range'))
        }
        const punchInTicks = livePunchRange ? Math.max(0, Math.round(livePunchRange.start)) : startTicks
        const punchOutTicks = livePunchRange ? Math.max(punchInTicks + 1, Math.round(livePunchRange.end)) : 0
        if (livePunchRange && startTicks >= punchOutTicks) {
          throw new Error(t('Move the playhead before the punch-out locator to use automatic punch recording'))
        }
        const timingProject = propsRef.current.project
        const effectiveStartTicks = livePunchRange ? Math.max(startTicks, punchInTicks) : startTicks
        capturePunch = livePunchRange
          ? {
              offsetSeconds: Math.max(0, ticksToSeconds(timingProject, effectiveStartTicks) - ticksToSeconds(timingProject, startTicks)),
              durationSeconds: Math.max(0.05, ticksToSeconds(timingProject, punchOutTicks) - ticksToSeconds(timingProject, effectiveStartTicks)),
            }
          : undefined
        captureStartTicks = effectiveStartTicks
        punchSessionRef.current = livePunchRange ? { outTicks: punchOutTicks } : null
        recordStartedAtRef.current = performance.now()
        setRecordElapsed(0)
        recorder.start(250)
        if (capturePunch) {
          if (punchStopTimerRef.current !== null) window.clearTimeout(punchStopTimerRef.current)
          punchStopTimerRef.current = window.setTimeout(() => {
            punchStopTimerRef.current = null
            if (recorderRef.current === recorder && recorder.state !== 'inactive') stopRecording()
          }, Math.max(50, (capturePunch.offsetSeconds + capturePunch.durationSeconds) * 1000 + Math.max(0, latencyCompMsRef.current || 0) + 450))
        }
        setPreCounting(false)
        setCountInBeat('')
        setRecording(true)
        setRecordBusy(false)
        if (!propsRef.current.playing) {
          recordingStartedPlaybackRef.current = true
          propsRef.current.onPlayToggle(true)
        }
      }
      if (preCountBars > 0) {
        setPreCounting(true)
        setRecordBusy(false)
        const countIn = startCountIn(props.project, preCountStartTicks, preCountBars, (beat, total) => setCountInBeat(`${beat}/${total}`))
        let discarded = false
        countInCancelRef.current = () => {
          discarded = true
          countInCancelRef.current = null
          countIn.cancel()
          recordListenerCleanupRef.current?.()
          stream.getTracks().forEach(track => track.stop())
          if (recordStreamRef.current === stream) recordStreamRef.current = null
          if (recorderRef.current === recorder) recorderRef.current = null
          setPreCounting(false)
          setCountInBeat('')
          setRecording(false)
          setRecordBusy(false)
        }
        const completed = await countIn.promise
        countInCancelRef.current = null
        if (!completed || discarded || recordingSessionSeqRef.current !== sessionSeq || recordingDiscardedRef.current || propsRef.current.project.id !== captureProjectId) {
          recordListenerCleanupRef.current?.()
          stream.getTracks().forEach(track => track.stop())
          if (recordStreamRef.current === stream) recordStreamRef.current = null
          if (recorderRef.current === recorder) recorderRef.current = null
          return
        }
      }
      beginCapture()
    } catch (error: any) {
      if (recordingSessionSeqRef.current !== sessionSeq) return
      recordListenerCleanupRef.current?.()
      recordStreamRef.current?.getTracks().forEach(track => track.stop())
      recordStreamRef.current = null
      recorderRef.current = null
      punchSessionRef.current = null
      setPreCounting(false)
      setCountInBeat('')
      setRecording(false)
      setRecordBusy(false)
      setRecordError(error?.message || String(error))
    }
  }

  function clearPunchTailTimer() {
    if (punchTailTimerRef.current !== null) {
      window.clearTimeout(punchTailTimerRef.current)
      punchTailTimerRef.current = null
    }
  }

  function clearPunchStopTimer() {
    clearPunchTailTimer()
    if (punchStopTimerRef.current !== null) {
      window.clearTimeout(punchStopTimerRef.current)
      window.clearInterval(punchStopTimerRef.current)
      punchStopTimerRef.current = null
    }
  }

  function stopRecording() {
    const recorder = recorderRef.current
    if (!recorder || recorder.state === 'inactive') {
      recordStopRequestedRef.current = false
      recordListenerCleanupRef.current?.()
      clearPunchStopTimer()
      punchSessionRef.current = null
      recordStreamRef.current?.getTracks().forEach(track => { try { track.stop() } catch {} })
      recordStreamRef.current = null
      if (recorderRef.current === recorder) recorderRef.current = null
      setPreCounting(false)
      setCountInBeat('')
      setRecording(false)
      setRecordBusy(false)
      setRecordBusyPhase('idle')
      return
    }
    recordStopRequestedRef.current = true
    clearPunchStopTimer()
    punchSessionRef.current = null
    setRecording(false)
    setRecordBusyPhase('saving')
    setRecordBusy(true)
    recorder.stop()
  }

  function triggerAutoPunchStop() {
    if (!recordingRef.current || !punchSessionRef.current) return
    punchSessionRef.current = null
    clearPunchTailTimer()
    const tailMs = Math.max(0, Math.round(latencyCompMsRef.current || 0))
    if (tailMs > 0) {
      punchTailTimerRef.current = window.setTimeout(() => {
        punchTailTimerRef.current = null
        stopRecording()
      }, tailMs)
    } else {
      stopRecording()
    }
  }

  function cancelActiveRecording() {
    countInCancelRef.current?.()
    recordListenerCleanupRef.current?.()
    recordStopRequestedRef.current = false
    clearPunchStopTimer()
    punchSessionRef.current = null
    recordingSessionSeqRef.current += 1
    recordingDiscardedRef.current = true
    const recorder = recorderRef.current
    recorderRef.current = null
    if (recorder && recorder.state !== 'inactive') {
      try { recorder.stop() } catch {}
    }
    recordStreamRef.current?.getTracks().forEach(track => track.stop())
    recordStreamRef.current = null
    recordingStartedPlaybackRef.current = false
    setPreCounting(false)
    setCountInBeat('')
    setRecording(false)
    setRecordBusy(false)
  }

  const cancelActiveRecordingRef = useRef(cancelActiveRecording)
  cancelActiveRecordingRef.current = cancelActiveRecording
  const triggerAutoPunchStopRef = useRef(triggerAutoPunchStop)
  triggerAutoPunchStopRef.current = triggerAutoPunchStop

  function stopRecordingAndPlayback() {
    clearPunchStopTimer()
    const midiActive = Boolean(propsRef.current.midiRecording)
    const countInActive = Boolean(countInCancelRef.current)
    if (!recording && !preCounting && !midiActive && !countInActive) return
    if (countInActive) countInCancelRef.current?.()
    if (recording) stopRecording()
    if (midiActive) propsRef.current.onMidiRecordToggle?.()
    const shouldStopPlayback = propsRef.current.playing || recordingStartedPlaybackRef.current
    recordingStartedPlaybackRef.current = false
    if (shouldStopPlayback) propsRef.current.onStop()
  }

  function handleTransportStop() {
    const midiActive = Boolean(propsRef.current.midiRecording)
    const countInActive = Boolean(countInCancelRef.current)
    if (recording || preCounting || midiActive || countInActive) {
      const willCallStopInHelper = propsRef.current.playing || recordingStartedPlaybackRef.current
      stopRecordingAndPlayback()
      if (!willCallStopInHelper) propsRef.current.onStop()
      return
    }
    propsRef.current.onStop()
  }

  async function startMidiRecording(trackIdOverride?: string) {
    setRecordError('')
    if (propsRef.current.recordingTrackFrozen) {
      setRecordError(t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: propsRef.current.recordingTrackName || '' }))
      propsRef.current.onMidiRecordToggle?.(trackIdOverride)
      return
    }
    const captureProjectId = propsRef.current.project.id
    recordingDiscardedRef.current = false
    const activePunchRange = autoPunchEnabled ? propsRef.current.loopRange : null
    if (autoPunchEnabled && (!activePunchRange || activePunchRange.end <= activePunchRange.start)) {
      setRecordError(t('Automatic punch recording requires a valid loop range'))
      return
    }
    if (activePunchRange && Math.max(0, Math.round(propsRef.current.playheadTicks)) >= Math.round(activePunchRange.end)) {
      setRecordError(t('Move the playhead before the punch-out locator to use automatic punch recording'))
      return
    }
    const beginCapture = () => {
      if (recordingDiscardedRef.current || propsRef.current.project.id !== captureProjectId) return
      const startTicks = Math.max(0, Math.round(propsRef.current.playheadTicks))
      const livePunchRange = autoPunchEnabled ? propsRef.current.loopRange : null
      if (autoPunchEnabled && (!livePunchRange || livePunchRange.end <= livePunchRange.start)) {
        setPreCounting(false)
        setCountInBeat('')
        setRecordError(t('Automatic punch recording requires a valid loop range'))
        return
      }
      const punchInTicks = livePunchRange ? Math.max(0, Math.round(livePunchRange.start)) : startTicks
      const punchOutTicks = livePunchRange ? Math.max(punchInTicks + 1, Math.round(livePunchRange.end)) : 0
      const effectivePunchStartTicks = livePunchRange ? Math.max(startTicks, punchInTicks) : startTicks
      if (livePunchRange && startTicks >= punchOutTicks) {
        setPreCounting(false)
        setCountInBeat('')
        setRecordError(t('Move the playhead before the punch-out locator to use automatic punch recording'))
        return
      }
      setPreCounting(false)
      setCountInBeat('')
      const punch = livePunchRange ? { startTicks: effectivePunchStartTicks, endTicks: punchOutTicks } : undefined
      if (propsRef.current.onMidiRecordToggle?.(trackIdOverride, punch) === false) return
      if (!propsRef.current.playing) {
        recordingStartedPlaybackRef.current = true
        propsRef.current.onPlayToggle(true)
      }
    }
    if (preCountBars <= 0) {
      beginCapture()
      return
    }
    setPreCounting(true)
    const countIn = startCountIn(props.project, Math.max(0, Math.round(props.playheadTicks)), preCountBars, (beat, total) => setCountInBeat(`${beat}/${total}`))
    let discarded = false
    countInCancelRef.current = () => {
      discarded = true
      countInCancelRef.current = null
      countIn.cancel()
      setPreCounting(false)
      setCountInBeat('')
    }
    const completed = await countIn.promise
    countInCancelRef.current = null
    if (!completed || discarded || recordingDiscardedRef.current || propsRef.current.project.id !== captureProjectId) return
    beginCapture()
  }

  function chooseRecordingMode(mode: 'audio' | 'midi') {
    const trackId = props.armedTrackId
    setRecordChoiceOpen(false)
    if (!trackId) return
    props.onRecordingMode?.(trackId, mode)
    if (mode === 'midi') void startMidiRecording(trackId)
    else void startRecording(trackId)
  }

  function toggleRecording() {
    if (recordBusy) return
    if (recordChoiceOpen) {
      setRecordChoiceOpen(false)
      return
    }
    if (recording || preCounting || props.midiRecording) {
      stopRecordingAndPlayback()
      return
    }
    if (props.recordingTrackFrozen) {
      if (props.recordingTrackType === 'vocal' || props.recordingTrackType === 'midi' || props.recordingTrackType === 'ai_instrument') {
        void startMidiRecording()
      } else {
        void startRecording()
      }
      return
    }
    if (props.recordingTrackEmpty && props.armedTrackId && props.recordingTrackType !== 'midi' && props.recordingTrackType !== 'ai_instrument') {
      setManagerOpen(false)
      setImportMenuOpen(false)
      setRecordPrefsOpen(false)
      setMidiClockOpen(false)
      setRecordChoiceOpen(true)
      return
    }
    if (props.recordingTrackType === 'vocal' || props.recordingTrackType === 'midi' || props.recordingTrackType === 'ai_instrument') {
      void startMidiRecording()
      return
    }
    void startRecording()
  }

  const anyRecording = recording || preCounting || Boolean(props.midiRecording)

  useEffect(() => {
    const punch = punchSessionRef.current
    if (!recording || !punch) return
    if (props.playheadTicks >= punch.outTicks) {
      triggerAutoPunchStop()
    }
  }, [recording, props.playheadTicks])

  useEffect(() => {
    if (prevProjectIdRef.current === props.project.id) return
    prevProjectIdRef.current = props.project.id
    cancelActiveRecordingRef.current()
    setBpmDraft(null)
    bpmEditBaselineRef.current = null
    setSignatureEdit(null)
    setSignatureEditError('')
    tempoDragRef.current = null
    suppressTempoClickRef.current = false
  }, [props.project.id])

  useEffect(() => {
    props.registerRecordingController?.({
      cancelActiveRecording: () => cancelActiveRecordingRef.current(),
      onLoopBoundary: (endTicks: number) => {
        if (recordingRef.current && punchSessionRef.current && endTicks >= punchSessionRef.current.outTicks) {
          triggerAutoPunchStopRef.current()
        }
      },
    })
    return () => props.registerRecordingController?.(null)
  }, [props.registerRecordingController])

  useEffect(() => {
    if (!recording) return
    const timer = window.setInterval(() => setRecordElapsed((performance.now() - recordStartedAtRef.current) / 1000), 200)
    return () => window.clearInterval(timer)
  }, [recording])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]') || isShortcutCaptureEvent(event)) return
      if ((matchesShortcut(event, 'transport.play-pause') || matchesShortcut(event, 'transport.continue-play')) && anyRecording) {
        event.preventDefault()
        event.stopImmediatePropagation()
        stopRecordingAndPlayback()
        return
      }
      if (matchesShortcut(event, 'transport.toggle-recording')) {
        event.preventDefault()
        toggleRecording()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  })

  useEffect(() => () => {
    cancelActiveRecordingRef.current()
  }, [])

  useEffect(() => {
    if (!managerOpen) return
    let cancelled = false
    const loadTemplates = () => {
      api.listTemplates().then(items => { if (!cancelled) setTemplates(items) }).catch(() => { if (!cancelled) setTemplates([]) })
    }
    loadTemplates()
    const unsubscribe = subscribeServerEvent('template_library', loadTemplates)
    return () => {
      cancelled = true
      unsubscribe()
    }
  }, [managerOpen])

  async function refreshTemplateList() {
    setTemplates(await api.listTemplates())
  }

  async function saveCurrentTemplate() {
    const name = templateName.trim()
    if (!name) {
      setTemplateMessage(t('Template name is required'))
      return
    }
    try {
      await api.saveProject(props.project)
      const saved = await api.saveTemplate(props.project.id, { name, description: templateDescription, tags: templateTags.split(/[,\uFF0C]/).map(tag => tag.trim()).filter(Boolean) })
      await refreshTemplateList()
      setTemplateName(''); setTemplateDescription(''); setTemplateTags('')
      setTemplateMessage(t('Saved local template “{name}”', { name: saved.name }))
    } catch (error: any) {
      setTemplateMessage(error?.message || String(error))
    }
  }

  async function deleteTemplate(templateId: string) {
    if (!(await dawConfirm(t('Delete this local template? Instantiated projects keep their copied assets.'), { danger: true }))) return
    try {
      await api.deleteTemplate(templateId)
      await refreshTemplateList()
      setTemplateMessage(t('Local template deleted'))
    } catch (error: any) {
      setTemplateMessage(error?.message || String(error))
    }
  }

  async function downloadBrowserTemplatePackage(item: any) {
    const response = await authedFetch(api.templatePackageExportUrl(item.id))
    if (!response.ok) {
      throw new Error(await response.text() || `HTTP ${response.status}`)
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${item.name || 'template'}.bdf-template.zip`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    setTemplateMessage(t('Template package download started'))
  }

  async function exportTemplatePackage(item: any) {
    if (templatePackageBusy) return
    setTemplatePackageBusy(item.id)
    setTemplateMessage('')
    try {
      if (isDesktopWebView()) {
        const dialog = await saveDesktopFileDialog({
          save_filename: `${item.name || 'template'}.bdf-template.zip`,
          file_types: ['BDF Studio template packages (*.zip)'],
        })
        if (dialog) {
          if (!dialog.ok) throw new Error(dialog.error || t('Native save dialog failed'))
          if (!dialog.canceled && dialog.path) {
            let targetPath = dialog.path
            const lowerTarget = targetPath.toLowerCase()
            if (!lowerTarget.endsWith('.bdf-template.zip')) {
              targetPath = `${lowerTarget.endsWith('.zip') ? targetPath.slice(0, -4) : targetPath}.bdf-template.zip`
            }
            const result = await api.exportDesktopTemplatePackage(item.id, targetPath, desktopSessionToken())
            setTemplateMessage(t('Exported template package to {path}', { path: result.path }))
          }
          return
        }
      }
      await downloadBrowserTemplatePackage(item)
    } catch (error: any) {
      setTemplateMessage(error?.message || String(error))
    } finally {
      setTemplatePackageBusy('')
    }
  }

  async function finishTemplatePackageImport(startImport: () => Promise<any>) {
    if (templatePackageBusy) return
    setTemplatePackageBusy('import')
    setTemplateMessage('')
    try {
      const imported = await startImport()
      await refreshTemplateList()
      setTemplateMessage(t('Imported template package “{name}”', { name: imported.name || '' }))
    } catch (error: any) {
      setTemplateMessage(error?.message || String(error))
    } finally {
      setTemplatePackageBusy('')
    }
  }

  async function chooseTemplatePackageImport() {
    if (!isDesktopWebView()) {
      templatePackageInputRef.current?.click()
      return
    }
    const dialog = await openDesktopFileDialog({ file_types: ['BDF Studio template packages (*.zip)'], allow_multiple: false })
    if (!dialog) {
      templatePackageInputRef.current?.click()
      return
    }
    if (!dialog.ok) {
      setTemplateMessage(dialog.error || t('Native open dialog failed'))
      return
    }
    if (dialog.canceled || !dialog.path) return
    void finishTemplatePackageImport(() => api.importDesktopTemplatePackage(dialog.path, desktopSessionToken()))
  }

  function handleTemplatePackageFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    if (file) void finishTemplatePackageImport(() => api.importTemplatePackage(file))
    event.target.value = ''
  }

  const selectableProjects = props.projects.filter(item => !item.corrupt && item.openable !== false)
  const projectSelectOptions = selectableProjects.some(item => item.id === props.project.id)
    ? selectableProjects
    : [{ id: props.project.id, title: props.project.title }, ...selectableProjects]
  const visibleProjects = props.projects
    .filter(item => {
      const query = search.trim().toLowerCase()
      const matchesFolder = !folderFilter || (item.folders || []).includes(folderFilter)
      const matchesPinned = !pinnedOnly || Boolean(item.pinned)
      return matchesFolder && matchesPinned && (!query || item.title.toLowerCase().includes(query) || (item.tags || []).some(tag => tag.toLowerCase().includes(query)) || (item.folders || []).some(folder => folder.toLowerCase().includes(query)))
    })
    .sort((a, b) => {
      if (projectSort === 'title') return a.title.localeCompare(b.title)
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1
      return (b.updated_at || 0) - (a.updated_at || 0)
    })
  const midiClockEnabled = Boolean(props.midiClockEnabled)
  const midiClockState = props.midiClockStatus
  const midiClockSummary = !midiClockEnabled
    ? t('Off')
    : midiClockState?.running
      ? t('Following')
      : midiClockState?.clockActive
        ? t('Clock idle')
        : t('Waiting')
  const midiClockBpm = midiClockState?.estimatedBpm ? `${midiClockState.estimatedBpm.toFixed(1)} BPM` : t('BPM —')
  const webMidiSupported = typeof navigator !== 'undefined' && Boolean((navigator as any).requestMIDIAccess)
  const midiInputCount = (props.midiInputDevices || []).length

  const position = measurePosition(props.project, props.playheadTicks)
  const bars = position.bar
  const beats = position.beat
  const subdivisions = position.subdivision
  const tempoPoints = normalizedTempoMap(props.project)
  const activeTempoPoint = tempoPoints.filter(point => point.ticks <= Math.max(0, props.playheadTicks)).pop() || tempoPoints[0]
  const activeBpm = activeTempoPoint.bpm
  const [bpmDraft, setBpmDraft] = useState<string | null>(null)
  const bpmEditBaselineRef = useRef<number | null>(null)
  const skipNextBpmBlurCommitRef = useRef(false)
  const activeSignatureText = `${position.signature.numerator}/${position.signature.denominator}`

  function commitSignatureEdit() {
    if (signatureEdit === null) return
    const match = signatureEdit.match(/^\s*(\d{1,2})\s*\/\s*(\d{1,2})\s*$/)
    const numerator = match ? Number(match[1]) : 0
    const denominator = match ? Number(match[2]) : 0
    const validDenominator = denominator >= 1 && denominator <= 32 && (denominator & (denominator - 1)) === 0
    if (!match || numerator < 1 || numerator > 32 || !validDenominator) {
      setSignatureEditError(t('Use numerator/denominator; numerator 1–32, denominator a power of two up to 32'))
      return
    }
    props.onTimeSignatureChange(numerator, denominator)
    setSignatureEdit(null)
    setSignatureEditError('')
  }

  function commitBpmDraft() {
    if (bpmDraft === null) {
      bpmEditBaselineRef.current = null
      return
    }
    const trimmed = bpmDraft.trim()
    const baseline = bpmEditBaselineRef.current
    bpmEditBaselineRef.current = null
    if (trimmed !== '') {
      const parsed = Number(trimmed)
      if (Number.isFinite(parsed)) {
        props.onBpmChange(Math.max(1, Math.min(360, parsed)))
        setBpmDraft(null)
        return
      }
    }
    if (baseline !== null) {
      props.onBpmChange(baseline)
    }
    setBpmDraft(null)
  }

  function onTempoPointerDown(event: React.PointerEvent<HTMLInputElement>) {
    if (event.button !== 0) return
    tempoDragRef.current = { pointerId: event.pointerId, startY: event.clientY, startBpm: activeBpm, moved: false }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  function onTempoPointerMove(event: React.PointerEvent<HTMLInputElement>) {
    const drag = tempoDragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    const deltaY = drag.startY - event.clientY
    if (!drag.moved && Math.abs(deltaY) < 3) return
    if (!drag.moved) {
      setBpmDraft(null)
      bpmEditBaselineRef.current = null
    }
    drag.moved = true
    suppressTempoClickRef.current = true
    event.preventDefault()
    const next = Math.max(1, Math.min(360, Math.round((drag.startBpm + deltaY * 0.25) * 10) / 10))
    if (next !== activeBpm) props.onBpmChange(next)
  }

  function finishTempoDrag(event: React.PointerEvent<HTMLInputElement>) {
    const drag = tempoDragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    if (drag.moved) {
      event.preventDefault()
      event.currentTarget.blur()
    }
    tempoDragRef.current = null
    try { event.currentTarget.releasePointerCapture(event.pointerId) } catch {}
  }

  function onTempoPointerUp(event: React.PointerEvent<HTMLInputElement>) {
    if (event.button !== 0) return
    finishTempoDrag(event)
  }

  function onTempoPointerCancel(event: React.PointerEvent<HTMLInputElement>) {
    const drag = tempoDragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    tempoDragRef.current = null
    if (drag.moved) {
      event.preventDefault()
      props.onBpmChange(drag.startBpm)
      event.currentTarget.blur()
    }
    try { event.currentTarget.releasePointerCapture(event.pointerId) } catch {}
  }

  useEffect(() => {
    const onWindowBlur = () => {
      const drag = tempoDragRef.current
      if (!drag) return
      tempoDragRef.current = null
      if (drag.moved) propsRef.current.onBpmChange(drag.startBpm)
    }
    window.addEventListener('blur', onWindowBlur)
    return () => window.removeEventListener('blur', onWindowBlur)
  }, [])

  const dragRegionAttr = framelessDesktopChrome ? '' : undefined

  return (
    <header
      className={`transport-bar ${framelessDesktopChrome ? 'is-frameless-desktop' : ''}`.trim()}
      data-tauri-drag-region={dragRegionAttr}
      onMouseDown={framelessDesktopChrome ? event => {
        if (event.button !== 0) return
        const target = event.target instanceof Element ? event.target : null
        if (isTauriDesktop() && target?.hasAttribute('data-tauri-drag-region')) return
        if (target?.closest('button, input, select, textarea, a, [role="button"], [role="combobox"], [role="dialog"], [role="menu"], .daw-select-wrap, .transport-meter-wrap, .desktop-window-brand, .desktop-window-drag-fill, .desktop-window-controls')) return
        if (event.detail === 2) {
          event.preventDefault()
          void toggleMaximizeCurrentDesktopWindow()
          return
        }
        if (event.detail === 1) {
          void startDesktopWindowDragging()
        }
      } : undefined}
    >
      <div className="transport-group transport-left" data-tauri-drag-region={dragRegionAttr}>
        {framelessDesktopChrome ? (
          <DesktopWindowBrand title="BDF Studio" />
        ) : (
          <div className="brand v2-brand" title={t('BDF Studio (Local)')}>
            <BdfStudioMark size={22} className="brand-mark-icon" />
          </div>
        )}
        <DawSelect
          compact
          className="project-select-wrap"
          selectClassName="project-select"
          ariaLabel={t('Open project')}
          title={t('Open project')}
          disabled={anyRecording || recordBusy}
          value={props.project.id}
          onChange={value => props.onOpenProject(value)}
          options={projectSelectOptions.map(item => ({ value: item.id, label: item.title }))}
        />
        <button
          type="button"
          ref={managerTriggerRef}
          className={`icon-button project-action ${managerOpen ? 'active' : ''}`}
          data-short="Proj"
          disabled={anyRecording || recordBusy}
          onClick={() => {
            setImportMenuOpen(false)
            setRecordPrefsOpen(false)
            setRecordChoiceOpen(false)
            setMidiClockOpen(false)
            setManagerOpen(open => !open)
          }}
          title={t('Project manager')}
          aria-label={t('Project manager')}
        >
          <FolderOpen size={14} strokeWidth={1.8} aria-hidden="true" />
        </button>
        {props.projectTransitionBusy && (
          <span className="project-transition-busy" role="status" aria-live="polite" data-testid="project-transition-busy">
            <span className="project-transition-spinner" aria-hidden="true" />
            <span>{t('Switching project…')}</span>
          </span>
        )}
        <button type="button" className="new-project" data-short="+" disabled={anyRecording || recordBusy || Boolean(props.projectTransitionBusy)} aria-busy={Boolean(props.projectTransitionBusy)} onClick={() => { void props.onNewProject() }} title={t('New project')} aria-label={t('New project')}>
          <Plus size={14} strokeWidth={2} aria-hidden="true" />
        </button>
        <input
          className="title-input"
          aria-label={t('Project title')}
          value={props.project.title}
          onChange={e => props.onTitleChange(e.target.value)}
        />
        <button
          type="button"
          className={`save-state ${props.saveState}`}
          title={props.saveError || (props.saveState === 'saved' ? t('Project saved locally') : props.saveState === 'saving' ? t('Saving project…') : t('Save failed; click to retry'))}
          onClick={props.saveState === 'error' ? props.onRetrySave : undefined}
        >
          <span className="save-dot" aria-hidden="true" />
          <span className="save-label">{props.saveState === 'saved' ? t('Saved') : props.saveState === 'saving' ? t('Saving…') : t('Retry')}</span>
        </button>
        {props.getLoudness && props.onResetLoudness && (
          <CompactLoudnessMeter getReading={props.getLoudness} onReset={props.onResetLoudness} active={props.playing} />
        )}
      </div>

      {managerOpen && typeof document !== 'undefined' && createPortal(
        <>
          <div className="project-manager-backdrop" onClick={() => { setProjectRowMenuId(null); closeManager() }} />
          <div ref={managerPopoverRef} className="project-manager-popover" role="dialog" aria-label={t('Project manager')} onClick={() => setProjectRowMenuId(null)}>
            <div className="popover-header">
              <strong>{t('Project Library')}</strong>
              <div className="popover-header-actions">
                <button
                  type="button"
                  className="project-manager-new-btn"
                  title={t('New project')}
                  disabled={Boolean(props.projectTransitionBusy)}
                  aria-busy={Boolean(props.projectTransitionBusy)}
                  onClick={() => { void props.onNewProject().then(created => { if (created) closeManager() }) }}
                >
                  <Plus size={12} aria-hidden="true" />
                  <span>{t('New project')}</span>
                </button>
                <button
                  type="button"
                  className="studio-demo-button"
                  data-testid="open-studio-demo-button"
                  title={t('Browse built-in multi-track starter templates')}
                  onClick={() => { setProjectRowMenuId(null); setManagerTab('templates') }}
                >
                  <span>{t('Open Studio Demo')}</span>
                </button>
                <button type="button" className="popover-close" aria-label={t('Close project manager')} onClick={() => closeManager()}>
                  <X size={13} aria-hidden="true" />
                </button>
              </div>
            </div>
            <div className="project-manager-tabs" role="tablist" aria-label={t('Project Library')}>
              <button
                type="button"
                role="tab"
                aria-selected={managerTab === 'projects'}
                className={`project-manager-tab ${managerTab === 'projects' ? 'active' : ''}`}
                onClick={() => setManagerTab('projects')}
              >
                {t('Projects')}
                <span className="project-manager-tab-count">{props.projects.length}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={managerTab === 'templates'}
                className={`project-manager-tab ${managerTab === 'templates' ? 'active' : ''}`}
                onClick={() => setManagerTab('templates')}
              >
                {t('Templates')}
                <span className="project-manager-tab-count">{templates.length + (props.builtinTemplates?.length ?? 0)}</span>
              </button>
            </div>
            {managerTab === 'projects' ? (
              <>
                <div className="project-manager-toolbar">
                  <div className="search-input-wrap">
                    <Search size={12} className="search-icon" aria-hidden="true" />
                    <input className="project-manager-search" autoFocus placeholder={t('Search projects…')} value={search} onChange={event => setSearch(event.target.value)} />
                  </div>
                  <DawSelect
                    compact
                    className="project-folder-filter-wrap"
                    selectClassName="project-folder-filter"
                    ariaLabel={t('Filter by folder')}
                    title={t('Filter by folder')}
                    value={folderFilter}
                    onChange={setFolderFilter}
                    options={[{ value: '', label: t('All folders') }, ...allFolders.map(folder => ({ value: folder, label: folder }))]}
                  />
                  <DawSelect
                    compact
                    className="project-sort-wrap"
                    ariaLabel={t('Sort projects')}
                    title={t('Sort projects')}
                    value={projectSort}
                    onChange={val => setProjectSort(val === 'title' ? 'title' : 'updated')}
                    options={[
                      { value: 'updated', label: t('Sort by recent') },
                      { value: 'title', label: t('Sort by name') },
                    ]}
                  />
                  <button
                    type="button"
                    className={`project-starred-filter ${pinnedOnly ? 'active' : ''}`}
                    aria-pressed={pinnedOnly}
                    title={t('Show starred projects only')}
                    onClick={() => setPinnedOnly(value => !value)}
                  >
                    <Star size={12} fill={pinnedOnly ? 'currentColor' : 'none'} aria-hidden="true" />
                    <span>{t('Starred only')}</span>
                  </button>
                </div>
                <div className="project-manager-list">
                  {visibleProjects.map(item => (
                    <div className={`project-manager-row ${item.id === props.project.id ? 'current' : ''} ${item.corrupt ? 'corrupt' : ''}`.trim()} key={item.id} data-project-id={item.id}>
                      <button type="button" className="project-open-button" disabled={Boolean(item.corrupt) || Boolean(props.projectTransitionBusy)} title={item.corrupt ? item.error : undefined} onClick={() => { if (!item.corrupt) { props.onOpenProject(item.id); closeManager() } }}>
                        <strong>{item.title}</strong>
                        <span className="project-row-meta">
                          {item.corrupt ? (
                            <>
                              <span>{t('Unreadable or invalid project file')}</span>
                              <span>{item.file_name || item.id}</span>
                            </>
                          ) : (
                            <>
                              <span className="mono">{item.updated_at ? new Date(item.updated_at * 1000).toLocaleDateString() : t('recent')}</span>
                              <span>{item.track_count ?? '?'} {t('tracks')}</span>
                              <span className="mono">{Math.round(Number(item.bpm ?? props.project.bpm))} BPM</span>
                              {(item.tags || []).map(tag => <em key={tag} className="project-meta-chip">#{tag}</em>)}
                              {(item.folders || []).map(folder => <em key={folder} className="project-meta-chip">{folder}</em>)}
                            </>
                          )}
                        </span>
                      </button>
                      <div className="project-row-actions" onClick={event => event.stopPropagation()}>
                        {!item.corrupt && (
                          <button
                            type="button"
                            className={`project-star-btn ${item.pinned ? 'active' : ''}`}
                            aria-label={item.pinned ? t('Unpin project') : t('Pin project')}
                            title={item.pinned ? t('Unpin project') : t('Pin project')}
                            onClick={() => props.onUpdateProjectOrganization(item.id, { pinned: !item.pinned })}
                          >
                            <Star size={13} fill={item.pinned ? 'currentColor' : 'none'} aria-hidden="true" />
                          </button>
                        )}
                        <div className="project-row-more-wrap">
                          <button
                            type="button"
                            className={`project-more-btn ${projectRowMenuId === item.id ? 'active' : ''}`}
                            aria-label={t('More actions')}
                            aria-haspopup="menu"
                            aria-expanded={projectRowMenuId === item.id}
                            title={t('More actions')}
                            onClick={event => {
                              const opening = projectRowMenuId !== item.id
                              projectRowMenuTriggerRef.current = opening ? event.currentTarget : null
                              setProjectRowMenuId(opening ? item.id : null)
                            }}
                          >
                            <MoreHorizontal size={14} aria-hidden="true" />
                          </button>
                          {projectRowMenuId === item.id && (
                            <div
                              ref={projectRowMenuRef}
                              className="project-row-menu"
                              role="menu"
                              aria-label={t('More actions')}
                              style={{
                                top: projectRowMenuPos?.top ?? 0,
                                left: projectRowMenuPos?.left ?? 0,
                                visibility: projectRowMenuPos ? 'visible' : 'hidden',
                              }}
                            >
                              {!item.corrupt && (
                                <button type="button" role="menuitem" onClick={() => { setTagEditor({ projectId: item.id, value: (item.tags || []).join(', ') }); setFolderEditor(null); setProjectRowMenuId(null) }}>
                                  <Tag size={12} aria-hidden="true" />
                                  <span>{t('Edit tags')}</span>
                                </button>
                              )}
                              {!item.corrupt && (
                                <button type="button" role="menuitem" onClick={() => { setFolderEditor({ projectId: item.id, value: (item.folders || []).join(', ') }); setTagEditor(null); setProjectRowMenuId(null) }}>
                                  <Folder size={12} aria-hidden="true" />
                                  <span>{t('Edit folders')}</span>
                                </button>
                              )}
                              {!item.corrupt && (
                                <button type="button" role="menuitem" disabled={Boolean(props.projectTransitionBusy)} onClick={() => { props.onDuplicateProject(item.id); setProjectRowMenuId(null); closeManager() }}>
                                  <Copy size={12} aria-hidden="true" />
                                  <span>{t('Duplicate project')}</span>
                                </button>
                              )}
                              <div className="project-row-menu-sep" aria-hidden="true" />
                              <button
                                type="button"
                                role="menuitem"
                                className="danger"
                                onClick={() => {
                                  setProjectRowMenuId(null)
                                  props.onDeleteProject(item.id)
                                }}
                              >
                                <Trash2 size={12} aria-hidden="true" />
                                <span>{t('Delete')}</span>
                              </button>
                            </div>
                          )}
                        </div>
                      </div>
                      {!item.corrupt && tagEditor?.projectId === item.id && (
                        <div className="project-tag-editor" onClick={event => event.stopPropagation()}>
                          <input
                            autoFocus
                            value={tagEditor.value}
                            placeholder={t('comma-separated tags')}
                            onChange={event => setTagEditor({ projectId: item.id, value: event.target.value })}
                            onKeyDown={event => {
                              if (isImeComposing(event)) return
                              if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setTagEditor(null) }
                              if (event.key === 'Enter') {
                                props.onUpdateProjectOrganization(item.id, { tags: tagEditor.value.split(/[,\uFF0C]/).map(tag => tag.trim()).filter(Boolean) })
                                setTagEditor(null)
                              }
                            }}
                          />
                          <button type="button" onClick={() => {
                            props.onUpdateProjectOrganization(item.id, { tags: tagEditor.value.split(/[,\uFF0C]/).map(tag => tag.trim()).filter(Boolean) })
                            setTagEditor(null)
                          }}>{t('Save')}</button>
                        </div>
                      )}
                      {!item.corrupt && folderEditor?.projectId === item.id && (
                        <div className="project-tag-editor project-folder-editor" onClick={event => event.stopPropagation()}>
                          <input
                            autoFocus
                            value={folderEditor.value}
                            placeholder={t('comma-separated folders')}
                            onChange={event => setFolderEditor({ projectId: item.id, value: event.target.value })}
                            onKeyDown={event => {
                              if (isImeComposing(event)) return
                              if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setFolderEditor(null) }
                              if (event.key === 'Enter') {
                                props.onUpdateProjectOrganization(item.id, { folders: folderEditor.value.split(/[,\uFF0C]/).map(folder => folder.trim()).filter(Boolean) })
                                setFolderEditor(null)
                              }
                            }}
                          />
                          <button type="button" onClick={() => {
                            props.onUpdateProjectOrganization(item.id, { folders: folderEditor.value.split(/[,\uFF0C]/).map(folder => folder.trim()).filter(Boolean) })
                            setFolderEditor(null)
                          }}>{t('Save')}</button>
                        </div>
                      )}
                    </div>
                  ))}
                  {!visibleProjects.length && <div className="empty-state">{t('No projects')}</div>}
                </div>
              </>
            ) : (
              <div className="template-library-panel">
                {(props.builtinTemplates?.length ?? 0) > 0 && (
                  <div className="template-builtin-section">
                    <div className="template-library-title">
                      {t('Built-in starter templates')}
                      <span>{t('Original multi-track starting points bundled with BDF Studio')}</span>
                    </div>
                    <div className="template-builtin-list">
                      {props.builtinTemplates!.map(template => (
                        <div className="template-builtin-row" key={template.id} data-builtin-template-id={template.id}>
                          <div className="template-summary">
                            <strong>{builtinTemplateName(template, locale)}</strong>
                            <span className="project-row-meta">
                              <span>{template.track_count} {t('tracks')}</span>
                              <span>{template.duration_bars} {t('bars')}</span>
                              <span className="mono">{Math.round(template.bpm)} BPM</span>
                            </span>
                            <span className="template-desc">{builtinTemplateDescription(template, locale)}</span>
                          </div>
                          <button
                            type="button"
                            className="template-instantiate-button"
                            disabled={Boolean(props.projectTransitionBusy)}
                            onClick={() => { props.onCreateBuiltinTemplate?.(template.id); closeManager() }}
                          >{t('Use')}</button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                <div className="template-library-title">
                  {t('Local templates')}
                  <span>{t('Save the current project or import a template package')}</span>
                </div>
                <div className="template-library-form">
                  <input className="template-name-input" placeholder={t('Template name')} value={templateName} onChange={event => setTemplateName(event.target.value)} />
                  <input className="template-description-input" placeholder={t('Description (optional)')} value={templateDescription} onChange={event => setTemplateDescription(event.target.value)} />
                  <input className="template-tags-input" placeholder={t('tags, comma-separated')} value={templateTags} onChange={event => setTemplateTags(event.target.value)} />
                  <div className="template-package-actions">
                    <button type="button" className="template-save-button" onClick={() => void saveCurrentTemplate()}>{t('Save current as template')}</button>
                    <button type="button" className="template-import-button" disabled={Boolean(templatePackageBusy)} onClick={() => void chooseTemplatePackageImport()}>{templatePackageBusy === 'import' ? t('Working…') : t('Import package')}</button>
                  </div>
                </div>
                {templateMessage && <div className="template-message">{templateMessage}</div>}
                <div className="template-library-list">
                  {templates.map(item => (
                    <div className="template-library-row" key={item.id}>
                      <div className="template-summary">
                        <strong>{item.name}</strong>
                        <span className="project-row-meta">
                          <span>{item.track_count ?? '?'} {t('tracks')}</span>
                          <span className="mono">{Math.round((item.asset_bytes || 0) / 1024)} KB</span>
                          {(item.tags || []).map((tag: string) => <em key={tag} className="project-meta-chip">#{tag}</em>)}
                        </span>
                        {item.description && <span className="template-desc">{item.description}</span>}
                      </div>
                      <button type="button" className="template-export-button" disabled={Boolean(templatePackageBusy)} title={t('Export as .bdf-template.zip')} onClick={() => void exportTemplatePackage(item)}>{templatePackageBusy === item.id ? t('Working…') : t('Export')}</button>
                      <button type="button" className="template-instantiate-button" disabled={Boolean(props.projectTransitionBusy)} onClick={() => { props.onInstantiateTemplate(item.id); closeManager() }}>{t('Use')}</button>
                      <button type="button" className="danger template-delete-button" onClick={() => void deleteTemplate(item.id)}>{t('Delete')}</button>
                    </div>
                  ))}
                  {!templates.length && <div className="empty-state">{t('No local templates')}</div>}
                </div>
              </div>
            )}
          </div>
        </>,
        document.body,
      )}

      <div className="transport-group transport-center" data-tauri-drag-region={dragRegionAttr}>
        <div className="transport-meter-pills" data-tauri-drag-region={dragRegionAttr}>
          <label className="tempo-box" title={t('Drag vertically to adjust tempo; double-click to type an exact value')}>
            <input
              type="text"
              inputMode="decimal"
              aria-label={t('Tempo BPM')}
              title={t('Drag vertically to adjust tempo; double-click to type an exact value')}
              value={bpmDraft !== null ? bpmDraft : activeBpm}
              onPointerDown={onTempoPointerDown}
              onPointerMove={onTempoPointerMove}
              onPointerUp={onTempoPointerUp}
              onPointerCancel={onTempoPointerCancel}
              onLostPointerCapture={onTempoPointerCancel}
              onClick={event => {
                if (suppressTempoClickRef.current) {
                  event.preventDefault()
                  suppressTempoClickRef.current = false
                }
              }}
              onDoubleClick={event => event.currentTarget.select()}
              onFocus={() => {
                skipNextBpmBlurCommitRef.current = false
              }}
              onBlur={() => {
                if (skipNextBpmBlurCommitRef.current) {
                  skipNextBpmBlurCommitRef.current = false
                  return
                }
                commitBpmDraft()
              }}
              onKeyDown={event => {
                if (isImeComposing(event)) return
                if (event.key === 'Escape') {
                  event.preventDefault()
                  event.stopPropagation()
                  skipNextBpmBlurCommitRef.current = true
                  const baseline = bpmEditBaselineRef.current
                  bpmEditBaselineRef.current = null
                  if (bpmDraft !== null && baseline !== null) {
                    props.onBpmChange(baseline)
                  }
                  setBpmDraft(null)
                  event.currentTarget.blur()
                } else if (event.key === 'Enter') {
                  event.preventDefault()
                  skipNextBpmBlurCommitRef.current = true
                  commitBpmDraft()
                  event.currentTarget.blur()
                }
              }}
              onChange={e => {
                const raw = e.target.value
                if (bpmDraft === null) {
                  bpmEditBaselineRef.current = activeBpm
                }
                setBpmDraft(raw)
                if (raw.trim() === '') return
                const trimmed = raw.trim()
                if (trimmed === '.' || trimmed.endsWith('.')) return
                const value = Number(trimmed)
                if (Number.isFinite(value)) {
                  props.onBpmChange(Math.max(1, Math.min(360, value)))
                }
              }}
            />
          </label>
          <input
            className={`time-signature-input ${signatureEditError ? 'error' : ''}`}
            aria-label={t('Time signature')}
            title={signatureEditError || t('Time signature for the section at the playhead; double-click to type numerator/denominator')}
            value={signatureEdit ?? activeSignatureText}
            readOnly={signatureEdit === null}
            onDoubleClick={event => {
              const input = event.currentTarget
              setSignatureEdit(activeSignatureText)
              setSignatureEditError('')
              window.requestAnimationFrame(() => input.select())
            }}
            onChange={event => {
              if (signatureEdit !== null) {
                setSignatureEdit(event.target.value)
                setSignatureEditError('')
              }
            }}
            onBlur={commitSignatureEdit}
            onKeyDown={event => {
              if (signatureEdit === null || isImeComposing(event)) return
              if (event.key === 'Enter') commitSignatureEdit()
              if (event.key === 'Escape') {
                event.preventDefault()
                event.stopPropagation()
                setSignatureEdit(null)
                setSignatureEditError('')
              }
            }}
          />
        </div>

        <div className="transport-controls" data-tauri-drag-region={dragRegionAttr}>
          <button type="button" className="icon-button transport-icon back-start-button" title={`${t('Back to start')} — ${bindingHint('transport.back-to-start')}`} aria-label={t('Back to start')} onClick={props.onBackToStart}>
            <SkipBack size={14} strokeWidth={1.8} aria-hidden="true" />
          </button>
          <button type="button" className={`play-button ${props.playing ? 'playing' : ''}`} title={`${t('Play / Pause')} — ${bindingHint('transport.play-pause')}`} aria-label={props.playing ? t('Pause') : t('Play')} onClick={() => props.onPlayToggle(true)}>
            {props.playing
              ? <Pause size={14} fill="currentColor" strokeWidth={1.8} aria-hidden="true" />
              : <Play size={14} fill="currentColor" strokeWidth={1.8} aria-hidden="true" />}
          </button>
          <button type="button" className="icon-button transport-icon stop-button" title={t('Stop')} aria-label={t('Stop')} onClick={handleTransportStop}>
            <Square size={11} fill="currentColor" strokeWidth={1.6} aria-hidden="true" />
          </button>
          <button
            type="button"
            ref={recordChoiceTriggerRef}
            className={`icon-button transport-icon record-toggle ${anyRecording ? 'active' : ''}`}
            disabled={recordBusy}
            title={recordError || (anyRecording ? `${t('Stop recording and playback')} — ${bindingHint('transport.toggle-recording')}/${bindingHint('transport.play-pause')}` : (props.recordingTrackType === 'vocal' || props.recordingTrackType === 'midi' || props.recordingTrackType === 'ai_instrument') ? `${t('Record MIDI at the playhead')} — ${bindingHint('transport.toggle-recording')}` : `${t('Record microphone audio at the playhead')} — ${bindingHint('transport.toggle-recording')}`)}
            aria-label={t('Record')}
            onClick={toggleRecording}
          >
            <Circle size={10} fill="currentColor" strokeWidth={2} className="record-dot" aria-hidden="true" />
            {(anyRecording || recordBusy || preCounting) && (
              <span>{recordBusy ? (recordBusyPhase === 'acquiring' ? t('Mic…') : t('Saving…')) : props.midiRecording ? 'MIDI' : preCounting ? t('Count {beat}', { beat: countInBeat || '…' }) : `${recordElapsed.toFixed(1)}s`}</span>
            )}
          </button>
          <button type="button" className={props.metronomeEnabled ? 'icon-button transport-icon metro-toggle active' : 'icon-button transport-icon metro-toggle'} data-short="Met" title={t('Metronome clicks during playback')} aria-label={t('Metronome')} onClick={props.onMetronomeToggle}>
            <MetronomeIcon size={13} />
          </button>
          <button type="button" className={props.loopEnabled ? 'icon-button transport-icon loop-toggle active' : 'icon-button transport-icon loop-toggle'} data-short="Lp" title={`${t('Loop playback')} — ${bindingHint('transport.toggle-loop')}`} aria-label={t('Loop playback')} onClick={props.onLoopToggle}>
            <Repeat size={13} strokeWidth={1.85} aria-hidden="true" />
          </button>
          <button type="button" className={props.followPlayback ? 'icon-button transport-icon follow-toggle active' : 'icon-button transport-icon follow-toggle'} data-short="Flw" title={t('Follow playhead during playback')} aria-label={t('Follow playhead')} onClick={props.onFollowToggle}>
            <ArrowRightToLine size={13} strokeWidth={1.85} aria-hidden="true" />
          </button>
          <button
            type="button"
            ref={midiClockTriggerRef}
            data-testid="midi-clock-control"
            className={`icon-button transport-icon midi-clock-toggle ${midiClockEnabled ? 'active' : ''} ${midiClockState?.clockDriven ? 'clock-driven' : ''}`}
            title={t('MIDI Clock external sync')}
            aria-label={t('MIDI Clock external sync')}
            aria-expanded={midiClockOpen}
            onClick={() => {
              setManagerOpen(false)
              setImportMenuOpen(false)
              setRecordChoiceOpen(false)
              setRecordPrefsOpen(false)
              setMidiClockOpen(open => !open)
            }}
          >
            <span className="midi-clock-label">{t('Clock')}</span>
            <span className="midi-clock-summary">{midiClockSummary}</span>
          </button>

          {midiClockOpen && typeof document !== 'undefined' && createPortal(
            <>
              <div className="recording-prefs-backdrop" onClick={() => setMidiClockOpen(false)} />
              <div ref={midiClockPopoverRef} className="recording-prefs-popover midi-clock-popover" role="dialog" aria-label={t('MIDI Clock external sync')} onClick={event => event.stopPropagation()}>
                <div className="popover-header">
                  <strong>{t('MIDI Clock Sync')}</strong>
                  <button type="button" className="popover-close" aria-label={t('Close MIDI Clock settings')} onClick={() => setMidiClockOpen(false)}>
                    <X size={13} aria-hidden="true" />
                  </button>
                </div>
                <div className="prefs-row midi-clock-enable-row">
                  <span>{t('External clock')}</span>
                  <DawCheckbox testId="midi-clock-enabled-toggle" ariaLabel={t('Enable MIDI Clock sync')} checked={midiClockEnabled} onChange={next => props.onMidiClockEnabledChange?.(next)} />
                </div>
                <label className="prefs-row midi-clock-input-row">
                  <span>{t('Input')}</span>
                  <DawSelect
                    compact
                    testId="midi-clock-input-select"
                    ariaLabel={t('MIDI Clock input')}
                    value={props.midiClockInputId || ''}
                    onChange={next => props.onMidiClockInputChange?.(next)}
                    options={[
                      { value: '', label: t('Any input') },
                      ...(props.midiClockInputId && !(props.midiInputDevices || []).some(input => input.id === props.midiClockInputId)
                        ? [{ value: props.midiClockInputId, label: t('Unavailable MIDI input') }]
                        : []),
                      ...(props.midiInputDevices || []).map(input => ({ value: input.id, label: input.name })),
                    ]}
                  />
                </label>
                <div className="midi-clock-status" data-testid="midi-clock-status" data-running={midiClockState?.running ? '1' : '0'} data-corrections={midiClockState?.corrections || 0}>
                  <strong>{midiClockSummary}</strong>
                  <span>{midiClockBpm}</span>
                  <span>{t('{count} corrective seek(s)', { count: midiClockState?.corrections || 0 })}</span>
                  <span>{t('drift {ms}ms', { ms: Math.round((midiClockState?.lastDriftSeconds || 0) * 1000) })}</span>
                </div>
                {!webMidiSupported && <p className="midi-clock-degraded">{t('Web MIDI is not available in this browser/host. MIDI Clock sync is disabled, but normal BDF Studio playback is unaffected.')}</p>}
                {webMidiSupported && props.midiAccessState !== 'connected' && (
                  <div className="midi-connect-row">
                    <button
                      type="button"
                      data-testid="midi-connect-button"
                      className="midi-connect-button"
                      disabled={props.midiAccessState === 'connecting'}
                      onClick={() => props.onConnectMidi?.()}
                    >
                      {props.midiAccessState === 'connecting' ? t('Connecting MIDI…') : t('Connect MIDI devices')}
                    </button>
                    {props.midiAccessState === 'denied' && (
                      <span className="midi-clock-degraded">{t('MIDI permission denied')}</span>
                    )}
                  </div>
                )}
                {webMidiSupported && midiInputCount === 0 && <p className="midi-clock-degraded">{t('No MIDI inputs are currently visible. Connect or enable a clock source; normal BDF Studio playback remains unaffected.')}</p>}
                <p>{t('BDF Studio follows MIDI Start/Continue/Stop, Song Position Pointer, and clock pulses. Project tempo data is never rewritten; long-term tempo differences are corrected by bounded seeks no more often than once every 1.2 seconds. Already-rendered audio is not time-stretched to the external tempo.')}</p>
              </div>
            </>,
            document.body,
          )}

          {recordPrefsOpen && typeof document !== 'undefined' && createPortal(
            <>
              <div className="recording-prefs-backdrop" onClick={() => setRecordPrefsOpen(false)} />
              <div ref={recordPrefsPopoverRef} className="recording-prefs-popover" role="dialog" aria-label={t('Recording preferences')} onClick={event => event.stopPropagation()}>
                <div className="popover-header">
                  <strong>{t('Recording Preferences')}</strong>
                  <button type="button" className="popover-close" aria-label={t('Close recording preferences')} onClick={() => setRecordPrefsOpen(false)}>
                    <X size={13} aria-hidden="true" />
                  </button>
                </div>
                <label className="prefs-row">
                  <span>{t('Pre-count')}</span>
                  <DawSelect
                    compact
                    ariaLabel={t('Recording pre-count')}
                    value={String(preCountBars)}
                    onChange={raw => {
                      const value = Number(raw)
                      setPreCountBars(value)
                      safeStorageSet('bdf_studio_record_precount_bars', String(value))
                    }}
                    options={[
                      { value: '0', label: t('Off') },
                      { value: '1', label: t('1 Bar') },
                      { value: '2', label: t('2 Bars') },
                    ]}
                  />
                </label>
                <div className="prefs-row">
                  <span>{t('Auto punch')}</span>
                  <DawCheckbox
                    ariaLabel={t('Automatic punch recording')}
                    checked={autoPunchEnabled}
                    onChange={next => {
                      setAutoPunchEnabled(next)
                      safeStorageSet('bdf_studio_record_auto_punch', next ? 'on' : 'off')
                    }}
                  />
                </div>
                <label className="prefs-row">
                  <span>{t('Latency comp')}</span>
                  <DraftNumberInput
                    wrapperClassName="compact prefs-unit-input"
                    ariaLabel={t('Recording latency compensation milliseconds')}
                    min={0}
                    max={500}
                    integer
                    allowEmpty
                    emptyValue={0}
                    unit="ms"
                    value={latencyCompMs}
                    onCommit={value => {
                      setLatencyCompMs(value)
                      safeStorageSet('bdf_studio_record_latency_comp_ms', String(value))
                    }}
                  />
                </label>
                <button type="button" className="latency-estimate-button" disabled={latencyEstimateBusy} onClick={() => void estimateRecordingLatency()}>{latencyEstimateBusy ? t('Estimating…') : t('Auto-estimate')}</button>
                <button type="button" className="latency-calibration-button" onClick={() => { setRecordPrefsOpen(false); setLatencyCalibrationOpen(true) }}>{t('Measure acoustically…')}</button>
                {latencyEstimate && <p className="latency-estimate-detail" aria-label={t('Recording latency estimate detail')}>{t('Last browser estimate: {total}ms {clampNote} ({input}ms input + {output}ms output via {source}).', { total: latencyEstimate.totalMs, clampNote: latencyEstimate.clamped ? t('applied, clamped from {ms}ms', { ms: latencyEstimate.unclampedMs.toFixed(1) }) : t('total'), input: latencyEstimate.inputMs.toFixed(1), output: latencyEstimate.outputMs.toFixed(1), source: latencyEstimate.outputSource })}</p>}
                {latencyCalibrationMeasurement && <p className="latency-acoustic-detail" aria-label={t('Acoustic latency measurement detail')}>{t('Last acoustic measurement: {applied}ms applied ({measured}ms measured, {quality} {confidence}/100).', { applied: latencyCalibrationMeasurement.appliedMs, measured: latencyCalibrationMeasurement.latencyMs.toFixed(1), quality: t(qualityLabelKey(latencyCalibrationMeasurement.quality)), confidence: latencyCalibrationMeasurement.confidence })}</p>}
                {latencyEstimateError && <p className="latency-estimate-error" role="alert">{latencyEstimateError}</p>}
                <p>{t('Positive compensation trims that many milliseconds from the start of captured audio and shifts recorded MIDI notes earlier by the same amount, moving recorded transients/onsets earlier.')}</p>
                <p>{t('Auto-estimate uses browser-reported input latency plus output/base latency for the selected input device. Use Loopback Test for physical acoustic round-trip measurement.')}</p>
                <p>{t('Pre-count plays clicks before recording and playback begin at the marker.')}</p>
                <p>{t('Automatic punch uses the active loop range as punch locators, crops captured PCM to that range, and stops capture at punch-out while playback continues.')}</p>
              </div>
            </>,
            document.body,
          )}
          {recordChoiceOpen && typeof document !== 'undefined' && createPortal(
            <>
              <div className="recording-prefs-backdrop" onClick={() => setRecordChoiceOpen(false)} />
              <div ref={recordChoicePopoverRef} className="recording-prefs-popover record-choice-popover" role="dialog" aria-label={t('Choose recording type')} onClick={event => event.stopPropagation()}>
                <strong>{t('Record to empty track')}</strong>
                <p>{t('This track is empty. Choose whether to capture microphone audio or MIDI notes.')}</p>
                <div className="record-choice-actions">
                  <button type="button" autoFocus onClick={() => chooseRecordingMode('audio')}>
                    <Mic size={13} aria-hidden="true" />
                    <span>{t('Audio')}</span>
                  </button>
                  <button type="button" onClick={() => chooseRecordingMode('midi')}>
                    <Piano size={13} aria-hidden="true" />
                    <span>MIDI</span>
                  </button>
                </div>
              </div>
            </>,
            document.body,
          )}
        </div>

        <div className="position-readout" data-tauri-drag-region={dragRegionAttr} title={t('Bar.Beat.Subdivision / Elapsed time')}>
          <strong>{bars}.{beats}.{subdivisions}</strong>
          <span>{formatTime(props.project, props.playheadTicks)}</span>
        </div>
      </div>

      <div className="transport-group transport-right" data-tauri-drag-region={dragRegionAttr}>
        {recordError && typeof document !== 'undefined' && createPortal(
          <button type="button" role="alert" className="record-error" aria-label={`${t('Record failed')}: ${recordError}`} title={recordError} onClick={() => setRecordError('')}>{`${t('Record failed')}: ${recordError}`}</button>,
          document.getElementById('bdf-top-toast-stack') || document.body,
        )}
        <button type="button" data-testid="undo-button" data-undo-depth={props.undoDepth} className="icon-button transport-icon" title={`${t('Undo')} — ${bindingHint('edit.undo')}`} aria-label={t('Undo')} disabled={!props.canUndo} onClick={props.onUndo}>
          <Undo2 size={13} strokeWidth={1.85} aria-hidden="true" />
        </button>
        <button type="button" data-testid="redo-button" className="icon-button transport-icon" title={`${t('Redo')} — ${bindingHint('edit.redo')}`} aria-label={t('Redo')} disabled={!props.canRedo} onClick={props.onRedo}>
          <Redo2 size={13} strokeWidth={1.85} aria-hidden="true" />
        </button>
        <button
          type="button"
          ref={recordPrefsTriggerRef}
          className={`icon-button transport-icon record-prefs-toggle ${recordPrefsOpen ? 'active' : ''}`}
          title={t('Recording preferences — pre-count and latency compensation')}
          aria-label={t('Recording preferences')}
          onClick={() => {
            setManagerOpen(false)
            setImportMenuOpen(false)
            setRecordChoiceOpen(false)
            setMidiClockOpen(false)
            setRecordPrefsOpen(open => !open)
          }}
        >
          <SlidersHorizontal size={13} strokeWidth={1.85} aria-hidden="true" />
        </button>
        <button type="button" className={`icon-button transport-icon mixer-toggle ${props.mixerOpen ? 'active' : ''}`} data-short="Mix" title={`${t('Toggle mixer')} — ${bindingHint('mixer.toggle')}`} aria-label={t('Toggle mixer')} onClick={props.onMixerToggle}>
          <SlidersVertical size={13} strokeWidth={1.85} aria-hidden="true" />
        </button>
        <button
          type="button"
          className={`icon-button transport-icon virtual-midi-toggle ${props.virtualKeyboardActive ? 'active' : ''}`}
          title={t('Virtual MIDI keyboard — / (octave {octave}, velocity {velocity})', { octave: `${(props.virtualKeyboardOctave || 0) >= 0 ? '+' : ''}${props.virtualKeyboardOctave || 0}`, velocity: props.virtualKeyboardVelocity || 96 }).split('— /').join(`— ${bindingHint('transport.virtual-keyboard')}`)}
          aria-label={t('Virtual MIDI keyboard')}
          data-short="Keys"
          onClick={props.onVirtualKeyboardToggle}
        >
          <Keyboard size={13} strokeWidth={1.85} aria-hidden="true" />
        </button>
        <button
          type="button"
          data-testid="shortcut-help-button"
          className="icon-button transport-icon shortcut-help-toggle"
          title={`${t('Keyboard Shortcuts')} — ${bindingHint('help.shortcuts')}`}
          aria-label={t('Keyboard Shortcuts')}
          onClick={props.onShortcutHelp}
        >
          <CircleHelp size={13} strokeWidth={1.85} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="icon-button lang-toggle"
          title={t('Switch interface language (EN / 中文)')}
          aria-label={t('Switch interface language')}
          data-locale={locale}
          onClick={toggleLocale}
        >
          <Languages size={13} strokeWidth={1.85} aria-hidden="true" />
          <span className="lang-label">{locale === 'zh-CN' ? '中文' : 'EN'}</span>
        </button>
        <span className="transport-subdivider" aria-hidden="true" />
        <div className="import-menu-wrap">
          <button
            type="button"
            ref={importTriggerRef}
            className={`icon-button import-menu-button ${importMenuOpen ? 'active' : ''} ${props.importingAudio ? 'importing' : ''}`}
            data-short="Imp"
            title={t('Import project, vocal score, or audio')}
            aria-label={t('Import files')}
            aria-haspopup="menu"
            aria-expanded={importMenuOpen}
            onClick={() => {
              setManagerOpen(false)
              setRecordPrefsOpen(false)
              setRecordChoiceOpen(false)
              setMidiClockOpen(false)
              setImportMenuOpen(open => !open)
            }}
          >
            <Upload size={13} strokeWidth={1.85} aria-hidden="true" />
            <span className="btn-label">{props.importingAudio ? t('Importing…') : t('Import')}</span>
          </button>
          {importMenuOpen && typeof document !== 'undefined' && createPortal(
            <>
              <div className="import-menu-backdrop" onClick={() => setImportMenuOpen(false)} />
              <div ref={importMenuRef} className="import-menu-popover" role="menu" aria-label={t('Import files')}>
                <button type="button" role="menuitem" onClick={() => chooseImport('midi')}>
                  <FileMusic size={14} className="import-menu-icon" aria-hidden="true" />
                  <div className="import-menu-copy">
                    <strong>MIDI / MusicXML</strong>
                    <span>{t('.mid, .midi, .musicxml, .xml, .mxl project import')}</span>
                  </div>
                </button>
                <button type="button" role="menuitem" onClick={() => chooseImport('ustx')}>
                  <FileCode2 size={14} className="import-menu-icon" aria-hidden="true" />
                  <div className="import-menu-copy">
                    <strong>USTX / UFDATA / SVP</strong>
                    <span>{t('OpenUtau, UtaFormatix, or Synthesizer V vocal project')}</span>
                  </div>
                </button>
                <button type="button" role="menuitem" disabled={props.importingAudio} onClick={() => chooseImport('audio')}>
                  <FileAudio2 size={14} className="import-menu-icon" aria-hidden="true" />
                  <div className="import-menu-copy">
                    <strong>{props.importingAudio ? t('Transcribing audio…') : t('Audio')}</strong>
                    <span>{t('Import/transcribe wav, mp3, flac, or browser audio')}</span>
                  </div>
                </button>
              </div>
            </>,
            document.body,
          )}
          <input ref={midiImportInputRef} className="visually-hidden-file" type="file" accept=".mid,.midi,.musicxml,.xml,.mxl" onChange={event => handleImportFile('midi', event)} />
          <input ref={templatePackageInputRef} className="visually-hidden-file template-package-input" type="file" accept=".zip" onChange={handleTemplatePackageFile} />
          <input ref={ustxImportInputRef} className="visually-hidden-file" type="file" accept=".ustx,.zip,.ufdata,.svp" onChange={event => handleImportFile('ustx', event)} />
          <input ref={audioImportInputRef} className="visually-hidden-file" type="file" accept="audio/*,.wav,.mp3,.flac" disabled={props.importingAudio} onChange={event => handleImportFile('audio', event)} />
        </div>
        <button
          type="button"
          className={`icon-button export-drawer-button ${props.studioDrawerTab === 'export' ? 'active' : ''}`}
          title={t('Export audio, video, or score')}
          aria-label={t('Export')}
          onClick={() => props.onOpenExport?.()}
        >
          <Download size={13} strokeWidth={1.85} aria-hidden="true" />
          <span className="btn-label">{t('Export')}</span>
        </button>
        <button
          type="button"
          className={`icon-button studio-drawer-toggle ${props.studioDrawerOpen && props.studioDrawerTab !== 'export' ? 'active' : ''}`}
          title={t('Open/close Studio Inspector drawer')}
          aria-label={t('Toggle Studio Drawer')}
          onClick={() => props.onToggleStudioDrawer?.()}
        >
          <Layers size={13} strokeWidth={1.85} aria-hidden="true" />
          <span className="btn-label">{t('Studio')}</span>
        </button>
      </div>
      {typeof document !== 'undefined'
        ? createPortal(
            <LatencyCalibrationWizard
              open={latencyCalibrationOpen}
              inputDeviceId={props.recordingInputDeviceId}
              inputChannel={props.recordingInputChannel}
              onClose={() => setLatencyCalibrationOpen(false)}
              onApply={applyLatencyCalibration}
            />,
            document.body,
          )
        : (
            <LatencyCalibrationWizard
              open={latencyCalibrationOpen}
              inputDeviceId={props.recordingInputDeviceId}
              inputChannel={props.recordingInputChannel}
              onClose={() => setLatencyCalibrationOpen(false)}
              onApply={applyLatencyCalibration}
            />
          )}
      <DesktopWindowControls />
    </header>
  )
}
