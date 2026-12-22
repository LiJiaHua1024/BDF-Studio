import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-audio-context-cleanup-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/audioContextCleanup.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })
const { closeAudioContextRef } = require(join(outDir, 'audioContextCleanup.js'))

test('closeAudioContextRef detaches and closes an open shared AudioContext', () => {
  let closeCalls = 0
  const context = {
    state: 'running',
    close() {
      closeCalls += 1
      return Promise.resolve()
    },
  }
  const ref = { current: context }
  closeAudioContextRef(ref)
  assert.equal(ref.current, null)
  assert.equal(closeCalls, 1)
})

test('closeAudioContextRef does not close twice or throw for empty/already-closed refs', () => {
  let closeCalls = 0
  const closed = {
    state: 'closed',
    close() {
      closeCalls += 1
      return Promise.resolve()
    },
  }
  const closedRef = { current: closed }
  closeAudioContextRef(closedRef)
  assert.equal(closedRef.current, null)
  assert.equal(closeCalls, 0)

  const emptyRef = { current: null }
  assert.doesNotThrow(() => closeAudioContextRef(emptyRef))
})
