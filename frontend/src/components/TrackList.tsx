import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { AudioWaveform, Heart, Info, Layers, Menu, Mic, MoreHorizontal, Music2, Plus, SlidersVertical, Snowflake, Sparkles, Volume2, VolumeX, X } from 'lucide-react'
import { api } from '../api'
import { subscribeServerEvent } from '../eventStream'
import { useI18n } from '../i18n'
import { formatChord, isImeComposing, isShortcutCaptureEvent, shortcutBindings } from '../shortcuts'
import { useShortcutVersion } from '../shortcutHooks'
import type { HarmonyGenerateOptions, HarmonyMode, LoudnessReading, Project, Track, VoiceLibraryState, VoiceProfile } from '../types'
import { vocalRenderIsStale } from '../renderFingerprint'
import { frozenTrackIsFresh } from '../freeze'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { SCALE_ROOT_NAMES, SCALE_TYPES, normalizeStoredScaleRoot, validScaleType } from '../scales'
import { safeStorageGet } from '../safeStorage'
import { ContextMenu, DawCheckbox, DawSelect, DawSlider, DraftNumberInput } from './daw'

interface Props {
  project: Project
  selectedTrackId?: string
  onSelect(trackId: string): void
  onSelectionChange?(firstTrackId?: string): void
  onAddTrack(type: 'vocal' | 'accompaniment' | 'audio' | 'midi' | 'ai_instrument', afterTrackId?: string): void
  onPatchTrack(trackId: string, patch: Partial<Track>): void
  onCreateVocalDoubles?(trackId: string, options: { count: number; similarity: number; randomize_user_pitch: boolean }): Promise<void>
  onCreateHarmony?(trackId: string, options: HarmonyGenerateOptions): Promise<void>
  onFreezeTrack?(trackId: string): Promise<void>
  onUnfreezeTrack?(trackId: string): Promise<void>
  onBounceInPlace?(trackId: string, clipId: string | null, destination: 'replace' | 'new_track'): Promise<void>
  updateProject(mutator: (project: Project) => void, transient?: boolean): void
  getTrackLevel?(trackId: string): number
  getMasterLevel?(): number
  getLoudness?(): LoudnessReading
  onResetLoudness?(): void
  onSoloTrack?(trackId: string, additive: boolean): void
  globalTracksVisible?: boolean
  onGlobalTracksToggle?(): void
  chordTrackVisible?: boolean
  onChordTrackToggle?(): void
  videoTrackVisible?: boolean
  onVideoTrackToggle?(): void
  onOpenMixer?(): void
  voicePlacementVoiceId?: string
  onVoicePlacementChange?(voice: { id: string; name: string; path: string } | null): void
}

interface MenuState {
  trackId: string
  x: number
  y: number
}

const TRACK_COLORS = ['#7c5cff', '#2fb996', '#e6a23c', '#e45c7a', '#46a3ff', '#9b7e46']

const HARMONY_MODE_OPTIONS: { value: HarmonyMode; label: string }[] = [
  { value: 'third_up', label: 'Upper third' },
  { value: 'third_down', label: 'Lower third' },
  { value: 'fifth_up', label: 'Upper fifth' },
  { value: 'fifth_down', label: 'Lower fifth' },
  { value: 'octave_up', label: 'Octave up' },
  { value: 'octave_down', label: 'Octave down' },
]

function storedScaleRoot(): number {
  return normalizeStoredScaleRoot()
}

function storedScaleType(): string {
  return validScaleType(safeStorageGet('bdf_studio_scale_type'))
}

const TRACK_TYPE_LABEL_KEYS: Record<Track['type'], string> = {
  vocal: 'Vocal',
  audio: 'Audio',
  accompaniment: 'Accompaniment',
  midi: 'MIDI',
  ai_instrument: 'AI instrument',
}

function uid(prefix: string) {
  return `${prefix}_${crypto.randomUUID().slice(0, 12)}`
}

function cloneTrackModel(track: Track, copiedName = false, validBusIds?: Set<string>): Track {
  const copy = JSON.parse(JSON.stringify(track)) as Track
  copy.id = uid('track')
  if (copiedName) copy.name = `${track.name} copy`
  if (validBusIds) {
    if (copy.output_target && copy.output_target !== 'master' && !validBusIds.has(copy.output_target)) {
      copy.output_target = 'master'
    }
    if (Array.isArray(copy.sends)) {
      copy.sends = copy.sends
        .filter(send => validBusIds.has(send.target_bus_id))
        .map(send => ({ ...send, id: uid('send') }))
    }
  }
  const copiedFreezeClipId = copy.frozen?.audio_clip_id || null
  const vocalClipIdMap = new Map<string, string>()
  if (copy.vocal_clips) {
    copy.vocal_clips = copy.vocal_clips.map(vClip => {
      const nextId = uid('vocalclip')
      vocalClipIdMap.set(vClip.id, nextId)
      return {
        ...vClip,
        id: nextId,
        render_path: null,
        render_revision: 0,
        render_fingerprint: null,
        render_preroll_seconds: 0,
      }
    })
  }
  if (copy.midi_clips) {
    copy.midi_clips = copy.midi_clips.map(mClip => ({
      ...mClip,
      id: uid('midiclip'),
      notes: (mClip.notes || []).map(mn => ({ ...mn, id: uid('mnote') })),
      controller_curves: mClip.controller_curves
        ? Object.fromEntries(
            Object.entries(mClip.controller_curves).map(([k, pts]) => [
              k,
              (pts || []).map(pt => ({ ...pt, id: uid('midicc') })),
            ]),
          )
        : undefined,
    }))
  }
  copy.notes = copy.notes.map(note => ({
    ...note,
    id: uid('note'),
    clip_id: note.clip_id ? (vocalClipIdMap.get(note.clip_id) ?? note.clip_id) : note.clip_id,
  }))
  copy.clips = copy.clips
    .filter(clip => !copiedFreezeClipId || clip.id !== copiedFreezeClipId)
    .map(clip => ({
      ...clip,
      id: uid('clip'),
      created_by_job_id: null,
      updated_by_job_id: null,
      warp_markers: (clip.warp_markers || []).map(marker => ({ ...marker, id: uid('warp') })),
    }))
  copy.breaths = copy.breaths.map((breath: any) => ({ ...breath, id: uid('br') }))
  copy.effects = (copy.effects || []).map(effect => ({ ...effect, id: uid('fx') }))
  copy.created_by_job_id = null
  copy.render_path = null
  copy.render_revision = 0
  copy.render_fingerprint = null
  // Duplicating a frozen lane creates a normal editable source track. The freeze
  // cache identity remains exclusive to the original lane rather than pointing at
  // regenerated clip ids or sharing hidden mutable state.
  copy.frozen = null
  return copy
}

