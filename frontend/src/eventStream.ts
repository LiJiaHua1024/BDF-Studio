import { refreshAuthSession, whenAuthSessionReady } from './api'

type EventListenerFn = (event: MessageEvent) => void

let sharedSource: EventSource | null = null
let refCount = 0
let opening = false
let lifecycleBound = false
let activeGeneration = 0
let reconnectTimer: number | null = null
let reconnectDelayMs = 1000
const MAX_RECONNECT_DELAY_MS = 15000
const listenersByEvent = new Map<string, Set<EventListenerFn>>()
const boundEventTypes = new Set<string>()
const reconnectListeners = new Set<() => void>()
const connectionListeners = new Set<(connected: boolean) => void>()
let lastConnectedState: boolean | null = null
let hasConnectedOnce = false
let needsResyncOnOpen = false

function notifyConnectionListeners(connected: boolean) {
  if (lastConnectedState === connected) return
  lastConnectedState = connected
  for (const fn of [...connectionListeners]) {
    try {
      fn(connected)
    } catch {
      // Isolate connection listener errors.
    }
  }
}

function notifyReconnectListeners() {
  for (const fn of [...reconnectListeners]) {
    try {
      fn()
    } catch {
      // Isolate reconnect resync listener errors.
    }
  }
}

function dispatchEvent(type: string, event: Event) {
  const listeners = listenersByEvent.get(type)
  if (!listeners || listeners.size === 0) return
  for (const fn of [...listeners]) {
    try {
      fn(event as MessageEvent)
    } catch {
      // Isolate listener errors so sibling subscribers keep receiving events.
    }
  }
}

function attachEventType(source: EventSource, type: string) {
  if (boundEventTypes.has(type)) return
  boundEventTypes.add(type)
  source.addEventListener(type, event => dispatchEvent(type, event))
}

function clearReconnectTimer() {
  if (reconnectTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(reconnectTimer)
    reconnectTimer = null
  }
}

function closeSharedSource(markResync = false) {
  activeGeneration += 1
  opening = false
  clearReconnectTimer()
  if (markResync && hasConnectedOnce) {
    needsResyncOnOpen = true
  }
  if (sharedSource) {
    sharedSource.close()
    sharedSource = null
  }
  boundEventTypes.clear()
}

function scheduleReconnect() {
  if (reconnectTimer !== null || refCount <= 0 || typeof window === 'undefined') return
  const delay = reconnectDelayMs
  reconnectDelayMs = Math.min(MAX_RECONNECT_DELAY_MS, reconnectDelayMs * 2)
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null
    if (refCount <= 0) return
    const gen = activeGeneration
    void refreshAuthSession().finally(() => {
      if (gen === activeGeneration && refCount > 0) ensureSharedSource()
    })
  }, delay)
}

function bindPageLifecycle() {
  if (lifecycleBound || typeof window === 'undefined') return
  lifecycleBound = true
  const onPageHide = () => {
    closeSharedSource(true)
  }
  const onPageShow = () => {
    if (refCount > 0) ensureSharedSource()
  }
  const onVisibilityChange = () => {
    if (typeof document === 'undefined') return
    if (document.visibilityState === 'hidden' || document.hidden) {
      closeSharedSource(true)
    } else if (refCount > 0) {
      ensureSharedSource()
    }
  }
  window.addEventListener('pagehide', onPageHide)
  window.addEventListener('pageshow', onPageShow)
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisibilityChange)
  }
}

function ensureSharedSource() {
  bindPageLifecycle()
  if (sharedSource && sharedSource.readyState !== EventSource.CLOSED) {
    for (const type of listenersByEvent.keys()) {
      attachEventType(sharedSource, type)
    }
    return
  }
  if (sharedSource && sharedSource.readyState === EventSource.CLOSED) {
    closeSharedSource()
  }
  if (opening) return
  opening = true
  const gen = activeGeneration
  void whenAuthSessionReady().then(() => {
    if (gen !== activeGeneration || refCount <= 0 || sharedSource) {
      if (gen === activeGeneration) opening = false
      return
    }
    const source = new EventSource('/api/events')
    sharedSource = source
    opening = false
    boundEventTypes.clear()
    source.addEventListener('open', () => {
      if (source !== sharedSource) return
      reconnectDelayMs = 1000
      clearReconnectTimer()
      notifyConnectionListeners(true)
      const shouldResync = needsResyncOnOpen
      hasConnectedOnce = true
      needsResyncOnOpen = false
      if (shouldResync) {
        notifyReconnectListeners()
      }
    })
    source.addEventListener('resync_required', event => {
      if (source !== sharedSource) return
      dispatchEvent('resync_required', event)
      notifyReconnectListeners()
    })
    source.addEventListener('error', () => {
      if (source !== sharedSource) return
      notifyConnectionListeners(false)
      if (hasConnectedOnce) {
        needsResyncOnOpen = true
      }
      if (source.readyState === EventSource.CLOSED && refCount > 0) {
        closeSharedSource(true)
        scheduleReconnect()
      }
    })
    for (const type of listenersByEvent.keys()) {
      attachEventType(source, type)
    }
  }).catch(() => {
    if (gen === activeGeneration) opening = false
  })
}

export function subscribeServerEvent(eventType: string, listener: EventListenerFn): () => void {
  let set = listenersByEvent.get(eventType)
  if (!set) {
    set = new Set()
    listenersByEvent.set(eventType, set)
  }
  set.add(listener)
  refCount += 1
  if (sharedSource && sharedSource.readyState !== EventSource.CLOSED) {
    attachEventType(sharedSource, eventType)
  } else {
    if (sharedSource && sharedSource.readyState === EventSource.CLOSED) {
      closeSharedSource()
    }
    ensureSharedSource()
  }
  let unsubscribed = false
  return () => {
    if (unsubscribed) return
    unsubscribed = true
    const current = listenersByEvent.get(eventType)
    if (current) {
      current.delete(listener)
      if (current.size === 0) listenersByEvent.delete(eventType)
    }
    refCount = Math.max(0, refCount - 1)
    if (refCount === 0) {
      closeSharedSource()
    }
  }
}

export function subscribeServerReconnect(listener: () => void): () => void {
  reconnectListeners.add(listener)
  return () => {
    reconnectListeners.delete(listener)
  }
}

export function subscribeServerConnection(listener: (connected: boolean) => void): () => void {
  connectionListeners.add(listener)
  if (lastConnectedState !== null) {
    try { listener(lastConnectedState) } catch {}
  }
  return () => {
    connectionListeners.delete(listener)
  }
}

export function subscribeServerEvents(handlers: Record<string, EventListenerFn>): () => void {
  const unsubs = Object.entries(handlers).map(([type, fn]) => subscribeServerEvent(type, fn))
  return () => {
    for (const unsub of unsubs) unsub()
  }
}
