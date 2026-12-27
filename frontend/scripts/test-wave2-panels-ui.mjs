import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-wave2-panels-'))
symlinkSync(fileURLToPath(new URL('../node_modules', import.meta.url)), join(outDir, 'node_modules'))

execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/shortcuts.ts',
  'src/welcomeTemplates.ts',
  'src/i18n/index.tsx',
  'src/api.ts',
  'src/components/daw/DawSelect.tsx',
  'src/components/daw/DawModal.tsx',
  'src/components/ShortcutHelp.tsx',
  'src/components/LatencyCalibrationWizard.tsx',
  'src/components/VideoMonitor.tsx',
  'src/components/VideoPictureControls.tsx',
  'src/components/MusicEnhancerPanel.tsx',
  'src/components/TrackList.tsx',
  'src/components/SoundPool.tsx',
  'src/components/SpeechStoryboard.tsx',
  'src/components/FlashScorePanel.tsx',
  'src/components/RenderPanel.tsx',
  'src/components/SystemDiagnosticsPanel.tsx',
  '--jsx', 'react-jsx',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--strict', 'false',
  '--skipLibCheck',
  '--esModuleInterop',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

// ---------------------------------------------------------------------------
// Minimal headless DOM + Event + React 19 mount harness (no external deps)
// ---------------------------------------------------------------------------

function createStorage() {
  const map = new Map()
  return {
    getItem: key => (map.has(String(key)) ? map.get(String(key)) : null),
    setItem: (key, val) => map.set(String(key), String(val)),
    removeItem: key => map.delete(String(key)),
    clear: () => map.clear(),
  }
}

function matchesSingleSelector(el, sel) {
  if (!el || el.nodeType !== 1) return false
  const s = sel.trim()
  if (!s) return false
  const notMatch = /^(.*):not\(([^)]+)\)$/.exec(s)
  if (notMatch) {
    return matchesSingleSelector(el, notMatch[1] || '*') && !matchesSingleSelector(el, notMatch[2])
  }
  if (s === '*') return true

  let rest = s
  const tagMatch = /^([a-z0-9_-]+)/i.exec(rest)
  if (tagMatch) {
    if (el.tagName.toLowerCase() !== tagMatch[1].toLowerCase()) return false
    rest = rest.slice(tagMatch[0].length)
  } else if (rest.startsWith('*')) {
    rest = rest.slice(1)
  }

  while (rest.length > 0) {
    if (rest.startsWith('.')) {
      const m = /^\.([a-z0-9_-]+)/i.exec(rest)
      if (!m || !el.classList.contains(m[1])) return false
      rest = rest.slice(m[0].length)
    } else if (rest.startsWith('#')) {
      const m = /^#([a-z0-9_-]+)/i.exec(rest)
      if (!m || el.id !== m[1]) return false
      rest = rest.slice(m[0].length)
    } else if (rest.startsWith('[')) {
      const m = /^\[([^=\]]+)(?:=["']?([^"'\]]*)["']?)?\]/.exec(rest)
      if (!m) return false
      const [, attr, val] = m
      const actual = el.getAttribute(attr)
      if (val === undefined) {
        if (actual === null) return false
      } else if (actual !== val) {
        return false
      }
      rest = rest.slice(m[0].length)
    } else if (rest.startsWith(':')) {
      const m = /^:([a-z0-9_-]+)/i.exec(rest)
      if (!m) return false
      if (m[1] === 'disabled') {
        if (!el.disabled) return false
      } else {
        return false
      }
      rest = rest.slice(m[0].length)
    } else {
      return false
    }
  }
  return true
}

function splitCombinatorParts(selector) {
  const parts = []
  let current = ''
  let inQuotes = null
  let bracketDepth = 0
  for (const ch of selector.trim()) {
    if (inQuotes) {
      current += ch
      if (ch === inQuotes) inQuotes = null
      continue
    }
    if (ch === '"' || ch === "'") {
      inQuotes = ch
      current += ch
      continue
    }
    if (ch === '[' || ch === '(') bracketDepth += 1
    else if ((ch === ']' || ch === ')') && bracketDepth > 0) bracketDepth -= 1
    if (/\s/.test(ch) && bracketDepth === 0) {
      if (current) { parts.push(current); current = '' }
    } else {
      current += ch
    }
  }
  if (current) parts.push(current)
  return parts
}

function matchesSelector(el, selectorList) {
  for (const raw of selectorList.split(',')) {
    const parts = splitCombinatorParts(raw)
    if (!parts.length) continue
    if (parts.length === 1) {
      if (matchesSingleSelector(el, parts[0])) return true
    } else {
      // Handle simple descendant selector e.g. "[data-action-id='x'] .shortcut-customize"
      if (matchesSingleSelector(el, parts[parts.length - 1])) {
        let cur = el.parentNode
        let idx = parts.length - 2
        while (cur && idx >= 0) {
          if (matchesSingleSelector(cur, parts[idx])) idx -= 1
          cur = cur.parentNode
        }
        if (idx < 0) return true
      }
    }
  }
  return false
}

