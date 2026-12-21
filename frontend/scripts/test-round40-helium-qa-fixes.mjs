import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W40-D2-01: PianoRoll insertClipboardNotes preserves disabled clip ownership, resolves per assigned clip, and selects switched sibling clip', () => {
  const pr = read('components/PianoRoll.tsx')
  const start = pr.indexOf('function insertClipboardNotes(')
  const end = pr.indexOf('async function pasteClipboard(')
  assert.ok(start >= 0 && end > start, 'insertClipboardNotes block not found')
  const body = pr.slice(start, end)

  assert.doesNotMatch(body, /if\s*\(\s*activeClip\?\.disabled\s*\)/, 'must not orphan notes as clip_id: null inside a disabled active clip')
  assert.match(body, /const targetClipId: string \| null = siblingOwner \? siblingOwner\.id : \(props\.clipId \|\| null\)/)
  assert.match(body, /for \(const scopeClipId of assignedClipIds\) \{\s*\n\s*resolveNoteOverlaps\(track, priorityIds, scopeClipId \?\? ''\)\s*\n\s*\}/)
  assert.match(body, /if \(soleClipId && soleClipId !== props\.clipId\) switchedClipId = soleClipId/)
  assert.match(body, /if \(switchedClipId\) props\.onSelectVocalClip\?\.\(switchedClipId\)/)
})
