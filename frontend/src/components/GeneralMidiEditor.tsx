import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Eraser, MoreHorizontal, MousePointer2, Pencil } from 'lucide-react'
import type { MidiClip, MidiControlPoint, MidiNote, Project, TimelineState, Track } from '../types'
import { cloneMidiControllerCurves, gridStepTicks, midiControllerValueAt, sliceMidiControllerCurves, snapTicksToStep } from '../types'
import { ticksForBar, barForTick, beatUnitTicks, signatureAtTick } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import { chordPitchClasses, expandedChordEvents } from '../chords'
import { midiNoteName, normalizeStoredScaleRoot, projectKeySignature, scalePitchClasses, setProjectKeySignature, validScaleType } from '../scales'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { foldPitchClassesForMode, pitchesForFoldClasses } from '../folding'
import { auditionNotePitch } from '../noteAudition'
import { tr, useI18n } from '../i18n'
import { formatChord, formatPlatformChord, isImeComposing, isShortcutCaptureEvent, matchesShortcut, shortcutBindings } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'
import { useShortcutVersion } from '../shortcutHooks'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import { readSystemClipboardTextSafe } from '../clipboard'
import AuditionKeyToggle from './AuditionKeyToggle'
import ScaleKeyControls from './ScaleKeyControls'
import { DawSelect } from './daw'
import {
  DEFAULT_CONTROLLER_LANE_HEIGHT,
  GM_CONTROLLER_LAYOUT_METADATA_KEY,
  MAX_CONTROLLER_LANE_HEIGHT,
  MIN_CONTROLLER_LANE_HEIGHT,
  buildControllerClipboard,
  controllerClipboardLayers,
  controllerLaneHeight,
  lanesWithControllerKeysVisible,
  normalizeControllerLanes,
  serializedControllerLanes,
  validControllerKey,
  type ControlClipboardItem,
  type ControllerLaneState,
  type GeneralMidiControllerClipboard,
  type GeneralMidiControllerLayerClipboard,
} from '../gmControllerLanes'

const KEY_WIDTH = 74
const RULER_HEIGHT = 26
const VELOCITY_HEIGHT = DEFAULT_CONTROLLER_LANE_HEIGHT
const MIN_PITCH = 21
const MAX_PITCH = 108

const GM_QUICK_PROGRAMS: { value: string; label: string }[] = [
  { value: '0', label: 'Acoustic Grand Piano' },
  { value: '4', label: 'Electric Piano' },
  { value: '19', label: 'Church Organ' },
  { value: '24', label: 'Acoustic Guitar' },
  { value: '27', label: 'Clean Electric Guitar' },
  { value: '33', label: 'Electric Bass' },
  { value: '40', label: 'Violin' },
  { value: '48', label: 'String Ensemble' },
  { value: '56', label: 'Trumpet' },
  { value: '73', label: 'Flute' },
  { value: '80', label: 'Synth Lead' },
  { value: '88', label: 'Synth Pad' },
]

interface Props {
  project: Project
  track: Track
  clip?: MidiClip
  playheadTicks: number
  timeline: TimelineState
  onSeek(ticks: number): void
  onTimelineChange(timeline: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }): void
  beginTransaction(): void
  endTransaction(): void
  cancelTransaction?(): void
  updateProject(mutator: (project: Project) => void, transient?: boolean, skipSave?: boolean, undoKey?: string): void
  onCreateClip(trackId: string, ticks: number): void
  headerPrefix?: ReactNode
  headerSuffix?: ReactNode
}

type Tool = 'select' | 'pencil' | 'erase'

interface DragState {
  mode: 'move' | 'resize' | 'velocity' | 'create'
  noteId: string
  noteIds?: string[]
  startX: number
  startY: number
  originalStart: number
  originalDuration: number
  originalPitch: number
  originalVelocity: number
  originalNotes?: { id: string; start: number; duration: number; pitch: number; velocity: number }[]
}

interface ControlDragState {
  mode: 'point' | 'draw' | 'erase'
  key: string
  button?: number
  laneIndex?: number
  pointId?: string
  lastTick?: number
  startX?: number
  startY?: number
  originalPoints?: { id: string; key: string; laneIndex: number; tick: number; value: number }[]
}

interface ControlMarqueeState {
  laneIndex: number
  key: string
  startX: number
  startY: number
  currentX: number
  currentY: number
  additive: boolean
  baseIds: string[]
}

interface NoteMarqueeState {
  startX: number
  startY: number
  currentX: number
  currentY: number
  additive: boolean
  baseIds: string[]
}

type LaneKey = 'velocity' | 'pitch_bend' | 'cc1' | 'vibrato' | 'brightness' | 'volume' | 'attack' | 'other'

function laneKind(key: string): LaneKey {
  if (key === 'velocity' || key === 'pitch_bend' || key === 'cc1' || key === 'vibrato' || key === 'brightness' || key === 'volume' || key === 'attack') return key
  return 'other'
}

function controlKeyForKind(kind: LaneKey, otherController = 64) {
  return kind === 'other' ? `cc${otherController}` : kind
}

function projectControllerLanes(project: Project, metadataKey: string): ControllerLaneState[] | null {
  const layout = project.metadata?.[metadataKey]
  if (!layout || typeof layout !== 'object') return null
  return normalizeControllerLanes((layout as { lanes?: unknown }).lanes)
}


function loadControllerLanes(storageKey = 'bdf_studio_midi_controller_lanes'): ControllerLaneState[] {
  try {
    const parsed = JSON.parse(safeStorageGet(storageKey) || '[]')
    return normalizeControllerLanes(parsed) || [{ id: 'lane_1', key: 'velocity', height: VELOCITY_HEIGHT }]
  } catch {
    return [{ id: 'lane_1', key: 'velocity', height: VELOCITY_HEIGHT }]
  }
}

function blackKey(pitch: number) {
  return [1, 3, 6, 8, 10].includes(pitch % 12)
}

function noteName(pitch: number) {
  const names = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
  return `${names[pitch % 12]}${Math.floor(pitch / 12) - 1}`
}

const GENERAL_MIDI_CLIPBOARD_STORAGE_KEY = 'bdf-studio-general-midi-clipboard-v1'
const GENERAL_MIDI_SYSTEM_CLIPBOARD_KIND = 'bdf-studio-general-midi-clipboard'
const MIDI_ARTICULATIONS = new Set(['smart', 'general', 'legato', 'glissando', 'pizzicato', 'tremolo', 'scoop', 'arp-fall', 'mute'])

type GeneralMidiNoteClipboard = { notes: { start: number; duration: number; pitch: number; velocity: number; articulation?: MidiNote['articulation'] }[]; spanTicks: number }
type GeneralMidiClipboardSnapshot = { focus: 'note' | 'controller'; note: GeneralMidiNoteClipboard | null; controller: GeneralMidiControllerClipboard | null }

function gmNumber(value: unknown, min: number, max: number, integer = false): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max && (!integer || Number.isInteger(value))
}

function validateGmNoteClipboard(value: unknown): GeneralMidiNoteClipboard | null {
  if (!value || typeof value !== 'object') return null
  const source = value as Record<string, unknown>
  if (!Array.isArray(source.notes) || !source.notes.length || !gmNumber(source.spanTicks, 1, 100000000, true)) return null
  const notes: GeneralMidiNoteClipboard['notes'] = []
  let maximum = 0
  for (const item of source.notes) {
    if (!item || typeof item !== 'object') return null
    const note = item as Record<string, unknown>
    if (!gmNumber(note.start, 0, 100000000, true) || !gmNumber(note.duration, 1, 100000000, true) || !gmNumber(note.pitch, 0, 127, true) || !gmNumber(note.velocity, 1, 127, true)) return null
    const validated: GeneralMidiNoteClipboard['notes'][number] = { start: note.start, duration: note.duration, pitch: note.pitch, velocity: note.velocity }
    if (note.articulation !== undefined) {
      if (typeof note.articulation !== 'string' || !MIDI_ARTICULATIONS.has(note.articulation)) return null
      validated.articulation = note.articulation as MidiNote['articulation']
    }
    maximum = Math.max(maximum, validated.start + validated.duration)
    notes.push(validated)
  }
  if (source.spanTicks !== maximum) return null
  return { notes, spanTicks: source.spanTicks }
}

function validateGmControllerClipboard(value: unknown): GeneralMidiControllerClipboard | null {
  if (!value || typeof value !== 'object') return null
  const source = value as Record<string, unknown>
  if (!validControllerKey(source.key) || source.key === 'velocity' || !Array.isArray(source.points) || !source.points.length || !gmNumber(source.spanTicks, 0, 100000000, true)) return null
  const validateLayer = (keyValue: unknown, rawPoints: unknown): GeneralMidiControllerLayerClipboard | null => {
    if (!validControllerKey(keyValue) || keyValue === 'velocity' || !Array.isArray(rawPoints) || !rawPoints.length) return null
    const pitchBend = keyValue === 'pitch_bend'
    const points: ControlClipboardItem[] = []
    let minimum = Infinity
    for (const item of rawPoints) {
      if (!item || typeof item !== 'object') return null
      const point = item as Record<string, unknown>
      if (!gmNumber(point.tick, 0, 100000000, true) || !gmNumber(point.value, pitchBend ? -8192 : 0, pitchBend ? 8191 : 127, true)) return null
      minimum = Math.min(minimum, point.tick)
      points.push({ tick: point.tick, value: point.value })
    }
    return Number.isFinite(minimum) ? { key: String(keyValue), points } : null
  }
  const rootLayer = validateLayer(source.key, source.points)
  if (!rootLayer) return null
  let layers: GeneralMidiControllerLayerClipboard[] | undefined
  if (source.layers !== undefined) {
    if (!Array.isArray(source.layers) || !source.layers.length || source.layers.length > 3) return null
    layers = []
    const keys = new Set<string>()
    for (const item of source.layers) {
      if (!item || typeof item !== 'object') return null
      const raw = item as Record<string, unknown>
      const layer = validateLayer(raw.key, raw.points)
      if (!layer || keys.has(layer.key)) return null
      keys.add(layer.key)
      layers.push(layer)
    }
  }
  if (layers) {
    const rootMatch = layers.find(layer => layer.key === rootLayer.key)
    if (!rootMatch || JSON.stringify(rootMatch.points) !== JSON.stringify(rootLayer.points)) return null
  }
  const extentLayers = layers || [rootLayer]
  const maximum = Math.max(...extentLayers.flatMap(layer => layer.points.map(point => point.tick)))
  if (maximum !== source.spanTicks || Math.min(...extentLayers.flatMap(layer => layer.points.map(point => point.tick))) !== 0) return null
  return { key: rootLayer.key, points: rootLayer.points, spanTicks: source.spanTicks, layers }
}

function validateGmClipboardSnapshot(value: unknown): GeneralMidiClipboardSnapshot | null {
  if (!value || typeof value !== 'object') return null
  const source = value as Record<string, unknown>
  if (source.application !== 'bdf-studio' || source.kind !== GENERAL_MIDI_SYSTEM_CLIPBOARD_KIND || source.version !== 1 || (source.focus !== 'note' && source.focus !== 'controller')) return null
  const note = source.note === null || source.note === undefined ? null : validateGmNoteClipboard(source.note)
  const controller = source.controller === null || source.controller === undefined ? null : validateGmControllerClipboard(source.controller)
  if (source.note !== null && source.note !== undefined && !note) return null
  if (source.controller !== null && source.controller !== undefined && !controller) return null
  if ((source.focus === 'note' && !note) || (source.focus === 'controller' && !controller)) return null
  return { focus: source.focus, note, controller }
}

function parseGmClipboardText(text: string): { snapshot: GeneralMidiClipboardSnapshot | null; error: string } {
  if (!text.trim()) return { snapshot: null, error: '' }
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    return text.includes(GENERAL_MIDI_SYSTEM_CLIPBOARD_KIND) ? { snapshot: null, error: tr('system clipboard contains malformed BDF Studio MIDI data; paste was not changed') } : { snapshot: null, error: '' }
  }
  if (!parsed || typeof parsed !== 'object' || (parsed as Record<string, unknown>).kind !== GENERAL_MIDI_SYSTEM_CLIPBOARD_KIND) return { snapshot: null, error: '' }
  const snapshot = validateGmClipboardSnapshot(parsed)
  return snapshot ? { snapshot, error: '' } : { snapshot: null, error: tr('system clipboard contains invalid BDF Studio MIDI data; paste was not changed') }
}

function readStoredGmClipboard(): GeneralMidiClipboardSnapshot | null {
  try {
    const raw = safeStorageGet(GENERAL_MIDI_CLIPBOARD_STORAGE_KEY)
    return raw ? parseGmClipboardText(raw).snapshot : null
  } catch {
    return null
  }
}

async function readSystemGmClipboard(): Promise<{ snapshot: GeneralMidiClipboardSnapshot | null; error: string }> {
  const text = await readSystemClipboardTextSafe()
  if (!text) return { snapshot: null, error: '' }
  try {
    return parseGmClipboardText(text)
  } catch {
    return { snapshot: null, error: '' }
  }
}

function hasOverlap(notes: MidiNote[], clipDuration: number) {
  let activeEnd = -1
  const ordered = notes
    .filter(note => note.start_ticks < clipDuration)
    .slice()
    .sort((a, b) => (a.start_ticks - b.start_ticks) || ((a.start_ticks + a.duration_ticks) - (b.start_ticks + b.duration_ticks)))
  for (const note of ordered) {
    if (note.start_ticks < activeEnd) return true
    activeEnd = Math.max(activeEnd, note.start_ticks + note.duration_ticks)
  }
  return false
}