function installFakeDom() {
  const docListeners = new Map()
  const winListeners = new Map()
  const activeIntervals = new Set()
  const activeTimeouts = new Set()
  const doc = {
    nodeType: 9,
    activeElement: null,
    documentElement: null,
    body: null,
    defaultView: null,
    oninput: null,
    onchange: null,
    onfocus: null,
    onblur: null,
    onfocusin: null,
    onfocusout: null,
    onkeydown: null,
    onkeyup: null,
    onclick: null,
    onmousedown: null,
    onpointerdown: null,
  }

  class FakeEvent {
    constructor(type, init = {}) {
      this.type = type
      this.bubbles = init.bubbles !== false
      this.cancelable = init.cancelable !== false
      this.defaultPrevented = false
      this.propagationStopped = false
      this.immediateStopped = false
      this.target = null
      this.currentTarget = null
      Object.assign(this, init)
    }
    preventDefault() {
      if (this.cancelable) this.defaultPrevented = true
    }
    stopPropagation() {
      this.propagationStopped = true
    }
    stopImmediatePropagation() {
      this.propagationStopped = true
      this.immediateStopped = true
    }
  }

  class FakeNode {
    constructor(nodeType) {
      this.nodeType = nodeType
      this.parentNode = null
      this.childNodes = []
      this.ownerDocument = doc
      this._listeners = new Map()
    }
    get firstChild() { return this.childNodes[0] || null }
    get lastChild() { return this.childNodes[this.childNodes.length - 1] || null }
    get nextSibling() {
      if (!this.parentNode) return null
      const idx = this.parentNode.childNodes.indexOf(this)
      return idx >= 0 ? this.parentNode.childNodes[idx + 1] || null : null
    }
    get previousSibling() {
      if (!this.parentNode) return null
      const idx = this.parentNode.childNodes.indexOf(this)
      return idx > 0 ? this.parentNode.childNodes[idx - 1] : null
    }
    get isConnected() {
      let cur = this
      while (cur) {
        if (cur === doc || cur === doc.documentElement) return true
        cur = cur.parentNode
      }
      return false
    }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child)
      child.parentNode = this
      this.childNodes.push(child)
      return child
    }
    insertBefore(child, ref) {
      if (!ref) return this.appendChild(child)
      if (child.parentNode) child.parentNode.removeChild(child)
      const idx = this.childNodes.indexOf(ref)
      if (idx < 0) return this.appendChild(child)
      child.parentNode = this
      this.childNodes.splice(idx, 0, child)
      return child
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child)
      if (idx >= 0) {
        this.childNodes.splice(idx, 1)
        child.parentNode = null
      }
      return child
    }
    contains(other) {
      let cur = other
      while (cur) {
        if (cur === this) return true
        cur = cur.parentNode
      }
      return false
    }
    addEventListener(type, fn, options) {
      const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
      const list = this._listeners.get(type) || []
      list.push({ fn, capture })
      this._listeners.set(type, list)
    }
    removeEventListener(type, fn, options) {
      const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
      const list = this._listeners.get(type) || []
      this._listeners.set(type, list.filter(entry => entry.fn !== fn || entry.capture !== capture))
    }
    dispatchEvent(event) {
      event.target = event.target || this
      const path = []
      let cur = this
      while (cur) {
        path.push(cur)
        cur = cur.parentNode
      }
      path.push(doc, globalThis.window)

      const invoke = (target, capturePhase) => {
        if (event.immediateStopped) return
        event.currentTarget = target
        let entries = []
        if (target === doc) {
          entries = (docListeners.get(event.type) || []).slice()
        } else if (target === globalThis.window) {
          entries = (winListeners.get(event.type) || []).slice()
        } else if (target._listeners) {
          entries = (target._listeners.get(event.type) || []).slice()
        }
        for (const entry of entries) {
          if (entry.capture !== capturePhase) continue
          entry.fn.call(target, event)
          if (event.immediateStopped) break
        }
      }

      for (let i = path.length - 1; i >= 0; i--) {
        if (event.propagationStopped) break
        invoke(path[i], true)
      }
      for (let i = 0; i < path.length; i++) {
        if (event.propagationStopped) break
        if (i > 0 && !event.bubbles) break
        invoke(path[i], false)
      }
      return !event.defaultPrevented
    }
    get textContent() {
      if (this.nodeType === 3) return this.nodeValue
      return this.childNodes.map(c => c.textContent).join('')
    }
    set textContent(val) {
      this.childNodes = []
      if (val !== '' && val !== null && val !== undefined) {
        this.appendChild(doc.createTextNode(String(val)))
      }
    }
  }

  class FakeElement extends FakeNode {
    constructor(tagName) {
      super(1)
      this.tagName = tagName.toUpperCase()
      this._attrs = new Map()
      this._value = ''
      this._defaultValue = ''
      this._valueDirty = false
      this._checked = false
      this.multiple = false
      this.selected = false
      this.defaultSelected = false
      this.style = {}
      this.disabled = false
      this._tabIndex = undefined
      this.scrollTop = 0
      this.scrollHeight = 0
      this.dataset = {}
      this.paused = true
      this.currentTime = 0
      this.muted = false
      this.volume = 1
      this.classList = {
        _set: () => new Set(String(this._attrs.get('class') || '').split(/\s+/).filter(Boolean)),
        contains: c => this.classList._set().has(c),
        add: (...cs) => {
          const s = this.classList._set()
          for (const c of cs) s.add(c)
          this._attrs.set('class', Array.from(s).join(' '))
        },
        remove: (...cs) => {
          const s = this.classList._set()
          for (const c of cs) s.delete(c)
          this._attrs.set('class', Array.from(s).join(' '))
        },
      }
    }
    get nodeName() { return this.tagName }
    get id() { return this._attrs.get('id') || '' }
    set id(v) { this._attrs.set('id', String(v)) }
    get className() { return this._attrs.get('class') || '' }
    set className(v) { this._attrs.set('class', String(v)) }
    get tabIndex() {
      if (this._tabIndex !== undefined) return this._tabIndex
      const attr = this._attrs.get('tabindex')
      if (attr !== undefined) return Number(attr)
      if (['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'A'].includes(this.tagName)) return 0
      return -1
    }
    set tabIndex(v) {
      this._tabIndex = Number(v)
      this._attrs.set('tabindex', String(v))
    }
    get options() { return this.querySelectorAll('option') }
    get selectedOptions() { return this.options.filter(opt => opt.selected) }
    get defaultValue() { return this._defaultValue }
    set defaultValue(v) {
      this._defaultValue = v == null ? '' : String(v)
      if (!this._valueDirty) this._value = this._defaultValue
    }
    get value() {
      if (this.tagName === 'SELECT') {
        const selected = this.options.find(opt => opt.selected)
        return selected ? selected.value : this._value
      }
      return this._value
    }
    set value(v) {
      this._valueDirty = true
      this._value = v == null ? '' : String(v)
      if (this.tagName === 'SELECT') {
        for (const opt of this.options) opt.selected = opt.value === this._value
      }
    }
    get checked() { return this._checked }
    set checked(v) { this._checked = Boolean(v) }
    get type() { return this._attrs.get('type') || (this.tagName === 'TEXTAREA' ? 'textarea' : this.tagName === 'SELECT' ? 'select-one' : 'text') }
    set type(v) { this._attrs.set('type', String(v)) }
    get href() { return this._attrs.get('href') || '' }
    set href(v) { this._attrs.set('href', String(v)) }
    get download() { return this._attrs.get('download') || '' }
    set download(v) { this._attrs.set('download', String(v)) }
    setAttribute(k, v) {
      const key = String(k).toLowerCase()
      this._attrs.set(key, String(v))
      if (key === 'disabled') this.disabled = true
      if (key === 'value') this._value = String(v)
    }
    getAttribute(k) {
      const key = String(k).toLowerCase()
      if (key === 'disabled') return this.disabled ? '' : null
      return this._attrs.has(key) ? this._attrs.get(key) : null
    }
    removeAttribute(k) {
      const key = String(k).toLowerCase()
      this._attrs.delete(key)
      if (key === 'disabled') this.disabled = false
    }
    hasAttribute(k) {
      return this.getAttribute(k) !== null
    }
    closest(selector) {
      let cur = this
      while (cur && cur.nodeType === 1) {
        if (matchesSelector(cur, selector)) return cur
        cur = cur.parentNode
      }
      return null
    }
    querySelectorAll(selector) {
      const out = []
      const walk = node => {
        for (const child of node.childNodes) {
          if (child.nodeType === 1) {
            if (matchesSelector(child, selector)) out.push(child)
            walk(child)
          }
        }
      }
      walk(this)
      return out
    }
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null
    }
    getBoundingClientRect() {
      return { top: 100, bottom: 130, left: 100, right: 240, width: 140, height: 30 }
    }
    focus() {
      const prev = doc.activeElement
      if (prev === this) return
      doc.activeElement = this
      this.dispatchEvent(new FakeEvent('focusin', { bubbles: true, relatedTarget: prev }))
    }
    blur() {
      if (doc.activeElement === this) {
        doc.activeElement = doc.body
        this.dispatchEvent(new FakeEvent('focusout', { bubbles: true }))
        this.dispatchEvent(new FakeEvent('blur', { bubbles: false }))
      }
    }
    click() {
      this.dispatchEvent(new FakeEvent('click', { bubbles: true, cancelable: true, button: 0 }))
    }
    select() {}
    pause() { this.paused = true }
    play() { this.paused = false; return Promise.resolve() }
  }

  class FakeText extends FakeNode {
    constructor(text) {
      super(3)
      this.nodeValue = String(text)
    }
  }

  class FakeComment extends FakeNode {
    constructor(text) {
      super(8)
      this.nodeValue = String(text)
    }
  }

  doc.createElement = tag => new FakeElement(tag)
  doc.createElementNS = (_ns, tag) => new FakeElement(tag)
  doc.createTextNode = text => new FakeText(text)
  doc.createComment = text => new FakeComment(text)
  doc.addEventListener = (type, fn, options) => {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
    const list = docListeners.get(type) || []
    list.push({ fn, capture })
    docListeners.set(type, list)
  }
  doc.removeEventListener = (type, fn, options) => {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
    const list = docListeners.get(type) || []
    docListeners.set(type, list.filter(entry => entry.fn !== fn || entry.capture !== capture))
  }
  doc.documentElement = new FakeElement('html')
  doc.body = new FakeElement('body')
  doc.documentElement.appendChild(doc.body)
  doc.activeElement = doc.body
  doc.querySelector = sel => doc.documentElement.querySelector(sel)
  doc.querySelectorAll = sel => doc.documentElement.querySelectorAll(sel)
  doc.getElementById = id => doc.querySelector(`#${id}`)

  const win = {
    document: doc,
    localStorage: createStorage(),
    navigator: { languages: ['en-US'], language: 'en-US', userAgent: 'Mozilla/5.0 Chrome/120.0.0.0' },
    location: { search: '', pathname: '/', hash: '' },
    innerWidth: 1400,
    innerHeight: 900,
    setTimeout: (fn, ms, ...args) => {
      const id = globalThis.setTimeout(() => {
        activeTimeouts.delete(id)
        fn(...args)
      }, ms)
      activeTimeouts.add(id)
      return id
    },
    clearTimeout: id => {
      activeTimeouts.delete(id)
      globalThis.clearTimeout(id)
    },
    setInterval: (fn, ms, ...args) => {
      const id = globalThis.setInterval(fn, ms, ...args)
      activeIntervals.add(id)
      return id
    },
    clearInterval: id => {
      activeIntervals.delete(id)
      globalThis.clearInterval(id)
    },
    requestAnimationFrame: fn => {
      const id = globalThis.setTimeout(() => {
        activeTimeouts.delete(id)
        fn(performance.now())
      }, 16)
      activeTimeouts.add(id)
      return id
    },
    cancelAnimationFrame: id => {
      activeTimeouts.delete(id)
      globalThis.clearTimeout(id)
    },
    dispatchEvent: ev => {
      const entries = (winListeners.get(ev.type) || []).slice()
      for (const entry of entries) entry.fn.call(win, ev)
      return !ev.defaultPrevented
    },
    addEventListener: (type, fn, options) => {
      const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
      const list = winListeners.get(type) || []
      list.push({ fn, capture })
      winListeners.set(type, list)
    },
    removeEventListener: (type, fn, options) => {
      const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
      const list = winListeners.get(type) || []
      winListeners.set(type, list.filter(entry => entry.fn !== fn || entry.capture !== capture))
    },
    CustomEvent: class extends FakeEvent {},
    Event: FakeEvent,
    KeyboardEvent: FakeEvent,
    MouseEvent: FakeEvent,
    PointerEvent: FakeEvent,
    FocusEvent: FakeEvent,
  }

  doc.defaultView = win
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  globalThis.document = doc
  globalThis.window = win
  win.Node = FakeNode
  win.HTMLElement = FakeElement
  win.Element = FakeElement
  win.HTMLInputElement = FakeElement
  win.HTMLTextAreaElement = FakeElement
  win.HTMLSelectElement = FakeElement
  win.HTMLButtonElement = FakeElement
  win.HTMLOptionElement = FakeElement
  win.HTMLAnchorElement = FakeElement
  win.HTMLIFrameElement = class extends FakeElement {}
  win.Document = function () {}
  globalThis.HTMLInputElement = FakeElement
  globalThis.HTMLTextAreaElement = FakeElement
  globalThis.HTMLSelectElement = FakeElement
  globalThis.HTMLButtonElement = FakeElement
  globalThis.HTMLIFrameElement = win.HTMLIFrameElement
  Object.defineProperty(globalThis, 'navigator', { value: win.navigator, configurable: true })
  globalThis.HTMLElement = FakeElement
  globalThis.Element = FakeElement
  globalThis.Node = FakeNode
  globalThis.Event = FakeEvent
  globalThis.KeyboardEvent = FakeEvent
  globalThis.MouseEvent = FakeEvent
  globalThis.PointerEvent = FakeEvent
  globalThis.FocusEvent = FakeEvent
  globalThis.CustomEvent = win.CustomEvent
  globalThis.requestAnimationFrame = win.requestAnimationFrame
  globalThis.cancelAnimationFrame = win.cancelAnimationFrame

  if (!globalThis.EventSource) {
    globalThis.EventSource = class {
      addEventListener() {}
      close() {}
    }
  }
  if (!globalThis.ResizeObserver) {
    globalThis.ResizeObserver = class {
      observe() {}
      disconnect() {}
    }
  }
  return {
    doc,
    win,
    FakeEvent,
    FakeElement,
    docListeners,
    winListeners,
    clearAllTimers() {
      for (const id of activeIntervals) globalThis.clearInterval(id)
      activeIntervals.clear()
      for (const id of activeTimeouts) globalThis.clearTimeout(id)
      activeTimeouts.clear()
    },
  }
}

const dom = installFakeDom()
const React = require(join(outDir, 'node_modules/react'))
const { act } = React
const ReactDOMClient = require(join(outDir, 'node_modules/react-dom/client'))

const mountedRoots = new Set()

