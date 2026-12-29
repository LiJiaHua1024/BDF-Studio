import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Eraser, Lock, MoreHorizontal, MousePointer2, Paintbrush, Pencil, Scissors, SlidersVertical, X } from 'lucide-react'
import { api } from '../api'
import type { DiffSingerPredictedF0, Note, Project, PronunciationCandidate, TimelineState, Track, VoiceProfile } from '../types'
import { effectiveGridDivision, snapTicksToStep, type GridSnapMode } from '../types'
import { barForTick, barTicks as musicalBarTicks, isBeatStart, isMeasureStart, secondsToTicks, tickDurationSeconds, ticksForBar, ticksToSeconds } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import { hasFreshIndependentVocalRender, vocalRenderInputHash, vocalRenderIsStale } from '../renderFingerprint'
import { countBlankLyrics, defaultBeginnerLyric, fillBlankNoteLyrics, pitchComfortBand } from '../vocalAssist'
import { vocalAutomationPointsForLane, vocalClipAutomationBounds, writeVocalAutomationLanePoints } from '../vocalAutomation'
import { noteHasSingableContent } from '../vocalGuidePreview'
import { chordPitchClasses, expandedChordEvents } from '../chords'
import { SCALE_ROOT_NAMES, midiNoteName, normalizeStoredScaleRoot, projectKeySignature, scalePitchClasses, setProjectKeySignature, validScaleType } from '../scales'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { foldPitchClassesForMode, pitchesForFoldClasses } from '../folding'
import { auditionNotePitch } from '../noteAudition'
import { formatRuntimeMessage, tr, useI18n } from '../i18n'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import { readSystemClipboardTextSafe } from '../clipboard'
import AuditionKeyToggle from './AuditionKeyToggle'
import ScaleKeyControls from './ScaleKeyControls'
import { DawCheckbox, DawSelect, DawSlider, PitchCurveIcon, VibratoIcon } from './daw'
import { formatChord, formatPlatformChord, isImeComposing, isShortcutCaptureEvent, matchesShortcut, shortcutBindings } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'
import { useShortcutVersion } from '../shortcutHooks'

const KEY_WIDTH = 74
const RULER_HEIGHT = 30
const VELOCITY_HEIGHT = 54
const MIN_PITCH = 24
const MAX_PITCH = 96
const ALL_PITCHES = Array.from({ length: MAX_PITCH - MIN_PITCH + 1 }, (_, index) => MIN_PITCH + index)

const SINGLE_HAN_LYRIC = /^[\u3400-\u9fff\uf900-\ufaff]$/
const PHONEME_EDITOR_WIDTH = 292
const PHONEME_EDITOR_MAX_HEIGHT = 250
const PRONUNCIATION_LANGUAGES = new Set([
  'zh', 'zh-cn', 'mandarin', 'cmn', 'mixed', 'multilingual', 'zh-en', 'en-zh',
  'yue', 'cantonese', 'zh-hk', 'mixed-yue', 'yue-en', 'en-yue', 'cantonese-english',
])

function pronunciationSelectionEligible(lyric: string, language: string): boolean {
  return SINGLE_HAN_LYRIC.test(lyric.trim()) && PRONUNCIATION_LANGUAGES.has(language.toLowerCase())
}

function hexChannels(color: string): [number, number, number] {
  const normalized = color.trim().replace('#', '')
  const value = normalized.length === 3 ? normalized.split('').map(ch => ch + ch).join('') : normalized.padEnd(6, '0').slice(0, 6)
  return [parseInt(value.slice(0, 2), 16) || 0, parseInt(value.slice(2, 4), 16) || 0, parseInt(value.slice(4, 6), 16) || 0]
}

function colorAlpha(color: string, alpha: number) {
  const [r, g, b] = hexChannels(color)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function shadeColor(color: string, amount: number) {
  const [r, g, b] = hexChannels(color)
  const mix = (channel: number) => Math.max(0, Math.min(255, Math.round(amount >= 0 ? channel + (255 - channel) * amount : channel * (1 + amount))))
  return `rgb(${mix(r)}, ${mix(g)}, ${mix(b)})`
}

function noteTextColor(color: string) {
  const [r, g, b] = hexChannels(color)
  const luminance = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
  return luminance > 0.34 ? '#101216' : '#f3f5f8'
}

type Tool = 'select' | 'pencil' | 'slicer' | 'erase' | 'pitch' | 'pitchBrush' | 'fixedBrush' | 'pitchEraser' | 'vibrato' | 'modulation'

interface ViewState {
  rowHeight: number
  topPitch: number
}

interface NoteSnapshot {
  start: number
  duration: number
  pitch: number
}

interface DragState {
  mode: 'move' | 'resize' | 'resize-start' | 'create' | 'marquee' | 'velocity' | null
  noteId?: string
  clipId?: string
  startX: number
  startY: number
  originalStart: number
  originalDuration: number
  originalPitch: number
  createMoved?: boolean
  additive?: boolean
  baseIds?: string[]
  originals: Record<string, NoteSnapshot>
}

interface RenderedF0Curve {
  frame_ms: number
  times: number[]
  f0_hz: (number | null)[]
  source?: string
}

interface Props {
  project: Project
  track: Track | undefined
  clipId?: string
  voiceProfile?: VoiceProfile | null
  playheadTicks: number
  onSeek(ticks: number): void
  beginTransaction(): void
  endTransaction(): void
  cancelTransaction?(): void
  updateProject(mutator: (project: Project) => void, transient?: boolean, skipSave?: boolean, undoKey?: string): void
  onFlushSave?: () => Promise<boolean>
  onSyncServerSnapshot?: (project: Project) => void
  timeline: TimelineState
  loopRange?: { start: number; end: number } | null
  loopEnabled?: boolean
  onTimelineChange(timeline: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }): void
  onSelectVocalClip?(clipId: string): void
  headerPrefix?: ReactNode
  headerSuffix?: ReactNode
  vocalStatusControl?: ReactNode
}

function snap(ticks: number, step: number) {
  return Math.max(0, Math.round(ticks / step) * step)
}

function snapDelta(ticks: number, step: number) {
  return Math.round(ticks / step) * step
}

function blackKey(pitch: number) {
  return [1, 3, 6, 8, 10].includes(pitch % 12)
}

function noteName(pitch: number) {
  const names = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
  return `${names[pitch % 12]}${Math.floor(pitch / 12) - 1}`
}

const VOICELESS_CONSONANTS = new Set([
  'p', 'pʰ', 't', 'tʰ', 'k', 'kʰ', 'f', 's', 'x', 'h', 'ç', 'ɸ',
  'tɕ', 'tɕʰ', 'ɕ', 'ʈʂ', 'ʈʂʰ', 'ʂ', 'ts', 'tsʰ',
  'sh', 'th', 'ch', 'hh',
])

function canonicalConsonant(symbol: string) {
  return symbol.trim().replace(/[0-9]+$/g, '').toLowerCase()
}

function batchLyricTokens(text: string, language: string): string[] {
  const source = text.replace(/\r/g, ' ').trim()
  if (!source) return []
  const lower = language.toLowerCase()
  if (lower.startsWith('en')) return source.split(/\s+/).filter(Boolean)
  if (['ja', 'jp', 'japanese'].includes(lower)) {
    const SMALL_KANA = new Set(Array.from('ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ'))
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
      if (char === '-' || char === '_' || char === 'ー') {
        flushLatin()
        tokens.push(char === 'ー' ? '-' : char)
        continue
      }
      if (SMALL_KANA.has(char) && tokens.length && /[\u3040-\u30ff]/u.test(tokens[tokens.length - 1])) {
        tokens[tokens.length - 1] += char
        continue
      }
      if (/[\u3040-\u30ff]/u.test(char)) {
        flushLatin()
        tokens.push(char)
        continue
      }
      if (/[\u3400-\u4dbf\u4e00-\u9fff々]/u.test(char)) {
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
    // CJK punctuation is prosody markup, not a sung syllable; the backend phonemizer skips it too.
    flushLatin()
  }
  flushLatin()
  return tokens
}

function cloneNote(note: Note): Note {
  return JSON.parse(JSON.stringify(note))
}

const PIANO_NOTE_CLIPBOARD_STORAGE_KEY = 'bdf-studio-piano-note-clipboard-v1'
const PIANO_NOTE_SYSTEM_CLIPBOARD_KIND = 'bdf-studio-piano-note-clipboard'

function clipboardNumber(value: unknown, min: number, max: number, integer = false): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max && (!integer || Number.isInteger(value))
}

function clipboardBoolean(value: unknown): value is boolean {
  return typeof value === 'boolean'
}

function clipboardNoteFromUnknown(value: unknown): Note | null {
  if (!value || typeof value !== 'object') return null
  const source = value as Record<string, unknown>
  if (!clipboardNumber(source.start_ticks, 0, 100000000, true)) return null
  if (!clipboardNumber(source.duration_ticks, 1, 100000000, true)) return null
  if (!clipboardNumber(source.pitch, 0, 127, true)) return null
  if (!clipboardNumber(source.velocity, 1, 127, true)) return null
  if (typeof source.lyric !== 'string') return null
  if (!Array.isArray(source.phonemes) || !Array.isArray(source.pitch_curve) || !Array.isArray(source.techniques)) return null
  const phonemes: Note['phonemes'] = []
  for (const item of source.phonemes) {
    if (!item || typeof item !== 'object') return null
    const phoneme = item as Record<string, unknown>
    if (typeof phoneme.symbol !== 'string' || !clipboardNumber(phoneme.start_ms, -3600000, 3600000) || !clipboardNumber(phoneme.duration_ms, 0, 3600000) || !clipboardBoolean(phoneme.is_vowel) || !clipboardBoolean(phoneme.locked)) return null
    phonemes.push({ symbol: phoneme.symbol, start_ms: phoneme.start_ms, duration_ms: phoneme.duration_ms, is_vowel: phoneme.is_vowel, locked: phoneme.locked })
  }
  const pitchCurve: Note['pitch_curve'] = []
  for (const item of source.pitch_curve) {
    if (!item || typeof item !== 'object') return null
    const point = item as Record<string, unknown>
    if (!clipboardNumber(point.offset_ms, 0, 3600000) || !clipboardNumber(point.cents, -12000, 12000)) return null
    pitchCurve.push({ offset_ms: point.offset_ms, cents: point.cents })
  }
  const techniques: string[] = []
  for (const item of source.techniques) {
    if (typeof item !== 'string') return null
    techniques.push(item)
  }
  const note: Note = {
    id: typeof source.id === 'string' ? source.id : 'clipboard_note',
    start_ticks: source.start_ticks,
    duration_ticks: source.duration_ticks,
    pitch: source.pitch,
    lyric: source.lyric,
    velocity: source.velocity,
    phonemes,
    pitch_curve: pitchCurve,
    techniques,
  }
  if (source.language !== undefined) {
    if (typeof source.language !== 'string' && source.language !== null) return null
    note.language = source.language as string | null
  }
  if (source.lyric_verses !== undefined) {
    if (!source.lyric_verses || typeof source.lyric_verses !== 'object' || Array.isArray(source.lyric_verses)) return null
    const verses: Record<string, string> = {}
    for (const [k, v] of Object.entries(source.lyric_verses)) {
      if (typeof v !== 'string') return null
      verses[k] = v
    }
    ;(note as any).lyric_verses = verses
  }
  if (source.pitch_snap_first !== undefined) {
    if (!clipboardBoolean(source.pitch_snap_first)) return null
    note.pitch_snap_first = source.pitch_snap_first
  }
  if (source.pitch_modulation !== undefined) {
    if (!clipboardNumber(source.pitch_modulation, 0, 2)) return null
    note.pitch_modulation = source.pitch_modulation
  }
  if (source.vibrato === null) note.vibrato = null
  else if (source.vibrato && typeof source.vibrato === 'object') {
    const vibrato = source.vibrato as Record<string, unknown>
    if (!clipboardNumber(vibrato.start_ratio, 0, 1) || !clipboardNumber(vibrato.depth_cents, 0, 12000) || !clipboardNumber(vibrato.frequency_hz, 0.01, 40) || !clipboardNumber(vibrato.phase, -1000000, 1000000)) return null
    note.vibrato = { start_ratio: vibrato.start_ratio, depth_cents: vibrato.depth_cents, frequency_hz: vibrato.frequency_hz, phase: vibrato.phase }
    if (vibrato.attack_ratio !== undefined) {
      if (!clipboardNumber(vibrato.attack_ratio, 0, 1)) return null
      note.vibrato.attack_ratio = vibrato.attack_ratio
    }
    if (vibrato.release_ratio !== undefined) {
      if (!clipboardNumber(vibrato.release_ratio, 0, 1)) return null
      note.vibrato.release_ratio = vibrato.release_ratio
    }
  } else if (source.vibrato !== undefined) return null
  return note
}

const MAX_CLIPBOARD_TEXT_BYTES = 262_144
const MAX_CLIPBOARD_JSON_DEPTH = 16
const MAX_CLIPBOARD_NOTES = 2000

function exceedsJsonNestingDepth(text: string, maxDepth: number): boolean {
  let depth = 0
  let inString = false
  let escaped = false
  for (let i = 0; i < text.length; i++) {
    const ch = text.charCodeAt(i)
    if (inString) {
      if (escaped) {
        escaped = false
      } else if (ch === 92) {
        escaped = true
      } else if (ch === 34) {
        inString = false
      }
      continue
    }
    if (ch === 34) {
      inString = true
    } else if (ch === 123 || ch === 91) {
      depth += 1
      if (depth > maxDepth) return true
    } else if (ch === 125 || ch === 93) {
      if (depth > 0) depth -= 1
    }
  }
  return false
}

function pianoClipboardPayload(notes: Note[]) {
  return { application: 'bdf-studio', kind: PIANO_NOTE_SYSTEM_CLIPBOARD_KIND, version: 1, notes }
}

function validatePianoClipboardPayload(value: unknown): Note[] | null {
  if (!value || typeof value !== 'object') return null
  const payload = value as Record<string, unknown>
  if (
    payload.application !== 'bdf-studio'
    || payload.kind !== PIANO_NOTE_SYSTEM_CLIPBOARD_KIND
    || payload.version !== 1
    || !Array.isArray(payload.notes)
    || !payload.notes.length
    || payload.notes.length > MAX_CLIPBOARD_NOTES
  ) return null
  const notes: Note[] = []
  for (const item of payload.notes) {
    const note = clipboardNoteFromUnknown(item)
    if (!note) return null
    notes.push(note)
  }
  return notes
}

function parsePianoClipboardText(text: string): { notes: Note[] | null; error: string } {
  if (!text.trim()) return { notes: null, error: '' }
  const byteLen = typeof TextEncoder !== 'undefined' ? new TextEncoder().encode(text).length : text.length * 2
  const marked = text.includes(PIANO_NOTE_SYSTEM_CLIPBOARD_KIND)
  if (byteLen > MAX_CLIPBOARD_TEXT_BYTES) {
    return marked
      ? { notes: null, error: tr('system clipboard note data exceeds safety limits; paste was not changed') }
      : { notes: null, error: '' }
  }
  if (exceedsJsonNestingDepth(text, MAX_CLIPBOARD_JSON_DEPTH)) {
    return { notes: null, error: tr('system clipboard JSON exceeds maximum nesting depth; paste was not changed') }
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    return marked ? { notes: null, error: tr('system clipboard contains malformed BDF Studio note data; paste was not changed') } : { notes: null, error: '' }
  }
  if (!parsed || typeof parsed !== 'object' || (parsed as Record<string, unknown>).kind !== PIANO_NOTE_SYSTEM_CLIPBOARD_KIND) return { notes: null, error: '' }
  const rawNotes = (parsed as Record<string, unknown>).notes
  if (Array.isArray(rawNotes) && rawNotes.length > MAX_CLIPBOARD_NOTES) {
    return { notes: null, error: tr('system clipboard note data exceeds safety limits; paste was not changed') }
  }
  const notes = validatePianoClipboardPayload(parsed)
  return notes ? { notes, error: '' } : { notes: null, error: tr('system clipboard contains invalid BDF Studio note data; paste was not changed') }
}

function readStoredPianoNoteClipboard(): Note[] {
  try {
    const raw = safeStorageGet(PIANO_NOTE_CLIPBOARD_STORAGE_KEY)
    if (!raw) return []
    return parsePianoClipboardText(raw).notes || []
  } catch {
    return []
  }
}

async function readSystemPianoNoteClipboard(): Promise<{ notes: Note[] | null; error: string }> {
  const text = await readSystemClipboardTextSafe()
  if (!text) return { notes: null, error: '' }
  try {
    return parsePianoClipboardText(text)
  } catch {
    return { notes: null, error: '' }
  }
}
function lyricLanguageMismatch(lyric: string, language: string): boolean {
  if (!lyric.trim() || lyric.trim() === '-' || lyric.trim() === '_') return false
  return Boolean(lyricLanguageProblem(lyric, language))
}



function lyricLanguageProblem(text: string, language: string): string {
  const value = text.trim()
  if (!value) return ''
  const lower = (language || '').toLowerCase()
  const punctuation = new Set(Array.from('，。！？、,.!?'))
  const jaPunctuation = new Set(Array.from("・「」『』〜~'"))
  const cjk = (char: string) => /[\u3400-\u9fff\uf900-\ufaff]/u.test(char)
  const latin = (char: string) => /[A-Za-z']/u.test(char)
  const chars = Array.from(value)
  const firstInvalid = (allowed: (char: string) => boolean, extraPunct?: Set<string>) =>
    chars.find(char => !/\s/u.test(char) && !punctuation.has(char) && !(extraPunct && extraPunct.has(char)) && char !== '-' && char !== '_' && !allowed(char))
  if (['zh', 'zh-cn', 'mandarin', 'cmn'].includes(lower)) {
    const invalid = firstInvalid(cjk)
    if (invalid) return tr("Mandarin lyrics contain unsupported character '{char}'", { char: invalid })
  } else if (['yue', 'cantonese', 'zh-hk'].includes(lower)) {
    const invalid = firstInvalid(cjk)
    if (invalid) return tr("Cantonese lyrics contain unsupported character '{char}'", { char: invalid })
  } else if (['mixed', 'multilingual', 'zh-en', 'en-zh', 'mixed-yue', 'yue-en', 'en-yue', 'cantonese-english'].includes(lower)) {
    if (/[\u3040-\u30ff]/u.test(value)) return tr('Japanese script is not supported in mixed Mandarin/English mode')
    const invalid = firstInvalid(char => cjk(char) || latin(char))
    if (invalid) return tr("mixed-language lyrics contain unsupported character '{char}'", { char: invalid })
  } else if (['ja', 'jp', 'japanese'].includes(lower)) {
    const kanaKanjiOrLatin = (char: string) => /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff々ー]/u.test(char) || latin(char)
    const invalid = firstInvalid(kanaKanjiOrLatin, jaPunctuation)
    if (invalid) return tr("Japanese lyrics contain unsupported character '{char}'", { char: invalid })
  } else if (['en', 'en-us', 'en-gb', 'english'].includes(lower)) {
    const invalid = firstInvalid(latin)
    if (invalid) return tr("English lyrics contain unsupported character '{char}'", { char: invalid })
    if (value !== '-' && value !== '_' && !/[A-Za-z]/u.test(value)) {
      return tr("no English words found in '{value}'", { value })
    }
  }
  return ''
}

