export type ShortcutCategory = 'arrangement' | 'piano-roll' | 'mixer' | 'transport'
export type ShortcutScope = 'global' | 'arrangement' | 'piano-roll' | 'midi-editor' | 'mixer'

export interface ShortcutDefinition {
  id: string
  category: ShortcutCategory
  scope: ShortcutScope
  label: string
  defaultBindings: string[]
  displayBindings?: string[]
  customizable: boolean
  referenceNote?: string
}

export const SHORTCUT_STORAGE_KEY = 'bdf_studio_shortcut_overrides_v1'

export const SHORTCUT_DEFINITIONS: ShortcutDefinition[] = [
  { id: 'help.shortcuts', category: 'transport', scope: 'global', label: 'Open shortcut reference', defaultBindings: ['?'], customizable: true },
  { id: 'transport.play-pause', category: 'transport', scope: 'global', label: 'Play / pause', defaultBindings: ['Space'], customizable: true },
  { id: 'transport.continue-play', category: 'transport', scope: 'global', label: 'Continue playback without returning to the pause position', defaultBindings: ['Shift+Space'], customizable: true },
  { id: 'transport.back-to-start', category: 'transport', scope: 'global', label: 'Back to start', defaultBindings: ['Enter'], customizable: true },
  { id: 'transport.toggle-loop', category: 'transport', scope: 'global', label: 'Toggle loop playback', defaultBindings: ['L'], customizable: true },
  { id: 'transport.toggle-recording', category: 'transport', scope: 'global', label: 'Start or stop recording', defaultBindings: ['R'], customizable: true },
  { id: 'transport.virtual-keyboard', category: 'transport', scope: 'global', label: 'Toggle virtual MIDI keyboard', defaultBindings: ['/'], customizable: true },
  { id: 'transport.virtual-piano-notes', category: 'transport', scope: 'global', label: 'Virtual piano note keys', defaultBindings: [], displayBindings: ['A W S E D F T G Y H U J K', 'Z X C V'], customizable: false, referenceNote: 'Active only while the virtual MIDI keyboard is enabled.' },
  { id: 'edit.undo', category: 'transport', scope: 'global', label: 'Undo', defaultBindings: ['Mod+Z'], customizable: true },
  { id: 'edit.redo', category: 'transport', scope: 'global', label: 'Redo', defaultBindings: ['Mod+Shift+Z', 'Mod+Y'], customizable: true },
  { id: 'app.toggle-clip-editor', category: 'arrangement', scope: 'global', label: 'Show or hide the clip editor', defaultBindings: ['Shift+Tab'], customizable: true },

  { id: 'arrangement.loop-from-selection', category: 'arrangement', scope: 'arrangement', label: 'Create loop from selected clips or toggle loop', defaultBindings: ['Mod+L'], customizable: true },
  { id: 'arrangement.consolidate', category: 'arrangement', scope: 'arrangement', label: 'Consolidate selected clips', defaultBindings: ['Mod+J'], customizable: true },
  { id: 'arrangement.copy', category: 'arrangement', scope: 'arrangement', label: 'Copy arrangement or lane selection', defaultBindings: ['Mod+C'], customizable: true },
  { id: 'arrangement.insert-warp-marker', category: 'arrangement', scope: 'arrangement', label: 'Insert warp marker at playhead', defaultBindings: ['Mod+I'], customizable: true },
  { id: 'arrangement.delete', category: 'arrangement', scope: 'arrangement', label: 'Delete arrangement, lane, or warp selection', defaultBindings: ['Delete', 'Backspace'], customizable: true },
  { id: 'arrangement.toggle-disabled', category: 'arrangement', scope: 'arrangement', label: 'Activate or deactivate selected clips', defaultBindings: ['0'], customizable: true },
  { id: 'arrangement.paste', category: 'arrangement', scope: 'arrangement', label: 'Paste arrangement clipboard', defaultBindings: ['Mod+V'], customizable: false, referenceNote: 'Paste stays reference-only in v1: system paste is browser-controlled and lane-local paste remains fixed.' },
  { id: 'arrangement.mouse-editing', category: 'arrangement', scope: 'arrangement', label: 'Arrangement mouse editing gestures', defaultBindings: [], displayBindings: ['Drag clips', 'Drag clip edges', 'Marquee select', 'Ctrl/⌘ snap bypass'], customizable: false, referenceNote: 'Mouse and gesture behavior is fixed. Ctrl/⌘ temporarily bypasses clip grid/object snapping after a drag starts.' },

  { id: 'piano.merge-notes', category: 'piano-roll', scope: 'piano-roll', label: 'Merge contiguous selected notes', defaultBindings: ['Mod+J'], customizable: true },
  { id: 'piano.quantize', category: 'piano-roll', scope: 'piano-roll', label: 'Quantize selection or all notes', defaultBindings: ['Mod+U', 'Q'], customizable: true },
  { id: 'piano.select-all', category: 'piano-roll', scope: 'piano-roll', label: 'Select all visible notes', defaultBindings: ['Mod+A'], customizable: true },
  { id: 'piano.lyrics-panel', category: 'piano-roll', scope: 'piano-roll', label: 'Open lyrics panel', defaultBindings: ['Mod+E'], customizable: true },
  { id: 'piano.split-at-playhead', category: 'piano-roll', scope: 'piano-roll', label: 'Split selected note at playhead', defaultBindings: ['Mod+Shift+E'], customizable: true },
  { id: 'piano.copy', category: 'piano-roll', scope: 'piano-roll', label: 'Copy selected notes', defaultBindings: ['Mod+C'], customizable: true },
  { id: 'piano.duplicate', category: 'piano-roll', scope: 'piano-roll', label: 'Duplicate selected notes', defaultBindings: ['Mod+D'], customizable: true },
  { id: 'piano.open-phonemes', category: 'piano-roll', scope: 'piano-roll', label: 'Open phoneme pronunciation editor', defaultBindings: ['Alt+P'], customizable: true },
  { id: 'piano.tool-select', category: 'piano-roll', scope: 'piano-roll', label: 'Select tool', defaultBindings: ['V'], customizable: true },
  { id: 'piano.tool-pencil', category: 'piano-roll', scope: 'piano-roll', label: 'Note brush tool', defaultBindings: ['B'], customizable: true },
  { id: 'piano.tool-slicer', category: 'piano-roll', scope: 'piano-roll', label: 'Note slicer tool', defaultBindings: ['X'], customizable: true },
  { id: 'piano.tool-erase', category: 'piano-roll', scope: 'piano-roll', label: 'Erase tool', defaultBindings: ['E'], customizable: true },
  { id: 'piano.tool-pitch', category: 'piano-roll', scope: 'piano-roll', label: 'Pitch anchor tool', defaultBindings: ['P'], customizable: true },
  { id: 'piano.tool-pitch-brush', category: 'piano-roll', scope: 'piano-roll', label: 'Freehand pitch brush', defaultBindings: ['1'], customizable: true },
  { id: 'piano.tool-fixed-brush', category: 'piano-roll', scope: 'piano-roll', label: 'Fixed pitch brush', defaultBindings: ['2'], customizable: true },
  { id: 'piano.tool-pitch-eraser', category: 'piano-roll', scope: 'piano-roll', label: 'Pitch eraser', defaultBindings: ['3'], customizable: true },
  { id: 'piano.tool-vibrato', category: 'piano-roll', scope: 'piano-roll', label: 'Vibrato tool', defaultBindings: ['4'], customizable: true },
  { id: 'piano.tool-modulation', category: 'piano-roll', scope: 'piano-roll', label: 'Modulation tool', defaultBindings: ['5'], customizable: true },
  { id: 'piano.delete', category: 'piano-roll', scope: 'piano-roll', label: 'Delete selected notes or pitch objects', defaultBindings: ['Delete', 'Backspace'], customizable: true },
  { id: 'piano.paste', category: 'piano-roll', scope: 'piano-roll', label: 'Paste notes at playhead', defaultBindings: ['Mod+V'], customizable: false, referenceNote: 'Paste stays reference-only in v1: system paste is browser-controlled and lane-local paste remains fixed.' },
  { id: 'piano.nudge-notes', category: 'piano-roll', scope: 'piano-roll', label: 'Nudge selected notes', defaultBindings: ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Shift+ArrowLeft', 'Shift+ArrowRight', 'Shift+ArrowUp', 'Shift+ArrowDown'], displayBindings: ['← → ↑ ↓', 'Shift+← → ↑ ↓'], customizable: false, referenceNote: 'Arrow-key nudging remains fixed.' },
  { id: 'piano.mouse-editing', category: 'piano-roll', scope: 'piano-roll', label: 'Piano-roll mouse editing gestures', defaultBindings: [], displayBindings: ['Draw notes', 'Drag notes', 'Marquee select'], customizable: false, referenceNote: 'Mouse and gesture behavior is fixed.' },
  { id: 'midi.cut-selection', category: 'piano-roll', scope: 'midi-editor', label: 'Cut selected MIDI notes or controller anchors', defaultBindings: ['Mod+X'], customizable: true },
  { id: 'midi.split-clip', category: 'piano-roll', scope: 'midi-editor', label: 'Split MIDI clip at playhead', defaultBindings: ['Mod+E'], customizable: true },
  { id: 'midi.toggle-clip-disabled', category: 'piano-roll', scope: 'midi-editor', label: 'Activate or deactivate the edited MIDI clip', defaultBindings: ['0'], customizable: true },

  { id: 'mixer.toggle', category: 'mixer', scope: 'global', label: 'Open or close mixer', defaultBindings: ['M'], customizable: true },
  { id: 'mixer.solo-selected', category: 'mixer', scope: 'global', label: 'Solo selected track', defaultBindings: ['S'], customizable: true },
]

const definitionById = new Map(SHORTCUT_DEFINITIONS.map(definition => [definition.id, definition]))
const modifierOrder = ['Mod', 'Alt', 'Shift']
const modifierKeyNames = new Set(['control', 'ctrl', 'meta', 'cmd', 'command', 'shift', 'alt', 'option'])

function canUseLocalStorage() {
  try {
    return typeof window !== 'undefined' && Boolean(window.localStorage)
  } catch {
    return false
  }
}

export function normalizeKeyName(key: string): string {
  if (key === ' ' || key.toLowerCase() === 'space' || key.toLowerCase() === 'spacebar') return 'Space'
  const lower = key.toLowerCase()
  if (lower === 'esc') return 'Escape'
  if (lower === 'del') return 'Delete'
  if (key.length === 1) return /[a-z]/i.test(key) ? key.toUpperCase() : key
  if (!key.length) return key
  return key[0].toUpperCase() + key.slice(1)
}

function dropShiftForPrintablePunctuation(key: string) {
  return key.length === 1 && !/[a-z0-9]/i.test(key)
}

function splitChordInput(input: string): string[] {
  if (!input.endsWith('+')) return input.split('+').map(part => part.trim()).filter(Boolean)
  let prefix = input.slice(0, -1)
  if (prefix.endsWith('+')) prefix = prefix.slice(0, -1)
  const parts = prefix ? prefix.split('+').map(part => part.trim()).filter(Boolean) : []
  parts.push('+')
  return parts
}

export function normalizeChord(input: string): string | null {
  const rawParts = splitChordInput(input)
  if (!rawParts.length) return null
  const key = normalizeKeyName(rawParts[rawParts.length - 1])
  if (!key || modifierKeyNames.has(key.toLowerCase())) return null
  const modifiers = new Set<string>()
  for (const part of rawParts.slice(0, -1)) {
    const lower = part.toLowerCase()
    if (lower === 'ctrl' || lower === 'control' || lower === 'meta' || lower === 'cmd' || lower === 'command' || lower === 'mod') modifiers.add('Mod')
    else if (lower === 'alt' || lower === 'option') modifiers.add('Alt')
    else if (lower === 'shift') modifiers.add('Shift')
    else return null
  }
  if (dropShiftForPrintablePunctuation(key)) modifiers.delete('Shift')
  const ordered = modifierOrder.filter(modifier => modifiers.has(modifier))
  return [...ordered, key].join('+')
}

const ALT_CODE_PUNCTUATION: Record<string, { normal: string; shifted: string }> = {
  Minus: { normal: '-', shifted: '_' },
  Equal: { normal: '=', shifted: '+' },
  BracketLeft: { normal: '[', shifted: '{' },
  BracketRight: { normal: ']', shifted: '}' },
  Backslash: { normal: '\\', shifted: '|' },
  Semicolon: { normal: ';', shifted: ':' },
  Quote: { normal: '\'', shifted: '"' },
  Comma: { normal: ',', shifted: '<' },
  Period: { normal: '.', shifted: '>' },
  Slash: { normal: '/', shifted: '?' },
  Backquote: { normal: '`', shifted: '~' },
}

function keyNameFromAltEvent(event: KeyboardEvent): string | null {
  const code = event.code || ''
  if (!event.altKey || !code) return null
  if (code === 'Space' && !/^[a-z0-9]$/i.test(event.key) && event.key !== ' ') {
    return 'Space'
  }
  const letterMatch = /^Key([A-Z])$/.exec(code)
  if (letterMatch && !/^[a-z0-9]$/i.test(event.key)) {
    return letterMatch[1]
  }
  const digitMatch = /^Digit([0-9])$/.exec(code)
  if (digitMatch && !/^[a-z0-9]$/i.test(event.key)) {
    return digitMatch[1]
  }
  const punct = ALT_CODE_PUNCTUATION[code]
  if (punct && (event.key === 'Dead' || !/^[\x20-\x7e]$/.test(event.key))) {
    return event.shiftKey ? punct.shifted : punct.normal
  }
  return null
}

function isMacPlatform(): boolean {
  try {
    if (typeof navigator === 'undefined') return false
    const platform = String(navigator.platform || navigator.userAgent || '')
    return /mac/i.test(platform)
  } catch {
    return false
  }
}

export function chordFromEvent(event: KeyboardEvent): string | null {
  const rawKey = event.key || ''
  if (modifierKeyNames.has(rawKey.toLowerCase())) return null
  const altFallback = keyNameFromAltEvent(event)
  const key = altFallback || normalizeKeyName(rawKey)
  if (!key || modifierKeyNames.has(key.toLowerCase())) return null
  const parts: string[] = []
  if (isMacPlatform()) {
    if (event.metaKey) parts.push('Mod')
    if (event.ctrlKey) parts.push('Ctrl')
  } else if (event.ctrlKey || event.metaKey) {
    parts.push('Mod')
  }
  if (event.altKey) parts.push('Alt')
  if (event.shiftKey && !dropShiftForPrintablePunctuation(key)) parts.push('Shift')
  parts.push(key)
  return parts.join('+')
}

export function formatChord(chord: string): string {
  return chord.replace(/^Mod\+/, 'Ctrl/⌘+').replace(/\+Mod\+/, '+Ctrl/⌘+')
}

export function formatPlatformChord(chord: string): string {
  const mac = isMacPlatform()
  return chord
    .replace(/^Mod\+/, mac ? '⌘' : 'Ctrl+')
    .replace(/\+Mod\+/, mac ? '+⌘' : '+Ctrl+')
    .replace(/Ctrl\/⌘\+/g, mac ? '⌘' : 'Ctrl+')
}

type Overrides = Record<string, string>

let memoryOverrides: Overrides = {}

function readStoredOverrides(): Overrides {
  if (!canUseLocalStorage()) return { ...memoryOverrides }
  try {
    const raw = window.localStorage.getItem(SHORTCUT_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const result: Overrides = {}
    for (const [id, value] of Object.entries(parsed)) {
      const definition = definitionById.get(id)
      const chord = typeof value === 'string' ? normalizeChord(value) : null
      if (definition?.customizable && chord) result[id] = chord
    }
    return result
  } catch {
    return {}
  }
}

let overrides: Overrides = readStoredOverrides()
let version = 0
const listeners = new Set<() => void>()

function persistOverrides() {
  memoryOverrides = { ...overrides }
  if (!canUseLocalStorage()) return
  try {
    if (Object.keys(overrides).length) window.localStorage.setItem(SHORTCUT_STORAGE_KEY, JSON.stringify(overrides))
    else window.localStorage.removeItem(SHORTCUT_STORAGE_KEY)
  } catch {
    // Keep in-memory overrides when browser storage is restricted or full.
  }
}

function emitShortcutsChanged() {
  version += 1
  for (const listener of listeners) listener()
}

export function subscribeShortcuts(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function shortcutVersion() {
  return version
}

export function getShortcutOverrides(): Overrides {
  return { ...overrides }
}

export function shortcutDefinition(id: string) {
  return definitionById.get(id)
}

export function shortcutBindings(id: string, overrideMap: Overrides = overrides): string[] {
  const definition = definitionById.get(id)
  if (!definition) return []
  const override = overrideMap[id]
  return override ? [override] : definition.defaultBindings
}

export function normalizedBindings(id: string, overrideMap: Overrides = overrides): string[] {
  return shortcutBindings(id, overrideMap).map(binding => normalizeChord(binding)).filter((binding): binding is string => Boolean(binding))
}

export interface ImeKeyboardEventLike {
  isComposing?: boolean
  key?: string
  keyCode?: number
  nativeEvent?: {
    isComposing?: boolean
    keyCode?: number
  }
}

export function isImeComposing(event: ImeKeyboardEventLike | null | undefined): boolean {
  if (!event) return false
  return Boolean(
    event.isComposing
    || event.nativeEvent?.isComposing
    || event.key === 'Process'
    || event.keyCode === 229
    || event.nativeEvent?.keyCode === 229,
  )
}

export function matchesShortcut(event: KeyboardEvent, id: string): boolean {
  if (isImeComposing(event)) return false
  const chord = chordFromEvent(event)
  if (!chord) return false
  return normalizedBindings(id).includes(chord)
}

export function isShortcutCaptureEvent(event: KeyboardEvent): boolean {
  const target = event.target instanceof Element ? event.target : null
  return Boolean(target?.closest('.shortcut-capture'))
}

const SHARED_GENERAL_MIDI_PIANO_ACTIONS = new Set([
  'piano.tool-select',
  'piano.tool-pencil',
  'piano.tool-erase',
  'piano.copy',
  'piano.duplicate',
  'piano.delete',
  'piano.paste',
  'piano.nudge-notes',
])

function scopesConflict(left: ShortcutScope, right: ShortcutScope) {
  return left === right || left === 'global' || right === 'global'
}

function effectiveScopesConflict(left: ShortcutDefinition, right: ShortcutDefinition) {
  if (scopesConflict(left.scope, right.scope)) return true
  return (SHARED_GENERAL_MIDI_PIANO_ACTIONS.has(left.id) && right.scope === 'midi-editor')
    || (SHARED_GENERAL_MIDI_PIANO_ACTIONS.has(right.id) && left.scope === 'midi-editor')
}

export function findShortcutConflict(id: string, chordInput: string, overrideMap: Overrides = overrides): ShortcutDefinition | null {
  const definition = definitionById.get(id)
  const chord = normalizeChord(chordInput)
  if (!definition || !chord) return null
  for (const other of SHORTCUT_DEFINITIONS) {
    if (other.id === id || !effectiveScopesConflict(definition, other)) continue
    if (normalizedBindings(other.id, overrideMap).includes(chord)) return other
  }
  return null
}

export function setShortcutOverride(id: string, chordInput: string) {
  const definition = definitionById.get(id)
  const chord = normalizeChord(chordInput)
  if (!definition?.customizable || !chord) throw new Error('shortcut is not customizable')
  if (findShortcutConflict(id, chord)) throw new Error('shortcut conflict')
  const previous = overrides
  overrides = { ...overrides, [id]: chord }
  try {
    persistOverrides()
  } catch (error) {
    overrides = previous
    memoryOverrides = { ...previous }
    throw error
  }
  emitShortcutsChanged()
}

export function findResetShortcutConflict(id: string, overrideMap: Overrides = overrides): ShortcutDefinition | null {
  const definition = definitionById.get(id)
  if (!definition || !(id in overrideMap)) return null
  const nextOverrides = Object.fromEntries(Object.entries(overrideMap).filter(([key]) => key !== id))
  for (const binding of definition.defaultBindings) {
    const conflict = findShortcutConflict(id, binding, nextOverrides)
    if (conflict) return conflict
  }
  return null
}

export function resetShortcutOverride(id: string) {
  if (!(id in overrides)) return
  if (findResetShortcutConflict(id)) throw new Error('shortcut conflict')
  const previous = overrides
  overrides = Object.fromEntries(Object.entries(overrides).filter(([key]) => key !== id))
  try {
    persistOverrides()
  } catch (error) {
    overrides = previous
    memoryOverrides = { ...previous }
    throw error
  }
  emitShortcutsChanged()
}

export function resetAllShortcutOverrides() {
  if (!Object.keys(overrides).length) return
  const previous = overrides
  overrides = {}
  try {
    persistOverrides()
  } catch (error) {
    overrides = previous
    memoryOverrides = { ...previous }
    throw error
  }
  emitShortcutsChanged()
}