async function mountComponent(element) {
  const host = dom.doc.createElement('div')
  dom.doc.body.appendChild(host)
  const root = ReactDOMClient.createRoot(host)
  await act(async () => { root.render(element) })
  const handle = {
    host,
    async rerender(nextElement) {
      await act(async () => { root.render(nextElement) })
    },
    async unmount() {
      mountedRoots.delete(handle)
      await act(async () => { root.unmount() })
      if (host.parentNode) host.parentNode.removeChild(host)
    },
  }
  mountedRoots.add(handle)
  return handle
}

async function flushMicrotasks(rounds = 6) {
  for (let i = 0; i < rounds; i++) {
    await act(async () => {
      await Promise.resolve()
    })
  }
}

async function waitMs(ms) {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, ms))
  })
}

const nativeValueSetter = Object.getOwnPropertyDescriptor(dom.FakeElement.prototype, 'value').set
const nativeCheckedSetter = Object.getOwnPropertyDescriptor(dom.FakeElement.prototype, 'checked').set

function setInputValue(input, value) {
  act(() => {
    if (input.type === 'checkbox') {
      nativeCheckedSetter.call(input, Boolean(value))
      input.dispatchEvent(new dom.FakeEvent('click', { bubbles: true, cancelable: true }))
      input.dispatchEvent(new dom.FakeEvent('change', { bubbles: true }))
    } else {
      nativeValueSetter.call(input, value)
      input.dispatchEvent(new dom.FakeEvent('input', { bubbles: true }))
      input.dispatchEvent(new dom.FakeEvent('change', { bubbles: true }))
    }
  })
}

const shortcuts = require(join(outDir, 'shortcuts.js'))
const welcomeTemplates = require(join(outDir, 'welcomeTemplates.js'))
const i18n = require(join(outDir, 'i18n/index.js'))
const { api } = require(join(outDir, 'api.js'))
const { DawSelect } = require(join(outDir, 'components/daw/DawSelect.js'))
const { DawModal } = require(join(outDir, 'components/daw/DawModal.js'))
const ShortcutHelp = require(join(outDir, 'components/ShortcutHelp.js')).default
const LatencyCalibrationWizard = require(join(outDir, 'components/LatencyCalibrationWizard.js')).default
const VideoMonitor = require(join(outDir, 'components/VideoMonitor.js')).default
const VideoPictureControls = require(join(outDir, 'components/VideoPictureControls.js')).default
const MusicEnhancerPanel = require(join(outDir, 'components/MusicEnhancerPanel.js')).default
const TrackList = require(join(outDir, 'components/TrackList.js')).default
const SoundPool = require(join(outDir, 'components/SoundPool.js')).default
const SpeechStoryboard = require(join(outDir, 'components/SpeechStoryboard.js')).default
const FlashScorePanel = require(join(outDir, 'components/FlashScorePanel.js')).default
const RenderPanel = require(join(outDir, 'components/RenderPanel.js')).default
const SystemDiagnosticsPanel = require(join(outDir, 'components/SystemDiagnosticsPanel.js')).default

test.after(() => {
  rmSync(outDir, { recursive: true, force: true })
})

test.afterEach(async () => {
  for (const handle of Array.from(mountedRoots)) {
    try { await handle.unmount() } catch {}
  }
  dom.clearAllTimers()
  shortcuts.resetAllShortcutOverrides()
  dom.win.localStorage.clear()
  dom.doc.body.childNodes = []
  dom.doc.activeElement = dom.doc.body
})

// ---------------------------------------------------------------------------
// 1. SpeechStoryboard: CHILD-SPEECH-01, CHILD-PANELS-01, CHILD-SPEECH-08,
//    CHILD-SPEECH-09, CHILD-PANELS-03, CHILD-PANELS-13
// ---------------------------------------------------------------------------

test('SpeechStoryboard flushes pending edits to captured projectId on project switch/unmount and ignores stale responses', async () => {
  const origGet = api.speechStoryboardGet
  const origPut = api.speechStoryboardPut
  const puts = []
  let resolveGetA
  let resolveGetB
  api.speechStoryboardGet = projectId => {
    if (projectId === 'projA') return new Promise(r => { resolveGetA = r })
    return new Promise(r => { resolveGetB = r })
  }
  api.speechStoryboardPut = async (projectId, rows) => {
    puts.push({ projectId, rows })
    return { rows }
  }

  try {
    const mounted = await mountComponent(
      React.createElement(SpeechStoryboard, {
        projectId: 'projA',
        voices: [{ id: 'v1', label: 'Voice 1' }],
        defaultVoice: 'v1',
      }),
    )

    resolveGetA({ rows: [{ voice: 'v1', text: 'Original A', speed: 1, pitch: 0, pause_after_ms: 160 }] })
    await flushMicrotasks()

    const textarea = mounted.host.querySelector('.speech-row-text')
    assert.equal(textarea.value, 'Original A')
    setInputValue(textarea, 'Edited A')

    // Switch project BEFORE 600ms debounce timer fires
    await mounted.rerender(
      React.createElement(SpeechStoryboard, {
        projectId: 'projB',
        voices: [{ id: 'v1', label: 'Voice 1' }],
        defaultVoice: 'v1',
      }),
    )
    await flushMicrotasks()

    // Pending edit for projA must have flushed to projA, never projB
    assert.equal(puts.length, 1)
    assert.equal(puts[0].projectId, 'projA')
    assert.equal(puts[0].rows[0].text, 'Edited A')

    // Stale GET for projA cannot overwrite projB even if triggered; resolve projB
    await act(async () => {
      resolveGetB({ rows: [{ voice: 'v1', text: 'Loaded B', speed: 1, pitch: 0, pause_after_ms: 160 }] })
    })
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('.speech-row-text').value, 'Loaded B')

    // Edit projB and unmount before debounce -> must flush to projB on unmount
    setInputValue(mounted.host.querySelector('.speech-row-text'), 'Edited B before unmount')
    await mounted.unmount()
    await flushMicrotasks()
    assert.equal(puts.length, 2)
    assert.equal(puts[1].projectId, 'projB')
    assert.equal(puts[1].rows[0].text, 'Edited B before unmount')

    // Also verify slow stale GET from projA resolving after switching to projB does not clobber projB
    let resolveLateA
    let resolveFastB
    api.speechStoryboardGet = projectId => (
      projectId === 'lateA'
        ? new Promise(r => { resolveLateA = r })
        : new Promise(r => { resolveFastB = r })
    )
    const m2 = await mountComponent(
      React.createElement(SpeechStoryboard, { projectId: 'lateA', voices: [{ id: 'v1', label: 'V1' }], defaultVoice: 'v1' }),
    )
    await m2.rerender(
      React.createElement(SpeechStoryboard, { projectId: 'fastB', voices: [{ id: 'v1', label: 'V1' }], defaultVoice: 'v1' }),
    )
    await act(async () => { resolveFastB({ rows: [{ voice: 'v1', text: 'Fresh B', speed: 1, pitch: 0, pause_after_ms: 160 }] }) })
    await act(async () => { resolveLateA({ rows: [{ voice: 'v1', text: 'Stale A', speed: 1, pitch: 0, pause_after_ms: 160 }] }) })
    await flushMicrotasks()
    assert.equal(m2.host.querySelector('.speech-row-text').value, 'Fresh B')
    await m2.unmount()
  } finally {
    api.speechStoryboardGet = origGet
    api.speechStoryboardPut = origPut
  }
})

