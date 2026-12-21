import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W41-D1-01: App live playback silences chordBuffer when anySolo is active', () => {
  const app = read('App.tsx')
  assert.match(
    app,
    /const chordState = targetProject\.chord_track\s*\n\s*const chordBuffer = chordState && !chordState\.mute && !anySolo && chordState\.clips\?\.length\s*\n\s*\? await renderChordPlaybackBuffer\(ctx, targetProject\)\s*\n\s*: null/,
  )
})