function TrackList(props: Props) {
  useShortcutVersion()
  const bindingHint = (id: string) => shortcutBindings(id).map(formatChord).join(' / ')
  const { locale, t } = useI18n()
  const [menu, setMenu] = useState<MenuState | null>(null)
  const [doublesTrackId, setDoublesTrackId] = useState<string | null>(null)
  const [doublesCount, setDoublesCount] = useState(2)
  const [doublesSimilarity, setDoublesSimilarity] = useState(87.5)
  const [doublesRandomPitch, setDoublesRandomPitch] = useState(false)
  const [doublesBusy, setDoublesBusy] = useState(false)
  const [doublesError, setDoublesError] = useState<string>('')
  const [harmonyTrackId, setHarmonyTrackId] = useState<string | null>(null)
  const [harmonyMode, setHarmonyMode] = useState<HarmonyMode>('third_up')
  const [harmonyDelayTicks, setHarmonyDelayTicks] = useState(12)
  const [harmonyVolume, setHarmonyVolume] = useState(0.65)
  const [harmonyScaleRoot, setHarmonyScaleRoot] = useState(storedScaleRoot)
  const [harmonyScaleType, setHarmonyScaleType] = useState(storedScaleType)
  const [harmonyBusy, setHarmonyBusy] = useState(false)
  const [harmonyError, setHarmonyError] = useState<string>('')
  const [selectedTrackIds, setSelectedTrackIds] = useState<string[]>([])
  const [renameDraft, setRenameDraft] = useState<{ trackId: string; value: string } | null>(null)
  const renameEscapedRef = useRef(false)
  const nameInputs = useRef<Record<string, HTMLInputElement | null>>({})
  const trackClipboardRef = useRef<Track[]>([])
  const selectionAnchorRef = useRef<string | undefined>(undefined)
  const asideRef = useRef<HTMLElement | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const laneInnerRef = useRef<HTMLDivElement | null>(null)
  const [laneTopPadding, setLaneTopPadding] = useState(0)
  const [laneViewportHeight, setLaneViewportHeight] = useState(0)
  const [voiceLibraryOpen, setVoiceLibraryOpen] = useState(false)
  const [voices, setVoices] = useState<VoiceProfile[]>([])
  const [voiceLibraryError, setVoiceLibraryError] = useState('')
  const [voiceLibraryState, setVoiceLibraryState] = useState<VoiceLibraryState | null>(null)
  const [voiceLibraryTab, setVoiceLibraryTab] = useState<'all' | 'premade' | 'custom' | 'likes' | 'recent'>('all')
  const [voiceLibraryQuery, setVoiceLibraryQuery] = useState('')
  const [voiceLanguageFilter, setVoiceLanguageFilter] = useState('all')
  const [voiceQualityFilter, setVoiceQualityFilter] = useState('all')
  const [voiceInfoId, setVoiceInfoId] = useState<string | null>(null)
  const projectIdRef = useRef(props.project.id)
  projectIdRef.current = props.project.id
  const doublesSeqRef = useRef(0)
  const harmonySeqRef = useRef(0)
  const menuSeqRef = useRef(0)
  useEffect(() => {
    doublesSeqRef.current += 1
    harmonySeqRef.current += 1
    menuSeqRef.current += 1
    setDoublesTrackId(null)
    setDoublesBusy(false)
    setHarmonyTrackId(null)
    setHarmonyBusy(false)
    setDoublesError('')
    setHarmonyError('')
    setMenu(null)
    setRenameDraft(null)
    setVoiceLibraryError('')
    setVoiceInfoId(null)
  }, [props.project.id])
  const [lanesMenuOpen, setLanesMenuOpen] = useState(false)
  const [addMenuOpen, setAddMenuOpen] = useState(false)
  const voiceLibraryRef = useRef<HTMLDivElement | null>(null)
  const trackMenuRef = useRef<HTMLDivElement | null>(null)
  const lanesMenuTriggerRef = useRef<HTMLButtonElement | null>(null)
  const lanesMenuRef = useRef<HTMLDivElement | null>(null)
  const addMenuTriggerRef = useRef<HTMLButtonElement | null>(null)
  const addMenuRef = useRef<HTMLDivElement | null>(null)
  const doublesDialogRef = useRef<HTMLDivElement | null>(null)
  const harmonyDialogRef = useRef<HTMLDivElement | null>(null)

  useDismissibleLayer(Boolean(menu), () => setMenu(null), trackMenuRef)
  useDismissibleLayer(lanesMenuOpen, () => setLanesMenuOpen(false), [lanesMenuTriggerRef, lanesMenuRef])
  useDismissibleLayer(addMenuOpen, () => setAddMenuOpen(false), [addMenuTriggerRef, addMenuRef])
  useDismissibleLayer(Boolean(doublesTrackId), () => { if (!doublesBusy) setDoublesTrackId(null) }, doublesDialogRef)
  useDismissibleLayer(Boolean(harmonyTrackId), () => { if (!harmonyBusy) setHarmonyTrackId(null) }, harmonyDialogRef)

  useDismissibleLayer(
    voiceLibraryOpen && !props.voicePlacementVoiceId,
    () => setVoiceLibraryOpen(false),
    voiceLibraryRef,
    { ignoreSelectors: ['.bdf-select-menu', '.bdf-modal', '.bdf-modal-backdrop', '.voice-library-toggle', '.track-voice-entry'] },
  )

  const orderedSelection = (ids: string[] = selectedTrackIds) => props.project.tracks.filter(track => ids.includes(track.id)).map(track => track.id)

  useEffect(() => {
    const updateLaneGeometry = () => {
      const scroll = scrollRef.current
      const arrangement = document.querySelector('.arrangement-view')
      if (!scroll || !arrangement) return
      const arrangementRect = arrangement.getBoundingClientRect()
      const scrollRect = scroll.getBoundingClientRect()
      const desiredPadding = arrangementRect.top + 24 - scrollRect.top
      const padding = Math.max(0, Math.round(desiredPadding))
      setLaneTopPadding(padding)
      setLaneViewportHeight(Math.max(120, Math.round(padding + arrangementRect.height - 24)))
    }
    updateLaneGeometry()
    window.addEventListener('resize', updateLaneGeometry)
    const arrangement = document.querySelector('.arrangement-view')
    const observer = arrangement ? new ResizeObserver(updateLaneGeometry) : null
    if (arrangement && observer) observer.observe(arrangement)
    if (scrollRef.current && observer) observer.observe(scrollRef.current)
    return () => {
      window.removeEventListener('resize', updateLaneGeometry)
      observer?.disconnect()
    }
  }, [props.globalTracksVisible, props.chordTrackVisible, props.videoTrackVisible, props.project.tracks.length])

  useEffect(() => {
    const scroll = scrollRef.current
    const inner = laneInnerRef.current
    const arrangement = document.querySelector('.arrangement-view') as HTMLElement | null
    if (!scroll || !inner || !arrangement) return
    const syncLaneTransform = () => {
      inner.style.transform = `translateY(${-arrangement.scrollTop}px)`
    }
    const forwardWheel = (event: WheelEvent) => {
      event.preventDefault()
      arrangement.scrollTop += event.deltaY
    }
    syncLaneTransform()
    arrangement.addEventListener('scroll', syncLaneTransform, { passive: true })
    scroll.addEventListener('wheel', forwardWheel, { passive: false })
    return () => {
      arrangement.removeEventListener('scroll', syncLaneTransform)
      scroll.removeEventListener('wheel', forwardWheel)
    }
  }, [])

  useEffect(() => {
    const validIds = new Set(props.project.tracks.map(track => track.id))
    setSelectedTrackIds(previous => {
      let next = previous.filter(id => validIds.has(id))
      if (props.selectedTrackId && validIds.has(props.selectedTrackId) && !next.includes(props.selectedTrackId)) {
        next = [props.selectedTrackId]
        selectionAnchorRef.current = props.selectedTrackId
      }
      if (!next.length && props.selectedTrackId && validIds.has(props.selectedTrackId)) {
        next = [props.selectedTrackId]
        selectionAnchorRef.current = props.selectedTrackId
      }
      if (selectionAnchorRef.current && !validIds.has(selectionAnchorRef.current)) {
        selectionAnchorRef.current = next[0] || props.selectedTrackId
      }
      return next.join('|') === previous.join('|') ? previous : next
    })
  }, [props.project.tracks, props.selectedTrackId])

  useEffect(() => {
    const validAnchor = selectionAnchorRef.current && selectedTrackIds.includes(selectionAnchorRef.current)
      ? selectionAnchorRef.current
      : (selectedTrackIds[0] || props.selectedTrackId)
    props.onSelectionChange?.(validAnchor)
  }, [props.selectedTrackId, selectedTrackIds])

  useEffect(() => {
    if (!voiceLibraryOpen) return
    let cancelled = false
    const refresh = () => {
      api.voiceLibrary()
        .then(payload => { if (!cancelled) { setVoices(payload.voices); setVoiceLibraryState(payload); setVoiceLibraryError('') } })
        .catch(error => { if (!cancelled) setVoiceLibraryError(error?.message || String(error)) })
    }
    refresh()
    const unsubscribe = subscribeServerEvent('voice_library', refresh)
    return () => { cancelled = true; unsubscribe() }
  }, [voiceLibraryOpen])

  function voiceDropPayload(event: React.DragEvent): VoiceProfile | null {
    const raw = event.dataTransfer.getData('application/x-bdf-studio-voice')
    if (!raw) return null
    try { return JSON.parse(raw) as VoiceProfile } catch { return null }
  }

  function applyVoiceLibraryPayload(payload: VoiceLibraryState) {
    setVoices(payload.voices)
    setVoiceLibraryState(payload)
    setVoiceLibraryError('')
  }

  function markVoiceUsed(voiceId: string) {
    api.recordVoiceUse(voiceId)
      .then(applyVoiceLibraryPayload)
      .catch(error => setVoiceLibraryError(error instanceof Error ? error.message : String(error)))
  }

  function toggleVoiceLike(event: React.MouseEvent, voice: VoiceProfile) {
    event.preventDefault()
    event.stopPropagation()
    const liked = !(voiceLibraryState?.likes || []).includes(voice.id)
    api.setVoiceLike(voice.id, liked).then(applyVoiceLibraryPayload).catch(error => setVoiceLibraryError(error?.message || String(error)))
  }

  function toggleVoiceInfo(event: React.MouseEvent, voice: VoiceProfile) {
    event.preventDefault()
    event.stopPropagation()
    setVoiceInfoId(current => current === voice.id ? null : voice.id)
  }

  function replaceTrackVoice(event: React.DragEvent, track: Track) {
    const voice = voiceDropPayload(event)
    if (!voice || track.type !== 'vocal') return
    event.preventDefault()
    event.stopPropagation()
    if (track.frozen) {
      setVoiceLibraryError(t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: track.name }))
      return
    }
    props.updateProject(project => {
      const target = project.tracks.find(item => item.id === track.id)
      if (!target || target.type !== 'vocal' || target.frozen) return
      target.voice_id = voice.id
      target.reference_voice_path = voice.path
    }, false)
    markVoiceUsed(voice.id)
    props.onSelect(track.id)
  }

  async function runBounceAction(trackId: string, destination: 'replace' | 'new_track') {
    if (!props.onBounceInPlace) return
    const targetProjectId = props.project.id
    const menuSeq = menuSeqRef.current
    try {
      await props.onBounceInPlace(trackId, null, destination)
      if (projectIdRef.current === targetProjectId && menuSeqRef.current === menuSeq) setMenu(null)
    } catch {
      // App surfaces the server error.
    }
  }

  async function runFreezeAction(trackId: string, unfreeze = false) {
    const callback = unfreeze ? props.onUnfreezeTrack : props.onFreezeTrack
    if (!callback) return
    const targetProjectId = props.project.id
    const menuSeq = menuSeqRef.current
    try {
      await callback(trackId)
      if (projectIdRef.current === targetProjectId && menuSeqRef.current === menuSeq) setMenu(null)
    } catch {
      // App surfaces the truthful server error; keep the menu available for retry.
    }
  }

  function focusTrackName(trackId: string) {
    const input = nameInputs.current[trackId]
    if (!input) return
    input.focus()
    input.select()
    setMenu(null)
  }

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return
      const keyName = event.key.toLowerCase()
      if (keyName === 't') {
        event.preventDefault()
        event.stopPropagation()
        props.onAddTrack('audio', props.selectedTrackId)
      } else if (keyName === 'r' && props.selectedTrackId) {
        event.preventDefault()
        event.stopPropagation()
        focusTrackName(props.selectedTrackId)
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  })

  function applyTrackSelection(trackId: string, shiftKey = false) {
    const anchorId = selectionAnchorRef.current || props.selectedTrackId
    if (shiftKey && anchorId && anchorId !== trackId) {
      const anchorIndex = props.project.tracks.findIndex(track => track.id === anchorId)
      const targetIndex = props.project.tracks.findIndex(track => track.id === trackId)
      if (anchorIndex >= 0 && targetIndex >= 0) {
        const [from, to] = anchorIndex < targetIndex ? [anchorIndex, targetIndex] : [targetIndex, anchorIndex]
        setSelectedTrackIds(props.project.tracks.slice(from, to + 1).map(track => track.id))
      }
    } else {
      selectionAnchorRef.current = trackId
      setSelectedTrackIds([trackId])
      props.onSelectionChange?.(trackId)
    }
    props.onSelect(trackId)
  }

  function selectTrack(event: React.MouseEvent, trackId: string) {
    if (event.shiftKey) event.preventDefault()
    applyTrackSelection(trackId, event.shiftKey)
  }

  function openMenu(event: React.MouseEvent, trackId: string) {
    event.preventDefault()
    event.stopPropagation()
    setLanesMenuOpen(false)
    setAddMenuOpen(false)
    setVoiceLibraryOpen(false)
    if (!orderedSelection().includes(trackId)) {
      selectionAnchorRef.current = trackId
      setSelectedTrackIds([trackId])
      props.onSelectionChange?.(trackId)
    }
    props.onSelect(trackId)
    if (event.type === 'click' && menu?.trackId === trackId) {
      setMenu(null)
      return
    }
    menuSeqRef.current += 1
    setMenu({ trackId, x: event.clientX, y: event.clientY })
  }

  function selectionForMenu(menuTrackId: string) {
    const ordered = orderedSelection()
    return ordered.includes(menuTrackId) ? ordered : [menuTrackId]
  }

  function copyTracks(ids: string[]) {
    const ordered = orderedSelection(ids)
    trackClipboardRef.current = props.project.tracks.filter(track => ordered.includes(track.id)).map(track => JSON.parse(JSON.stringify(track)) as Track)
    setMenu(null)
  }

  function cutTracks(ids: string[]) {
    const ordered = orderedSelection(ids)
    trackClipboardRef.current = props.project.tracks.filter(track => ordered.includes(track.id)).map(track => JSON.parse(JSON.stringify(track)) as Track)
    deleteTracks(ordered, false)
    setMenu(null)
  }

  function pasteTracksBelow(targetTrackId: string) {
    if (!trackClipboardRef.current.length) return
    const pastedIds: string[] = []
    props.updateProject(project => {
      const index = project.tracks.findIndex(track => track.id === targetTrackId)
      if (index < 0) return
      const validBusIds = new Set((project.buses || []).map(bus => bus.id))
      const pasted = trackClipboardRef.current.map(track => cloneTrackModel(track, false, validBusIds))
      pastedIds.push(...pasted.map(track => track.id))
      project.tracks.splice(index + 1, 0, ...pasted)
    }, false)
    if (pastedIds.length) {
      selectionAnchorRef.current = pastedIds[0]
      setSelectedTrackIds(pastedIds)
      props.onSelect(pastedIds[pastedIds.length - 1])
    }
    setMenu(null)
  }

  function duplicateTracks(ids: string[]) {
    const ordered = orderedSelection(ids)
    const duplicatedIds: string[] = []
    props.updateProject(project => {
      const sourceTracks = project.tracks.filter(track => ordered.includes(track.id))
      if (!sourceTracks.length) return
      const validBusIds = new Set((project.buses || []).map(bus => bus.id))
      const copies = sourceTracks.map(track => cloneTrackModel(track, true, validBusIds))
      duplicatedIds.push(...copies.map(track => track.id))
      const lastIndex = Math.max(...sourceTracks.map(source => project.tracks.findIndex(track => track.id === source.id)))
      project.tracks.splice(lastIndex + 1, 0, ...copies)
    }, false)
    if (duplicatedIds.length) {
      selectionAnchorRef.current = duplicatedIds[0]
      setSelectedTrackIds(duplicatedIds)
      props.onSelect(duplicatedIds[duplicatedIds.length - 1])
    }
    setMenu(null)
  }

  function moveTrack(trackId: string, direction: -1 | 1) {
    props.updateProject(project => {
      const index = project.tracks.findIndex(track => track.id === trackId)
      const target = index + direction
      if (index < 0 || target < 0 || target >= project.tracks.length) return
      const [track] = project.tracks.splice(index, 1)
      project.tracks.splice(target, 0, track)
    }, false)
    setMenu(null)
  }

  function deleteTracks(ids: string[], closeMenu = true) {
    const ordered = orderedSelection(ids)
    const firstIndex = props.project.tracks.findIndex(track => track.id === ordered[0])
    const fallback = props.project.tracks.find((track, index) => index >= firstIndex && !ordered.includes(track.id)) || [...props.project.tracks].reverse().find(track => !ordered.includes(track.id))
    props.updateProject(project => {
      project.tracks = project.tracks.filter(track => !ordered.includes(track.id))
    }, false)
    if (props.selectedTrackId && ordered.includes(props.selectedTrackId) && fallback) props.onSelect(fallback.id)
    selectionAnchorRef.current = fallback?.id
    setSelectedTrackIds(fallback ? [fallback.id] : [])
    if (closeMenu) setMenu(null)
  }

  function setTrackColor(ids: string[], color: string) {
    const ordered = orderedSelection(ids)
    props.updateProject(project => {
      for (const track of project.tracks) if (ordered.includes(track.id)) track.color = color
    }, false)
    setMenu(null)
  }


  function openDoublesPanel(trackId: string) {
    setDoublesTrackId(trackId)
    setDoublesCount(2)
    setDoublesSimilarity(87.5)
    setDoublesRandomPitch(false)
    setDoublesError('')
    setMenu(null)
  }

  async function submitDoubles() {
    if (!doublesTrackId || !props.onCreateVocalDoubles || doublesBusy) return
    const targetProjectId = props.project.id
    const seq = ++doublesSeqRef.current
    setDoublesBusy(true)
    setDoublesError('')
    try {
      await props.onCreateVocalDoubles(doublesTrackId, {
        count: doublesCount,
        similarity: doublesSimilarity,
        randomize_user_pitch: doublesRandomPitch,
      })
      if (projectIdRef.current === targetProjectId && doublesSeqRef.current === seq) setDoublesTrackId(null)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && doublesSeqRef.current === seq) setDoublesError(error?.message || String(error))
    } finally {
      if (projectIdRef.current === targetProjectId && doublesSeqRef.current === seq) setDoublesBusy(false)
    }
  }

  function openHarmonyPanel(trackId: string) {
    const source = props.project.tracks.find(track => track.id === trackId)
    setHarmonyTrackId(trackId)
    setHarmonyMode('third_up')
    setHarmonyDelayTicks(12)
    setHarmonyVolume(Math.max(0.2, Math.min(1, (source?.volume ?? 0.8) * 0.8)))
    setHarmonyScaleRoot(storedScaleRoot())
    setHarmonyScaleType(storedScaleType())
    setHarmonyError('')
    setMenu(null)
  }

  async function submitHarmony() {
    if (!harmonyTrackId || !props.onCreateHarmony || harmonyBusy) return
    const targetProjectId = props.project.id
    const seq = ++harmonySeqRef.current
    setHarmonyBusy(true)
    setHarmonyError('')
    try {
      await props.onCreateHarmony(harmonyTrackId, {
        mode: harmonyMode,
        delay_ticks: Math.max(0, Math.min(240, Math.round(harmonyDelayTicks))),
        volume: Math.max(0, Math.min(1, harmonyVolume)),
        scale_root: harmonyScaleRoot,
        scale_type: harmonyScaleType,
      })
      if (projectIdRef.current === targetProjectId && harmonySeqRef.current === seq) setHarmonyTrackId(null)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && harmonySeqRef.current === seq) setHarmonyError(error?.message || String(error))
    } finally {
      if (projectIdRef.current === targetProjectId && harmonySeqRef.current === seq) setHarmonyBusy(false)
    }
  }

  const premadeVoices = voices.filter(voice => voice.origin === 'premade-open-demo')
  const customVoices = voices.filter(voice => voice.origin !== 'premade-open-demo')
  const voiceLikes = new Set(voiceLibraryState?.likes || [])
  const voiceRecentRank = new Map((voiceLibraryState?.recent || []).map((item, index) => [item.voice_id, index]))
  const voiceLanguages = Array.from(new Set(voices.map(voice => voice.native_language || 'unknown'))).sort()
  const normalizedVoiceQuery = voiceLibraryQuery.trim().toLowerCase()
  const visibleLibraryVoices = voices.filter(voice => {
    if (voiceLibraryTab === 'premade' && voice.origin !== 'premade-open-demo') return false
    if (voiceLibraryTab === 'custom' && voice.origin === 'premade-open-demo') return false
    if (voiceLibraryTab === 'likes' && !voiceLikes.has(voice.id)) return false
    if (voiceLibraryTab === 'recent' && !voiceRecentRank.has(voice.id)) return false
    if (voiceLanguageFilter !== 'all' && (voice.native_language || 'unknown') !== voiceLanguageFilter) return false
    if (voiceQualityFilter === 'clean' && voice.quality_warnings.length) return false
    if (voiceQualityFilter === 'warnings' && !voice.quality_warnings.length) return false
    if (normalizedVoiceQuery) {
      const haystack = `${voice.name} ${voice.id} ${voice.origin || 'custom'} ${voice.native_language || 'unknown'} ${(voice.tags || []).join(' ')} ${voice.license_label || ''}`.toLowerCase()
      if (!haystack.includes(normalizedVoiceQuery)) return false
    }
    return true
  }).sort((a, b) => voiceLibraryTab === 'recent' ? (voiceRecentRank.get(a.id) ?? 999) - (voiceRecentRank.get(b.id) ?? 999) : 0)

  function renderVoiceLibraryCard(voice: VoiceProfile) {
    const provenance = voice.license_label ? ` · ${voice.license_label}` : ''
    const liked = voiceLikes.has(voice.id)
    const infoOpen = voiceInfoId === voice.id
    return (
      <div key={voice.id} className={`voice-library-card${props.voicePlacementVoiceId === voice.id ? ' armed' : ''}${voice.origin === 'premade-open-demo' ? ' premade' : ''}`} draggable title={`${voice.duration_seconds.toFixed(1)}s · ${voice.sample_rate}Hz${provenance}${voice.quality_warnings.length ? ` · ${voice.quality_warnings.join('; ')}` : ''}`} onDragStart={event => {
        event.dataTransfer.setData('application/x-bdf-studio-voice', JSON.stringify(voice))
        event.dataTransfer.effectAllowed = 'copy'
      }} onClick={() => props.onVoicePlacementChange?.(props.voicePlacementVoiceId === voice.id ? null : { id: voice.id, name: voice.name, path: voice.path })}>
        <div className="voice-library-card-title">
          <b>{voice.name}</b>
          <span className="voice-card-tools">
            <button type="button" aria-label={liked ? t('Unlike {name}', { name: voice.name }) : t('Like {name}', { name: voice.name })} className={liked ? 'voice-like active' : 'voice-like'} title={liked ? t('Unlike voice') : t('Like voice')} onClick={event => toggleVoiceLike(event, voice)}>
              <Heart size={11} fill={liked ? 'currentColor' : 'none'} aria-hidden="true" />
            </button>
            <button type="button" aria-label={infoOpen ? t('Hide info for {name}', { name: voice.name }) : t('Show info for {name}', { name: voice.name })} className={infoOpen ? 'voice-info-toggle active' : 'voice-info-toggle'} title={t('Voice info')} onClick={event => toggleVoiceInfo(event, voice)}>
              <Info size={11} aria-hidden="true" />
            </button>
          </span>
        </div>
        <span>{voice.duration_seconds.toFixed(1)}s · {t('{count}ch', { count: voice.channels })}{voice.native_language ? ` · ${voice.native_language}` : ''}{voice.quality_warnings.length ? ` · ${voice.quality_warnings.length === 1 ? t('{count} warning', { count: 1 }) : t('{count} warnings', { count: voice.quality_warnings.length })}` : ''}</span>
        {voice.license_label && <em>{t('CC BY 4.0 studio WAV · info for full provenance')}</em>}
        {infoOpen && (
          <div className="voice-library-info">
            <div>{voice.origin === 'premade-open-demo' ? t('Built-in open demo') : t('Custom zero-shot')} · {(voice.sample_rate / 1000).toFixed(1)}kHz · {(voice.size_bytes / 1024).toFixed(0)}KB</div>
            <div>{t('peak {peak} · RMS {rms}dB · voiced {voiced}s', { peak: voice.peak_level.toFixed(2), rms: voice.rms_dbfs.toFixed(1), voiced: voice.voiced_seconds.toFixed(1) })}</div>
            {voice.license_label && <div className="voice-info-license">{voice.license_label}</div>}
            {(voice.tags || []).length > 0 && <div>{t('tags {tags}', { tags: (voice.tags || []).join(', ') })}</div>}
            {voice.source_voice_id && <div>{t('trimmed from {id} at {start}–{end}s', { id: voice.source_voice_id, start: voice.trim_start_seconds?.toFixed(2) ?? '', end: voice.trim_end_seconds?.toFixed(2) ?? '' })}</div>}
            {voice.quality_warnings.length ? voice.quality_warnings.map((warning, index) => <div key={index} className="voice-info-warning">{warning}</div>) : <div>{t('No measured quality warnings.')}</div>}
          </div>
        )}
      </div>
    )
  }

  const menuTrack = menu ? props.project.tracks.find(track => track.id === menu.trackId) : undefined
  const menuIndex = menuTrack ? props.project.tracks.findIndex(track => track.id === menuTrack.id) : -1
  const menuSelection = menuTrack ? selectionForMenu(menuTrack.id) : []
  const menuWidth = 220
  const [measuredMenuHeight, setMeasuredMenuHeight] = useState(660)
  useLayoutEffect(() => {
    const el = trackMenuRef.current
    if (!menu || !el) return
    const h = Math.ceil(el.getBoundingClientRect().height)
    if (h > 0 && h !== measuredMenuHeight) setMeasuredMenuHeight(h)
  }, [menu, menuTrack?.id, menuTrack?.type, menuTrack?.frozen, menuSelection.length])
  const effectiveMenuHeight = Math.min(measuredMenuHeight, Math.max(120, window.innerHeight - 12))
  const menuLeft = menu ? Math.max(6, Math.min(menu.x, window.innerWidth - menuWidth - 6)) : 0
  const menuTop = menu ? Math.max(6, Math.min(menu.y, window.innerHeight - effectiveMenuHeight - 6)) : 0

  const showRailToggles = laneTopPadding >= 68
  const railToggleReserve = showRailToggles ? Math.min(66, laneTopPadding) : 0

  return (
    <aside ref={asideRef} className="track-list v2-track-rail">
      <div className="panel-title-row v2-rail-head">
        <button
          type="button"
          ref={lanesMenuTriggerRef}
          className={`v2-rail-icon-btn ${lanesMenuOpen ? 'active' : ''}`}
          title={t('Global lanes & Voice Library')}
          aria-label={t('Track lanes menu')}
          onPointerDown={event => event.stopPropagation()}
          onClick={event => {
            event.stopPropagation()
            setAddMenuOpen(false)
            setMenu(null)
            setLanesMenuOpen(open => !open)
          }}
        >
          <Menu size={13} strokeWidth={1.9} aria-hidden="true" />
        </button>
        {!showRailToggles && (
          <button
            type="button"
            className={`v2-rail-icon-btn voice-library-toggle ${voiceLibraryOpen ? 'active' : ''}`}
            title={t('Open the local zero-shot Voice Library; drag voices onto vocal tracks or the canvas')}
            aria-label={t('Voices')}
            onClick={() => {
              setLanesMenuOpen(false)
              setAddMenuOpen(false)
              setMenu(null)
              setVoiceLibraryOpen(open => !open)
            }}
          >
            <Mic size={12} strokeWidth={1.9} aria-hidden="true" />
          </button>
        )}
        <button
          type="button"
          ref={addMenuTriggerRef}
          className={`v2-rail-icon-btn ${addMenuOpen ? 'active' : ''}`}
          title={t('Add track')}
          aria-label={t('Add track')}
          onPointerDown={event => event.stopPropagation()}
          onClick={event => {
            event.stopPropagation()
            setLanesMenuOpen(false)
            setVoiceLibraryOpen(false)
            setMenu(null)
            setAddMenuOpen(open => !open)
          }}
        >
          <Plus size={13} strokeWidth={2} aria-hidden="true" />
        </button>
      </div>
      {lanesMenuOpen && (
        <div ref={lanesMenuRef} className="rail-menu-popover" role="menu" aria-label={t('Track lanes options')} onPointerDown={event => event.stopPropagation()}>
          <button
            type="button"
            className={`rail-menu-item ${props.globalTracksVisible === false ? '' : 'active'}`}
            title={t('Show/hide Tempo and Signature tracks')}
            onClick={() => { props.onGlobalTracksToggle?.(); setLanesMenuOpen(false) }}
          >
            <span>{t('BPM/SIG')}</span>
            <em>{props.globalTracksVisible === false ? t('Hidden') : t('Shown')}</em>
          </button>
          <button
            type="button"
            className={`rail-menu-item ${props.chordTrackVisible === false ? '' : 'active'}`}
            title={t('Show/hide Chord Track')}
            onClick={() => { props.onChordTrackToggle?.(); setLanesMenuOpen(false) }}
          >
            <span>{t('Chord')}</span>
            <em>{props.chordTrackVisible === false ? t('Hidden') : t('Shown')}</em>
          </button>
          <button
            type="button"
            className={`rail-menu-item ${props.videoTrackVisible === false ? '' : 'active'}`}
            title={t('Show/hide Video Track')}
            onClick={() => { props.onVideoTrackToggle?.(); setLanesMenuOpen(false) }}
          >
            <span>{t('Video')}</span>
            <em>{props.videoTrackVisible === false ? t('Hidden') : t('Shown')}</em>
          </button>
          <button
            type="button"
            className={`rail-menu-item ${voiceLibraryOpen ? 'active' : ''}`}
            title={t('Open the local zero-shot Voice Library')}
            onClick={() => { setVoiceLibraryOpen(open => !open); setLanesMenuOpen(false) }}
          >
            <span>{t('Voices')}</span>
            <em>{voiceLibraryOpen ? t('Open') : (locale === 'zh-CN' ? '声库' : 'Library')}</em>
          </button>
        </div>
      )}
      {addMenuOpen && (
        <div ref={addMenuRef} className="rail-menu-popover" role="menu" aria-label={t('Add track')} onPointerDown={event => event.stopPropagation()}>
          <button type="button" className="rail-menu-item" onClick={() => { props.onAddTrack('vocal'); setAddMenuOpen(false) }}>
            <Mic size={13} aria-hidden="true" />
            <span>{t('+ Vocal')}</span>
          </button>
          <button type="button" className="rail-menu-item" onClick={() => { props.onAddTrack('accompaniment'); setAddMenuOpen(false) }}>
            <AudioWaveform size={13} aria-hidden="true" />
            <span>{t('+ BGM')}</span>
          </button>
          <button type="button" className="rail-menu-item" title={t('Create a non-source General MIDI track')} onClick={() => { props.onAddTrack('midi'); setAddMenuOpen(false) }}>
            <Music2 size={13} aria-hidden="true" />
            <span>{t('+ MIDI')}</span>
          </button>
          <button type="button" className="rail-menu-item" title={t('Create an open MIDI-DDSP AI instrument track')} onClick={() => { props.onAddTrack('ai_instrument'); setAddMenuOpen(false) }}>
            <Sparkles size={13} aria-hidden="true" />
            <span>{t('+ AI')}</span>
          </button>
        </div>
      )}
      <div ref={scrollRef} className="tracks-scroll" style={{ paddingTop: railToggleReserve, height: laneViewportHeight || undefined }}>
        {showRailToggles && (
          <div className="rail-global-toggles">
            <button
              type="button"
              className="rail-square-btn"
              title={t('Open Mixer (M)').split('(M)').join(`(${bindingHint('mixer.toggle')})`)}
              aria-label={t('Open Mixer')}
              onClick={() => props.onOpenMixer?.()}
            >
              <SlidersVertical size={12} aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`rail-square-btn ${props.globalTracksVisible === false ? '' : 'active'}`}
              title={t('Show/hide Tempo and Signature tracks')}
              onClick={props.onGlobalTracksToggle}
            >
              <span>BPM</span>
            </button>
            <button
              type="button"
              className={`rail-square-btn ${props.chordTrackVisible === false ? '' : 'active'}`}
              title={t('Show/hide Chord Track')}
              onClick={props.onChordTrackToggle}
            >
              <Layers size={12} aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`rail-square-btn voice-library-toggle ${voiceLibraryOpen ? 'active' : ''}`}
              title={t('Open the local zero-shot Voice Library; drag voices onto vocal tracks or the canvas')}
              onClick={() => {
                setLanesMenuOpen(false)
                setAddMenuOpen(false)
                setMenu(null)
                setVoiceLibraryOpen(open => !open)
              }}
            >
              <Mic size={12} aria-hidden="true" />
            </button>
          </div>
        )}
        <div className="tracks-lane-clip" style={{ marginTop: Math.max(0, laneTopPadding - railToggleReserve) }}>
          <div ref={laneInnerRef} className="tracks-lane-inner">
        {props.project.tracks.map((track, trackIndex) => (
          <div
            key={track.id}
            data-track-id={track.id}
            className={`track-card ${orderedSelection().includes(track.id) ? 'multi-selected' : ''} ${track.id === props.selectedTrackId ? 'selected' : ''}`}
            onClick={event => selectTrack(event, track.id)}
            onContextMenu={event => openMenu(event, track.id)}
            onDragOver={event => { if (track.type === 'vocal' && !track.frozen && event.dataTransfer.types.includes('application/x-bdf-studio-voice')) { event.preventDefault(); event.dataTransfer.dropEffect = 'copy' } }}
            onDrop={event => replaceTrackVoice(event, track)}
          >
            <div className="track-corner-index" style={{ background: track.color }} title={t('Track {index}', { index: trackIndex + 1 })}>
              <span>{trackIndex + 1}</span>
            </div>
            <div className="track-avatar-wrap">
              {track.type === 'vocal' ? (
                <button
                  type="button"
                  className="track-avatar-badge track-type-icon type-vocal track-voice-entry"
                  style={{ borderColor: track.color }}
                  title={t('Open Voice Library for this vocal track')}
                  onClick={event => {
                    event.stopPropagation()
                    setLanesMenuOpen(false)
                    setAddMenuOpen(false)
                    setMenu(null)
                    setVoiceLibraryOpen(true)
                  }}
                >
                  <Mic size={13} strokeWidth={1.85} aria-hidden="true" />
                </button>
              ) : (
                <span
                  className={`track-avatar-badge track-type-icon type-${track.type}`}
                  style={{ borderColor: track.color }}
                  title={t('{type} track', { type: t(TRACK_TYPE_LABEL_KEYS[track.type]) })}
                >
                  {track.type === 'midi' ? (
                    <Music2 size={13} strokeWidth={1.85} aria-hidden="true" />
                  ) : track.type === 'ai_instrument' ? (
                    <Sparkles size={13} strokeWidth={1.85} aria-hidden="true" />
                  ) : (
                    <AudioWaveform size={13} strokeWidth={1.85} aria-hidden="true" />
                  )}
                </span>
              )}
              {track.id === (selectionAnchorRef.current || props.selectedTrackId) && (
                <span className="record-arm-dot" title={t('First selected track is armed for recording')} />
              )}
              {track.frozen && (
                <span
                  className={`freeze-badge ${frozenTrackIsFresh(props.project, track) ? '' : 'stale'}`}
                  title={frozenTrackIsFresh(props.project, track) ? t('Track is frozen; source editing is locked') : t('Frozen audio is stale because tempo or room context changed')}
                >
                  <Snowflake size={10} strokeWidth={2} aria-hidden="true" />
                </span>
              )}
              {vocalRenderIsStale(props.project, track) && (
                <span className="stale-render-badge v2-stale-dot" title={t('Notes/expression/tempo/voice changed after this render')} />
              )}
            </div>
            <input
              ref={element => { nameInputs.current[track.id] = element }}
              className="track-name"
              aria-label={t('Track {index} name', { index: trackIndex + 1 })}
              title={track.name}
              value={renameDraft?.trackId === track.id ? renameDraft.value : track.name}
              onFocus={() => {
                renameEscapedRef.current = false
                setRenameDraft({ trackId: track.id, value: track.name })
              }}
              onMouseDown={e => {
                if (e.button !== 0) return
                e.stopPropagation()
                if (e.shiftKey) {
                  e.preventDefault()
                  if (typeof document !== 'undefined' && document.activeElement instanceof HTMLElement && document.activeElement.classList.contains('track-name')) {
                    document.activeElement.blur()
                  }
                }
                applyTrackSelection(track.id, e.shiftKey)
              }}
              onClick={e => e.stopPropagation()}
              onKeyDown={e => {
                if (isImeComposing(e.nativeEvent)) return
                if (e.key === 'Escape') {
                  e.preventDefault()
                  e.stopPropagation()
                  renameEscapedRef.current = true
                  setRenameDraft(null)
                  e.currentTarget.blur()
                } else if (e.key === 'Enter') {
                  e.preventDefault()
                  e.stopPropagation()
                  e.currentTarget.blur()
                }
              }}
              onChange={e => setRenameDraft({ trackId: track.id, value: e.target.value })}
              onBlur={() => {
                const draft = renameDraft?.trackId === track.id ? renameDraft.value : null
                setRenameDraft(null)
                if (renameEscapedRef.current) {
                  renameEscapedRef.current = false
                  return
                }
                if (draft !== null) {
                  const nextName = draft.trim()
                  if (nextName && nextName !== track.name) {
                    props.onPatchTrack(track.id, { name: nextName })
                  }
                }
              }}
            />
            <div className="track-quick-actions" onClick={event => event.stopPropagation()}>
              <button
                type="button"
                className={track.mute ? 'track-mute active' : 'track-mute'}
                title={track.mute ? t('Unmute track') : t('Mute track')}
                onClick={event => { event.stopPropagation(); props.onPatchTrack(track.id, { mute: !track.mute }) }}
              >
                {track.mute ? <VolumeX size={10} aria-hidden="true" /> : <Volume2 size={10} aria-hidden="true" />}
              </button>
              <button
                type="button"
                className={track.solo ? 'track-solo active' : 'track-solo'}
                title={t('Solo — Ctrl/⌘ click for additive multi-solo')}
                onClick={event => { event.stopPropagation(); props.onSoloTrack ? props.onSoloTrack(track.id, event.ctrlKey || event.metaKey) : props.onPatchTrack(track.id, { solo: !track.solo }) }}
              >S</button>
              <button
                type="button"
                className="track-fx"
                title={t('Open mixer for track effects and level control')}
                onClick={event => { event.stopPropagation(); props.onOpenMixer?.() }}
              >FX</button>
              <button
                type="button"
                className="track-menu-button"
                title={t('Track operations')}
                aria-label={t('Track operations')}
                onClick={event => openMenu(event, track.id)}
              >
                <MoreHorizontal size={11} aria-hidden="true" />
              </button>
            </div>
          </div>
        ))}
          </div>
        </div>
      </div>
      {voiceLibraryOpen && (
        <div ref={voiceLibraryRef} className="voice-library-popover" onClick={event => event.stopPropagation()}>
          <div className="voice-library-head">
            <strong>{t('Voice Library')}</strong>
            <span>{t('local')}</span>
            <button type="button" aria-label={t('Close voice library')} onClick={() => { setVoiceLibraryOpen(false); props.onVoicePlacementChange?.(null) }}>
              <X size={13} aria-hidden="true" />
            </button>
          </div>
          <div className="voice-library-controls">
            <input aria-label={t('Search voices')} placeholder={t('Search voices')} value={voiceLibraryQuery} onChange={event => setVoiceLibraryQuery(event.target.value)} />
            <DawSelect
              compact
              ariaLabel={t('Voice language filter')}
              value={voiceLanguageFilter}
              onChange={setVoiceLanguageFilter}
              options={[
                { value: 'all', label: t('All languages') },
                ...voiceLanguages.map(language => ({ value: language, label: language === 'unknown' ? t('Unknown language') : t(language) })),
              ]}
            />
            <DawSelect
              compact
              ariaLabel={t('Voice quality filter')}
              value={voiceQualityFilter}
              onChange={setVoiceQualityFilter}
              options={[
                { value: 'all', label: t('All quality') },
                { value: 'clean', label: t('No warnings') },
                { value: 'warnings', label: t('Has warnings') },
              ]}
            />
          </div>
          <div className="voice-library-tabs" role="tablist" aria-label={t('Voice sources')}>
            {([
              ['all', t('All'), t('All voices ({count})', { count: voices.length })],
              ['premade', t('Demo'), t('Pre-made open demos ({count})', { count: premadeVoices.length })],
              ['custom', t('User'), t('Custom zero-shot ({count})', { count: customVoices.length })],
              ['likes', '♥', t('Likes ({count})', { count: voiceLikes.size })],
              ['recent', t('Rec'), t('Recent voice use')],
            ] as const).map(([tab, label, fullLabel]) => (
              <button key={tab} data-voice-tab={tab} role="tab" aria-selected={voiceLibraryTab === tab} title={fullLabel} className={voiceLibraryTab === tab ? 'active' : ''} onClick={() => setVoiceLibraryTab(tab)}>{label}</button>
            ))}
          </div>
          {voiceLibraryError && <div className="error-text">{voiceLibraryError}</div>}
          {!voiceLibraryError && !visibleLibraryVoices.length && (
            <div className="voice-library-empty">{normalizedVoiceQuery || voiceLanguageFilter !== 'all' || voiceQualityFilter !== 'all' ? t('No voices match the truthful local metadata filters.') : voiceLibraryTab === 'likes' ? t('No liked voices yet. Use the heart on a real voice card.') : voiceLibraryTab === 'recent' ? t('No recent voice use yet. Assign or place a voice in a project.') : voiceLibraryTab === 'premade' ? t('Bundled open demo references are missing; reinstall BDF Studio resources.') : voiceLibraryTab === 'custom' ? t('No custom reference voices yet. Upload or trim one in the vocal inspector, then drag it onto the canvas.') : t('No voices available.')}</div>
          )}
          {visibleLibraryVoices.map(renderVoiceLibraryCard)}
          <div className="voice-library-note">{t('Click a voice to arm placement, then click a vocal lane or empty canvas. Drag onto canvas or a vocal track header to assign. Likes and Recent track local usage after assignment; bundled presets use CC BY 4.0 VocalSet lossless dry vocal WAVs.')}</div>
        </div>
      )}
      {menu && menuTrack && (() => {
        const multiSelected = menuSelection.length > 1
        const singleTrackOnlyTitle = t('Select a single track to edit this property')
        return (
        <ContextMenu
          menuRef={trackMenuRef}
          x={menuLeft}
          y={menuTop}
          className="track-context-menu"
          style={{ width: menuWidth, maxHeight: 'calc(100vh - 12px)', overflowY: 'auto' }}
          onClose={() => setMenu(null)}
          onPointerDown={event => event.stopPropagation()}
          onContextMenu={event => event.preventDefault()}
        >
          {multiSelected && <div className="track-selection-count">{t('{count} tracks selected', { count: menuSelection.length })}</div>}
          <button role="menuitem" disabled={multiSelected} title={multiSelected ? singleTrackOnlyTitle : undefined} onClick={() => focusTrackName(menuTrack.id)}>{t('Rename track')}</button>
          <button role="menuitem" onClick={() => copyTracks(menuSelection)}>{menuSelection.length > 1 ? t('Copy {count} tracks', { count: menuSelection.length }) : t('Copy track')}</button>
          <button role="menuitem" onClick={() => cutTracks(menuSelection)}>{menuSelection.length > 1 ? t('Cut {count} tracks', { count: menuSelection.length }) : t('Cut track')}</button>
          <button role="menuitem" disabled={!trackClipboardRef.current.length} onClick={() => pasteTracksBelow(menuTrack.id)}>{t('Paste tracks below')}</button>
          <button role="menuitem" onClick={() => duplicateTracks(menuSelection)}>{menuSelection.length > 1 ? t('Duplicate {count} tracks', { count: menuSelection.length }) : t('Duplicate track')}</button>
          <button role="menuitem" disabled={menuSelection.length !== 1 || menuTrack.type !== 'vocal' || !menuTrack.notes.length || !props.onCreateVocalDoubles} title={menuTrack.type !== 'vocal' ? t('Vocal doubles require a vocal track') : !menuTrack.notes.length ? t('Vocal doubles require notes') : t('Create editable humanized vocal-double tracks')} onClick={() => openDoublesPanel(menuTrack.id)}>{t('Create vocal doubles')}</button>
          <button role="menuitem" disabled={menuSelection.length !== 1 || menuTrack.type !== 'vocal' || !menuTrack.notes.length || !props.onCreateHarmony} title={menuTrack.type !== 'vocal' ? t('Harmony generation requires a vocal track') : !menuTrack.notes.length ? t('Harmony generation requires notes') : t('Create one editable chord/scale-aware harmony vocal track')} onClick={() => openHarmonyPanel(menuTrack.id)}>{t('Create harmony…')}</button>
          <button role="menuitem" disabled={menuSelection.length !== 1 || menuIndex <= 0} title={menuSelection.length !== 1 ? t('Move one track at a time') : undefined} onClick={() => moveTrack(menuTrack.id, -1)}>{t('Move up')}</button>
          <button role="menuitem" disabled={menuSelection.length !== 1 || menuIndex < 0 || menuIndex >= props.project.tracks.length - 1} title={menuSelection.length !== 1 ? t('Move one track at a time') : undefined} onClick={() => moveTrack(menuTrack.id, 1)}>{t('Move down')}</button>
          {(menuTrack.type === 'vocal' || menuTrack.type === 'midi' || menuTrack.type === 'ai_instrument') && (
            <button
              role="menuitem"
              disabled={menuSelection.length !== 1 || !props.onFreezeTrack}
              title={menuTrack.frozen ? t('Render the preserved source again and replace the frozen cache') : t('Bake source audio and effects into a lightweight locked cache')}
              onClick={() => void runFreezeAction(menuTrack.id)}
            >
              {menuTrack.frozen ? t('Re-freeze track') : t('Freeze track')}
            </button>
          )}
          {menuTrack.frozen && (
            <button role="menuitem" disabled={menuSelection.length !== 1 || !props.onUnfreezeTrack} onClick={() => void runFreezeAction(menuTrack.id, true)}>{t('Unfreeze track')}</button>
          )}
          {menuTrack.frozen && (
            <div className={`track-freeze-state ${frozenTrackIsFresh(props.project, menuTrack) ? '' : 'stale'}`}>
              {frozenTrackIsFresh(props.project, menuTrack) ? t('Frozen — editing locked') : t('Frozen audio stale — re-freeze or unfreeze')}
            </div>
          )}
          <button
            role="menuitem"
            disabled={menuSelection.length !== 1 || Boolean(menuTrack.frozen) || !props.onBounceInPlace}
            title={menuTrack.frozen ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: menuTrack.name }) : t('Render the whole track source to a standard editable PCM audio clip on this lane')}
            onClick={() => void runBounceAction(menuTrack.id, 'replace')}
          >{t('Bounce track in place')}</button>
          <button role="menuitem" disabled={menuSelection.length !== 1 || !props.onBounceInPlace} title={t('Render the whole track source to a standard PCM clip on a new audio track with the same live mix chain')} onClick={() => void runBounceAction(menuTrack.id, 'new_track')}>{t('Bounce track to new audio track')}</button>
          <div className="track-menu-mixing" onClick={event => event.stopPropagation()}>
            <label title={multiSelected ? singleTrackOnlyTitle : undefined}>
              <span>{t('Volume')}</span>
              <DawSlider ariaLabel={t('Track volume')} min={0} max={2} step={0.01} defaultValue={0.8} disabled={multiSelected} value={menuTrack.volume} onChange={val => props.onPatchTrack(menuTrack.id, { volume: val })} />
            </label>
            <label title={multiSelected ? singleTrackOnlyTitle : undefined}>
              <span>{t('Pan')}</span>
              <DawSlider ariaLabel={t('Track pan')} min={-1} max={1} step={0.01} defaultValue={0} bipolar disabled={multiSelected} value={menuTrack.pan} onChange={val => props.onPatchTrack(menuTrack.id, { pan: val })} />
            </label>
          </div>
          {!multiSelected && menuTrack.type === 'vocal' && (
            <div className="track-menu-host" onClick={event => event.stopPropagation()}>
              <span>{t('OpenUtau host')}</span>
              <input
                aria-label={t('OpenUtau singer id')}
                placeholder={t('singer id (optional)')}
                disabled={Boolean(menuTrack.frozen)}
                title={menuTrack.frozen ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: menuTrack.name }) : undefined}
                value={menuTrack.openutau_singer || ''}
                onChange={event => { if (!menuTrack.frozen) props.onPatchTrack(menuTrack.id, { openutau_singer: event.target.value }) }}
              />
              <input
                aria-label={t('OpenUtau phonemizer id')}
                placeholder={t('phonemizer id (optional)')}
                disabled={Boolean(menuTrack.frozen)}
                title={menuTrack.frozen ? t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: menuTrack.name }) : undefined}
                value={menuTrack.openutau_phonemizer || ''}
                onChange={event => { if (!menuTrack.frozen) props.onPatchTrack(menuTrack.id, { openutau_phonemizer: event.target.value }) }}
              />
            </div>
          )}
          <div className="track-color-row">
            {TRACK_COLORS.map(color => (
              <button
                key={color}
                className={`track-color-swatch ${menuTrack.color === color ? 'active' : ''}`}
                style={{ background: color }}
                title={t('Color {color}', { color })}
                onClick={() => setTrackColor(menuSelection, color)}
              />
            ))}
          </div>
          <button role="menuitem" className="danger" onClick={() => deleteTracks(menuSelection)}>{menuSelection.length > 1 ? t('Delete {count} tracks', { count: menuSelection.length }) : t('Delete track')}</button>
        </ContextMenu>
        )
      })()}
      {doublesTrackId && (
        <div className="modal-backdrop" onClick={() => !doublesBusy && setDoublesTrackId(null)}>
          <div ref={doublesDialogRef} className="doubles-dialog" onClick={event => event.stopPropagation()}>
            <div className="doubles-head">
              <h3>{t('Create vocal doubles')}</h3>
              <button type="button" className="popover-close" aria-label={t('Close vocal doubles')} disabled={doublesBusy} onClick={() => setDoublesTrackId(null)}>
                <X size={13} aria-hidden="true" />
              </button>
            </div>
            <p className="hint">{t('Creates editable humanized vocal tracks with deterministic ±50% / ±75% stereo pan placement.')}</p>
            <div className="doubles-field">
              <span className="doubles-field-label">{t('Double tracks')}</span>
              <DraftNumberInput ariaLabel={t('Double track count')} min={1} max={4} integer value={doublesCount} onCommit={setDoublesCount} />
            </div>
            <div className="doubles-field">
              <span className="doubles-field-label">{t('Similarity {value}%', { value: doublesSimilarity.toFixed(1) })}</span>
              <DawSlider ariaLabel={t('Doubles similarity')} min={50} max={100} step={0.5} defaultValue={87.5} value={doublesSimilarity} onChange={setDoublesSimilarity} />
            </div>
            <div className="doubles-field">
              <span className="doubles-field-label">{t('Variation')}</span>
              <DawCheckbox checked={doublesRandomPitch} onChange={setDoublesRandomPitch} label={t('Randomize user-drawn pitch')} />
            </div>
            <p className="hint">{t('Humanizes note timing, duration, and consonant durations while preserving first-vowel anchors.')}</p>
            {doublesError && <div className="error-text">{doublesError}</div>}
            <div className="dialog-actions">
              <button type="button" disabled={doublesBusy} onClick={() => setDoublesTrackId(null)}>{t('Cancel')}</button>
              <button type="button" className="primary" disabled={doublesBusy} onClick={() => void submitDoubles()}>{doublesBusy ? t('Creating…') : t('Create doubles')}</button>
            </div>
          </div>
        </div>
      )}
      {harmonyTrackId && (
        <div className="modal-backdrop" onClick={() => !harmonyBusy && setHarmonyTrackId(null)}>
          <div ref={harmonyDialogRef} className="doubles-dialog harmony-dialog" data-testid="harmony-dialog" onClick={event => event.stopPropagation()}>
            <div className="doubles-head">
              <h3>{t('Create harmony')}</h3>
              <button type="button" className="popover-close" aria-label={t('Close harmony dialog')} disabled={harmonyBusy} onClick={() => setHarmonyTrackId(null)}>
                <X size={13} aria-hidden="true" />
              </button>
            </div>
            <p className="hint">{t('Creates one normal editable vocal track and never overwrites the source melody. Chord events choose diatonic third/fifth quality when present; otherwise the fallback scale below is used.')}</p>
            <div className="doubles-field">
              <span className="doubles-field-label">{t('Harmony interval')}</span>
              <DawSelect
                ariaLabel={t('Harmony interval')}
                value={harmonyMode}
                onChange={value => setHarmonyMode(value as HarmonyMode)}
                options={HARMONY_MODE_OPTIONS.map(option => ({ value: option.value, label: t(option.label) }))}
              />
            </div>
            <div className="doubles-field">
              <span className="doubles-field-label">{t('Voice delay {value} ticks', { value: Math.round(harmonyDelayTicks) })}</span>
              <DawSlider ariaLabel={t('Harmony voice delay')} min={0} max={240} step={1} defaultValue={12} value={harmonyDelayTicks} onChange={setHarmonyDelayTicks} />
            </div>
            <div className="doubles-field">
              <span className="doubles-field-label">{t('Harmony volume {value}%', { value: Math.round(harmonyVolume * 100) })}</span>
              <DawSlider ariaLabel={t('Harmony volume')} min={0} max={1} step={0.01} defaultValue={0.65} value={harmonyVolume} onChange={setHarmonyVolume} />
            </div>
            <div className="doubles-field harmony-key-grid">
              <label>
                <span className="doubles-field-label">{t('Fallback key')}</span>
                <DawSelect
                  ariaLabel={t('Fallback key root')}
                  value={String(harmonyScaleRoot)}
                  onChange={value => setHarmonyScaleRoot(Number(value))}
                  options={SCALE_ROOT_NAMES.map((label, index) => ({ value: String(index), label }))}
                />
              </label>
              <label>
                <span className="doubles-field-label">{t('Scale')}</span>
                <DawSelect
                  ariaLabel={t('Fallback scale type')}
                  value={harmonyScaleType}
                  onChange={setHarmonyScaleType}
                  options={SCALE_TYPES.map(([id, label]) => ({ value: id, label: t(label) }))}
                />
              </label>
            </div>
            <p className="hint">{t('Deterministic chord-scale writing aid. Generated notes, lyrics, phonemes, timing, volume, and clips remain fully editable.')}</p>
            {harmonyError && <div className="error-text">{harmonyError}</div>}
            <div className="dialog-actions">
              <button type="button" disabled={harmonyBusy} onClick={() => setHarmonyTrackId(null)}>{t('Cancel')}</button>
              <button type="button" className="primary" disabled={harmonyBusy} onClick={() => void submitHarmony()}>{harmonyBusy ? t('Creating…') : t('Create harmony')}</button>
            </div>
          </div>
        </div>
      )}
    </aside>
  )
}