test('SpeechStoryboard guards blank Add line rows, >4 speakers, surfaces PUT failures, protects typing from SSE refresh, and cancels audition', async () => {
  const origGet = api.speechStoryboardGet
  const origPut = api.speechStoryboardPut
  const origPreview = api.speechPreviewLineUrl
  const origCreateObj = URL.createObjectURL
  const origRevokeObj = URL.revokeObjectURL
  const origAudio = globalThis.Audio

  const puts = []
  const revokedUrls = []
  let failPut = false
  let resolvePut = null
  let resolvePreview = null
  const playCalls = []

  globalThis.Audio = class {
    constructor(url) {
      this.url = url
      this.paused = false
    }
    pause() { this.paused = true }
    play() {
      playCalls.push(this.url)
      return Promise.resolve()
    }
  }
  URL.createObjectURL = () => 'blob:mock'
  URL.revokeObjectURL = url => { revokedUrls.push(url) }

  api.speechStoryboardGet = async () => ({
    rows: [
      { voice: 'v1', text: 'Line 1', speed: 1, pitch: 0, pause_after_ms: 160 },
      { voice: 'v2', text: 'Line 2', speed: 1, pitch: 0, pause_after_ms: 160 },
      { voice: 'v3', text: 'Line 3', speed: 1, pitch: 0, pause_after_ms: 160 },
      { voice: 'v4', text: 'Line 4', speed: 1, pitch: 0, pause_after_ms: 160 },
    ],
  })
  api.speechStoryboardPut = (projectId, rows) => {
    puts.push({ projectId, rows })
    if (failPut) return Promise.reject(new Error('422: {"detail":"backend rejected"}'))
    if (resolvePut) return new Promise(r => { resolvePut = () => r({ rows }) })
    return Promise.resolve({ rows })
  }
  api.speechPreviewLineUrl = () => new Promise(r => { resolvePreview = r })

  try {
    const mounted = await mountComponent(
      React.createElement(SpeechStoryboard, {
        projectId: 'p1',
        voices: [
          { id: 'v1', label: 'V1' },
          { id: 'v2', label: 'V2' },
          { id: 'v3', label: 'V3' },
          { id: 'v4', label: 'V4' },
          { id: 'v5', label: 'V5' },
        ],
        defaultVoice: 'v1',
        refreshToken: 0,
      }),
    )
    await flushMicrotasks()

    // 1. Add line creates blank local draft WITHOUT sending invalid PUT
    act(() => { mounted.host.querySelector('.speech-row-add').click() })
    await waitMs(650)
    await flushMicrotasks()
    assert.equal(puts.length, 0, 'blank Add line row must not send PUT')
    const statusText = mounted.host.querySelector('[data-testid="speech-storyboard-status"]').textContent
    assert.ok(!statusText.includes('saved per project'), 'draft row must not claim saved')

    // 2. Fill blank line, select 5th speaker -> blocked with >4 speaker warning, no PUT sent
    const textareas = mounted.host.querySelectorAll('.speech-row-text')
    setInputValue(textareas[4], 'Line 5')
    const selects = mounted.host.querySelectorAll('.speech-row-voice')
    setInputValue(selects[4], 'v5')
    await waitMs(650)
    await flushMicrotasks()
    assert.equal(puts.length, 0, '>4 speakers must not send PUT')
    assert.match(mounted.host.querySelector('[role="alert"]').textContent, /4 speakers/i)

    // Switch back to valid speaker v1 and surface real PUT error
    failPut = true
    setInputValue(selects[4], 'v1')
    await waitMs(650)
    await flushMicrotasks()
    assert.equal(puts.length, 1)
    assert.match(mounted.host.querySelector('[data-testid="speech-storyboard-status"]').textContent, /backend rejected/)

    // 3. Own-save SSE echo (refreshToken increment) while typing must not overwrite user input
    failPut = false
    let pendingResolve
    api.speechStoryboardPut = (projectId, rows) => new Promise(r => { pendingResolve = () => r({ rows }) })
    setInputValue(mounted.host.querySelectorAll('.speech-row-text')[0], 'Typing mid-save')
    await waitMs(650)
    setInputValue(mounted.host.querySelectorAll('.speech-row-text')[0], 'Even newer typing')
    await mounted.rerender(
      React.createElement(SpeechStoryboard, {
        projectId: 'p1',
        voices: [{ id: 'v1', label: 'V1' }, { id: 'v2', label: 'V2' }, { id: 'v3', label: 'V3' }, { id: 'v4', label: 'V4' }, { id: 'v5', label: 'V5' }],
        defaultVoice: 'v1',
        refreshToken: 1,
      }),
    )
    await flushMicrotasks()
    assert.equal(mounted.host.querySelectorAll('.speech-row-text')[0].value, 'Even newer typing')
    await act(async () => { pendingResolve?.() })
    await flushMicrotasks()

    // 4. Audition cancel revokes stale object URL and never starts Audio.play
    const auditionBtn = mounted.host.querySelectorAll('.speech-row-audition')[0]
    act(() => { auditionBtn.click() })
    await flushMicrotasks()
    // Stop before speechPreviewLineUrl resolves
    act(() => { auditionBtn.click() })
    await flushMicrotasks()
    await act(async () => { resolvePreview('blob:stale-preview-url') })
    await flushMicrotasks()
    assert.deepEqual(revokedUrls, ['blob:stale-preview-url'])
    assert.equal(playCalls.length, 0)

    // 5. Numeric inputs accept intermediate '-' and '.' decimals smoothly
    const row0Inputs = mounted.host.querySelectorAll('[data-testid="speech-row-0"] .speech-row-controls input')
    const speedInput = row0Inputs[0]
    const pitchInput = row0Inputs[1]
    act(() => { pitchInput.focus() })
    setInputValue(pitchInput, '-')
    assert.equal(pitchInput.value, '-')
    setInputValue(pitchInput, '-5')
    assert.equal(pitchInput.value, '-5')
    act(() => { speedInput.focus() })
    setInputValue(speedInput, '0.')
    assert.equal(speedInput.value, '0.')
    setInputValue(speedInput, '0.75')
    assert.equal(speedInput.value, '0.75')
    await mounted.unmount()
  } finally {
    api.speechStoryboardGet = origGet
    api.speechStoryboardPut = origPut
    api.speechPreviewLineUrl = origPreview
    URL.createObjectURL = origCreateObj
    URL.revokeObjectURL = origRevokeObj
    globalThis.Audio = origAudio
  }
})

// ---------------------------------------------------------------------------
// 2. FlashScorePanel: CHILD-PANELS-04, CHILD-PANELS-08, CHILD-PANELS-09
// ---------------------------------------------------------------------------

test('FlashScorePanel protects dirty ABC/lyrics drafts from mode/option/stale refreshes, exports edited ABC, and rejects non-finite duration', async () => {
  const origFlashStatus = api.flashStatus
  const origExportAbc = api.exportProjectAbc
  const origCreateSession = api.createFlashSession
  const origCreateObjectURL = URL.createObjectURL
  const origRevokeObjectURL = URL.revokeObjectURL

  let abcCalls = []
  let createdPayloads = []
  let downloadedBlobs = []
  const origCreateEl = dom.doc.createElement
  let lastClickHref = ''
  let lastDownloadName = ''

  api.flashStatus = async () => ({ available: true, readiness: 'ready', base_url: 'http://127.0.0.1:23765' })
  api.exportProjectAbc = (projectId, body) => {
    let resolveFn
    const promise = new Promise(r => { resolveFn = r })
    abcCalls.push({ projectId, body, resolve: resolveFn })
    return promise
  }
  api.createFlashSession = async (_projectId, payload) => {
    createdPayloads.push(payload)
    return { session: { id: 'fs_1', status: 'running' }, abc: payload.score || '', lyrics: payload.lyrics || '' }
  }
  URL.createObjectURL = blob => {
    downloadedBlobs.push(blob)
    return 'blob:abc-download'
  }
  URL.revokeObjectURL = () => {}
  dom.doc.createElement = tag => {
    const el = origCreateEl(tag)
    if (tag.toLowerCase() === 'a') {
      el.click = () => {
        lastClickHref = el.href || el._attrs.get('href') || ''
        lastDownloadName = el.download || el._attrs.get('download') || ''
      }
    }
    return el
  }

  const project = {
    id: 'p_flash',
    title: 'Flash Test Song',
    bpm: 120,
    ppq: 480,
    time_signature: { numerator: 4, denominator: 4 },
    tracks: [{ id: 'vt1', name: 'Lead', type: 'vocal', notes: [], clips: [], breaths: [], effects: [], unison_voices: [], automation: {} }],
    metadata: {},
  }

  try {
    const mounted = await mountComponent(
      React.createElement(FlashScorePanel, {
        open: true,
        project,
        playheadTicks: 0,
        onClose: () => {},
        onJobCreated: () => {},
      }),
    )
    await flushMicrotasks()

    assert.equal(abcCalls.length, 1)
    abcCalls[0].resolve({ abc: 'X:1\nK:C\nC D E F|', lyrics: 'initial lyrics', bar_count: 1, note_count: 4, chord_count: 0, bpm: 120, keyscale: 'C major', duration_seconds: 8 })
    await flushMicrotasks()

    const abcEl = mounted.host.querySelector('#flash-abc-score')
    const lyricsEl = mounted.host.querySelector('#flash-lyrics')
    assert.equal(abcEl.value, 'X:1\nK:C\nC D E F|')
    assert.equal(lyricsEl.value, 'initial lyrics')

    // User manually edits ABC & lyrics
    setInputValue(abcEl, 'X:1\nK:G\nG A B c| % edited')
    setInputValue(lyricsEl, 'my custom lyrics')

    // Toggle "Include Chord Track" -> triggers a new exportProjectAbc call
    const chordCheckbox = mounted.host.querySelectorAll('input[type="checkbox"]')[0]
    setInputValue(chordCheckbox, false)
    await flushMicrotasks()
    assert.equal(abcCalls.length, 2)
    abcCalls[1].resolve({ abc: 'X:1\nK:C\nC2 E2| % auto refresh', lyrics: 'server lyrics', bar_count: 1, note_count: 2, chord_count: 0, bpm: 120, keyscale: 'C major', duration_seconds: 8 })
    await flushMicrotasks()

    // Manual drafts MUST remain intact!
    assert.equal(mounted.host.querySelector('#flash-abc-score').value, 'X:1\nK:G\nG A B c| % edited')
    assert.equal(mounted.host.querySelector('#flash-lyrics').value, 'my custom lyrics')

    // Switch mode to 'prompt' and back to 'score' -> manual drafts MUST remain intact!
    const modeBtns = mounted.host.querySelectorAll('.enhancer-ab-side')
    act(() => { modeBtns[1].click() })
    await flushMicrotasks()
    act(() => { modeBtns[0].click() })
    await flushMicrotasks()
    assert.equal(abcCalls.length, 3)
    abcCalls[2].resolve({ abc: 'X:1\nK:C\nD4|', lyrics: 'other lyrics', bar_count: 1, note_count: 1, chord_count: 0, bpm: 120, keyscale: 'C major', duration_seconds: 8 })
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('#flash-abc-score').value, 'X:1\nK:G\nG A B c| % edited')
    assert.equal(mounted.host.querySelector('#flash-lyrics').value, 'my custom lyrics')

    // Out-of-order stale response must be ignored when a newer sync request was issued
    const midiCheckbox = mounted.host.querySelectorAll('input[type="checkbox"]')[1]
    setInputValue(midiCheckbox, true)
    await flushMicrotasks()
    assert.equal(abcCalls.length, 4)
    // Start a 5th request by toggling chordCheckbox back while 4th is still pending; resolve 5th BEFORE 4th!
    const chordCheckboxFresh = mounted.host.querySelectorAll('input[type="checkbox"]')[0]
    setInputValue(chordCheckboxFresh, true)
    await flushMicrotasks()
    assert.equal(abcCalls.length, 5)
    await act(async () => { abcCalls[4].resolve({ abc: 'X:1\nK:D\nD E F# G| % latest', lyrics: 'custom', bar_count: 2, note_count: 4, chord_count: 0, bpm: 120, keyscale: 'D major', duration_seconds: 10 }) })
    await act(async () => { abcCalls[3].resolve({ abc: 'X:1\nK:F\nF4| % stale', lyrics: 'stale', bar_count: 99, note_count: 1, chord_count: 0, bpm: 120, keyscale: 'F major', duration_seconds: 99 }) })
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('#flash-abc-score').value, 'X:1\nK:G\nG A B c| % edited')
    assert.match(mounted.host.querySelector('.flash-abc-meta').textContent, /2 bars/)

    // Explicit "Sync ABC" button (now enabled after loading settles) intentionally refreshes manual draft
    const syncBtn = mounted.host.querySelectorAll('.add-layer-small-button').find(b => b.textContent.includes('Sync ABC'))
    act(() => { syncBtn.click() })
    await flushMicrotasks()
    assert.equal(abcCalls.length, 6)
    await act(async () => { abcCalls[5].resolve({ abc: 'X:1\nK:D\nD E F# G| % synced', lyrics: 'synced lyrics', bar_count: 2, note_count: 4, chord_count: 0, bpm: 120, keyscale: 'D major', duration_seconds: 10 }) })
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('#flash-abc-score').value, 'X:1\nK:D\nD E F# G| % synced')

    // Download .abc exports the edited/synced draft with current options!
    setInputValue(mounted.host.querySelector('#flash-abc-score'), 'X:1\nK:G\nG A B c| % edited')
    const downloadBtn = mounted.host.querySelectorAll('.flash-install-link').find(btn => btn.textContent.includes('Download .abc'))
    act(() => { downloadBtn.click() })
    await flushMicrotasks()
    assert.equal(downloadedBlobs.length, 1)
    assert.equal(lastDownloadName, 'Flash Test Song.abc')
    assert.equal(await downloadedBlobs[0].text(), 'X:1\nK:G\nG A B c| % edited')

    // Non-finite duration ("1e999") is rejected before calling createFlashSession
    const durInput = mounted.host.querySelectorAll('.flash-inline-input input')[0]
    setInputValue(durInput, '1e999')
    const genBtn = mounted.host.querySelector('.flash-primary-actions .add-layer-commit-button')
    act(() => { genBtn.click() })
    await flushMicrotasks()
    assert.equal(createdPayloads.length, 0)
    assert.match(mounted.host.querySelector('.add-layer-error').textContent, /0\.08 and 600/)

    await mounted.unmount()
  } finally {
    api.flashStatus = origFlashStatus
    api.exportProjectAbc = origExportAbc
    api.createFlashSession = origCreateSession
    URL.createObjectURL = origCreateObjectURL
    URL.revokeObjectURL = origRevokeObjectURL
    dom.doc.createElement = origCreateEl
  }
})

