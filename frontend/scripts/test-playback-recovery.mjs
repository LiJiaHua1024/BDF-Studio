import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { mkdtempSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-playback-guard-'))
symlinkSync(fileURLToPath(new URL('../node_modules', import.meta.url)), join(outDir, 'node_modules'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/playbackGuard.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  withPlaybackTimeout,
  isPlaybackStartStale,
  ensureRunningContextWithRebuild,
} = require(join(outDir, 'playbackGuard.js'))

test('withPlaybackTimeout rejects on hang and invokes onTimeout cleanup', async () => {
  let cleaned = false
  await assert.rejects(
    withPlaybackTimeout(new Promise(() => {}), 30, 'audio init timed out', () => { cleaned = true }),
    /audio init timed out/,
  )
  assert.equal(cleaned, true)

  const ok = await withPlaybackTimeout(Promise.resolve(42), 200, 'should not timeout')
  assert.equal(ok, 42)
})

test('isPlaybackStartStale detects hung playback.starting lock past threshold', () => {
  assert.equal(isPlaybackStartStale(false, 0, 5000, 4000), false)
  assert.equal(isPlaybackStartStale(true, 3000, 5000, 4000), false)
  assert.equal(isPlaybackStartStale(true, 1000, 5000, 4000), true)
  assert.equal(isPlaybackStartStale(true, 0, 5000, 4000), true)
  assert.equal(isPlaybackStartStale(true, undefined, 5000, 4000), true)
})

test('ensureRunningContextWithRebuild automatically discards a wedged AudioContext and rebuilds a fresh running one', async () => {
  let resets = 0
  let created = 0
  const contexts = [
    { id: 1, state: 'suspended', async resume() {} }, // stays wedged in suspended
    { id: 2, state: 'suspended', async resume() { this.state = 'running' } }, // fresh context works
  ]

  const result = await ensureRunningContextWithRebuild({
    acquire: () => contexts[created++],
    ensureRunning: async (ctx) => {
      await ctx.resume()
      return ctx.state === 'running'
    },
    resetContext: () => { resets += 1 },
    firstAttemptTimeoutMs: 50,
    rebuildAttemptTimeoutMs: 50,
  })

  assert.equal(result?.id, 2)
  assert.equal(resets, 1)
  assert.equal(created, 2)
})

test('ensureRunningContextWithRebuild resets and never leaves a dead AudioContext cached when both attempts fail', async () => {
  let resets = 0
  const result = await ensureRunningContextWithRebuild({
    acquire: () => ({ state: 'suspended', async resume() {} }),
    ensureRunning: async () => false,
    resetContext: () => { resets += 1 },
    firstAttemptTimeoutMs: 25,
    rebuildAttemptTimeoutMs: 25,
  })
  assert.equal(result, null)
  assert.equal(resets, 2)
})

test('App and desktopBridge enforce graceful audio teardown on close and timeout-guarded playback init', () => {
  const app = read('App.tsx')
  const bridge = read('desktopBridge.ts')

  // Never prewarm a live AudioContext inside preloadPlaybackMedia before user gesture.
  const preloadBlock = app.slice(app.indexOf('const preloadPlaybackMedia'), app.indexOf('useEffect(() => {\n    if (!project) return'))
  assert.doesNotMatch(preloadBlock, /prewarmPlaybackContext\(\)/)

  // Loudness and limiter worklets are cached and timeout-guarded.
  assert.match(app, /const loudnessWorkletLoads = new WeakMap/)
  assert.match(app, /function ensureLoudnessWorklet\(/)
  assert.match(app, /await ensureLoudnessWorklet\(ctx\)/)
  assert.match(app, /withPlaybackTimeout\(\s*ctx\.audioWorklet\.addModule\('\/limiter-worklet\.js'\)/)

  // Playback start uses rebuild-on-wedged-context, stale start recovery, and overall timeout.
  assert.match(app, /const ctx = await ensureRunningContextWithRebuild\(/)
  assert.match(app, /isPlaybackStartStale\(playback\.current\.starting, playback\.current\.startingSince/)
  assert.match(app, /withPlaybackTimeout\(\s*schedulePlayback\(project, startTicks\)/)

  // Window close & unload release WebAudio context cleanly before WebView2 exits,
  // while never killing active playback prematurely when a dirty close is intercepted or cancelled.
  assert.match(app, /registerBeforeDesktopClose\(releaseAudioForUnload\)/)
  assert.match(app, /window\.addEventListener\('pagehide', releaseAudioForUnload\)/)
  assert.match(app, /window\.addEventListener\('beforeunload', releaseAudioForUnload\)/)
  assert.match(bridge, /export function registerBeforeDesktopClose/)
  assert.doesNotMatch(
    bridge,
    /runBeforeDesktopCloseHooks\(\)\s*\n\s*const result = await invokeCurrentWindowControl\('close_current_window'\)/,
  )
  const closeFnMatch = bridge.match(/export async function closeCurrentDesktopWindow[\s\S]*?^}/m)
  assert.ok(closeFnMatch, 'closeCurrentDesktopWindow must exist in desktopBridge.ts')
  assert.match(closeFnMatch[0], /if\s*\(\s*result\?\.ok\s*\)\s*\{\s*if\s*\(\s*result\.closed\s*\)\s*\{\s*runBeforeDesktopCloseHooks\(\)\s*\}/)
  assert.match(closeFnMatch[0], /runBeforeDesktopCloseHooks\(\)\s*\n\s*try\s*\{\s*window\.close\(\)\s*\}\s*catch/)
  const resolveFnMatch = bridge.match(/export async function resolveDesktopClose[\s\S]*?^}/m)
  assert.ok(resolveFnMatch, 'resolveDesktopClose must exist in desktopBridge.ts')
  assert.match(
    resolveFnMatch[0],
    /if\s*\(\s*action === 'close' \|\| action === 'exit'\s*\)\s*\{\s*runBeforeDesktopCloseHooks\(\)\s*\}\s*\n\s*const tauriRes = await invokeTauriCommand/,
  )
})

test('frontend/scripts/*.mjs never use raw import.meta.url.pathname without fileURLToPath', () => {
  const forbidden = new RegExp('import\\.meta\\.url\\)\\.pathname')
  const offenders = []
  for (const name of fs.readdirSync(__dirname).sort()) {
    if (!name.endsWith('.mjs')) continue
    const content = fs.readFileSync(path.join(__dirname, name), 'utf8')
    if (forbidden.test(content)) {
      offenders.push(name)
    }
  }
  assert.deepEqual(offenders, [], `Found Windows-incompatible URL.pathname usage in: ${offenders.join(', ')}`)
})
