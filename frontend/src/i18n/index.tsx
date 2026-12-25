import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { translateDynamicZh, ZH_CN_MESSAGES } from './zhCN'

export type UiLocale = 'en' | 'zh-CN'
export type TranslationVars = Record<string, string | number>

export const UI_LOCALE_STORAGE_KEY = 'bdf_studio_ui_locale'

export function normalizeLocaleToken(raw: string | null | undefined): UiLocale | null {
  if (!raw) return null
  const normalized = raw.trim().toLowerCase().replace(/_/g, '-')
  if (
    normalized === 'zh' ||
    normalized === 'zh-cn' ||
    normalized === 'zh-sg' ||
    normalized === 'zh-hans' ||
    normalized.startsWith('zh-hans-') ||
    normalized.startsWith('zh-cn-')
  ) {
    return 'zh-CN'
  }
  if (normalized === 'en' || normalized.startsWith('en-')) {
    return 'en'
  }
  return null
}

export function resolveInitialLocale(): UiLocale {
  if (typeof window === 'undefined') return 'en'
  try {
    const queryLocale = normalizeLocaleToken(new URLSearchParams(window.location.search).get('lang'))
    if (queryLocale) return queryLocale
  } catch {
    // Ignore malformed query string
  }
  const stored = normalizeLocaleToken(safeStorageGet(UI_LOCALE_STORAGE_KEY))
  if (stored) return stored
  try {
    const candidates = Array.isArray(window.navigator?.languages) && window.navigator.languages.length
      ? window.navigator.languages
      : [window.navigator?.language]
    for (const candidate of candidates) {
      const detected = normalizeLocaleToken(candidate)
      if (detected) return detected
    }
  } catch {
    // Ignore navigator access errors
  }
  return 'en'
}

let activeLocale: UiLocale = resolveInitialLocale()

export function getLocale(): UiLocale {
  return activeLocale
}

function syncActiveLocale(next: UiLocale): void {
  activeLocale = next
  if (typeof document !== 'undefined') {
    document.documentElement.lang = next
  }
}

function interpolate(template: string, vars?: TranslationVars): string {
  if (!vars) return template
  return template.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) => (
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match
  ))
}

const EN_DISPLAY_LABELS: Record<string, string> = {
  'Layer type Backing Vocals': 'Backing Vocals',
  'Layer type Drums': 'Drums',
  'Layer type Bass': 'Bass',
  'Layer type Guitar': 'Guitar',
  'Layer type Strings': 'Strings',
  'Layer type Synth': 'Synth',
  'Layer type Custom': 'Custom',
}

export function trForLocale(locale: UiLocale, key: string, vars?: TranslationVars): string {
  if (locale === 'en') {
    const enLabel = EN_DISPLAY_LABELS[key] ?? key
    return interpolate(enLabel, vars)
  }
  const translated = ZH_CN_MESSAGES[key]
  if (translated !== undefined) {
    return interpolate(translated, vars)
  }
  const interpolated = interpolate(key, vars)
  const dynamic = translateDynamicZh(interpolated)
  return dynamic ?? interpolated
}

export function tr(key: string, vars?: TranslationVars): string {
  return trForLocale(activeLocale, key, vars)
}

const STATUS_ZH_MAP: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  processing: '处理中',
  completed: '已完成',
  succeeded: '已完成',
  success: '成功',
  done: '已完成',
  failed: '失败',
  error: '错误',
  cancelled: '已取消',
  canceled: '已取消',
  pending: '等待中',
  ready: '就绪',
  stale: '需重新渲染',
  fresh: '最新',
  idle: '空闲',
  active: '运行中',
  downloading: '下载中',
  initializing: '初始化中',
  recording: '录制中',
  saving: '保存中',
  saved: '已保存',
  unavailable: '不可用',
  available: '可用',
  configured: '已配置',
  'not configured': '未配置',
  cold: '冷态',
  warming: '预热中',
  loading: '加载中',
  offline: '离线',
  paused: '已暂停',
  stopped: '已停止',
  complete: '已完成',
  partial: '部分就绪',
  busy: '忙碌',
}

export function tStatus(status: string | undefined | null, locale: UiLocale = activeLocale): string {
  const raw = String(status || '')
  if (!raw || locale === 'en') return raw
  const mapped = STATUS_ZH_MAP[raw.trim().toLowerCase()]
  return mapped || trForLocale(locale, raw)
}

