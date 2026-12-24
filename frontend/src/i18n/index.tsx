import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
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
  try {
    const stored = normalizeLocaleToken(window.localStorage.getItem(UI_LOCALE_STORAGE_KEY))
    if (stored) return stored
  } catch {
    // Ignore storage access errors
  }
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

export function trForLocale(locale: UiLocale, key: string, vars?: TranslationVars): string {
  if (locale === 'en') {
    return interpolate(key, vars)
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
  const tbIdx = lines.findIndex(line => line.startsWith('Traceback '))
  const compact = tbIdx >= 0 && lines.length > tbIdx + 1
    ? `${lines[0]} (${lines[lines.length - 1]})`
    : lines.slice(0, 2).join(' ')
  const redacted = compact
    .replace(/[A-Za-z]:\\[^\s'",;)}\]]+/g, '[local-path]')
    .replace(/(?:\/(?:Users|home|var|tmp|opt|etc|mnt|srv)\/[^\s'",;)}\]]+)/g, '[local-path]')
    .slice(0, 260)
  return trForLocale(locale, redacted)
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
    try {
      window.localStorage.setItem(UI_LOCALE_STORAGE_KEY, next)
    } catch {
      // Ignore storage access errors
    }
    setLocaleState(next)
  }, [])

  const toggleLocale = useCallback(() => {
    setLocaleState(prev => {
      const next: UiLocale = prev === 'zh-CN' ? 'en' : 'zh-CN'
      syncActiveLocale(next)
      try {
        window.localStorage.setItem(UI_LOCALE_STORAGE_KEY, next)
      } catch {
        // Ignore storage access errors
      }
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
