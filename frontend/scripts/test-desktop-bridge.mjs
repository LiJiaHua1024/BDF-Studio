import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-desktop-bridge-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/desktopBridge.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  parseSubWindowParams,
  parseDesktopChromeMode,
  isFramelessDesktopChrome,
  isTauriDesktop,
  isDesktopWebView,
  openSubWindow,
  closeSubWindow,
  updateNativeTitle,
  getCurrentDesktopWindowState,
  minimizeCurrentDesktopWindow,
  toggleMaximizeCurrentDesktopWindow,
  closeCurrentDesktopWindow,
  registerBeforeDesktopClose,
  runBeforeDesktopCloseHooks,
  openDesktopFileDialog,
  openDesktopFolderDialog,
  saveDesktopFileDialog,
  revealDesktopPath,
  resolveDesktopClose,
  desktopSessionToken,
  initDesktopSessionToken,
  resetDesktopSessionTokenCacheForTests,
  takeInitialDesktopOpenFile,
  applyDesktopOrCssZoom,
  clampUiZoom,
  stepUiZoom,
  parseInitialUiZoomParam,
  resolveInitialUiZoom,
  classifyDesktopOpenFileKind,
  subWindowUrl,
  shouldSuppressDesktopShortcut,
} = require(join(outDir, 'desktopBridge.js'))

test('parseSubWindowParams extracts desktop flag, allowed subwindow kind, and project id', () => {
  assert.deepEqual(parseSubWindowParams('?desktop=1&window=mixer&project=proj_abc'), {
    kind: 'mixer',
    projectId: 'proj_abc',
    isDesktop: true,
  })
  assert.deepEqual(parseSubWindowParams('?window=unknown&project=proj_abc'), {
    kind: null,
    projectId: 'proj_abc',
    isDesktop: false,
  })
  assert.deepEqual(parseSubWindowParams(''), {
    kind: null,
    projectId: null,
    isDesktop: false,
  })
})

test('parseDesktopChromeMode distinguishes explicit frameless and native shell contracts', () => {
  assert.equal(parseDesktopChromeMode('?desktop=1&chrome=frameless'), 'frameless')
  assert.equal(parseDesktopChromeMode('?desktop=1&chrome=native'), 'native')
  assert.equal(parseDesktopChromeMode('?desktop=1'), null)
  assert.equal(parseDesktopChromeMode('?chrome=bogus'), null)
  assert.equal(isFramelessDesktopChrome('?desktop=1&chrome=frameless'), true)
  assert.equal(isFramelessDesktopChrome('?desktop=1&chrome=native'), false)
  assert.equal(isFramelessDesktopChrome('?desktop=1'), false)
})



test('subWindowUrl encodes standalone subwindow URLs cleanly', () => {
  assert.equal(subWindowUrl('mixer', 'p 1', true), '/?desktop=1&window=mixer&project=p+1')
  assert.equal(subWindowUrl('setup', null, false), '/?window=setup')
})

test('shouldSuppressDesktopShortcut blocks accidental browser reloads/prints while sparing studio chords', () => {
  assert.equal(shouldSuppressDesktopShortcut({ key: 'F5' }), true)
  assert.equal(shouldSuppressDesktopShortcut({ key: 'r', ctrlKey: true }), true)
  assert.equal(shouldSuppressDesktopShortcut({ key: 'R', metaKey: true }), true)
  assert.equal(shouldSuppressDesktopShortcut({ key: 'p', ctrlKey: true }), true)
  assert.equal(shouldSuppressDesktopShortcut({ key: 'r', ctrlKey: true, altKey: true }), false)
  assert.equal(shouldSuppressDesktopShortcut({ key: ' ' }), false)
  assert.equal(shouldSuppressDesktopShortcut({ key: 'z', ctrlKey: true }), false)
})