export function formatRuntimeMessage(raw: string | undefined | null, locale: UiLocale = activeLocale): string {
  const text = String(raw || '').trim()
  if (!text) return ''
  const lines = text.replace(/\r\n?/g, '\n').split('\n').map(line => line.trim()).filter(Boolean)
  const tbIdx = lines.findIndex(line => line.includes('Traceback (most recent call last)'))
  let compact: string
  if (tbIdx >= 0) {
    const lead = tbIdx > 0 ? lines[0] : ''
    const tail = [...lines].reverse().find(line =>
      line && !line.startsWith('File ') && !line.startsWith('Traceback ') && !line.startsWith('^')
    ) || lines[lines.length - 1]
    compact = lead && lead !== tail ? `${lead}: ${tail}` : tail
  } else {
    compact = lines.slice(0, 3).join(' ')
  }
  const redacted = compact
    .replace(/([?&]token=)(?!\[REDACTED\](?:$|[\s&'",;)}\]]))[^\s&'",;)}\]]+/gi, '$1[REDACTED]')
    .replace(/(Authorization\s*:\s*Bearer\s+)(?!\[REDACTED\](?:$|[\s&'",;)}\]]))[^\s&'",;)}\]]+/gi, '$1[REDACTED]')
    .replace(/(\bBearer\s+)(?!\[REDACTED\](?:$|[\s&'",;)}\]]))[^\s&'",;)}\]]+/gi, '$1[REDACTED]')
    .replace(/(X-BDF-Studio-(?:Desktop-)?Token\s*:\s*)(?!\[REDACTED\](?:$|[\s&'",;)}\]]))[^\s&'",;)}\]]+/gi, '$1[REDACTED]')
    .replace(/(\b(?:access_token|desktop_token|api_key|apikey|token)\s*[:=]\s*)(?!\[REDACTED\](?:$|[\s&'",;)}\]]))[^\s&'",;)}\]]+/gi, '$1[REDACTED]')
    .replace(/[A-Za-z]:\\(?:\[REDACTED\]|[^\s'",;)}\]?&])+/g, '[local-path]')
    .replace(/(?:\/(?:Users|home|var|tmp|opt|etc|mnt|srv)\/(?:\[REDACTED\]|[^\s'",;)}\]?&])+)/g, '[local-path]')
  const translated = trForLocale(locale, redacted)
  if (translated.length > 600) {
    const sliced = translated.slice(0, 597)
    const cut = sliced.lastIndexOf(' ')
    return `${(cut > 480 ? sliced.slice(0, cut) : sliced).trimEnd()}…`
  }
  return translated
}

export interface I18nContextValue {
  locale: UiLocale
  setLocale(next: UiLocale): void
  toggleLocale(): void
  t(key: string, vars?: TranslationVars): string
}

const I18nContext = createContext<I18nContextValue>({
  locale: 'en',
  setLocale: () => {},
  toggleLocale: () => {},
  t: (key: string, vars?: TranslationVars) => trForLocale('en', key, vars),
})

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<UiLocale>(() => resolveInitialLocale())

  syncActiveLocale(locale)

  useEffect(() => {
    syncActiveLocale(locale)
  }, [locale])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onStorage = (event: StorageEvent) => {
      if (event.key !== UI_LOCALE_STORAGE_KEY) return
      const next = normalizeLocaleToken(event.newValue)
      if (!next) return
      syncActiveLocale(next)
      setLocaleState(current => (current === next ? current : next))
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  const setLocale = useCallback((next: UiLocale) => {
    syncActiveLocale(next)
    safeStorageSet(UI_LOCALE_STORAGE_KEY, next)
    setLocaleState(next)
  }, [])

  const toggleLocale = useCallback(() => {
    setLocaleState(prev => {
      const next: UiLocale = prev === 'zh-CN' ? 'en' : 'zh-CN'
      syncActiveLocale(next)
      safeStorageSet(UI_LOCALE_STORAGE_KEY, next)
      return next
    })
  }, [])

  const t = useCallback(
    (key: string, vars?: TranslationVars) => trForLocale(locale, key, vars),
    [locale],
  )

  const value = useMemo(
    () => ({ locale, setLocale, toggleLocale, t }),
    [locale, setLocale, toggleLocale, t],
  )

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext)
}
