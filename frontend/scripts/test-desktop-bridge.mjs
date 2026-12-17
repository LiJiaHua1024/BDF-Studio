import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'openace-desktop-bridge-'))
execFileSync(process.execPath, [
  new URL('../node_modules/typescript/bin/tsc', import.meta.url).pathname,
  'src/desktopBridge.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: new URL('..', import.meta.url).pathname, stdio: 'inherit' })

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


test('current-window control helpers invoke the exact pywebview bridge methods', async () => {
  const calls = []
  const state = { minimized: false, maximized: false }
  const snapshot = extra => ({ ok: true, ...state, frameless: true, ...(extra || {}) })
  global.window = {
    location: { search: '?desktop=1&chrome=frameless' },
    pywebview: {
      api: {
        current_window_state: async () => {
          calls.push('state')
          return snapshot()
        },
        minimize_current_window: async () => {
          calls.push('minimize')
          state.minimized = true
          return snapshot()
        },
        toggle_maximize_current_window: async () => {
          calls.push('toggle')
          state.maximized = !state.maximized
          state.minimized = false
          return snapshot()
        },
        close_current_window: async () => {
          calls.push('close')
          return snapshot({ closed: true })
        },
      },
    },
    close: () => calls.push('window.close'),
  }
  try {
    assert.equal((await getCurrentDesktopWindowState()).maximized, false)
    assert.equal((await minimizeCurrentDesktopWindow()).minimized, true)
    assert.equal((await toggleMaximizeCurrentDesktopWindow()).maximized, true)
    assert.equal((await closeCurrentDesktopWindow()).closed, true)
    assert.deepEqual(calls, ['state', 'minimize', 'toggle', 'close'])
  } finally {
    delete global.window
  }
})

test('current-window helpers wait for delayed pywebview api method injection', async () => {
  const calls = []
  global.window = {
    location: { search: '?desktop=1&chrome=frameless' },
    pywebview: { api: {} },
    setInterval,
    clearInterval,
    setTimeout,
    clearTimeout,
    addEventListener: () => {},
    removeEventListener: () => {},
    close: () => calls.push('window.close'),
  }
  try {
    setTimeout(() => {
      window.pywebview.api.current_window_state = async () => ({ ok: true, minimized: false, maximized: false, frameless: true })
      window.pywebview.api.toggle_maximize_current_window = async () => {
        calls.push('toggle')
        return { ok: true, minimized: false, maximized: true, frameless: true }
      }
    }, 80)
    const result = await toggleMaximizeCurrentDesktopWindow()
    assert.equal(result.maximized, true)
    assert.deepEqual(calls, ['toggle'])
  } finally {
    delete global.window
  }
})


test('native file dialog, reveal, and close-resolution helpers invoke exact pywebview bridge methods', async () => {
  const calls = []
  global.window = {
    location: { search: '?desktop=1&chrome=frameless' },
    pywebview: {
      token: 'session-secret',
      api: {
        current_window_state: async () => ({ ok: true, minimized: false, maximized: false, frameless: true }),
        open_file_dialog: async payload => {
          calls.push(['open', payload])
          return { ok: true, canceled: false, paths: ['/music/in.mid'], path: '/music/in.mid' }
        },
        save_file_dialog: async payload => {
          calls.push(['save', payload])
          return { ok: true, canceled: false, paths: ['/music/out.wav'], path: '/music/out.wav' }
        },
        reveal_path: async path => {
          calls.push(['reveal', path])
          return { ok: true, path, mode: 'select' }
        },
        resolve_close_request: async action => {
          calls.push(['close', action])
          return { ok: true }
        },
      },
    },
  }
  try {
    const openResult = await openDesktopFileDialog({ file_types: ['MIDI files (*.mid;*.midi)'] })
    assert.equal(openResult.path, '/music/in.mid')
    const saveResult = await saveDesktopFileDialog({ save_filename: 'song.wav' })
    assert.equal(saveResult.path, '/music/out.wav')
    assert.equal((await revealDesktopPath('/music/out.wav')).mode, 'select')
    assert.equal((await resolveDesktopClose('cancel')).ok, true)
    assert.equal(desktopSessionToken(), 'session-secret')
    assert.deepEqual(calls.map(call => call[0]), ['open', 'save', 'reveal', 'close'])
    assert.deepEqual(calls[0][1], { file_types: ['MIDI files (*.mid;*.midi)'] })
    assert.deepEqual(calls[1][1], { save_filename: 'song.wav' })
  } finally {
    delete global.window
  }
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