// ---------------------------------------------------------------------------
// 3. Shortcuts, ShortcutHelp & welcomeTemplates:
//    CHILD-fe-shortcuts-01, 03, 04, CHILD-PANELS-06
// ---------------------------------------------------------------------------

test('shortcuts.ts matches macOS Option+letter via event.code and prevents conflicting resets', () => {
  const macAltP = { key: 'π', code: 'KeyP', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }
  assert.equal(shortcuts.chordFromEvent(macAltP), 'Alt+P')
  assert.equal(shortcuts.matchesShortcut(macAltP, 'piano.open-phonemes'), true)

  const macAltShiftP = { key: '∏', code: 'KeyP', altKey: true, ctrlKey: false, metaKey: false, shiftKey: true }
  assert.equal(shortcuts.chordFromEvent(macAltShiftP), 'Alt+Shift+P')

  const macDeadAltE = { key: 'Dead', code: 'KeyE', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }
  assert.equal(shortcuts.chordFromEvent(macDeadAltE), 'Alt+E')

  shortcuts.setShortcutOverride('transport.play-pause', 'Ctrl+Alt+P')
  shortcuts.setShortcutOverride('mixer.toggle', 'Space')
  assert.equal(shortcuts.findResetShortcutConflict('transport.play-pause')?.id, 'mixer.toggle')
  assert.throws(() => shortcuts.resetShortcutOverride('transport.play-pause'), /conflict/)
  assert.deepEqual(shortcuts.shortcutBindings('transport.play-pause'), ['Mod+Alt+P'])
})

test('ShortcutHelp Escape cancels recording without closing modal and Tab is never trapped', async () => {
  let closed = 0
  const mounted = await mountComponent(
    React.createElement(ShortcutHelp, {
      open: true,
      onClose: () => { closed += 1 },
    }),
  )
  await flushMicrotasks()

  const customizeBtn = mounted.host.querySelector('.shortcut-customize')
  act(() => { customizeBtn.click() })
  await flushMicrotasks()

  const capture = mounted.host.querySelector('.shortcut-capture')
  assert.ok(capture, 'capture box should be open')

  // Tab must NOT call preventDefault and must NOT record Tab as a chord
  const tabEvent = new dom.FakeEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
  act(() => { capture.dispatchEvent(tabEvent) })
  assert.equal(tabEvent.defaultPrevented, false)
  assert.ok(capture.textContent.includes('Press keys'))

  // Escape cancels recording and keeps modal open
  const escEvent = new dom.FakeEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
  act(() => { capture.dispatchEvent(escEvent) })
  await flushMicrotasks()
  assert.equal(mounted.host.querySelector('.shortcut-capture'), null)
  assert.equal(closed, 0)

  // Conflicting single-shortcut reset surfaces conflict alert cleanly
  await act(async () => {
    shortcuts.setShortcutOverride('transport.play-pause', 'Ctrl+Alt+P')
    shortcuts.setShortcutOverride('mixer.toggle', 'Space')
  })
  await mounted.rerender(React.createElement(ShortcutHelp, { open: true, onClose: () => { closed += 1 } }))
  await flushMicrotasks()
  const playRowReset = mounted.host.querySelector('[data-action-id="transport.play-pause"] .shortcut-reset')
  act(() => { playRowReset.click() })
  await flushMicrotasks()
  assert.ok(mounted.host.querySelector('[data-action-id="transport.play-pause"] .shortcut-conflict[role="alert"]'))

  await mounted.unmount()
})

test('isBlankDefaultProject considers buses and non-default tempo/meter', () => {
  const base = () => ({
    title: 'Untitled BDF Studio Project',
    bpm: 120,
    tempo_map: [{ ticks: 0, bpm: 120, curve: 'step', curve_mid_bpm: null }],
    time_signature: { numerator: 4, denominator: 4 },
    signature_map: [],
    buses: [],
    chord_track: { clips: [] },
    video_track: { clip: null },
    master_effects: [],
    tracks: [{
      type: 'vocal',
      notes: [],
      clips: [],
      midi_clips: [],
      vocal_clips: [],
      breaths: [],
      effects: [],
      unison_voices: [],
      render_path: null,
      reference_voice_path: null,
      automation: { pitch_cents: [] },
    }],
  })
  assert.equal(welcomeTemplates.isBlankDefaultProject(base()), true)
  assert.equal(welcomeTemplates.isBlankDefaultProject({ ...base(), buses: [{ id: 'bus_1', name: 'Bus' }] }), false)
  assert.equal(welcomeTemplates.isBlankDefaultProject({ ...base(), bpm: 96 }), false)
  assert.equal(welcomeTemplates.isBlankDefaultProject({ ...base(), time_signature: { numerator: 3, denominator: 4 } }), false)
  assert.equal(welcomeTemplates.isBlankDefaultProject({ ...base(), signature_map: [{ bar: 2, numerator: 3, denominator: 4 }] }), false)
  assert.equal(welcomeTemplates.isBlankDefaultProject({ ...base(), tempo_map: [{ ticks: 0, bpm: 120 }, { ticks: 1920, bpm: 140 }] }), false)
})

// ---------------------------------------------------------------------------
// 4. DawSelect & DawModal: CHILD-fe-shortcuts-02, CHILD-PANELS-11, CHILD-PANELS-12
// ---------------------------------------------------------------------------

test('DawSelect commits highlighted item on Enter/Space, survives parent rerender, and dismisses on modal click', async () => {
  const changes = []
  let modalClosed = 0
  function Wrapper(props) {
    return React.createElement(
      DawModal,
      { open: true, title: 'Select Modal', onClose: () => { modalClosed += 1 } },
      React.createElement(DawSelect, {
        ariaLabel: 'Choice',
        value: props.val,
        options: [
          { value: 'a', label: 'Alpha' },
          { value: 'b', label: 'Beta' },
          { value: 'c', label: 'Gamma' },
        ],
        onChange: v => changes.push(v),
      }),
    )
  }

  const mounted = await mountComponent(React.createElement(Wrapper, { val: 'a', tick: 0 }))
  await flushMicrotasks()

  const selectEl = mounted.host.querySelector('select')
  act(() => { selectEl.dispatchEvent(new dom.FakeEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })) })
  await flushMicrotasks()
  assert.ok(dom.doc.body.querySelector('.bdf-select-menu'), 'menu opened')

  act(() => { selectEl.dispatchEvent(new dom.FakeEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })) })
  await flushMicrotasks()

  // Parent rerenders with fresh options array identity -> highlight must stay at index 1 ('Beta')
  await mounted.rerender(React.createElement(Wrapper, { val: 'a', tick: 1 }))
  await flushMicrotasks()
  const highlighted = dom.doc.body.querySelectorAll('.bdf-select-option')[1]
  assert.ok(highlighted.classList.contains('highlighted'))

  // Enter commits highlighted 'b'
  act(() => { selectEl.dispatchEvent(new dom.FakeEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })) })
  await flushMicrotasks()
  assert.deepEqual(changes, ['b'])
  assert.equal(dom.doc.body.querySelector('.bdf-select-menu'), null)

  // Open again via Space and dismiss by clicking inside .bdf-modal (not closing modal!)
  act(() => { selectEl.dispatchEvent(new dom.FakeEvent('keydown', { key: ' ', bubbles: true, cancelable: true })) })
  await flushMicrotasks()
  assert.ok(dom.doc.body.querySelector('.bdf-select-menu'))
  const modalHeader = mounted.host.querySelector('.bdf-modal-header')
  act(() => { modalHeader.dispatchEvent(new dom.FakeEvent('pointerdown', { bubbles: true, cancelable: true })) })
  await flushMicrotasks()
  assert.equal(dom.doc.body.querySelector('.bdf-select-menu'), null, 'DawSelect must dismiss on modal click outside select')
  assert.equal(modalClosed, 0, 'Modal itself stays open')

  await mounted.unmount()
})