test('Tauri v2 IPC invoke path handles dialogs, window controls, title, subwindows, and reveal', async () => {
  const calls = []
  global.window = {
    location: { search: '?desktop=1&shell=tauri' },
    __TAURI__: {
      core: {
        invoke: async (cmd, args) => {
          calls.push([cmd, args])
          if (cmd === 'desktop_window_state') return { ok: true, minimized: false, maximized: false, frameless: false }
          if (cmd === 'desktop_minimize') return { ok: true, minimized: true, maximized: false, frameless: false }
          if (cmd === 'desktop_toggle_maximize') return { ok: true, minimized: false, maximized: true, frameless: false }
          if (cmd === 'desktop_close') return { ok: true, closed: true }
          if (cmd === 'desktop_open_subwindow') return true
          if (cmd === 'desktop_open_file_dialog') return { ok: true, canceled: false, paths: ['C:\\Music\\demo.ustx'], path: 'C:\\Music\\demo.ustx' }
          if (cmd === 'desktop_open_folder_dialog') return { ok: true, canceled: false, paths: ['C:\\Music'], path: 'C:\\Music' }
          if (cmd === 'desktop_save_file_dialog') return { ok: true, canceled: false, paths: ['C:\\Music\\out.wav'], path: 'C:\\Music\\out.wav' }
          if (cmd === 'desktop_reveal_path') return { ok: true, path: args.path, mode: 'select' }
          if (cmd === 'desktop_resolve_close') return { ok: true }
          if (cmd === 'get_desktop_token') return 'tauri-secret-token-64hex'
          if (cmd === 'take_initial_open_file') return 'C:\\Music\\opened.ustx'
          return null
        },
      },
    },
  }
  global.document = { title: '' }
  resetDesktopSessionTokenCacheForTests()
  try {
    assert.equal(isTauriDesktop(), true)
    assert.equal(isDesktopWebView(), true)
    assert.equal(await initDesktopSessionToken(), 'tauri-secret-token-64hex')
    assert.equal(desktopSessionToken(), 'tauri-secret-token-64hex')
    assert.equal(await takeInitialDesktopOpenFile(), 'C:\\Music\\opened.ustx')
    assert.equal((await getCurrentDesktopWindowState()).frameless, false)
    assert.equal((await minimizeCurrentDesktopWindow()).minimized, true)
    assert.equal((await toggleMaximizeCurrentDesktopWindow()).maximized, true)
    assert.equal(await openSubWindow('mixer', 'proj_1'), true)
    await closeSubWindow('mixer')
    updateNativeTitle('BDF Studio — Demo')
    assert.equal(global.document.title, 'BDF Studio — Demo')
    assert.equal((await openDesktopFileDialog({ file_types: ['OpenUtau (*.ustx)'] })).path, 'C:\\Music\\demo.ustx')
    assert.equal((await openDesktopFolderDialog({ directory: 'C:\\Music' })).path, 'C:\\Music')
    assert.equal((await saveDesktopFileDialog({ save_filename: 'out.wav' })).path, 'C:\\Music\\out.wav')
    assert.equal((await revealDesktopPath('C:\\Music\\out.wav')).mode, 'select')
    assert.equal((await resolveDesktopClose('exit')).ok, true)
    assert.equal((await closeCurrentDesktopWindow()).closed, true)
    assert.equal(calls.some(c => c[0] === 'desktop_set_title' && c[1].title === 'BDF Studio — Demo'), true)
  } finally {
    resetDesktopSessionTokenCacheForTests()
    delete global.window
    delete global.document
  }
})

test('applyDesktopOrCssZoom clears CSS zoom when native zoom succeeds and falls back when denied/unavailable', async () => {
  let zoomSupported = true
  global.window = {
    location: { search: '?desktop=1&shell=tauri' },
    __TAURI__: {
      core: {
        invoke: async (cmd, args) => {
          if (cmd === 'desktop_set_zoom') {
            if (!zoomSupported) throw new Error('denied')
            return args.zoom
          }
          return null
        },
      },
    },
  }
  global.document = { documentElement: { style: { zoom: '1.2' } } }
  const origErr = console.error
  const logged = []
  console.error = (...args) => logged.push(args.join(' '))
  try {
    await applyDesktopOrCssZoom(1.1)
    assert.equal(global.document.documentElement.style.zoom, '')

    zoomSupported = false
    await applyDesktopOrCssZoom(1.3)
    assert.equal(global.document.documentElement.style.zoom, '1.3')
    assert.equal(logged.some(line => line.includes('[BDF Studio Tauri IPC]') && line.includes('desktop_set_zoom')), true)

    await applyDesktopOrCssZoom(1.0)
    assert.equal(global.document.documentElement.style.zoom, '')
  } finally {
    console.error = origErr
    delete global.window
    delete global.document
  }
})

