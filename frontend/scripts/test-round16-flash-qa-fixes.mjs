import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('ArrangementView handles Delete and 0 shortcuts for selected MIDI/vocal clips and guards audio Shift/Ctrl header clicks and frozen voice drops (W16-D3-01..03)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')

  // W16-D3-01: Delete and toggle-disabled fallback to selectedMidiClipId / selectedVocalClipId
  assert.match(src, /if \(selectedTrack && !selectedTrack\.frozen && props\.selectedMidiClipId && \(selectedTrack\.midi_clips \|\| \[\]\)\.some\(clip => clip\.id === props\.selectedMidiClipId\)\) \{\s*event\.preventDefault\(\)\s*event\.stopImmediatePropagation\(\)\s*deleteMidiClip\(\{ trackId: selectedTrack\.id, midiClipId: props\.selectedMidiClipId \}\)/)
  assert.match(src, /if \(selectedTrack && !selectedTrack\.frozen && props\.selectedVocalClipId && \(selectedTrack\.vocal_clips \|\| \[\]\)\.some\(clip => clip\.id === props\.selectedVocalClipId\)\) \{\s*event\.preventDefault\(\)\s*event\.stopImmediatePropagation\(\)\s*void deleteVocalClip\(\{ trackId: selectedTrack\.id, vocalClipId: props\.selectedVocalClipId \}\)/)
  assert.match(src, /toggleMidiClipDisabled\(\{ trackId: selectedTrack\.id, midiClipId: props\.selectedMidiClipId \}\)/)
  assert.match(src, /void toggleVocalClipDisabled\(\{ trackId: selectedTrack\.id, vocalClipId: props\.selectedVocalClipId \}\)/)

  // W16-D3-02: Audio clip Shift+drag slip and Ctrl/Meta deselection bypass whole-clip range move
  assert.match(src, /if \(clip && !event\.ctrlKey && !event\.metaKey && !event\.shiftKey && pos\.y <= audioRowY \+ CLIP_HEADER_BOTTOM && clipInSelectedRange\(track\.id, 'audio', clip\.id, pos\.x\)\)/)

  // W16-D3-03: placeVoiceAt blocks frozen vocal target tracks
  assert.match(src, /function placeVoiceAt[\s\S]{0,420}if \(target\?\.frozen\) \{\s*setClipToolError\(t\('Track "\{name\}" is frozen\. Unfreeze it before editing notes, clips, or effects\.', \{ name: target\.name \}\)\)\s*return false\s*\}/)
})

test('SubWindowApp localizes cross-window conflict banners and action buttons in zh-CN (W16-D4-01)', () => {
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')
  const zhShell = readFileSync(join(frontendDir, 'src/i18n/zhCN/shell.ts'), 'utf-8')

  assert.match(sub, /message: t\('Another window updated conflicting fields \(\{fields\}\)\. Autosave paused to preserve both edits\.', \{ fields: friendlyFields \}\)/)
  assert.match(sub, /formatConflictFieldLabel\(field, base, current, incoming\)/)
  assert.match(sub, /message: t\('Another window saved a newer version while this window had unsaved edits\. Autosave paused\.'\)/)
  assert.match(sub, /message: t\('Another window saved conflicting changes \(\{fields\}\)\. Autosave paused to avoid overwriting\.'/)
  assert.match(sub, /\{t\('Load newer version'\)\}/)
  assert.match(sub, /\{t\('Keep my edits & save'\)\}/)
  assert.match(sub, /\}, \[recordServerSnapshot, setProjectRef, t\]\)/)

  assert.match(zhShell, /'Another window updated conflicting fields \(\{fields\}\)\. Autosave paused to preserve both edits\.'/)
  assert.match(zhShell, /'Another window saved a newer version while this window had unsaved edits\. Autosave paused\.'/)
  assert.match(zhShell, /'Another window saved conflicting changes \(\{fields\}\)\. Autosave paused to avoid overwriting\.'/)
})
