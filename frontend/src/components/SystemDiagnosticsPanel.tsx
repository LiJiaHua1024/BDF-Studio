import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, Check, Copy, Cpu, Download, FileText, Film, FolderOpen, HardDrive, RefreshCw, Square, Terminal, Zap } from 'lucide-react'
import { api } from '../api'
import { copyTextToClipboard } from '../clipboard'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import { DawCheckbox, DawDisclosure } from './daw'
import type { BootstrapInstallState, FlashStatus, RuntimeDiagnostics, RuntimeLogTail, RuntimeModelStatus, SoulxWorkerStatus, SystemUpdateCheckState } from '../types'

interface Props {
  installState?: BootstrapInstallState | null
  onStartInstall?(options: { profile: 'vocal' | 'full'; useChinaMirror: boolean }): Promise<void> | void
  onCancelInstall?(): Promise<void> | void
  onDiagnosticsUpdated?(diagnostics: RuntimeDiagnostics): void
  uiZoom?: number
  onUiZoomChange?(zoom: number): void
}

function shortLicenseBadge(license: string, locale: string): string {
  const raw = String(license || '').trim()
  if (!raw) return locale === 'zh-CN' ? '开源许可' : 'Open License'
  for (const known of ['Apache-2.0', 'CC BY-NC-SA 4.0', 'CC BY 4.0', 'CC0-1.0', 'LGPL-2.1', 'MIT']) {
    if (raw.includes(known)) return known
  }
  const lower = raw.toLowerCase()
  if (lower.includes('non-commercial')) return locale === 'zh-CN' ? '非商用免费' : 'Non-Commercial'
  if (lower.includes('creator') || lower.includes('free') || lower.includes('terms')) {
    return locale === 'zh-CN' ? '免费创作许可' : 'Creator Terms'
  }
  if (lower.includes('generaluser')) return 'GeneralUser v2.0'
  return raw.length > 22 ? `${raw.slice(0, 21)}…` : raw
}

function overallBadgeClass(status: RuntimeDiagnostics['overall_status']): string {
  if (status === 'ready') return 'is-ok'
  if (status === 'missing_required') return 'is-err'
  return 'is-warn'
}

function componentDotClass(status: string): string {
  if (status === 'ok' || status === 'ready') return 'is-ok'
  if (status === 'missing' || status === 'unavailable') {
    return status === 'missing' ? 'is-err' : 'is-warn'
  }
  return 'is-warn'
}

const isActiveCatalogJobState = (state?: string) =>
  state === 'downloading' || state === 'verifying' || state === 'installing' || state === 'queued'