test('shared zoom helpers and desktop open file classifier stay consistent across windows', () => {
  assert.equal(clampUiZoom(0.1), 0.8)
  assert.equal(clampUiZoom(5.0), 1.6)
  assert.equal(clampUiZoom(Number.NaN), 1.0)
  assert.equal(stepUiZoom(1.0, 'in'), 1.1)
  assert.equal(stepUiZoom(1.1, 'in'), 1.25)
  assert.equal(stepUiZoom(1.6, 'in'), 1.6)
  assert.equal(stepUiZoom(1.0, 'out'), 0.9)
  assert.equal(stepUiZoom(0.8, 'out'), 0.8)
  assert.equal(stepUiZoom(1.4, 'reset'), 1.0)
  assert.equal(parseInitialUiZoomParam('?desktop=1&zoom=1.25'), 1.25)
  assert.equal(parseInitialUiZoomParam('?desktop=1&zoom=5.0'), 1.6)
  assert.equal(parseInitialUiZoomParam('?desktop=1&zoom=0.2'), 0.8)
  assert.equal(parseInitialUiZoomParam('?desktop=1&zoom=abc'), null)
  assert.equal(parseInitialUiZoomParam('?desktop=1'), null)
  assert.equal(resolveInitialUiZoom(null, '?desktop=1&zoom=1.25'), 1.25)
  assert.equal(resolveInitialUiZoom('', '?desktop=1&zoom=1.4'), 1.4)
  assert.equal(resolveInitialUiZoom('1.1', '?desktop=1&zoom=1.25'), 1.1)
  assert.equal(resolveInitialUiZoom('bad', '?desktop=1&zoom=1.25'), 1.25)
  assert.equal(resolveInitialUiZoom(null, '?desktop=1'), 1.0)

  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.bdfproj'), 'bdfproj')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.USTX'), 'ustx')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.svp'), 'svp')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.ufdata'), 'ufdata')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.mid'), 'midi')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.mxl'), 'musicxml')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.wav'), 'audio')
  assert.equal(classifyDesktopOpenFileKind('C:\\a\\demo.txt'), null)
})

test('beforeDesktopClose hooks do not fire on dirty close interception or cancel, and always fire before confirmed exit', async () => {
  const events = []
  const unregister = registerBeforeDesktopClose(() => {
    events.push('hook')
  })
  try {
    // 1. Dirty window click frameless X -> Rust intercepts and returns { ok: true, closed: false } -> hook MUST NOT run.
    events.length = 0
    global.window = {
      location: { search: '?desktop=1&shell=tauri&chrome=frameless' },
      __TAURI__: {
        core: {
          invoke: async (cmd, args) => {
            events.push(`ipc:${cmd}:${args?.action ?? ''}`)
            if (cmd === 'desktop_close') return { ok: true, frameless: true, closed: false }
            if (cmd === 'desktop_resolve_close') return { ok: true, cancelled: args?.action === 'cancel' }
            return null
          },
        },
      },
      close: () => { events.push('window.close') },
    }
    const dirtyCloseRes = await closeCurrentDesktopWindow()
    assert.equal(dirtyCloseRes?.closed, false)
    assert.deepEqual(events, ['ipc:desktop_close:'])

    // 2. User clicks Cancel in close confirmation modal -> hook MUST NOT run.
    events.length = 0
    const cancelRes = await resolveDesktopClose('cancel')
    assert.equal(cancelRes?.ok, true)
    assert.deepEqual(events, ['ipc:desktop_resolve_close:cancel'])

    // 3. User clicks Save and exit ('close') -> hook MUST run before desktop_resolve_close IPC.
    events.length = 0
    const saveExitRes = await resolveDesktopClose('close')
    assert.equal(saveExitRes?.ok, true)
    assert.deepEqual(events, ['hook', 'ipc:desktop_resolve_close:close'])

    // 4. User clicks Exit without saving ('exit') -> hook MUST run before desktop_resolve_close IPC.
    events.length = 0
    const discardExitRes = await resolveDesktopClose('exit')
    assert.equal(discardExitRes?.ok, true)
    assert.deepEqual(events, ['hook', 'ipc:desktop_resolve_close:exit'])

    // 5. Clean window click frameless X -> Rust returns { ok: true, closed: true } -> hook runs immediately.
    events.length = 0
    global.window.__TAURI__.core.invoke = async (cmd) => {
      events.push(`ipc:${cmd}`)
      if (cmd === 'desktop_close') return { ok: true, frameless: true, closed: true }
      return null
    }
    const cleanCloseRes = await closeCurrentDesktopWindow()
    assert.equal(cleanCloseRes?.closed, true)
    assert.deepEqual(events, ['ipc:desktop_close', 'hook'])

    // 6. Browser / non-Tauri fallback (!result?.ok) -> hook runs before window.close().
    events.length = 0
    global.window = {
      location: { search: '' },
      close: () => { events.push('window.close') },
    }
    const fallbackRes = await closeCurrentDesktopWindow()
    assert.equal(fallbackRes, null)
    assert.deepEqual(events, ['hook', 'window.close'])

    // 7. Direct invocation smoke check.
    events.length = 0
    runBeforeDesktopCloseHooks()
    assert.deepEqual(events, ['hook'])
  } finally {
    unregister()
    delete global.window
  }
})