test('DawModal moves focus inside dialog, traps Tab, blocks background shortcuts, and restores focus on close', async () => {
  const trigger = dom.doc.createElement('button')
  dom.doc.body.appendChild(trigger)
  trigger.focus()
  assert.equal(dom.doc.activeElement, trigger)

  let backgroundKeys = 0
  const bgListener = () => { backgroundKeys += 1 }
  dom.win.addEventListener('keydown', bgListener)

  try {
    const mounted = await mountComponent(
      React.createElement(
        DawModal,
        { open: true, title: 'Focus Modal', onClose: () => {} },
        React.createElement('button', { type: 'button', id: 'modal-btn-1' }, 'First'),
        React.createElement('button', { type: 'button', id: 'modal-btn-2' }, 'Second'),
      ),
    )
    await flushMicrotasks()
    const modal = mounted.host.querySelector('.bdf-modal')
    assert.ok(modal.contains(dom.doc.activeElement), 'focus must move inside DawModal on open')

    // Background keydown dispatched on document.body must be blocked from reaching window
    act(() => {
      dom.doc.body.dispatchEvent(new dom.FakeEvent('keydown', { key: ' ', bubbles: true, cancelable: true }))
    })
    assert.equal(backgroundKeys, 0)

    // Tab wrap inside modal: last element Tab -> wraps to first (closeBtn), first element Shift+Tab -> wraps to last (#modal-btn-2)
    const closeBtn = modal.querySelector('.bdf-modal-close')
    const lastBtn = modal.querySelector('#modal-btn-2')
    lastBtn.focus()
    const tabFwd = new dom.FakeEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    act(() => { lastBtn.dispatchEvent(tabFwd) })
    assert.equal(tabFwd.defaultPrevented, true)
    assert.equal(dom.doc.activeElement, closeBtn)

    const tabBack = new dom.FakeEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true })
    act(() => { closeBtn.dispatchEvent(tabBack) })
    assert.equal(tabBack.defaultPrevented, true)
    assert.equal(dom.doc.activeElement, lastBtn)

    // Close modal -> restores focus to trigger
    await mounted.rerender(React.createElement(DawModal, { open: false, title: 'Focus Modal', onClose: () => {} }, null))
    await flushMicrotasks()
    assert.equal(dom.doc.activeElement, trigger)
    await mounted.unmount()
  } finally {
    dom.win.removeEventListener('keydown', bgListener)
  }
})

// ---------------------------------------------------------------------------
// 5. LatencyCalibrationWizard, VideoMonitor, VideoPictureControls, MusicEnhancerPanel:
//    CHILD-PANELS-05, 07, 10, 13
// ---------------------------------------------------------------------------

test('LatencyCalibrationWizard cleans up measuring interval and resets phase to prepare on close', async () => {
  const origAudioCtx = globalThis.AudioContext
  globalThis.AudioContext = class {
    constructor() {
      this.sampleRate = 48000
      this.audioWorklet = { addModule: () => new Promise(() => {}) }
    }
    resume() { return Promise.resolve() }
    close() { return Promise.resolve() }
  }
  dom.win.AudioContext = globalThis.AudioContext
  dom.win.navigator.mediaDevices = { getUserMedia: () => new Promise(() => {}) }

  try {
    const mounted = await mountComponent(
      React.createElement(LatencyCalibrationWizard, {
        open: true,
        onClose: () => {},
        onApply: () => {},
      }),
    )
    await flushMicrotasks()
    const startBtn = mounted.host.querySelectorAll('button').find(b => b.textContent.includes('Start measurement'))
    act(() => { startBtn.click() })
    await flushMicrotasks()
    assert.ok(mounted.host.querySelector('.latency-calibration-measuring'))

    // Close wizard while measuring -> must reset back to prepare and clear measuring state
    await mounted.rerender(React.createElement(LatencyCalibrationWizard, { open: false, onClose: () => {}, onApply: () => {} }))
    await flushMicrotasks()
    await mounted.rerender(React.createElement(LatencyCalibrationWizard, { open: true, onClose: () => {}, onApply: () => {} }))
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('.latency-calibration-measuring'), null)
    assert.ok(mounted.host.querySelector('.latency-calibration-prepare'))
    await mounted.unmount()
  } finally {
    globalThis.AudioContext = origAudioCtx
    delete dom.win.AudioContext
  }
})

test('VideoMonitor resets localSessions and activeSessionId on project switch', async () => {
  const origCreateSession = api.createVideoComposerSession
  const origGenMusic = api.generateVideoComposerMusic
  const genCalls = []
  api.createVideoComposerSession = async projectId => ({ id: `sess_${projectId}`, title: `Session ${projectId}`, messages: [] })
  api.generateVideoComposerMusic = async (projectId, sessionId) => {
    genCalls.push({ projectId, sessionId })
    return { session: { id: sessionId, title: 'S', messages: [] } }
  }

  const makeProj = id => ({
    id,
    title: id,
    bpm: 120,
    ppq: 480,
    time_signature: { numerator: 4, denominator: 4 },
    tracks: [],
    video_track: { visible: true, mute: false, solo: false, volume: 0.8, clip: { id: 'vc', path: '/uploads/v.mp4', label: 'V', start_ticks: 0, duration_ticks: 1920, width: 1280, height: 720, has_audio: false } },
    metadata: {},
  })

  try {
    const mounted = await mountComponent(
      React.createElement(VideoMonitor, {
        project: makeProj('p1'),
        playing: false,
        playheadTicks: 0,
        jobs: [],
        showComposer: true,
        onClose: () => {},
      }),
    )
    await flushMicrotasks()
    act(() => { mounted.host.querySelector('.video-composer-new').click() })
    await flushMicrotasks()
    assert.match(mounted.host.querySelector('.video-composer-session-title').textContent, /Session p1/)

    // Switch project to p2 -> must reset localSessions & activeSessionId (never send sess_p1 to p2!)
    await mounted.rerender(
      React.createElement(VideoMonitor, {
        project: makeProj('p2'),
        playing: false,
        playheadTicks: 0,
        jobs: [],
        showComposer: true,
        onClose: () => {},
      }),
    )
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('.video-composer-session-title').textContent, 'Scoring session')

    setInputValue(mounted.host.querySelector('.video-composer-prompt'), 'score for p2')
    act(() => { mounted.host.querySelector('.video-composer-generate').click() })
    await flushMicrotasks()
    assert.equal(genCalls.length, 1)
    assert.deepEqual(genCalls[0], { projectId: 'p2', sessionId: 'sess_p2' })
    await mounted.unmount()
  } finally {
    api.createVideoComposerSession = origCreateSession
    api.generateVideoComposerMusic = origGenMusic
  }
})

test('VideoPictureControls allows typing negative and decimal values smoothly and clamps on blur', async () => {
  const patches = []
  const project = { id: 'p', bpm: 120, ppq: 480, time_signature: { numerator: 4, denominator: 4 }, tracks: [], metadata: {} }
  const clip = { id: 'vc', path: '/uploads/v.mp4', start_ticks: 0, duration_ticks: 1920, scale: 1, offset_x: 0, offset_y: 0, fade_in_ms: 0, fade_out_ms: 0 }

  const mounted = await mountComponent(
    React.createElement(VideoPictureControls, {
      project,
      clip,
      onPatch: patch => patches.push(patch),
    }),
  )
  await flushMicrotasks()
  const scaleInput = mounted.host.querySelector('input[aria-label="Video picture scale"]')
  const offsetXInput = mounted.host.querySelector('input[aria-label="Video picture offset X"]')

  act(() => { offsetXInput.focus() })
  setInputValue(offsetXInput, '-')
  assert.equal(offsetXInput.value, '-')
  setInputValue(offsetXInput, '-320')
  assert.deepEqual(patches[patches.length - 1], { offset_x: -0.25 })

  act(() => { scaleInput.focus() })
  setInputValue(scaleInput, '0.2')
  assert.equal(scaleInput.value, '0.2', 'out-of-range intermediate value must not snap until blur')
  act(() => { scaleInput.blur() })
  assert.deepEqual(patches[patches.length - 1], { scale: 0.25 })
  await mounted.unmount()
})

test('MusicEnhancerPanel surfaces selection-analysis failures instead of spinning forever', async () => {
  const origAnalyze = api.analyzeMusicEnhancement
  api.analyzeMusicEnhancement = () => Promise.reject(new Error('500: {"detail":"analysis service offline"}'))
  const project = { id: 'p_enh', title: 'Enh', bpm: 120, ppq: 480, time_signature: { numerator: 4, denominator: 4 }, tracks: [], metadata: {} }
  try {
    const mounted = await mountComponent(
      React.createElement(MusicEnhancerPanel, {
        open: true,
        project,
        jobs: [],
        selection: { start: 0, end: 4 },
        onClose: () => {},
        onJobCreated: () => {},
      }),
    )
    await waitMs(420)
    await flushMicrotasks()
    const line = mounted.host.querySelector('[data-testid="enhancer-analysis"]').textContent
    assert.ok(!line.includes('Analyzing selection'), 'must not stick on Analyzing selection…')
    assert.match(line, /analysis service offline/)
    await mounted.unmount()
  } finally {
    api.analyzeMusicEnhancement = origAnalyze
  }
})

// ---------------------------------------------------------------------------
// 6. TrackList & SoundPool: CHILD-MIXER-01..04
// ---------------------------------------------------------------------------