export default function SystemDiagnosticsPanel(props: Props = {}) {
  const { locale, t } = useI18n()
  const [data, setData] = useState<RuntimeDiagnostics | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [localInstall, setLocalInstall] = useState<BootstrapInstallState | null>(null)
  const [installActionError, setInstallActionError] = useState('')
  const [startingProfile, setStartingProfile] = useState<'vocal' | 'full' | null>(null)
  const [runtimeLog, setRuntimeLog] = useState<RuntimeLogTail | null>(null)
  const [runtimeLogOpen, setRuntimeLogOpen] = useState(false)
  const [runtimeLogLoading, setRuntimeLogLoading] = useState(false)
  const [runtimeLogError, setRuntimeLogError] = useState('')
  const [updateState, setUpdateState] = useState<SystemUpdateCheckState | null>(null)
  const [flashStatus, setFlashStatus] = useState<FlashStatus | null>(null)
  const [flashBusy, setFlashBusy] = useState(false)
  const [soulxWorker, setSoulxWorker] = useState<SoulxWorkerStatus | null>(null)
  const [workerBusy, setWorkerBusy] = useState(false)
  const [soundfontsInfo, setSoundfontsInfo] = useState<{ fluidsynth: any; catalog: import('../types').OpenCatalogItem[] } | null>(null)
  const [sfBusyIds, setSfBusyIds] = useState<string[]>([])
  const [sfError, setSfError] = useState('')
  const [dsCatalog, setDsCatalog] = useState<import('../types').OpenCatalogItem[]>([])
  const [dsBusyIds, setDsBusyIds] = useState<string[]>([])
  const [dsError, setDsError] = useState('')
  const mirrorExplicitRef = useRef(false)
  const [useChinaMirror, setUseChinaMirror] = useState<boolean>(() => {
    const saved = safeStorageGet('bdf_studio.chinaMirror')
    if (saved === '1') {
      mirrorExplicitRef.current = true
      return true
    }
    if (saved === '0') {
      mirrorExplicitRef.current = true
      return false
    }
    return locale === 'zh-CN' || (typeof navigator !== 'undefined' && navigator.language.toLowerCase().startsWith('zh'))
  })
  const logRef = useRef<HTMLPreElement | null>(null)
  const mountedRef = useRef(true)
  const pollTimersRef = useRef<number[]>([])
  const dsPollTimerRef = useRef<number | null>(null)
  const dsPollGenRef = useRef(0)
  const dsTrackedRef = useRef<Map<string, { primaryGrace: number; vocoderGrace: number }>>(new Map())
  const ensureDsPollingRef = useRef<(mountGen: number) => void>(() => {})
  const sfPollTimerRef = useRef<number | null>(null)
  const sfPollGenRef = useRef(0)
  const sfTrackedRef = useRef<Map<string, { graceTicks: number }>>(new Map())
  const ensureSfPollingRef = useRef<(mountGen: number) => void>(() => {})
  const prevInstallStatusRef = useRef<string | undefined>(undefined)
  const updateCheckGenerationRef = useRef(0)
  const updateCheckActiveRef = useRef(true)
  const updatePollTimerRef = useRef<number | null>(null)
  const flashStatusSeqRef = useRef(0)
  const soulxWorkerSeqRef = useRef(0)
  const refreshSeqRef = useRef(0)
  const sfRefreshSeqRef = useRef(0)
  const dsRefreshSeqRef = useRef(0)
  const localInstallSeqRef = useRef(0)

  const effectiveInstall = props.installState !== undefined ? props.installState : localInstall

  const refresh = useCallback(async () => {
    const seq = ++refreshSeqRef.current
    setLoading(true)
    setError('')
    try {
      const next = await api.systemDiagnostics()
      if (!mountedRef.current || refreshSeqRef.current !== seq) return
      setData(next)
      props.onDiagnosticsUpdated?.(next)
      const flashSeq = ++flashStatusSeqRef.current
      const workerSeq = ++soulxWorkerSeqRef.current
      void api.flashStatus().then(status => {
        if (mountedRef.current && flashStatusSeqRef.current === flashSeq) setFlashStatus(status)
      }).catch(() => {})
      void api.soulxWorkerStatus().then(status => {
        if (mountedRef.current && soulxWorkerSeqRef.current === workerSeq) setSoulxWorker(status)
      }).catch(() => {})
      const sfSeq = ++sfRefreshSeqRef.current
      void api.listSystemSoundFonts().then(info => {
        if (!mountedRef.current || sfRefreshSeqRef.current !== sfSeq) return
        setSoundfontsInfo(info)
        const activeSfIds = (info.catalog || [])
          .filter(item => isActiveCatalogJobState(item.job?.state))
          .map(item => item.id)
        if (activeSfIds.length) {
          for (const id of activeSfIds) {
            if (!sfTrackedRef.current.has(id)) sfTrackedRef.current.set(id, { graceTicks: 0 })
          }
          setSfBusyIds(ids => [...new Set([...ids, ...activeSfIds])])
          ensureSfPollingRef.current(sfPollGenRef.current)
        }
      }).catch(() => {})
      const dsSeq = ++dsRefreshSeqRef.current
      void api.listDiffSingerCatalog?.().then(res => {
        if (!mountedRef.current || dsRefreshSeqRef.current !== dsSeq) return
        const items = res.items || []
        setDsCatalog(items)
        const activeDsIds = items
          .filter(item => {
            if (isActiveCatalogJobState(item.job?.state)) return true
            if (item.installed && item.recommended_vocoder_id) {
              const voc = items.find(candidate => candidate.id === item.recommended_vocoder_id)
              return Boolean(voc && isActiveCatalogJobState(voc.job?.state))
            }
            return false
          })
          .filter(item => item.category !== 'diffsinger_vocoder' || !items.some(vb => vb.recommended_vocoder_id === item.id && (isActiveCatalogJobState(vb.job?.state) || vb.installed)))
          .map(item => item.id)
        if (activeDsIds.length) {
          for (const id of activeDsIds) {
            if (!dsTrackedRef.current.has(id)) dsTrackedRef.current.set(id, { primaryGrace: 0, vocoderGrace: 0 })
          }
          setDsBusyIds(ids => [...new Set([...ids, ...activeDsIds])])
          ensureDsPollingRef.current(dsPollGenRef.current)
        }
      }).catch(() => {})
    } catch (err) {
      if (mountedRef.current && refreshSeqRef.current === seq) {
        setError(err instanceof Error ? err.message : String(err))
      }
    } finally {
      if (mountedRef.current && refreshSeqRef.current === seq) setLoading(false)
    }
  }, [props.onDiagnosticsUpdated])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      dsPollGenRef.current += 1
      dsTrackedRef.current.clear()
      if (dsPollTimerRef.current !== null) {
        window.clearInterval(dsPollTimerRef.current)
        dsPollTimerRef.current = null
      }
      sfPollGenRef.current += 1
      sfTrackedRef.current.clear()
      if (sfPollTimerRef.current !== null) {
        window.clearInterval(sfPollTimerRef.current)
        sfPollTimerRef.current = null
      }
      for (const id of pollTimersRef.current) window.clearInterval(id)
      pollTimersRef.current = []
    }
  }, [])

  const stopSfPolling = () => {
    if (sfPollTimerRef.current !== null) {
      window.clearInterval(sfPollTimerRef.current)
      sfPollTimerRef.current = null
    }
  }

  const ensureSfPolling = (mountGen: number) => {
    if (sfPollTimerRef.current !== null) return
    let pollInFlight = false
    sfPollTimerRef.current = window.setInterval(() => {
      if (!mountedRef.current || sfPollGenRef.current !== mountGen || sfTrackedRef.current.size === 0) {
        stopSfPolling()
        return
      }
      if (pollInFlight) return
      pollInFlight = true
      const pollSeq = ++sfRefreshSeqRef.current
      api.listSystemSoundFonts().then(info => {
        if (!mountedRef.current || sfPollGenRef.current !== mountGen || sfRefreshSeqRef.current !== pollSeq) return
        setSoundfontsInfo(info)
        const completedIds: string[] = []
        for (const [trackedId, meta] of [...sfTrackedRef.current.entries()]) {
          const entry = info.catalog?.find(item => item.id === trackedId)
          const state = entry?.job?.state
          const running = state === 'downloading' || state === 'verifying' || state === 'installing' || state === 'queued'
          if (!running && !entry?.installed && state !== 'error' && meta.graceTicks < 2) {
            meta.graceTicks += 1
            continue
          }
          if (!running) {
            sfTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            if (entry?.job?.error) setSfError(entry.job.error)
          }
        }
        if (completedIds.length) {
          setSfBusyIds(ids => ids.filter(id => !completedIds.includes(id)))
        }
        if (sfTrackedRef.current.size === 0) stopSfPolling()
      }).catch(err => {
        if (!mountedRef.current || sfPollGenRef.current !== mountGen || sfRefreshSeqRef.current !== pollSeq) return
        sfTrackedRef.current.clear()
        stopSfPolling()
        setSfBusyIds([])
        setSfError(err instanceof Error ? err.message : String(err))
      }).finally(() => {
        pollInFlight = false
      })
    }, 900)
  }
  ensureSfPollingRef.current = ensureSfPolling

  const handleInstallSoundFont = async (itemId: string) => {
    const mountGen = sfPollGenRef.current
    sfRefreshSeqRef.current += 1
    setSfBusyIds(ids => (ids.includes(itemId) ? ids : [...ids, itemId]))
    setSfError('')
    try {
      await api.installSystemSoundFont({ item_id: itemId, wait: false })
      if (!mountedRef.current || sfPollGenRef.current !== mountGen) return
      sfTrackedRef.current.set(itemId, { graceTicks: 0 })
      ensureSfPolling(mountGen)
    } catch (err) {
      if (mountedRef.current && sfPollGenRef.current === mountGen) {
        setSfError(err instanceof Error ? err.message : String(err))
        setSfBusyIds(ids => ids.filter(id => id !== itemId))
      }
    }
  }

  const stopDsPolling = () => {
    if (dsPollTimerRef.current !== null) {
      window.clearInterval(dsPollTimerRef.current)
      dsPollTimerRef.current = null
    }
  }

  const ensureDsPolling = (mountGen: number) => {
    if (dsPollTimerRef.current !== null) return
    const isRunningState = (state?: string) => state === 'downloading' || state === 'verifying' || state === 'installing' || state === 'queued'
    const hasFailedState = (entry?: import('../types').OpenCatalogItem) => Boolean(entry?.job?.error || entry?.job?.state === 'error' || entry?.job?.state === 'failed')
    let pollInFlight = false
    dsPollTimerRef.current = window.setInterval(() => {
      if (!mountedRef.current || dsPollGenRef.current !== mountGen || dsTrackedRef.current.size === 0) {
        stopDsPolling()
        return
      }
      if (pollInFlight) return
      pollInFlight = true
      const pollSeq = ++dsRefreshSeqRef.current
      api.listDiffSingerCatalog().then(res => {
        if (!mountedRef.current || dsPollGenRef.current !== mountGen || dsRefreshSeqRef.current !== pollSeq) return
        const items = res.items || []
        setDsCatalog(items)
        const completedIds: string[] = []
        let shouldRefresh = false
        for (const [trackedId, meta] of [...dsTrackedRef.current.entries()]) {
          const entry = items.find(item => item.id === trackedId)
          if (isRunningState(entry?.job?.state)) {
            meta.primaryGrace = 0
            continue
          }
          if (hasFailedState(entry)) {
            dsTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            setDsError(entry?.job?.error || t('DiffSinger installation failed'))
            continue
          }
          if (!entry?.installed) {
            if (meta.primaryGrace < 2) {
              meta.primaryGrace += 1
              continue
            }
            dsTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            continue
          }
          const recVocoderId = entry.recommended_vocoder_id || ''
          const vocEntry = recVocoderId ? items.find(item => item.id === recVocoderId) : undefined
          if (vocEntry) {
            if (isRunningState(vocEntry.job?.state)) {
              meta.vocoderGrace = 0
              continue
            }
            if (hasFailedState(vocEntry)) {
              dsTrackedRef.current.delete(trackedId)
              completedIds.push(trackedId)
              setDsError(vocEntry.job?.error || t('Recommended vocoder installation failed'))
              continue
            }
            if (!vocEntry.installed && (!vocEntry.job?.state || vocEntry.job.state === 'idle') && meta.vocoderGrace < 3) {
              meta.vocoderGrace += 1
              continue
            }
            dsTrackedRef.current.delete(trackedId)
            completedIds.push(trackedId)
            shouldRefresh = true
            if (!vocEntry.installed) {
              setDsError(t('Voicebank installed, but recommended vocoder {id} did not finish installing', { id: vocEntry.id }))
            }
            continue
          }
          dsTrackedRef.current.delete(trackedId)
          completedIds.push(trackedId)
          shouldRefresh = true
        }
        if (completedIds.length) {
          setDsBusyIds(ids => ids.filter(id => !completedIds.includes(id)))
        }
        if (shouldRefresh) void refresh()
        if (dsTrackedRef.current.size === 0) stopDsPolling()
      }).catch(err => {
        if (!mountedRef.current || dsPollGenRef.current !== mountGen || dsRefreshSeqRef.current !== pollSeq) return
        dsTrackedRef.current.clear()
        stopDsPolling()
        setDsBusyIds([])
        setDsError(err instanceof Error ? err.message : String(err))
      }).finally(() => {
        pollInFlight = false
      })
    }, 900)
  }
  ensureDsPollingRef.current = ensureDsPolling

  const handleInstallDiffSinger = async (itemId: string) => {
    const mountGen = dsPollGenRef.current
    dsRefreshSeqRef.current += 1
    setDsBusyIds(ids => (ids.includes(itemId) ? ids : [...ids, itemId]))
    setDsError('')
    try {
      await api.installDiffSingerCatalogItem({
        item_id: itemId,
        use_mirror: useChinaMirror,
        include_recommended_vocoder: true,
        wait: false,
      })
      if (!mountedRef.current || dsPollGenRef.current !== mountGen) return
      dsTrackedRef.current.set(itemId, { primaryGrace: 0, vocoderGrace: 0 })
      ensureDsPolling(mountGen)
    } catch (err) {
      if (mountedRef.current && dsPollGenRef.current === mountGen) {
        setDsError(err instanceof Error ? err.message : String(err))
        setDsBusyIds(ids => ids.filter(id => id !== itemId))
      }
    }
  }

  const handleWakeFlash = async () => {
    const seq = ++flashStatusSeqRef.current
    setFlashBusy(true)
    setError('')
    try {
      const status = await api.flashWake()
      if (mountedRef.current && flashStatusSeqRef.current === seq) setFlashStatus(status)
    } catch (err) {
      if (mountedRef.current) setError(err instanceof Error ? err.message : String(err))
      const fallbackSeq = ++flashStatusSeqRef.current
      void api.flashStatus().then(status => {
        if (mountedRef.current && flashStatusSeqRef.current === fallbackSeq) setFlashStatus(status)
      }).catch(() => {})
    } finally {
      if (mountedRef.current) setFlashBusy(false)
    }
  }

  const handleUnloadSoulxWorker = async () => {
    const seq = ++soulxWorkerSeqRef.current
    setWorkerBusy(true)
    setError('')
    try {
      const res = await api.unloadSoulxWorker()
      if (mountedRef.current && soulxWorkerSeqRef.current === seq) setSoulxWorker(res.status)
    } catch (err) {
      if (mountedRef.current) setError(err instanceof Error ? err.message : String(err))
      const fallbackSeq = ++soulxWorkerSeqRef.current
      void api.soulxWorkerStatus().then(status => {
        if (mountedRef.current && soulxWorkerSeqRef.current === fallbackSeq) setSoulxWorker(status)
      }).catch(() => {})
    } finally {
      if (mountedRef.current) setWorkerBusy(false)
    }
  }

  useEffect(() => {
    void refresh()
  }, [refresh])

  useEffect(() => {
    if (!mirrorExplicitRef.current && locale === 'zh-CN') {
      setUseChinaMirror(true)
    }
  }, [locale])

  const handleToggleChinaMirror = useCallback((next: boolean) => {
    mirrorExplicitRef.current = true
    setUseChinaMirror(next)
    safeStorageSet('bdf_studio.chinaMirror', next ? '1' : '0')
  }, [])

  useEffect(() => {
    if (props.installState !== undefined) return
    let active = true
    let inFlight = false
    let timer: number | null = null
    const stopTimer = () => {
      if (timer !== null) {
        window.clearInterval(timer)
        timer = null
      }
    }
    const pollLocalInstall = () => {
      if (inFlight) return
      inFlight = true
      const seq = ++localInstallSeqRef.current
      api.systemInstallStatus()
        .then(state => {
          if (active && localInstallSeqRef.current === seq) setLocalInstall(state)
          if (!active || localInstallSeqRef.current !== seq) return
          if (state.status === 'running') {
            if (timer === null) timer = window.setInterval(pollLocalInstall, 1500)
          } else {
            stopTimer()
          }
        })
        .catch(() => { stopTimer() })
        .finally(() => { inFlight = false })
    }
    pollLocalInstall()
    return () => { active = false; stopTimer() }
  }, [props.installState, localInstall?.status])

  useEffect(() => {
    const nextStatus = effectiveInstall?.status
    if (prevInstallStatusRef.current === 'running' && nextStatus === 'completed') {
      void refresh()
    }
    prevInstallStatusRef.current = nextStatus
  }, [effectiveInstall?.status, refresh])

  useEffect(() => {
    if (logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight
    }
  }, [effectiveInstall?.logs?.length])

  const scheduleUpdatePoll = useCallback((generation: number, attempt: number) => {
    if (updatePollTimerRef.current !== null) {
      window.clearTimeout(updatePollTimerRef.current)
      updatePollTimerRef.current = null
    }
    const alive = () => updateCheckActiveRef.current && updateCheckGenerationRef.current === generation
    updatePollTimerRef.current = window.setTimeout(() => {
      updatePollTimerRef.current = null
      if (!alive()) return
      api.systemUpdateCheckStatus().then(state => {
        if (!alive()) return
        if (state.status === 'checking') {
          if (attempt < 12) {
            setUpdateState(state)
            scheduleUpdatePoll(generation, attempt + 1)
          } else {
            setUpdateState({ ...state, status: 'idle' })
          }
          return
        }
        setUpdateState(state)
      }).catch(() => {
        if (!alive()) return
        setUpdateState(prev => (prev && prev.status === 'checking' ? { ...prev, status: 'idle' } : prev))
      })
    }, attempt === 0 ? 1200 : 1000)
  }, [])

  useEffect(() => {
    updateCheckActiveRef.current = true
    return () => {
      updateCheckActiveRef.current = false
      updateCheckGenerationRef.current += 1
      if (updatePollTimerRef.current !== null) {
        window.clearTimeout(updatePollTimerRef.current)
        updatePollTimerRef.current = null
      }
    }
  }, [])

  const runUpdateCheck = useCallback(async (force = false) => {
    const generation = ++updateCheckGenerationRef.current
    const alive = () => updateCheckActiveRef.current && updateCheckGenerationRef.current === generation
    try {
      const started = await api.startSystemUpdateCheck(force)
      if (!alive()) return
      setUpdateState(started)
      if (started.status === 'checking') scheduleUpdatePoll(generation, 0)
    } catch (err) {
      if (alive()) {
        setError(err instanceof Error ? err.message : String(err))
        setUpdateState(prev => (prev && prev.status === 'checking' ? { ...prev, status: 'idle' } : prev))
      }
    }
  }, [scheduleUpdatePoll])

  useEffect(() => {
    let cancelled = false
    const generation = updateCheckGenerationRef.current
    api.systemUpdateCheckStatus().then(state => {
      if (cancelled || !updateCheckActiveRef.current || updateCheckGenerationRef.current !== generation) return
      setUpdateState(state)
      if (state.status === 'checking') {
        scheduleUpdatePoll(generation, 0)
      }
    }).catch(() => {})
    return () => {
      cancelled = true
    }
  }, [scheduleUpdatePoll])

  const startInstall = async (profile: 'vocal' | 'full') => {
    setInstallActionError('')
    setStartingProfile(profile)
    try {
      if (props.onStartInstall) {
        await props.onStartInstall({ profile, useChinaMirror })
      } else {
        const seq = ++localInstallSeqRef.current
        const next = await api.startSystemInstall({ profile, use_china_mirror: useChinaMirror, install_deps: true })
        if (mountedRef.current && localInstallSeqRef.current === seq) setLocalInstall(next)
      }
    } catch (err: any) {
      setInstallActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setStartingProfile(null)
    }
  }

  const cancelInstall = async () => {
    setInstallActionError('')
    try {
      if (props.onCancelInstall) {
        await props.onCancelInstall()
      } else {
        const seq = ++localInstallSeqRef.current
        const next = await api.cancelSystemInstall()
        if (mountedRef.current && localInstallSeqRef.current === seq) setLocalInstall(next)
      }
    } catch (err: any) {
      setInstallActionError(err instanceof Error ? err.message : String(err))
    }
  }

  const loadRuntimeLog = async () => {
    setRuntimeLogLoading(true)
    setRuntimeLogError('')
    try {
      const next = await api.systemRuntimeLog()
      setRuntimeLog(next)
      setRuntimeLogOpen(true)
    } catch (err) {
      setRuntimeLogError(err instanceof Error ? err.message : String(err))
    } finally {
      setRuntimeLogLoading(false)
    }
  }

  const openLogDirectory = async () => {
    setRuntimeLogError('')
    try {
      await api.openSystemLogDirectory()
    } catch (err) {
      setRuntimeLogError(err instanceof Error ? err.message : String(err))
    }
  }

  const handleCopy = async (key: string, command: string) => {
    const ok = await copyTextToClipboard(command)
    if (!ok) return
    setCopiedKey(key)
    window.setTimeout(() => {
      setCopiedKey(current => (current === key ? null : current))
    }, 1800)
  }

  const overallLabel = (status: RuntimeDiagnostics['overall_status'], diag?: RuntimeDiagnostics | null): string => {
    if (status === 'ready') return t('All Engines Ready')
    if (status === 'missing_required') return t('Action Needed')
    if (diag?.gpu?.status === 'ok') return t('Partial / Missing Models')
    return t('Partial / CPU Mode')
  }

  const modelBadgeText = (model: RuntimeModelStatus): string => {
    if (model.status === 'ready') return t('Ready')
    if (model.status === 'partial') return t('Partial')
    return t('Not Installed')
  }

  const setupEntries = data
    ? [
        ...(data.setup_commands.vocal_official
          ? [{ key: 'vocal_official', label: t('Vocal Only Official Bootstrap'), cmd: data.setup_commands.vocal_official }]
          : []),
        ...(data.setup_commands.vocal_china_mirror
          ? [{ key: 'vocal_china_mirror', label: t('Vocal Only China Mirror'), cmd: data.setup_commands.vocal_china_mirror }]
          : []),
        { key: 'official', label: t('Official Bootstrap'), cmd: data.setup_commands.official },
        { key: 'china_mirror', label: t('China Mirror (HF-Mirror + Tsinghua PyPI)'), cmd: data.setup_commands.china_mirror },
        { key: 'ffmpeg_install', label: t('Install FFmpeg'), cmd: data.setup_commands.ffmpeg_install },
        ...(data.setup_commands.windows_msvc
          ? [{ key: 'windows_msvc', label: t('Windows MSVC Build Tools'), cmd: data.setup_commands.windows_msvc }]
          : []),
      ]
    : []

  const soulxReady = Boolean(data?.models.find(m => m.id === 'soulx_singer')?.status === 'ready')
  const diffsingerReady = Boolean(data?.diffsinger?.ready)
  const vocalReady = Boolean(soulxReady || diffsingerReady)
  const musicReady = Boolean(data?.models.find(m => m.id === 'acestep_15')?.status === 'ready')
  const installRunning = effectiveInstall?.status === 'running'
  const installPercent = Math.round((effectiveInstall?.progress || 0) * 100)

  return (
    <section id="inspector-system" className="side-section sys-diag-panel">
      <div className="panel-title sys-diag-title-row">
        <span>{t('Runtime Diagnostics')}</span>
        <button
          type="button"
          className="sys-diag-refresh-btn"
          onClick={() => void refresh()}
          disabled={loading}
          aria-label={t('Refresh')}
        >
          <RefreshCw size={12} className={loading ? 'spin' : ''} aria-hidden="true" />
          <span>{t('Refresh')}</span>
        </button>
      </div>

      {updateState && (
        <div className="sys-update-card" aria-live="polite">
          <span>{t('BDF Studio {version}', { version: updateState.current_version })}</span>
          {updateState.status === 'checking' && <span className="sys-diag-muted">{t('Checking for updates…')}</span>}
          {updateState.status === 'current' && <span className="sys-diag-muted">{t('You are up to date')}</span>}
          {updateState.status === 'unavailable' && (
            <span className="sys-diag-muted">
              {updateState.error ? formatRuntimeMessage(updateState.error, locale) : t('Update check unavailable offline or network unreachable')}
            </span>
          )}
          {updateState.status === 'update_available' && updateState.html_url && /^https:\/\//i.test(updateState.html_url.trim()) && (
            <a className="sys-update-link" href={updateState.html_url.trim()} target="_blank" rel="noopener noreferrer">
              {t('Version {version} is available', { version: updateState.latest_version || updateState.tag_name || '' })}
            </a>
          )}
          <button type="button" className="sys-update-check-btn" disabled={updateState.status === 'checking'} onClick={() => void runUpdateCheck(true)}>
            {updateState.status === 'idle' ? t('Check for updates') : t('Check again')}
          </button>
        </div>
      )}

      <div className="sys-install-card">
        <div className="sys-install-head">
          <strong>{t('One-Click AI Engine Installer')}</strong>
          {vocalReady && musicReady ? (
            <span className="sys-diag-status-chip is-ready">{t('Full Suite Ready')}</span>
          ) : vocalReady ? (
            <span className="sys-diag-status-chip is-ready">{t('Vocal Engine Ready')}</span>
          ) : null}
        </div>
        <div className="sys-install-desc">
          {t('Install AI engines directly from the interface—no terminal commands needed.')}
        </div>
        <DawCheckbox
          className="sys-install-mirror-toggle"
          checked={useChinaMirror}
          disabled={installRunning}
          onChange={handleToggleChinaMirror}
          label={t('Use China mirror (HF-Mirror + Tsinghua PyPI)')}
        />
        <div className="sys-install-mirror-note">
          {useChinaMirror
            ? t('Mirror active: Hugging Face weights use hf-mirror.com and Python packages use Tsinghua PyPI. GitHub releases and PyTorch wheels still fetch upstream.')
            : t('Using official Hugging Face, PyPI, and GitHub upstream sources.')}
        </div>
        <div className="sys-install-actions">
          <button
            type="button"
            className="sys-install-btn is-primary"
            disabled={installRunning || startingProfile !== null}
            onClick={() => void startInstall('vocal')}
          >
            <Download size={12} aria-hidden="true" />
            <span>{t('Install Vocal Engine (Fast)')}</span>
            <small>{t('SoulX-Singer + Python deps (~3 GB)')}</small>
          </button>
          <button
            type="button"
            className="sys-install-btn"
            disabled={installRunning || startingProfile !== null}
            onClick={() => void startInstall('full')}
          >
            <Download size={12} aria-hidden="true" />
            <span>{t('Install Full AI Suite')}</span>
            <small>{t('SoulX-Singer + ACE-Step 1.5 (~12 GB+)')}</small>
          </button>
        </div>

        {installActionError && (
          <div className="error-banner">{t('Failed to start installation: {error}', { error: installActionError })}</div>
        )}

        {installRunning && effectiveInstall && (
          <div className="sys-install-progress-box">
            <div className="sys-install-progress-row">
              <span>{effectiveInstall.stage || t('Starting installation…')}</span>
              <strong>{installPercent}%</strong>
            </div>
            <div
              className="sys-install-progress"
              role="progressbar"
              aria-label={t('Installation progress')}
              aria-valuenow={installPercent}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div style={{ width: `${Math.max(0, Math.min(100, installPercent))}%` }} />
            </div>
            <button type="button" className="sys-install-cancel-btn" onClick={() => void cancelInstall()}>
              <Square size={10} aria-hidden="true" />
              <span>{t('Cancel Install')}</span>
            </button>
          </div>
        )}

        {effectiveInstall?.status === 'completed' && (
          <div className="sys-install-feedback is-ok">
            <div>{t('Installation complete! AI vocal rendering is now unlocked.')}</div>
            {effectiveInstall.restart_recommended && (
              <div className="sys-install-sub">
                {t('PyTorch was newly installed—please restart BDF Studio before first render so GPU drivers load cleanly.')}
              </div>
            )}
          </div>
        )}

        {effectiveInstall?.status === 'failed' && (
          <div className="sys-install-feedback is-err">
            <div>{t('Installation failed: {error}', { error: effectiveInstall.error || t('unknown error') })}</div>
            <button
              type="button"
              className="sys-install-retry-btn"
              disabled={installRunning || startingProfile !== null}
              onClick={() => void startInstall(effectiveInstall.profile || 'vocal')}
            >
              {t('Retry Install')}
            </button>
          </div>
        )}

        {effectiveInstall?.status === 'cancelled' && (
          <div className="sys-install-feedback is-muted">{t('Installation cancelled.')}</div>
        )}

        {Boolean(effectiveInstall?.logs?.length) && (
          <div className="sys-install-log-wrap">
            <div className="sys-install-log-head">
              <div className="sys-install-log-title">{t('Installer Log')}</div>
              <button
                type="button"
                className="sys-diag-copy-btn"
                onClick={() => void handleCopy('install_log', (effectiveInstall?.logs || []).join('\n'))}
              >
                {copiedKey === 'install_log' ? (
                  <>
                    <Check size={11} aria-hidden="true" />
                    <span>{t('Copied')}</span>
                  </>
                ) : (
                  <>
                    <Copy size={11} aria-hidden="true" />
                    <span>{t('Copy log')}</span>
                  </>
                )}
              </button>
            </div>
            <pre ref={logRef} className="sys-install-log">
              {(effectiveInstall?.logs || []).join('\n')}
            </pre>
          </div>
        )}
      </div>

      <div className="sys-diag-card">
        <div className="sys-diag-card-head">
          <strong>{t('Interface Scale')}</strong>
          <div className="sys-diag-inline-actions">
            <button
              type="button"
              className="sys-diag-copy-btn"
              aria-label={t('Zoom out')}
              onClick={() => {
                const steps = [0.8, 0.85, 0.9, 1.0, 1.1, 1.25, 1.4, 1.5, 1.6]
                const cur = props.uiZoom ?? 1
                const prev = [...steps].reverse().find(s => s < cur - 0.005) ?? steps[0]
                props.onUiZoomChange?.(prev)
              }}
              disabled={!props.onUiZoomChange || (props.uiZoom ?? 1) <= 0.805}
            >
              -
            </button>
            <span className="sys-diag-status-chip is-info" data-testid="ui-zoom-percent">
              {Math.round((props.uiZoom ?? 1) * 100)}%
            </span>
            <button
              type="button"
              className="sys-diag-copy-btn"
              aria-label={t('Zoom in')}
              onClick={() => {
                const steps = [0.8, 0.85, 0.9, 1.0, 1.1, 1.25, 1.4, 1.5, 1.6]
                const cur = props.uiZoom ?? 1
                const next = steps.find(s => s > cur + 0.005) ?? steps[steps.length - 1]
                props.onUiZoomChange?.(next)
              }}
              disabled={!props.onUiZoomChange || (props.uiZoom ?? 1) >= 1.595}
            >
              +
            </button>
            <button
              type="button"
              className="sys-diag-copy-btn"
              aria-label={t('Reset zoom')}
              onClick={() => props.onUiZoomChange?.(1)}
              disabled={!props.onUiZoomChange || Math.abs((props.uiZoom ?? 1) - 1) < 0.01}
            >
              {t('Reset')}
            </button>
          </div>
        </div>
        <div className="sys-diag-sub">
          {t('Adjust UI scale with Ctrl + + / - / 0 for 2K/4K desktop displays.')}
        </div>
      </div>

      <div className="sys-log-card">
        <div className="sys-log-head">
          <strong>{t('Runtime Log')}</strong>
          <div className="sys-log-actions">
            <button
              type="button"
              className="sys-log-btn sys-log-view-btn"
              disabled={runtimeLogLoading}
              onClick={() => void loadRuntimeLog()}
            >
              <FileText size={12} aria-hidden="true" />
              <span>{t('View runtime log')}</span>
            </button>
            {runtimeLogOpen && runtimeLog?.exists && Boolean(runtimeLog.content) && (
              <button
                type="button"
                className="sys-diag-copy-btn sys-log-copy-btn"
                onClick={() => void handleCopy('runtime_log', runtimeLog.content)}
              >
                {copiedKey === 'runtime_log' ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
                <span>{copiedKey === 'runtime_log' ? t('Copied') : t('Copy log')}</span>
              </button>
            )}
            <button
              type="button"
              className="sys-log-btn sys-log-open-dir-btn"
              onClick={() => void openLogDirectory()}
            >
              <FolderOpen size={12} aria-hidden="true" />
              <span>{t('Open log directory')}</span>
            </button>
          </div>
        </div>
        {runtimeLog?.path && <div className="sys-log-path">{runtimeLog.path}</div>}
        {runtimeLogError && <div className="error-banner">{t('Runtime log action failed: {error}', { error: runtimeLogError })}</div>}
        {runtimeLogOpen && runtimeLog && (
          <div className="sys-log-view">
            {!runtimeLog.exists ? (
              <div className="sys-diag-muted">{t('Log file has not been created yet')}</div>
            ) : (
              <>
                {runtimeLog.truncated && <div className="sys-diag-muted">{t('Showing the last 64 KB of the log')}</div>}
                <pre className="sys-runtime-log-content">{runtimeLog.content || t('Log file is empty')}</pre>
              </>
            )}
          </div>
        )}
      </div>

      {loading && !data && <div className="sys-diag-muted">{t('Checking environment…')}</div>}
      {error && (
        <div className="error-banner">{t('Failed to load runtime diagnostics: {error}', { error })}</div>
      )}

      {data && (
        <>
          <div className="sys-diag-badges">
            <span className={`sys-diag-pill ${overallBadgeClass(data.overall_status)}`}>
              <span className="sys-diag-dot" aria-hidden="true" />
              {overallLabel(data.overall_status, data)}
            </span>
            {data.fixture_mode && <span className="sys-diag-pill is-info">{t('Fixture Mode')}</span>}
          </div>

          <div className="sys-diag-grid">
            <div className="sys-diag-card">
              <div className="sys-diag-card-head">
                <Cpu size={13} aria-hidden="true" />
                <strong>{t('GPU & CUDA')}</strong>
                <span className={`sys-diag-dot ${data.gpu.status === 'ok' ? 'is-ok' : data.gpu.status === 'warning' ? 'is-warn' : 'is-muted'}`} />
              </div>
              <div className="sys-diag-kv">
                <span>
                  {data.gpu.name
                    ? t('{name} · {free}/{total} GB free', {
                        name: data.gpu.name,
                        free: (data.gpu.free_gb ?? 0).toFixed(1),
                        total: (data.gpu.total_gb ?? 0).toFixed(1),
                      })
                    : t('No NVIDIA GPU (CPU mode)')}
                </span>
                <span className="sys-diag-sub">
                  {t('VRAM Budget')}: {data.gpu.vram_budget_gb.toFixed(1)} GB · {t('Torch')}:{' '}
                  {data.gpu.torch_installed
                    ? `${data.gpu.torch_version || 'ok'}${data.gpu.torch_cuda_version ? ` (CUDA ${data.gpu.torch_cuda_version})` : ' (CPU)'}`
                    : t('Not installed')}
                </span>
              </div>
            </div>

            <div className="sys-diag-card">
              <div className="sys-diag-card-head">
                <Film size={13} aria-hidden="true" />
                <strong>{t('FFmpeg')}</strong>
                <span className={`sys-diag-dot ${data.ffmpeg.status === 'ok' ? 'is-ok' : data.ffmpeg.status === 'warning' ? 'is-warn' : 'is-err'}`} />
              </div>
              <div className="sys-diag-kv">
                <span>
                  {data.ffmpeg.ffmpeg_path && data.ffmpeg.ffprobe_path
                    ? data.ffmpeg.status === 'ok'
                      ? t('Found')
                      : t('Missing librubberband or libass filter')
                    : t('Missing required FFmpeg binary')}
                </span>
                <div className="sys-diag-tags">
                  <span className={`sys-diag-tag ${data.ffmpeg.has_rubberband ? 'is-ok' : 'is-err'}`}>librubberband</span>
                  <span className={`sys-diag-tag ${data.ffmpeg.has_subtitles ? 'is-ok' : 'is-err'}`}>libass</span>
                </div>
              </div>
            </div>

            <div className="sys-diag-card">
              <div className="sys-diag-card-head">
                <HardDrive size={13} aria-hidden="true" />
                <strong>{t('Memory & Pagefile')}</strong>
                <span className={`sys-diag-dot ${data.memory.status === 'ok' ? 'is-ok' : data.memory.status === 'warning' ? 'is-warn' : 'is-muted'}`} />
              </div>
              <div className="sys-diag-kv">
                <span>
                  {t('System RAM')}: {data.memory.physical_total_gb !== null ? `${data.memory.physical_total_gb.toFixed(1)} GB` : '-'}
                  {data.memory.is_windows && data.memory.pagefile_headroom_gb !== null
                    ? ` · ${t('Pagefile Headroom')}: ${data.memory.pagefile_headroom_gb.toFixed(1)} GB`
                    : ''}
                </span>
                <span className="sys-diag-sub">
                  {t('Platform')}: {data.platform.system} ({data.platform.machine}) · Python {data.platform.python_version}
                </span>
              </div>
            </div>
          </div>

          <div className="sys-diag-section">
            <div className="sys-diag-section-title">{t('AI Models & Engines')}</div>
            <div className="sys-diag-model-list">
              {data.models.map(model => (
                <div key={model.id} className="sys-diag-model-row">
                  <div className="sys-diag-model-top">
                    <span className="sys-diag-model-name">
                      <span className={`sys-diag-dot ${componentDotClass(model.status)}`} aria-hidden="true" />
                      {t(model.name)}
                    </span>
                    <span className={`sys-diag-status-chip is-${model.status}`}>{modelBadgeText(model)}</span>
                  </div>
                  {model.installed_voices && model.installed_voices.length > 0 && (
                    <div className="sys-diag-sub">
                      {t('{count} cached voices', { count: model.installed_voices.length })}
                    </div>
                  )}
                  {model.missing.length > 0 && (
                    <div className="sys-diag-sub">
                      {t('Missing: {items}', { items: model.missing.join(', ') })}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className="sys-diag-section">
            <div className="sys-diag-section-title">
              <Zap size={12} aria-hidden="true" />
              <span>{t('Open DiffSinger Voicebanks (CPU / GPU Ready)')}</span>
            </div>
            <div className="sys-diag-model-list">
              <div className="sys-diag-model-row">
                <div className="sys-diag-model-top">
                  <span className="sys-diag-model-name">
                    <span className={`sys-diag-dot ${diffsingerReady ? 'is-ok' : 'is-warn'}`} aria-hidden="true" />
                    {t('DiffSinger ONNX SVS')}
                  </span>
                  <span className={`sys-diag-status-chip ${diffsingerReady ? 'is-ready' : 'is-partial'}`}>
                    {diffsingerReady ? t('Ready') : t('Install Voicebank')}
                  </span>
                </div>
                <div className="sys-diag-sub">
                  {diffsingerReady
                    ? t('{banks} voicebank(s) · {vocoders} vocoder(s) ready for CPU/GPU vocal synthesis.', {
                        banks: data.diffsinger?.voicebanks_count ?? 0,
                        vocoders: data.diffsinger?.vocoders_count ?? 0,
                      })
                    : t('One-click install an open DiffSinger voicebank (and recommended vocoder) to synthesize vocals immediately on CPU or GPU.')}
                </div>
              </div>
              {dsError && <div className="error-banner">{dsError}</div>}
              {dsCatalog.filter(item => item.category === 'diffsinger_voicebank').map(item => {
                const running = dsBusyIds.includes(item.id) || item.job?.state === 'downloading' || item.job?.state === 'verifying' || item.job?.state === 'installing' || item.job?.state === 'queued'
                const mb = Math.max(1, Math.round(item.size_bytes / (1024 * 1024)))
                const displayName = locale === 'zh-CN' ? item.name_zh : item.name
                return (
                  <div key={item.id} className="sys-diag-model-row sys-catalog-row">
                    <div className="sys-diag-model-top">
                      <span className="sys-diag-model-name" title={displayName}>
                        {displayName}
                      </span>
                      <div className="sys-diag-inline-actions">
                        {item.installed ? (
                          <span className="sys-diag-status-chip is-ready">{t('Installed')}</span>
                        ) : (
                          <button
                            type="button"
                            className="sys-diag-copy-btn sys-catalog-install-btn"
                            data-catalog-install-id={item.id}
                            aria-label={t('One-Click Install')}
                            title={t('One-Click Install')}
                            disabled={running}
                            onClick={() => void handleInstallDiffSinger(item.id)}
                          >
                            {running ? `${Math.round((item.job?.progress ?? 0) * 100)}%` : t('Install')}
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="sys-diag-sub">{locale === 'zh-CN' ? (item.notes_zh || item.notes) : item.notes}</div>
                    <div className="sys-catalog-meta">
                      <span className="sys-catalog-meta-pill">{mb} MB</span>
                      <span className="sys-catalog-meta-pill" title={item.license}>{shortLicenseBadge(item.license, locale)}</span>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>

          <div className="sys-diag-section">
            <div className="sys-diag-section-title">
              <Zap size={12} aria-hidden="true" />
              <span>{t('GM SoundFonts & MIDI Preview')}</span>
            </div>
            <div className="sys-diag-model-list">
              <div className="sys-diag-model-row">
                <div className="sys-diag-model-top">
                  <span className="sys-diag-model-name">
                    <span className={`sys-diag-dot ${soundfontsInfo?.fluidsynth?.available ? 'is-ok' : 'is-warn'}`} aria-hidden="true" />
                    {t('FluidSynth General MIDI')}
                  </span>
                  <span className={`sys-diag-status-chip ${soundfontsInfo?.fluidsynth?.available ? 'is-ready' : 'is-partial'}`}>
                    {soundfontsInfo?.fluidsynth?.available ? t('Ready') : t('Install SF2')}
                  </span>
                </div>
                <div className="sys-diag-sub">
                  {soundfontsInfo?.fluidsynth?.soundfont_path
                    ? `${t('Active SoundFont')}: ${soundfontsInfo.fluidsynth.soundfont_path}`
                    : (soundfontsInfo?.fluidsynth?.detail ? formatRuntimeMessage(soundfontsInfo.fluidsynth.detail, locale) : t('Install a lightweight open GM SoundFont (.sf2) for richer piano, guitar, and orchestral chord playback.'))}
                </div>
              </div>
              {sfError && <div className="error-banner">{sfError}</div>}
              {(soundfontsInfo?.catalog || []).map(item => {
                const running = sfBusyIds.includes(item.id) || item.job?.state === 'downloading' || item.job?.state === 'verifying' || item.job?.state === 'installing' || item.job?.state === 'queued'
                const mb = Math.max(1, Math.round(item.size_bytes / (1024 * 1024)))
                const displayName = locale === 'zh-CN' ? item.name_zh : item.name
                return (
                  <div key={item.id} className="sys-diag-model-row sys-catalog-row">
                    <div className="sys-diag-model-top">
                      <span className="sys-diag-model-name" title={displayName}>
                        {displayName}
                      </span>
                      <div className="sys-diag-inline-actions">
                        {item.installed ? (
                          <span className="sys-diag-status-chip is-ready">{t('Installed')}</span>
                        ) : (
                          <button
                            type="button"
                            className="sys-diag-copy-btn sys-catalog-install-btn"
                            data-catalog-install-id={item.id}
                            aria-label={t('One-Click Install')}
                            title={t('One-Click Install')}
                            disabled={running}
                            onClick={() => void handleInstallSoundFont(item.id)}
                          >
                            {running ? `${Math.round((item.job?.progress ?? 0) * 100)}%` : t('Install')}
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="sys-diag-sub">{locale === 'zh-CN' ? (item.notes_zh || item.notes) : item.notes}</div>
                    <div className="sys-catalog-meta">
                      <span className="sys-catalog-meta-pill">{mb} MB</span>
                      <span className="sys-catalog-meta-pill" title={item.license}>{shortLicenseBadge(item.license, locale)}</span>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>

          <div className="sys-diag-section">
            <div className="sys-diag-section-title">
              <Zap size={12} aria-hidden="true" />
              <span>{t('Runtime Accelerators')}</span>
            </div>
            <div className="sys-diag-model-list">
              <div className="sys-diag-model-row">
                <div className="sys-diag-model-top">
                  <span className="sys-diag-model-name">
                    <span
                      className={`sys-diag-dot ${flashStatus?.available ? (flashStatus.readiness === 'ready' ? 'is-ok' : 'is-warn') : 'is-muted'}`}
                      aria-hidden="true"
                    />
                    {t('ACE Music v1 Flash')}
                  </span>
                  <div className="sys-diag-inline-actions">
                    <span className={`sys-diag-status-chip ${flashStatus?.available ? (flashStatus.readiness === 'ready' ? 'is-ok' : 'is-warn') : 'is-muted'}`}>
                      {!flashStatus?.available ? t('Offline') : flashStatus.readiness === 'ready' ? t('Ready') : tStatus(flashStatus.readiness || 'Cold', locale)}
                    </span>
                    <button
                      type="button"
                      className="sys-diag-copy-btn"
                      disabled={flashBusy || !flashStatus?.available}
                      onClick={() => void handleWakeFlash()}
                    >
                      {flashBusy ? t('Waking…') : t('Wake')}
                    </button>
                  </div>
                </div>
                <div className="sys-diag-sub">
                  {flashStatus?.available
                    ? `${flashStatus.base_url || ''} · ${flashStatus.flash_precision || flashStatus.lm_backend || 'local'}`
                    : t('Optional local acemusic daemon on 127.0.0.1:23765–23784')}
                </div>
              </div>

              <div className="sys-diag-model-row">
                <div className="sys-diag-model-top">
                  <span className="sys-diag-model-name">
                    <span
                      className={`sys-diag-dot ${soulxWorker?.alive ? 'is-ok' : soulxWorker?.enabled ? 'is-warn' : 'is-muted'}`}
                      aria-hidden="true"
                    />
                    {t('SoulX Warm Worker')}
                  </span>
                  <div className="sys-diag-inline-actions">
                    <span className={`sys-diag-status-chip ${soulxWorker?.alive ? 'is-ok' : 'is-muted'}`}>
                      {soulxWorker?.alive
                        ? t('Resident ({mode})', { mode: (soulxWorker.mode || 'svs').toUpperCase() })
                        : t('Idle')}
                    </span>
                    <button
                      type="button"
                      className="sys-diag-copy-btn"
                      disabled={workerBusy || !soulxWorker?.alive}
                      onClick={() => void handleUnloadSoulxWorker()}
                    >
                      {workerBusy ? t('Unloading…') : t('Unload')}
                    </button>
                  </div>
                </div>
                <div className="sys-diag-sub">
                  {soulxWorker
                    ? t('PID {pid} · {hits}/{renders} warm hits · idle {timeout}s', {
                        pid: soulxWorker.pid ?? '—',
                        hits: soulxWorker.warm_hits,
                        renders: soulxWorker.renders_completed,
                        timeout: Math.round(soulxWorker.idle_timeout_s || 0),
                      })
                    : t('Checking worker status…')}
                </div>
              </div>
            </div>
          </div>

          {data.warnings.length > 0 && (
            <div className="sys-diag-section">
              <div className="sys-diag-section-title">
                <AlertTriangle size={12} aria-hidden="true" />
                <span>{t('Warnings')}</span>
              </div>
              <ul className="sys-diag-warnings">
                {data.warnings.map((warning, idx) => {
                  const modelMatch = warning.match(/^Model checkpoints not ready for:\s*(.+?)\.\s*Local authoring works, but real neural synthesis requires running bootstrap_models\.py\.$/)
                  if (modelMatch) {
                    return <li key={idx}>{t('Model checkpoints not ready for: {models}. Local authoring works, but real neural synthesis requires running bootstrap_models.py.', { models: modelMatch[1] })}</li>
                  }
                  const pagefileMatch = warning.match(/^Windows pagefile headroom is\s*([0-9.]+)\s*GB \(< 8 GB\); enable a system-managed pagefile to prevent os error 1455 \/ CUDA commit OOM\.$/)
                  if (pagefileMatch) {
                    return <li key={idx}>{t('Windows pagefile headroom is {gb} GB (< 8 GB); enable a system-managed pagefile to prevent os error 1455 / CUDA commit OOM.', { gb: pagefileMatch[1] })}</li>
                  }
                  return <li key={idx}>{t(warning)}</li>
                })}
              </ul>
            </div>
          )}

          <DawDisclosure
            className="sys-diag-section sys-diag-details"
            summaryClassName="sys-diag-section-title sys-diag-details-summary"
            summary={<><Terminal size={12} aria-hidden="true" /><span>{t('Quick Setup Commands')}</span></>}
          >
            <div className="sys-diag-cmd-list">
              {setupEntries.map(entry => (
                <div key={entry.key} className="sys-diag-cmd-card">
                  <div className="sys-diag-cmd-head">
                    <span>{entry.label}</span>
                    <button
                      type="button"
                      className="sys-diag-copy-btn"
                      onClick={() => void handleCopy(entry.key, entry.cmd)}
                    >
                      {copiedKey === entry.key ? (
                        <>
                          <Check size={11} aria-hidden="true" />
                          <span>{t('Copied')}</span>
                        </>
                      ) : (
                        <>
                          <Copy size={11} aria-hidden="true" />
                          <span>{t('Copy')}</span>
                        </>
                      )}
                    </button>
                  </div>
                  <code className="sys-diag-cmd-code">{entry.cmd}</code>
                </div>
              ))}
            </div>
          </DawDisclosure>

          <DawDisclosure
            className="sys-diag-section sys-diag-details"
            summaryClassName="sys-diag-section-title sys-diag-details-summary"
            summary={<><FileText size={12} aria-hidden="true" /><span>{t('Open-Source Engines & Licenses')}</span></>}
          >
            <div className="sys-diag-cmd-list">
              <div className="sys-diag-cmd-card">
                <div className="sys-diag-cmd-head">
                  <span>{t('Vocal, Music, MIDI & Desktop Attribution')}</span>
                </div>
                <div className="sys-diag-sub">
                  {t('SoulX-Singer (Apache-2.0) · VocalSet Dry Vocal WAVs (CC BY 4.0) · OpenUtau & DiffSinger ONNX / NSF-HiFiGAN (MIT) · CHiAKi DiffSinger (CHiAKi Terms) · Qixuan v2.7.0 · Keiro Revenant (LUNAI Project) · Nishiren DS · CHiAKi Vocoder (Apache-2.0) · OpenVPI NSF-HiFiGAN (CC BY-NC-SA 4.0) · ACE-Step 1.5 & ACE Music v1 Flash (Apache-2.0) · MIDI-DDSP (Apache-2.0) · FluidSynth (LGPL-2.1) & GeneralUser GS / FluidR3_GM · Demucs (MIT) · ONNX Runtime & Tauri v2 (MIT / Apache-2.0).')}
                </div>
              </div>
            </div>
          </DawDisclosure>
        </>
      )}
    </section>
  )
}
