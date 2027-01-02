import { safeStorageGet } from './safeStorage'
import type { SystemUpdateCheckState } from './types'

export const CHINA_MIRROR_STORAGE_KEY = 'bdf_studio.chinaMirror'
const LEGACY_CHINA_MIRROR_STORAGE_KEY = 'bdf_studio_use_china_mirror'

export function extractSystemUpdateState(raw: unknown): SystemUpdateCheckState | null {
  if (!raw || typeof raw !== 'object') return null
  const record = raw as Record<string, unknown>
  const candidate =
    record.payload && typeof record.payload === 'object'
      ? (record.payload as Record<string, unknown>)
      : record
  if (typeof candidate.status !== 'string' || typeof candidate.current_version !== 'string') {
    return null
  }
  return candidate as unknown as SystemUpdateCheckState
}

export function parseSystemUpdateEventData(raw: string): SystemUpdateCheckState | null {
  try {
    return extractSystemUpdateState(JSON.parse(raw))
  } catch {
    return null
  }
}

export function hasExplicitChinaMirrorPref(): boolean {
  const saved = safeStorageGet(CHINA_MIRROR_STORAGE_KEY)
  if (saved === '1' || saved === '0') return true
  const legacy = safeStorageGet(LEGACY_CHINA_MIRROR_STORAGE_KEY)
  return legacy === '1' || legacy === '0'
}

export function readUseChinaMirrorPref(locale?: string): boolean {
  const saved = safeStorageGet(CHINA_MIRROR_STORAGE_KEY)
  if (saved === '1') return true
  if (saved === '0') return false
  const legacy = safeStorageGet(LEGACY_CHINA_MIRROR_STORAGE_KEY)
  if (legacy === '1') return true
  if (legacy === '0') return false
  return locale === 'zh-CN' || (typeof navigator !== 'undefined' && navigator.language.toLowerCase().startsWith('zh'))
}