test('TrackList syncs firstSelectedTrackId when collapsing multi-selection and allows track name mousedown focus', async () => {
  const firstSelectedCalls = []
  let selectedId = 't1'
  const project = {
    id: 'p_tr',
    title: 'Tracks',
    bpm: 120,
    ppq: 480,
    time_signature: { numerator: 4, denominator: 4 },
    tracks: [
      { id: 't1', name: 'Track 1', type: 'vocal', color: '#7c5cff', notes: [], clips: [], midi_clips: [], vocal_clips: [], breaths: [], effects: [], unison_voices: [], automation: {} },
      { id: 't2', name: 'Track 2', type: 'vocal', color: '#2fb996', notes: [], clips: [], midi_clips: [], vocal_clips: [], breaths: [], effects: [], unison_voices: [], automation: {} },
    ],
    metadata: {},
  }

  const mounted = await mountComponent(
    React.createElement(TrackList, {
      project,
      selectedTrackId: selectedId,
      onSelect: id => { selectedId = id },
      onSelectionChange: id => firstSelectedCalls.push(id),
      onAddTrack: () => {},
      onPatchTrack: () => {},
      updateProject: () => {},
    }),
  )
  await flushMicrotasks()

  const cards = mounted.host.querySelectorAll('.track-card')
  // Shift-click t2 so primary is t2 while firstSelectedTrackId is t1
  act(() => { cards[1].dispatchEvent(new dom.FakeEvent('click', { bubbles: true, shiftKey: true })) })
  await mounted.rerender(
    React.createElement(TrackList, {
      project,
      selectedTrackId: selectedId,
      onSelect: id => { selectedId = id },
      onSelectionChange: id => firstSelectedCalls.push(id),
      onAddTrack: () => {},
      onPatchTrack: () => {},
      updateProject: () => {},
    }),
  )
  await flushMicrotasks()
  assert.equal(firstSelectedCalls[firstSelectedCalls.length - 1], 't1')

  // Now click ALREADY-SELECTED primary track t2 without Shift -> firstSelectedTrackId must collapse to 't2'
  act(() => { cards[1].dispatchEvent(new dom.FakeEvent('click', { bubbles: true, shiftKey: false })) })
  await flushMicrotasks()
  assert.equal(firstSelectedCalls[firstSelectedCalls.length - 1], 't2')

  // Normal mousedown on track name input must NOT preventDefault so input can focus for inline editing
  const nameInput = mounted.host.querySelector('.track-name')
  const mdEvent = new dom.FakeEvent('mousedown', { bubbles: true, cancelable: true, button: 0, shiftKey: false })
  act(() => { nameInput.dispatchEvent(mdEvent) })
  assert.equal(mdEvent.defaultPrevented, false)
  await mounted.unmount()
})

test('SoundPool guards audition play() rejection race and sequences refresh responses by projectId', async () => {
  const origList = api.listSoundPool
  const origAudio = globalThis.Audio
  const resolvers = new Map()
  const playRejectors = []

  api.listSoundPool = projectId => new Promise(r => { resolvers.set(projectId, r) })
  globalThis.Audio = class {
    constructor(url) { this.url = url }
    pause() {}
    play() {
      return new Promise((_res, rej) => { playRejectors.push(rej) })
    }
  }

  const mkProject = id => ({ id, title: id, bpm: 120, ppq: 480, time_signature: { numerator: 4, denominator: 4 }, tracks: [], metadata: {} })

  try {
    const mounted = await mountComponent(
      React.createElement(SoundPool, { project: mkProject('p1'), playheadTicks: 0 }),
    )
    await flushMicrotasks()

    // Switch to p2 BEFORE p1 resolves, then resolve p2 first and p1 second (stale!)
    await mounted.rerender(React.createElement(SoundPool, { project: mkProject('p2'), playheadTicks: 0 }))
    await flushMicrotasks()
    resolvers.get('p2')({ entries: [{ id: 'e_p2', name: 'P2 Sound', duration_seconds: 1.5 }] })
    await flushMicrotasks()
    resolvers.get('p1')({ entries: [{ id: 'e_p1', name: 'Stale P1 Sound', duration_seconds: 1.5 }] })
    await flushMicrotasks()

    const rows = mounted.host.querySelectorAll('.sound-pool-row')
    assert.equal(rows.length, 1)
    assert.match(rows[0].textContent, /P2 Sound/)

    // Refresh same project with two entries for audition race
    await mounted.rerender(React.createElement(SoundPool, { project: mkProject('p2'), playheadTicks: 0, refreshToken: 1 }))
    await flushMicrotasks()
    resolvers.get('p2')({
      entries: [
        { id: 'e1', name: 'Sound 1', duration_seconds: 1 },
        { id: 'e2', name: 'Sound 2', duration_seconds: 1 },
      ],
    })
    await flushMicrotasks()

    const buttons = mounted.host.querySelectorAll('.sound-pool-audition')
    act(() => { buttons[0].click() })
    act(() => { buttons[1].click() })
    // Reject first play() promise after second audition started -> must NOT stop second or show error!
    playRejectors[0](new Error('autoplay blocked on old audio'))
    await flushMicrotasks()
    assert.equal(mounted.host.querySelector('.sound-pool-error'), null)
    assert.ok(mounted.host.querySelectorAll('.sound-pool-audition')[1].classList.contains('active'))
    await mounted.unmount()
  } finally {
    api.listSoundPool = origList
    globalThis.Audio = origAudio
  }
})

// ---------------------------------------------------------------------------
// 7. RenderPanel & SystemDiagnosticsPanel: CHILD-RENDERDIAG-01..04
// ---------------------------------------------------------------------------

test('RenderPanel Apply Vocal Polish FX flushes dirty state and applies returned track effects; DiffSinger poll waits for vocoder and cleans up', async () => {
  const origSave = api.saveProject
  const origApplyFx = api.applyFxChain
  const origListCatalog = api.listDiffSingerCatalog
  const origInstallCatalog = api.installDiffSingerCatalogItem
  const origListVb = api.listDiffSingerVoicebanks
  const origListVoc = api.listDiffSingerVocoders
  const origVoices = api.listVoices
  const origStatus = api.diffsingerStatus
  const origInstr = api.instruments
  const origUnison = api.listUnisonPresets
  const origInstrUnison = api.listInstrumentUnisonPresets
  const origMedia = api.listMedia
  const origSmart = api.listSmartMediaCollections
  const origSamples = api.listSamples

  const callOrder = []
  let catalogPollCount = 0

  api.listVoices = async () => []
  api.listDiffSingerVoicebanks = async () => []
  api.listDiffSingerVocoders = async () => []
  api.diffsingerStatus = async () => ({})
  api.instruments = async () => ({ instruments: [] })
  api.listUnisonPresets = async () => []
  api.listInstrumentUnisonPresets = async () => []
  api.listMedia = async () => []
  api.listSmartMediaCollections = async () => []
  api.listSamples = async () => []

  api.saveProject = async p => {
    callOrder.push(`save:${p.id}`)
    return p
  }
  api.applyFxChain = async (projectId, chainId, target) => {
    callOrder.push(`applyFx:${projectId}:${chainId}:${target}`)
    const added = [{ id: 'fx_polish_1', type: 'eq3', active: true }]
    return {
      project: { id: projectId, tracks: [{ id: target, effects: added }] },
      effects: added,
    }
  }
  api.installDiffSingerCatalogItem = async () => ({ started: true })
  api.listDiffSingerCatalog = async () => {
    catalogPollCount += 1
    if (catalogPollCount === 1) {
      return {
        items: [
          { id: 'vb1', category: 'diffsinger_voicebank', name: 'VB1', name_zh: 'VB1', size_bytes: 1024, license: 'MIT', installed: false, recommended_vocoder_id: 'voc1', job: { state: 'idle', progress: 0 } },
          { id: 'voc1', category: 'diffsinger_vocoder', name: 'VOC1', name_zh: 'VOC1', size_bytes: 1024, license: 'MIT', installed: false, job: { state: 'idle', progress: 0 } },
        ],
      }
    }
    if (catalogPollCount === 2) {
      return {
        items: [
          { id: 'vb1', category: 'diffsinger_voicebank', name: 'VB1', name_zh: 'VB1', size_bytes: 1024, license: 'MIT', installed: true, recommended_vocoder_id: 'voc1', job: { state: 'installed', progress: 1 } },
          { id: 'voc1', category: 'diffsinger_vocoder', name: 'VOC1', name_zh: 'VOC1', size_bytes: 1024, license: 'MIT', installed: false, job: { state: 'downloading', progress: 0.5 } },
        ],
      }
    }
    return {
      items: [
        { id: 'vb1', category: 'diffsinger_voicebank', name: 'VB1', name_zh: 'VB1', size_bytes: 1024, license: 'MIT', installed: true, recommended_vocoder_id: 'voc1', job: { state: 'installed', progress: 1 } },
        { id: 'voc1', category: 'diffsinger_vocoder', name: 'VOC1', name_zh: 'VOC1', size_bytes: 1024, license: 'MIT', installed: false, job: { state: 'error', progress: 0, error: 'vocoder download 404' } },
      ],
    }
  }

  let liveProject = {
    id: 'p_rp',
    title: 'RP',
    bpm: 120,
    ppq: 480,
    time_signature: { numerator: 4, denominator: 4 },
    tracks: [{
      id: 'vt1',
      name: 'Lead',
      type: 'vocal',
      color: '#00c8ff',
      voice_id: '',
      language: 'zh',
      notes: [{ id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: '啦', velocity: 90, phonemes: [], pitch_curve: [] }],
      clips: [],
      vocal_clips: [],
      breaths: [],
      effects: [],
      unison_voices: [],
      automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
      volume: 0.8,
      pan: 0,
    }],
    metadata: {},
  }

  try {
    const mounted = await mountComponent(
      React.createElement(RenderPanel, {
        project: liveProject,
        track: liveProject.tracks[0],
        playheadTicks: 0,
        jobs: [],
        repaintRange: { start: 0, end: 0 },
        onRepaintRange: () => {},
        onPatchTrack: () => {},
        updateProject: mutator => { mutator(liveProject) },
        onJobCreated: () => {},
        sourceAudio: '',
        onSourceAudioChange: () => {},
        activeTab: 'voice',
      }),
    )
    await flushMicrotasks()

    const polishBtn = mounted.host.querySelector('.vocal-polish-row button')
    act(() => { polishBtn.click() })
    await flushMicrotasks()
    assert.deepEqual(callOrder, ['save:p_rp', 'applyFx:p_rp:bdf_vocal_polish:vt1'])
    assert.equal(liveProject.tracks[0].effects[0].id, 'fx_polish_1')
    await mounted.unmount()

    // Per PD-19, Open DiffSinger Catalog lives in SystemDiagnosticsPanel (Setup tab).
    // Trigger DiffSinger catalog install and confirm polling waits past voicebank installed until vocoder fails and surfaces error.
    const origDiag = api.systemDiagnostics
    const origFlash = api.flashStatus
    const origWorker = api.soulxWorkerStatus
    const origSf = api.listSystemSoundFonts
    const origInstStatus = api.systemInstallStatus
    const origUpdStatus = api.systemUpdateCheckStatus
    api.systemDiagnostics = async () => ({
      overall_status: 'ready',
      fixture_mode: true,
      gpu: { status: 'ok', name: 'RTX', free_gb: 8, total_gb: 12, vram_budget_gb: 8, torch_installed: true },
      ffmpeg: { status: 'ok', ffmpeg_path: '/usr/bin/ffmpeg', ffprobe_path: '/usr/bin/ffprobe', has_rubberband: true, has_subtitles: true },
      memory: { status: 'ok', physical_total_gb: 32, is_windows: false, pagefile_headroom_gb: null },
      platform: { system: 'Linux', machine: 'x86_64', python_version: '3.10' },
      models: [],
      diffsinger: { ready: false, voicebanks_count: 0, vocoders_count: 0 },
      warnings: [],
      setup_commands: { official: 'cmd', china_mirror: 'cmd', ffmpeg_install: 'cmd' },
    })
    api.flashStatus = async () => ({ available: false, readiness: 'offline' })
    api.soulxWorkerStatus = async () => ({ alive: false, enabled: false, warm_hits: 0, renders_completed: 0 })
    api.listSystemSoundFonts = async () => ({ fluidsynth: { available: false }, catalog: [] })
    api.systemInstallStatus = async () => ({ status: 'idle', progress: 0, logs: [] })
    api.systemUpdateCheckStatus = async () => ({ status: 'current', current_version: '0.5.0' })
    catalogPollCount = 0
    try {
      const mountedSys = await mountComponent(
        React.createElement(SystemDiagnosticsPanel, { installState: { status: 'idle', progress: 0, logs: [] } }),
      )
      await flushMicrotasks()
      const installBtn = mountedSys.host.querySelectorAll('button').find(b => b.getAttribute('data-catalog-install-id') === 'vb1')
      assert.ok(installBtn)
      act(() => { installBtn.click() })
      await waitMs(2300)
      await flushMicrotasks()
      assert.ok(catalogPollCount >= 3)
      assert.match(mountedSys.host.textContent, /vocoder download 404/)

      const countAfterSettled = catalogPollCount
      await waitMs(1200)
      assert.equal(catalogPollCount, countAfterSettled, 'poll interval must stop after vocoder failure')
      await mountedSys.unmount()

      // Also verify unmounting / closing SystemDiagnosticsPanel mid-poll clears the DiffSinger poll interval cleanly
      catalogPollCount = 0
      api.listDiffSingerCatalog = async () => {
        catalogPollCount += 1
        return {
          items: [{
            id: 'vb1',
            category: 'diffsinger_voicebank',
            name: 'VB1',
            name_zh: 'VB1',
            size_bytes: 1024,
            license: 'MIT',
            installed: false,
            job: catalogPollCount === 1
              ? { state: 'idle', progress: 0 }
              : { state: 'downloading', progress: 0.2 },
          }],
        }
      }
      const mounted2 = await mountComponent(
        React.createElement(SystemDiagnosticsPanel, { installState: { status: 'idle', progress: 0, logs: [] } }),
      )
      await flushMicrotasks()
      const installBtn2 = mounted2.host.querySelectorAll('button').find(b => b.getAttribute('data-catalog-install-id') === 'vb1')
      act(() => { installBtn2.click() })
      await waitMs(1100)
      await mounted2.unmount()
      const countOnClose = catalogPollCount
      assert.ok(countOnClose >= 2, 'poll should have ticked at least once while open')
      await waitMs(1200)
      assert.equal(catalogPollCount, countOnClose, 'DiffSinger poll interval must stop on drawer close/unmount')
    } finally {
      api.systemDiagnostics = origDiag
      api.flashStatus = origFlash
      api.soulxWorkerStatus = origWorker
      api.listSystemSoundFonts = origSf
      api.systemInstallStatus = origInstStatus
      api.systemUpdateCheckStatus = origUpdStatus
    }
  } finally {
    api.saveProject = origSave
    api.applyFxChain = origApplyFx
    api.listDiffSingerCatalog = origListCatalog
    api.installDiffSingerCatalogItem = origInstallCatalog
    api.listDiffSingerVoicebanks = origListVb
    api.listDiffSingerVocoders = origListVoc
    api.listVoices = origVoices
    api.diffsingerStatus = origStatus
    api.instruments = origInstr
    api.listUnisonPresets = origUnison
    api.listInstrumentUnisonPresets = origInstrUnison
    api.listMedia = origMedia
    api.listSmartMediaCollections = origSmart
    api.listSamples = origSamples
  }
})

