import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-shortcuts-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/shortcuts.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  SHORTCUT_DEFINITIONS,
  SHORTCUT_STORAGE_KEY,
  chordFromEvent,
  findShortcutConflict,
  formatChord,
  getShortcutOverrides,
  isImeComposing,
  matchesShortcut,
  normalizeChord,
  resetAllShortcutOverrides,
  resetShortcutOverride,
  setShortcutOverride,
  shortcutBindings,
} = require(join(outDir, 'shortcuts.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const keyEvent = (key, extra = {}) => ({ key, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...extra })

test.afterEach(() => {
  resetAllShortcutOverrides()
  delete global.window
})

test('shortcut definitions are unique, categorized, scoped, and preserve existing default chords', () => {
  const ids = SHORTCUT_DEFINITIONS.map(item => item.id)
  assert.equal(new Set(ids).size, ids.length)
  for (const definition of SHORTCUT_DEFINITIONS) {
    assert.ok(definition.label.length > 3, `${definition.id} needs a user-facing label`)
    assert.ok(['arrangement', 'piano-roll', 'mixer', 'transport'].includes(definition.category))
    assert.ok(['global', 'arrangement', 'piano-roll', 'midi-editor', 'mixer'].includes(definition.scope))
    assert.equal(typeof definition.customizable, 'boolean')
    assert.ok(definition.defaultBindings.length || definition.displayBindings?.length, `${definition.id} needs a visible binding`)
  }
  assert.deepEqual(shortcutBindings('transport.play-pause'), ['Space'])
  assert.deepEqual(shortcutBindings('edit.undo'), ['Mod+Z'])
  assert.deepEqual(shortcutBindings('edit.redo'), ['Mod+Shift+Z', 'Mod+Y'])
  assert.deepEqual(shortcutBindings('arrangement.consolidate'), ['Mod+J'])
  assert.deepEqual(shortcutBindings('piano.open-phonemes'), ['Alt+P'])
  assert.equal(SHORTCUT_DEFINITIONS.find(item => item.id === 'piano.paste')?.customizable, false)
  assert.equal(SHORTCUT_DEFINITIONS.find(item => item.id === 'piano.nudge-notes')?.customizable, false)
  assert.equal(SHORTCUT_DEFINITIONS.find(item => item.id === 'transport.virtual-piano-notes')?.customizable, false)
})

test('chords normalize Ctrl and Command as Mod and represent printable shifted question mark portably', () => {
  assert.equal(normalizeChord('ctrl+shift+z'), 'Mod+Shift+Z')
  assert.equal(normalizeChord('cmd+shift+z'), 'Mod+Shift+Z')
  assert.equal(normalizeChord('Control+Alt+p'), 'Mod+Alt+P')
  assert.equal(chordFromEvent(keyEvent('?', { shiftKey: true })), '?')
  assert.equal(chordFromEvent(keyEvent('/', { shiftKey: true })), '/')
  assert.equal(chordFromEvent(keyEvent(' ')), 'Space')
  assert.equal(chordFromEvent(keyEvent('z', { ctrlKey: true, shiftKey: true })), 'Mod+Shift+Z')
  assert.equal(formatChord('Mod+Shift+Z'), 'Ctrl/⌘+Shift+Z')
  assert.equal(normalizeChord('Shift+?'), '?')
  assert.equal(normalizeChord('Ctrl++'), 'Mod++')
  assert.equal(normalizeChord('+'), '+')
})

test('registry matching honors defaults, valid overrides, reset, and hard conflicts', () => {
  assert.equal(matchesShortcut(keyEvent(' '), 'transport.play-pause'), true)
  assert.equal(matchesShortcut(keyEvent('z', { ctrlKey: true }), 'edit.undo'), true)
  assert.equal(matchesShortcut(keyEvent('z', { ctrlKey: true, shiftKey: true }), 'edit.redo'), true)
  assert.equal(matchesShortcut(keyEvent('y', { metaKey: true }), 'edit.redo'), true)

  assert.equal(findShortcutConflict('arrangement.copy', 'Ctrl+Z')?.id, 'edit.undo')
  assert.equal(findShortcutConflict('midi.cut-selection', 'Ctrl+C')?.id, 'piano.copy')
  assert.equal(findShortcutConflict('midi.cut-selection', 'Ctrl+V')?.id, 'piano.paste')
  assert.equal(findShortcutConflict('midi.cut-selection', 'ArrowLeft')?.id, 'piano.nudge-notes')
  assert.equal(findShortcutConflict('midi.split-clip', 'Ctrl+E'), null)
  assert.equal(findShortcutConflict('piano.tool-select', 'ArrowLeft')?.id, 'piano.nudge-notes')
  assert.equal(findShortcutConflict('piano.copy', 'Ctrl+J')?.id, 'piano.merge-notes')
  assert.equal(findShortcutConflict('transport.play-pause', 'Space'), null)
  assert.throws(() => setShortcutOverride('transport.play-pause', 'Ctrl+Z'), /conflict/)
  assert.throws(() => setShortcutOverride('piano.paste', 'Ctrl+Alt+V'), /not customizable/)

  setShortcutOverride('transport.play-pause', 'Ctrl+Alt+P')
  assert.deepEqual(getShortcutOverrides(), { 'transport.play-pause': 'Mod+Alt+P' })
  assert.equal(matchesShortcut(keyEvent('p', { ctrlKey: true, altKey: true }), 'transport.play-pause'), true)
  assert.equal(matchesShortcut(keyEvent(' '), 'transport.play-pause'), false)
  resetShortcutOverride('transport.play-pause')
  assert.equal(matchesShortcut(keyEvent(' '), 'transport.play-pause'), true)
})

test('IME composition events suppress global shortcut and chord matching', () => {
  assert.equal(isImeComposing(keyEvent(' ', { isComposing: true })), true)
  assert.equal(isImeComposing(keyEvent('Process')), true)
  assert.equal(isImeComposing(keyEvent(' ', { keyCode: 229 })), true)
  assert.equal(isImeComposing(keyEvent(' ', { nativeEvent: { isComposing: true } })), true)
  assert.equal(isImeComposing(keyEvent(' ')), false)

  assert.equal(matchesShortcut(keyEvent(' ', { isComposing: true }), 'transport.play-pause'), false)
  assert.equal(matchesShortcut(keyEvent('Process'), 'transport.play-pause'), false)
  assert.equal(matchesShortcut(keyEvent('Backspace', { keyCode: 229 }), 'piano.delete'), false)
})

test('valid overrides persist through the documented localStorage key and reset removes them', () => {
  const store = new Map()
  global.window = {
    localStorage: {
      getItem: key => store.has(key) ? store.get(key) : null,
      setItem: (key, value) => store.set(key, String(value)),
      removeItem: key => store.delete(key),
    },
  }
  setShortcutOverride('mixer.toggle', 'Ctrl+Alt+M')
  assert.equal(store.get(SHORTCUT_STORAGE_KEY), JSON.stringify({ 'mixer.toggle': 'Mod+Alt+M' }))
  resetShortcutOverride('mixer.toggle')
  assert.equal(store.has(SHORTCUT_STORAGE_KEY), false)
})

test('shortcut center and remappable handlers are structurally wired without replacing clipboard paste events', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /import ShortcutHelp/)
  assert.match(app, /matchesShortcut\(event, 'help\.shortcuts'\)/)
  assert.match(app, /matchesShortcut\(event, 'transport\.play-pause'\)/)
  assert.match(app, /matchesShortcut\(event, 'edit\.undo'\)/)
  assert.match(app, /<ShortcutHelp open=\{shortcutHelpOpen\}/)
  assert.match(app, /isShortcutCaptureEvent\(event\)/)

  const transport = read('../src/components/TransportBar.tsx')
  assert.match(transport, /data-testid="shortcut-help-button"/)
  assert.match(transport, /matchesShortcut\(event, 'transport\.toggle-recording'\)/)
  assert.match(transport, /isShortcutCaptureEvent\(event\)/)

  const arrangement = read('../src/components/ArrangementView.tsx')
  assert.match(arrangement, /matchesShortcut\(event, 'arrangement\.loop-from-selection'\)/)
  assert.match(arrangement, /matchesShortcut\(event, 'arrangement\.copy'\)/)
  assert.match(arrangement, /addEventListener\('paste', onArrangementPaste, true\)/)
  assert.match(arrangement, /isShortcutCaptureEvent\(event\)/)

  const piano = read('../src/components/PianoRoll.tsx')
  assert.match(piano, /matchesShortcut\(event, 'piano\.merge-notes'\)/)
  assert.match(piano, /matchesShortcut\(event, 'piano\.tool-pencil'\)/)
  assert.match(piano, /addEventListener\('paste', onPaste, true\)/)

  const generalMidi = read('../src/components/GeneralMidiEditor.tsx')
  assert.match(generalMidi, /matchesShortcut\(event, 'piano\.tool-select'\)/)
  assert.match(generalMidi, /matchesShortcut\(event, 'piano\.copy'\)/)
  assert.match(generalMidi, /matchesShortcut\(event, 'midi\.cut-selection'\)/)
  assert.match(generalMidi, /matchesShortcut\(event, 'midi\.split-clip'\)/)
  for (const laneFile of ['../src/components/AutomationLane.tsx', '../src/components/TempoLane.tsx', '../src/components/SignatureLane.tsx']) {
    const lane = read(laneFile)
    assert.match(lane, /matchesShortcut\(event, 'arrangement\.copy'\)/)
  }
  for (const laneFile of ['../src/components/TempoLane.tsx', '../src/components/SignatureLane.tsx', '../src/components/ChordLane.tsx']) {
    const lane = read(laneFile)
    assert.match(lane, /matchesShortcut\(event, 'arrangement\.delete'\)/)
  }
  assert.match(read('../src/components/TempoLane.tsx'), /fixedPasteChord/)
  assert.match(read('../src/components/SignatureLane.tsx'), /fixedPasteChord/)

  const studioDock = read('../src/components/StudioDock.tsx')
  assert.match(studioDock, /shortcutBindings\('mixer\.toggle'\)/)

  const modal = read('../src/components/ShortcutHelp.tsx')
  assert.match(modal, /findShortcutConflict/)
  assert.match(modal, /setShortcutOverride/)
  assert.match(modal, /resetAllShortcutOverrides/)
  assert.match(modal, /shortcut-search/)
  assert.match(modal, /closeOnEscape=\{!recordingId\}/)
  assert.match(modal, /autoFocus data-testid="shortcut-search"/)
  assert.match(read('../src/components/daw/DawModal.tsx'), /event\.key !== 'Escape'/)
  assert.match(modal, /closest\('button'\)/)

  const zh = read('../src/i18n/zhCN/shell.ts')
  for (const text of ['快捷键', '自定义快捷键仅保存在当前浏览器或桌面配置中。', '与「{action}」冲突', '虚拟钢琴音符键']) {
    assert.ok(zh.includes(text), `missing zh-CN shortcut text: ${text}`)
  }
})