export default memo(TrackList, (prev, next) =>
  prev.project === next.project
  && prev.selectedTrackId === next.selectedTrackId
  && prev.globalTracksVisible === next.globalTracksVisible
  && prev.chordTrackVisible === next.chordTrackVisible
  && prev.videoTrackVisible === next.videoTrackVisible
  && prev.voicePlacementVoiceId === next.voicePlacementVoiceId
  && prev.onSelect === next.onSelect
  && prev.onSelectionChange === next.onSelectionChange
  && prev.onAddTrack === next.onAddTrack
  && prev.onPatchTrack === next.onPatchTrack
  && prev.onSoloTrack === next.onSoloTrack
  && prev.updateProject === next.updateProject
  && prev.onGlobalTracksToggle === next.onGlobalTracksToggle
  && prev.onChordTrackToggle === next.onChordTrackToggle
  && prev.onVideoTrackToggle === next.onVideoTrackToggle
  && prev.onOpenMixer === next.onOpenMixer
  && prev.onVoicePlacementChange === next.onVoicePlacementChange
  && prev.onCreateVocalDoubles === next.onCreateVocalDoubles
  && prev.onCreateHarmony === next.onCreateHarmony
  && prev.onFreezeTrack === next.onFreezeTrack
  && prev.onUnfreezeTrack === next.onUnfreezeTrack
  && prev.onBounceInPlace === next.onBounceInPlace,
)