export default function PianoRoll(props: Props) {
  const { locale, t } = useI18n()
  useShortcutVersion()
  const bindingHint = (id: string) => shortcutBindings(id).map(formatChord).join(' / ')
  const shortcutTitle = (key: string, id: string, token: string) => {
    const hint = bindingHint(id)
    const translated = t(key)
    const needle = `(${token})`
    return translated.includes(needle) ? translated.split(needle).join(`(${hint})`) : `${translated} (${hint})`
  }
  const latestTimelineRef = useRef(props.timeline)
  latestTimelineRef.current = props.timeline
  const scrollTicksRef = useRef(props.timeline.scrollTicks)
  const interactiveScrollActiveRef = useRef(false)
  const scrollIdleTimerRef = useRef<number | null>(null)
  const prevPropScrollRef = useRef(props.timeline.scrollTicks)
  if (prevPropScrollRef.current !== props.timeline.scrollTicks) {
    prevPropScrollRef.current = props.timeline.scrollTicks
    scrollTicksRef.current = props.timeline.scrollTicks
  }
  const drawRef = useRef<() => void>(() => {})
  const playheadOverlayRef = useRef<HTMLDivElement | null>(null)
  const playheadTicksRef = useRef(props.playheadTicks)
  playheadTicksRef.current = props.playheadTicks
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const shellRef = useRef<HTMLDivElement | null>(null)
  const pianoHoverRef = useRef(false)
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const wrapSizeRef = useRef({ width: 0, height: 0 })
  const keyboardCanvasRef = useRef<HTMLCanvasElement | null>(null)
  const [wrapResizeVersion, setWrapResizeVersion] = useState(0)
  const [tool, setTool] = useState<Tool>('select')
  const [auditionEnabled, setAuditionEnabled] = useState(() => safeStorageGet('bdf_studio_note_audition') !== 'off')
  const [scaleMode, setScaleMode] = useState(() => safeStorageGet('bdf_studio_scale_mode') === 'chord' ? 'chord' : 'scale')
  const [scaleBackgroundEnabled, setScaleBackgroundEnabled] = useState(() => safeStorageGet('bdf_studio_scale_background') === 'on')
  const projectKey = projectKeySignature(props.project)
  const [scaleRoot, setScaleRoot] = useState(() => projectKey.root)
  const [scaleType, setScaleType] = useState(() => projectKey.scale)
  useEffect(() => {
    const next = projectKeySignature(props.project)
    setScaleRoot(next.root)
    setScaleType(next.scale)
  }, [props.project.id, props.project.metadata?.key_signature?.root, props.project.metadata?.key_signature?.scale])
  const [scaleFoldEnabled, setScaleFoldEnabled] = useState(() => safeStorageGet('bdf_studio_scale_fold') === 'on')
  const [autoFillLyric, setAutoFillLyric] = useState(() => safeStorageGet('bdf_studio_auto_fill_lyric') !== 'off')
  const lastAuditionRef = useRef<{ pitch: number; at: number } | null>(null)
  const newlyCreatedNoteIdRef = useRef<string | null>(null)
  const emptyGridClickRef = useRef<{ at: number; x: number; y: number } | null>(null)
  const [view, setView] = useState<ViewState>({ rowHeight: 15, topPitch: 79 })
  const [selectedNoteIds, setSelectedNoteIds] = useState<string[]>([])
  const noteSelectionAnchorRef = useRef<string | null>(null)
  const melismaGestureRef = useRef<{ hostId: string; start: number; duration: number; originalDuration: number; startX: number; pitch: number } | null>(null)
  const [melismaDraft, setMelismaDraft] = useState<{ start: number; duration: number; pitch: number } | null>(null)
  const [editing, setEditing] = useState<{ note: Note; x: number; y: number; value: string } | null>(null)
  const [lyricEditError, setLyricEditError] = useState('')
  const skipLyricBlurCommitRef = useRef(false)
  const [marquee, setMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null)
  const [menu, setMenu] = useState<{ x: number; y: number; noteId?: string; splitTicks?: number } | null>(null)
  const [splitError, setSplitError] = useState<string | null>(null)
  const splitErrorTimerRef = useRef<number | null>(null)
  const pitchReadoutTimerRef = useRef<number | null>(null)
  const lyricBlurTimerRef = useRef<number | null>(null)
  const showSplitError = useCallback((message: string | null, durationMs = 3200, onlyIfMatches?: string) => {
    if (splitErrorTimerRef.current !== null) {
      window.clearTimeout(splitErrorTimerRef.current)
      splitErrorTimerRef.current = null
    }
    setSplitError(message)
    if (message && durationMs > 0) {
      splitErrorTimerRef.current = window.setTimeout(() => {
        splitErrorTimerRef.current = null
        if (onlyIfMatches !== undefined) {
          setSplitError(current => (current === onlyIfMatches ? null : current))
        } else {
          setSplitError(null)
        }
      }, durationMs)
    }
  }, [])
  const scheduleClearPitchReadout = useCallback((durationMs = 1600) => {
    if (pitchReadoutTimerRef.current !== null) {
      window.clearTimeout(pitchReadoutTimerRef.current)
      pitchReadoutTimerRef.current = null
    }
    pitchReadoutTimerRef.current = window.setTimeout(() => {
      pitchReadoutTimerRef.current = null
      setPitchReadout(null)
    }, durationMs)
  }, [])
  const updatePitchReadout = useCallback((value: string | null, clearAfterMs?: number) => {
    if (pitchReadoutTimerRef.current !== null) {
      window.clearTimeout(pitchReadoutTimerRef.current)
      pitchReadoutTimerRef.current = null
    }
    setPitchReadout(value)
    if (value && clearAfterMs && clearAfterMs > 0) {
      pitchReadoutTimerRef.current = window.setTimeout(() => {
        pitchReadoutTimerRef.current = null
        setPitchReadout(null)
      }, clearAfterMs)
    }
  }, [])
  const scheduleResetSkipLyricBlur = useCallback(() => {
    if (lyricBlurTimerRef.current !== null) {
      window.clearTimeout(lyricBlurTimerRef.current)
      lyricBlurTimerRef.current = null
    }
    skipLyricBlurCommitRef.current = true
    lyricBlurTimerRef.current = window.setTimeout(() => {
      lyricBlurTimerRef.current = null
      skipLyricBlurCommitRef.current = false
    }, 80)
  }, [])
  useEffect(() => () => {
    if (splitErrorTimerRef.current !== null) window.clearTimeout(splitErrorTimerRef.current)
    if (pitchReadoutTimerRef.current !== null) window.clearTimeout(pitchReadoutTimerRef.current)
    if (lyricBlurTimerRef.current !== null) window.clearTimeout(lyricBlurTimerRef.current)
  }, [])
  const isTrackFrozen = Boolean(props.track?.frozen)
  const frozenTrackMessage = () => props.track
    ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: props.track.name })
    : ''
  const notifyFrozenTrack = () => {
    const message = frozenTrackMessage()
    if (!message) return
    showSplitError(message, 3200)
  }
  const [vibratoEditor, setVibratoEditor] = useState<{ noteId: string; x: number; y: number } | null>(null)
  const [phonemeEditor, setPhonemeEditor] = useState<{ noteId: string; x: number; y: number; value: string; error?: string; candidates?: PronunciationCandidate[]; candidatesLoading?: boolean; candidatesError?: string } | null>(null)
  const [batchLyricEditor, setBatchLyricEditor] = useState<{ value: string; skipTenuto: boolean; fillRest: boolean } | null>(null)
  const [actionsMenuOpen, setActionsMenuOpen] = useState(false)
  const [actionsPopoverPos, setActionsPopoverPos] = useState<{ top: number; left: number } | null>(null)
  const actionsWrapRef = useRef<HTMLDivElement | null>(null)
  const actionsPopoverRef = useRef<HTMLDivElement | null>(null)
  const userScrolledPitchRef = useRef(false)
  const pianoMenuRef = useRef<HTMLDivElement | null>(null)
  const vibratoEditorRef = useRef<HTMLDivElement | null>(null)
  const phonemeEditorRef = useRef<HTMLDivElement | null>(null)
  const batchLyricEditorRef = useRef<HTMLDivElement | null>(null)

  const activeTargetRef = useRef({ projectId: props.project.id, trackId: props.track?.id || '' })
  activeTargetRef.current = { projectId: props.project.id, trackId: props.track?.id || '' }
  const latestProjectRef = useRef(props.project)
  latestProjectRef.current = props.project
  const mutationSeqRef = useRef(0)
  const pasteSeqRef = useRef(0)
  const syncPhonemeSeqRef = useRef(0)
  const bakePitchSeqRef = useRef(0)
  const asyncTxSeqRef = useRef<number | null>(null)
  const asyncTxProjectIdRef = useRef<string | null>(null)
  const vibratoTransactionOpenRef = useRef(false)
  const vibratoProjectIdRef = useRef<string | null>(null)
  const anchorSessionRef = useRef<{ noteId: string } | null>(null)
  const anchorProjectIdRef = useRef<string | null>(null)
  const vibratoEditorStateRef = useRef(vibratoEditor)
  vibratoEditorStateRef.current = vibratoEditor
  const endTransactionRef = useRef(props.endTransaction)
  endTransactionRef.current = props.endTransaction
  const cancelTransactionRef = useRef(props.cancelTransaction)
  cancelTransactionRef.current = props.cancelTransaction

  useDismissibleLayer(actionsMenuOpen, () => setActionsMenuOpen(false), [actionsWrapRef, actionsPopoverRef])
  useDismissibleLayer(Boolean(menu), () => setMenu(null), pianoMenuRef)
  useDismissibleLayer(Boolean(vibratoEditor), () => closeVibratoEditor(), vibratoEditorRef)
  useDismissibleLayer(Boolean(phonemeEditor), () => setPhonemeEditor(null), phonemeEditorRef)
  useDismissibleLayer(Boolean(batchLyricEditor), () => setBatchLyricEditor(null), batchLyricEditorRef)

  useEffect(() => {
    mutationSeqRef.current += 1
    pasteSeqRef.current += 1
    syncPhonemeSeqRef.current += 1
    bakePitchSeqRef.current += 1
    if (asyncTxSeqRef.current !== null) {
      const openProjectId = asyncTxProjectIdRef.current
      asyncTxSeqRef.current = null
      asyncTxProjectIdRef.current = null
      if (openProjectId === props.project.id) props.endTransaction()
    }
    setPhonemeEditor(null)
    setBatchLyricEditor(null)
    setEditing(null)
    setSyncingPhonemes(false)
    setBakingAiPitch(false)
    setSplitError(null)
  }, [props.project.id, props.track?.id])

  useEffect(() => {
    if (vibratoTransactionOpenRef.current) {
      if (vibratoProjectIdRef.current === props.project.id) props.endTransaction()
      vibratoTransactionOpenRef.current = false
      vibratoProjectIdRef.current = null
    }
    if (anchorSessionRef.current) {
      if (anchorProjectIdRef.current === props.project.id) props.endTransaction()
      anchorSessionRef.current = null
      anchorProjectIdRef.current = null
    }
    setVibratoEditor(null)
    setBatchLyricEditor(null)
    const prevScope = dragScopeRef.current
    dragScopeRef.current = {
      projectId: props.project.id,
      trackId: props.track?.id,
      clipId: props.clipId,
    }
    const projectOrTrackChanged = prevScope.projectId !== props.project.id || prevScope.trackId !== props.track?.id
    const clipSwitchedAwayFromActiveDrag = prevScope.clipId !== undefined
      && prevScope.clipId !== props.clipId
      && !(dragRef.current && dragRef.current.clipId === props.clipId)
    if (projectOrTrackChanged || clipSwitchedAwayFromActiveDrag) {
      cancelCanvasDragsRef.current()
    }
  }, [props.project.id, props.track?.id, props.clipId])

  useEffect(() => () => {
    cancelCanvasDragsRef.current()
    if (vibratoTransactionOpenRef.current || anchorSessionRef.current || asyncTxSeqRef.current !== null) {
      vibratoTransactionOpenRef.current = false
      vibratoProjectIdRef.current = null
      anchorSessionRef.current = null
      anchorProjectIdRef.current = null
      asyncTxSeqRef.current = null
      asyncTxProjectIdRef.current = null
      endTransactionRef.current()
    }
  }, [])
  const cancelCanvasDragsRef = useRef<() => void>(() => {})
  const dragScopeRef = useRef<{ projectId: string; trackId: string | undefined; clipId: string | undefined }>({
    projectId: props.project.id,
    trackId: props.track?.id,
    clipId: props.clipId,
  })
  const dragRef = useRef<DragState | null>(null)
  const pitchDragRef = useRef<{ noteId: string; pointIndex: number; startX: number; startY: number; originals: { noteId: string; pointIndex: number; offset_ms: number; cents: number }[] } | null>(null)
  const suppressAnchorContextMenuUntilRef = useRef(0)
  const anchorMarqueeRef = useRef<{ startX: number; startY: number; additive: boolean; baseIds: string[] } | null>(null)
  const [anchorMarquee, setAnchorMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null)
  const [selectedPitchAnchors, setSelectedPitchAnchors] = useState<string[]>([])
  const framedTrackRef = useRef('')
  function visiblePitchRowsFor(rowHeight: number) {
    const pianoHeight = Math.max(100, (wrapRef.current?.clientHeight || 320) - RULER_HEIGHT - VELOCITY_HEIGHT)
    return Math.max(1, Math.floor(pianoHeight / Math.max(1, rowHeight)))
  }
  function minTopPitchFor(rowHeight: number) {
    return Math.min(MAX_PITCH, MIN_PITCH + visiblePitchRowsFor(rowHeight) - 1)
  }
  function withClampedRowHeight(current: { topPitch: number; rowHeight: number }, nextRowHeight: number) {
    const rowHeight = Math.max(8, Math.min(28, nextRowHeight))
    const folded = foldedScalePitches()
    return {
      rowHeight,
      topPitch: folded ? current.topPitch : Math.max(minTopPitchFor(rowHeight), Math.min(MAX_PITCH, current.topPitch)),
    }
  }
  const editorTrack = useMemo(() => {
    if (!props.track || !props.clipId) return props.track
    const clip = (props.track.vocal_clips || []).find(item => item.id === props.clipId)
    return {
      ...props.track,
      notes: props.track.notes.filter(note => note.clip_id === props.clipId),
      automation: {
        ...(clip?.automation || props.track.automation),
        pitch_cents: vocalAutomationPointsForLane(props.track, props.clipId, 'pitch_cents'),
      },
    }
  }, [props.track, props.clipId])
  const editorNotes = useMemo(() => editorTrack?.notes || [], [editorTrack])
  const siblingClipNotes = useMemo(() => {
    if (!props.track || !props.clipId) return []
    const disabledClipIds = new Set((props.track.vocal_clips || []).filter(item => item.disabled).map(item => item.id))
    return props.track.notes.filter(note => note.clip_id !== props.clipId && (!note.clip_id || !disabledClipIds.has(note.clip_id)))
  }, [props.track, props.clipId])

  useEffect(() => {
    userScrolledPitchRef.current = false
  }, [props.project.id, props.track?.id, props.clipId])

  useEffect(() => {
    const track = props.track
    if (!track) return
    const trackChanged = framedTrackRef.current !== track.id
    if (trackChanged) framedTrackRef.current = track.id
    if (!trackChanged && userScrolledPitchRef.current) return
    const sourceNotes = editorNotes.length ? editorNotes : track.notes
    const comfort = track.type === 'vocal' ? pitchComfortBand(props.voiceProfile) : null
    const pitches = sourceNotes.length
      ? sourceNotes.map(note => note.pitch)
      : comfort
        // Measured ranges are fractional; a fractional top pitch would give drawn notes pitches the server rejects.
        ? [Math.floor(comfort.lowMidi), Math.ceil(comfort.highMidi)]
        : [60, 67]
    const minPitch = Math.min(...pitches)
    const maxPitch = Math.max(...pitches)
    const sorted = [...pitches].sort((a, b) => a - b)
    const medianPitch = sorted[Math.floor(sorted.length / 2)]
    setView(current => {
      const rows = visiblePitchRowsFor(current.rowHeight)
      const bottomPitch = current.topPitch - rows + 1
      if (minPitch >= bottomPitch && maxPitch <= current.topPitch) return current
      const span = maxPitch - minPitch + 1
      const centeredTop = Math.round(medianPitch + (rows - 1) / 2)
      const margin = Math.max(1, Math.floor((rows - span) / 2))
      const desiredTop = span < rows ? maxPitch + margin : centeredTop
      const topPitch = Math.max(minTopPitchFor(current.rowHeight), Math.min(MAX_PITCH, desiredTop))
      return topPitch === current.topPitch ? current : { ...current, topPitch }
    })
  }, [props.track?.id, props.clipId, wrapResizeVersion])

  const pitchStrokeRef = useRef<{ points: { ticks: number; value: number; curve: string; voiced?: boolean; absolute_pitch?: number | null; drawn_pitch?: number }[]; minTick: number; maxTick: number; spans: { minTick: number; maxTick: number }[]; spanOpen: boolean } | null>(null)
  const pitchEraseRef = useRef<{ minTick: number; maxTick: number; button: 0 | 2 } | null>(null)
  const fixedStrokeRef = useRef<{ points: { ticks: number; value: number; curve: string }[]; minTick: number; maxTick: number; spans: { minTick: number; maxTick: number }[]; spanOpen: boolean } | null>(null)
  const fixedSourceF0Ref = useRef<RenderedF0Curve | null>(null)
  const vibratoGestureRef = useRef<{ mode: 'create' | 'depth' | 'phase' | 'frequency' | 'attack' | 'release'; noteId: string; startX: number; startY: number; original: NonNullable<Note['vibrato']> | null; moved: boolean } | null>(null)
  const vibratoMarqueeRef = useRef<{ startX: number; startY: number; additive: boolean; baseIds: string[] } | null>(null)
  const [vibratoMarquee, setVibratoMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null)
  const [selectedVibratoNoteIds, setSelectedVibratoNoteIds] = useState<string[]>([])
  const modulationDragRef = useRef<{ noteId: string; startY: number; original: number; moved: boolean } | null>(null)
  const [renderedF0, setRenderedF0] = useState<RenderedF0Curve | null>(null)
  const [predictedF0, setPredictedF0] = useState<DiffSingerPredictedF0 | null>(null)
  const [showPhonemeStrip, setShowPhonemeStrip] = useState(() => safeStorageGet('bdf_studio_show_phoneme_strip') === 'on')
  const [syncingPhonemes, setSyncingPhonemes] = useState(false)
  const [bakingAiPitch, setBakingAiPitch] = useState(false)
  const pianoPhonemeDragRef = useRef<{
    noteId: string
    edge: 'start' | 'between' | 'end'
    index: number
    startX: number
    originalBoundary: number
    originals: Note['phonemes']
    pxPerMs: number
    durationMs: number
  } | null>(null)
  const clipboardRef = useRef<Note[]>([])

  useEffect(() => {
    const stored = readStoredPianoNoteClipboard()
    clipboardRef.current = stored
  }, [])
  const [pitchReadout, setPitchReadout] = useState<string | null>(null)
  const ppq = props.project.ppq
  const gridDivision = effectiveGridDivision(props.timeline, false) ?? 4
  const snapDivision = effectiveGridDivision(props.timeline, true)
  const snapStep = snapDivision === null ? null : Math.max(1, Math.round(ppq / snapDivision))
  const snapMusical = (ticks: number) => snapTicksToStep(ticks, snapStep)
  const selectedSet = new Set(selectedNoteIds)

  const [foldCanvasWidth, setFoldCanvasWidth] = useState(1200)
  const [foldScrollTicks, setFoldScrollTicks] = useState(() => getLiveScrollTicks())
  const scaleModeRef = useRef(scaleMode)
  scaleModeRef.current = scaleMode
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const update = () => setFoldCanvasWidth(canvas.getBoundingClientRect().width || 1200)
    update()
    const observer = new ResizeObserver(update)
    observer.observe(canvas)
    return () => observer.disconnect()
  }, [])
  useEffect(() => {
    if (scaleMode === 'chord') setFoldScrollTicks(getLiveScrollTicks())
  }, [scaleMode])
  const foldVisibleStart = scaleMode === 'chord' ? foldScrollTicks : 0
  const foldVisibleEnd = scaleMode === 'chord' ? foldVisibleStart + (Math.max(120, foldCanvasWidth - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq : 0
  const foldedPitchClasses = useMemo(
    () => foldPitchClassesForMode(props.project, scaleMode, scaleRoot, scaleType, foldVisibleStart, foldVisibleEnd),
    [props.project, scaleMode, scaleRoot, scaleType, foldVisibleStart, foldVisibleEnd],
  )
  const scaleFoldActive = scaleFoldEnabled && !!foldedPitchClasses

  const foldedPitches = useMemo(() => {
    if (!scaleFoldActive || !foldedPitchClasses) return null
    return pitchesForFoldClasses(foldedPitchClasses, MIN_PITCH, MAX_PITCH)
  }, [scaleFoldActive, foldedPitchClasses])

  function foldedScalePitches() {
    return foldedPitches
  }

  function foldedAnchorIndex(pitches: number[]) {
    const anchor = pitches.find(pitch => pitch <= view.topPitch) || pitches[pitches.length - 1]
    return Math.max(0, pitches.indexOf(anchor))
  }

  function pitchVisibleWhenFolded(pitch: number) {
    return !scaleFoldActive || foldedPitchClasses.has(((Math.round(pitch) % 12) + 12) % 12)
  }

  useEffect(() => {
    if (!props.track) return
    const visibleIds = new Set(editorNotes.filter(note => pitchVisibleWhenFolded(note.pitch)).map(note => note.id))
    const pruneIds = (ids: string[]) => ids.filter(id => visibleIds.has(id))
    setSelectedNoteIds(current => {
      const next = pruneIds(current)
      return next.length === current.length ? current : next
    })
    setSelectedVibratoNoteIds(current => {
      const next = pruneIds(current)
      return next.length === current.length ? current : next
    })
    setSelectedPitchAnchors(current => {
      const next = current.filter(key => visibleIds.has(key.split(':')[0]))
      return next.length === current.length ? current : next
    })
    if (vibratoEditorStateRef.current && !visibleIds.has(vibratoEditorStateRef.current.noteId)) {
      closeVibratoEditor()
    }
    setPhonemeEditor(current => current && !visibleIds.has(current.noteId) ? null : current)
    setEditing(current => current && !visibleIds.has(current.note.id) ? null : current)
  }, [editorNotes, scaleFoldActive, foldedPitchClasses, props.track])

  const xForTick = useCallback((ticks: number) => KEY_WIDTH + ((ticks - scrollTicksRef.current) / ppq) * props.timeline.pxPerBeat, [props.timeline.pxPerBeat, ppq])
  const tickForX = useCallback((x: number) => Math.max(0, scrollTicksRef.current + ((x - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq), [props.timeline.pxPerBeat, ppq])
  const xForTickRef = useRef(xForTick)
  xForTickRef.current = xForTick
  const yForPitch = useCallback((pitch: number) => {
    const folded = foldedScalePitches()
    if (!folded) return RULER_HEIGHT + (view.topPitch - pitch) * view.rowHeight
    let coordinate = 0
    if (pitch >= folded[0]) coordinate = 0
    else if (pitch <= folded[folded.length - 1]) coordinate = folded.length - 1
    else {
      for (let index = 0; index < folded.length - 1; index++) {
        const high = folded[index]
        const low = folded[index + 1]
        if (high >= pitch && pitch >= low) {
          coordinate = index + (high - pitch) / Math.max(1, high - low)
          break
        }
      }
    }
    return RULER_HEIGHT + (coordinate - foldedAnchorIndex(folded)) * view.rowHeight
  }, [view, scaleFoldActive, foldedPitches])
  const pitchForY = useCallback((y: number) => {
    const folded = foldedScalePitches()
    if (!folded) return Math.max(MIN_PITCH, Math.min(MAX_PITCH, view.topPitch - Math.floor((y - RULER_HEIGHT) / view.rowHeight)))
    const row = Math.floor((y - RULER_HEIGHT) / view.rowHeight)
    const index = Math.max(0, Math.min(folded.length - 1, foldedAnchorIndex(folded) + row))
    return folded[index]
  }, [view, scaleFoldActive, foldedPitches])
  const continuousPitchForY = useCallback((y: number) => {
    const folded = foldedScalePitches()
    if (!folded) return view.topPitch - (y - RULER_HEIGHT) / view.rowHeight
    const coordinate = Math.max(0, Math.min(folded.length - 1, (y - RULER_HEIGHT) / view.rowHeight + foldedAnchorIndex(folded)))
    const index = Math.min(folded.length - 2, Math.floor(coordinate))
    const fraction = Math.max(0, Math.min(1, coordinate - index))
    const high = folded[index]
    const low = folded[index + 1]
    return high - (high - low) * fraction
  }, [view, scaleFoldActive, foldedPitches])

  const laneTop = useCallback(() => {
    const rect = canvasRef.current?.getBoundingClientRect()
    return Math.max(RULER_HEIGHT + 20, (rect?.height || 360) - VELOCITY_HEIGHT)
  }, [])

  const noteRect = useCallback((note: Note) => {
    const x = xForTick(note.start_ticks)
    const w = Math.max(5, (note.duration_ticks / ppq) * props.timeline.pxPerBeat)
    const y = pitchVisibleWhenFolded(note.pitch) ? yForPitch(note.pitch) : Number.NaN
    return { x, y, w, h: view.rowHeight }
  }, [xForTick, yForPitch, ppq, props.timeline.pxPerBeat, view.rowHeight, scaleFoldActive, foldedPitches])

  const hitNote = useCallback((x: number, y: number) => {
    if (!props.track || x < KEY_WIDTH || y < RULER_HEIGHT || y >= laneTop()) return null
    for (let i = editorNotes.length - 1; i >= 0; i--) {
      const note = editorNotes[i]
      const rect = noteRect(note)
      if (x >= rect.x && x <= rect.x + rect.w && y >= rect.y && y <= rect.y + rect.h) return note
    }
    return null
  }, [props.track, editorNotes, noteRect, laneTop])

  const hitSiblingNote = useCallback((x: number, y: number) => {
    if (!props.track || y >= laneTop() || x < KEY_WIDTH || y < RULER_HEIGHT) return null
    for (let i = siblingClipNotes.length - 1; i >= 0; i--) {
      const note = siblingClipNotes[i]
      const rect = noteRect(note)
      if (x >= rect.x && x <= rect.x + rect.w && y >= rect.y && y <= rect.y + rect.h) return note
    }
    return null
  }, [props.track, siblingClipNotes, noteRect, laneTop])

  const hitVelocityNote = useCallback((x: number, y: number) => {
    if (!props.track || y < laneTop()) return null
    for (let i = editorNotes.length - 1; i >= 0; i--) {
      const note = editorNotes[i]
      if (!pitchVisibleWhenFolded(note.pitch)) continue
      const rect = noteRect(note)
      if (x >= rect.x && x <= rect.x + rect.w) return note
    }
    return null
  }, [props.track, editorNotes, noteRect, laneTop])

  const trackId = props.track?.id
  const trackRenderPath = props.track?.render_path
  const trackRenderRevision = props.track?.render_revision
  const trackRenderFingerprint = props.track?.render_fingerprint
  const trackInputFingerprint = useMemo(() => props.track && props.track.type === 'vocal' ? vocalRenderInputHash(props.project, props.track) : '', [props.project, props.track])
  const assembledRenderedF0Fresh = Boolean(props.track?.render_path && trackRenderFingerprint && trackRenderFingerprint === trackInputFingerprint)
  const independentRenderedF0Fresh = useMemo(() => props.track ? hasFreshIndependentVocalRender(props.project, props.track) : false, [props.project, props.track])
  const renderedF0Available = props.track?.type === 'vocal' && (assembledRenderedF0Fresh || independentRenderedF0Fresh)

  useEffect(() => {
    let cancelled = false
    if (!props.track || !renderedF0Available) {
      setRenderedF0(null)
      return
    }
    api.renderedF0(props.project.id, props.track.id)
      .then(curve => { if (!cancelled) setRenderedF0(curve) })
      .catch(() => { if (!cancelled) setRenderedF0(null) })
    return () => { cancelled = true }
  }, [props.project.id, trackId, trackRenderPath, trackRenderRevision, trackRenderFingerprint, trackInputFingerprint, renderedF0Available])

  const freshRenderedF0 = renderedF0 && renderedF0Available ? renderedF0 : null

  const trackLanguage = (props.track?.diffsinger_language || props.track?.language || '').toLowerCase()
  const isDiffSingerTrack = Boolean(
    props.track &&
      (props.track.vocal_engine === 'diffsinger' ||
        (props.track.vocal_engine !== 'soulx' &&
          (Boolean(props.track.diffsinger_voicebank_id) || ['ja', 'jp', 'japanese'].includes(trackLanguage)))),
  )

  useEffect(() => {
    let cancelled = false
    if (!props.track || props.track.type !== 'vocal') {
      setPredictedF0(null)
      return
    }
    const targetsDiffSinger = props.track.vocal_engine !== 'soulx'
    if (!targetsDiffSinger) {
      setPredictedF0(null)
    } else {
      api.predictedF0?.(props.project.id, props.track.id, true)
        .then(curve => { if (!cancelled) setPredictedF0(curve && curve.times?.length ? curve : null) })
        .catch(() => { if (!cancelled) setPredictedF0(null) })
    }
    const onPredictedUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ projectId?: string; trackId?: string; payload?: DiffSingerPredictedF0 }>).detail
      if (detail?.projectId === props.project.id && detail?.trackId === props.track?.id && detail?.payload) {
        setPredictedF0(detail.payload)
      }
    }
    window.addEventListener('bdf-studio:predicted-f0-updated', onPredictedUpdated)
    return () => {
      cancelled = true
      window.removeEventListener('bdf-studio:predicted-f0-updated', onPredictedUpdated)
    }
  }, [
    props.project.id,
    trackId,
    props.track?.type,
    props.track?.vocal_engine,
    props.track?.diffsinger_voicebank_id,
    props.track?.diffsinger_language,
    props.track?.language,
    trackRenderPath,
    trackRenderRevision,
  ])

  function getCssZoom(): number {
    if (typeof document === 'undefined') return 1
    const raw = Number.parseFloat(document.documentElement.style.zoom || '1')
    return Number.isFinite(raw) && raw > 0.1 ? raw : 1
  }

  useEffect(() => {
    const wrap = wrapRef.current
    if (!wrap) return
    const syncSize = () => {
      const cssZoom = getCssZoom()
      const rect = wrap.getBoundingClientRect()
      const width = wrap.clientWidth > 0 ? wrap.clientWidth : rect.width / cssZoom
      const height = wrap.clientHeight > 0 ? wrap.clientHeight : rect.height / cssZoom
      if (width !== wrapSizeRef.current.width || height !== wrapSizeRef.current.height) {
        wrapSizeRef.current = { width, height }
        setWrapResizeVersion(v => v + 1)
      }
    }
    syncSize()
    const observer = new ResizeObserver(syncSize)
    observer.observe(wrap)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    const wrap = wrapRef.current
    if (!canvas || !wrap) return
    const draw = () => {
      const cssZoom = getCssZoom()
      const cached = wrapSizeRef.current
      const fallbackRect = cached.width > 0 && cached.height > 0 ? null : wrap.getBoundingClientRect()
      const cssW = cached.width > 0 ? cached.width : (wrap.clientWidth > 0 ? wrap.clientWidth : (fallbackRect ? fallbackRect.width / cssZoom : 0))
      const cssH = cached.height > 0 ? cached.height : (wrap.clientHeight > 0 ? wrap.clientHeight : (fallbackRect ? fallbackRect.height / cssZoom : 0))
      if (cached.width <= 0 || cached.height <= 0) wrapSizeRef.current = { width: cssW, height: cssH }
      const dpr = window.devicePixelRatio || 1
      const scale = dpr * cssZoom
      const pixelWidth = Math.max(1, Math.floor(cssW * scale))
      const pixelHeight = Math.max(1, Math.floor(cssH * scale))
      if (canvas.width !== pixelWidth) canvas.width = pixelWidth
      if (canvas.height !== pixelHeight) canvas.height = pixelHeight
      if (canvas.style.width !== `${cssW}px`) canvas.style.width = `${cssW}px`
      if (canvas.style.height !== `${cssH}px`) canvas.style.height = `${cssH}px`
      const ctx = canvas.getContext('2d')
      if (!ctx) return
      ctx.save()
      ctx.scale(scale, scale)
      const width = canvas.width / scale
      const height = canvas.height / scale
      const velocityTop = Math.max(RULER_HEIGHT + 20, height - VELOCITY_HEIGHT)

      const gridW = Math.max(0, width - KEY_WIDTH)
      const gridH = Math.max(0, velocityTop - RULER_HEIGHT)
      const foldedRows = foldedScalePitches()
      const rowPitches = foldedRows || ALL_PITCHES
      const comfortBand = props.track?.type === 'vocal' ? pitchComfortBand(props.voiceProfile) : null

      ctx.save()
      ctx.beginPath()
      ctx.rect(KEY_WIDTH, RULER_HEIGHT, gridW, gridH)
      ctx.clip()

      ctx.fillStyle = '#18191e'
      ctx.fillRect(KEY_WIDTH, RULER_HEIGHT, gridW, gridH)
      const cRowYs: number[] = []
      const otherRowYs: number[] = []
      const rowH = Math.ceil(view.rowHeight)
      ctx.fillStyle = '#0e1623'
      for (const pitch of rowPitches) {
        const y = yForPitch(pitch)
        if (y < RULER_HEIGHT - view.rowHeight || y > velocityTop) continue
        if (blackKey(pitch)) {
          ctx.fillRect(KEY_WIDTH, Math.floor(y), gridW, rowH)
        }
        const rowY = Math.floor(y)
        if (pitch % 12 === 0) cRowYs.push(rowY)
        else otherRowYs.push(rowY)
      }
      if (otherRowYs.length) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.035)'
        for (const ry of otherRowYs) ctx.fillRect(KEY_WIDTH, ry, gridW, 1)
      }
      if (cRowYs.length) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.10)'
        for (const ry of cRowYs) ctx.fillRect(KEY_WIDTH, ry, gridW, 1)
      }

      if (scaleBackgroundEnabled && scaleMode === 'scale') {
        const pcs = new Set(scalePitchClasses(scaleRoot, scaleType))
        for (let pitch = MIN_PITCH; pitch <= MAX_PITCH; pitch++) {
          if (!pcs.has(pitch % 12)) continue
          const y = yForPitch(pitch)
          if (y < RULER_HEIGHT - view.rowHeight || y > velocityTop) continue
          ctx.fillStyle = '#5aa7ff17'
          ctx.fillRect(KEY_WIDTH, y, width - KEY_WIDTH, view.rowHeight)
        }
      }

      if (scaleBackgroundEnabled && scaleMode === 'chord') {
        for (const event of expandedChordEvents(props.project)) {
          const x1 = xForTick(event.startTicks)
          const x2 = xForTick(event.startTicks + event.durationTicks)
          if (x2 < KEY_WIDTH || x1 > width) continue
          const pcs = new Set(chordPitchClasses(event.chord))
          for (let pitch = MIN_PITCH; pitch <= MAX_PITCH; pitch++) {
            if (!pcs.has(pitch % 12)) continue
            const y = yForPitch(pitch)
            if (y < RULER_HEIGHT - view.rowHeight || y > velocityTop) continue
            ctx.fillStyle = '#3ddbbd1f'
            ctx.fillRect(Math.max(KEY_WIDTH, x1), y, Math.min(width, x2) - Math.max(KEY_WIDTH, x1), view.rowHeight)
          }
        }
      }

      const step = Math.max(1, Math.round(ppq / gridDivision))
      const liveScroll = scrollTicksRef.current
      const startTick = Math.floor(liveScroll / step) * step
      const endTick = liveScroll + ((width - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq + ppq
      const barXs: number[] = []
      const beatXs: number[] = []
      const subXs: number[] = []
      const rulerBeatXs: number[] = []
      for (let tick = startTick; tick <= endTick; tick += step) {
        const x = Math.floor(xForTick(tick))
        if (x < KEY_WIDTH || x > width) continue
        if (isMeasureStart(props.project, tick)) {
          barXs.push(x)
          rulerBeatXs.push(x)
        } else if (isBeatStart(props.project, tick)) {
          beatXs.push(x)
          rulerBeatXs.push(x)
        } else {
          subXs.push(x)
        }
      }
      const drawSubGrid = !(editorNotes.length > 800 && ((width - KEY_WIDTH) / Math.max(1, props.timeline.pxPerBeat)) * gridDivision > 32)
      if (drawSubGrid && subXs.length) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.025)'
        for (const x of subXs) ctx.fillRect(x, RULER_HEIGHT, 1, gridH)
      }
      if (beatXs.length) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.05)'
        for (const x of beatXs) ctx.fillRect(x, RULER_HEIGHT, 1, gridH)
      }
      if (barXs.length) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.12)'
        for (const x of barXs) ctx.fillRect(x, RULER_HEIGHT, 1, gridH)
      }

      if (props.track?.type === 'vocal' && (props.track.vocal_clips || []).length > 1) {
        for (const clip of props.track.vocal_clips) {
          const cx1 = xForTick(clip.start_ticks)
          const cx2 = xForTick(clip.start_ticks + clip.duration_ticks)
          if (cx2 < KEY_WIDTH || cx1 > width) continue
          const isCurrentClip = clip.id === props.clipId
          ctx.strokeStyle = isCurrentClip ? 'rgba(0, 200, 255, 0.24)' : 'rgba(255, 255, 255, 0.07)'
          ctx.setLineDash([4, 4])
          ctx.beginPath()
          if (cx1 >= KEY_WIDTH && cx1 <= width) { ctx.moveTo(cx1, RULER_HEIGHT); ctx.lineTo(cx1, velocityTop) }
          if (cx2 >= KEY_WIDTH && cx2 <= width) { ctx.moveTo(cx2, RULER_HEIGHT); ctx.lineTo(cx2, velocityTop) }
          ctx.stroke()
          ctx.setLineDash([])
          const spanPx = Math.min(width, cx2) - Math.max(KEY_WIDTH, cx1)
          if (spanPx >= 48 && clip.name) {
            ctx.fillStyle = isCurrentClip ? '#82dfffcc' : '#7c8aa699'
            ctx.font = '500 9px Inter, system-ui, sans-serif'
            ctx.fillText(clip.name, Math.max(KEY_WIDTH, cx1) + 6, RULER_HEIGHT + 11)
          }
        }
      }

      if (props.loopRange && props.loopRange.end > props.loopRange.start) {
        const sx = xForTick(props.loopRange.start)
        const ex = xForTick(props.loopRange.end)
        if (ex >= KEY_WIDTH && sx < width) {
          ctx.fillStyle = props.loopEnabled ? '#55c7ff18' : '#55c7ff0a'
          ctx.fillRect(sx, RULER_HEIGHT, ex - sx, velocityTop - RULER_HEIGHT)
          ctx.strokeStyle = props.loopEnabled ? '#61d5ffcc' : '#61d5ff66'
          ctx.lineWidth = 1.4
          ctx.beginPath()
          ctx.moveTo(sx, RULER_HEIGHT); ctx.lineTo(sx, velocityTop)
          ctx.moveTo(ex, RULER_HEIGHT); ctx.lineTo(ex, velocityTop)
          ctx.stroke()
          ctx.lineWidth = 1
        }
      }

      const visibleHoriz: { note: Note; x: number; w: number; selected: boolean }[] = []
      if (props.track) {
        const trackNoteColor = props.track.color || '#0099d6'
        const lyricColor = noteTextColor(trackNoteColor)
        const scrollTicks = scrollTicksRef.current
        const xScale = props.timeline.pxPerBeat / ppq
        if (siblingClipNotes.length) {
          ctx.save()
          ctx.globalAlpha = 0.56
          for (const note of siblingClipNotes) {
            if (!pitchVisibleWhenFolded(note.pitch)) continue
            const x = xForTick(note.start_ticks)
            const w = Math.max(5, (note.duration_ticks / ppq) * props.timeline.pxPerBeat)
            const y = yForPitch(note.pitch)
            if (x + w < KEY_WIDTH || x > width || y > velocityTop || y + view.rowHeight < RULER_HEIGHT) continue
            const noteW = Math.max(4, w - 1)
            const noteH = Math.max(4, view.rowHeight - 2)
            ctx.fillStyle = trackNoteColor
            ctx.beginPath()
            ctx.roundRect(x + 0.5, y + 1, noteW, noteH, 3)
            ctx.fill()
            ctx.strokeStyle = 'rgba(232, 243, 255, 0.28)'
            ctx.stroke()
            if (note.lyric && w > 20) {
              ctx.save()
              ctx.beginPath()
              ctx.rect(x + 1, y + 1, Math.max(1, w - 2), Math.max(1, view.rowHeight - 2))
              ctx.clip()
              ctx.fillStyle = lyricColor
              ctx.font = `600 ${Math.min(12, Math.max(9, view.rowHeight - 3))}px Inter, system-ui, sans-serif`
              ctx.fillText(note.lyric, x + 5, y + view.rowHeight * 0.68)
              ctx.restore()
            }
          }
          ctx.restore()
        }

        const visibleGridNotes: { note: Note; x: number; w: number; y: number; selected: boolean }[] = []
        for (const note of editorNotes) {
          if (!pitchVisibleWhenFolded(note.pitch)) continue
          const x = KEY_WIDTH + (note.start_ticks - scrollTicks) * xScale
          const w = Math.max(5, note.duration_ticks * xScale)
          if (x + w < KEY_WIDTH || x > width) continue
          const selected = selectedSet.has(note.id)
          visibleHoriz.push({ note, x, w, selected })
          const y = yForPitch(note.pitch)
          if (y <= velocityTop && y + view.rowHeight >= RULER_HEIGHT) {
            visibleGridNotes.push({ note, x, w, y, selected })
          }
        }
        const visibleNoteCount = visibleGridNotes.length
        const drawDenseLabels = visibleNoteCount <= 220
        const denseView = visibleNoteCount > 220
        const selectedNoteColor = shadeColor(trackNoteColor, 0.22)
        const denseNoteH = Math.max(4, Math.floor(view.rowHeight - 2))
        if (denseView) {
          const rows = new Map<number, [number, number][]>()
          for (const { x, w, y, selected } of visibleGridNotes) {
            if (selected) continue
            const rawStart = Math.floor(x)
            const x1 = Math.max(KEY_WIDTH, rawStart)
            const x2 = Math.min(width, rawStart + Math.max(4, Math.round(w - 1)))
            if (x2 <= x1) continue
            const ry = Math.floor(y + 1)
            let spans = rows.get(ry)
            if (!spans) {
              spans = []
              rows.set(ry, spans)
            }
            spans.push([x1, x2])
          }
          ctx.fillStyle = trackNoteColor
          for (const [ry, spans] of rows) {
            if (spans.length > 1) spans.sort((a, b) => a[0] - b[0])
            let curStart = spans[0][0]
            let curEnd = spans[0][1]
            for (let i = 1; i < spans.length; i++) {
              const [s, e] = spans[i]
              if (s <= curEnd) {
                if (e > curEnd) curEnd = e
              } else {
                ctx.fillRect(curStart, ry, curEnd - curStart, denseNoteH)
                curStart = s
                curEnd = e
              }
            }
            ctx.fillRect(curStart, ry, curEnd - curStart, denseNoteH)
          }
        }
        const pitchToolActive = tool === 'pitch' || tool === 'pitchBrush' || tool === 'fixedBrush' || tool === 'pitchEraser'
        for (const { note, x, w, y, selected } of visibleGridNotes) {
          const noteW = Math.max(4, w - 1)
          const noteH = Math.max(4, view.rowHeight - 2)
          if (
            denseView
            && !selected
            && !note.vibrato
            && !note.pitch_curve?.length
            && !pitchToolActive
            && tool !== 'modulation'
            && Math.abs((note.pitch_modulation ?? 1) - 1) <= 0.001
            && !showPhonemeStrip
          ) {
            continue
          }
          if (!denseView || selected) {
            ctx.fillStyle = selected ? selectedNoteColor : trackNoteColor
            ctx.beginPath()
            ctx.roundRect(x + 0.5, y + 1, noteW, noteH, 3)
            ctx.fill()
            ctx.strokeStyle = selected ? '#ffffff' : 'rgba(16, 18, 22, 0.35)'
            ctx.lineWidth = selected ? 1.5 : 1
            ctx.stroke()
            ctx.lineWidth = 1
          }
          if (selected) {
            ctx.fillStyle = '#ffffff'
            ctx.fillRect(x + w - 3, y + 2, 2, view.rowHeight - 4)
          }
          if ((tool === 'modulation' || Math.abs((note.pitch_modulation ?? 1) - 1) > 0.001) && w > 30 && view.rowHeight >= 11) {
            ctx.fillStyle = Math.abs((note.pitch_modulation ?? 1) - 1) > 0.001 ? '#9fe8ff' : '#7f8aa0'
            ctx.font = '9px Inter, sans-serif'
            ctx.fillText(`M×${(note.pitch_modulation ?? 1).toFixed(2)}`, x + w - 34, y + 10)
          }
          if (note.vibrato && w > 34) {
            const startX = x + Math.max(0, Math.min(0.95, note.vibrato.start_ratio)) * w
            const seconds = tickDurationSeconds(props.project, note.start_ticks, note.duration_ticks)
            const modulation = Math.max(0, Math.min(2, note.pitch_modulation ?? 1))
            const amplitude = Math.max(0, Math.min(view.rowHeight * 0.24, modulation * note.vibrato.depth_cents / 100 * view.rowHeight * 0.28))
            const vibratoSelected = selectedVibratoNoteIds.includes(note.id)
            ctx.beginPath()
            for (let sx = startX; sx <= x + w - 3; sx += 3) {
              const elapsed = ((sx - x) / Math.max(1, w)) * seconds
              const phase = 2 * Math.PI * note.vibrato.frequency_hz * elapsed + note.vibrato.phase
              const envelope = vibratoEnvelopeAt(note, elapsed * 1000, seconds * 1000)
              const sy = y + view.rowHeight * 0.67 + Math.sin(phase) * amplitude * envelope
              if (sx === startX) ctx.moveTo(sx, sy); else ctx.lineTo(sx, sy)
            }
            if (vibratoSelected) {
              ctx.strokeStyle = '#38d99a99'
              ctx.lineWidth = 4
              ctx.stroke()
            }
            ctx.strokeStyle = vibratoSelected ? '#ffffff' : selected ? '#fff7a8' : '#ffd76dcc'
            ctx.lineWidth = vibratoSelected ? 1.6 : 1
            ctx.stroke()
            if (vibratoSelected && tool === 'vibrato') {
              ctx.strokeStyle = '#38d99a'
              ctx.lineWidth = 1
              ctx.setLineDash([4, 3])
              ctx.strokeRect(startX - 4, y + 2, Math.max(8, x + w - 3 - startX + 8), view.rowHeight - 4)
              ctx.setLineDash([])
            }
            if (tool === 'vibrato') {
              const endX = x + w - 3
              const topY = y + 3
              const bottomY = y + view.rowHeight - 3
              ctx.strokeStyle = '#ffe29a88'
              ctx.setLineDash([3, 3])
              ctx.beginPath()
              ctx.moveTo(startX, bottomY)
              ctx.lineTo(endX, bottomY)
              ctx.stroke()
              ctx.setLineDash([])
              ctx.fillStyle = '#ffe66d'
              ctx.fillRect(startX - 3.5, topY - 3.5, 7, 7)
              ctx.fillStyle = '#79e7ff'
              ctx.beginPath()
              ctx.arc(startX, bottomY, 3.7, 0, Math.PI * 2)
              ctx.fill()
              ctx.fillStyle = '#ffae5f'
              ctx.fillRect(endX - 3.5, bottomY - 3.5, 7, 7)
              const spanX = Math.max(1, endX - startX)
              const middleY = y + view.rowHeight * 0.67
              const attackX = startX + Math.max(0, Math.min(1, note.vibrato.attack_ratio || 0)) * spanX
              const releaseX = endX - Math.max(0, Math.min(1, note.vibrato.release_ratio || 0)) * spanX
              ctx.fillStyle = '#b69cff'
              ctx.beginPath()
              ctx.arc(attackX, middleY, 3.5, 0, Math.PI * 2)
              ctx.fill()
              ctx.fillStyle = '#7ddea8'
              ctx.beginPath()
              ctx.arc(releaseX, middleY, 3.5, 0, Math.PI * 2)
              ctx.fill()
            }
          }
          if ((tool === 'pitch' || tool === 'pitchBrush' || tool === 'fixedBrush' || tool === 'pitchEraser') && freshRenderedF0) {
            ctx.strokeStyle = '#101927e8'
            ctx.lineWidth = 2.4
            ctx.beginPath()
            let renderedSegmentOpen = false
            const frameSeconds = Math.max(0.001, (freshRenderedF0.frame_ms || 10) / 1000)
            const firstFrame = Math.max(0, Math.floor(ticksToSeconds(props.project, note.start_ticks) / frameSeconds) - 1)
            const lastFrame = Math.min(freshRenderedF0.times.length - 1, Math.ceil(ticksToSeconds(props.project, note.start_ticks + note.duration_ticks) / frameSeconds) + 1)
            for (let index = firstFrame; index <= lastFrame; index++) {
              const hz = freshRenderedF0.f0_hz[index]
              const seconds = freshRenderedF0.times[index]
              const ticks = secondsToTicks(props.project, seconds)
              const inNote = hz != null && hz > 0 && ticks >= note.start_ticks && ticks <= note.start_ticks + note.duration_ticks
              if (!inNote) {
                renderedSegmentOpen = false
                continue
              }
              const sx = xForTick(ticks)
              if (sx < Math.max(KEY_WIDTH, x) - 2 || sx > Math.min(width, x + w) + 2) {
                renderedSegmentOpen = false
                continue
              }
              const midi = 69 + 12 * Math.log2(hz / 440)
              const sy = yForPitch(midi) + view.rowHeight / 2
              if (!renderedSegmentOpen) {
                ctx.moveTo(sx, sy)
                renderedSegmentOpen = true
              } else {
                ctx.lineTo(sx, sy)
              }
            }
            ctx.stroke()
          }

          if (note.pitch_curve.length) {
            const durationMs = Math.max(1, noteDurationMs(note))
            const ordered = [...note.pitch_curve].sort((a, b) => a.offset_ms - b.offset_ms)
            const linePoints = [
              { offset_ms: 0, cents: ordered[0].cents },
              ...ordered,
              { offset_ms: durationMs, cents: ordered[ordered.length - 1].cents },
            ]
            ctx.strokeStyle = selected ? '#c4ffe6ff' : '#7ae8c5e0'
            ctx.lineWidth = selected ? 1.8 : 1.35
            ctx.beginPath()
            linePoints.forEach((point, index) => {
              const pos = pitchPointPosition(note, point)
              if (index === 0) ctx.moveTo(pos.x, pos.y); else ctx.lineTo(pos.x, pos.y)
            })
            ctx.stroke()
            for (const point of ordered) {
              const pos = pitchPointPosition(note, point)
              const anchorSelected = selectedPitchAnchors.includes(pitchAnchorKey(note.id, point))
              ctx.fillStyle = anchorSelected ? '#ffffff' : selected ? '#effff8' : '#7ae8c5'
              ctx.beginPath()
              ctx.arc(pos.x, pos.y, anchorSelected ? 4 : selected ? 3.2 : 2.6, 0, Math.PI * 2)
              ctx.fill()
              if (anchorSelected) {
                ctx.strokeStyle = '#38d99a'
                ctx.lineWidth = 1.5
                ctx.stroke()
              }
            }
          }

          if ((tool === 'pitch' || tool === 'pitchBrush' || tool === 'fixedBrush' || tool === 'pitchEraser') && (editorTrack as Track).automation?.pitch_cents?.length) {
            const startX = Math.max(x, KEY_WIDTH)
            const endX = Math.min(x + w, width)
            if (endX > startX) {
              ctx.strokeStyle = selected ? '#ffffffff' : '#f2f6ffd9'
              ctx.lineWidth = selected ? 1.9 : 1.4
              const sampleStep = Math.max(2, Math.floor(w / 80))
              let previousUserPoint: { x: number; y: number; voiced: boolean } | null = null
              for (let sx = startX; sx <= endX; sx += sampleStep) {
                const tick = tickForX(sx)
                const cents = pitchAutomationCentsAt((editorTrack as Track).automation.pitch_cents, tick, note.pitch)
                const voiced = pitchAutomationVoicedAt((editorTrack as Track).automation.pitch_cents, tick)
                const py = yForPitch(note.pitch + cents / 100) + view.rowHeight / 2
                if (previousUserPoint) {
                  const segmentVoiced = previousUserPoint.voiced && voiced
                  ctx.setLineDash(segmentVoiced ? [] : [5, 4])
                  ctx.beginPath()
                  ctx.moveTo(previousUserPoint.x, previousUserPoint.y)
                  ctx.lineTo(sx, py)
                  ctx.stroke()
                }
                previousUserPoint = { x: sx, y: py, voiced }
              }
              ctx.setLineDash([])
            }
          }

          // Render lyric and phoneme labels strictly on top layer so pitch lines never cut through characters (Curated #12)
          if (drawDenseLabels && w >= 18) {
            if (note.lyric) {
              ctx.save()
              ctx.beginPath()
              ctx.rect(x + 2, y + 1, Math.max(0, noteW - 4), noteH)
              ctx.clip()
              const isSustain = note.lyric.trim() === '-'
              const fontSize = isSustain ? Math.min(14, Math.max(11, view.rowHeight - 1)) : Math.min(12, Math.max(9.5, view.rowHeight - 3))
              ctx.font = `${isSustain ? 700 : 600} ${fontSize}px Inter, system-ui, sans-serif`
              const maxLabelW = Math.max(10, noteW - 10)
              const labelX = x + 6
              const labelY = y + 1 + noteH / 2
              if (note.pitch_curve.length || ((tool === 'pitch' || tool === 'pitchBrush' || tool === 'fixedBrush' || tool === 'pitchEraser') && (editorTrack as Track).automation?.pitch_cents?.length)) {
                const measuredW = Math.min(maxLabelW, ctx.measureText(note.lyric).width)
                ctx.fillStyle = selected ? selectedNoteColor : trackNoteColor
                ctx.beginPath()
                ctx.roundRect(labelX - 2, y + 2, measuredW + 4, Math.max(4, noteH - 2), 2)
                ctx.fill()
              }
              ctx.fillStyle = lyricColor
              ctx.textAlign = 'left'
              ctx.textBaseline = 'middle'
              ctx.fillText(note.lyric, labelX, labelY + 0.5, maxLabelW)
              ctx.restore()
            }
            if (note.phonemes?.length && !showPhonemeStrip && w >= 40 && y > RULER_HEIGHT + 10) {
              ctx.fillStyle = '#c2d4ea'
              ctx.font = '500 9.5px ui-monospace, Consolas, monospace'
              ctx.fillText(note.phonemes.map(p => `[${p.symbol}]`).join(''), x + 3, y - 3, Math.max(16, noteW - 4))
            }
            const noteLang = note.language || props.track?.language || ''
            const trimmedNoteLyric = note.lyric.trim()
            const hasLyricLangIssue = Boolean(
              props.track
              && trimmedNoteLyric
              && trimmedNoteLyric !== '-'
              && trimmedNoteLyric !== '_'
              && (lyricLanguageMismatch(note.lyric, noteLang) || Boolean(lyricLanguageProblem(note.lyric, noteLang)))
            )
            if (hasLyricLangIssue && w >= 22) {
              ctx.fillStyle = '#ff596d'
              ctx.font = `bold ${Math.min(12, Math.max(9, view.rowHeight - 3))}px Inter, sans-serif`
              ctx.fillText('!', x + 4, Math.max(10, y - 3))
            }
          }

          const strip = phonemeStripForNote(note)
          if (strip) {
            ctx.save()
            ctx.beginPath()
            const minPhX = Math.min(
              strip.x,
              ...note.phonemes.map(ph => strip.x + ph.start_ms * strip.pxPerMs),
            )
            const maxPhX = Math.max(
              strip.x + strip.w,
              ...note.phonemes.map(ph => strip.x + (ph.start_ms + ph.duration_ms) * strip.pxPerMs),
            )
            const clipLeft = Math.max(KEY_WIDTH, minPhX - 1)
            const clipRight = Math.min(width, maxPhX + 1)
            ctx.rect(clipLeft, strip.y, Math.max(0, clipRight - clipLeft), strip.h)
            ctx.clip()
            for (const ph of note.phonemes) {
              const px = strip.x + ph.start_ms * strip.pxPerMs
              const pw = Math.max(2, ph.duration_ms * strip.pxPerMs)
              ctx.fillStyle = ph.is_vowel
                ? (ph.locked ? '#38c499dd' : '#2f9e7acc')
                : (ph.locked ? '#68a8f0dd' : '#4d8bd8cc')
              ctx.fillRect(px, strip.y, pw, strip.h)
              ctx.strokeStyle = ph.locked ? '#ffd76d99' : 'rgba(15, 22, 34, 0.5)'
              ctx.lineWidth = 1
              ctx.strokeRect(px + 0.5, strip.y + 0.5, Math.max(1, pw - 1), strip.h - 1)
              if (pw >= 18) {
                ctx.save()
                ctx.beginPath()
                ctx.rect(px + 2, strip.y, pw - 4, strip.h)
                ctx.clip()
                ctx.fillStyle = '#f2f7ff'
                ctx.font = '600 9px Inter, system-ui, sans-serif'
                ctx.textAlign = 'center'
                ctx.textBaseline = 'middle'
                ctx.fillText(ph.symbol, px + pw / 2, strip.y + strip.h / 2, pw - 4)
                ctx.restore()
              }
            }
            for (let index = 0; index < note.phonemes.length - 1; index++) {
              const boundaryMs = note.phonemes[index].start_ms + note.phonemes[index].duration_ms
              const ex = Math.round(strip.x + boundaryMs * strip.pxPerMs)
              ctx.fillStyle = 'rgba(234, 242, 255, 0.72)'
              ctx.fillRect(ex, strip.y + 1, 1, strip.h - 2)
            }
            ctx.restore()
          }
        }
      }

      if (melismaDraft) {
        const x = xForTick(melismaDraft.start)
        const w = Math.max(5, (melismaDraft.duration / ppq) * props.timeline.pxPerBeat)
        const y = yForPitch(melismaDraft.pitch)
        ctx.fillStyle = '#42dfff66'
        ctx.strokeStyle = '#c7f7ff'
        ctx.lineWidth = 1.4
        ctx.setLineDash([5, 3])
        ctx.beginPath()
        ctx.roundRect(x + 0.5, y + 1, w - 1, Math.max(4, view.rowHeight - 2), 3)
        ctx.fill()
        ctx.stroke()
        ctx.setLineDash([])
        ctx.fillStyle = '#eaffff'
        ctx.font = `${Math.min(12, Math.max(9, view.rowHeight - 3))}px Inter, sans-serif`
        ctx.fillText('-', x + 5, y + view.rowHeight * 0.68)
      }

      if ((tool === 'pitch' || tool === 'pitchBrush' || tool === 'pitchEraser') && (editorTrack as Track).automation?.pitch_cents?.some(point => point.absolute_pitch != null)) {
        ctx.strokeStyle = '#f2f6ff99'
        ctx.lineWidth = 1.2
        let previousAbsolute: { x: number; y: number; voiced: boolean } | null = null
        for (let sx = KEY_WIDTH; sx <= width; sx += 4) {
          const tick = tickForX(sx)
          const hasWrittenNote = editorNotes.some(item => tick >= item.start_ticks && tick < item.start_ticks + item.duration_ticks)
          const absolute = hasWrittenNote ? null : absolutePitchAutomationAt((editorTrack as Track).automation.pitch_cents, tick)
          if (absolute == null) {
            previousAbsolute = null
            continue
          }
          const voiced = pitchAutomationVoicedAt((editorTrack as Track).automation.pitch_cents, tick)
          const py = yForPitch(absolute) + view.rowHeight / 2
          if (previousAbsolute) {
            const segmentVoiced = previousAbsolute.voiced && voiced
            ctx.setLineDash(segmentVoiced ? [] : [5, 4])
            ctx.beginPath()
            ctx.moveTo(previousAbsolute.x, previousAbsolute.y)
            ctx.lineTo(sx, py)
            ctx.stroke()
          }
          previousAbsolute = { x: sx, y: py, voiced }
        }
        ctx.setLineDash([])
      }

      if ((tool === 'pitch' || tool === 'pitchBrush' || tool === 'fixedBrush' || tool === 'pitchEraser') && predictedF0 && predictedF0.times.length) {
        ctx.strokeStyle = '#ffb84dcc'
        ctx.lineWidth = 1.8
        ctx.setLineDash([4, 3])
        ctx.beginPath()
        let predOpen = false
        const maxGapSeconds = Math.max(0.05, ((predictedF0.frame_ms || 12) / 1000) * 2.5)
        for (let index = 0; index < predictedF0.times.length; index++) {
          const hz = predictedF0.f0_hz[index]
          const seconds = predictedF0.times[index]
          if (hz == null || hz <= 0 || (index > 0 && seconds - predictedF0.times[index - 1] > maxGapSeconds)) {
            predOpen = false
            continue
          }
          const ticks = secondsToTicks(props.project, seconds)
          const sx = xForTick(ticks)
          if (sx < KEY_WIDTH - 2 || sx > width + 2) {
            predOpen = false
            continue
          }
          const midi = 69 + 12 * Math.log2(hz / 440)
          if (!pitchVisibleWhenFolded(Math.round(midi))) {
            predOpen = false
            continue
          }
          const sy = yForPitch(midi) + view.rowHeight / 2
          if (!predOpen) {
            ctx.moveTo(sx, sy)
            predOpen = true
          } else {
            ctx.lineTo(sx, sy)
          }
        }
        ctx.stroke()
        ctx.setLineDash([])
      }

      const activeMarquee = marquee || anchorMarquee || vibratoMarquee
      if (activeMarquee) {
        const x = Math.min(activeMarquee.x1, activeMarquee.x2)
        const y = Math.min(activeMarquee.y1, activeMarquee.y2)
        const w = Math.abs(activeMarquee.x2 - activeMarquee.x1)
        const h = Math.abs(activeMarquee.y2 - activeMarquee.y1)
        ctx.fillStyle = '#6f8dff22'
        ctx.fillRect(x, y, w, h)
        ctx.strokeStyle = '#91a8ff'
        ctx.setLineDash([4, 3])
        ctx.strokeRect(x, y, w, h)
        ctx.setLineDash([])
      }

      ctx.restore()

      ctx.fillStyle = '#15161a'
      ctx.fillRect(KEY_WIDTH, 0, gridW, RULER_HEIGHT)
      ctx.fillStyle = 'rgba(255, 255, 255, 0.08)'
      ctx.fillRect(KEY_WIDTH, RULER_HEIGHT - 1, gridW, 1)

      ctx.save()
      ctx.beginPath()
      ctx.rect(KEY_WIDTH, 0, gridW, RULER_HEIGHT)
      ctx.clip()
      if (rulerBeatXs.length) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.14)'
        for (const x of rulerBeatXs) ctx.fillRect(x, RULER_HEIGHT - 3, 1, 3)
      }
      for (let bar = barForTick(props.project, scrollTicksRef.current); ticksForBar(props.project, bar) <= endTick; bar++) {
        const x = xForTick(ticksForBar(props.project, bar))
        ctx.fillStyle = '#8f95a4'
        ctx.font = '500 10.5px Inter, system-ui, sans-serif'
        ctx.fillText(String(bar + 1), x + 5, 19)
      }
      if (props.loopRange && props.loopRange.end > props.loopRange.start) {
        const sx = xForTick(props.loopRange.start)
        const ex = xForTick(props.loopRange.end)
        if (ex >= KEY_WIDTH && sx < width) {
          ctx.fillStyle = props.loopEnabled ? '#55c7ff18' : '#55c7ff0a'
          ctx.fillRect(sx, 0, ex - sx, RULER_HEIGHT)
          ctx.strokeStyle = props.loopEnabled ? '#61d5ffcc' : '#61d5ff66'
          ctx.lineWidth = 1.4
          ctx.beginPath()
          ctx.moveTo(sx, 0); ctx.lineTo(sx, RULER_HEIGHT)
          ctx.moveTo(ex, 0); ctx.lineTo(ex, RULER_HEIGHT)
          ctx.stroke()
          ctx.lineWidth = 1
          ctx.fillStyle = props.loopEnabled ? '#a8eaff' : '#6ba9bd'
          ctx.font = '9px Inter, sans-serif'
          const loopLabelX = Math.abs(sx - KEY_WIDTH) < 18 ? KEY_WIDTH + 18 : Math.max(KEY_WIDTH + 18, sx + 4)
          if (props.loopEnabled) ctx.fillText(t('loop'), loopLabelX, 11)
        }
      }
      ctx.restore()

      ctx.save()
      ctx.beginPath()
      ctx.rect(KEY_WIDTH, velocityTop, gridW, Math.max(0, height - velocityTop))
      ctx.clip()
      ctx.fillStyle = '#0b111b'
      ctx.fillRect(KEY_WIDTH, velocityTop, gridW, height - velocityTop)
      if (props.loopRange && props.loopRange.end > props.loopRange.start) {
        const sx = xForTick(props.loopRange.start)
        const ex = xForTick(props.loopRange.end)
        if (ex >= KEY_WIDTH && sx < width) {
          ctx.fillStyle = props.loopEnabled ? '#55c7ff18' : '#55c7ff0a'
          ctx.fillRect(sx, velocityTop, ex - sx, height - velocityTop)
          ctx.strokeStyle = props.loopEnabled ? '#61d5ffcc' : '#61d5ff66'
          ctx.lineWidth = 1.4
          ctx.beginPath()
          ctx.moveTo(sx, velocityTop); ctx.lineTo(sx, height)
          ctx.moveTo(ex, velocityTop); ctx.lineTo(ex, height)
          ctx.stroke()
          ctx.lineWidth = 1
        }
      }
      if (props.track) {
        const trackNoteColor = props.track.color || '#0099d6'
        const velBarColor = colorAlpha(trackNoteColor, 0.50)
        const laneBottom = height - 5
        const maxBar = VELOCITY_HEIGHT - 15
        // Reference gridlines for velocity lane (Curated #13)
        ctx.strokeStyle = 'rgba(232, 243, 255, 0.06)'
        ctx.lineWidth = 1
        for (const frac of [0.25, 0.5, 0.75, 1]) {
          const gy = Math.floor(laneBottom - frac * maxBar) + 0.5
          ctx.beginPath(); ctx.moveTo(KEY_WIDTH, gy); ctx.lineTo(width, gy); ctx.stroke()
        }
        if (siblingClipNotes.length) {
          ctx.save()
          ctx.globalAlpha = 0.28
          ctx.fillStyle = velBarColor
          for (const note of siblingClipNotes) {
            if (!pitchVisibleWhenFolded(note.pitch)) continue
            const x = xForTick(note.start_ticks)
            const w = Math.max(5, (note.duration_ticks / ppq) * props.timeline.pxPerBeat)
            if (x + w < KEY_WIDTH || x > width) continue
            const barHeight = Math.max(2, (note.velocity / 127) * maxBar)
            ctx.fillRect(x + 2, laneBottom - barHeight, Math.max(2, w - 4), barHeight)
          }
          ctx.restore()
        }
        ctx.fillStyle = velBarColor
        if (visibleHoriz.length > 220) {
          const buckets = new Map<number, number>()
          for (const { note, x, selected } of visibleHoriz) {
            if (selected) continue
            const col = Math.floor((x + 2) / 8) * 8
            if (col < KEY_WIDTH || col >= width) continue
            const barHeight = Math.ceil(Math.max(2, (note.velocity / 127) * maxBar))
            const prev = buckets.get(col) || 0
            if (barHeight > prev) buckets.set(col, barHeight)
          }
          for (const [col, barHeight] of buckets) {
            ctx.fillRect(col, Math.floor(laneBottom - barHeight), 5, barHeight)
          }
        } else if (visibleHoriz.length) {
          for (const { note, x, w, selected } of visibleHoriz) {
            if (selected) continue
            const barHeight = Math.ceil(Math.max(2, (note.velocity / 127) * maxBar))
            ctx.fillRect(Math.floor(x + 2), Math.floor(laneBottom - barHeight), Math.max(2, Math.round(w - 4)), barHeight)
          }
        }
        for (const { note, x, w, selected } of visibleHoriz) {
          if (!selected) continue
          const barHeight = Math.max(2, (note.velocity / 127) * maxBar)
          const bx = x + 2
          const bw = Math.max(2, w - 4)
          ctx.fillStyle = '#ffffff'
          ctx.fillRect(bx, laneBottom - barHeight, bw, barHeight)
          if (w > 20) {
            ctx.fillStyle = '#ffe0a0'
            ctx.font = '8px Inter, sans-serif'
            ctx.fillText(String(note.velocity), bx + 2, laneBottom - barHeight - 2)
          }
        }
      }
      ctx.restore()

      ctx.fillStyle = 'rgba(255, 255, 255, 0.08)'
      ctx.fillRect(KEY_WIDTH, Math.floor(velocityTop), gridW, 1)

      ctx.restore()
    }
    drawRef.current = draw
    if (scrollIdleTimerRef.current !== null) {
      window.clearTimeout(scrollIdleTimerRef.current)
      scrollIdleTimerRef.current = null
    }
    interactiveScrollActiveRef.current = false
    draw()
  }, [props.project, props.track, props.voiceProfile, props.timeline.pxPerBeat, props.timeline.gridDivision, props.timeline.gridMode, props.loopRange, props.loopEnabled, view, selectedNoteIds, selectedPitchAnchors, selectedVibratoNoteIds, marquee, anchorMarquee, vibratoMarquee, melismaDraft, xForTick, yForPitch, ppq, tool, freshRenderedF0, predictedF0, showPhonemeStrip, editorNotes, siblingClipNotes, props.clipId, scaleMode, scaleBackgroundEnabled, scaleRoot, scaleType, scaleFoldEnabled, wrapResizeVersion, locale, t])

  useEffect(() => {
    const canvas = keyboardCanvasRef.current
    if (!canvas) return
    const wrap = wrapRef.current
    const heightCss = wrapSizeRef.current.height || wrap?.clientHeight || 420
    const dpr = window.devicePixelRatio || 1
    const pixelWidth = Math.max(1, Math.floor(KEY_WIDTH * dpr))
    const pixelHeight = Math.max(1, Math.floor(heightCss * dpr))
    if (canvas.width !== pixelWidth) canvas.width = pixelWidth
    if (canvas.height !== pixelHeight) canvas.height = pixelHeight
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.save()
    ctx.scale(dpr, dpr)
    const width = canvas.width / dpr
    const height = canvas.height / dpr
    const velocityTop = Math.max(RULER_HEIGHT + 20, height - VELOCITY_HEIGHT)
    const gridH = Math.max(0, velocityTop - RULER_HEIGHT)
    const foldedRows = foldedScalePitches()
    const rowPitches = foldedRows || ALL_PITCHES
    const comfortBand = props.track?.type === 'vocal' ? pitchComfortBand(props.voiceProfile) : null

    ctx.fillStyle = '#15161a'
    ctx.fillRect(0, 0, width, height)

    ctx.save()
    ctx.beginPath()
    ctx.rect(0, RULER_HEIGHT, KEY_WIDTH, gridH)
    ctx.clip()
    const whiteKeyYs: number[] = []
    for (const pitch of rowPitches) {
      const y = yForPitch(pitch)
      if (y < RULER_HEIGHT - view.rowHeight || y > velocityTop) continue
      const rowY = Math.floor(y) + 0.5
      ctx.fillStyle = '#15161a'
      ctx.fillRect(0, y, 42, view.rowHeight)
      if (comfortBand && pitch >= Math.floor(comfortBand.lowMidi) && pitch <= Math.ceil(comfortBand.highMidi)) {
        ctx.fillStyle = 'rgba(56, 211, 153, 0.72)'
        ctx.fillRect(0, y, 3, view.rowHeight)
        if (Math.abs(pitch - comfortBand.medianMidi) <= 0.5) {
          ctx.fillStyle = '#8ef5cb'
          ctx.fillRect(0, y + view.rowHeight * 0.32, 4, Math.max(2, view.rowHeight * 0.36))
        }
      }
      ctx.fillStyle = pitch % 12 === 0 ? '#9ba1ae' : '#565b68'
      ctx.font = pitch % 12 === 0 ? '600 10px Inter, system-ui, sans-serif' : '500 9px Inter, system-ui, sans-serif'
      ctx.fillText(midiNoteName(pitch, scaleRoot, scaleType), 8, y + view.rowHeight * 0.72)
      if (blackKey(pitch)) {
        ctx.fillStyle = '#eceff4'
        ctx.fillRect(61, y, 12, view.rowHeight)
        ctx.fillStyle = '#15161a'
        ctx.fillRect(42, y, 20, view.rowHeight)
      } else {
        ctx.fillStyle = '#eceff4'
        ctx.fillRect(32, y, 31, view.rowHeight)
        whiteKeyYs.push(rowY)
      }
    }
    if (whiteKeyYs.length) {
      ctx.strokeStyle = '#181a20'
      ctx.beginPath()
      for (const ry of whiteKeyYs) { ctx.moveTo(32, ry); ctx.lineTo(63, ry) }
      ctx.stroke()
    }
    ctx.restore()

    ctx.fillStyle = '#7c8392'
    ctx.font = '600 9px Inter, system-ui, sans-serif'
    ctx.fillText(t('VEL'), 22, velocityTop + 15)

    ctx.fillStyle = 'rgba(255, 255, 255, 0.08)'
    ctx.fillRect(0, RULER_HEIGHT - 1, width, 1)
    ctx.fillRect(0, Math.floor(velocityTop), width, 1)

    ctx.strokeStyle = 'rgba(255, 255, 255, 0.12)'
    ctx.beginPath()
    ctx.moveTo(KEY_WIDTH - 0.5, RULER_HEIGHT)
    ctx.lineTo(KEY_WIDTH - 0.5, height)
    ctx.stroke()

    ctx.restore()
  }, [view.topPitch, view.rowHeight, foldedPitches, scaleFoldActive, props.track?.type, props.voiceProfile, yForPitch, wrapResizeVersion, locale, t])

  useEffect(() => {
    const clearScrollIdleTimer = () => {
      if (scrollIdleTimerRef.current !== null) {
        window.clearTimeout(scrollIdleTimerRef.current)
        scrollIdleTimerRef.current = null
      }
    }
    const scheduleScrollIdleRedraw = (active: boolean) => {
      clearScrollIdleTimer()
      interactiveScrollActiveRef.current = active
      if (!active) return
      scrollIdleTimerRef.current = window.setTimeout(() => {
        scrollIdleTimerRef.current = null
        if (!interactiveScrollActiveRef.current) return
        interactiveScrollActiveRef.current = false
        drawRef.current()
      }, 120)
    }
    const unsubscribe = subscribeTimelineScroll((nextScroll, sourceId) => {
      if (sourceId && sourceId !== 'piano-roll') return
      scrollTicksRef.current = nextScroll
      latestTimelineRef.current = { ...latestTimelineRef.current, scrollTicks: nextScroll }
      if (scaleModeRef.current === 'chord') setFoldScrollTicks(nextScroll)
      scheduleScrollIdleRedraw(sourceId === 'piano-roll')
      drawRef.current()
      const el = playheadOverlayRef.current
      if (el) {
        const px = xForTickRef.current(playheadTicksRef.current)
        el.style.transform = `translateX(${px}px)`
        el.style.display = px >= KEY_WIDTH ? '' : 'none'
      }
    })
    return () => {
      unsubscribe()
      clearScrollIdleTimer()
    }
  }, [])

  function pitchAutomationCentsAt(points: { ticks: number; value: number; absolute_pitch?: number | null }[], ticks: number, referencePitch?: number): number {
    if (!points.length) return 0
    const ordered = [...points].sort((a, b) => a.ticks - b.ticks)
    const legacyValue = () => {
      if (ticks <= ordered[0].ticks) return ordered[0].value
      if (ticks >= ordered[ordered.length - 1].ticks) return ordered[ordered.length - 1].value
      for (let index = 0; index < ordered.length - 1; index++) {
        const left = ordered[index]
        const right = ordered[index + 1]
        if (left.ticks <= ticks && ticks <= right.ticks) {
          const ratio = (ticks - left.ticks) / Math.max(1, right.ticks - left.ticks)
          return left.value + (right.value - left.value) * ratio
        }
      }
      return 0
    }
    if (referencePitch == null || !ordered.some(point => point.absolute_pitch != null)) return legacyValue()
    const absoluteValue = (point: { value: number; absolute_pitch?: number | null }) => point.absolute_pitch != null ? point.absolute_pitch : referencePitch + point.value / 100
    let absolute = referencePitch
    if (ticks <= ordered[0].ticks) absolute = absoluteValue(ordered[0])
    else if (ticks >= ordered[ordered.length - 1].ticks) absolute = absoluteValue(ordered[ordered.length - 1])
    else {
      for (let index = 0; index < ordered.length - 1; index++) {
        const left = ordered[index]
        const right = ordered[index + 1]
        if (left.ticks <= ticks && ticks <= right.ticks) {
          const ratio = (ticks - left.ticks) / Math.max(1, right.ticks - left.ticks)
          absolute = absoluteValue(left) + (absoluteValue(right) - absoluteValue(left)) * ratio
          break
        }
      }
    }
    return (absolute - referencePitch) * 100
  }

  function pitchAutomationVoicedAt(points: { ticks: number; voiced?: boolean | null }[], ticks: number): boolean {
    if (!points.length) return true
    const ordered = [...points].sort((a, b) => a.ticks - b.ticks)
    let voiced = true
    for (const point of ordered) {
      if (point.ticks > ticks) break
      voiced = point.voiced == null ? true : point.voiced
    }
    return voiced
  }

  function absolutePitchAutomationAt(points: { ticks: number; absolute_pitch?: number | null }[], ticks: number): number | null {
    const ordered = [...points].sort((a, b) => a.ticks - b.ticks)
    if (!ordered.length) return null
    if (ticks <= ordered[0].ticks) return ordered[0].absolute_pitch ?? null
    if (ticks >= ordered[ordered.length - 1].ticks) return ordered[ordered.length - 1].absolute_pitch ?? null
    for (let index = 0; index < ordered.length - 1; index++) {
      const left = ordered[index]
      const right = ordered[index + 1]
      if (left.ticks <= ticks && ticks <= right.ticks) {
        if (left.absolute_pitch == null || right.absolute_pitch == null) return null
        const ratio = (ticks - left.ticks) / Math.max(1, right.ticks - left.ticks)
        return left.absolute_pitch + (right.absolute_pitch - left.absolute_pitch) * ratio
      }
    }
    return null
  }

  function isVoicelessConsonantAt(note: Note, ticks: number) {
    if (!note.phonemes.length) return false
    const offsetMs = (ticksToSeconds(props.project, ticks) - ticksToSeconds(props.project, note.start_ticks)) * 1000
    return note.phonemes.some(phoneme => {
      if (phoneme.is_vowel) return false
      if (!VOICELESS_CONSONANTS.has(canonicalConsonant(phoneme.symbol))) return false
      return offsetMs >= phoneme.start_ms && offsetMs < phoneme.start_ms + phoneme.duration_ms
    })
  }

  function writePitchBrushAt(x: number, y: number, altKey = false, shiftKey = false) {
    const stroke = pitchStrokeRef.current
    if (!stroke || !props.track) return
    const rawTick = tickForX(x)
    const rawTicks = Math.max(0, Math.round(rawTick))
    const clipBounds = vocalClipAutomationBounds(props.track, props.clipId, 'pitch_cents')
    const ticks = clipBounds ? Math.max(clipBounds.start, Math.min(clipBounds.end, rawTicks)) : rawTicks
    const occupyingNote = editorNotes.find(item => ticks >= item.start_ticks && ticks < item.start_ticks + item.duration_ticks)
    if (occupyingNote && !pitchVisibleWhenFolded(occupyingNote.pitch)) {
      stroke.spanOpen = false
      return
    }
    const note = occupyingNote
    const drawnPitch = Math.max(0, Math.min(127, continuousPitchForY(y - view.rowHeight / 2)))
    const cents = note ? Math.max(-600, Math.min(600, Math.round((drawnPitch - note.pitch) * 100))) : 0
    stroke.minTick = Math.min(stroke.minTick, ticks)
    stroke.maxTick = Math.max(stroke.maxTick, ticks)
    if (stroke.spanOpen && stroke.spans.length) {
      const currentSpan = stroke.spans[stroke.spans.length - 1]
      currentSpan.minTick = Math.min(currentSpan.minTick, ticks)
      currentSpan.maxTick = Math.max(currentSpan.maxTick, ticks)
    } else {
      stroke.spans.push({ minTick: ticks, maxTick: ticks })
      stroke.spanOpen = true
    }
    const last = stroke.points[stroke.points.length - 1]
    const voiced = altKey ? shiftKey : (note ? !isVoicelessConsonantAt(note, ticks) : true)
    const point = {
      ticks,
      value: cents,
      curve: 'linear',
      voiced,
      absolute_pitch: note ? null : drawnPitch,
      drawn_pitch: drawnPitch,
    }
    if (last && last.ticks === ticks) {
      last.value = point.value
      last.voiced = point.voiced
      last.absolute_pitch = point.absolute_pitch
      last.drawn_pitch = point.drawn_pitch
    }
    else if (!last || Math.abs(ticks - last.ticks) >= 6 || Math.abs(drawnPitch - (last.drawn_pitch ?? drawnPitch)) * 100 >= 3 || last.voiced !== voiced) {
      if (last && last.ticks !== ticks) {
        const lo = Math.min(last.ticks, ticks)
        const hi = Math.max(last.ticks, ticks)
        stroke.points = stroke.points.filter(existing => existing === last || existing.ticks < lo || existing.ticks > hi)
      }
      stroke.points.push(point)
    }
    else return
    mutateTrack(track => {
      const existing = vocalAutomationPointsForLane(track, props.clipId, 'pitch_cents')
      const outside = existing.filter(point => !stroke.spans.some(span => point.ticks >= span.minTick && point.ticks <= span.maxTick))
      const rewritten = new Map(stroke.points.map(point => {
        const { drawn_pitch, ...automationPoint } = point
        return [point.ticks, automationPoint] as const
      }))
      writeVocalAutomationLanePoints(track, props.clipId, 'pitch_cents', [...outside, ...rewritten.values()].sort((a, b) => a.ticks - b.ticks))
    }, true)
    setPitchReadout(note
      ? t('{ticks} ticks, {cents}¢ {voicing} pitch', { ticks, cents: `${cents > 0 ? '+' : ''}${cents}`, voicing: voiced ? t('voiced') : t('voiceless') })
      : t('{ticks} ticks, absolute {pitch} {voicing} pitch', { ticks, pitch: drawnPitch.toFixed(2), voicing: voiced ? t('voiced') : t('voiceless') }))
  }

  function finalizePitchStrokeVoicing() {
    const stroke = pitchStrokeRef.current
    if (!stroke || !props.track || !stroke.points.length || !Number.isFinite(stroke.maxTick)) return
    const rightmost = [...stroke.points].sort((a, b) => b.ticks - a.ticks)[0]
    if (!rightmost || rightmost.voiced !== false) return
    const boundaryTick = stroke.maxTick + 1
    const clipBounds = vocalClipAutomationBounds(props.track, props.clipId, 'pitch_cents')
    if (clipBounds && boundaryTick > clipBounds.end) return
    mutateTrack(track => {
      const existing = vocalAutomationPointsForLane(track, props.clipId, 'pitch_cents')
      if (!existing.some(point => point.ticks === boundaryTick)) {
        writeVocalAutomationLanePoints(
          track,
          props.clipId,
          'pitch_cents',
          [
            ...existing,
            {
              ticks: boundaryTick,
              value: rightmost.value,
              curve: 'linear',
              voiced: true,
              ...(rightmost.absolute_pitch != null ? { absolute_pitch: rightmost.absolute_pitch } : {}),
            },
          ].sort((a, b) => a.ticks - b.ticks),
        )
      }
    }, true)
  }

  function midiToHz(pitch: number) {
    return 440 * Math.pow(2, (pitch - 69) / 12)
  }

  function renderedF0HzAt(curve: RenderedF0Curve | null, seconds: number): number | null {
    if (!curve || !curve.times.length) return null
    if (seconds < curve.times[0] || seconds > curve.times[curve.times.length - 1]) return null
    for (let index = 0; index < curve.times.length - 1; index++) {
      const leftTime = curve.times[index]
      const rightTime = curve.times[index + 1]
      if (leftTime <= seconds && seconds <= rightTime) {
        const left = curve.f0_hz[index]
        const right = curve.f0_hz[index + 1]
        if (left == null || right == null || left <= 0 || right <= 0) return null
        const ratio = (seconds - leftTime) / Math.max(1e-9, rightTime - leftTime)
        return left * Math.pow(2, Math.log2(right / left) * ratio)
      }
    }
    const last = curve.f0_hz[curve.f0_hz.length - 1]
    return last != null && last > 0 ? last : null
  }

  function fixedPitchCentsAt(note: Note, ticks: number) {
    const seconds = ticksToSeconds(props.project, ticks)
    const renderedHz = renderedF0HzAt(fixedSourceF0Ref.current, seconds)
    if (renderedHz && Number.isFinite(renderedHz) && renderedHz > 0) {
      return 1200 * Math.log2(renderedHz / midiToHz(note.pitch))
    }
    return algorithmicPitchCentsAt(note, ticks)
  }

  function algorithmicPitchCentsAt(note: Note, ticks: number) {
    const startMs = ticksToSeconds(props.project, note.start_ticks) * 1000
    const absoluteMs = ticksToSeconds(props.project, ticks) * 1000
    const offsetMs = Math.max(0, absoluteMs - startMs)
    const durationMs = Math.max(1e-9, noteDurationMs(note))
    const ordered = [...note.pitch_curve].sort((a, b) => a.offset_ms - b.offset_ms)
    let cents = 0
    if (ordered.length) {
      if (offsetMs <= ordered[0].offset_ms) cents = ordered[0].cents
      else if (offsetMs >= ordered[ordered.length - 1].offset_ms) cents = ordered[ordered.length - 1].cents
      else {
        for (let index = 0; index < ordered.length - 1; index++) {
          const left = ordered[index], right = ordered[index + 1]
          if (left.offset_ms <= offsetMs && offsetMs <= right.offset_ms) {
            cents = left.cents + (right.cents - left.cents) * ((offsetMs - left.offset_ms) / Math.max(1e-9, right.offset_ms - left.offset_ms))
            break
          }
        }
      }
    }
    if (note.vibrato) {
      const envelope = vibratoEnvelopeAt(note, offsetMs, durationMs)
      cents += Math.max(0, Math.min(2, note.pitch_modulation ?? 1)) * envelope * note.vibrato.depth_cents * Math.sin(2 * Math.PI * note.vibrato.frequency_hz * offsetMs / 1000 + note.vibrato.phase)
    }
    return cents
  }

  function writeFixedBrushAt(x: number) {
    const stroke = fixedStrokeRef.current
    if (!stroke || !props.track) return
    const rawTicks = Math.max(0, Math.round(tickForX(x)))
    const clipBounds = vocalClipAutomationBounds(props.track, props.clipId, 'pitch_cents')
    const ticks = clipBounds ? Math.max(clipBounds.start, Math.min(clipBounds.end, rawTicks)) : rawTicks
    const note = editorNotes.find(item => ticks >= item.start_ticks && ticks < item.start_ticks + item.duration_ticks)
    if (!note || !pitchVisibleWhenFolded(note.pitch)) {
      stroke.spanOpen = false
      return
    }
    const cents = Math.max(-600, Math.min(600, Math.round(fixedPitchCentsAt(note, ticks))))
    stroke.minTick = Math.min(stroke.minTick, ticks)
    stroke.maxTick = Math.max(stroke.maxTick, ticks)
    if (stroke.spanOpen && stroke.spans.length) {
      const currentSpan = stroke.spans[stroke.spans.length - 1]
      currentSpan.minTick = Math.min(currentSpan.minTick, ticks)
      currentSpan.maxTick = Math.max(currentSpan.maxTick, ticks)
    } else {
      stroke.spans.push({ minTick: ticks, maxTick: ticks })
      stroke.spanOpen = true
    }
    const last = stroke.points[stroke.points.length - 1]
    if (last && last.ticks === ticks) last.value = cents
    else if (!last || Math.abs(ticks - last.ticks) >= 3 || Math.abs(cents - last.value) >= 1) stroke.points.push({ ticks, value: cents, curve: 'linear' })
    else return
    mutateTrack(track => {
      const existing = vocalAutomationPointsForLane(track, props.clipId, 'pitch_cents')
      const outside = existing.filter(point => !stroke.spans.some(span => point.ticks >= span.minTick && point.ticks <= span.maxTick))
      const rewritten = new Map(stroke.points.map(point => [point.ticks, point]))
      writeVocalAutomationLanePoints(track, props.clipId, 'pitch_cents', [...outside, ...rewritten.values()].sort((a, b) => a.ticks - b.ticks))
    }, true)
    setPitchReadout(t('{ticks} ticks, fixed {source} pitch {cents}¢', { ticks, source: fixedSourceF0Ref.current ? t('rendered') : t('target'), cents: `${cents > 0 ? '+' : ''}${cents}` }))
  }

  function erasePitchAutomationAt(x: number) {
    const stroke = pitchEraseRef.current
    if (!stroke || !props.track) return
    const trackId = props.track.id
    const bounds = vocalClipAutomationBounds(props.track, props.clipId, 'pitch_cents')
    const rawTicks = Math.max(0, Math.round(tickForX(x)))
    const ticks = bounds ? Math.max(bounds.start, Math.min(bounds.end, rawTicks)) : rawTicks
    stroke.minTick = Math.min(stroke.minTick, ticks)
    stroke.maxTick = Math.max(stroke.maxTick, ticks)
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === trackId)
      if (!track) return
      const existing = vocalAutomationPointsForLane(track, props.clipId, 'pitch_cents')
      const outside = existing.filter(point => point.ticks < stroke.minTick || point.ticks > stroke.maxTick)
      const next = [...outside]
      const middleTick = stroke.minTick + (stroke.maxTick - stroke.minTick) / 2
      const leaksOutsidePitch = [stroke.minTick, middleTick, stroke.maxTick].some(tick =>
        Math.abs(pitchAutomationCentsAt(outside, tick)) >= 0.5
        || !pitchAutomationVoicedAt(outside, tick)
        || absolutePitchAutomationAt(outside, tick) != null,
      )
      if (leaksOutsidePitch) {
        next.push({ ticks: stroke.minTick, value: 0, curve: 'linear', voiced: true, absolute_pitch: null })
        if (stroke.maxTick !== stroke.minTick) {
          next.push({ ticks: stroke.maxTick, value: 0, curve: 'linear', voiced: true, absolute_pitch: null })
        }
      }
      writeVocalAutomationLanePoints(track, props.clipId, 'pitch_cents', next.sort((a, b) => a.ticks - b.ticks))
      for (const note of track.notes) {
        if (props.clipId && note.clip_id !== props.clipId) continue
        const noteStartSeconds = ticksToSeconds(project, note.start_ticks)
        note.pitch_curve = note.pitch_curve.filter(point => {
          const pointTicks = secondsToTicks(project, noteStartSeconds + point.offset_ms / 1000)
          return pointTicks < stroke.minTick || pointTicks > stroke.maxTick
        })
      }
    }, true)
    updatePitchReadout(t('{ticks} ticks, erased user pitch', { ticks }))
  }

  function mutateTrack(mutator: (track: Track) => void, transient = true, skipSave = false) {
    if (!props.track) return
    const trackId = props.track.id
    props.updateProject(project => {
      const track = project.tracks.find(t => t.id === trackId)
      if (track) mutator(track)
    }, transient, skipSave)
  }

  function resolveNoteOverlaps(track: Track, priorityIds?: Set<string>, activeClipIdOverride?: string) {
    const resolveMonophonic = (notes: Note[]): Note[] => {
      const working = [...notes].filter(note => note.duration_ticks > 0)
      const isPriority = (id: string) => Boolean(priorityIds?.has(id))
      if (priorityIds?.size) {
        const priorityNotes = working
          .filter(note => isPriority(note.id))
          .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch || a.id.localeCompare(b.id))
        const nonPriority = working.filter(note => !isPriority(note.id))
        for (const p of priorityNotes) {
          const pStart = p.start_ticks
          const pEnd = pStart + p.duration_ticks
          for (const other of nonPriority) {
            if (other.duration_ticks <= 0) continue
            const oStart = other.start_ticks
            const oEnd = oStart + other.duration_ticks
            if (oEnd <= pStart || oStart >= pEnd) continue
            if (oStart < pStart) {
              other.duration_ticks = Math.max(0, pStart - oStart)
            } else if (oEnd > pEnd) {
              other.start_ticks = pEnd
              other.duration_ticks = Math.max(0, oEnd - pEnd)
            } else {
              other.duration_ticks = 0
            }
          }
        }
      }
      const ordered = working
        .filter(note => note.duration_ticks > 0)
        .sort((a, b) =>
          a.start_ticks - b.start_ticks
          || (isPriority(a.id) ? 1 : 0) - (isPriority(b.id) ? 1 : 0)
          || a.pitch - b.pitch
          || a.id.localeCompare(b.id)
        )
      for (let index = ordered.length - 2; index >= 0; index--) {
        const note = ordered[index]
        const next = ordered[index + 1]
        if (note.start_ticks + note.duration_ticks > next.start_ticks) {
          note.duration_ticks = Math.max(0, next.start_ticks - note.start_ticks)
        }
      }
      return ordered.filter(note => note.duration_ticks > 0)
    }

    const disabledClipIds = new Set((track.vocal_clips || []).filter(item => item.disabled).map(item => item.id))
    const isDisabledClipNote = (note: Note) => Boolean(note.clip_id && disabledClipIds.has(note.clip_id))
    const byTimeOrder = (a: Note, b: Note) => a.start_ticks - b.start_ticks || a.pitch - b.pitch || a.id.localeCompare(b.id)

    const effectiveClipId = activeClipIdOverride ?? props.clipId
    if (!effectiveClipId) {
      const disabledNotes = track.notes.filter(isDisabledClipNote)
      const enabledNotes = track.notes.filter(note => !isDisabledClipNote(note))
      track.notes = [...disabledNotes, ...resolveMonophonic(enabledNotes)].sort(byTimeOrder)
      return
    }
    const activeNotes = resolveMonophonic(track.notes.filter(note => note.clip_id === effectiveClipId))
    const disabledSiblingNotes = track.notes.filter(note => note.clip_id !== effectiveClipId && isDisabledClipNote(note))
    const otherNotes = track.notes
      .filter(note => note.clip_id !== effectiveClipId && !isDisabledClipNote(note))
      .sort(byTimeOrder)
    const resolvedActive: Note[] = []
    for (const note of activeNotes) {
      let start = note.start_ticks
      let end = start + note.duration_ticks
      const origStart = start
      const origDur = note.duration_ticks
      for (const obstacle of otherNotes) {
        const obsStart = obstacle.start_ticks
        const obsEnd = obsStart + obstacle.duration_ticks
        if (end <= obsStart || start >= obsEnd) continue
        if (start < obsStart) {
          end = obsStart
        } else if (end > obsEnd) {
          start = obsEnd
        } else {
          // Do not silently delete an active-clip note that landed inside a sibling clip's note (FE-EDITOR-02).
          if (obsStart >= origDur) {
            end = obsStart
            start = Math.max(0, end - origDur)
          } else {
            start = obsEnd
            end = start + origDur
          }
        }
        if (end <= start) break
      }
      if (end > start) {
        note.start_ticks = start
        note.duration_ticks = end - start
        resolvedActive.push(note)
      } else {
        note.start_ticks = origStart
        note.duration_ticks = Math.max(1, origDur)
        resolvedActive.push(note)
      }
    }
    track.notes = [...disabledSiblingNotes, ...otherNotes, ...resolvedActive].sort(byTimeOrder)
  }

  function pointerPos(event: React.PointerEvent | React.MouseEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    const cssZoom = getCssZoom()
    return { x: (event.clientX - rect.left) / cssZoom, y: (event.clientY - rect.top) / cssZoom }
  }

  function snapshotsFor(ids: string[]): Record<string, NoteSnapshot> {
    const result: Record<string, NoteSnapshot> = {}
    for (const note of editorNotes) {
      if (ids.includes(note.id)) result[note.id] = { start: note.start_ticks, duration: note.duration_ticks, pitch: note.pitch }
    }
    return result
  }

  function selectOnly(noteId: string) {
    setSelectedNoteIds([noteId])
  }

  function velocityFromY(y: number) {
    const top = laneTop() + 5
    const bottom = laneTop() + VELOCITY_HEIGHT - 7
    return Math.max(1, Math.min(127, Math.round(((bottom - y) / Math.max(1, bottom - top)) * 127)))
  }

  function noteDurationMs(note: Note) {
    return tickDurationSeconds(props.project, note.start_ticks, note.duration_ticks) * 1000
  }

  function phonemeStripForNote(note: Note) {
    if (props.track?.type !== 'vocal' || !showPhonemeStrip || !note.phonemes?.length) return null
    const rect = noteRect(note)
    if (Number.isNaN(rect.y)) return null
    const stripY = rect.y + rect.h + 2
    const stripH = 13
    const minReadableWidth = Math.max(42, note.phonemes.length * 16)
    if (rect.w < minReadableWidth || stripY + stripH >= laneTop()) return null
    const durationMs = Math.max(1, noteDurationMs(note))
    return {
      x: rect.x,
      y: stripY,
      w: rect.w,
      h: stripH,
      durationMs,
      pxPerMs: rect.w / durationMs,
    }
  }

  function hitPianoRollPhonemeBoundary(x: number, y: number) {
    if (props.track?.type !== 'vocal' || !showPhonemeStrip || (tool !== 'select' && tool !== 'pencil')) return null
    let best: {
      note: Note
      edge: 'start' | 'between' | 'end'
      index: number
      boundaryMs: number
      strip: NonNullable<ReturnType<typeof phonemeStripForNote>>
      distance: number
    } | null = null
    for (const note of editorNotes) {
      const strip = phonemeStripForNote(note)
      if (!strip || y < strip.y - 2 || y > strip.y + strip.h + 2) continue
      const first = note.phonemes[0]
      const last = note.phonemes[note.phonemes.length - 1]
      const candidates: { edge: 'start' | 'between' | 'end'; index: number; boundaryMs: number }[] = [
        { edge: 'start', index: 0, boundaryMs: first.start_ms },
      ]
      for (let index = 0; index < note.phonemes.length - 1; index++) {
        candidates.push({
          edge: 'between',
          index,
          boundaryMs: note.phonemes[index].start_ms + note.phonemes[index].duration_ms,
        })
      }
      candidates.push({ edge: 'end', index: note.phonemes.length - 1, boundaryMs: last.start_ms + last.duration_ms })
      for (const candidate of candidates) {
        const next = note.phonemes[candidate.index + 1]
        const anchoredVowelBoundary = !isDiffSingerTrack && (
          candidate.edge === 'start'
            ? first.is_vowel && Math.abs(first.start_ms) < 0.75
            : candidate.edge === 'between' && next?.is_vowel && Math.abs(next.start_ms) < 0.75
        )
        if (anchoredVowelBoundary) continue
        const bx = strip.x + candidate.boundaryMs * strip.pxPerMs
        const distance = Math.abs(bx - x)
        if (distance <= 6 && (!best || distance < best.distance)) {
          best = { note, edge: candidate.edge, index: candidate.index, boundaryMs: candidate.boundaryMs, strip, distance }
        }
      }
    }
    return best
  }

  function vibratoHandlePositions(note: Note) {
    const rect = noteRect(note)
    const startX = rect.x + Math.max(0, Math.min(0.95, note.vibrato?.start_ratio ?? 0.55)) * rect.w
    const endX = rect.x + rect.w - 3
    return {
      startX,
      endX,
      amplitude: { x: startX, y: rect.y + 3 },
      phase: { x: startX, y: rect.y + view.rowHeight - 3 },
      frequency: { x: endX, y: rect.y + view.rowHeight - 3 },
      attack: { x: startX + Math.max(0, Math.min(1, note.vibrato?.attack_ratio || 0)) * Math.max(1, endX - startX), y: rect.y + view.rowHeight * 0.67 },
      release: { x: endX - Math.max(0, Math.min(1, note.vibrato?.release_ratio || 0)) * Math.max(1, endX - startX), y: rect.y + view.rowHeight * 0.67 },
    }
  }

  function hitVibratoHandle(x: number, y: number) {
    if (!props.track || y >= laneTop()) return null
    for (let index = editorNotes.length - 1; index >= 0; index--) {
      const note = editorNotes[index]
      if (!note.vibrato || noteRect(note).w <= 34) continue
      const positions = vibratoHandlePositions(note)
      const tests: { mode: 'depth' | 'phase' | 'frequency' | 'attack' | 'release'; x: number; y: number }[] = [
        { mode: 'depth', ...positions.amplitude },
        { mode: 'phase', ...positions.phase },
        { mode: 'frequency', ...positions.frequency },
        { mode: 'attack', ...positions.attack },
        { mode: 'release', ...positions.release },
      ]
      for (const test of tests) {
        if (Math.hypot(test.x - x, test.y - y) <= 7.5) return { note, mode: test.mode }
      }
    }
    return null
  }

  function vibratoObjectsInRect(x1: number, y1: number, x2: number, y2: number) {
    if (!props.track) return []
    const left = Math.min(x1, x2), right = Math.max(x1, x2)
    const top = Math.min(y1, y2), bottom = Math.max(y1, y2)
    const ids: string[] = []
    for (const note of editorNotes) {
      if (!note.vibrato) continue
      const rect = noteRect(note)
      const positions = vibratoHandlePositions(note)
      const objectLeft = positions.startX
      const objectRight = positions.endX
      const objectTop = rect.y + 2
      const objectBottom = rect.y + view.rowHeight - 2
      if (objectRight >= left && objectLeft <= right && objectBottom >= top && objectTop <= bottom) ids.push(note.id)
    }
    return ids
  }

  function deleteSelectedVibratos() {
    if (!selectedVibratoNoteIds.length) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    const selected = new Set(selectedVibratoNoteIds)
    props.beginTransaction()
    mutateTrack(track => {
      for (const note of track.notes) {
        if (selected.has(note.id)) note.vibrato = null
      }
    }, true)
    setSelectedVibratoNoteIds([])
    props.endTransaction()
  }

  function clampNumber(value: number, min: number, max: number) {
    return Math.max(min, Math.min(max, value))
  }

  function vibratoEnvelopeAt(note: Note, offsetMs: number, durationMs: number) {
    const vibrato = note.vibrato
    if (!vibrato || durationMs <= 0) return 0
    const startMs = vibrato.start_ratio * durationMs
    if (offsetMs < startMs || offsetMs > durationMs) return 0
    const spanMs = Math.max(1e-9, durationMs - startMs)
    const attackMs = clampNumber(vibrato.attack_ratio || 0, 0, 1) * spanMs
    const releaseMs = clampNumber(vibrato.release_ratio || 0, 0, 1) * spanMs
    const attack = attackMs <= 0 ? 1 : clampNumber((offsetMs - startMs) / attackMs, 0, 1)
    const release = releaseMs <= 0 ? 1 : clampNumber((durationMs - offsetMs) / releaseMs, 0, 1)
    return Math.min(attack, release)
  }

  function updateVibratoGesture(x: number, y: number) {
    const gesture = vibratoGestureRef.current
    if (!gesture || !props.track) return
    const sourceNote = editorNotes.find(note => note.id === gesture.noteId)
    if (!sourceNote) return
    const base = gesture.original || { start_ratio: 0.55, depth_cents: 35, frequency_hz: 5.2, phase: 0, attack_ratio: 0, release_ratio: 0 }
    let next = { ...base }
    if (gesture.mode === 'create') {
      const rect = noteRect(sourceNote)
      next = {
        ...base,
        start_ratio: clampNumber((x - rect.x) / Math.max(1, rect.w), 0, 0.95),
        depth_cents: clampNumber(Math.abs(y - gesture.startY) * 1.5, 5, 120),
      }
    } else if (gesture.mode === 'depth') {
      next.depth_cents = clampNumber(base.depth_cents + (gesture.startY - y) * 1.5, 0, 120)
    } else if (gesture.mode === 'phase') {
      next.phase = base.phase + (x - gesture.startX) / 40
    } else if (gesture.mode === 'frequency') {
      next.frequency_hz = clampNumber(base.frequency_hz + (x - gesture.startX) / 30, 2.5, 8)
    } else if (gesture.mode === 'attack') {
      next.attack_ratio = clampNumber((base.attack_ratio || 0) + (x - gesture.startX) / 160, 0, 1)
    } else if (gesture.mode === 'release') {
      next.release_ratio = clampNumber((base.release_ratio || 0) + (gesture.startX - x) / 160, 0, 1)
    }
    gesture.moved = true
    mutateTrack(track => {
      const note = track.notes.find(item => item.id === gesture.noteId)
      if (note) note.vibrato = { ...next }
    }, true)
    setPitchReadout(t('Vibrato {depth}¢, {freq} Hz, start {start}%, env {env}%', { depth: next.depth_cents.toFixed(0), freq: next.frequency_hz.toFixed(1), start: (next.start_ratio * 100).toFixed(0), env: (((next.attack_ratio || 0) + (next.release_ratio || 0)) * 100).toFixed(0) }))
  }

  function pitchPointPosition(note: Note, point: { offset_ms: number; cents: number }) {
    const rect = noteRect(note)
    const durationMs = Math.max(1, noteDurationMs(note))
    const x = rect.x + 2 + Math.max(0, Math.min(1, point.offset_ms / durationMs)) * Math.max(1, rect.w - 4)
    const cents = Math.max(-600, Math.min(600, point.cents))
    const y = yForPitch(note.pitch + cents / 100) + view.rowHeight / 2
    return { x, y }
  }

  function pitchPointAt(note: Note, x: number, y: number) {
    const rect = noteRect(note)
    const durationMs = Math.max(1, noteDurationMs(note))
    const ratio = Math.max(0, Math.min(1, (x - rect.x - 2) / Math.max(1, rect.w - 4)))
    const continuousPitch = continuousPitchForY(y - view.rowHeight / 2)
    const cents = Math.max(-600, Math.min(600, (continuousPitch - note.pitch) * 100))
    return { offset_ms: Math.round(ratio * durationMs), cents: Math.round(cents) }
  }

  function hitPitchPoint(x: number, y: number) {
    if (!props.track || y >= laneTop()) return null
    let best: { note: Note; pointIndex: number; distance: number } | null = null
    for (const note of editorNotes) {
      if (!pitchVisibleWhenFolded(note.pitch)) continue
      note.pitch_curve.forEach((point, pointIndex) => {
        const pos = pitchPointPosition(note, point)
        const distance = Math.hypot(pos.x - x, pos.y - y)
        if (distance < 9 && (!best || distance < best.distance)) best = { note, pointIndex, distance }
      })
    }
    return best
  }


  function pitchAnchorKey(noteId: string, point: { offset_ms: number; cents: number }) {
    return `${noteId}:${Math.round(point.offset_ms * 1000) / 1000}:${Math.round(point.cents * 1000) / 1000}`
  }

  function pitchAnchorsInRect(x1: number, y1: number, x2: number, y2: number) {
    if (!props.track) return []
    const left = Math.min(x1, x2), right = Math.max(x1, x2)
    const top = Math.min(y1, y2), bottom = Math.max(y1, y2)
    const keys: string[] = []
    for (const note of editorNotes) {
      if (!pitchVisibleWhenFolded(note.pitch)) continue
      for (const point of note.pitch_curve) {
        const pos = pitchPointPosition(note, point)
        if (pos.x >= left && pos.x <= right && pos.y >= top && pos.y <= bottom) keys.push(pitchAnchorKey(note.id, point))
      }
    }
    return keys
  }

  function flushPersistentTransactions() {
    if (anchorSessionRef.current) endAnchorSession()
    if (vibratoTransactionOpenRef.current) closeVibratoEditor()
  }

  function endAnchorSession() {
    if (!anchorSessionRef.current) return
    const noteId = anchorSessionRef.current.noteId
    mutateTrack(track => {
      const note = track.notes.find(item => item.id === noteId)
      if (note) note.pitch_curve.sort((a, b) => a.offset_ms - b.offset_ms)
    }, true)
    anchorSessionRef.current = null
    if (anchorProjectIdRef.current === props.project.id) props.endTransaction()
    anchorProjectIdRef.current = null
  }

  function selectedAnchorIndices() {
    if (!props.track) return []
    const selected = new Set(selectedPitchAnchors)
    const originals: { noteId: string; pointIndex: number; offset_ms: number; cents: number }[] = []
    for (const note of editorNotes) {
      note.pitch_curve.forEach((point, pointIndex) => {
        if (selected.has(pitchAnchorKey(note.id, point))) originals.push({ noteId: note.id, pointIndex, offset_ms: point.offset_ms, cents: point.cents })
      })
    }
    return originals
  }

  function deleteSelectedPitchAnchors() {
    if (!selectedPitchAnchors.length) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    const selected = new Set(selectedPitchAnchors)
    props.beginTransaction()
    mutateTrack(track => {
      for (const note of track.notes) {
        if (props.clipId && note.clip_id !== props.clipId) continue
        note.pitch_curve = note.pitch_curve.filter(point => !selected.has(pitchAnchorKey(note.id, point)))
      }
    }, true)
    setSelectedPitchAnchors([])
    props.endTransaction()
  }


  function audition(pitch: number, force = false) {
    if (!auditionEnabled) return
    const now = performance.now()
    const last = lastAuditionRef.current
    if (!force && last && now - last.at < 90) return
    lastAuditionRef.current = { pitch, at: now }
    auditionNotePitch(pitch)
  }

  function toggleAudition() {
    setAuditionEnabled(current => {
      const next = !current
      safeStorageSet('bdf_studio_note_audition', next ? 'on' : 'off')
      return next
    })
  }

  function onPointerDown(event: React.PointerEvent) {
    if (!props.track) return
    if (editing) {
      scheduleResetSkipLyricBlur()
      commitLyric(0, true)
    }
    if (event.button === 2) {
      if (tool === 'pitch' && anchorSessionRef.current) {
        suppressAnchorContextMenuUntilRef.current = Date.now() + 500
        endAnchorSession()
        return
      }
      if (vibratoTransactionOpenRef.current) closeVibratoEditor()

    if (tool === 'pitchBrush') {
        if (hasActivePianoDrag()) return
        setMenu(null)
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        const { x, y } = pointerPos(event)
        if (y >= RULER_HEIGHT && x >= KEY_WIDTH && y < laneTop()) {
          canvasRef.current?.setPointerCapture(event.pointerId)
          props.beginTransaction()
          pitchEraseRef.current = { minTick: Number.POSITIVE_INFINITY, maxTick: Number.NEGATIVE_INFINITY, button: 2 }
          erasePitchAutomationAt(x)
        }
      }
      return
    }
    if (event.button !== 0) return
    if (hasActivePianoDrag()) return
    setMenu(null)
    const { x, y } = pointerPos(event)
    const previousEmptyGridClick = emptyGridClickRef.current
    emptyGridClickRef.current = null
    canvasRef.current?.setPointerCapture(event.pointerId)
    if (y < RULER_HEIGHT) {
      props.onSeek(snapMusical(tickForX(x)))
      return
    }
    if (x < KEY_WIDTH) {
      if (y >= RULER_HEIGHT && y < laneTop()) audition(pitchForY(y), true)
      return
    }

    if (y >= laneTop()) {
      const hit = hitVelocityNote(x, y)
      if (hit) {
        if (!selectedSet.has(hit.id)) selectOnly(hit.id)
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        flushPersistentTransactions()
        props.beginTransaction()
        dragRef.current = {
          mode: 'velocity', noteId: hit.id, startX: x, startY: y,
          originalStart: hit.start_ticks, originalDuration: hit.duration_ticks, originalPitch: hit.pitch,
          originals: snapshotsFor([hit.id]),
        }
        mutateTrack(track => {
          const note = track.notes.find(n => n.id === hit.id)
          if (note) note.velocity = velocityFromY(y)
        }, true)
      }
      return
    }

    const phonemeBoundary = event.button === 0 ? hitPianoRollPhonemeBoundary(x, y) : null
    if (phonemeBoundary) {
      selectOnly(phonemeBoundary.note.id)
      if (isTrackFrozen) {
        notifyFrozenTrack()
        return
      }
      flushPersistentTransactions()
      props.beginTransaction()
      pianoPhonemeDragRef.current = {
        noteId: phonemeBoundary.note.id,
        edge: phonemeBoundary.edge,
        index: phonemeBoundary.index,
        startX: x,
        originalBoundary: phonemeBoundary.boundaryMs,
        originals: JSON.parse(JSON.stringify(phonemeBoundary.note.phonemes)),
        pxPerMs: phonemeBoundary.strip.pxPerMs,
        durationMs: phonemeBoundary.strip.durationMs,
      }
      return
    }

    if (vibratoTransactionOpenRef.current) closeVibratoEditor()

    if (tool === 'pitchBrush') {
      if (isTrackFrozen) {
        notifyFrozenTrack()
        return
      }
      props.beginTransaction()
      pitchStrokeRef.current = { points: [], minTick: Number.POSITIVE_INFINITY, maxTick: Number.NEGATIVE_INFINITY, spans: [], spanOpen: false }
      writePitchBrushAt(x, y, event.altKey, event.shiftKey)
      return
    }

    if (tool === 'fixedBrush') {
      if (isTrackFrozen) {
        notifyFrozenTrack()
        return
      }
      props.beginTransaction()
      fixedStrokeRef.current = { points: [], minTick: Number.POSITIVE_INFINITY, maxTick: Number.NEGATIVE_INFINITY, spans: [], spanOpen: false }
      fixedSourceF0Ref.current = freshRenderedF0
      writeFixedBrushAt(x)
      return
    }

    if (tool === 'pitchEraser') {
      if (isTrackFrozen) {
        notifyFrozenTrack()
        return
      }
      props.beginTransaction()
      pitchEraseRef.current = { minTick: Number.POSITIVE_INFINITY, maxTick: Number.NEGATIVE_INFINITY, button: 0 }
      erasePitchAutomationAt(x)
      return
    }

    if (tool === 'modulation') {
      const hit = hitNote(x, y)
      if (hit) {
        selectOnly(hit.id)
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        modulationDragRef.current = { noteId: hit.id, startY: y, original: hit.pitch_modulation ?? 1, moved: false }
      }
      return
    }

    if (tool === 'vibrato') {
      const handle = hitVibratoHandle(x, y)
      if (handle) {
        selectOnly(handle.note.id)
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        vibratoGestureRef.current = {
          mode: handle.mode,
          noteId: handle.note.id,
          startX: x,
          startY: y,
          original: handle.note.vibrato ? { ...handle.note.vibrato } : null,
          moved: false,
        }
        return
      }
      const hit = hitNote(x, y)
      if (hit) {
        selectOnly(hit.id)
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        vibratoGestureRef.current = {
          mode: 'create',
          noteId: hit.id,
          startX: x,
          startY: y,
          original: hit.vibrato ? { ...hit.vibrato } : null,
          moved: false,
        }
      } else {
        setSelectedPitchAnchors([])
        vibratoMarqueeRef.current = { startX: x, startY: y, additive: event.shiftKey, baseIds: event.shiftKey ? [...selectedVibratoNoteIds] : [] }
        setVibratoMarquee({ x1: x, y1: y, x2: x, y2: y })
      }
      return
    }

    if (tool === 'pitch') {
      const hitPoint = hitPitchPoint(x, y)
      if (anchorSessionRef.current) {
        if (isTrackFrozen) {
          endAnchorSession()
          notifyFrozenTrack()
          return
        }
        const hit = hitNote(x, y)
        if (hit && hit.id === anchorSessionRef.current.noteId) {
          selectOnly(hit.id)
          const point = pitchPointAt(hit, x, y)
          mutateTrack(track => {
            const note = track.notes.find(item => item.id === hit.id)
            if (note) note.pitch_curve.push(point)
          }, true)
          setPitchReadout(`${point.offset_ms} ms, ${point.cents > 0 ? '+' : ''}${point.cents}¢`)
        }
        return
      }
      if (hitPoint && event.altKey) {
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        mutateTrack(track => {
          const note = track.notes.find(item => item.id === hitPoint.note.id)
          if (note) note.pitch_curve.splice(hitPoint.pointIndex, 1)
        }, true)
        setSelectedPitchAnchors([])
        props.endTransaction()
        return
      }
      if (hitPoint) {
        selectOnly(hitPoint.note.id)
        const point = hitPoint.note.pitch_curve[hitPoint.pointIndex]
        const key = pitchAnchorKey(hitPoint.note.id, point)
        let originals = selectedPitchAnchors.includes(key) ? selectedAnchorIndices() : []
        if (!originals.length) {
          originals = [{ noteId: hitPoint.note.id, pointIndex: hitPoint.pointIndex, offset_ms: point.offset_ms, cents: point.cents }]
          setSelectedPitchAnchors([key])
        }
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        pitchDragRef.current = { noteId: hitPoint.note.id, pointIndex: hitPoint.pointIndex, startX: x, startY: y, originals }
        return
      }
      const hit = hitNote(x, y)
      if (hit) selectOnly(hit.id)
      setSelectedVibratoNoteIds([])
      anchorMarqueeRef.current = { startX: x, startY: y, additive: event.shiftKey, baseIds: event.shiftKey ? [...selectedPitchAnchors] : [] }
      setAnchorMarquee({ x1: x, y1: y, x2: x, y2: y })
      return
    }

    const orderedNoteRange = (anchorId: string, targetId: string) => {
      if (!props.track) return [targetId]
      const ordered = [...editorNotes].sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      const anchorIndex = ordered.findIndex(note => note.id === anchorId)
      const targetIndex = ordered.findIndex(note => note.id === targetId)
      if (anchorIndex < 0 || targetIndex < 0) return [targetId]
      const [from, to] = anchorIndex <= targetIndex ? [anchorIndex, targetIndex] : [targetIndex, anchorIndex]
      return ordered.slice(from, to + 1).map(note => note.id)
    }

    const hit = hitNote(x, y)
    if (tool === 'slicer') {
      if (hit) {
        const rawTicks = tickForX(x)
        const splitTicks = event.ctrlKey || event.metaKey ? Math.max(0, Math.round(rawTicks)) : snapMusical(rawTicks)
        void splitNoteAtTick(hit.id, splitTicks)
      }
      return
    }

    if (tool === 'erase') {
      if (hit) {
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        mutateTrack(track => { track.notes = track.notes.filter(n => n.id !== hit.id) }, true)
        setSelectedNoteIds(current => current.filter(id => id !== hit.id))
        props.endTransaction()
      }
      return
    }

    if (tool === 'pencil' && !hit) {
      const siblingHit = !event.shiftKey ? hitSiblingNote(x, y) : null
      if (siblingHit) {
        if (siblingHit.clip_id) props.onSelectVocalClip?.(siblingHit.clip_id)
        selectOnly(siblingHit.id)
        return
      }
      if (isTrackFrozen) {
        notifyFrozenTrack()
        return
      }
      props.beginTransaction()
      const step = Math.max(1, Math.round(ppq / gridDivision))
      const rawStart = tickForX(x)
      const start = event.ctrlKey || event.metaKey ? Math.max(0, Math.round(rawStart)) : snapMusical(rawStart)
      const pitch = Math.max(MIN_PITCH, Math.min(MAX_PITCH, pitchForY(y)))
      const host = editorNotes.find(note =>
        pitchVisibleWhenFolded(note.pitch)
        && noteHasSingableContent(note)
        && start > note.start_ticks
        && start < note.start_ticks + note.duration_ticks - 1
        && note.pitch !== pitch
      )
      if (host) {
        const duration = Math.min(step, host.start_ticks + host.duration_ticks - start - 1)
        if (duration > 0) {
          melismaGestureRef.current = { hostId: host.id, start, duration, originalDuration: duration, startX: x, pitch }
          setMelismaDraft({ start, duration, pitch })
          audition(pitch, true)
          return
        }
      }
      const targetSiblingClip = props.clipId
        ? (props.track.vocal_clips || []).find(clip =>
          !clip.disabled
          && clip.id !== props.clipId
          && start >= clip.start_ticks
          && start < clip.start_ticks + clip.duration_ticks
        )
        : undefined
      const targetClipId = targetSiblingClip?.id ?? (props.clipId || undefined)
      if (targetSiblingClip) props.onSelectVocalClip?.(targetSiblingClip.id)
      const id = `note_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
      newlyCreatedNoteIdRef.current = id
      const duration = step
      mutateTrack(track => {
        track.notes.push({
          id,
          start_ticks: start,
          duration_ticks: duration,
          pitch,
          lyric: autoFillLyric && track.type === 'vocal' ? defaultBeginnerLyric(track.language) : '',
          velocity: 90,
          phonemes: [],
          pitch_curve: [],
          pitch_snap_first: true,
          vibrato: null,
          techniques: [],
          clip_id: targetClipId || null,
        })
        track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      }, true, true)
      selectOnly(id)
      dragRef.current = {
        mode: 'resize', noteId: id, clipId: targetClipId, startX: x, startY: y,
        originalStart: start, originalDuration: duration, originalPitch: pitch,
        originals: { [id]: { start, duration, pitch } },
      }
      audition(pitch, true)
      return
    }

    if (hit) {
      let nextSelection = selectedNoteIds
      if (event.shiftKey) {
        const anchorId = noteSelectionAnchorRef.current && editorNotes.some(note => note.id === noteSelectionAnchorRef.current)
          ? noteSelectionAnchorRef.current
          : (selectedNoteIds[0] || hit.id)
        nextSelection = orderedNoteRange(anchorId, hit.id)
        noteSelectionAnchorRef.current = anchorId
        setSelectedNoteIds(nextSelection)
      } else {
        if (!selectedSet.has(hit.id)) {
          nextSelection = [hit.id]
          setSelectedNoteIds(nextSelection)
        }
        noteSelectionAnchorRef.current = hit.id
      }
      const originalNotes = snapshotsFor(nextSelection.length ? nextSelection : [hit.id])
      audition(hit.pitch, true)
      if (isTrackFrozen) return
      const nx = xForTick(hit.start_ticks)
      const nw = Math.max(5, (hit.duration_ticks / ppq) * props.timeline.pxPerBeat)
      const handleWidth = Math.min(7, Math.max(3, Math.floor(nw / 4)))
      const resizeEnd = x > nx + nw - handleWidth
      const resizeStart = !resizeEnd && x < nx + handleWidth
      props.beginTransaction()
      dragRef.current = {
        mode: resizeEnd ? 'resize' : resizeStart ? 'resize-start' : 'move',
        noteId: hit.id,
        clipId: hit.clip_id || props.clipId,
        startX: x,
        startY: y,
        originalStart: hit.start_ticks,
        originalDuration: hit.duration_ticks,
        originalPitch: hit.pitch,
        originals: originalNotes,
      }
    } else if (tool === 'select') {
      const siblingHit = !event.shiftKey ? hitSiblingNote(x, y) : null
      if (siblingHit?.clip_id) {
        props.onSelectVocalClip?.(siblingHit.clip_id)
        selectOnly(siblingHit.id)
        audition(siblingHit.pitch, true)
        return
      }
      const secondClick = !!previousEmptyGridClick && !event.shiftKey
        && performance.now() - previousEmptyGridClick.at <= 500
        && Math.hypot(x - previousEmptyGridClick.x, y - previousEmptyGridClick.y) <= 8
      if (secondClick) {
        if (isTrackFrozen) {
          notifyFrozenTrack()
          return
        }
        props.beginTransaction()
        const step = Math.max(1, Math.round(ppq / gridDivision))
        const rawStart = tickForX(x)
        const start = event.ctrlKey || event.metaKey ? Math.max(0, Math.round(rawStart)) : snapMusical(rawStart)
        const pitch = Math.max(MIN_PITCH, Math.min(MAX_PITCH, pitchForY(y)))
        const targetSiblingClip = props.clipId
          ? (props.track.vocal_clips || []).find(clip =>
            !clip.disabled
            && clip.id !== props.clipId
            && start >= clip.start_ticks
            && start < clip.start_ticks + clip.duration_ticks
          )
          : undefined
        const targetClipId = targetSiblingClip?.id ?? (props.clipId || undefined)
        if (targetSiblingClip) props.onSelectVocalClip?.(targetSiblingClip.id)
        const id = `note_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
        const duration = Math.max(1, Math.floor(step / 2))
        newlyCreatedNoteIdRef.current = id
        mutateTrack(track => {
          track.notes.push({
            id,
            start_ticks: start,
            duration_ticks: duration,
            pitch,
            lyric: autoFillLyric && track.type === 'vocal' ? defaultBeginnerLyric(track.language) : '',
            velocity: 90,
            phonemes: [],
            pitch_curve: [],
            pitch_snap_first: true,
            vibrato: null,
            techniques: [],
            clip_id: targetClipId || null,
          })
          track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        }, true, true)
        selectOnly(id)
        dragRef.current = {
          mode: 'create', noteId: id, clipId: targetClipId, startX: x, startY: y,
          originalStart: start, originalDuration: duration, originalPitch: pitch,
          originals: { [id]: { start, duration, pitch } },
        }
        audition(pitch, true)
        return
      }
      const additive = event.shiftKey
      if (!additive) { setSelectedNoteIds([]); noteSelectionAnchorRef.current = null }
      dragRef.current = {
        mode: 'marquee',
        startX: x,
        startY: y,
        originalStart: 0,
        originalDuration: 0,
        originalPitch: 0,
        additive,
        baseIds: additive ? [...selectedNoteIds] : [],
        originals: {},
      }
      setMarquee({ x1: x, y1: y, x2: x, y2: y })
    }
  }

  function onPointerMove(event: React.PointerEvent) {
    const drag = dragRef.current
    if (!props.track) return
    const { x, y } = pointerPos(event)
    const step = Math.max(1, Math.round(ppq / gridDivision))

    if (pitchStrokeRef.current) {
      writePitchBrushAt(x, y, event.altKey, event.shiftKey)
      return
    }

    if (fixedStrokeRef.current) {
      writeFixedBrushAt(x)
      return
    }

    if (pitchEraseRef.current) {
      erasePitchAutomationAt(x)
      return
    }

    if (modulationDragRef.current) {
      const dragMod = modulationDragRef.current
      const value = Math.max(0, Math.min(2, dragMod.original + (dragMod.startY - y) / 120))
      dragMod.moved = true
      mutateTrack(track => {
        const note = track.notes.find(item => item.id === dragMod.noteId)
        if (note) note.pitch_modulation = value
      }, true)
      setPitchReadout(t('pitch modulation ×{value}', { value: value.toFixed(2) }))
      return
    }

    if (vibratoMarqueeRef.current) {
      const marqueeDrag = vibratoMarqueeRef.current
      setVibratoMarquee({ x1: marqueeDrag.startX, y1: marqueeDrag.startY, x2: x, y2: y })
      const hits = vibratoObjectsInRect(marqueeDrag.startX, marqueeDrag.startY, x, y)
      setSelectedVibratoNoteIds(marqueeDrag.additive ? Array.from(new Set([...marqueeDrag.baseIds, ...hits])) : hits)
      return
    }

    if (vibratoGestureRef.current) {
      updateVibratoGesture(x, y)
      return
    }

    if (anchorMarqueeRef.current) {
      const marqueeDrag = anchorMarqueeRef.current
      setAnchorMarquee({ x1: marqueeDrag.startX, y1: marqueeDrag.startY, x2: x, y2: y })
      const hits = pitchAnchorsInRect(marqueeDrag.startX, marqueeDrag.startY, x, y)
      setSelectedPitchAnchors(marqueeDrag.additive ? Array.from(new Set([...marqueeDrag.baseIds, ...hits])) : hits)
      return
    }

    const pitchDrag = pitchDragRef.current
    if (pitchDrag) {
      const sourceNote = editorNotes.find(item => item.id === pitchDrag.noteId)
      const primary = pitchDrag.originals.find(item => item.noteId === pitchDrag.noteId && item.pointIndex === pitchDrag.pointIndex) || pitchDrag.originals[0]
      if (!sourceNote || !primary) return
      const rect = noteRect(sourceNote)
      const durationMs = Math.max(1, noteDurationMs(sourceNote))
      const deltaMs = ((x - pitchDrag.startX) / Math.max(1, rect.w - 4)) * durationMs
      const deltaCents = (continuousPitchForY(y) - continuousPitchForY(pitchDrag.startY)) * 100
      mutateTrack(track => {
        for (const original of pitchDrag.originals) {
          const note = track.notes.find(item => item.id === original.noteId)
          const point = note?.pitch_curve[original.pointIndex]
          if (!note || !point) continue
          const noteDuration = Math.max(1, noteDurationMs(note))
          point.offset_ms = Math.round(Math.max(0, Math.min(noteDuration, original.offset_ms + deltaMs)))
          point.cents = Math.round(Math.max(-600, Math.min(600, original.cents + deltaCents)))
        }
      }, true)
      setPitchReadout(`${Math.round(primary.offset_ms + deltaMs)} ms, ${Math.round(primary.cents + deltaCents) > 0 ? '+' : ''}${Math.round(primary.cents + deltaCents)}¢${pitchDrag.originals.length > 1 ? t(' ({count} anchors)', { count: pitchDrag.originals.length }) : ''}`)
      return
    }

    const melismaGesture = melismaGestureRef.current
    if (melismaGesture) {
      const host = editorNotes.find(note => note.id === melismaGesture.hostId)
      if (!host) return
      const rawDeltaTicks = Math.round(((x - melismaGesture.startX) / props.timeline.pxPerBeat) * ppq)
      const deltaTicks = event.ctrlKey || event.metaKey || snapStep === null ? rawDeltaTicks : snapDelta(rawDeltaTicks, snapStep)
      const hostEnd = host.start_ticks + host.duration_ticks
      const maxDuration = Math.max(0, hostEnd - melismaGesture.start - 1)
      const duration = Math.max(1, Math.min(maxDuration, melismaGesture.originalDuration + deltaTicks))
      melismaGesture.duration = duration
      setMelismaDraft({ start: melismaGesture.start, duration, pitch: melismaGesture.pitch })
      return
    }

    const pianoPhonemeDrag = pianoPhonemeDragRef.current
    if (pianoPhonemeDrag) {
      const deltaMs = (x - pianoPhonemeDrag.startX) / pianoPhonemeDrag.pxPerMs
      const minimum = 15
      mutateTrack(track => {
        const note = track.notes.find(item => item.id === pianoPhonemeDrag.noteId)
        if (!note) return
        const phonemes: Note['phonemes'] = JSON.parse(JSON.stringify(pianoPhonemeDrag.originals))
        const touched: Note['phonemes'] = []
        if (pianoPhonemeDrag.edge === 'between') {
          const left = phonemes[pianoPhonemeDrag.index]
          const right = phonemes[pianoPhonemeDrag.index + 1]
          if (!left || !right) return
          if (!isDiffSingerTrack && right.is_vowel && Math.abs(right.start_ms) < 0.75) return
          const rightEnd = right.start_ms + right.duration_ms
          const pairSpan = Math.max(0, rightEnd - left.start_ms)
          const effectiveMin = Math.min(minimum, pairSpan / 2)
          const boundary = Math.max(left.start_ms + effectiveMin, Math.min(rightEnd - effectiveMin, pianoPhonemeDrag.originalBoundary + deltaMs))
          left.duration_ms = boundary - left.start_ms
          right.start_ms = boundary
          right.duration_ms = rightEnd - boundary
          touched.push(left, right)
          updatePitchReadout(t('{left}/{right} {ms} ms (locked)', { left: left.symbol, right: right.symbol, ms: Math.round(boundary) }))
        } else if (pianoPhonemeDrag.edge === 'start') {
          const first = phonemes[0]
          if (!first) return
          if (!isDiffSingerTrack && first.is_vowel && Math.abs(first.start_ms) < 0.75) return
          const fixedEnd = first.start_ms + first.duration_ms
          const lower = !isDiffSingerTrack ? (first.is_vowel ? 0 : -90) : -120
          const rawUpper = !isDiffSingerTrack ? (first.is_vowel ? 0 : Math.max(-90, Math.min(-40, fixedEnd - minimum))) : fixedEnd - minimum
          const effectiveUpper = Math.min(fixedEnd, Math.max(lower, rawUpper))
          const effectiveLower = Math.min(lower, effectiveUpper)
          const start = Math.max(effectiveLower, Math.min(effectiveUpper, pianoPhonemeDrag.originalBoundary + deltaMs))
          first.start_ms = start
          first.duration_ms = fixedEnd - start
          touched.push(first)
          updatePitchReadout(t('{symbol} start {ms} ms (locked)', { symbol: first.symbol, ms: Math.round(start) }))
        } else {
          const last = phonemes[pianoPhonemeDrag.index]
          if (!last) return
          const maxEnd = Math.max(last.start_ms, pianoPhonemeDrag.durationMs + 80)
          const minEnd = Math.min(maxEnd, last.start_ms + minimum)
          const end = Math.max(minEnd, Math.min(maxEnd, pianoPhonemeDrag.originalBoundary + deltaMs))
          last.duration_ms = end - last.start_ms
          touched.push(last)
          updatePitchReadout(t('{symbol} end {ms} ms (locked)', { symbol: last.symbol, ms: Math.round(end) }))
        }
        for (const ph of touched) ph.locked = true
        note.phonemes = phonemes
      }, true)
      return
    }

    if (!drag) {
      if (canvasRef.current) {
        canvasRef.current.style.cursor = hitPianoRollPhonemeBoundary(x, y) ? 'col-resize' : ''
      }
      return
    }
    if (drag.mode === 'marquee') {
      setMarquee(current => current ? { ...current, x2: x, y2: y } : current)
      const x1 = Math.min(drag.startX, x), x2 = Math.max(drag.startX, x)
      const y1 = Math.min(drag.startY, y), y2 = Math.max(drag.startY, y)
      const hits = editorNotes.filter(note => {
        const rect = noteRect(note)
        return rect.x < x2 && rect.x + rect.w > x1 && rect.y < y2 && rect.y + rect.h > y1
      }).map(note => note.id)
      setSelectedNoteIds(drag.additive ? Array.from(new Set([...(drag.baseIds || []), ...hits])) : hits)
      return
    }

    if (drag.mode === 'velocity' && drag.noteId) {
      const velocity = velocityFromY(y)
      mutateTrack(track => {
        const note = track.notes.find(n => n.id === drag.noteId)
        if (note) note.velocity = velocity
      }, true)
      return
    }

    const offGrid = event.ctrlKey || event.metaKey || snapStep === null
    const rawDragDeltaTicks = Math.round(((x - drag.startX) / props.timeline.pxPerBeat) * ppq)
    const deltaTicks = offGrid ? rawDragDeltaTicks : snapDelta(rawDragDeltaTicks, snapStep)
    const deltaPitch = Math.round((drag.startY - y) / view.rowHeight)
    mutateTrack(track => {
      const originals = drag.originals
      const ids = Object.keys(originals)
      if (!ids.length) return
      const clipDragBounds = (() => {
        const activeClipId = drag.clipId ?? props.clipId
        if (!activeClipId || !(track.vocal_clips || []).length) return { minTick: 0, maxTick: Infinity }
        const activeClip = (track.vocal_clips || []).find(item => item.id === activeClipId)
        if (!activeClip) return { minTick: 0, maxTick: Infinity }
        let minTick = 0
        let maxTick = Infinity
        for (const sibling of track.vocal_clips || []) {
          if (sibling.id === activeClip.id || sibling.disabled) continue
          const sibStart = sibling.start_ticks
          const sibEnd = sibStart + sibling.duration_ticks
          if (sibEnd <= activeClip.start_ticks) {
            minTick = Math.max(minTick, sibEnd)
          } else if (sibStart >= activeClip.start_ticks + activeClip.duration_ticks) {
            maxTick = Math.min(maxTick, sibStart)
          }
        }
        return { minTick, maxTick }
      })()
      if (drag.mode === 'create' && drag.noteId) {
        if (!drag.createMoved && Math.abs(x - drag.startX) < 4) return
        drag.createMoved = true
        const note = track.notes.find(item => item.id === drag.noteId)
        if (note) {
          const rawEnd = tickForX(x)
          const snappedEnd = Math.min(clipDragBounds.maxTick, offGrid ? Math.max(0, Math.round(rawEnd)) : snapMusical(rawEnd))
          if (snappedEnd <= drag.originalStart) {
            note.duration_ticks = drag.originalDuration
          } else {
            note.duration_ticks = Math.max(1, snappedEnd - drag.originalStart)
          }
        }
      } else if (drag.mode === 'resize') {
        const minDur = (id: string) => (offGrid ? 1 : Math.min(step, originals[id].duration))
        const maxShrink = Math.min(...ids.map(id => Math.max(0, originals[id].duration - minDur(id))))
        const maxGrow = Number.isFinite(clipDragBounds.maxTick)
          ? Math.min(...ids.map(id => Math.max(0, clipDragBounds.maxTick - (originals[id].start + originals[id].duration))))
          : Infinity
        const allowedDelta = Math.min(maxGrow, Math.max(deltaTicks, -maxShrink))
        for (const id of ids) {
          const note = track.notes.find(n => n.id === id)
          if (note) note.duration_ticks = Math.max(minDur(id), originals[id].duration + allowedDelta)
        }
      } else if (drag.mode === 'resize-start') {
        const minStart = Math.min(...ids.map(id => originals[id].start))
        const minDur = (id: string) => (offGrid ? 1 : Math.min(step, originals[id].duration))
        const maxShrink = Math.min(...ids.map(id => Math.max(0, originals[id].duration - minDur(id))))
        const minDelta = clipDragBounds.minTick - minStart
        const allowedDelta = Math.max(minDelta, Math.min(deltaTicks, maxShrink))
        for (const id of ids) {
          const note = track.notes.find(n => n.id === id)
          if (note) {
            note.start_ticks = originals[id].start + allowedDelta
            note.duration_ticks = Math.max(minDur(id), originals[id].duration - allowedDelta)
          }
        }
      } else if (drag.mode === 'move') {
        const minStart = Math.min(...ids.map(id => originals[id].start))
        const maxEnd = Math.max(...ids.map(id => originals[id].start + originals[id].duration))
        const minDelta = clipDragBounds.minTick - minStart
        const maxDelta = Number.isFinite(clipDragBounds.maxTick) ? clipDragBounds.maxTick - maxEnd : Infinity
        const allowedTickDelta = Math.min(maxDelta, Math.max(deltaTicks, minDelta))
        const minPitch = Math.min(...ids.map(id => originals[id].pitch))
        const maxPitch = Math.max(...ids.map(id => originals[id].pitch))
        const allowedPitchDelta = Math.max(MIN_PITCH - minPitch, Math.min(MAX_PITCH - maxPitch, deltaPitch))
        const folded = foldedScalePitches()
        const foldedTargets = new Map<string, number>()
        if (folded) {
          const indices = ids.map(id => folded.indexOf(originals[id].pitch))
          if (indices.every(index => index >= 0)) {
            const minIndex = Math.min(...indices)
            const maxIndex = Math.max(...indices)
            const rowDelta = Math.max(-minIndex, Math.min(folded.length - 1 - maxIndex, -deltaPitch))
            ids.forEach((id, index) => foldedTargets.set(id, folded[indices[index] + rowDelta]))
          }
        }
        if (drag.noteId && originals[drag.noteId]) {
          const foldedPitch = foldedTargets.get(drag.noteId)
          audition(foldedPitch ?? originals[drag.noteId].pitch + allowedPitchDelta)
        }
        for (const id of ids) {
          const note = track.notes.find(n => n.id === id)
          if (note) {
            note.start_ticks = originals[id].start + allowedTickDelta
            note.pitch = foldedTargets.get(id) ?? originals[id].pitch + allowedPitchDelta
          }
        }
      }
      track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    }, true, true)
  }

  function hasActivePianoDrag() {
    return Boolean(
      pitchStrokeRef.current
      || pitchEraseRef.current
      || fixedStrokeRef.current
      || dragRef.current
      || pitchDragRef.current
      || modulationDragRef.current
      || vibratoGestureRef.current
      || pianoPhonemeDragRef.current
      || melismaGestureRef.current
      || vibratoMarqueeRef.current
      || anchorMarqueeRef.current,
    )
  }

  function onPointerUp(event: React.PointerEvent) {
    if (event.button === 2) {
      if (pitchEraseRef.current?.button === 2) {
        props.endTransaction()
        pitchEraseRef.current = null
        scheduleClearPitchReadout(1600)
      }
      if (!hasActivePianoDrag() && event.buttons === 0) {
        try {
          if (canvasRef.current?.hasPointerCapture?.(event.pointerId)) canvasRef.current.releasePointerCapture(event.pointerId)
        } catch {}
      }
      return
    }
    if (event.button !== 0) {
      if (!hasActivePianoDrag() && event.buttons === 0) {
        try {
          if (canvasRef.current?.hasPointerCapture?.(event.pointerId)) canvasRef.current.releasePointerCapture(event.pointerId)
        } catch {}
      }
      return
    }
    if (pianoPhonemeDragRef.current) {
      pianoPhonemeDragRef.current = null
      if (canvasRef.current) canvasRef.current.style.cursor = ''
      props.endTransaction()
      scheduleClearPitchReadout(1600)
      return
    }
    if (melismaGestureRef.current) {
      void finalizeMelismaGesture()
      return
    }
    if (pitchStrokeRef.current) {
      finalizePitchStrokeVoicing()
      props.endTransaction()
      pitchStrokeRef.current = null
      scheduleClearPitchReadout(1600)
    }
    if (fixedStrokeRef.current) {
      props.endTransaction()
      fixedStrokeRef.current = null
      fixedSourceF0Ref.current = null
      scheduleClearPitchReadout(1600)
    }
    if (pitchEraseRef.current?.button === 0) {
      props.endTransaction()
      pitchEraseRef.current = null
      scheduleClearPitchReadout(1600)
    }
    if (modulationDragRef.current) {
      props.endTransaction()
      modulationDragRef.current = null
      scheduleClearPitchReadout(1600)
    }
    if (vibratoMarqueeRef.current) {
      vibratoMarqueeRef.current = null
      setVibratoMarquee(null)
    }
    if (vibratoGestureRef.current) {
      props.endTransaction()
      vibratoGestureRef.current = null
      scheduleClearPitchReadout(1600)
    }
    if (anchorMarqueeRef.current) {
      anchorMarqueeRef.current = null
      setAnchorMarquee(null)
    }
    const pitchDrag = pitchDragRef.current
    if (pitchDrag) {
      const nextKeys: string[] = []
      mutateTrack(track => {
        const affected = new Set(pitchDrag.originals.map(item => item.noteId))
        for (const original of pitchDrag.originals) {
          const note = track.notes.find(item => item.id === original.noteId)
          const point = note?.pitch_curve[original.pointIndex]
          if (note && point) nextKeys.push(pitchAnchorKey(note.id, point))
        }
        for (const note of track.notes) {
          if (affected.has(note.id)) note.pitch_curve.sort((a, b) => a.offset_ms - b.offset_ms)
        }
      }, true)
      setSelectedPitchAnchors(nextKeys)
      props.endTransaction()
      pitchDragRef.current = null
      scheduleClearPitchReadout(1600)
    }
    const hadDrag = dragRef.current
    if (hadDrag?.mode === 'marquee') {
      const { x: upX, y: upY } = pointerPos(event)
      const moved = Math.hypot(upX - hadDrag.startX, upY - hadDrag.startY) > 4
      if (!moved && !event.shiftKey) emptyGridClickRef.current = { at: performance.now(), x: upX, y: upY }
    }
    const createdId = newlyCreatedNoteIdRef.current
    newlyCreatedNoteIdRef.current = null
    let createdNote: Note | null = null
    if (hadDrag && (hadDrag.mode === 'move' || hadDrag.mode === 'resize' || hadDrag.mode === 'resize-start' || hadDrag.mode === 'create')) {
      const priorityIds = new Set(Object.keys(hadDrag.originals || {}))
      if (hadDrag.noteId) priorityIds.add(hadDrag.noteId)
      mutateTrack(track => {
        resolveNoteOverlaps(track, priorityIds, hadDrag.clipId)
        if (createdId) createdNote = track.notes.find(n => n.id === createdId) || null
      }, true, true)
    }
    if (hadDrag && hadDrag.mode !== 'marquee') props.endTransaction()
    dragRef.current = null
    setMarquee(null)
    if (!hasActivePianoDrag() && event.buttons === 0) {
      if (canvasRef.current?.hasPointerCapture?.(event.pointerId)) {
        canvasRef.current.releasePointerCapture(event.pointerId)
      }
    }
    if (createdId && props.track) {
      const created = hadDrag && (hadDrag.mode === 'move' || hadDrag.mode === 'resize' || hadDrag.mode === 'resize-start' || hadDrag.mode === 'create')
        ? createdNote
        : (createdNote || editorNotes.find(note => note.id === createdId))
      if (created) {
        const rect = noteRect(created)
        setEditing({ note: created, x: rect.x + rect.w / 2, y: rect.y + rect.h / 2, value: created.lyric })
      }
    }
  }

  function cancelActiveCanvasDrags() {
    let shouldEndTransaction = false
    if (pianoPhonemeDragRef.current) {
      pianoPhonemeDragRef.current = null
      shouldEndTransaction = true
    }
    if (melismaGestureRef.current) {
      melismaGestureRef.current = null
      setMelismaDraft(null)
      shouldEndTransaction = true
    }
    if (pitchStrokeRef.current) {
      pitchStrokeRef.current = null
      shouldEndTransaction = true
    }
    if (fixedStrokeRef.current) {
      fixedStrokeRef.current = null
      fixedSourceF0Ref.current = null
      shouldEndTransaction = true
    }
    if (pitchEraseRef.current) {
      pitchEraseRef.current = null
      shouldEndTransaction = true
    }
    if (modulationDragRef.current) {
      modulationDragRef.current = null
      shouldEndTransaction = true
    }
    if (vibratoMarqueeRef.current) {
      vibratoMarqueeRef.current = null
      setVibratoMarquee(null)
    }
    if (vibratoGestureRef.current) {
      vibratoGestureRef.current = null
      shouldEndTransaction = true
    }
    if (anchorMarqueeRef.current) {
      anchorMarqueeRef.current = null
      setAnchorMarquee(null)
    }
    if (pitchDragRef.current) {
      pitchDragRef.current = null
      shouldEndTransaction = true
    }
    const hadDrag = dragRef.current
    if (hadDrag && hadDrag.mode !== 'marquee') shouldEndTransaction = true
    dragRef.current = null
    setMarquee(null)
    newlyCreatedNoteIdRef.current = null
    emptyGridClickRef.current = null
    if (shouldEndTransaction) (cancelTransactionRef.current ?? endTransactionRef.current)()
    if (canvasRef.current) canvasRef.current.style.cursor = ''
    updatePitchReadout(null)
  }
  cancelCanvasDragsRef.current = cancelActiveCanvasDrags

  // An ordinary pointer-up releases the capture too. Only a drag that is still running was interrupted;
  // cancelling after every click would forget the first half of a double-click.
  function onLostPointerCapture(event: React.PointerEvent) {
    if (hasActivePianoDrag()) onPointerCancel(event)
  }

  function onPointerCancel(event: React.PointerEvent) {
    cancelActiveCanvasDrags()
    try {
      if (canvasRef.current?.hasPointerCapture?.(event.pointerId)) {
        canvasRef.current.releasePointerCapture(event.pointerId)
      }
    } catch {
      // Ignore already-released pointer captures on cancel.
    }
  }

  function onDoubleClick(event: React.MouseEvent) {
    if (!props.track) return
    const { x, y } = pointerPos(event)
    const hit = hitNote(x, y)
    if (isTrackFrozen) {
      if (hit) notifyFrozenTrack()
      return
    }
    if (tool === 'pitch') {
      if (!hit) return
      if (vibratoTransactionOpenRef.current) closeVibratoEditor()
      if (anchorSessionRef.current && anchorSessionRef.current.noteId !== hit.id) endAnchorSession()
      if (!anchorSessionRef.current) {
        props.beginTransaction()
        anchorSessionRef.current = { noteId: hit.id }
        anchorProjectIdRef.current = props.project.id
      }
      selectOnly(hit.id)
      const existing = hitPitchPoint(x, y)
      if (!existing || existing.note.id !== hit.id) {
        const point = pitchPointAt(hit, x, y)
        mutateTrack(track => {
          const note = track.notes.find(item => item.id === hit.id)
          if (note) note.pitch_curve.push(point)
        }, true)
        setPitchReadout(`${point.offset_ms} ms, ${point.cents > 0 ? '+' : ''}${point.cents}¢`)
      }
      anchorMarqueeRef.current = null
      setAnchorMarquee(null)
      return
    }
    if (hit) setEditing({ note: hit, x, y, value: hit.lyric })
  }

  useEffect(() => {
    if (editing && props.track && !editorNotes.some(note => note.id === editing.note.id)) setEditing(null)
  }, [editing, props.track, editorNotes])

  useEffect(() => {
    if (phonemeEditor && props.track && !editorNotes.some(note => note.id === phonemeEditor.noteId)) setPhonemeEditor(null)
  }, [phonemeEditor, props.track, editorNotes])

  function commitLyric(advance: -1 | 0 | 1 = 0, fromBlur = false) {
    if (!editing) return
    if (isTrackFrozen) {
      setEditing(null)
      notifyFrozenTrack()
      return
    }
    const value = editing.value.trim()
    const languageProblem = props.track ? lyricLanguageProblem(value, editing.note.language || props.track.language) : ''
    if (languageProblem) {
      if (fromBlur) {
        setLyricEditError('')
        setEditing(null)
        showSplitError(languageProblem, 3200, languageProblem)
        return
      }
      setLyricEditError(languageProblem)
      return
    }
    const noteId = editing.note.id
    let nextNote: Note | null = null
    const folded = foldedScalePitches()
    const visibleOrdered = props.track
      ? [...editorNotes].filter(note => !folded || folded.includes(note.pitch)).sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      : []
    const startIndex = visibleOrdered.findIndex(note => note.id === noteId)
    if (advance && props.track && startIndex >= 0) {
      nextNote = visibleOrdered[startIndex + advance] || null
    }
    const currentLyric = editorNotes.find(note => note.id === noteId)?.lyric ?? ''
    const tokens = props.track ? batchLyricTokens(value, editing.note.language || props.track.language) : []
    const changed = tokens.length > 1
      ? tokens.slice(0, Math.max(0, visibleOrdered.length - startIndex)).some((token, index) => visibleOrdered[startIndex + index]?.lyric !== token)
      : value !== currentLyric
    let nextNoteValue = nextNote ? nextNote.lyric : ''
    if (changed && props.track) {
      const writeClipId = editing.note.clip_id || props.clipId
      props.beginTransaction()
      mutateTrack(track => {
        const scoped = writeClipId ? track.notes.filter(item => item.clip_id === writeClipId) : track.notes
        const mutableOrdered = [...scoped].filter(item => !folded || folded.includes(item.pitch)).sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        const mutableStart = mutableOrdered.findIndex(note => note.id === noteId)
        if (mutableStart < 0) return
        if (tokens.length > 1) {
          for (let index = 0; index < tokens.length && mutableStart + index < mutableOrdered.length; index++) {
            const written = tokens[index] === '_' ? '' : tokens[index]
            mutableOrdered[mutableStart + index].lyric = written
            mutableOrdered[mutableStart + index].phonemes = []
          }
        } else {
          const note = scoped.find(n => n.id === noteId)
          if (note) {
            note.lyric = value === '_' ? '' : value
            note.phonemes = []
          }
        }
      }, true)
      props.endTransaction()
      if (nextNote && tokens.length > 1) {
        const offset = advance
        if (offset >= 0 && offset < tokens.length) {
          nextNoteValue = tokens[offset] === '_' ? '' : tokens[offset]
        }
      }
    }
    setLyricEditError('')
    if (nextNote) {
      const rect = noteRect(nextNote)
      if (Number.isFinite(rect.y)) {
        setEditing({ note: nextNote, x: rect.x + rect.w / 2, y: rect.y + rect.h / 2, value: nextNoteValue })
      } else {
        setEditing(null)
      }
    } else {
      setEditing(null)
    }
  }

  function selectedNotes(): Note[] {
    if (!props.track) return []
    return editorNotes.filter(note => selectedSet.has(note.id)).sort((a, b) => a.start_ticks - b.start_ticks)
  }

  function batchTargetNotes(): Note[] {
    if (!props.track) return []
    const selected = selectedNotes()
    return (selected.length ? selected : [...editorNotes]).sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
  }

  function openLyricsPanel() {
    if (!props.track) return
    const targets = batchTargetNotes()
    if (!targets.length) return
    setBatchLyricEditor({
      value: targets.map(note => note.lyric || '_').join(' '),
      skipTenuto: false,
      fillRest: false,
    })
  }

  function lyricFillSlots(track: Track, skipTenuto: boolean, fillRest: boolean): Note[] {
    const scopedNotes = props.clipId ? track.notes.filter(note => note.clip_id === props.clipId) : track.notes
    const base = (selectedNoteIds.length ? scopedNotes.filter(note => selectedSet.has(note.id)) : [...scopedNotes])
      .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    const slots = base.filter(note => !(skipTenuto && note.lyric === '-'))
    if (fillRest && base.length) {
      const baseIds = new Set(base.map(note => note.id))
      const lastSelectedEnd = Math.max(...base.map(note => note.start_ticks + note.duration_ticks))
      const subsequent = scopedNotes
        .filter(note => !baseIds.has(note.id) && note.start_ticks >= lastSelectedEnd)
        .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      slots.push(...subsequent.filter(note => !(skipTenuto && note.lyric === '-')))
    }
    return slots
  }

  function applyBatchLyrics() {
    if (!batchLyricEditor || !props.track) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    const tokens = batchLyricTokens(batchLyricEditor.value, props.track.language)
    const slots = lyricFillSlots(props.track, batchLyricEditor.skipTenuto, batchLyricEditor.fillRest)
    if (!tokens.length || !slots.length) return
    if (lyricLanguageProblem(batchLyricEditor.value, props.track.language)) return
    flushPersistentTransactions()
    props.beginTransaction()
    mutateTrack(track => {
      const ordered = lyricFillSlots(track, batchLyricEditor.skipTenuto, batchLyricEditor.fillRest)
      for (let index = 0; index < Math.min(tokens.length, ordered.length); index++) {
        ordered[index].lyric = tokens[index] === '_' ? '' : tokens[index]
        ordered[index].phonemes = []
      }
    }, true)
    props.endTransaction()
    setBatchLyricEditor(null)
  }

  function persistPianoNoteClipboard(notes: Note[]) {
    safeStorageSet(PIANO_NOTE_CLIPBOARD_STORAGE_KEY, JSON.stringify(pianoClipboardPayload(notes)))
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(JSON.stringify(pianoClipboardPayload(notes))).catch(() => {})
    }
  }

  function copySelection() {
    const notes = selectedNotes()
    if (!notes.length) return
    clipboardRef.current = notes.map(cloneNote)
    persistPianoNoteClipboard(clipboardRef.current)
  }

  function insertClipboardNotes(clipboard: Note[], targetStart?: number) {
    if (!clipboard.length || !props.track) return false
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return false
    }
    flushPersistentTransactions()
    props.beginTransaction()
    const step = Math.max(1, Math.round(ppq / gridDivision))
    const minStart = Math.min(...clipboard.map(note => note.start_ticks))
    const anchor = targetStart ?? snap(props.playheadTicks, step)
    const delta = Math.max(anchor - minStart, -minStart)
    const newIds: string[] = []
    let survivingIds: string[] = []
    let switchedClipId: string | null = null
    mutateTrack(track => {
      const vocalClips = track.vocal_clips || []
      const enabledClips = vocalClips.filter(item => !item.disabled)
      const assignedClipIds = new Set<string | null>()
      for (const source of clipboard) {
        const note = cloneNote(source)
        note.id = `note_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
        note.start_ticks = source.start_ticks + delta
        const siblingOwner = enabledClips.find(
          c => c.id !== props.clipId && note.start_ticks >= c.start_ticks && note.start_ticks < c.start_ticks + c.duration_ticks,
        )
        const targetClipId: string | null = siblingOwner ? siblingOwner.id : (props.clipId || null)
        note.clip_id = targetClipId
        assignedClipIds.add(targetClipId)
        newIds.push(note.id)
        track.notes.push(note)
      }
      if (assignedClipIds.size === 1) {
        const soleClipId = Array.from(assignedClipIds)[0]
        if (soleClipId && soleClipId !== props.clipId) switchedClipId = soleClipId
      }
      track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      const priorityIds = new Set(newIds)
      for (const scopeClipId of assignedClipIds) {
        resolveNoteOverlaps(track, priorityIds, scopeClipId ?? '')
      }
      survivingIds = track.notes.filter(note => newIds.includes(note.id)).map(note => note.id)
    }, true)
    if (switchedClipId) props.onSelectVocalClip?.(switchedClipId)
    setSelectedNoteIds(survivingIds)
    props.endTransaction()
    return true
  }

  async function pasteClipboard(targetStart?: number, systemOverride?: { notes: Note[] | null; error: string }) {
    const reqProjectId = props.project.id
    const reqTrackId = props.track?.id || ''
    const reqSeq = ++pasteSeqRef.current
    const systemClipboard = systemOverride ?? await readSystemPianoNoteClipboard()
    if (pasteSeqRef.current !== reqSeq || activeTargetRef.current.projectId !== reqProjectId || activeTargetRef.current.trackId !== reqTrackId) return
    if (systemClipboard.error) {
      setSplitError(systemClipboard.error)
      return
    }
    const clipboard = systemClipboard.notes ?? clipboardRef.current
    if (!clipboard.length) {
      setSplitError(t('copy notes first'))
      return
    }
    if (insertClipboardNotes(clipboard, targetStart)) setSplitError(null)
  }

  function duplicateSelection() {
    const notes = selectedNotes()
    if (!notes.length) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    clipboardRef.current = notes.map(cloneNote)
    persistPianoNoteClipboard(clipboardRef.current)
    const end = Math.max(...notes.map(note => note.start_ticks + note.duration_ticks))
    insertClipboardNotes(clipboardRef.current, end)
  }

  async function finalizeMelismaGesture() {
    const gesture = melismaGestureRef.current
    if (!gesture || !props.track) return
    if (props.track.frozen) {
      melismaGestureRef.current = null
      setMelismaDraft(null)
      props.endTransaction()
      notifyFrozenTrack()
      return
    }
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqSeq = ++mutationSeqRef.current
    asyncTxSeqRef.current = reqSeq
    asyncTxProjectIdRef.current = reqProjectId
    const isStillCurrent = () =>
      mutationSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    melismaGestureRef.current = null
    setMelismaDraft(null)
    setSplitError(null)
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      const result = await api.insertMelisma(reqProjectId, reqTrackId, gesture.hostId, {
        start_ticks: Math.round(gesture.start),
        duration_ticks: Math.round(gesture.duration),
        pitch: gesture.pitch,
      })
      if (!isStillCurrent()) return
      if (result.project) props.onSyncServerSnapshot?.(result.project)
      props.updateProject(project => {
        if (project.id !== reqProjectId) return
        const track = project.tracks.find(item => item.id === reqTrackId)
        if (track) track.notes = result.notes
      }, true, true)
      setSelectedNoteIds([result.melisma.id])
      noteSelectionAnchorRef.current = result.melisma.id
    } catch (error) {
      if (!isStillCurrent()) return
      const raw = error instanceof Error ? error.message : String(error)
      const detail = raw.match(/"detail":"([^"]+)"/)?.[1] || raw.replace(/^\d+: /, '')
      showSplitError(detail.includes('sustained vowel') ? t('Melisma boundaries must land inside a sustained vowel') : detail, 3600)
    } finally {
      if (asyncTxSeqRef.current === reqSeq) {
        asyncTxSeqRef.current = null
        asyncTxProjectIdRef.current = null
        if (activeTargetRef.current.projectId === reqProjectId) props.endTransaction()
      }
    }
  }

  async function splitNoteAtTick(noteId: string, splitTicks: number) {
    if (!props.track) return
    if (props.track.frozen) {
      notifyFrozenTrack()
      return
    }
    const note = editorNotes.find(item => item.id === noteId)
    if (!note) return
    if (splitTicks <= note.start_ticks || splitTicks >= note.start_ticks + note.duration_ticks) {
      showSplitError(t('Split position must be inside the note'), 2400)
      return
    }
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqSeq = ++mutationSeqRef.current
    const isStillCurrent = () =>
      mutationSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    setSplitError(null)
    asyncTxSeqRef.current = reqSeq
    asyncTxProjectIdRef.current = reqProjectId
    props.beginTransaction()
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      const result = await api.splitNote(reqProjectId, reqTrackId, noteId, Math.round(splitTicks))
      if (!isStillCurrent()) return
      if (result.project) props.onSyncServerSnapshot?.(result.project)
      props.updateProject(project => {
        if (project.id !== reqProjectId) return
        const track = project.tracks.find(item => item.id === reqTrackId)
        if (!track) return
        track.notes = track.notes.filter(item => item.id !== noteId && item.id !== result.second.id)
        track.notes.push(result.first, result.second)
        track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      }, true, true)
      setSelectedNoteIds([result.first.id, result.second.id])
    } catch (error) {
      if (!isStillCurrent()) return
      const raw = error instanceof Error ? error.message : String(error)
      const detail = raw.match(/"detail":"([^"]+)"/)?.[1] || raw.replace(/^\d+: /, '')
      showSplitError(detail.includes('sustained vowel') ? t('Split must land inside a sustained vowel') : detail, 3200)
    } finally {
      if (asyncTxSeqRef.current === reqSeq) {
        asyncTxSeqRef.current = null
        asyncTxProjectIdRef.current = null
        if (activeTargetRef.current.projectId === reqProjectId) props.endTransaction()
      }
    }
  }

  async function mergeSelectedNotes() {
    if (!props.track || selectedNoteIds.length < 2) return
    if (props.track.frozen) {
      notifyFrozenTrack()
      return
    }
    flushPersistentTransactions()
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqNoteIds = [...selectedNoteIds]
    const reqSeq = ++mutationSeqRef.current
    const isStillCurrent = () =>
      mutationSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    setSplitError(null)
    asyncTxSeqRef.current = reqSeq
    asyncTxProjectIdRef.current = reqProjectId
    props.beginTransaction()
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      const merged = await api.mergeNotes(reqProjectId, reqTrackId, reqNoteIds)
      if (!isStillCurrent()) return
      try {
        const syncedProject = await api.getProject(reqProjectId)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(syncedProject)
      } catch (error) {
        // The merge already succeeded; the local update below still applies it.
        console.warn('Could not refresh the project after merging notes', error)
      }
      if (!isStillCurrent()) return
      props.updateProject(project => {
        if (project.id !== reqProjectId) return
        const track = project.tracks.find(item => item.id === reqTrackId)
        if (!track) return
        const removed = new Set(reqNoteIds)
        track.notes = track.notes.filter(item => !removed.has(item.id))
        track.notes.push(merged)
        track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      }, true, true)
      setSelectedNoteIds([merged.id])
    } catch (error) {
      if (!isStillCurrent()) return
      const raw = error instanceof Error ? error.message : String(error)
      const detail = raw.match(/"detail":"([^"]+)"/)?.[1] || raw.replace(/^\d+: /, '')
      showSplitError(detail, 3600)
    } finally {
      if (asyncTxSeqRef.current === reqSeq) {
        asyncTxSeqRef.current = null
        asyncTxProjectIdRef.current = null
        if (activeTargetRef.current.projectId === reqProjectId) props.endTransaction()
      }
    }
  }

  function splitSelectedAtPlayhead() {
    if (selectedNoteIds.length !== 1 || !props.track) return
    flushPersistentTransactions()
    const note = editorNotes.find(item => item.id === selectedNoteIds[0])
    if (!note) return
    void splitNoteAtTick(note.id, props.playheadTicks)
  }

  function selectedNoteContainsPlayhead() {
    if (selectedNoteIds.length !== 1 || !props.track) return false
    const note = editorNotes.find(item => item.id === selectedNoteIds[0])
    return !!note && props.playheadTicks > note.start_ticks && props.playheadTicks < note.start_ticks + note.duration_ticks
  }

  function deleteSelection() {
    if (!selectedNoteIds.length) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    flushPersistentTransactions()
    props.beginTransaction()
    mutateTrack(track => {
      track.notes = track.notes.filter(note => (props.clipId && note.clip_id !== props.clipId) || !selectedSet.has(note.id))
    }, true)
    setSelectedNoteIds([])
    props.endTransaction()
  }

  function setSelectedNoteLanguage(language: string) {
    if (!props.track || !selectedNoteIds.length) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    const effectiveLang = language || props.track.language
    const defaultPlaceholders = new Set(['啦', 'la', 'ら'])
    flushPersistentTransactions()
    props.beginTransaction()
    mutateTrack(track => {
      for (const note of track.notes) {
        if (props.clipId && note.clip_id !== props.clipId) continue
        if (!selectedSet.has(note.id)) continue
        note.language = language || null
        const trimmed = (note.lyric || '').trim()
        if (trimmed && (defaultPlaceholders.has(trimmed.toLowerCase()) || lyricLanguageProblem(trimmed, effectiveLang))) {
          note.lyric = defaultBeginnerLyric(effectiveLang)
        }
        note.phonemes = []
      }
    }, true)
    props.endTransaction()
  }

  const blankLyricCount = useMemo(
    () => (props.track?.type === 'vocal' ? countBlankLyrics(editorNotes) : 0),
    [props.track?.type, editorNotes],
  )

  function fillBlankLyrics() {
    if (!props.track || props.track.type !== 'vocal' || !blankLyricCount) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    flushPersistentTransactions()
    props.beginTransaction()
    mutateTrack(track => {
      const target = props.clipId ? track.notes.filter(item => item.clip_id === props.clipId) : track.notes
      fillBlankNoteLyrics(target, track.language)
    }, true)
    props.endTransaction()
  }

  function quantizeSelection() {
    if (!props.track) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    flushPersistentTransactions()
    const ids = selectedNoteIds.length ? selectedNoteIds : editorNotes.map(note => note.id)
    const step = Math.max(1, Math.round(ppq / gridDivision))
    props.beginTransaction()
    mutateTrack(track => {
      for (const note of track.notes) {
        if (props.clipId && note.clip_id !== props.clipId) continue
        if (!ids.includes(note.id)) continue
        note.start_ticks = snap(note.start_ticks, step)
        note.duration_ticks = Math.max(step, snap(note.duration_ticks, step))
      }
      track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      resolveNoteOverlaps(track, new Set(ids))
    }, true)
    props.endTransaction()
  }

  const wheelHandlerRef = useRef<(event: WheelEvent) => void>(() => {})
  wheelHandlerRef.current = (event: WheelEvent) => {
    event.preventDefault()
    if (event.ctrlKey || event.metaKey) {
      const factor = event.deltaY > 0 ? 0.9 : 1.1
      const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
      const current = { ...latestTimelineRef.current, scrollTicks: getLiveScrollTicks() }
      props.onTimelineChange(zoomTimelineAt(current, event.clientX - rect.left, KEY_WIDTH, factor, ppq))
    } else if (event.altKey) {
      const factor = event.deltaY > 0 ? 0.9 : 1.1
      setView(v => withClampedRowHeight(v, v.rowHeight * factor))
    } else if (event.shiftKey) {
      const folded = foldedScalePitches()
      if (folded) {
        setView(v => {
          const anchor = folded.find(pitch => pitch <= v.topPitch) || folded[folded.length - 1]
          const index = folded.indexOf(anchor)
          const next = Math.max(0, Math.min(folded.length - 1, index + (event.deltaY > 0 ? 2 : -2)))
          return { ...v, topPitch: folded[next] }
        })
      } else {
        userScrolledPitchRef.current = true
      setView(v => ({ ...v, topPitch: Math.max(minTopPitchFor(v.rowHeight), Math.min(MAX_PITCH, v.topPitch + (event.deltaY > 0 ? -2 : 2))) }))
      }
    } else {
      const modeScale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1
      const next = { ...latestTimelineRef.current, scrollTicks: Math.max(0, getLiveScrollTicks() + (event.deltaY * modeScale + event.deltaX * modeScale) * 2) }
      latestTimelineRef.current = next
      props.onTimelineChange(next, { sourceId: 'piano-roll' })
    }
  }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const listener = (event: WheelEvent) => wheelHandlerRef.current(event)
    canvas.addEventListener('wheel', listener, { passive: false })
    return () => canvas.removeEventListener('wheel', listener)
  }, [])


  function openVibratoEditor(x = 90, y = 80) {
    if (selectedNoteIds.length !== 1) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    const rect = wrapRef.current?.getBoundingClientRect()
    const width = rect?.width || 900
    const height = rect?.height || 420
    const editorWidth = 228
    const editorHeight = 265
    if (anchorSessionRef.current) endAnchorSession()
    if (!vibratoTransactionOpenRef.current) {
      props.beginTransaction()
      vibratoTransactionOpenRef.current = true
      vibratoProjectIdRef.current = props.project.id
    }
    setVibratoEditor({
      noteId: selectedNoteIds[0],
      x: Math.max(8, Math.min(x, Math.max(8, width - editorWidth - 8))),
      y: Math.max(8, Math.min(y, Math.max(8, height - editorHeight - 8))),
    })
    setMenu(null)
  }

  function closeVibratoEditor() {
    setVibratoEditor(null)
    if (vibratoTransactionOpenRef.current) {
      if (vibratoProjectIdRef.current === props.project.id) props.endTransaction()
      vibratoTransactionOpenRef.current = false
      vibratoProjectIdRef.current = null
    }
  }

  function updateVibrato(noteId: string, patch: Partial<NonNullable<Note['vibrato']>> | null) {
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    mutateTrack(track => {
      const note = track.notes.find(item => item.id === noteId)
      if (!note) return
      if (patch === null) {
        note.vibrato = null
      } else {
        note.vibrato = {
          start_ratio: 0.35,
          depth_cents: 35,
          frequency_hz: 5.2,
          phase: 0,
          attack_ratio: 0,
          release_ratio: 0,
          ...(note.vibrato || {}),
          ...patch,
        }
      }
    }, true)
  }

  async function loadPronunciationCandidates(noteId: string, lyric: string, language: string) {
    if (!pronunciationSelectionEligible(lyric, language)) return
    const reqProjectId = props.project.id
    const reqTrackId = props.track?.id || ''
    try {
      const response = await api.pronunciationCandidates(lyric.trim(), language)
      if (activeTargetRef.current.projectId !== reqProjectId || activeTargetRef.current.trackId !== reqTrackId) return
      setPhonemeEditor(current => current && current.noteId === noteId
        ? { ...current, candidates: response.candidates, candidatesLoading: false, candidatesError: undefined }
        : current)
    } catch (error) {
      if (activeTargetRef.current.projectId !== reqProjectId || activeTargetRef.current.trackId !== reqTrackId) return
      const message = error instanceof Error ? error.message : String(error)
      setPhonemeEditor(current => current && current.noteId === noteId
        ? { ...current, candidates: [], candidatesLoading: false, candidatesError: message }
        : current)
    }
  }

  function openPhonemeEditor(x = 100, y = 92) {
    if (selectedNoteIds.length !== 1 || !props.track) return
    const note = editorNotes.find(item => item.id === selectedNoteIds[0])
    if (!note) return
    const language = note.language || props.track.language
    const eligible = pronunciationSelectionEligible(note.lyric, language)
    const wrapWidth = wrapRef.current?.clientWidth || 900
    const wrapHeight = wrapRef.current?.clientHeight || 420
    const cssMaxHeight = Math.min(PHONEME_EDITOR_MAX_HEIGHT, Math.max(0, wrapHeight - 10))
    const maxX = Math.max(6, wrapWidth - PHONEME_EDITOR_WIDTH - 6)
    const maxY = Math.max(6, wrapHeight - cssMaxHeight - 6)
    setPhonemeEditor({
      noteId: note.id,
      x: Math.max(6, Math.min(x, maxX)),
      y: Math.max(6, Math.min(y, maxY)),
      value: note.phonemes.map(item => item.symbol).join(' '),
      candidates: [],
      candidatesLoading: eligible,
    })
    if (eligible) void loadPronunciationCandidates(note.id, note.lyric, language)
    setMenu(null)
  }

  function adoptServerNoteMutation(project: Project, serverProject: Project, trackId: string, expectedProjectId?: string) {
    if (expectedProjectId && (project.id !== expectedProjectId || serverProject.id !== expectedProjectId)) return
    const incoming = serverProject.tracks.find(item => item.id === trackId)
    const target = project.tracks.find(item => item.id === trackId)
    if (!incoming || !target) return
    target.notes = incoming.notes
    target.vocal_clips = incoming.vocal_clips
    if (incoming.automation) target.automation = incoming.automation
  }

  async function applyPronunciationCandidate(candidate: PronunciationCandidate) {
    if (!phonemeEditor || !props.track) return
    if (props.track.frozen) {
      setPhonemeEditor(current => current ? { ...current, error: frozenTrackMessage() } : current)
      return
    }
    flushPersistentTransactions()
    const noteId = phonemeEditor.noteId
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqSeq = ++mutationSeqRef.current
    const isStillCurrent = () =>
      mutationSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      if (props.project.id !== reqProjectId || props.track.id !== reqTrackId) return
      const result = await api.applyPronunciationOverride(props.project.id, props.track.id, noteId, candidate.syllable)
      if (!isStillCurrent()) return
      if (result.project) props.onSyncServerSnapshot?.(result.project)
      props.updateProject(project => adoptServerNoteMutation(project, result.project, reqTrackId, reqProjectId), false, true, `pronunciation:${noteId}:${candidate.token}`)
      setPhonemeEditor(current => current && current.noteId === noteId ? { ...current, value: candidate.token, error: undefined } : current)
    } catch (error) {
      if (!isStillCurrent()) return
      setPhonemeEditor(current => current ? { ...current, error: error instanceof Error ? error.message : String(error) } : current)
    }
  }

  async function applyPhonemeOverride() {
    if (!phonemeEditor || !props.track) return
    if (props.track.frozen) {
      setPhonemeEditor(current => current ? { ...current, error: frozenTrackMessage() } : current)
      return
    }
    flushPersistentTransactions()
    const note = editorNotes.find(item => item.id === phonemeEditor.noteId)
    if (!note) return
    const symbols = phonemeEditor.value.split(/\s+/).filter(Boolean)
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqSeq = ++mutationSeqRef.current
    const isStillCurrent = () =>
      mutationSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    try {
      const durationMs = noteDurationMs(note)
      const timed = await api.timePhonemes(symbols, durationMs)
      if (!isStillCurrent()) return
      if (props.onFlushSave && !(await props.onFlushSave())) {
        throw new Error(t('Failed to save pending project changes before applying phoneme override'))
      }
      if (!isStillCurrent()) return
      const candidate = JSON.parse(JSON.stringify(latestProjectRef.current)) as Project
      const candidateNote = candidate.tracks.find(item => item.id === reqTrackId)?.notes.find(item => item.id === note.id)
      if (!candidateNote) return
      candidateNote.phonemes = timed
      const saved = await api.saveProject(candidate)
      if (!isStillCurrent()) return
      props.onSyncServerSnapshot?.(saved)
      props.updateProject(project => {
        if (project.id !== reqProjectId) return
        const target = project.tracks.find(item => item.id === reqTrackId)?.notes.find(item => item.id === note.id)
        if (target) target.phonemes = timed
      }, false, true)
      setPhonemeEditor(null)
    } catch (error) {
      if (!isStillCurrent()) return
      const detail = formatRuntimeMessage(error instanceof Error ? error.message : String(error), locale)
      setPhonemeEditor(current => current ? { ...current, error: detail } : current)
    }
  }

  async function resetPhonemes() {
    if (!phonemeEditor || !props.track) return
    if (props.track.frozen) {
      setPhonemeEditor(current => current ? { ...current, error: frozenTrackMessage() } : current)
      return
    }
    flushPersistentTransactions()
    const noteId = phonemeEditor.noteId
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqSeq = ++mutationSeqRef.current
    const isStillCurrent = () =>
      mutationSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      const result = await api.resetPronunciationOverride(reqProjectId, reqTrackId, noteId)
      if (!isStillCurrent()) return
      if (result.project) props.onSyncServerSnapshot?.(result.project)
      props.updateProject(project => adoptServerNoteMutation(project, result.project, reqTrackId, reqProjectId), false, true, `pronunciation-reset:${noteId}`)
      setPhonemeEditor(null)
    } catch (error) {
      if (!isStillCurrent()) return
      setPhonemeEditor(current => current ? { ...current, error: error instanceof Error ? error.message : String(error) } : current)
    }
  }

  async function syncAiPhonemes() {
    if (!props.track || props.track.type !== 'vocal' || !editorNotes.length || syncingPhonemes) return
    if (props.track.frozen) {
      notifyFrozenTrack()
      return
    }
    flushPersistentTransactions()
    const track = props.track
    const reqProjectId = props.project.id
    const reqTrackId = track.id
    const reqSeq = ++syncPhonemeSeqRef.current
    const isStillCurrent = () =>
      syncPhonemeSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    setSyncingPhonemes(true)
    setSplitError(null)
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      const result = await api.applyPredictedPhonemes(reqProjectId, reqTrackId, {
        voicebank_id: track.diffsinger_voicebank_id || '',
        steps: Math.max(1, Math.min(200, Math.round(track.diffsinger_steps ?? 12))),
      })
      if (!isStillCurrent()) return
      if (result.project) props.onSyncServerSnapshot?.(result.project)
      props.updateProject(project => adoptServerNoteMutation(project, result.project, reqTrackId, reqProjectId), false, true, `sync-ai-phonemes:${reqTrackId}`)
      setPredictedF0(result.predicted)
      window.dispatchEvent(new CustomEvent('bdf-studio:predicted-f0-updated', {
        detail: { projectId: reqProjectId, trackId: reqTrackId, payload: result.predicted },
      }))
      setShowPhonemeStrip(true)
      safeStorageSet('bdf_studio_show_phoneme_strip', 'on')
      updatePitchReadout(t('Synced AI phoneme boundaries ({count} notes)', { count: result.updated_notes }), 2200)
    } catch (error) {
      if (!isStillCurrent()) return
      setSplitError(error instanceof Error ? error.message : String(error))
    } finally {
      if (syncPhonemeSeqRef.current === reqSeq) setSyncingPhonemes(false)
    }
  }

  async function bakeOrRecalcAiPitch(recalculate: boolean) {
    if (!props.track || props.track.type !== 'vocal' || !editorNotes.length || bakingAiPitch) return
    if (!recalculate && props.track.frozen) {
      notifyFrozenTrack()
      return
    }
    flushPersistentTransactions()
    const track = props.track
    const reqProjectId = props.project.id
    const reqTrackId = track.id
    const reqSeq = ++bakePitchSeqRef.current
    const isStillCurrent = () =>
      bakePitchSeqRef.current === reqSeq
      && activeTargetRef.current.projectId === reqProjectId
      && activeTargetRef.current.trackId === reqTrackId
    const selectedNotes = selectedNoteIds.length
      ? editorNotes.filter(note => selectedSet.has(note.id))
      : []
    const startTicks = selectedNotes.length ? Math.min(...selectedNotes.map(n => n.start_ticks)) : null
    const endTicks = selectedNotes.length ? Math.max(...selectedNotes.map(n => n.start_ticks + n.duration_ticks)) : null
    setBakingAiPitch(true)
    setSplitError(null)
    try {
      if (props.onFlushSave) {
        if (!(await props.onFlushSave())) return
      } else {
        const saved = await api.saveProject(props.project)
        if (!isStillCurrent()) return
        props.onSyncServerSnapshot?.(saved)
      }
      if (!isStillCurrent()) return
      if (recalculate) {
        const pred = await api.predictDiffSingerPitch(reqProjectId, reqTrackId, {
          voicebank_id: track.diffsinger_voicebank_id || '',
          steps: Math.max(1, Math.min(200, Math.round(track.diffsinger_steps ?? 12))),
          start_ticks: startTicks,
          end_ticks: endTicks,
        })
        if (!isStillCurrent()) return
        setPredictedF0(pred)
        window.dispatchEvent(new CustomEvent('bdf-studio:predicted-f0-updated', {
          detail: { projectId: reqProjectId, trackId: reqTrackId, payload: pred },
        }))
        setPitchReadout(
          startTicks !== null && endTicks !== null
            ? t('Recalculated selection AI pitch ({count} frames)', { count: pred.times.length })
            : t('AI pitch predicted ({count} frames)', { count: pred.times.length }),
        )
      } else {
        const result = await api.bakeDiffSingerPitch(reqProjectId, reqTrackId, {
          voicebank_id: track.diffsinger_voicebank_id || '',
          steps: Math.max(1, Math.min(200, Math.round(track.diffsinger_steps ?? 12))),
          start_ticks: startTicks,
          end_ticks: endTicks,
          recalculate: false,
        })
        if (!isStillCurrent()) return
        if (result.project) props.onSyncServerSnapshot?.(result.project)
        props.updateProject(
          project => adoptServerNoteMutation(project, result.project, reqTrackId, reqProjectId),
          false,
          true,
          `bake-ai-pitch:${reqTrackId}`,
        )
        setPitchReadout(t('Baked {count} editable AI pitch points', { count: result.baked_points }))
        if (api.predictedF0) {
          api.predictedF0(reqProjectId, reqTrackId, true)
            .then(curve => {
              if (!isStillCurrent() || !curve || !curve.times?.length) return
              setPredictedF0(curve)
              window.dispatchEvent(new CustomEvent('bdf-studio:predicted-f0-updated', {
                detail: { projectId: reqProjectId, trackId: reqTrackId, payload: curve },
              }))
            })
            .catch(() => {})
        }
      }
      scheduleClearPitchReadout(2400)
    } catch (error) {
      if (!isStillCurrent()) return
      setSplitError(error instanceof Error ? error.message : String(error))
    } finally {
      if (bakePitchSeqRef.current === reqSeq) setBakingAiPitch(false)
    }
  }

  function nudgeSelection(direction: 'left' | 'right' | 'up' | 'down', octave = false) {
    if (!props.track || !selectedNoteIds.length) return
    if (isTrackFrozen) {
      notifyFrozenTrack()
      return
    }
    const notes = editorNotes.filter(note => selectedSet.has(note.id))
    if (!notes.length) return
    flushPersistentTransactions()
    props.beginTransaction()
    if (direction === 'left' || direction === 'right') {
      const step = Math.max(1, Math.round(ppq / gridDivision))
      const rawDelta = direction === 'left' ? -step : step
      if (octave) {
        const maxShrink = Math.max(0, Math.min(...notes.map(note => note.duration_ticks - step)))
        const delta = Math.max(rawDelta, -maxShrink)
        if (delta === 0) {
          props.endTransaction()
          return
        }
        mutateTrack(track => {
          for (const note of track.notes) {
            if (props.clipId && note.clip_id !== props.clipId) continue
            if (selectedSet.has(note.id)) {
              const floor = delta < 0 ? Math.min(step, note.duration_ticks) : step
              note.duration_ticks = Math.max(floor, note.duration_ticks + delta)
            }
          }
          track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
          resolveNoteOverlaps(track, selectedSet)
        }, true)
      } else {
        const minStart = Math.min(...notes.map(note => note.start_ticks))
        const delta = Math.max(rawDelta, -minStart)
        mutateTrack(track => {
          for (const note of track.notes) {
            if (props.clipId && note.clip_id !== props.clipId) continue
            if (selectedSet.has(note.id)) note.start_ticks = Math.max(0, note.start_ticks + delta)
          }
          track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
          resolveNoteOverlaps(track, selectedSet)
        }, true)
      }
    } else {
      const rawDelta = (direction === 'up' ? 1 : -1) * (octave ? 12 : 1)
      const minPitch = Math.min(...notes.map(note => note.pitch))
      const maxPitch = Math.max(...notes.map(note => note.pitch))
      const delta = Math.max(MIN_PITCH - minPitch, Math.min(MAX_PITCH - maxPitch, rawDelta))
      const folded = foldedScalePitches()
      const foldedTargets = new Map<string, number>()
      if (folded && !octave) {
        const indices = notes.map(note => folded.indexOf(note.pitch))
        if (indices.every(index => index >= 0)) {
          const stepDirection = direction === 'up' ? -1 : 1
          const minIndex = Math.min(...indices)
          const maxIndex = Math.max(...indices)
          const rowDelta = stepDirection < 0
            ? Math.max(-minIndex, stepDirection)
            : Math.min(folded.length - 1 - maxIndex, stepDirection)
          notes.forEach((note, index) => foldedTargets.set(note.id, folded[indices[index] + rowDelta]))
        }
      }
      mutateTrack(track => {
        for (const note of track.notes) {
          if (props.clipId && note.clip_id !== props.clipId) continue
          if (selectedSet.has(note.id)) note.pitch = Math.max(MIN_PITCH, Math.min(MAX_PITCH, foldedTargets.get(note.id) ?? note.pitch + delta))
        }
        track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      }, true)
    }
    props.endTransaction()
  }

  function handleEditorKey(event: KeyboardEvent) {
    if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
    const target = event.target instanceof Element ? (event.target as HTMLElement) : null
    if (!target || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable || target.closest('[role="dialog"]')) return
    if (event.key !== 'Escape') {
      const focusedInside = Boolean(document.activeElement && shellRef.current?.contains(document.activeElement))
      const hoveringOtherPanel = Boolean(
        document.querySelector(
          '.arrangement-view:hover, .mixer-panel:hover, .track-list:hover, .tempo-lane:hover, .signature-lane:hover, .chord-lane:hover, .video-lane:hover, .general-midi-editor:hover, .automation-panel:hover',
        ),
      )
      if (hoveringOtherPanel && !focusedInside && !pianoHoverRef.current) return
    }
    if (!event.ctrlKey && !event.metaKey && !event.altKey && event.key.startsWith('Arrow')) {
      const direction = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' }[event.key] as 'left' | 'right' | 'up' | 'down' | undefined
      if (direction && selectedNoteIds.length) {
        event.preventDefault()
        flushPersistentTransactions()
        nudgeSelection(direction, event.shiftKey)
        return
      }
    }
    if (matchesShortcut(event, 'piano.merge-notes')) {
      event.preventDefault(); flushPersistentTransactions(); void mergeSelectedNotes(); return
    }
    if (matchesShortcut(event, 'piano.quantize')) {
      event.preventDefault(); flushPersistentTransactions(); quantizeSelection(); return
    }
    if (matchesShortcut(event, 'piano.select-all')) {
      event.preventDefault()
      setSelectedNoteIds(editorNotes.filter(note => pitchVisibleWhenFolded(note.pitch)).map(note => note.id))
      return
    }
    if (matchesShortcut(event, 'piano.split-at-playhead')) {
      event.preventDefault()
      flushPersistentTransactions()
      splitSelectedAtPlayhead()
      return
    }
    if (matchesShortcut(event, 'piano.lyrics-panel')) {
      event.preventDefault()
      openLyricsPanel()
      return
    }
    if (matchesShortcut(event, 'piano.copy')) {
      if (hasActiveTextSelection()) return
      event.preventDefault(); copySelection(); return
    }
    if (matchesShortcut(event, 'piano.duplicate')) {
      event.preventDefault(); flushPersistentTransactions(); duplicateSelection(); return
    }
    if (matchesShortcut(event, 'piano.open-phonemes')) {
      event.preventDefault()
      if (selectedNoteIds.length === 1) openPhonemeEditor()
      return
    }
    if (matchesShortcut(event, 'piano.tool-select')) { event.preventDefault(); setTool('select'); return }
    if (matchesShortcut(event, 'piano.tool-pencil')) { event.preventDefault(); setTool('pencil'); return }
    if (matchesShortcut(event, 'piano.tool-slicer')) { event.preventDefault(); setTool('slicer'); return }
    if (matchesShortcut(event, 'piano.tool-erase')) { event.preventDefault(); setTool('erase'); return }
    if (matchesShortcut(event, 'piano.tool-pitch')) { event.preventDefault(); setTool('pitch'); return }
    if (matchesShortcut(event, 'piano.tool-pitch-brush')) { event.preventDefault(); setTool('pitchBrush'); return }
    if (matchesShortcut(event, 'piano.tool-fixed-brush')) { event.preventDefault(); setTool('fixedBrush'); return }
    if (matchesShortcut(event, 'piano.tool-pitch-eraser')) { event.preventDefault(); setTool('pitchEraser'); return }
    if (matchesShortcut(event, 'piano.tool-vibrato')) { event.preventDefault(); setTool('vibrato'); return }
    if (matchesShortcut(event, 'piano.tool-modulation')) { event.preventDefault(); setTool('modulation'); return }
    if (event.key === 'Escape' && anchorSessionRef.current) {
      event.preventDefault()
      endAnchorSession()
      return
    }
    if (event.key === 'Escape' && vibratoTransactionOpenRef.current) {
      event.preventDefault()
      closeVibratoEditor()
      return
    }
    if (event.key === 'Escape' && selectedVibratoNoteIds.length) {
      event.preventDefault()
      setSelectedVibratoNoteIds([])
      return
    }
    if (matchesShortcut(event, 'piano.delete') && selectedVibratoNoteIds.length) {
      event.preventDefault()
      flushPersistentTransactions()
      deleteSelectedVibratos()
      return
    }
    if (matchesShortcut(event, 'piano.delete') && selectedPitchAnchors.length) {
      event.preventDefault()
      flushPersistentTransactions()
      deleteSelectedPitchAnchors()
      return
    }
    if (matchesShortcut(event, 'piano.delete') && selectedNoteIds.length) {
      event.preventDefault()
      event.stopImmediatePropagation()
      flushPersistentTransactions()
      deleteSelection()
    }
  }

  useEffect(() => {
    if (tool !== 'pitch') {
      endAnchorSession()
      setSelectedPitchAnchors([])
    }
    if (tool !== 'vibrato') setSelectedVibratoNoteIds([])
  }, [tool])

  const pasteHandlerRef = useRef<(event: ClipboardEvent) => void>(() => {})
  pasteHandlerRef.current = (event: ClipboardEvent) => {
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="dialog"]')) return
    const text = event.clipboardData?.getData('text/plain') || ''
    const marked = text.includes(PIANO_NOTE_SYSTEM_CLIPBOARD_KIND)
    const looksDeepJson = text.length > MAX_CLIPBOARD_JSON_DEPTH * 2 && /^\s*[[{]/.test(text) && exceedsJsonNestingDepth(text, MAX_CLIPBOARD_JSON_DEPTH)
    const hoveringOtherPastePanel = Boolean(
      document.querySelector(
        '.arrangement-view:hover, .tempo-lane:hover, .signature-lane:hover, .chord-lane:hover, .general-midi-editor:hover, .automation-panel:hover',
      ),
    )
    const pianoFocused = Boolean(shellRef.current?.contains(document.activeElement))
    if (hoveringOtherPastePanel && !pianoHoverRef.current) return
    if (!pianoHoverRef.current && !pianoFocused) return
    if (!marked && !looksDeepJson && !clipboardRef.current.length) return
    event.preventDefault()
    event.stopImmediatePropagation()
    flushPersistentTransactions()
    void pasteClipboard(undefined, parsePianoClipboardText(text))
  }

  useEffect(() => {
    const onPaste = (event: ClipboardEvent) => pasteHandlerRef.current(event)
    window.addEventListener('paste', onPaste, true)
    return () => window.removeEventListener('paste', onPaste, true)
  }, [])

  const cancelActiveCanvasDragsRef = useRef(cancelActiveCanvasDrags)
  cancelActiveCanvasDragsRef.current = cancelActiveCanvasDrags

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onWindowBlur = () => {
      cancelActiveCanvasDragsRef.current()
    }
    window.addEventListener('blur', onWindowBlur)
    return () => {
      window.removeEventListener('blur', onWindowBlur)
    }
  }, [])

  const editorKeyHandlerRef = useRef<(event: KeyboardEvent) => void>(() => {})
  editorKeyHandlerRef.current = handleEditorKey

  const endAnchorSessionRef = useRef<() => void>(() => {})
  endAnchorSessionRef.current = endAnchorSession

  useEffect(() => {
    const onExternalPointerDown = (event: PointerEvent) => {
      if (!anchorSessionRef.current) return
      const target = event.target as Node | null
      if (target && canvasRef.current?.contains(target)) return
      endAnchorSessionRef.current()
    }
    window.addEventListener('pointerdown', onExternalPointerDown, true)
    return () => window.removeEventListener('pointerdown', onExternalPointerDown, true)
  }, [])

  useEffect(() => {
    const listener = (event: KeyboardEvent) => editorKeyHandlerRef.current(event)
    window.addEventListener('keydown', listener)
    return () => window.removeEventListener('keydown', listener)
  }, [])

  function onContextMenu(event: React.MouseEvent) {
    event.preventDefault()
    if (tool === 'pitchBrush') return
    if (Date.now() < suppressAnchorContextMenuUntilRef.current) {
      suppressAnchorContextMenuUntilRef.current = 0
      return
    }
    if (tool === 'pitch' && anchorSessionRef.current) {
      endAnchorSession()
      return
    }
    const { x, y } = pointerPos(event)
    const hit = hitNote(x, y)
    if (hit && !selectedSet.has(hit.id)) selectOnly(hit.id)
    const wrapRect = wrapRef.current?.getBoundingClientRect()
    const maxMenuW = 168
    const maxMenuH = 260
    const clampedX = wrapRect ? Math.max(8, Math.min(x, Math.max(8, wrapRect.width - maxMenuW))) : x
    const clampedY = wrapRect ? Math.max(8, Math.min(y, Math.max(8, wrapRect.height - maxMenuH))) : y
    setMenu({ x: clampedX, y: clampedY, noteId: hit?.id, splitTicks: hit ? Math.round(tickForX(x)) : undefined })
  }

  function menuAction(action: () => void) {
    action()
    setMenu(null)
  }

  return (
    <div ref={shellRef} className="piano-roll-shell" onPointerEnter={() => { pianoHoverRef.current = true }} onPointerLeave={() => { pianoHoverRef.current = false }}>
      <div className="editor-toolbar">
        {props.headerPrefix && (
          <div className="v2-toolbar-prefix">
            {props.headerPrefix}
            <span className="v2-toolbar-sep" aria-hidden="true" />
          </div>
        )}
        {props.vocalStatusControl}
        <div className="editor-toolbar-controls v2-toolbar-selects">
          <label className="v2-toolbar-select-label"><span className="v2-sr-label">{t('Grid')}</span>
            <DawSelect
              compact
              value={(props.timeline.gridMode ?? 'fixed') === 'fixed' ? String(gridDivision) : (props.timeline.gridMode ?? 'fixed')}
              onChange={value => {
                if (value === 'off' || value.startsWith('auto-')) {
                  safeStorageSet('bdf_studio_grid_mode', value)
                  props.onTimelineChange({ ...props.timeline, gridMode: value as GridSnapMode })
                } else {
                  const division = Number(value)
                  safeStorageSet('bdf_studio_grid_mode', 'fixed')
                  safeStorageSet('bdf_studio_grid_division', String(division))
                  props.onTimelineChange({ ...props.timeline, gridMode: 'fixed', gridDivision: division })
                }
              }}
              options={[
                { value: 'auto-narrow', label: t('Auto-Narrow') },
                { value: 'auto-medium', label: t('Auto-Medium') },
                { value: 'auto-wide', label: t('Auto-Wide') },
                { value: 'off', label: t('Snap off') },
                ...Array.from({ length: 16 }, (_, index) => ({ value: String(index + 1), label: t('{count} Cell/Beat', { count: index + 1 }) })),
              ]}
            />
          </label>
          <label className="v2-toolbar-select-label"><span className="v2-sr-label">{t('Lang')}</span>
            <DawSelect
              compact
              disabled={!selectedNoteIds.length || isTrackFrozen}
              value={selectedNoteIds.length === 1 ? (editorNotes.find(note => note.id === selectedNoteIds[0])?.language || '') : ''}
              onChange={value => setSelectedNoteLanguage(value)}
              title={isTrackFrozen ? frozenTrackMessage() : t('Per-note lyric language; blank inherits the track language')}
              options={[
                { value: '', label: t('Track Lang') },
                { value: 'zh', label: t('Mandarin') },
                { value: 'en', label: t('English') },
                { value: 'yue', label: t('Cantonese') },
                { value: 'ja', label: t('Japanese') },
              ]}
            />
          </label>
        </div>
        <span className="v2-toolbar-sep" aria-hidden="true" />
        <div className="tool-group">
          <button className={tool === 'select' ? 'tool active' : 'tool'} onClick={() => setTool('select')} title={shortcutTitle('Note Mover (V); select/move', 'piano.tool-select', 'V')}><MousePointer2 size={12} aria-hidden="true" /></button>
          <button className={tool === 'pencil' ? 'tool active' : 'tool'} onClick={() => setTool('pencil')} title={shortcutTitle('Note Brush (B); drag to draw, hold Ctrl/⌘ for off-grid editing', 'piano.tool-pencil', 'B')}><Pencil size={12} aria-hidden="true" /></button>
          <button className={tool === 'slicer' ? 'tool active' : 'tool'} onClick={() => setTool('slicer')} title={shortcutTitle('Note Slicer (X); click inside a note to split at the grid, hold Ctrl/⌘ to split off-grid', 'piano.tool-slicer', 'X')}><Scissors size={12} aria-hidden="true" /><span>{t('Slice')}</span></button>
          <button className={tool === 'erase' ? 'tool active' : 'tool'} onClick={() => setTool('erase')} title={shortcutTitle('Eraser (E)', 'piano.tool-erase', 'E')}><Eraser size={12} aria-hidden="true" /></button>
          <span className="v2-toolbar-sep" aria-hidden="true" />
          <button className={tool === 'pitchBrush' ? 'tool active' : 'tool'} onClick={() => setTool('pitchBrush')} title={shortcutTitle('Freehand user-pitch brush (1); left-drag draws voiced pitch, Alt draws dashed voiceless pitch, voiceless consonants default dashed, Shift+Alt forces voiced, right-drag erases', 'piano.tool-pitch-brush', '1')}><Paintbrush size={12} aria-hidden="true" /><span>{t('Pitch')}</span></button>
          <button className={tool === 'fixedBrush' ? 'tool active' : 'tool'} onClick={() => setTool('fixedBrush')} title={shortcutTitle('Fixed brush (2); lock fresh rendered pitch when available, otherwise the deterministic target pitch, as user pitch', 'piano.tool-fixed-brush', '2')}><Lock size={12} aria-hidden="true" /><span>{t('Fixed')}</span></button>
          <button className={tool === 'pitchEraser' ? 'tool active tool-pitch-eraser' : 'tool tool-pitch-eraser'} onClick={() => setTool('pitchEraser')} title={shortcutTitle('Pitch eraser (3); drag to erase user-pitch automation and per-note anchors while preserving outside automation', 'piano.tool-pitch-eraser', '3')}><Eraser size={12} aria-hidden="true" /><span className="tool-pitch-eraser-badge">{t('Erase Pitch')}</span></button>
          <button className={tool === 'vibrato' ? 'tool active' : 'tool'} onClick={() => setTool('vibrato')} title={shortcutTitle('Vibrato tool (4); drag right-to-left on a note to reshape vibrato, drag blank space to marquee-select vibratos, Delete removes selected vibratos', 'piano.tool-vibrato', '4')}><VibratoIcon size={12} aria-hidden="true" /><span>{t('Vib')}</span></button>
          <button className={tool === 'modulation' ? 'tool active' : 'tool'} onClick={() => setTool('modulation')} title={shortcutTitle('Pitch modulation (5); drag vertically on a note: down flattens deterministic vibrato, up amplifies it', 'piano.tool-modulation', '5')}><SlidersVertical size={12} aria-hidden="true" /><span>{t('Mod')}</span></button>
          <button className={tool === 'pitch' ? 'tool active' : 'tool'} onClick={() => setTool('pitch')} title={shortcutTitle('Per-note pitch anchors (P); double-click starts a curve, clicks append, right-click/Escape ends, marquee selects, Alt+click deletes', 'piano.tool-pitch', 'P')}><PitchCurveIcon size={12} aria-hidden="true" /><span>{t('Anchor')}</span></button>
        </div>
        <div className="v2-toolbar-right">
          {selectedNoteIds.length ? <div className="selection-count">{t('{count} selected', { count: selectedNoteIds.length })}</div> : <div className="selection-count" />}
          {pitchReadout ? <div className="pitch-readout">{pitchReadout}</div> : null}
          {props.track?.type === 'vocal' && blankLyricCount > 0 && (
            <button
              type="button"
              className="tool v2-ghost-text-btn"
              disabled={isTrackFrozen}
              onClick={fillBlankLyrics}
              title={isTrackFrozen ? frozenTrackMessage() : t('Fill blank note lyrics with a singable starter syllable')}
            >
              {t('Fill lyrics ({count})', { count: blankLyricCount })}
            </button>
          )}
          {props.track?.type === 'vocal' && (
            <>
              <button
                type="button"
                className={`tool v2-pill-toggle-btn ${showPhonemeStrip ? 'active' : ''}`}
                aria-pressed={showPhonemeStrip}
                onClick={() => {
                  const next = !showPhonemeStrip
                  setShowPhonemeStrip(next)
                  safeStorageSet('bdf_studio_show_phoneme_strip', next ? 'on' : 'off')
                }}
                title={t('Toggle inline phoneme timing strip below vocal notes')}
              >
                {t('Show Phonemes')}
              </button>
              <span className="v2-toolbar-sep" aria-hidden="true" />
              <div className="v2-action-btn-group">
                <button
                  type="button"
                  className="tool v2-action-btn"
                  disabled={!editorNotes.length || syncingPhonemes}
                  onClick={() => void syncAiPhonemes()}
                  title={t('Populate per-phoneme boundaries from DiffSinger duration predictor')}
                >
                  {syncingPhonemes ? t('Syncing…') : t('Sync AI Phonemes')}
                </button>
                <button
                  type="button"
                  className="tool v2-action-btn"
                  disabled={!editorNotes.length || bakingAiPitch}
                  onClick={() => void bakeOrRecalcAiPitch(false)}
                  title={t('Bake DiffSinger AI pitch into editable pitch curve points (scoped to selected notes if any)')}
                >
                  {bakingAiPitch ? t('Baking…') : t('Bake AI Pitch')}
                </button>
                <button
                  type="button"
                  className="tool v2-action-btn"
                  disabled={!editorNotes.length || bakingAiPitch}
                  onClick={() => void bakeOrRecalcAiPitch(true)}
                  title={selectedNoteIds.length ? t('Recalculate DiffSinger AI pitch preview for selected notes') : t('Recalculate DiffSinger AI pitch preview for full track')}
                >
                  {t('AI Pitch')}
                </button>
              </div>
            </>
          )}
          <button className="tool v2-action-btn" onClick={openLyricsPanel} disabled={!editorNotes.length} title={`${t('Lyrics…')} (${formatPlatformChord(shortcutBindings('piano.lyrics-panel')[0] || 'Mod+E')})`}>{t('Lyrics…')}</button>
          <div ref={actionsWrapRef} className="v2-editor-actions-wrap">
            <button
              type="button"
              className={`tool v2-actions-trigger ${actionsMenuOpen ? 'active' : ''}`}
              aria-label={t('Clip editor actions')}
              aria-expanded={actionsMenuOpen}
              title={t('More edit actions')}
              onClick={() => {
                setActionsMenuOpen(open => {
                  const next = !open
                  if (next && actionsWrapRef.current) {
                    const rect = actionsWrapRef.current.getBoundingClientRect()
                    const cssZoom = getCssZoom()
                    const viewW = window.innerWidth / cssZoom
                    const viewH = window.innerHeight / cssZoom
                    const popW = 236
                    const popH = 290
                    const left = Math.max(8, Math.min(viewW - popW - 8, rect.right / cssZoom - popW))
                    const top = rect.bottom / cssZoom + 6 + popH <= viewH
                      ? rect.bottom / cssZoom + 6
                      : Math.max(8, rect.top / cssZoom - popH - 6)
                    setActionsPopoverPos({ top, left })
                  }
                  return next
                })
              }}
            >
              <MoreHorizontal size={13} aria-hidden="true" />
            </button>
            {actionsMenuOpen && typeof document !== 'undefined' && createPortal(
              <div
                ref={actionsPopoverRef}
                className="v2-editor-actions-popover v2-single-col-popover"
                role="menu"
                style={actionsPopoverPos ? { position: 'fixed', top: actionsPopoverPos.top, left: actionsPopoverPos.left, right: 'auto' } : undefined}
                onClick={event => event.stopPropagation()}
              >
                <div className="v2-actions-list">
                  <button type="button" role="menuitem" onClick={() => { copySelection(); setActionsMenuOpen(false) }} disabled={!selectedNoteIds.length}><span>{t('Copy')}</span><span className="shortcut-hint">{formatPlatformChord(shortcutBindings('piano.copy')[0] || 'Mod+C')}</span></button>
                  <button type="button" role="menuitem" onClick={() => { pasteClipboard(); setActionsMenuOpen(false) }}><span>{t('Paste')}</span><span className="shortcut-hint">{formatPlatformChord('Mod+V')}</span></button>
                  <button type="button" role="menuitem" onClick={() => { duplicateSelection(); setActionsMenuOpen(false) }} disabled={!selectedNoteIds.length}><span>{t('Duplicate')}</span><span className="shortcut-hint">{formatPlatformChord(shortcutBindings('piano.duplicate')[0] || 'Mod+D')}</span></button>
                  <div className="context-menu-sep" aria-hidden="true" />
                  <button type="button" role="menuitem" onClick={() => { quantizeSelection(); setActionsMenuOpen(false) }}><span>{t('Quantize')}</span><span className="shortcut-hint">{formatPlatformChord(shortcutBindings('piano.quantize')[0] || 'Mod+U')}</span></button>
                  <button type="button" role="menuitem" onClick={() => { splitSelectedAtPlayhead(); setActionsMenuOpen(false) }} disabled={!selectedNoteContainsPlayhead()}><span>{t('Split note')}</span><span className="shortcut-hint">{formatPlatformChord(shortcutBindings('piano.split-at-playhead')[0] || 'Mod+Shift+E')}</span></button>
                  <button type="button" role="menuitem" onClick={() => { void mergeSelectedNotes(); setActionsMenuOpen(false) }} disabled={selectedNoteIds.length < 2}><span>{t('Merge notes')}</span><span className="shortcut-hint">{formatPlatformChord(shortcutBindings('piano.merge-notes')[0] || 'Mod+J')}</span></button>
                  <button type="button" role="menuitem" onClick={() => { openVibratoEditor(); setActionsMenuOpen(false) }} disabled={selectedNoteIds.length !== 1}><span>{t('Vibrato…')}</span></button>
                </div>
                <div className="context-menu-sep" aria-hidden="true" />
                <div className="v2-actions-zoom-group">
                  <label className="v2-actions-zoom-row">
                    <span>{t('Horizontal zoom')}</span>
                    <DawSlider
                      ariaLabel={t('Horizontal zoom')}
                      min={28}
                      max={360}
                      step={4}
                      defaultValue={110}
                      value={props.timeline.pxPerBeat}
                      showValue={false}
                      onChange={value => props.onTimelineChange({ ...props.timeline, pxPerBeat: value })}
                    />
                  </label>
                  <label className="v2-actions-zoom-row">
                    <span>{t('Row height')}</span>
                    <DawSlider
                      ariaLabel={t('Row height')}
                      min={10}
                      max={28}
                      step={1}
                      defaultValue={17}
                      value={view.rowHeight}
                      showValue={false}
                      onChange={value => setView(v => withClampedRowHeight(v, value))}
                    />
                  </label>
                </div>
                {props.track?.type === 'vocal' && (
                  <>
                    <div className="context-menu-sep" aria-hidden="true" />
                    <div className="v2-actions-checkbox-row">
                      <DawCheckbox
                        checked={autoFillLyric}
                        onChange={checked => {
                          setAutoFillLyric(checked)
                          safeStorageSet('bdf_studio_auto_fill_lyric', checked ? 'on' : 'off')
                        }}
                        label={t('Auto-fill lyric on new notes')}
                      />
                    </div>
                  </>
                )}
              </div>,
              document.body,
            )}
          </div>
          {props.headerSuffix}
        </div>
      </div>
      <div className="piano-roll-wrap" ref={wrapRef} tabIndex={0}>
        {splitError && <div className="split-error">{formatRuntimeMessage(splitError, locale)}</div>}
        <AuditionKeyToggle enabled={auditionEnabled} onToggle={toggleAudition} />
        <ScaleKeyControls
          enabled={scaleBackgroundEnabled}
          mode={scaleMode}
          root={scaleRoot}
          scaleType={scaleType}
          onToggleEnabled={() => {
            const next = !scaleBackgroundEnabled
            setScaleBackgroundEnabled(next)
            safeStorageSet('bdf_studio_scale_background', next ? 'on' : 'off')
          }}
          onModeChange={value => {
            setScaleMode(value)
            setScaleBackgroundEnabled(true)
            safeStorageSet('bdf_studio_scale_mode', value)
            safeStorageSet('bdf_studio_scale_background', 'on')
          }}
          onRootChange={value => {
            setScaleRoot(value)
            safeStorageSet('bdf_studio_scale_root', String(value))
            props.updateProject(proj => { setProjectKeySignature(proj, value, scaleType) }, false)
          }}
          onScaleTypeChange={value => {
            setScaleType(value)
            safeStorageSet('bdf_studio_scale_type', value)
            props.updateProject(proj => { setProjectKeySignature(proj, scaleRoot, value) }, false)
          }}
          foldEnabled={scaleFoldEnabled}
          foldDisabled={scaleMode === 'chord' && !foldedPitchClasses}
          foldDisabledTitle={t('No chord tones in the visible range; scroll to a chord clip or add one before folding')}
          onToggleFold={() => {
            const next = !scaleFoldEnabled
            setScaleFoldEnabled(next)
            setScaleBackgroundEnabled(true)
            safeStorageSet('bdf_studio_scale_fold', next ? 'on' : 'off')
            safeStorageSet('bdf_studio_scale_background', 'on')
          }}
        />
        <canvas
          ref={canvasRef}
          className="piano-roll-canvas"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerCancel}
          onLostPointerCapture={onLostPointerCapture}
          onDoubleClick={onDoubleClick}
          onContextMenu={onContextMenu}
        />
        <canvas ref={keyboardCanvasRef} className="piano-roll-keyboard-canvas" aria-hidden="true" />
        {props.track?.type === 'vocal' && editorNotes.length === 0 && siblingClipNotes.length === 0 && (
          <div className="v2-empty-roll-hint" aria-hidden="true">
            <span>{t('Draw notes on the grid (B or double-click), click notes to type lyrics, then press Space to preview right away')}</span>
          </div>
        )}
        {(() => {
          const px = xForTick(props.playheadTicks)
          return <div ref={playheadOverlayRef} className="piano-playhead-overlay" style={{ transform: `translateX(${px}px)`, display: px >= KEY_WIDTH ? undefined : 'none' }} aria-hidden="true" />
        })()}
        {menu && (
          <div ref={pianoMenuRef} className="piano-context-menu" style={{ left: menu.x, top: menu.y }}>
            <button disabled={!menu.noteId || menu.splitTicks === undefined} onClick={() => menuAction(() => { if (menu.noteId && menu.splitTicks !== undefined) void splitNoteAtTick(menu.noteId, menu.splitTicks) })}>{t('Split here')}</button>
            <button disabled={!selectedNoteContainsPlayhead()} onClick={() => menuAction(splitSelectedAtPlayhead)}>{t('Split at playhead')}</button>
            <button disabled={!selectedNoteIds.length} onClick={() => menuAction(copySelection)}>{t('Copy')}</button>
            <button title={t('Paste at playhead; validates system clipboard first and loudly reports an empty/invalid clipboard')} onClick={() => menuAction(() => pasteClipboard())}>{t('Paste at playhead')}</button>
            <button disabled={!selectedNoteIds.length} onClick={() => menuAction(duplicateSelection)}>{t('Duplicate')}</button>
            <button disabled={!selectedNoteIds.length} onClick={() => menuAction(quantizeSelection)}>{t('Quantize')}</button>
            <button disabled={selectedNoteIds.length < 2} onClick={() => menuAction(() => void mergeSelectedNotes())}>{t('Merge contiguous')}</button>
            <button disabled={selectedNoteIds.length !== 1} onClick={() => openVibratoEditor(menu.x + 8, menu.y + 8)}>{t('Vibrato…')}</button>
            <button disabled={selectedNoteIds.length !== 1} title={`${t('Phonemes…')} — ${bindingHint('piano.open-phonemes')}`} onClick={() => openPhonemeEditor(menu.x + 8, menu.y + 8)}>{t('Phonemes…')}</button>
            <button disabled={!editorNotes.length} onClick={() => menuAction(openLyricsPanel)}>{t('Edit lyrics…')}</button>
            <button disabled={!selectedNoteIds.length} className="danger" onClick={() => menuAction(deleteSelection)}>{t('Delete')}</button>
          </div>
        )}
        {batchLyricEditor && props.track && (() => {
          const tokens = batchLyricTokens(batchLyricEditor.value, props.track.language)
          const slots = lyricFillSlots(props.track, batchLyricEditor.skipTenuto, batchLyricEditor.fillRest)
          const fillable = Math.min(tokens.length, slots.length)
          const discarded = Math.max(0, tokens.length - slots.length)
          const unsupportedJapanese = ['mixed', 'multilingual', 'zh-en', 'en-zh'].includes(props.track.language.toLowerCase()) && /[\u3040-\u30ff]/u.test(batchLyricEditor.value)
          const languageProblem = lyricLanguageProblem(batchLyricEditor.value, props.track.language)
          return (
            <div ref={batchLyricEditorRef} className="batch-lyric-editor" onClick={event => event.stopPropagation()}>
              <div className="vibrato-header"><strong>{t('Lyrics panel')}</strong><button aria-label={t('Close lyrics panel')} onClick={() => setBatchLyricEditor(null)}><X size={13} aria-hidden="true" /></button></div>
              <textarea
                autoFocus
                value={batchLyricEditor.value}
                placeholder={props.track.language.toLowerCase().startsWith('en') ? t('Type words separated by spaces; use - for melisma continuations and _ for an empty lyric') : ['ja', 'jp', 'japanese'].includes(props.track.language.toLowerCase()) ? t('Enter Hiragana, Katakana, or space-separated Romaji; use - for melisma and _ for empty lyric') : t('Enter lyrics; each CJK character maps to the next note, - extends the note, _ leaves a blank lyric')}
                onChange={event => setBatchLyricEditor({ ...batchLyricEditor, value: event.target.value })}
                onKeyDown={event => {
                  if (isImeComposing(event)) return
                  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') applyBatchLyrics()
                  if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setBatchLyricEditor(null) }
                }}
              />
              <DawCheckbox
                className="lyrics-panel-option"
                checked={batchLyricEditor.skipTenuto}
                onChange={checked => setBatchLyricEditor({ ...batchLyricEditor, skipTenuto: checked })}
                label={<>{t('Skip Tenuto')} <span>{t('do not fill existing melismatic - notes')}</span></>}
              />
              <DawCheckbox
                className="lyrics-panel-option"
                checked={batchLyricEditor.fillRest}
                onChange={checked => setBatchLyricEditor({ ...batchLyricEditor, fillRest: checked })}
                label={<>{t('Fill the Rest Lyrics')} <span>{t('continue excess syllables onto subsequent notes')}</span></>}
              />
              <div className="batch-lyric-count">{t('{tokens} syllables → {fillable} of {slots} fill slots ({scope} scope)', { tokens: tokens.length, fillable, slots: slots.length, scope: selectedNoteIds.length ? t('selected') : t('track') })}</div>
              {(languageProblem || unsupportedJapanese) && <div className="batch-lyric-warning">{languageProblem || t('Japanese script is not supported in Mixed Mandarin/English mode; use Mandarin or English lyric units.')}</div>}
              {discarded > 0 && <div className="batch-lyric-warning">{batchLyricEditor.fillRest ? (discarded === 1 ? t('{count} excess syllable will be discarded because no further notes are available.', { count: discarded }) : t('{count} excess syllables will be discarded because no further notes are available.', { count: discarded })) : (discarded === 1 ? t('{count} excess syllable will be discarded; enable Fill the Rest Lyrics to continue onto subsequent notes.', { count: discarded }) : t('{count} excess syllables will be discarded; enable Fill the Rest Lyrics to continue onto subsequent notes.', { count: discarded }))}</div>}
              <div className="phoneme-actions">
                <button disabled={!tokens.length || !slots.length || unsupportedJapanese || Boolean(languageProblem)} title={languageProblem || (unsupportedJapanese ? t('Japanese script is not supported in mixed mode') : '')} onClick={applyBatchLyrics}>{t('Apply Ctrl+Enter')}</button>
                <button onClick={() => setBatchLyricEditor(null)}>{t('Cancel')}</button>
              </div>
            </div>
          )
        })()}
        {editing && (
          <input
            className="lyric-editor"
            style={{ left: editing.x + 2, top: editing.y + 2 }}
            autoFocus
            value={editing.value}
            onChange={e => { setLyricEditError(''); setEditing({ ...editing, value: e.target.value }) }}
            onBlur={() => { if (skipLyricBlurCommitRef.current) return; commitLyric(0, true) }}
            onKeyDown={e => {
              if (isImeComposing(e)) return
              if (e.key === '?' || (e.shiftKey && e.key === '/')) {
                e.preventDefault()
                return
              }
              if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); commitLyric() }
              if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setLyricEditError(''); setEditing(null) }
              if (e.key === 'Tab') { e.preventDefault(); scheduleResetSkipLyricBlur(); commitLyric(e.shiftKey ? -1 : 1) }
            }}
          />
        )}
        {editing && lyricEditError && (
          <div className="batch-lyric-warning lyric-edit-error" style={{ left: editing.x + 2, top: editing.y + 28 }}>{lyricEditError}</div>
        )}
        {phonemeEditor && (
          <div ref={phonemeEditorRef} className="phoneme-editor" style={{ left: phonemeEditor.x, top: phonemeEditor.y }}>
            <div className="vibrato-header"><strong>{t('Manual phonemes')}</strong><button aria-label={t('Close phoneme editor')} onClick={() => setPhonemeEditor(null)}><X size={13} aria-hidden="true" /></button></div>
            {(phonemeEditor.candidatesLoading || Boolean(phonemeEditor.candidates?.length) || phonemeEditor.candidatesError) && (
              <div className="pronunciation-panel" data-testid="pronunciation-candidates" title={t('Real pypinyin/rime-cantonese dictionary readings. Enabled choices exist in the SoulX phoneset and write exact syllable overrides.')}>
                <div className="pronunciation-title">{t('Dictionary pronunciations')}</div>
                {phonemeEditor.candidatesLoading && <div className="pronunciation-status">{t('Loading dictionary readings…')}</div>}
                {!phonemeEditor.candidatesLoading && phonemeEditor.candidatesError && <div className="phoneme-error">{phonemeEditor.candidatesError}</div>}
                {!phonemeEditor.candidatesLoading && !phonemeEditor.candidatesError && Boolean(phonemeEditor.candidates?.length) && (
                  <>
                    <div className="pronunciation-candidates">
                      {(phonemeEditor.candidates || []).map(candidate => {
                        const active = phonemeEditor.value.split(/\s+/).includes(candidate.token)
                        return (
                          <button
                            type="button"
                            key={candidate.token}
                            className={`pronunciation-candidate ${active ? 'active' : ''}`}
                            title={candidate.renderable ? t('Use {label} ({syllable}); writes an exact syllable-level override', { label: candidate.label, syllable: candidate.syllable }) : t('{label} ({syllable}) is attested in the dictionary but unavailable in the SoulX phoneset', { label: candidate.label, syllable: candidate.syllable })}
                            disabled={!candidate.renderable}
                            onClick={() => void applyPronunciationCandidate(candidate)}
                          >
                            <span className="pronunciation-label">{candidate.label}</span>
                            <span className="pronunciation-syllable">{candidate.syllable}</span>
                            {candidate.is_default && <em>{t('auto')}</em>}
                            {!candidate.renderable && <em className="unavailable">{t('no token')}</em>}
                          </button>
                        )
                      })}
                    </div>
                  </>
                )}
              </div>
            )}
            <input
              autoFocus
              value={phonemeEditor.value}
              placeholder={t('space-separated IPA/phoneme symbols')}
              onChange={event => setPhonemeEditor({ ...phonemeEditor, value: event.target.value, error: undefined })}
              onKeyDown={event => {
                if (isImeComposing(event)) return
                if (event.key === 'Enter') applyPhonemeOverride()
                if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setPhonemeEditor(null) }
              }}
            />
            {phonemeEditor.error && <div className="phoneme-error">{phonemeEditor.error}</div>}
            <div className="phoneme-actions">
              <button onClick={applyPhonemeOverride}>{t('Apply')}</button>
              <button onClick={() => void resetPhonemes()}>{t('Reset auto')}</button>
            </div>
          </div>
        )}
        {vibratoEditor && props.track && (() => {
          const note = editorNotes.find(item => item.id === vibratoEditor.noteId)
          if (!note) return null
          const vibrato = note.vibrato || { start_ratio: 0.35, depth_cents: 35, frequency_hz: 5.2, phase: 0, attack_ratio: 0, release_ratio: 0 }
          return (
            <div ref={vibratoEditorRef} className="vibrato-editor" style={{ left: vibratoEditor.x, top: vibratoEditor.y }}>
              <div className="vibrato-header">
                <strong>{t('Vibrato')}</strong>
                <button aria-label={t('Close vibrato editor')} onClick={closeVibratoEditor}><X size={13} aria-hidden="true" /></button>
              </div>
              <DawCheckbox
                className="vibrato-enable"
                checked={!!note.vibrato}
                onChange={checked => updateVibrato(note.id, checked ? {} : null)}
                label={t('Enabled')}
              />
              <label>{t('Start')} {(vibrato.start_ratio * 100).toFixed(0)}%
                <DawSlider min={0} max={0.85} step={0.01} value={vibrato.start_ratio} disabled={!note.vibrato} showValue={false} onChange={value => updateVibrato(note.id, { start_ratio: value })} />
              </label>
              <label>{t('Depth')} {vibrato.depth_cents.toFixed(0)}¢
                <DawSlider min={0} max={120} step={1} value={vibrato.depth_cents} disabled={!note.vibrato} showValue={false} onChange={value => updateVibrato(note.id, { depth_cents: value })} />
              </label>
              <label>{t('Rate')} {vibrato.frequency_hz.toFixed(1)}Hz
                <DawSlider min={2.5} max={8} step={0.1} value={vibrato.frequency_hz} disabled={!note.vibrato} showValue={false} onChange={value => updateVibrato(note.id, { frequency_hz: value })} />
              </label>
              <label>{t('Phase')} {vibrato.phase.toFixed(2)}
                <DawSlider min={0} max={Math.PI * 2} step={0.01} value={vibrato.phase} disabled={!note.vibrato} showValue={false} onChange={value => updateVibrato(note.id, { phase: value })} />
              </label>
              <label>{t('Attack')} {((vibrato.attack_ratio || 0) * 100).toFixed(0)}%
                <DawSlider min={0} max={1} step={0.01} value={vibrato.attack_ratio || 0} disabled={!note.vibrato} showValue={false} onChange={value => updateVibrato(note.id, { attack_ratio: value })} />
              </label>
              <label>{t('Release')} {((vibrato.release_ratio || 0) * 100).toFixed(0)}%
                <DawSlider min={0} max={1} step={0.01} value={vibrato.release_ratio || 0} disabled={!note.vibrato} showValue={false} onChange={value => updateVibrato(note.id, { release_ratio: value })} />
              </label>
            </div>
          )
        })()}
      </div>
    </div>
  )
}
