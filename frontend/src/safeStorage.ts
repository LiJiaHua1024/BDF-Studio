export type BrowserStorageKind = 'local' | 'session'

const memoryLocal = new Map<string, string>()
const memorySession = new Map<string, string>()

function memoryStore(kind: BrowserStorageKind): Map<string, string> {
  return kind === 'session' ? memorySession : memoryLocal
}

function browserStore(kind: BrowserStorageKind): Storage | null {
  if (typeof window === 'undefined') return null
  try {
    const store = kind === 'session' ? window.sessionStorage : window.localStorage
    return store ?? null
  } catch {
    return null
  }
}

export function safeStorageGet(key: string, kind: BrowserStorageKind = 'local'): string | null {
  const mem = memoryStore(kind)
  const store = browserStore(kind)
  if (store) {
    try {
      const value = store.getItem(key)
      if (value !== null) {
        mem.set(key, value)
        return value
      }
      return mem.has(key) ? (mem.get(key) ?? null) : null
    } catch {
      return mem.has(key) ? (mem.get(key) ?? null) : null
    }
  }
  return mem.has(key) ? (mem.get(key) ?? null) : null
}

export function safeStorageSet(key: string, value: string, kind: BrowserStorageKind = 'local'): boolean {
  const str = String(value)
  memoryStore(kind).set(key, str)
  const store = browserStore(kind)
  if (!store) return false
  try {
    store.setItem(key, str)
    return true
  } catch {
    return false
  }
}

export function safeStorageRemove(key: string, kind: BrowserStorageKind = 'local'): void {
  memoryStore(kind).delete(key)
  const store = browserStore(kind)
  if (!store) return
  try {
    store.removeItem(key)
  } catch {
    // Ignore SecurityError or restricted storage environments.
  }
}

export function safeStorageGetFiniteNumber(
  key: string,
  fallback: number,
  min?: number,
  max?: number,
  kind: BrowserStorageKind = 'local',
): number {
  const raw = safeStorageGet(key, kind)
  if (raw === null || raw.trim() === '') return fallback
  const parsed = Number(raw)
  if (!Number.isFinite(parsed)) {
    safeStorageSet(key, String(fallback), kind)
    return fallback
  }
  let value = parsed
  if (min !== undefined && value < min) value = min
  if (max !== undefined && value > max) value = max
  if (value !== parsed) safeStorageSet(key, String(value), kind)
  return value
}

export function safeStorageGetInt(
  key: string,
  fallback: number,
  min?: number,
  max?: number,
  kind: BrowserStorageKind = 'local',
): number {
  const raw = safeStorageGet(key, kind)
  if (raw === null || raw.trim() === '') return fallback
  const parsed = Number(raw)
  if (!Number.isFinite(parsed)) {
    safeStorageSet(key, String(fallback), kind)
    return fallback
  }
  let value = Math.round(parsed)
  if (min !== undefined && value < min) value = min
  if (max !== undefined && value > max) value = max
  if (String(value) !== raw.trim()) safeStorageSet(key, String(value), kind)
  return value
}

export function safeStorageGetAllowedNumber(
  key: string,
  allowed: readonly number[],
  fallback: number,
  kind: BrowserStorageKind = 'local',
): number {
  const raw = safeStorageGet(key, kind)
  if (raw === null || raw.trim() === '') return fallback
  const parsed = Number(raw)
  if (!Number.isFinite(parsed) || !allowed.includes(parsed)) {
    safeStorageSet(key, String(fallback), kind)
    return fallback
  }
  return parsed
}

export function safeStorageGetEnum<T extends string>(
  key: string,
  allowed: readonly T[],
  fallback: T,
  kind: BrowserStorageKind = 'local',
): T {
  const raw = safeStorageGet(key, kind)
  if (raw !== null && (allowed as readonly string[]).includes(raw)) {
    return raw as T
  }
  if (raw !== null) safeStorageSet(key, fallback, kind)
  return fallback
}

export function safeStorageGetJson<T>(
  key: string,
  fallback: T,
  kind: BrowserStorageKind = 'local',
): T {
  const raw = safeStorageGet(key, kind)
  if (!raw) return fallback
  try {
    return JSON.parse(raw) as T
  } catch {
    return fallback
  }
}

export function clearSafeStorageMemoryForTests(): void {
  memoryLocal.clear()
  memorySession.clear()
}