export default function GeneralMidiEditor(props: Props) {
  const { locale, t } = useI18n()
  useShortcutVersion()
  const bindingHint = (id: string) => shortcutBindings(id).map(formatPlatformChord).join(' / ')
  const rawBindingHint = (id: string) => shortcutBindings(id).map(formatChord).join(' / ')
  const keySig = useMemo(() => projectKeySignature(props.project), [props.project.metadata])
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const [tool, setTool] = useState<Tool>('select')
  const [selectedNoteIds, setSelectedNoteIds] = useState<string[]>([])
  const [topPitch, setTopPitch] = useState(84)
  const dragRef = useRef<DragState | null>(null)
  const endTransactionRef = useRef(props.endTransaction)
  endTransactionRef.current = props.endTransaction
  const lastAuditionRef = useRef<{ pitch: number; at: number } | null>(null)
  const [auditionEnabled, setAuditionEnabled] = useState(() => safeStorageGet('bdf_studio_note_audition') !== 'off')
  const pendingAdditiveNoteRef = useRef<{ noteId: string; wasSelected: boolean; startX: number; startY: number } | null>(null)
  const emptyGridClickRef = useRef<{ at: number; x: number; y: number } | null>(null)
  const pasteSeqRef = useRef(0)
  const activeTargetRef = useRef({ projectId: props.project.id, trackId: props.track.id, clipId: props.clip?.id || '' })
  activeTargetRef.current = { projectId: props.project.id, trackId: props.track.id, clipId: props.clip?.id || '' }
  const suppressSelectDoubleClickRef = useRef(false)
  const controlDragRef = useRef<ControlDragState | null>(null)
  const controlMarqueeRef = useRef<ControlMarqueeState | null>(null)
  const noteMarqueeRef = useRef<NoteMarqueeState | null>(null)
  const controlClipboardRef = useRef<GeneralMidiControllerClipboard | null>(null)
  const noteClipboardRef = useRef<GeneralMidiNoteClipboard | null>(null)
  const clipboardFocusRef = useRef<'note' | 'controller' | null>(null)
  const editorHoverRef = useRef(false)
  const rightPressRef = useRef<{ x: number; y: number } | null>(null)
  const [clipboardError, setClipboardError] = useState('')
  const [clipNameDraft, setClipNameDraft] = useState<string | null>(null)
  const clipNameEscapedRef = useRef(false)
  const isTrackFrozen = Boolean(props.track?.frozen)
  const frozenMessage = () => props.track
    ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: props.track.name })
    : ''
  const [contextMenu, setContextMenu] = useState<{ x: number; y: number } | null>(null)
  const [controlMarquee, setControlMarquee] = useState<ControlMarqueeState | null>(null)
  const [noteMarquee, setNoteMarquee] = useState<NoteMarqueeState | null>(null)
  const [selectedControlIds, setSelectedControlIds] = useState<string[]>([])
  const [, setControlClipboardVersion] = useState(0)
  const [actionsMenuOpen, setActionsMenuOpen] = useState(false)
  const actionsWrapRef = useRef<HTMLDivElement | null>(null)
  const contextMenuRef = useRef<HTMLDivElement | null>(null)

  useDismissibleLayer(actionsMenuOpen, () => setActionsMenuOpen(false), actionsWrapRef)
  useDismissibleLayer(Boolean(contextMenu), () => setContextMenu(null), contextMenuRef)

  useEffect(() => {
    const stored = readStoredGmClipboard()
    if (!stored) return
    noteClipboardRef.current = stored.note
    controlClipboardRef.current = stored.controller
    clipboardFocusRef.current = stored.focus
    setControlClipboardVersion(version => version + 1)
  }, [])
  const [scaleMode, setScaleMode] = useState(() => safeStorageGet('bdf_studio_scale_mode') === 'chord' ? 'chord' : 'scale')
  const [scaleBackgroundEnabled, setScaleBackgroundEnabled] = useState(() => safeStorageGet('bdf_studio_scale_background') === 'on')
  const [scaleRoot, setScaleRoot] = useState(() => {
    const projectKey = projectKeySignature(props.project)
    return projectKey ? projectKey.root : normalizeStoredScaleRoot()
  })
  const [scaleType, setScaleType] = useState(() => {
    const projectKey = projectKeySignature(props.project)
    return projectKey ? validScaleType(projectKey.scale) : validScaleType(safeStorageGet('bdf_studio_scale_type'))
  })
  useEffect(() => {
    if (!keySig) return
    setScaleRoot(keySig.root)
    setScaleType(validScaleType(keySig.scale))
  }, [keySig?.root, keySig?.scale])
  const [scaleFoldEnabled, setScaleFoldEnabled] = useState(() => safeStorageGet('bdf_studio_scale_fold') === 'on')
  const controllerLayoutMetadataKey = props.track.type === 'ai_instrument' ? 'ai_instrument_controller_lane_layout' : GM_CONTROLLER_LAYOUT_METADATA_KEY
  const controllerLayoutStorageKey = props.track.type === 'ai_instrument' ? 'bdf_studio_instrument_controller_lanes' : 'bdf_studio_midi_controller_lanes'
  const layoutScopeKey = `${props.project.id}|${controllerLayoutMetadataKey}`
  const appliedLayoutScopeRef = useRef(layoutScopeKey)
  const [controlLanes, setControlLanes] = useState<ControllerLaneState[]>(() => projectControllerLanes(props.project, controllerLayoutMetadataKey) || loadControllerLanes(controllerLayoutStorageKey))
  const controllerLayoutDirtyRef = useRef(false)
  const [activeControlLaneId, setActiveControlLaneId] = useState('lane_1')
  const ppq = props.project.ppq
  const clip = props.clip
  const notes = clip?.notes || []
  const aiOverlap = props.track.type === 'ai_instrument' && !!clip && hasOverlap(notes, clip.duration_ticks)
  const snapStep = gridStepTicks(props.timeline, ppq, false) ?? Math.max(1, Math.round(ppq / 4))
  const musicalStep = gridStepTicks(props.timeline, ppq, true)
  const framedClipRef = useRef('')

  useEffect(() => {
    if (!clip || framedClipRef.current === clip.id) return
    framedClipRef.current = clip.id
    if (!notes.length) return
    const pitches = notes.map(note => note.pitch)
    const minPitch = Math.min(...pitches)
    const maxPitch = Math.max(...pitches)
    const height = canvasRef.current?.parentElement?.getBoundingClientRect().height || 320
    const rows = Math.max(6, Math.floor((height - controllerAreaHeight() - RULER_HEIGHT) / 12))
    setTopPitch(current => {
      const bottomPitch = current - rows + 1
      if (minPitch >= bottomPitch && maxPitch <= current) return current
      const span = maxPitch - minPitch + 1
      const centeredTop = Math.round((minPitch + maxPitch) / 2 + (rows - 1) / 2)
      const margin = Math.max(2, Math.floor((rows - span) / 2))
      const minTopPitch = Math.min(MAX_PITCH, MIN_PITCH + rows - 1)
      return Math.max(minTopPitch, Math.min(MAX_PITCH, span < rows ? maxPitch + margin : centeredTop))
    })
  }, [clip?.id])

  const activeLaneIndex = Math.max(0, controlLanes.findIndex(lane => lane.id === activeControlLaneId))
  const activeLane = controlLanes[activeLaneIndex] || controlLanes[0]
  const activeControlKey = activeLane?.key || 'velocity'
  const laneKey = laneKind(activeControlKey)
  const otherController = laneKey === 'other' ? Math.max(0, Math.min(127, Number(activeControlKey.slice(2)) || 0)) : 64
  const [otherCcInput, setOtherCcInput] = useState(() => String(otherController))
  const rootRef = useRef<HTMLDivElement | null>(null)
  const otherCcInputRef = useRef<HTMLInputElement | null>(null)
  useEffect(() => {
    if (laneKey === 'other') setOtherCcInput(String(otherController))
  }, [laneKey, otherController, activeControlLaneId])

  function sanitizeControllerLanesForTrack(lanes: ControllerLaneState[]) {
    if (props.track.type === 'ai_instrument') return lanes
    return lanes.map(lane =>
      lane.key === 'vibrato' || lane.key === 'brightness' || lane.key === 'volume' || lane.key === 'attack'
        ? { ...lane, key: 'velocity' }
        : lane,
    )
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

  function updateActiveLaneKey(key: string) {
    if (!activeLane) return
    if (activeLane.key !== key) {
      controllerLayoutDirtyRef.current = true
      setSelectedControlIds([])
    }
    setControlLanes(lanes => lanes.map((lane, index) => index === activeLaneIndex ? { ...lane, key } : lane))
  }

  function moveActiveLane(direction: -1 | 1) {
    const target = activeLaneIndex + direction
    if (target < 0 || target >= controlLanes.length) return
    controllerLayoutDirtyRef.current = true
    setControlLanes(lanes => {
      const next = [...lanes]
      const [lane] = next.splice(activeLaneIndex, 1)
      next.splice(target, 0, lane)
      return next
    })
  }

  function resizeActiveLane(delta: number) {
    controllerLayoutDirtyRef.current = true
    setControlLanes(lanes => lanes.map((lane, index) => index === activeLaneIndex ? { ...lane, height: controllerLaneHeight(controllerLaneHeight(lane.height) + delta) } : lane))
  }

  function ensureControllerLanesVisible(keys: string[]) {
    setControlLanes(current => {
      const next = lanesWithControllerKeysVisible(current, keys, activeControlLaneId, () => `lane_${crypto.randomUUID().slice(0, 8)}`)
      if (serializedControllerLanes(next) !== serializedControllerLanes(current)) controllerLayoutDirtyRef.current = true
      return next
    })
  }

  function laneHeight(index: number) {
    return controllerLaneHeight(controlLanes[index]?.height)
  }

  function controllerAreaHeight() {
    return controlLanes.reduce((sum, lane) => sum + controllerLaneHeight(lane.height), 0)
  }

  function laneIndexForY(y: number, height: number) {
    let bottom = height
    for (let index = controlLanes.length - 1; index >= 0; index -= 1) {
      const top = bottom - laneHeight(index)
      if (y >= top && y < bottom) return index
      bottom = top
    }
    return -1
  }

  function laneBounds(index: number, height: number) {
    const below = controlLanes.slice(index + 1).reduce((sum, lane) => sum + controllerLaneHeight(lane.height), 0)
    const bottom = height - below
    return { top: bottom - laneHeight(index), bottom }
  }

  useEffect(() => {
    setSelectedControlIds([])
    setSelectedNoteIds([])
    setControlMarquee(null)
    setNoteMarquee(null)
    controlMarqueeRef.current = null
    noteMarqueeRef.current = null
    rightPressRef.current = null
    emptyGridClickRef.current = null
    pendingAdditiveNoteRef.current = null
    if (controlDragRef.current || dragRef.current) {
      controlDragRef.current = null
      dragRef.current = null
      endTransactionRef.current()
    }
  }, [clip?.id])

  useEffect(() => {
    pasteSeqRef.current += 1
    rightPressRef.current = null
    emptyGridClickRef.current = null
    pendingAdditiveNoteRef.current = null
    setClipboardError('')
    setContextMenu(null)
    setActionsMenuOpen(false)
  }, [props.project.id, props.track.id, clip?.id])

  useEffect(() => () => {
    pasteSeqRef.current += 1
    if (controlDragRef.current || dragRef.current) {
      controlDragRef.current = null
      dragRef.current = null
      endTransactionRef.current()
    }
  }, [])

  useEffect(() => {
    const projectLanes = projectControllerLanes(props.project, controllerLayoutMetadataKey)
    if (appliedLayoutScopeRef.current !== layoutScopeKey) {
      controllerLayoutDirtyRef.current = false
      appliedLayoutScopeRef.current = layoutScopeKey
      const nextLanes = sanitizeControllerLanesForTrack(projectLanes || loadControllerLanes(controllerLayoutStorageKey))
      if (serializedControllerLanes(nextLanes) !== serializedControllerLanes(controlLanes)) {
        setControlLanes(nextLanes)
      }
      setSelectedControlIds([])
      return
    }
    if (projectLanes) {
      const sanitizedProject = sanitizeControllerLanesForTrack(projectLanes)
      if (serializedControllerLanes(sanitizedProject) !== serializedControllerLanes(controlLanes)) {
        setControlLanes(sanitizedProject)
      }
      return
    }
    const sanitized = sanitizeControllerLanesForTrack(controlLanes)
    if (serializedControllerLanes(sanitized) !== serializedControllerLanes(controlLanes)) {
      setControlLanes(sanitized)
      setSelectedControlIds([])
    }
  }, [layoutScopeKey, props.track.type, props.project.metadata?.[controllerLayoutMetadataKey], controllerLayoutStorageKey])

  useEffect(() => {
    if (!controllerLayoutDirtyRef.current || appliedLayoutScopeRef.current !== layoutScopeKey) return
    const normalized = controlLanes.map(lane => ({ id: lane.id, key: lane.key, height: controllerLaneHeight(lane.height) }))
    safeStorageSet(controllerLayoutStorageKey, JSON.stringify(normalized))
    const existing = projectControllerLanes(props.project, controllerLayoutMetadataKey)
    // Persisting layout is project state, so it must never be caused merely by
    // opening an editor. Legacy projects may contain score data that cannot pass
    // current whole-project validation; passive viewer mounts therefore remain
    // read-only until the user explicitly changes the lane layout.
    if (existing && serializedControllerLanes(existing) === serializedControllerLanes(normalized)) return
    props.updateProject(project => {
      project.metadata ||= {}
      project.metadata[controllerLayoutMetadataKey] = { version: 1, lanes: normalized }
    }, true)
  }, [controlLanes, layoutScopeKey, props.project.id, controllerLayoutMetadataKey, controllerLayoutStorageKey])

  const scrollTicksRef = useRef(props.timeline.scrollTicks)
  const prevPropScrollRef = useRef(props.timeline.scrollTicks)
  if (prevPropScrollRef.current !== props.timeline.scrollTicks) {
    prevPropScrollRef.current = props.timeline.scrollTicks
    scrollTicksRef.current = props.timeline.scrollTicks
  }
  const drawRef = useRef<() => void>(() => {})
  const wrapSizeRef = useRef({ width: 0, height: 0 })
  const [wrapResizeVersion, setWrapResizeVersion] = useState(0)
  const playheadOverlayRef = useRef<HTMLDivElement | null>(null)
  const playheadTicksRef = useRef(props.playheadTicks)
  playheadTicksRef.current = props.playheadTicks
  const ppqRef = useRef(ppq)
  ppqRef.current = ppq
  const pxPerBeatRef = useRef(props.timeline.pxPerBeat)
  pxPerBeatRef.current = props.timeline.pxPerBeat

  const absoluteX = (absoluteTicks: number) => KEY_WIDTH + ((absoluteTicks - scrollTicksRef.current) / ppq) * props.timeline.pxPerBeat
  const xForLocal = (ticks: number) => clip ? absoluteX(clip.start_ticks + ticks) : 0
  const localTickForX = (x: number) => {
    if (!clip) return 0
    const absolute = scrollTicksRef.current + ((x - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq
    return absolute - clip.start_ticks
  }
  const [foldCanvasWidth, setFoldCanvasWidth] = useState(1200)
  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const update = () => setFoldCanvasWidth(canvas.getBoundingClientRect().width || 1200)
    update()
    const observer = new ResizeObserver(update)
    observer.observe(canvas)
    return () => observer.disconnect()
  }, [])
  const foldVisibleStart = scaleMode === 'chord' ? getLiveScrollTicks() : 0
  const foldVisibleEnd = scaleMode === 'chord' ? foldVisibleStart + (Math.max(120, foldCanvasWidth - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq : 0
  const foldedPitchClasses = useMemo(
    () => foldPitchClassesForMode(props.project, scaleMode, scaleRoot, scaleType, foldVisibleStart, foldVisibleEnd),
    [props.project, scaleMode, scaleRoot, scaleType, foldVisibleStart, foldVisibleEnd],
  )
  const scaleFoldActive = scaleFoldEnabled && !!foldedPitchClasses

  function foldedScalePitches() {
    if (!scaleFoldActive || !foldedPitchClasses) return null
    return pitchesForFoldClasses(foldedPitchClasses, MIN_PITCH, MAX_PITCH)
  }

  function foldedAnchor(pitches: number[]) {
    return pitches.find(pitch => pitch <= topPitch) || pitches[pitches.length - 1] || topPitch
  }

  const yForPitch = (pitch: number, rowHeight: number) => {
    const folded = foldedScalePitches()
    if (!folded) return RULER_HEIGHT + (topPitch - pitch) * rowHeight
    const pitchIndex = folded.indexOf(pitch)
    if (pitchIndex < 0) return Number.NaN
    return RULER_HEIGHT + (pitchIndex - folded.indexOf(foldedAnchor(folded))) * rowHeight
  }
  const pitchForY = (y: number, rowHeight: number) => {
    const folded = foldedScalePitches()
    const row = Math.floor((y - RULER_HEIGHT) / rowHeight)
    if (!folded) return Math.max(MIN_PITCH, Math.min(MAX_PITCH, topPitch - row))
    const index = Math.max(0, Math.min(folded.length - 1, folded.indexOf(foldedAnchor(folded)) + row))
    return folded[index]
  }
  const pitchForRow = (row: number) => {
    const folded = foldedScalePitches()
    if (!folded) return topPitch - row
    const index = folded.indexOf(foldedAnchor(folded)) + row
    return index >= 0 && index < folded.length ? folded[index] : Number.NaN
  }

  function pitchVisibleWhenFolded(pitch: number) {
    return !scaleFoldActive || !!foldedPitchClasses?.has(((Math.round(pitch) % 12) + 12) % 12)
  }

  useEffect(() => {
    if (!clip) return
    const visibleIds = new Set(notes.filter(note => note.start_ticks < clip.duration_ticks && pitchVisibleWhenFolded(note.pitch)).map(note => note.id))
    const knownIds = new Set(notes.map(note => note.id))
    setSelectedNoteIds(current => {
      const next = current.filter(id => visibleIds.has(id) || !knownIds.has(id))
      return next.length === current.length ? current : next
    })
  }, [clip?.id, notes, scaleFoldActive, foldedPitchClasses])

  const activeSelectedNoteIds = useMemo(() => {
    if (!clip || !selectedNoteIds.length) return [] as string[]
    const visibleIds = new Set(
      notes
        .filter(note => note.start_ticks < clip.duration_ticks && pitchVisibleWhenFolded(note.pitch))
        .map(note => note.id),
    )
    return selectedNoteIds.filter(id => visibleIds.has(id))
  }, [clip, notes, selectedNoteIds, scaleFoldActive, foldedPitchClasses])

  function mutateClip(mutator: (clip: MidiClip) => void, transient = false, undoKey?: string) {
    if (!clip) return
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === props.track.id)
      const mutable = track?.midi_clips?.find(item => item.id === clip.id)
      if (mutable) mutator(mutable)
    }, transient, false, undoKey)
  }

  function visibleNotes() {
    if (!clip) return [] as MidiNote[]
    return notes.filter(note => note.start_ticks < clip.duration_ticks)
  }

  function controlPoints(key = activeControlKey) {
    return (clip?.controller_curves?.[key] || []).slice().sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
  }

  function controlRange(key = activeControlKey) {
    return key === 'pitch_bend' ? { low: -8192, high: 8191, center: true } : { low: 0, high: 127, center: false }
  }

  function visibleControllerEntries() {
    const entries: { key: string; laneIndex: number; point: MidiControlPoint }[] = []
    const seen = new Set<string>()
    controlLanes.forEach((lane, laneIndex) => {
      if (lane.key === 'velocity') return
      for (const point of controlPoints(lane.key)) {
        const unique = `${lane.key}:${point.id}`
        if (seen.has(unique)) continue
        seen.add(unique)
        entries.push({ key: lane.key, laneIndex, point })
      }
    })
    return entries
  }

  function selectedControllerEntries(ids = selectedControlIds) {
    const wanted = new Set(ids)
    return visibleControllerEntries().filter(entry => wanted.has(entry.point.id))
  }

  function yForControlValue(value: number, height: number, key = activeControlKey, laneIndex = activeLaneIndex) {
    const range = controlRange(key)
    const bounds = laneBounds(Math.max(0, laneIndex), height)
    const top = bounds.top + 7
    const bottom = bounds.bottom - 8
    return bottom - ((value - range.low) / (range.high - range.low)) * (bottom - top)
  }

  function controlValueForY(y: number, height: number, key = activeControlKey, laneIndex = activeLaneIndex) {
    const range = controlRange(key)
    const bounds = laneBounds(Math.max(0, laneIndex), height)
    const top = bounds.top + 7
    const bottom = bounds.bottom - 8
    const ratio = Math.max(0, Math.min(1, (bottom - y) / Math.max(1, bottom - top)))
    return Math.round(range.low + ratio * (range.high - range.low))
  }

  function controlValueDeltaForPixels(dy: number, height: number, key = activeControlKey, laneIndex = activeLaneIndex) {
    const range = controlRange(key)
    return Math.round((dy / Math.max(1, laneHeight(laneIndex) - 15)) * (range.high - range.low))
  }

  function mutateControlCurve(key: string, mutator: (points: MidiControlPoint[]) => void, transient = false) {
    mutateClip(mutable => {
      mutable.controller_curves ||= {}
      const points = (mutable.controller_curves[key] || []).map(point => ({ ...point }))
      mutator(points)
      points.sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
      if (points.length) mutable.controller_curves[key] = points
      else delete mutable.controller_curves[key]
    }, transient, transient ? undefined : `midi-controller-${crypto.randomUUID()}`)
  }

  function upsertControlPoint(key: string, tick: number, value: number, transient = true) {
    if (!clip) return
    const clampedTick = Math.max(0, Math.min(clip.duration_ticks, Math.round(tick)))
    mutateControlCurve(key, points => {
      const existing = points.find(point => point.tick === clampedTick)
      if (existing) existing.value = value
      else points.push({ id: `midicc_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`, tick: clampedTick, value })
    }, transient)
  }

  function controlIdsInMarquee(marquee: ControlMarqueeState, height: number) {
    if (!clip) return [] as string[]
    const left = Math.min(marquee.startX, marquee.currentX)
    const right = Math.max(marquee.startX, marquee.currentX)
    const top = Math.min(marquee.startY, marquee.currentY)
    const bottom = Math.max(marquee.startY, marquee.currentY)
    return visibleControllerEntries().filter(({ key, laneIndex, point }) => {
      const px = xForLocal(point.tick)
      const py = yForControlValue(point.value, height, key, laneIndex)
      return px >= left && px <= right && py >= top && py <= bottom
    }).map(entry => entry.point.id)
  }

  function displayedControlSelection(height: number) {
    if (!controlMarquee) return selectedControlIds
    const marqueeIds = controlIdsInMarquee(controlMarquee, height)
    return [...new Set([...controlMarquee.baseIds, ...marqueeIds])]
  }

  function orderedClipNotes() {
    return visibleNotes().slice().sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch || a.id.localeCompare(b.id))
  }

  function selectedNotes() {
    const ids = new Set(activeSelectedNoteIds)
    return orderedClipNotes().filter(note => ids.has(note.id))
  }

  function noteIdsInMarquee(marquee: NoteMarqueeState, height: number) {
    if (!clip) return [] as string[]
    const left = Math.min(marquee.startX, marquee.currentX)
    const right = Math.max(marquee.startX, marquee.currentX)
    const top = Math.min(marquee.startY, marquee.currentY)
    const bottom = Math.max(marquee.startY, marquee.currentY)
    const rowHeight = 12
    return visibleNotes().filter(note => {
      const x1 = xForLocal(note.start_ticks)
      const x2 = xForLocal(Math.min(note.start_ticks + note.duration_ticks, clip.duration_ticks))
      const y1 = yForPitch(note.pitch, rowHeight)
      const y2 = y1 + rowHeight
      return x2 >= left && x1 <= right && y2 >= top && y1 <= bottom
    }).map(note => note.id)
  }

  function displayedNoteSelection(height: number) {
    if (!noteMarquee) return selectedNoteIds
    const marqueeIds = noteIdsInMarquee(noteMarquee, height)
    return [...new Set([...noteMarquee.baseIds, ...marqueeIds])]
  }

  function currentGmClipboardSnapshot(): GeneralMidiClipboardSnapshot | null {
    const focus = clipboardFocusRef.current
    if (!focus) return null
    return { focus, note: noteClipboardRef.current, controller: controlClipboardRef.current }
  }

  function persistGmClipboard() {
    const snapshot = currentGmClipboardSnapshot()
    if (!snapshot || !(snapshot.focus === 'note' ? snapshot.note : snapshot.controller)) return
    const payload = JSON.stringify({ application: 'bdf-studio', kind: GENERAL_MIDI_SYSTEM_CLIPBOARD_KIND, version: 1, ...snapshot })
    safeStorageSet(GENERAL_MIDI_CLIPBOARD_STORAGE_KEY, payload)
    if (navigator.clipboard?.writeText) void navigator.clipboard.writeText(payload).catch(() => {})
  }

  async function activeSystemGmClipboard() {
    return readSystemGmClipboard()
  }

  async function pasteGmClipboardShortcut(systemOverride?: { snapshot: GeneralMidiClipboardSnapshot | null; error: string }) {
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqClipId = clip?.id || ''
    const reqSeq = ++pasteSeqRef.current
    const system = systemOverride ?? await activeSystemGmClipboard()
    if (
      pasteSeqRef.current !== reqSeq
      || activeTargetRef.current.projectId !== reqProjectId
      || activeTargetRef.current.trackId !== reqTrackId
      || activeTargetRef.current.clipId !== reqClipId
    ) return
    if (system.error) {
      setClipboardError(system.error)
      return
    }
    const snapshot = system.snapshot
    const focus = snapshot?.focus ?? clipboardFocusRef.current
    if (focus === 'note') {
      pasteCopiedNotes(snapshot?.note ?? undefined)
      return
    }
    if (focus === 'controller') {
      pasteCopiedControlPoints(snapshot?.controller ?? undefined)
      return
    }
    if (!focus) setClipboardError(t('copy notes or controller anchors first'))
  }

  async function pasteGmNotesFromControls() {
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqClipId = clip?.id || ''
    const reqSeq = ++pasteSeqRef.current
    const system = await activeSystemGmClipboard()
    if (
      pasteSeqRef.current !== reqSeq
      || activeTargetRef.current.projectId !== reqProjectId
      || activeTargetRef.current.trackId !== reqTrackId
      || activeTargetRef.current.clipId !== reqClipId
    ) return
    if (system.error) {
      setClipboardError(system.error)
      return
    }
    pasteCopiedNotes(system.snapshot?.note ?? undefined)
  }

  async function pasteGmControllersFromControls() {
    const reqProjectId = props.project.id
    const reqTrackId = props.track.id
    const reqClipId = clip?.id || ''
    const reqSeq = ++pasteSeqRef.current
    const system = await activeSystemGmClipboard()
    if (
      pasteSeqRef.current !== reqSeq
      || activeTargetRef.current.projectId !== reqProjectId
      || activeTargetRef.current.trackId !== reqTrackId
      || activeTargetRef.current.clipId !== reqClipId
    ) return
    if (system.error) {
      setClipboardError(system.error)
      return
    }
    pasteCopiedControlPoints(system.snapshot?.controller ?? undefined)
  }

  function copySelectedNotes() {
    const selected = selectedNotes()
    if (!selected.length) return false
    const minimum = Math.min(...selected.map(note => note.start_ticks))
    const maximum = Math.max(...selected.map(note => note.start_ticks + note.duration_ticks))
    noteClipboardRef.current = {
      notes: selected.map(note => ({ start: note.start_ticks - minimum, duration: note.duration_ticks, pitch: note.pitch, velocity: note.velocity, articulation: note.articulation || 'smart' })),
      spanTicks: maximum - minimum,
    }
    clipboardFocusRef.current = 'note'
    setControlClipboardVersion(version => version + 1)
    persistGmClipboard()
    return true
  }

  function notePasteProblem(clipboardOverride?: GeneralMidiNoteClipboard | null) {
    const clipboard = clipboardOverride === undefined ? noteClipboardRef.current : clipboardOverride
    if (!clipboard) return t('copy notes first')
    if (!clip) return t('open a MIDI clip first')
    if (isTrackFrozen) return frozenMessage()
    const localPlayhead = Math.round(props.playheadTicks - clip.start_ticks)
    if (localPlayhead < 0 || localPlayhead > clip.duration_ticks) return t('move the playhead inside this clip before pasting notes')
    if (localPlayhead + clipboard.spanTicks > clip.duration_ticks) return t('copied note range does not fit inside this clip at the playhead')
    return null
  }

  function pasteCopiedNotes(overrideClipboard?: GeneralMidiNoteClipboard | null) {
    const clipboard = overrideClipboard === undefined ? noteClipboardRef.current : overrideClipboard
    const problem = clipboard ? notePasteProblem(clipboard) : t('copy notes first')
    if (problem || !clipboard || !clip) {
      setClipboardError(problem || t('copy notes first'))
      return false
    }
    const start = Math.round(props.playheadTicks - clip.start_ticks)
    const pasted = clipboard.notes.map(note => ({
      id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
      start_ticks: start + note.start,
      duration_ticks: note.duration,
      pitch: note.pitch,
      velocity: note.velocity,
      articulation: note.articulation || 'smart',
    }))
    mutateClip(mutable => {
      mutable.notes.push(...pasted)
      mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    }, false)
    setSelectedNoteIds(pasted.map(note => note.id))
    setClipboardError('')
    return true
  }

  function duplicateNotesProblem() {
    const selected = selectedNotes()
    if (!clip) return t('open a MIDI clip first')
    if (isTrackFrozen) return frozenMessage()
    if (!selected.length) return t('select notes first')
    const minimum = Math.min(...selected.map(note => note.start_ticks))
    const maximum = Math.max(...selected.map(note => note.start_ticks + note.duration_ticks))
    if (maximum + (maximum - minimum) > clip.duration_ticks) return t('selected note range does not fit again inside this clip')
    return null
  }

  function duplicateSelectedNotes() {
    const selected = selectedNotes()
    if (!clip || !selected.length || duplicateNotesProblem()) return false
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return false
    }
    const minimum = Math.min(...selected.map(note => note.start_ticks))
    const maximum = Math.max(...selected.map(note => note.start_ticks + note.duration_ticks))
    const span = maximum - minimum
    const copies = selected.map(note => ({
      id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
      start_ticks: note.start_ticks + span,
      duration_ticks: note.duration_ticks,
      pitch: note.pitch,
      velocity: note.velocity,
      articulation: note.articulation || 'smart',
    }))
    mutateClip(mutable => {
      mutable.notes.push(...copies)
      mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    }, false)
    setSelectedNoteIds(copies.map(note => note.id))
    return true
  }

  function deleteSelectedNotes() {
    if (!clip || !activeSelectedNoteIds.length) return false
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return false
    }
    const ids = new Set(activeSelectedNoteIds)
    mutateClip(mutable => { mutable.notes = mutable.notes.filter(note => !ids.has(note.id)) }, false)
    setSelectedNoteIds([])
    return true
  }

  function setSelectedArticulation(articulation: NonNullable<MidiNote['articulation']>) {
    if (!clip || !activeSelectedNoteIds.length) return
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return
    }
    const ids = new Set(activeSelectedNoteIds)
    mutateClip(mutable => {
      mutable.notes.forEach(note => { if (ids.has(note.id)) note.articulation = articulation })
    }, false, `articulation:${[...ids].sort().join(',')}:${articulation}`)
  }

  const selectedArticulations = [...new Set(selectedNotes().map(note => note.articulation || 'smart'))]
  const selectedArticulation = selectedArticulations.length === 1 ? selectedArticulations[0] : (selectedArticulations.length ? 'mixed' : 'smart')

  function moveSelectedNotesBy(deltaTicks: number, pitchDelta: number) {
    const selected = selectedNotes()
    if (!clip || !selected.length) return false
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return false
    }
    const minStart = Math.min(...selected.map(note => note.start_ticks))
    const maxEnd = Math.max(...selected.map(note => note.start_ticks + note.duration_ticks))
    const minPitch = Math.min(...selected.map(note => note.pitch))
    const maxPitch = Math.max(...selected.map(note => note.pitch))
    const clampedTicks = Math.max(-minStart, Math.min(Math.max(0, clip.duration_ticks - maxEnd), deltaTicks))
    const clampedPitch = Math.max(MIN_PITCH - minPitch, Math.min(MAX_PITCH - maxPitch, pitchDelta))
    const ids = new Set(activeSelectedNoteIds)
    const folded = foldedScalePitches()
    const foldedTargets = new Map<string, number>()
    let foldedMoved = false
    if (folded && Math.abs(pitchDelta) === 1) {
      const indices = selected.map(note => folded.indexOf(note.pitch))
      if (indices.every(index => index >= 0)) {
        const direction = pitchDelta > 0 ? -1 : 1
        const minimum = Math.min(...indices)
        const maximum = Math.max(...indices)
        const rowDelta = direction < 0
          ? Math.max(-minimum, Math.min(0, direction))
          : Math.min(folded.length - 1 - maximum, Math.max(0, direction))
        selected.forEach((note, index) => foldedTargets.set(note.id, folded[indices[index] + rowDelta]))
        foldedMoved = rowDelta !== 0
      }
    }
    mutateClip(mutable => {
      for (const note of mutable.notes) {
        if (!ids.has(note.id)) continue
        note.start_ticks += clampedTicks
        note.pitch = foldedTargets.get(note.id) ?? note.pitch + clampedPitch
      }
      mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    }, false)
    return clampedTicks !== 0 || clampedPitch !== 0 || foldedMoved
  }

  function resizeSelectedNotesBy(deltaTicks: number) {
    const selected = selectedNotes()
    if (!clip || !selected.length) return false
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return false
    }
    const minDuration = Math.min(...selected.map(note => note.duration_ticks))
    const maxRoom = Math.max(0, Math.min(...selected.map(note => clip.duration_ticks - (note.start_ticks + note.duration_ticks))))
    const clamped = Math.max(-(minDuration - 1), Math.min(maxRoom, deltaTicks))
    const ids = new Set(selected.map(note => note.id))
    mutateClip(mutable => {
      for (const note of mutable.notes) if (ids.has(note.id)) note.duration_ticks += clamped
    }, false)
    return clamped !== 0
  }

  function copySelectedControlPoints() {
    if (!clip) return false
    const selected = selectedControllerEntries()
    if (!selected.length) return false
    controlClipboardRef.current = buildControllerClipboard(
      selected.map(entry => ({ key: entry.key, id: entry.point.id, tick: entry.point.tick, value: entry.point.value })),
      activeControlKey,
    )
    clipboardFocusRef.current = 'controller'
    setControlClipboardVersion(version => version + 1)
    persistGmClipboard()
    return true
  }

  function controllerPasteProblem(clipboardOverride?: GeneralMidiControllerClipboard | null) {
    const clipboard = clipboardOverride === undefined ? controlClipboardRef.current : clipboardOverride
    if (!clipboard) return t('copy controller anchors first')
    if (!clip) return t('open a MIDI clip first')
    if (isTrackFrozen) return frozenMessage()
    const localPlayhead = Math.round(props.playheadTicks - clip.start_ticks)
    if (localPlayhead < 0 || localPlayhead > clip.duration_ticks) return t('move the playhead inside this clip before pasting controller anchors')
    if (localPlayhead + clipboard.spanTicks > clip.duration_ticks) return t('copied controller range does not fit inside this clip at the playhead')
    return null
  }

  function pasteCopiedControlPoints(overrideClipboard?: GeneralMidiControllerClipboard | null) {
    const clipboard = overrideClipboard === undefined ? controlClipboardRef.current : overrideClipboard
    const problem = clipboard ? controllerPasteProblem(clipboard) : t('copy controller anchors first')
    if (problem || !clipboard || !clip) {
      setClipboardError(problem || t('copy controller anchors first'))
      return false
    }
    const start = Math.round(props.playheadTicks - clip.start_ticks)
    const end = start + clipboard.spanTicks
    const pastedLayers = controllerClipboardLayers(clipboard).map(layer => ({
      key: layer.key,
      points: layer.points.map(point => ({
        id: `midicc_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
        tick: start + point.tick,
        value: point.value,
      })),
    }))
    ensureControllerLanesVisible(pastedLayers.map(layer => layer.key))
    mutateClip(mutable => {
      mutable.controller_curves ||= {}
      for (const layer of pastedLayers) {
        const existing = mutable.controller_curves[layer.key] || []
        const kept = existing.filter(point => point.tick < start || point.tick > end)
        const next = [...kept, ...layer.points].sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
        mutable.controller_curves[layer.key] = next
      }
    }, false)
    setSelectedControlIds(pastedLayers.flatMap(layer => layer.points.map(point => point.id)))
    setClipboardError('')
    return true
  }

  function deleteSelectedControlPoints() {
    if (!clip || !selectedControlIds.length) return false
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return false
    }
    const ids = new Set(selectedControlIds)
    const keys = [...new Set(selectedControllerEntries().map(entry => entry.key))]
    if (!keys.length) return false
    mutateClip(mutable => {
      mutable.controller_curves ||= {}
      for (const key of keys) {
        const kept = (mutable.controller_curves[key] || []).filter(point => !ids.has(point.id))
        if (kept.length) mutable.controller_curves[key] = kept
        else delete mutable.controller_curves[key]
      }
    }, false)
    setSelectedControlIds([])
    return true
  }

  function hitControlPoint(x: number, y: number, height: number, laneIndex = activeLaneIndex, key = activeControlKey) {
    if (!clip) return null
    return controlPoints(key).find(point => {
      const px = xForLocal(point.tick)
      const py = yForControlValue(point.value, height, key, laneIndex)
      return Math.abs(px - x) <= 7 && Math.abs(py - y) <= 8
    }) || null
  }

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    const canvas = canvasRef.current
    const parent = canvas?.parentElement
    if (!canvas || !parent) return
    const draw = () => {
      const cached = wrapSizeRef.current
      const rect = cached.width > 0 && cached.height > 0 ? cached : parent.getBoundingClientRect()
      if (cached.width <= 0 || cached.height <= 0) wrapSizeRef.current = { width: rect.width, height: rect.height }
      const width = Math.max(320, Math.floor(rect.width))
      const height = Math.max(220, Math.floor(rect.height))
      const dpr = window.devicePixelRatio || 1
      const pixelWidth = Math.max(1, Math.floor(width * dpr))
      const pixelHeight = Math.max(1, Math.floor(height * dpr))
      if (canvas.width !== pixelWidth) canvas.width = pixelWidth
      if (canvas.height !== pixelHeight) canvas.height = pixelHeight
      if (canvas.style.width !== `${width}px`) canvas.style.width = `${width}px`
      if (canvas.style.height !== `${height}px`) canvas.style.height = `${height}px`
      const ctx = canvas.getContext('2d')!
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.fillStyle = '#121316'
      ctx.fillRect(0, 0, width, height)
      const noteAreaBottom = height - controllerAreaHeight()
      const rowHeight = 12
      const visibleRows = Math.max(1, Math.floor((noteAreaBottom - RULER_HEIGHT) / rowHeight))
      ctx.fillStyle = '#15161a'
      ctx.fillRect(0, 0, width, RULER_HEIGHT)
      ctx.fillStyle = '#15161a'
      ctx.fillRect(0, RULER_HEIGHT, KEY_WIDTH, noteAreaBottom - RULER_HEIGHT)
      if (!clip) {
        ctx.fillStyle = '#8f95a4'
        ctx.font = '500 13px Inter, system-ui, sans-serif'
        ctx.fillText(props.track.type === 'ai_instrument' ? t('No AI instrument clip selected') : t('No General MIDI clip selected'), KEY_WIDTH + 30, 92)
        return
      }
      const trackColor = props.track.color || '#38bdf8'
      const gridWidth = Math.max(0, width - KEY_WIDTH)
      const noteAreaHeight = Math.max(0, noteAreaBottom - RULER_HEIGHT)
      const controllerAreaHeightPx = Math.max(0, height - noteAreaBottom)

      ctx.save()
      ctx.beginPath()
      ctx.rect(KEY_WIDTH, RULER_HEIGHT, gridWidth, noteAreaHeight)
      ctx.clip()

      const clipStartX = absoluteX(clip.start_ticks)
      const clipEndX = absoluteX(clip.start_ticks + clip.duration_ticks)
      ctx.fillStyle = 'rgba(255, 255, 255, 0.02)'
      ctx.fillRect(Math.max(KEY_WIDTH, clipStartX), RULER_HEIGHT, Math.max(0, Math.min(width, clipEndX) - Math.max(KEY_WIDTH, clipStartX)), noteAreaBottom - RULER_HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.14)'
      ctx.beginPath(); ctx.moveTo(clipStartX, RULER_HEIGHT); ctx.lineTo(clipStartX, noteAreaBottom); ctx.moveTo(clipEndX, RULER_HEIGHT); ctx.lineTo(clipEndX, noteAreaBottom); ctx.stroke()
      for (let row = 0; row <= visibleRows; row++) {
        const pitch = pitchForRow(row)
        if (!Number.isFinite(pitch) || pitch < MIN_PITCH) break
        const y = RULER_HEIGHT + row * rowHeight
        ctx.fillStyle = blackKey(pitch) ? '#0e1623' : '#18191e'
        ctx.fillRect(KEY_WIDTH, y, width - KEY_WIDTH, rowHeight)
        const rowY = Math.floor(y) + 0.5
        ctx.strokeStyle = pitch % 12 === 0 ? 'rgba(255, 255, 255, 0.10)' : 'rgba(255, 255, 255, 0.035)'
        ctx.beginPath(); ctx.moveTo(KEY_WIDTH, rowY); ctx.lineTo(width, rowY); ctx.stroke()
      }
      if (scaleBackgroundEnabled && scaleMode === 'scale') {
        const pcs = new Set(scalePitchClasses(scaleRoot, scaleType))
        for (let pitch = MIN_PITCH; pitch <= MAX_PITCH; pitch++) {
          if (!pcs.has(pitch % 12)) continue
          const y = yForPitch(pitch, rowHeight)
          if (y + rowHeight < RULER_HEIGHT || y > noteAreaBottom) continue
          ctx.fillStyle = '#5aa7ff17'
          ctx.fillRect(KEY_WIDTH, y, width - KEY_WIDTH, rowHeight)
        }
      }
      if (scaleBackgroundEnabled && scaleMode === 'chord') {
        for (const event of expandedChordEvents(props.project)) {
          const x1 = absoluteX(event.startTicks)
          const x2 = absoluteX(event.startTicks + event.durationTicks)
          if (x2 < KEY_WIDTH || x1 > width) continue
          const pcs = new Set(chordPitchClasses(event.chord))
          for (let pitch = MIN_PITCH; pitch <= MAX_PITCH; pitch++) {
            if (!pcs.has(pitch % 12)) continue
            const y = yForPitch(pitch, rowHeight)
            if (y + rowHeight < RULER_HEIGHT || y > noteAreaBottom) continue
            ctx.fillStyle = '#3ddbbd1f'
            ctx.fillRect(Math.max(KEY_WIDTH, x1), y, Math.min(width, x2) - Math.max(KEY_WIDTH, x1), rowHeight)
          }
        }
      }
      const liveScroll = scrollTicksRef.current
      const startBar = barForTick(props.project, Math.max(0, liveScroll))
      const endTick = liveScroll + ((width - KEY_WIDTH) / props.timeline.pxPerBeat) * ppq
      for (let bar = startBar; ticksForBar(props.project, bar) < endTick + ppq * 4; bar++) {
        const barTick = ticksForBar(props.project, bar)
        const x = Math.floor(absoluteX(barTick)) + 0.5
        ctx.setLineDash([])
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.12)'
        ctx.beginPath(); ctx.moveTo(x, RULER_HEIGHT); ctx.lineTo(x, noteAreaBottom); ctx.stroke()
        const signature = signatureAtTick(props.project, barTick)
        const beatUnit = beatUnitTicks(props.project, barTick)
        for (let beat = 1; beat < signature.numerator; beat++) {
          const bx = Math.floor(absoluteX(barTick + beat * beatUnit)) + 0.5
          if (bx < x + 3 || bx > width) continue
          ctx.setLineDash([2, 3])
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.055)'
          ctx.beginPath(); ctx.moveTo(bx, RULER_HEIGHT); ctx.lineTo(bx, noteAreaBottom); ctx.stroke()
        }
      }
      ctx.setLineDash([])

      const displayedNoteIds = new Set(displayedNoteSelection(height))
      for (const note of visibleNotes()) {
        const x1 = xForLocal(note.start_ticks)
        const end = Math.min(note.start_ticks + note.duration_ticks, clip.duration_ticks)
        const x2 = xForLocal(end)
        if (x2 < KEY_WIDTH || x1 > width) continue
        const y = yForPitch(note.pitch, rowHeight)
        const selected = displayedNoteIds.has(note.id)
        const pitchRowVisible = Number.isFinite(y) && y + rowHeight >= RULER_HEIGHT && y <= noteAreaBottom
        if (pitchRowVisible) {
          const drawX = Math.max(KEY_WIDTH, x1)
          const drawW = Math.max(3, x2 - drawX)
          const velAlpha = selected ? 1 : 0.45 + (Math.max(1, Math.min(127, note.velocity)) / 127) * 0.55
          ctx.save()
          ctx.globalAlpha = velAlpha
          ctx.fillStyle = selected ? '#f0f5ff' : trackColor
          ctx.beginPath(); ctx.roundRect(drawX, y + 1.2, drawW, rowHeight - 2.4, 2.5); ctx.fill()
          ctx.restore()
          ctx.strokeStyle = selected ? '#ffffff' : 'rgba(12, 18, 28, 0.55)'
          ctx.lineWidth = selected ? 1.25 : 1
          ctx.beginPath(); ctx.roundRect(drawX, y + 1.2, drawW, rowHeight - 2.4, 2.5); ctx.stroke()
          ctx.lineWidth = 1
          const articulation = note.articulation || 'smart'
          if (props.track.type === 'ai_instrument' && articulation !== 'smart' && articulation !== 'general' && drawW >= 34) {
            ctx.fillStyle = '#0e1420'
            ctx.font = '600 8.5px Inter, system-ui, sans-serif'
            const label = { legato: 'Leg', glissando: 'Gli', pizzicato: 'Piz', tremolo: 'Tre', scoop: 'Sco', 'arp-fall': 'Arp', mute: 'Mut' }[articulation] || ''
            if (label) ctx.fillText(label, drawX + 4, y + rowHeight - 3)
          } else if (drawW >= 26) {
            ctx.fillStyle = selected ? '#0d1422' : 'rgba(11, 17, 27, 0.88)'
            ctx.font = '600 8.5px Inter, system-ui, sans-serif'
            ctx.fillText(midiNoteName(note.pitch, keySig.root, keySig.scale), drawX + 4, y + rowHeight - 3)
          }
        }
      }
      if (noteMarquee) {
        const left = Math.min(noteMarquee.startX, noteMarquee.currentX)
        const right = Math.max(noteMarquee.startX, noteMarquee.currentX)
        const top = Math.min(noteMarquee.startY, noteMarquee.currentY)
        const bottom = Math.max(noteMarquee.startY, noteMarquee.currentY)
        ctx.fillStyle = '#5aa7ff1c'
        ctx.fillRect(left, top, right - left, bottom - top)
        ctx.strokeStyle = '#8fc4ff'
        ctx.setLineDash([4, 3])
        ctx.strokeRect(left + .5, top + .5, right - left, bottom - top)
        ctx.setLineDash([])
      }
      if (clip.disabled) {
        ctx.fillStyle = '#05070b90'
        ctx.fillRect(KEY_WIDTH, RULER_HEIGHT, width - KEY_WIDTH, noteAreaBottom - RULER_HEIGHT)
        ctx.fillStyle = '#c1c8d9'
        ctx.font = '12px Inter'
        ctx.fillText(t('Clip disabled — editable but silent'), KEY_WIDTH + 22, RULER_HEIGHT + 30)
      }
      ctx.restore()

      ctx.save()
      ctx.beginPath()
      ctx.rect(KEY_WIDTH, 0, gridWidth, RULER_HEIGHT)
      ctx.clip()
      ctx.font = '500 9.5px Inter, system-ui, sans-serif'
      for (let bar = startBar; ticksForBar(props.project, bar) < endTick + ppq * 4; bar++) {
        const barTick = ticksForBar(props.project, bar)
        const x = Math.floor(absoluteX(barTick)) + 0.5
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.12)'
        ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, RULER_HEIGHT); ctx.stroke()
        ctx.fillStyle = '#8f95a4'
        if (x >= KEY_WIDTH - 2) ctx.fillText(String(bar + 1), x + 4, 16)
      }
      ctx.restore()

      ctx.fillStyle = '#0b111b'
      ctx.fillRect(KEY_WIDTH, noteAreaBottom, width - KEY_WIDTH, height - noteAreaBottom)
      ctx.fillStyle = '#15161a'
      ctx.fillRect(0, noteAreaBottom, KEY_WIDTH, height - noteAreaBottom)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'
      ctx.beginPath(); ctx.moveTo(KEY_WIDTH, Math.floor(noteAreaBottom) + .5); ctx.lineTo(width, Math.floor(noteAreaBottom) + .5); ctx.stroke()
      const velocityLaneIndex = controlLanes.findIndex(lane => lane.key === 'velocity')

      ctx.save()
      ctx.beginPath()
      ctx.rect(KEY_WIDTH, noteAreaBottom, gridWidth, controllerAreaHeightPx)
      ctx.clip()
      if (velocityLaneIndex >= 0) {
        for (const note of visibleNotes()) {
          const x1 = xForLocal(note.start_ticks)
          const end = Math.min(note.start_ticks + note.duration_ticks, clip.duration_ticks)
          const x2 = xForLocal(end)
          if (x2 < KEY_WIDTH || x1 > width) continue
          const y = yForPitch(note.pitch, rowHeight)
          if (!Number.isFinite(y)) continue
          const selected = displayedNoteIds.has(note.id)
          const bounds = laneBounds(velocityLaneIndex, height)
          const velocityHeight = (note.velocity / 127) * (laneHeight(velocityLaneIndex) - 13)
          const drawX = Math.max(KEY_WIDTH, x1)
          const drawW = Math.max(3, x2 - drawX)
          ctx.fillStyle = selected ? '#ffffff' : `${trackColor}80`
          ctx.fillRect(drawX, bounds.bottom - velocityHeight - 5, drawW, velocityHeight)
        }
      }
      controlLanes.forEach((lane, laneIndex) => {
        const key = lane.key
        const kind = laneKind(key)
        const bounds = laneBounds(laneIndex, height)
        const laneTop = bounds.top + 7
        const laneBottom = bounds.bottom - 8
        const active = laneIndex === activeLaneIndex
        if (active) {
          ctx.fillStyle = 'rgba(255, 255, 255, 0.025)'
          ctx.fillRect(KEY_WIDTH, bounds.top + 1, width - KEY_WIDTH, laneHeight(laneIndex) - 2)
        }
        ctx.strokeStyle = active ? 'rgba(255, 255, 255, 0.16)' : 'rgba(255, 255, 255, 0.06)'
        ctx.beginPath(); ctx.moveTo(KEY_WIDTH, bounds.top + .5); ctx.lineTo(width, bounds.top + .5); ctx.moveTo(KEY_WIDTH, laneTop); ctx.lineTo(width, laneTop); ctx.moveTo(KEY_WIDTH, laneBottom); ctx.lineTo(width, laneBottom); ctx.stroke()
        if (kind !== 'velocity') {
          const points = controlPoints(key)
          const defaultY = yForControlValue(0, height, key, laneIndex)
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.12)'
          ctx.setLineDash([3, 4])
          ctx.beginPath(); ctx.moveTo(KEY_WIDTH, defaultY); ctx.lineTo(width, defaultY); ctx.stroke()
          ctx.setLineDash([])
          if (points.length) {
            ctx.strokeStyle = active ? trackColor : `${trackColor}99`
            ctx.lineWidth = active ? 1.8 : 1.2
            ctx.beginPath()
            points.forEach((point, index) => {
              const px = xForLocal(point.tick)
              const py = yForControlValue(point.value, height, key, laneIndex)
              if (index === 0) ctx.moveTo(px, py)
              else ctx.lineTo(px, py)
            })
            ctx.stroke()
            ctx.lineWidth = 1
            if (tool !== 'pencil') {
              const selectedIds = new Set(displayedControlSelection(height))
              for (const point of points) {
                const px = xForLocal(point.tick)
                const py = yForControlValue(point.value, height, key, laneIndex)
                if (px < KEY_WIDTH - 5 || px > width + 5) continue
                const selected = selectedIds.has(point.id)
                ctx.fillStyle = selected ? '#ffffff' : '#d8e0ef'
                ctx.beginPath(); ctx.arc(px, py, selected ? 4 : 3, 0, Math.PI * 2); ctx.fill()
                ctx.strokeStyle = trackColor; ctx.stroke()
              }
            }
          }
        }
      })
      if (controlMarquee) {
        const left = Math.min(controlMarquee.startX, controlMarquee.currentX)
        const right = Math.max(controlMarquee.startX, controlMarquee.currentX)
        const top = Math.min(controlMarquee.startY, controlMarquee.currentY)
        const bottom = Math.max(controlMarquee.startY, controlMarquee.currentY)
        ctx.fillStyle = '#5aa7ff22'
        ctx.fillRect(left, top, right - left, bottom - top)
        ctx.strokeStyle = '#8fc4ff'
        ctx.setLineDash([4, 3])
        ctx.strokeRect(left + .5, top + .5, right - left, bottom - top)
        ctx.setLineDash([])
      }
      ctx.restore()

      controlLanes.forEach((lane, laneIndex) => {
        const key = lane.key
        const kind = laneKind(key)
        const bounds = laneBounds(laneIndex, height)
        const active = laneIndex === activeLaneIndex
        ctx.fillStyle = active ? '#e2e6ef' : '#7c8392'
        ctx.font = '600 9px Inter, system-ui, sans-serif'
        const laneLabel = kind === 'velocity' ? t('Velocity') : kind === 'pitch_bend' ? t('Pitch Bend') : key === 'cc1' ? t('Modulation') : kind === 'vibrato' ? t('Vibrato') : kind === 'brightness' ? t('Brightness') : kind === 'volume' ? t('Volume') : kind === 'attack' ? t('Attack') : `CC ${Number(key.slice(2)) || 0}`
        ctx.fillText(laneLabel, 7, bounds.top + 13)
      })

      ctx.save()
      ctx.beginPath()
      ctx.rect(0, RULER_HEIGHT, KEY_WIDTH, noteAreaHeight)
      ctx.clip()
      for (let row = 0; row <= visibleRows; row++) {
        const pitch = pitchForRow(row)
        if (!Number.isFinite(pitch) || pitch < MIN_PITCH) break
        const y = RULER_HEIGHT + row * rowHeight
        const rowY = Math.floor(y) + 0.5
        ctx.fillStyle = '#15161a'
        ctx.fillRect(0, y, 36, rowHeight)
        const isOctave = pitch % 12 === 0
        ctx.fillStyle = isOctave ? '#9ba1ae' : '#565b68'
        ctx.font = isOctave ? '600 9.5px Inter, system-ui, sans-serif' : '500 8.5px Inter, system-ui, sans-serif'
        if (isOctave || rowHeight >= 12) ctx.fillText(midiNoteName(pitch, keySig.root, keySig.scale), 5, y + rowHeight - 2.5)
        if (blackKey(pitch)) {
          ctx.fillStyle = '#eceff4'
          ctx.fillRect(58, y, 16, rowHeight)
          ctx.fillStyle = '#15161a'
          ctx.fillRect(36, y, 23, rowHeight)
        } else {
          ctx.fillStyle = '#eceff4'
          ctx.fillRect(36, y, 38, rowHeight)
          ctx.strokeStyle = '#181a20'
          ctx.beginPath(); ctx.moveTo(36, rowY); ctx.lineTo(KEY_WIDTH, rowY); ctx.stroke()
        }
      }
      ctx.restore()

      ctx.strokeStyle = 'rgba(255, 255, 255, 0.12)'
      ctx.beginPath(); ctx.moveTo(KEY_WIDTH - .5, RULER_HEIGHT); ctx.lineTo(KEY_WIDTH - .5, height); ctx.stroke()
    }
    drawRef.current = draw
    draw()
  }, [props.project, props.timeline.pxPerBeat, props.timeline.gridDivision, props.timeline.gridMode, clip, notes, selectedNoteIds, selectedControlIds, controlMarquee, noteMarquee, topPitch, controlLanes, scaleMode, scaleBackgroundEnabled, scaleRoot, scaleType, scaleFoldEnabled, scaleFoldActive, foldedPitchClasses, foldCanvasWidth, activeControlLaneId, activeLaneIndex, laneKey, otherController, tool, wrapResizeVersion, locale, t])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    const canvas = canvasRef.current
    const parent = canvas?.parentElement
    if (!canvas || !parent) return
    const syncSize = () => {
      const rect = parent.getBoundingClientRect()
      if (rect.width !== wrapSizeRef.current.width || rect.height !== wrapSizeRef.current.height) {
        wrapSizeRef.current = { width: rect.width, height: rect.height }
        setWrapResizeVersion(version => version + 1)
      }
    }
    syncSize()
    const observer = new ResizeObserver(syncSize)
    observer.observe(parent)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    return subscribeTimelineScroll((nextScroll, sourceId) => {
      if (sourceId && sourceId !== 'gm-editor') return
      scrollTicksRef.current = nextScroll
      drawRef.current()
      const el = playheadOverlayRef.current
      if (el) {
        const px = KEY_WIDTH + ((playheadTicksRef.current - nextScroll) / ppqRef.current) * pxPerBeatRef.current
        el.style.display = px >= KEY_WIDTH ? '' : 'none'
        el.style.transform = `translateX(${px}px)`
      }
    })
  }, [])

  function point(event: React.PointerEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top, width: rect.width, height: rect.height }
  }

  function hitNote(x: number, y: number, height: number) {
    if (!clip) return null
    const noteAreaBottom = height - controllerAreaHeight()
    if (y < RULER_HEIGHT || y >= noteAreaBottom) return null
    const rowHeight = 12
    for (const note of [...visibleNotes()].reverse()) {
      const x1 = xForLocal(note.start_ticks)
      const x2 = xForLocal(Math.min(note.start_ticks + note.duration_ticks, clip.duration_ticks))
      const ny = yForPitch(note.pitch, rowHeight)
      if (x >= x1 && x <= x2 && y >= ny && y <= ny + rowHeight) {
        const w = x2 - x1
        const handleW = Math.min(5, Math.max(2, Math.floor(w / 4)))
        return { note, edge: w > 6 && x >= x2 - handleW ? 'right' as const : 'body' as const }
      }
    }
    return null
  }

  function hitVelocityNote(x: number) {
    if (!clip) return null
    for (const note of [...visibleNotes()].reverse()) {
      if (!pitchVisibleWhenFolded(note.pitch)) continue
      const x1 = xForLocal(note.start_ticks)
      const x2 = xForLocal(Math.min(note.start_ticks + note.duration_ticks, clip.duration_ticks))
      if (x >= x1 && x <= x2) return note
    }
    return null
  }

  function eraseControlNearTick(key: string, tick: number) {
    const radius = Math.max(6, Math.round((10 / Math.max(1, props.timeline.pxPerBeat)) * ppq))
    mutateControlCurve(key, points => {
      for (let index = points.length - 1; index >= 0; index -= 1) {
        if (Math.abs(points[index].tick - tick) <= radius) points.splice(index, 1)
      }
    }, true)
  }

  function onPointerDown(event: React.PointerEvent) {
    if (!clip) return
    suppressSelectDoubleClickRef.current = false
    if (event.button === 2 && !dragRef.current && !controlDragRef.current && !controlMarqueeRef.current && !noteMarqueeRef.current) {
      rightPressRef.current = { x: event.clientX, y: event.clientY }
    }
    const pos = point(event)
    const previousEmptyGridClick = emptyGridClickRef.current
    emptyGridClickRef.current = null
    const noteAreaBottom = pos.height - controllerAreaHeight()
    if (pos.x < KEY_WIDTH) {
      if (event.button === 0 && pos.y >= RULER_HEIGHT && pos.y < noteAreaBottom) audition(pitchForY(pos.y, 12), true)
      return
    }
    const controlLaneIndex = laneIndexForY(pos.y, pos.height)
    if (controlLaneIndex >= 0) {
      const lane = controlLanes[controlLaneIndex]
      if (!lane) return
      if (event.button === 2 && lane.key !== 'velocity') {
        if (dragRef.current || controlDragRef.current || controlMarqueeRef.current || noteMarqueeRef.current) return
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        if (otherCcInputRef.current && document.activeElement === otherCcInputRef.current) {
          const parsedCc = Number(otherCcInput.trim())
          const nextCc = Number.isFinite(parsedCc) && otherCcInput.trim() ? Math.max(0, Math.min(127, Math.round(parsedCc))) : otherController
          const keyChanged = `cc${nextCc}` !== activeControlKey
          otherCcInputRef.current.blur()
          if (keyChanged) {
            rightPressRef.current = null
            return
          }
        }
        const key = lane.key
        const tick = Math.max(0, Math.min(clip.duration_ticks, Math.round(localTickForX(pos.x))))
        setActiveControlLaneId(lane.id)
        canvasRef.current?.setPointerCapture(event.pointerId)
        props.beginTransaction()
        controlDragRef.current = { mode: 'erase', key, button: 2, laneIndex: controlLaneIndex, lastTick: tick }
        return
      }
      if (event.button !== 0) return
      if (dragRef.current || controlDragRef.current || controlMarqueeRef.current || noteMarqueeRef.current) return
      canvasRef.current?.setPointerCapture(event.pointerId)
      if (otherCcInputRef.current && document.activeElement === otherCcInputRef.current) {
        const parsedCc = Number(otherCcInput.trim())
        const nextCc = Number.isFinite(parsedCc) && otherCcInput.trim() ? Math.max(0, Math.min(127, Math.round(parsedCc))) : otherController
        const keyChanged = `cc${nextCc}` !== activeControlKey
        otherCcInputRef.current.blur()
        if (keyChanged) return
      }
      setActiveControlLaneId(lane.id)
      if (lane.key === 'velocity') {
        const note = hitVelocityNote(pos.x)
        if (!note) return
        setSelectedControlIds([])
        setSelectedNoteIds([note.id])
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        props.beginTransaction()
        dragRef.current = { mode: 'velocity', noteId: note.id, startX: pos.x, startY: pos.y, originalStart: note.start_ticks, originalDuration: note.duration_ticks, originalPitch: note.pitch, originalVelocity: note.velocity }
        return
      }
      const key = lane.key
      const tick = Math.max(0, Math.min(clip.duration_ticks, Math.round(localTickForX(pos.x))))
      const value = controlValueForY(pos.y, pos.height, key, controlLaneIndex)
      const hitPoint = hitControlPoint(pos.x, pos.y, pos.height, controlLaneIndex, key)
      if (tool === 'erase') {
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        props.beginTransaction()
        controlDragRef.current = { mode: 'erase', key, button: 0, laneIndex: controlLaneIndex, lastTick: tick }
        if (hitPoint) {
          mutateControlCurve(key, points => {
            const index = points.findIndex(point => point.id === hitPoint.id)
            if (index >= 0) points.splice(index, 1)
          }, true)
        } else {
          eraseControlNearTick(key, tick)
        }
        return
      }
      if (tool === 'pencil') {
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        props.beginTransaction()
        controlDragRef.current = { mode: 'draw', key, laneIndex: controlLaneIndex, lastTick: tick }
        upsertControlPoint(key, tick, value, true)
        return
      }
      if (hitPoint) {
        setSelectedNoteIds([])
        const dragIds = selectedControlIds.includes(hitPoint.id) ? selectedControlIds : [hitPoint.id]
        if (!selectedControlIds.includes(hitPoint.id)) setSelectedControlIds([hitPoint.id])
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        const originalPoints = selectedControllerEntries(dragIds)
          .map(entry => ({ id: entry.point.id, key: entry.key, laneIndex: entry.laneIndex, tick: entry.point.tick, value: entry.point.value }))
        props.beginTransaction()
        controlDragRef.current = { mode: 'point', key, laneIndex: controlLaneIndex, pointId: hitPoint.id, startX: pos.x, startY: pos.y, originalPoints }
      } else if (tool === 'select') {
        setSelectedNoteIds([])
        const additive = event.ctrlKey || event.metaKey
        const marquee = { laneIndex: controlLaneIndex, key, startX: pos.x, startY: pos.y, currentX: pos.x, currentY: pos.y, additive, baseIds: additive ? selectedControlIds : [] }
        controlMarqueeRef.current = marquee
        setControlMarquee(marquee)
      }
      return
    }
    if (event.button !== 0) return
    if (dragRef.current || controlDragRef.current || controlMarqueeRef.current || noteMarqueeRef.current) return
    canvasRef.current?.setPointerCapture(event.pointerId)
    if (pos.y < RULER_HEIGHT) {
      props.onSeek(Math.max(0, Math.round(clip.start_ticks + localTickForX(pos.x))))
      return
    }
    const hit = hitNote(pos.x, pos.y, pos.height)
    if (hit) {
      if (tool === 'erase') {
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        mutateClip(mutable => { mutable.notes = mutable.notes.filter(note => note.id !== hit.note.id) }, false)
        setSelectedNoteIds(ids => ids.filter(id => id !== hit.note.id))
        return
      }
      setSelectedControlIds([])
      const additive = event.ctrlKey || event.metaKey
      if (event.shiftKey && activeSelectedNoteIds.length) {
        const ordered = orderedClipNotes()
        const anchorId = activeSelectedNoteIds[0]
        const anchorIndex = ordered.findIndex(note => note.id === anchorId)
        const hitIndex = ordered.findIndex(note => note.id === hit.note.id)
        if (anchorIndex >= 0 && hitIndex >= 0) {
          const [from, to] = anchorIndex <= hitIndex ? [anchorIndex, hitIndex] : [hitIndex, anchorIndex]
          setSelectedNoteIds(ordered.slice(from, to + 1).map(note => note.id))
          return
        }
      }
      let dragIds = activeSelectedNoteIds.includes(hit.note.id) ? activeSelectedNoteIds : [hit.note.id]
      if (additive) {
        const wasSelected = activeSelectedNoteIds.includes(hit.note.id)
        if (isTrackFrozen) {
          pendingAdditiveNoteRef.current = null
          setSelectedNoteIds(wasSelected ? activeSelectedNoteIds.filter(id => id !== hit.note.id) : [...activeSelectedNoteIds, hit.note.id])
        } else {
          dragIds = wasSelected ? activeSelectedNoteIds : [...activeSelectedNoteIds, hit.note.id]
          pendingAdditiveNoteRef.current = { noteId: hit.note.id, wasSelected, startX: pos.x, startY: pos.y }
          if (!wasSelected) setSelectedNoteIds(dragIds)
        }
      } else if (!activeSelectedNoteIds.includes(hit.note.id)) {
        setSelectedNoteIds([hit.note.id])
      }
      audition(hit.note.pitch, true)
      if (isTrackFrozen) return
      const originalNotes = visibleNotes()
        .filter(note => dragIds.includes(note.id))
        .map(note => ({ id: note.id, start: note.start_ticks, duration: note.duration_ticks, pitch: note.pitch, velocity: note.velocity }))
      props.beginTransaction()
      dragRef.current = { mode: hit.edge === 'right' ? 'resize' : 'move', noteId: hit.note.id, noteIds: dragIds, startX: pos.x, startY: pos.y, originalStart: hit.note.start_ticks, originalDuration: hit.note.duration_ticks, originalPitch: hit.note.pitch, originalVelocity: hit.note.velocity, originalNotes }
      return
    }
    if (tool === 'select' && pos.y < pos.height - controllerAreaHeight()) {
      setSelectedControlIds([])
      const additive = event.ctrlKey || event.metaKey
      const lastEmptyClick = previousEmptyGridClick
      const secondClick = !!lastEmptyClick && !additive && !event.shiftKey
        && performance.now() - lastEmptyClick.at <= 500
        && Math.hypot(pos.x - lastEmptyClick.x, pos.y - lastEmptyClick.y) <= 8
      if (secondClick) {
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        const rowHeight = 12
        const cell = musicalStep ?? snapStep
        const start = Math.max(0, Math.min(clip.duration_ticks - 1, snapTicksToStep(localTickForX(pos.x), musicalStep)))
        const duration = Math.max(1, Math.min(Math.max(1, Math.floor(cell / 2)), clip.duration_ticks - start))
        if (duration > 0) {
          const pitch = pitchForY(pos.y, rowHeight)
          const id = `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
          props.beginTransaction()
          mutateClip(mutable => {
            mutable.notes.push({ id, start_ticks: start, duration_ticks: duration, pitch, velocity: 96 })
            mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
          }, true)
          audition(pitch, true)
          dragRef.current = { mode: 'create', noteId: id, startX: pos.x, startY: pos.y, originalStart: start, originalDuration: duration, originalPitch: pitch, originalVelocity: 96 }
          setSelectedNoteIds([id])
          suppressSelectDoubleClickRef.current = true
          emptyGridClickRef.current = null
          return
        }
      }
      const marquee = { startX: pos.x, startY: pos.y, currentX: pos.x, currentY: pos.y, additive, baseIds: additive ? selectedNoteIds : [] }
      noteMarqueeRef.current = marquee
      setNoteMarquee(marquee)
      return
    }
    if (tool !== 'pencil') return
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return
    }
    const rowHeight = 12
    const rawTick = localTickForX(pos.x)
    const start = Math.max(0, Math.min(clip.duration_ticks - 1, snapTicksToStep(rawTick, musicalStep)))
    const duration = Math.max(1, Math.min(snapStep, clip.duration_ticks - start))
    if (duration <= 0) return
    const pitch = pitchForY(pos.y, rowHeight)
    const id = `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
    props.beginTransaction()
    mutateClip(mutable => {
      mutable.notes.push({ id, start_ticks: start, duration_ticks: duration, pitch, velocity: 96 })
      mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    }, true)
    audition(pitch, true)
    dragRef.current = { mode: 'create', noteId: id, startX: pos.x, startY: pos.y, originalStart: start, originalDuration: duration, originalPitch: pitch, originalVelocity: 96 }
    setSelectedControlIds([])
    setSelectedNoteIds([id])
  }

  function onPointerMove(event: React.PointerEvent) {
    const noteSelectionMarquee = noteMarqueeRef.current
    if (noteSelectionMarquee) {
      const pos = point(event)
      const next = { ...noteSelectionMarquee, currentX: pos.x, currentY: pos.y }
      noteMarqueeRef.current = next
      setNoteMarquee(next)
      return
    }
    const marquee = controlMarqueeRef.current
    if (marquee) {
      const pos = point(event)
      const next = { ...marquee, currentX: pos.x, currentY: pos.y }
      controlMarqueeRef.current = next
      setControlMarquee(next)
      return
    }
    const controlDrag = controlDragRef.current
    if (controlDrag && clip) {
      const pos = point(event)
      const tick = Math.max(0, Math.min(clip.duration_ticks, Math.round(localTickForX(pos.x))))
      const value = controlValueForY(pos.y, pos.height, controlDrag.key, controlDrag.laneIndex ?? activeLaneIndex)
      if (controlDrag.mode === 'draw') {
        if (controlDrag.lastTick === undefined || Math.abs(tick - controlDrag.lastTick) >= 6 || tick === 0 || tick === clip.duration_ticks) {
          upsertControlPoint(controlDrag.key, tick, value, true)
          controlDrag.lastTick = tick
        }
      } else if (controlDrag.mode === 'erase') {
        eraseControlNearTick(controlDrag.key, tick)
        controlDrag.lastTick = tick
      } else if (controlDrag.pointId) {
        const originals = controlDrag.originalPoints || []
        if (originals.length > 1 && controlDrag.startX !== undefined && controlDrag.startY !== undefined) {
          const rawDeltaTicks = Math.round(((pos.x - controlDrag.startX) / props.timeline.pxPerBeat) * ppq)
          const pixelDeltaY = controlDrag.startY - pos.y
          const minimumTick = Math.min(...originals.map(point => point.tick))
          const maximumTick = Math.max(...originals.map(point => point.tick))
          const deltaTicks = Math.max(-minimumTick, Math.min(Math.max(0, clip.duration_ticks - maximumTick), rawDeltaTicks))
          const keys = [...new Set(originals.map(point => point.key))]
          const valueDeltas = new Map<string, number>()
          for (const key of keys) {
            const keyOriginals = originals.filter(point => point.key === key)
            const range = controlRange(key)
            const rawDeltaValue = controlValueDeltaForPixels(pixelDeltaY, pos.height, key, keyOriginals[0]?.laneIndex ?? controlDrag.laneIndex ?? activeLaneIndex)
            const minimumValue = Math.min(...keyOriginals.map(point => point.value))
            const maximumValue = Math.max(...keyOriginals.map(point => point.value))
            valueDeltas.set(key, Math.max(range.low - minimumValue, Math.min(range.high - maximumValue, rawDeltaValue)))
          }
          mutateClip(mutable => {
            mutable.controller_curves ||= {}
            for (const original of originals) {
              const points = mutable.controller_curves[original.key] || []
              const point = points.find(item => item.id === original.id)
              if (!point) continue
              point.tick = original.tick + deltaTicks
              point.value = original.value + (valueDeltas.get(original.key) || 0)
            }
            for (const key of keys) mutable.controller_curves[key]?.sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
          }, true)
        } else {
          const original = originals[0]
          const curveKey = original?.key || controlDrag.key
          mutateControlCurve(curveKey, points => {
            const point = points.find(item => item.id === controlDrag.pointId)
            if (point) {
              point.tick = tick
              point.value = value
            }
          }, true)
        }
      }
      return
    }
    const drag = dragRef.current
    if (!drag || !clip) return
    const pos = point(event)
    const dragStep = event.ctrlKey || event.metaKey ? null : musicalStep
    const deltaTicks = dragStep === null ? Math.round(((pos.x - drag.startX) / props.timeline.pxPerBeat) * ppq) : Math.round((((pos.x - drag.startX) / props.timeline.pxPerBeat) * ppq) / dragStep) * dragStep
    mutateClip(mutable => {
      const originals = drag.originalNotes || []
      if (drag.mode === 'move' && originals.length) {
        const rowHeight = 12
        const rawPitchDelta = Math.round((drag.startY - pos.y) / rowHeight)
        const minStart = Math.min(...originals.map(note => note.start))
        const maxEnd = Math.max(...originals.map(note => note.start + note.duration))
        const minPitch = Math.min(...originals.map(note => note.pitch))
        const maxPitch = Math.max(...originals.map(note => note.pitch))
        const clampedDeltaTicks = Math.max(-minStart, Math.min(Math.max(0, clip.duration_ticks - maxEnd), deltaTicks))
        const pitchDelta = Math.max(MIN_PITCH - minPitch, Math.min(MAX_PITCH - maxPitch, rawPitchDelta))
        const draggedOriginal = originals.find(note => note.id === drag.noteId) || originals[0]
        const folded = foldedScalePitches()
        const foldedTargets = new Map<string, number>()
        if (folded) {
          const indices = originals.map(original => folded.indexOf(original.pitch))
          if (indices.every(index => index >= 0)) {
            const minIndex = Math.min(...indices)
            const maxIndex = Math.max(...indices)
            const desiredRowDelta = -rawPitchDelta
            const rowDelta = Math.max(-minIndex, Math.min(folded.length - 1 - maxIndex, desiredRowDelta))
            originals.forEach((original, index) => foldedTargets.set(original.id, folded[indices[index] + rowDelta]))
          }
        }
        if (draggedOriginal) {
          const foldedPitch = foldedTargets.get(draggedOriginal.id)
          audition(foldedPitch ?? draggedOriginal.pitch + pitchDelta)
        }
        for (const original of originals) {
          const note = mutable.notes.find(item => item.id === original.id)
          if (!note) continue
          note.start_ticks = original.start + clampedDeltaTicks
          note.duration_ticks = original.duration
          note.pitch = foldedTargets.get(original.id) ?? original.pitch + pitchDelta
        }
        mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      } else if (drag.mode === 'resize' && originals.length) {
        const minDuration = Math.min(...originals.map(note => note.duration))
        const maxRoom = Math.max(0, Math.min(...originals.map(note => clip.duration_ticks - (note.start + note.duration))))
        const clampedDelta = Math.max(-(minDuration - 1), Math.min(maxRoom, deltaTicks))
        for (const original of originals) {
          const note = mutable.notes.find(item => item.id === original.id)
          if (note) note.duration_ticks = original.duration + clampedDelta
        }
      } else if (drag.mode === 'create') {
        const note = mutable.notes.find(item => item.id === drag.noteId)
        if (note && Math.abs(pos.x - drag.startX) >= 4) {
          const step = event.ctrlKey || event.metaKey ? null : musicalStep
          const snappedEnd = snapTicksToStep(localTickForX(pos.x), step)
          const endTick = snappedEnd <= drag.originalStart
            ? Math.min(clip.duration_ticks, Math.max(drag.originalStart + 1, drag.originalStart + drag.originalDuration))
            : Math.min(clip.duration_ticks, snappedEnd)
          note.duration_ticks = Math.max(1, endTick - drag.originalStart)
        }
      } else if (drag.mode === 'velocity') {
        const note = mutable.notes.find(item => item.id === drag.noteId)
        if (note) note.velocity = Math.max(1, Math.min(127, drag.originalVelocity + Math.round((drag.startY - pos.y) * 1.5)))
      }
    }, true)
  }

  function releasePointerCaptureSafe(pointerId: number) {
    try {
      if (canvasRef.current?.hasPointerCapture?.(pointerId)) {
        canvasRef.current.releasePointerCapture(pointerId)
      }
    } catch {
      // Ignore already-released or uncaptured pointers.
    }
  }

  function onPointerUp(event: React.PointerEvent) {
    if (event.button === 2) {
      const start = rightPressRef.current
      rightPressRef.current = null
      if (controlDragRef.current?.mode === 'erase') {
        if (controlDragRef.current.button !== 0) {
          controlDragRef.current = null
          props.endTransaction()
        }
      }
      if (!dragRef.current && !controlDragRef.current && !controlMarqueeRef.current && !noteMarqueeRef.current && start && Math.hypot(event.clientX - start.x, event.clientY - start.y) <= 4) {
        const width = 184
        const height = 138
        setContextMenu({
          x: Math.max(4, Math.min(event.clientX, window.innerWidth - width - 4)),
          y: Math.max(4, Math.min(event.clientY, window.innerHeight - height - 4)),
        })
      }
      if (!dragRef.current && !controlDragRef.current && !controlMarqueeRef.current && !noteMarqueeRef.current && event.buttons === 0) {
        releasePointerCaptureSafe(event.pointerId)
      }
      return
    }
    if (event.button !== 0) {
      if (!dragRef.current && !controlDragRef.current && !controlMarqueeRef.current && !noteMarqueeRef.current && event.buttons === 0) {
        releasePointerCaptureSafe(event.pointerId)
      }
      return
    }
    const noteSelectionMarquee = noteMarqueeRef.current
    if (noteSelectionMarquee) {
      const pos = point(event)
      const finalMarquee = { ...noteSelectionMarquee, currentX: pos.x, currentY: pos.y }
      const moved = Math.hypot(finalMarquee.currentX - finalMarquee.startX, finalMarquee.currentY - finalMarquee.startY) > 3
      if (moved) {
        const marqueeIds = noteIdsInMarquee(finalMarquee, pos.height)
        setSelectedNoteIds([...new Set([...finalMarquee.baseIds, ...marqueeIds])])
        emptyGridClickRef.current = null
      } else if (!finalMarquee.additive) {
        setSelectedNoteIds([])
        emptyGridClickRef.current = { at: performance.now(), x: finalMarquee.currentX, y: finalMarquee.currentY }
      } else {
        emptyGridClickRef.current = null
      }
      noteMarqueeRef.current = null
      setNoteMarquee(null)
      releasePointerCaptureSafe(event.pointerId)
      return
    }
    const marquee = controlMarqueeRef.current
    if (marquee) {
      const pos = point(event)
      const finalMarquee = { ...marquee, currentX: pos.x, currentY: pos.y }
      const moved = Math.hypot(finalMarquee.currentX - finalMarquee.startX, finalMarquee.currentY - finalMarquee.startY) > 3
      if (moved) {
        const marqueeIds = controlIdsInMarquee(finalMarquee, pos.height)
        setSelectedControlIds([...new Set([...finalMarquee.baseIds, ...marqueeIds])])
      } else if (!finalMarquee.additive) {
        setSelectedControlIds([])
      }
      controlMarqueeRef.current = null
      setControlMarquee(null)
      releasePointerCaptureSafe(event.pointerId)
      return
    }
    if (controlDragRef.current && controlDragRef.current.mode !== 'erase') {
      controlDragRef.current = null
      props.endTransaction()
    } else if (controlDragRef.current?.mode === 'erase' && controlDragRef.current.button === 0) {
      controlDragRef.current = null
      props.endTransaction()
    }
    if (dragRef.current) {
      const currentDrag = dragRef.current
      const pendingAdditive = pendingAdditiveNoteRef.current
      const pos = (pendingAdditive && pendingAdditive.wasSelected) || currentDrag.mode === 'create' ? point(event) : null
      if (pos && currentDrag.mode === 'create') {
        const moved = Math.hypot(pos.x - currentDrag.startX, pos.y - currentDrag.startY) > 3
        if (moved) suppressSelectDoubleClickRef.current = false
      }
      if (pendingAdditive && pendingAdditive.wasSelected && pos) {
        const moved = Math.hypot(pos.x - pendingAdditive.startX, pos.y - pendingAdditive.startY) > 3
        if (!moved) setSelectedNoteIds(ids => ids.filter(id => id !== pendingAdditive.noteId))
      }
      pendingAdditiveNoteRef.current = null
      dragRef.current = null
      props.endTransaction()
    } else if (pendingAdditiveNoteRef.current) {
      pendingAdditiveNoteRef.current = null
    }
    if (!dragRef.current && !controlDragRef.current && !controlMarqueeRef.current && !noteMarqueeRef.current && event.buttons === 0) {
      releasePointerCaptureSafe(event.pointerId)
    }
  }

  // A pointer-up releases the capture by itself. Cancel only when a drag was still running, or the
  // first click of a double-click would be forgotten and no note could be created that way.
  function onLostPointerCapture(event: React.PointerEvent) {
    if (dragRef.current || controlDragRef.current || noteMarqueeRef.current || controlMarqueeRef.current || pendingAdditiveNoteRef.current) onPointerCancel(event)
  }

  function onPointerCancel(event: React.PointerEvent) {
    rightPressRef.current = null
    emptyGridClickRef.current = null
    suppressSelectDoubleClickRef.current = false
    if (noteMarqueeRef.current) {
      noteMarqueeRef.current = null
      setNoteMarquee(null)
    }
    if (controlMarqueeRef.current) {
      controlMarqueeRef.current = null
      setControlMarquee(null)
    }
    pendingAdditiveNoteRef.current = null
    const hadTransaction = Boolean(controlDragRef.current || dragRef.current)
    controlDragRef.current = null
    dragRef.current = null
    if (hadTransaction) {
      if (props.cancelTransaction) props.cancelTransaction()
      else props.endTransaction()
    }
    if (event && typeof event.pointerId === 'number' && canvasRef.current?.hasPointerCapture?.(event.pointerId)) {
      releasePointerCaptureSafe(event.pointerId)
    }
  }

  const onPointerCancelRef = useRef(onPointerCancel)
  onPointerCancelRef.current = onPointerCancel
  useEffect(() => {
    const onBlur = () => {
      if (controlDragRef.current || dragRef.current || noteMarqueeRef.current || controlMarqueeRef.current) {
        onPointerCancelRef.current({ pointerId: -1 } as React.PointerEvent)
      }
    }
    window.addEventListener('blur', onBlur)
    return () => window.removeEventListener('blur', onBlur)
  }, [])

  function onDoubleClick(event: React.MouseEvent) {
    if (!clip) return
    if (suppressSelectDoubleClickRef.current) {
      suppressSelectDoubleClickRef.current = false
      return
    }
    const rect = canvasRef.current!.getBoundingClientRect()
    const x = event.clientX - rect.left
    const y = event.clientY - rect.top
    if (x < KEY_WIDTH) return
    const controlLaneIndex = laneIndexForY(y, rect.height)
    if (controlLaneIndex < 0) {
      const noteAreaBottom = rect.height - controllerAreaHeight()
      if (tool === 'select' && y >= RULER_HEIGHT && y < noteAreaBottom && !event.shiftKey && !event.ctrlKey && !event.metaKey && !hitNote(x, y, rect.height)) {
        if (isTrackFrozen) {
          setClipboardError(frozenMessage())
          return
        }
        const cell = musicalStep ?? snapStep
        const start = Math.max(0, Math.min(clip.duration_ticks - 1, snapTicksToStep(localTickForX(x), musicalStep)))
        const duration = Math.max(1, Math.min(Math.max(1, Math.floor(cell / 2)), clip.duration_ticks - start))
        const pitch = pitchForY(y, 12)
        const id = `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
        mutateClip(mutable => {
          mutable.notes.push({ id, start_ticks: start, duration_ticks: duration, pitch, velocity: 96 })
          mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        }, false)
        audition(pitch, true)
        setSelectedControlIds([])
        setSelectedNoteIds([id])
      }
      return
    }
    const lane = controlLanes[controlLaneIndex]
    if (!lane || lane.key === 'velocity' || tool !== 'select') return
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return
    }
    setActiveControlLaneId(lane.id)
    const key = lane.key
    const hitPoint = hitControlPoint(x, y, rect.height, controlLaneIndex, key)
    if (hitPoint) {
      mutateControlCurve(key, points => {
        const index = points.findIndex(point => point.id === hitPoint.id)
        if (index >= 0) points.splice(index, 1)
      }, false)
      return
    }
    const tick = Math.max(0, Math.min(clip.duration_ticks, Math.round(localTickForX(x))))
    const value = controlValueForY(y, rect.height, key, controlLaneIndex)
    upsertControlPoint(key, tick, value, false)
  }

  const gmPasteHandlerRef = useRef<(event: ClipboardEvent) => void>(() => {})
  gmPasteHandlerRef.current = (event: ClipboardEvent) => {
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="dialog"]')) return
    if (!editorHoverRef.current) return
    const text = event.clipboardData?.getData('text/plain') || ''
    const markedSystemPayload = text.includes(GENERAL_MIDI_SYSTEM_CLIPBOARD_KIND)
    const hasInternalClipboard = Boolean(noteClipboardRef.current || controlClipboardRef.current)
    if (!markedSystemPayload && !hasInternalClipboard) return
    event.preventDefault()
    event.stopImmediatePropagation()
    void pasteGmClipboardShortcut(parseGmClipboardText(text))
  }

  useEffect(() => {
    const onPaste = (event: ClipboardEvent) => gmPasteHandlerRef.current(event)
    window.addEventListener('paste', onPaste, true)
    return () => window.removeEventListener('paste', onPaste, true)
  }, [])

  const gmKeyHandlerRef = useRef<(event: KeyboardEvent) => void>(() => {})
  gmKeyHandlerRef.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="dialog"]')) return
    const focusedInside = Boolean(document.activeElement && rootRef.current?.contains(document.activeElement))
    const hoveringOtherPanel = Boolean(
      document.querySelector(
        '.arrangement-view:hover, .mixer-panel:hover, .track-list:hover, .tempo-lane:hover, .signature-lane:hover, .chord-lane:hover, .video-lane:hover, .piano-roll-shell:hover, .automation-panel:hover',
      ),
    )
    if (hoveringOtherPanel && !focusedInside && !editorHoverRef.current) return
    const mod = event.ctrlKey || event.metaKey
    if (matchesShortcut(event, 'piano.tool-select')) {
      event.preventDefault(); setTool('select'); return
    }
    if (matchesShortcut(event, 'piano.tool-pencil')) {
      event.preventDefault(); setTool('pencil'); return
    }
    if (matchesShortcut(event, 'piano.tool-erase')) {
      event.preventDefault(); setTool('erase'); return
    }
    if (matchesShortcut(event, 'piano.copy') && !hasActiveTextSelection() && activeSelectedNoteIds.length) {
      event.preventDefault(); copySelectedNotes(); return
    }
    if (matchesShortcut(event, 'midi.cut-selection') && activeSelectedNoteIds.length) {
      event.preventDefault()
      if (copySelectedNotes()) deleteSelectedNotes()
      return
    }
    if (matchesShortcut(event, 'piano.duplicate') && activeSelectedNoteIds.length) {
      event.preventDefault(); duplicateSelectedNotes(); return
    }
    if (matchesShortcut(event, 'piano.copy') && !hasActiveTextSelection() && selectedControlIds.length) {
      event.preventDefault()
      copySelectedControlPoints()
      return
    }
    if (matchesShortcut(event, 'midi.cut-selection') && selectedControlIds.length) {
      event.preventDefault()
      if (copySelectedControlPoints()) deleteSelectedControlPoints()
      return
    }
    if (!mod && !event.altKey && activeSelectedNoteIds.length && ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) {
      event.preventDefault()
      const step = musicalStep ?? Math.max(1, Math.round(ppq / 4))
      if (event.shiftKey && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        resizeSelectedNotesBy(event.key === 'ArrowRight' ? step : -step)
      } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        moveSelectedNotesBy(event.key === 'ArrowRight' ? step : -step, 0)
      } else {
        const pitchStep = event.shiftKey ? 12 : 1
        moveSelectedNotesBy(0, event.key === 'ArrowUp' ? pitchStep : -pitchStep)
      }
      return
    }
    if (matchesShortcut(event, 'piano.delete') && activeSelectedNoteIds.length) {
      event.preventDefault()
      event.stopImmediatePropagation()
      deleteSelectedNotes()
      return
    }
    if (matchesShortcut(event, 'piano.delete') && selectedControlIds.length) {
      event.preventDefault()
      event.stopImmediatePropagation()
      deleteSelectedControlPoints()
      return
    }
  }

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => gmKeyHandlerRef.current(event)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const onWheel = (event: WheelEvent) => {
      const rect = canvas.getBoundingClientRect()
      const unitScale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1
      const deltaX = event.deltaX * unitScale
      const deltaY = event.deltaY * unitScale
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault()
        props.onTimelineChange(zoomTimelineAt({ ...props.timeline, scrollTicks: getLiveScrollTicks() }, event.clientX - rect.left, KEY_WIDTH, deltaY > 0 ? .9 : 1.1, ppq))
      } else if (event.shiftKey || Math.abs(deltaX) > Math.abs(deltaY)) {
        event.preventDefault()
        props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaX + deltaY) }, { sourceId: 'gm-editor' })
      } else {
        event.preventDefault()
        const visibleRows = Math.max(6, Math.floor((rect.height - controllerAreaHeight() - RULER_HEIGHT) / 12))
        const folded = foldedScalePitches()
        if (folded) {
          setTopPitch(current => {
            const anchor = folded.find(pitch => pitch <= current) || folded[folded.length - 1]
            const index = folded.indexOf(anchor)
            const delta = Math.ceil(visibleRows / 3) * (deltaY > 0 ? 1 : -1)
            return folded[Math.max(0, Math.min(folded.length - 1, index + delta))]
          })
        } else {
          const minTopPitch = Math.min(MAX_PITCH, MIN_PITCH + visibleRows - 1)
          setTopPitch(current => Math.max(minTopPitch, Math.min(MAX_PITCH, current + (deltaY > 0 ? -Math.ceil(visibleRows / 3) : Math.ceil(visibleRows / 3)))))
        }
      }
    }
    canvas.addEventListener('wheel', onWheel, { passive: false })
    return () => canvas.removeEventListener('wheel', onWheel)
  }, [props.timeline, ppq, scaleFoldActive, scaleRoot, scaleType, scaleMode, controlLanes, foldedPitchClasses, props.project])

  function duplicateClip() {
    if (!clip) return
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return
    }
    const sourceId = clip.id
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === props.track.id)
      const source = track?.midi_clips?.find(item => item.id === sourceId)
      if (!track || !source) return
      const copy = JSON.parse(JSON.stringify(source)) as typeof source
      copy.id = `midiclip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
      copy.start_ticks = source.start_ticks + source.duration_ticks
      copy.notes = copy.notes.map(note => ({ ...note, id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}` }))
      copy.controller_curves = cloneMidiControllerCurves(copy.controller_curves)
      track.midi_clips = [...(track.midi_clips || []), copy].sort((a, b) => a.start_ticks - b.start_ticks)
    }, false)
  }

  function splitClipAtPlayhead() {
    if (!clip) return
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return
    }
    const sourceId = clip.id
    const splitTicks = Math.max(0, Math.round(props.playheadTicks))
    const clipEnd = clip.start_ticks + clip.duration_ticks
    if (splitTicks <= clip.start_ticks || splitTicks >= clipEnd) {
      setClipboardError(t('Move the playhead inside the MIDI clip to split it'))
      return
    }
    setClipboardError('')
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === props.track.id)
      const source = track?.midi_clips?.find(item => item.id === sourceId)
      if (!track || !source) return
      const originalDuration = source.duration_ticks
      const end = source.start_ticks + originalDuration
      if (splitTicks <= source.start_ticks || splitTicks >= end) return
      const leftDuration = splitTicks - source.start_ticks
      const rightDuration = end - splitTicks
      const originalFadeIn = Math.max(0, Math.round(source.fade_in_ticks || 0))
      const originalFadeOut = Math.max(0, Math.round(source.fade_out_ticks || 0))
      const rawCurves = source.controller_curves || {}
      const visible = source.notes.flatMap(note => {
        const start = Math.max(0, note.start_ticks)
        const noteEnd = Math.min(originalDuration, note.start_ticks + note.duration_ticks)
        return noteEnd > start ? [{ ...note, start_ticks: start, duration_ticks: noteEnd - start }] : []
      })
      const rightNotes = visible.flatMap(note => {
        const noteEnd = note.start_ticks + note.duration_ticks
        if (noteEnd <= leftDuration) return []
        const start = Math.max(0, note.start_ticks - leftDuration)
        const noteRightEnd = noteEnd - leftDuration
        return [{ ...note, id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`, start_ticks: start, duration_ticks: noteRightEnd - start }]
      })
      const leftCurves = sliceMidiControllerCurves(rawCurves, 0, leftDuration)
      let maxCurveTick = originalDuration
      for (const points of Object.values(rawCurves)) {
        for (const pt of points || []) {
          if (pt.tick > maxCurveTick) maxCurveTick = pt.tick
        }
      }
      const rightCurves = sliceMidiControllerCurves(rawCurves, leftDuration, maxCurveTick)
      if (maxCurveTick > originalDuration) {
        for (const [key, points] of Object.entries(rawCurves)) {
          if (rightCurves[key] && points?.length) {
            const edgeVal = Math.round(midiControllerValueAt(points, originalDuration))
            const merged = rightCurves[key].filter(pt => pt.tick !== rightDuration)
            merged.push({ id: `midicc_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`, tick: rightDuration, value: edgeVal })
            rightCurves[key] = merged.sort((a, b) => a.tick - b.tick || a.id.localeCompare(b.id))
          }
        }
      }
      source.notes = visible.flatMap(note => {
        const noteEnd = note.start_ticks + note.duration_ticks
        if (note.start_ticks >= leftDuration) return []
        return [{ ...note, id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`, duration_ticks: Math.min(noteEnd, leftDuration) - note.start_ticks }]
      })
      source.controller_curves = leftCurves
      source.duration_ticks = leftDuration
      source.fade_in_ticks = Math.min(originalFadeIn, leftDuration)
      source.fade_out_ticks = 0
      const right = JSON.parse(JSON.stringify(source)) as typeof source
      right.id = `midiclip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
      right.start_ticks = splitTicks
      right.duration_ticks = rightDuration
      right.fade_in_ticks = 0
      right.fade_out_ticks = Math.min(originalFadeOut, rightDuration)
      right.notes = rightNotes
      right.controller_curves = rightCurves
      track.midi_clips = [...(track.midi_clips || []), right].sort((a, b) => a.start_ticks - b.start_ticks)
    }, false)
  }

  const gmClipKeyHandlerRef = useRef<(event: KeyboardEvent) => void>(() => {})
  gmClipKeyHandlerRef.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]') || !clip) return
    const focusedInside = Boolean(document.activeElement && rootRef.current?.contains(document.activeElement))
    const hoveringOtherPanel = Boolean(
      document.querySelector(
        '.arrangement-view:hover, .mixer-panel:hover, .track-list:hover, .tempo-lane:hover, .signature-lane:hover, .chord-lane:hover, .video-lane:hover, .piano-roll-shell:hover, .automation-panel:hover',
      ),
    )
    if (matchesShortcut(event, 'midi.split-clip')) {
      // Intentional: Mod+E splits the active MIDI clip at the global playhead, including
      // right after clicking the Arrangement or global timeline ruler to position the playhead.
      const hoveringNonTimelinePanel = Boolean(
        document.querySelector('.mixer-panel:hover, .track-list:hover, .piano-roll-shell:hover, .automation-panel:hover'),
      )
      if (hoveringNonTimelinePanel && !focusedInside && !editorHoverRef.current) return
      event.preventDefault()
      event.stopImmediatePropagation()
      splitClipAtPlayhead()
    } else if (matchesShortcut(event, 'midi.toggle-clip-disabled')) {
      if (hoveringOtherPanel && !focusedInside && !editorHoverRef.current) return
      event.preventDefault()
      event.stopImmediatePropagation()
      if (isTrackFrozen) {
        setClipboardError(frozenMessage())
        return
      }
      mutateClip(mutable => { mutable.disabled = !mutable.disabled }, false)
    }
  }

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => gmClipKeyHandlerRef.current(event)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  function quantizeSelectedNotes() {
    if (!clip) return
    if (isTrackFrozen) {
      setClipboardError(frozenMessage())
      return
    }
    const targetIds = new Set(activeSelectedNoteIds.length ? activeSelectedNoteIds : clip.notes.map(note => note.id))
    if (!targetIds.size) return
    const step = Math.max(1, snapStep)
    mutateClip(mutable => {
      for (const note of mutable.notes) {
        if (!targetIds.has(note.id)) continue
        const snapped = Math.max(0, Math.min(mutable.duration_ticks - 1, Math.round(note.start_ticks / step) * step))
        note.start_ticks = snapped
        note.duration_ticks = Math.max(1, Math.min(note.duration_ticks, mutable.duration_ticks - snapped))
      }
      mutable.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    }, false)
  }

  const suppressOtherCcBlurRef = useRef(false)
  const playheadOverlayX = absoluteX(props.playheadTicks)
  const gmProgram = Math.max(0, Math.min(127, Number(props.track.midi_program ?? 0)))
  const gmChannel = Math.max(1, Math.min(16, Number(props.track.midi_channel ?? 1)))
  const quickCcTabs: { key: string; label: string }[] = [
    { key: 'velocity', label: t('Velocity') },
    { key: 'cc64', label: t('Sustain (CC64)') },
    { key: 'cc1', label: t('Modulation') },
    { key: 'cc11', label: t('Expression (CC11)') },
    { key: 'pitch_bend', label: t('Pitch Bend') },
  ]

  return (
    <div ref={rootRef} className="general-midi-editor" onPointerEnter={() => { editorHoverRef.current = true }} onPointerLeave={() => { editorHoverRef.current = false }}>
      <div className="piano-toolbar general-midi-toolbar">
        {props.headerPrefix && (
          <div className="v2-toolbar-prefix">
            {props.headerPrefix}
            <span className="v2-toolbar-sep" aria-hidden="true" />
          </div>
        )}
        <div className="tool-group">
          {(['select', 'pencil', 'erase'] as Tool[]).map(item => (
            <button
              key={item}
              className={tool === item ? 'active' : ''}
              title={item === 'select' ? t('Note Mover (V)').split('(V)').join(`(${rawBindingHint('piano.tool-select')})`) : item === 'pencil' ? t('Note Brush (B)').split('(B)').join(`(${rawBindingHint('piano.tool-pencil')})`) : t('Erase (E)').split('(E)').join(`(${rawBindingHint('piano.tool-erase')})`)}
              aria-label={item === 'select' ? t('Mover') : item === 'pencil' ? t('Brush') : t('Erase')}
              onClick={() => setTool(item)}
            >
              {item === 'select' ? <MousePointer2 size={12} aria-hidden="true" /> : item === 'pencil' ? <Pencil size={12} aria-hidden="true" /> : <Eraser size={12} aria-hidden="true" />}
            </button>
          ))}
        </div>
        <DawSelect
          compact
          ariaLabel={t('Grid division')}
          value={String(props.timeline.gridDivision)}
          onChange={value => props.onTimelineChange({ ...props.timeline, gridDivision: Number(value) || 4, gridMode: 'fixed' })}
          options={[
            { value: '1', label: '1/4' },
            { value: '2', label: '1/8' },
            { value: '4', label: '1/16' },
            { value: '8', label: '1/32' },
          ]}
        />
        {clip && (
          <button
            type="button"
            className="v2-editor-action-btn"
            disabled={isTrackFrozen || !notes.length}
            title={t('Quantize selected notes (or all notes) to grid')}
            onClick={quantizeSelectedNotes}
          >
            {t('Quantize')}
          </button>
        )}
        {props.track.type === 'midi' && (
          <>
            <DawSelect
              compact
              ariaLabel={t('Instrument')}
              value={String(gmProgram)}
              onChange={value => {
                const nextProgram = Number(value)
                props.updateProject(project => {
                  const track = project.tracks.find(item => item.id === props.track.id)
                  if (track) track.midi_program = Number.isFinite(nextProgram) ? nextProgram : 0
                }, false)
              }}
              options={[
                ...(GM_QUICK_PROGRAMS.some(opt => Number(opt.value) === gmProgram) ? [] : [{ value: String(gmProgram), label: `GM #${gmProgram}` }]),
                ...GM_QUICK_PROGRAMS.map(opt => ({ value: opt.value, label: t(opt.label) })),
              ]}
            />
            <DawSelect
              compact
              ariaLabel={t('MIDI channel')}
              value={String(gmChannel)}
              onChange={value => {
                const nextCh = Number(value)
                props.updateProject(project => {
                  const track = project.tracks.find(item => item.id === props.track.id)
                  if (track) track.midi_channel = Number.isFinite(nextCh) ? nextCh : 1
                }, false)
              }}
              options={Array.from({ length: 16 }, (_, idx) => ({ value: String(idx + 1), label: `Ch ${idx + 1}` }))}
            />
          </>
        )}
        <DawSelect
          compact
          ariaLabel={t('MIDI controller lane')}
          value={laneKey}
          onChange={value => updateActiveLaneKey(controlKeyForKind(value as LaneKey, otherController))}
          options={[
            { value: 'velocity', label: t('Velocity') },
            { value: 'pitch_bend', label: t('Pitch Bend') },
            { value: 'cc1', label: t('Modulation') },
            ...(props.track.type === 'ai_instrument'
              ? [
                  { value: 'vibrato', label: t('Vibrato (Expression)') },
                  { value: 'brightness', label: t('Brightness (Expression)') },
                  { value: 'volume', label: t('Volume (Expression)') },
                  { value: 'attack', label: t('Attack (Expression)') },
                ]
              : []),
            { value: 'other', label: t('Other CC') },
          ]}
        />
        {laneKey === 'other' && <input key={`other-cc-${activeLane?.id || 'default'}`} ref={otherCcInputRef} aria-label={t('Other MIDI CC')} type="text" inputMode="numeric" className="v2-gm-cc-input" value={otherCcInput} onChange={event => {
          const raw = event.target.value
          setOtherCcInput(raw)
          const trimmed = raw.trim()
          if (!trimmed) return
          if (!/^\d+$/.test(trimmed)) {
            setClipboardError(t('MIDI CC must be an integer between 0 and 127'))
            return
          }
          const parsed = Number(trimmed)
          if (!Number.isInteger(parsed) || parsed < 0 || parsed > 127) {
            setClipboardError(t('MIDI CC must be an integer between 0 and 127'))
            return
          }
          setClipboardError('')
        }} onBlur={() => {
          if (suppressOtherCcBlurRef.current) {
            suppressOtherCcBlurRef.current = false
            return
          }
          const trimmed = otherCcInput.trim()
          if (!trimmed) {
            setClipboardError('')
            setOtherCcInput(String(otherController))
            return
          }
          const parsed = /^\d+$/.test(trimmed) ? Number(trimmed) : NaN
          if (!Number.isInteger(parsed) || parsed < 0 || parsed > 127) {
            setClipboardError(t('MIDI CC must be an integer between 0 and 127'))
            setOtherCcInput(String(otherController))
            return
          }
          setClipboardError('')
          updateActiveLaneKey(`cc${parsed}`)
          setOtherCcInput(String(parsed))
        }} onKeyDown={event => {
          if (!isImeComposing(event) && event.key === 'Enter') event.currentTarget.blur()
          if (!isImeComposing(event) && event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); suppressOtherCcBlurRef.current = true; setClipboardError(''); setOtherCcInput(String(otherController)); event.currentTarget.blur() }
        }} />}
        {clip && props.track.type === 'ai_instrument' && (
          <DawSelect
            compact
            selectClassName="articulation-select"
            ariaLabel={t('Articulation')}
            title={t('Assign articulation to selected notes. Glissando and scoop render as continuous pitch contours through MIDI-DDSP, arp-fall stays a stepped note series, and other articulations apply deterministic note transforms.')}
            disabled={!activeSelectedNoteIds.length || isTrackFrozen}
            value={selectedArticulation}
            onChange={value => setSelectedArticulation(value as NonNullable<MidiNote['articulation']>)}
            options={[
              ...(selectedArticulation === 'mixed' ? [{ value: 'mixed', label: t('Mixed articulations'), disabled: true }] : []),
              { value: 'smart', label: t('Smart / neutral') },
              { value: 'general', label: t('General') },
              { value: 'legato', label: t('Legato') },
              { value: 'glissando', label: t('Glissando') },
              { value: 'pizzicato', label: t('Pizzicato') },
              { value: 'tremolo', label: t('Tremolo') },
              { value: 'scoop', label: t('Scoop') },
              { value: 'arp-fall', label: t('Arp-fall (stepped)') },
              { value: 'mute', label: t('Mute') },
            ]}
          />
        )}
        {!clip && <button className="primary" disabled={isTrackFrozen} onClick={() => { if (isTrackFrozen) { setClipboardError(frozenMessage()); return } props.onCreateClip(props.track.id, props.playheadTicks) }}>{t('Create clip at playhead')}</button>}
        {clip && <input aria-label={t('MIDI clip name')} className="v2-gm-clip-name" disabled={isTrackFrozen} value={clipNameDraft ?? clip.name} onFocus={() => { clipNameEscapedRef.current = false; setClipNameDraft(clip.name) }} onChange={event => { if (isTrackFrozen) return; setClipNameDraft(event.target.value) }} onBlur={() => { const next = clipNameDraft; setClipNameDraft(null); if (clipNameEscapedRef.current) { clipNameEscapedRef.current = false; return } if (!isTrackFrozen && next !== null && next !== clip.name) mutateClip(mutable => { mutable.name = next }, false) }} onKeyDown={event => { if (isImeComposing(event)) return; if (event.key === 'Enter') { event.currentTarget.blur() } else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); clipNameEscapedRef.current = true; setClipNameDraft(null); event.currentTarget.blur() } }} />}
        {clipboardError && <span className="midi-clipboard-error" role="alert">{clipboardError}</span>}
        {aiOverlap && <span className="v2-gm-overlap-badge">{t('Polyphonic lanes active')}</span>}
        <div className="v2-toolbar-right">
          {clip && (
            <div ref={actionsWrapRef} className="v2-editor-actions-wrap">
              <button
                type="button"
                className={`v2-actions-trigger ${actionsMenuOpen ? 'active' : ''}`}
                aria-label={t('MIDI clip actions')}
                aria-expanded={actionsMenuOpen}
                title={t('Clip, note & controller lane operations')}
                onClick={() => setActionsMenuOpen(open => !open)}
              >
                <MoreHorizontal size={13} aria-hidden="true" />
              </button>
              {actionsMenuOpen && (
                <div className="v2-editor-actions-popover v2-actions-menu" role="menu" onClick={event => event.stopPropagation()}>
                  <button role="menuitem" disabled={!activeSelectedNoteIds.length} onClick={() => { copySelectedNotes(); setActionsMenuOpen(false) }}><span>{t('Copy notes')}</span><span className="v2-menu-shortcut">{bindingHint('piano.copy')}</span></button>
                  <button role="menuitem" title={notePasteProblem() || undefined} onClick={() => { void pasteGmNotesFromControls(); setActionsMenuOpen(false) }}><span>{t('Paste notes')}</span><span className="v2-menu-shortcut">{bindingHint('piano.paste')}</span></button>
                  <button role="menuitem" disabled={Boolean(duplicateNotesProblem())} onClick={() => { duplicateSelectedNotes(); setActionsMenuOpen(false) }}><span>{t('Dup notes')}</span><span className="v2-menu-shortcut">{bindingHint('piano.duplicate')}</span></button>
                  <button role="menuitem" disabled={!activeSelectedNoteIds.length || isTrackFrozen} onClick={() => { deleteSelectedNotes(); setActionsMenuOpen(false) }}><span>{t('Delete notes')}</span><span className="v2-menu-shortcut">{bindingHint('piano.delete')}</span></button>
                  <div className="v2-menu-divider" role="separator" />
                  <button role="menuitem" disabled={controlLanes.length >= 3} onClick={() => {
                    const preferred = ['pitch_bend', 'cc1', 'cc7', 'cc64'].find(key => !controlLanes.some(lane => lane.key === key)) || `cc${controlLanes.length + 1}`
                    const id = `lane_${crypto.randomUUID().slice(0, 8)}`
                    controllerLayoutDirtyRef.current = true
                    setControlLanes(lanes => [...lanes, { id, key: preferred }])
                    setActiveControlLaneId(id)
                    setActionsMenuOpen(false)
                  }}><span>{t('Add lane')}</span></button>
                  <button role="menuitem" disabled={controlLanes.length <= 1} onClick={() => {
                    const remaining = controlLanes.filter((_, index) => index !== activeLaneIndex)
                    controllerLayoutDirtyRef.current = true
                    setControlLanes(remaining)
                    setSelectedControlIds([])
                    setActiveControlLaneId((remaining[Math.max(0, activeLaneIndex - 1)] || remaining[0])?.id || '')
                    setActionsMenuOpen(false)
                  }}><span>{t('Remove lane')}</span></button>
                  <button role="menuitem" disabled={activeLaneIndex <= 0} onClick={() => { moveActiveLane(-1); setActionsMenuOpen(false) }}><span>{t('Lane up')}</span></button>
                  <button role="menuitem" disabled={activeLaneIndex >= controlLanes.length - 1} onClick={() => { moveActiveLane(1); setActionsMenuOpen(false) }}><span>{t('Lane down')}</span></button>
                  <button role="menuitem" disabled={controllerLaneHeight(activeLane?.height) <= MIN_CONTROLLER_LANE_HEIGHT} onClick={() => { resizeActiveLane(-13); setActionsMenuOpen(false) }}><span>{t('Lane shorter')}</span></button>
                  <button role="menuitem" disabled={controllerLaneHeight(activeLane?.height) >= MAX_CONTROLLER_LANE_HEIGHT} onClick={() => { resizeActiveLane(13); setActionsMenuOpen(false) }}><span>{t('Lane taller')}</span></button>
                  <button role="menuitem" disabled={!selectedControlIds.length} onClick={() => { copySelectedControlPoints(); setActionsMenuOpen(false) }}><span>{t('Copy anchors')}</span></button>
                  <button role="menuitem" title={controllerPasteProblem() || undefined} onClick={() => { void pasteGmControllersFromControls(); setActionsMenuOpen(false) }}><span>{t('Paste anchors')}</span></button>
                  <button role="menuitem" disabled={!selectedControlIds.length || isTrackFrozen} onClick={() => { deleteSelectedControlPoints(); setActionsMenuOpen(false) }}><span>{t('Del anchors')}</span></button>
                  <div className="v2-menu-divider" role="separator" />
                  <button role="menuitem" disabled={isTrackFrozen} onClick={() => { if (isTrackFrozen) { setClipboardError(frozenMessage()); setActionsMenuOpen(false); return } mutateClip(mutable => { mutable.disabled = !mutable.disabled }, false); setActionsMenuOpen(false) }}><span>{clip.disabled ? t('Enable') : t('Disable')}</span></button>
                  <button role="menuitem" disabled={isTrackFrozen} onClick={() => { splitClipAtPlayhead(); setActionsMenuOpen(false) }}><span>{t('Split clip')}</span><span className="v2-menu-shortcut">{bindingHint('midi.split-clip')}</span></button>
                  <button role="menuitem" disabled={isTrackFrozen} onClick={() => { duplicateClip(); setActionsMenuOpen(false) }}><span>{t('Dup clip')}</span></button>
                  <div className="v2-menu-divider" role="separator" />
                  <button role="menuitem" className="danger" disabled={isTrackFrozen} onClick={() => { if (isTrackFrozen) { setClipboardError(frozenMessage()); setActionsMenuOpen(false); return } props.updateProject(project => { const track = project.tracks.find(item => item.id === props.track.id); if (track) track.midi_clips = (track.midi_clips || []).filter(item => item.id !== clip.id) }, false); setActionsMenuOpen(false) }}><span>{t('Delete clip')}</span></button>
                </div>
              )}
            </div>
          )}
          {props.headerSuffix}
        </div>
      </div>
      <div className="general-midi-canvas-wrap">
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
            props.updateProject(next => { setProjectKeySignature(next, value, scaleType) }, false, false, 'project-key-signature')
          }}
          onScaleTypeChange={value => {
            setScaleType(value)
            safeStorageSet('bdf_studio_scale_type', value)
            props.updateProject(next => { setProjectKeySignature(next, scaleRoot, value) }, false, false, 'project-key-signature')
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
        <canvas ref={canvasRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onLostPointerCapture={onLostPointerCapture} onDoubleClick={onDoubleClick} onContextMenu={event => event.preventDefault()} />
        {contextMenu && clip && (
          <div ref={contextMenuRef} className="piano-context-menu general-midi-context-menu" style={{ position: 'fixed', left: contextMenu.x, top: contextMenu.y }} onContextMenu={event => event.preventDefault()}>
            <button disabled={!activeSelectedNoteIds.length} onClick={() => { copySelectedNotes(); setContextMenu(null) }}>{t('Copy notes')}</button>
            <button title={notePasteProblem() || t('Paste copied notes at the playhead')} onClick={() => { setContextMenu(null); void pasteGmNotesFromControls() }}>{t('Paste notes at playhead')}</button>
            <button disabled={!selectedControlIds.length} onClick={() => { copySelectedControlPoints(); setContextMenu(null) }}>{t('Copy anchors')}</button>
            <button title={controllerPasteProblem() || t('Paste copied controller lanes at the playhead')} onClick={() => { setContextMenu(null); void pasteGmControllersFromControls() }}>{t('Paste anchors at playhead')}</button>
          </div>
        )}
        <div ref={playheadOverlayRef} className="general-midi-playhead-overlay" style={{ display: playheadOverlayX >= KEY_WIDTH ? undefined : 'none', transform: `translateX(${playheadOverlayX}px)` }} />
      </div>
      {clip && (
        <div className="v2-gm-cc-strip" role="tablist" aria-label={t('Quick controller tabs')}>
          <div className="v2-gm-cc-capsule">
            {quickCcTabs.map(tab => (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={activeControlKey === tab.key}
                className={`v2-gm-cc-tab ${activeControlKey === tab.key ? 'active' : ''}`}
                onClick={() => updateActiveLaneKey(tab.key)}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