test('SystemDiagnosticsPanel recovers UpdateCheck if remounted while checking and clears DiffSinger poll on fetch error', async () => {
  const origDiag = api.systemDiagnostics
  const origFlash = api.flashStatus
  const origWorker = api.soulxWorkerStatus
  const origSf = api.listSystemSoundFonts
  const origDsCat = api.listDiffSingerCatalog
  const origDsInst = api.installDiffSingerCatalogItem
  const origInstallStatus = api.systemInstallStatus
  const origUpdateStatus = api.systemUpdateCheckStatus

  let updateStatusCalls = 0
  let dsCatalogCalls = 0
  api.systemDiagnostics = async () => ({
    overall_status: 'ready',
    fixture_mode: true,
    gpu: { status: 'ok', name: 'RTX', free_gb: 8, total_gb: 12, vram_budget_gb: 8, torch_installed: true },
    ffmpeg: { status: 'ok', ffmpeg_path: '/usr/bin/ffmpeg', ffprobe_path: '/usr/bin/ffprobe', has_rubberband: true, has_subtitles: true },
    memory: { status: 'ok', physical_total_gb: 32, is_windows: false, pagefile_headroom_gb: null },
    platform: { system: 'Linux', machine: 'x86_64', python_version: '3.10' },
    models: [],
    diffsinger: { ready: false, voicebanks_count: 0, vocoders_count: 0 },
    warnings: [],
    setup_commands: { official: 'cmd', china_mirror: 'cmd', ffmpeg_install: 'cmd' },
  })
  api.flashStatus = async () => ({ available: false, readiness: 'offline' })
  api.soulxWorkerStatus = async () => ({ alive: false, enabled: false, warm_hits: 0, renders_completed: 0 })
  api.listSystemSoundFonts = async () => ({ fluidsynth: { available: false }, catalog: [] })
  api.systemInstallStatus = async () => ({ status: 'idle', progress: 0, logs: [] })
  api.systemUpdateCheckStatus = async () => {
    updateStatusCalls += 1
    if (updateStatusCalls === 1) return { status: 'checking', current_version: '0.5.0' }
    return { status: 'current', current_version: '0.5.0' }
  }
  api.installDiffSingerCatalogItem = async () => ({ started: true })
  api.listDiffSingerCatalog = async () => {
    dsCatalogCalls += 1
    if (dsCatalogCalls === 1) {
      return {
        items: [{ id: 'vb1', category: 'diffsinger_voicebank', name: 'VB1', name_zh: 'VB1', size_bytes: 1024, license: 'MIT', installed: false, job: { state: 'idle', progress: 0 } }],
      }
    }
    throw new Error('catalog fetch failed')
  }

  try {
    const mounted = await mountComponent(React.createElement(SystemDiagnosticsPanel, { installState: { status: 'idle', progress: 0, logs: [] } }))
    await flushMicrotasks()
    assert.match(mounted.host.querySelector('.sys-update-card').textContent, /Checking for updates/)

    // Wait for resumed poll to settle into 'current' -> button enabled again!
    await waitMs(1300)
    await flushMicrotasks()
    assert.match(mounted.host.querySelector('.sys-update-card').textContent, /You are up to date/)
    assert.equal(mounted.host.querySelector('.sys-update-check-btn').disabled, false)

    // Click DiffSinger install -> poll errors -> interval clears and surfaces error
    const dsBtn = mounted.host.querySelectorAll('button').find(b => b.getAttribute('data-catalog-install-id') || b.textContent.includes('One-Click Install'))
    assert.ok(dsBtn)
    act(() => { dsBtn.click() })
    await waitMs(1050)
    await flushMicrotasks()
    assert.match(mounted.host.textContent, /catalog fetch failed/)
    const countAfterError = dsCatalogCalls
    await waitMs(1050)
    assert.equal(dsCatalogCalls, countAfterError)
    await mounted.unmount()
  } finally {
    api.systemDiagnostics = origDiag
    api.flashStatus = origFlash
    api.soulxWorkerStatus = origWorker
    api.listSystemSoundFonts = origSf
    api.listDiffSingerCatalog = origDsCat
    api.installDiffSingerCatalogItem = origDsInst
    api.systemInstallStatus = origInstallStatus
    api.systemUpdateCheckStatus = origUpdateStatus
  }
})

// ---------------------------------------------------------------------------
// 8. i18n, styles, vite.config: CHILD-I18NSTYLES-01..04
// ---------------------------------------------------------------------------

test('i18n zh-CN covers runtime dynamic job modes, diagnostics models, and Flash readiness cold', () => {
  for (const key of [
    'svs_melody',
    'separate',
    'add_layer',
    'instrument_render',
    'faster-whisper Lyric Transcription',
    'cold',
    'warming',
    'loading',
    'offline',
    'balanced',
    'calm',
  ]) {
    const translated = i18n.trForLocale('zh-CN', key)
    assert.notEqual(translated, key, `missing zh-CN translation for ${key}`)
  }
  assert.equal(i18n.tStatus('cold', 'zh-CN'), '冷态')
})

test('CSS tokens, narrow FX drawer layout, and Vite /uploads proxy are configured', () => {
  const tokens = readFileSync(new URL('../src/styles/tokens.css', import.meta.url), 'utf8')
  const v2Css = readFileSync(new URL('../src/styles/v2-studio.css', import.meta.url), 'utf8')
  const viteConfig = readFileSync(new URL('../vite.config.ts', import.meta.url), 'utf8')

  assert.match(tokens, /--bdf-bg-hover:\s*var\(--bdf-bg-control-hover\)/)
  assert.match(v2Css, /@media \(max-width: 1100px\) and \(min-width: 900px\)/)
  assert.match(v2Css, /\.workspace-grid:has\(\.v2-fx-panel\)[\s\S]*padding-left:\s*252px/)
  assert.match(viteConfig, /'\/uploads':\s*'http:\/\/127\.0\.0\.1:8787'/)
})
