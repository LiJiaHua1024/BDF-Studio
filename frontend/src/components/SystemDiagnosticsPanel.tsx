import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, Check, Copy, Cpu, Download, FileText, FolderOpen, RefreshCw, Square, Terminal, Zap } from 'lucide-react'
import { api } from '../api'
import { copyTextToClipboard } from '../clipboard'
import { isTauriDesktop, openDesktopFolderDialog, revealDesktopPath } from '../desktopBridge'
import { subscribeServerEvent, subscribeServerReconnect } from '../eventStream'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { CHINA_MIRROR_STORAGE_KEY, extractSystemUpdateState, hasExplicitChinaMirrorPref, parseSystemUpdateEventData, readUseChinaMirrorPref } from '../updateEvents'
import { formatRuntimeMessage, tStatus, useI18n } from '../i18n'
import { DawCheckbox, DawDisclosure } from './daw'
import type { BootstrapInstallState, FlashStatus, RuntimeDiagnostics, RuntimeLogTail, RuntimeModelStatus, SoulxWorkerStatus, SystemUpdateCheckState } from '../types'

interface Props {
  installState?: BootstrapInstallState | null
  onStartInstall?(options: { profile: 'vocal' | 'full' | 'directml'; useChinaMirror: boolean }): Promise<void> | void
  onCancelInstall?(): Promise<void> | void
  onDiagnosticsUpdated?(diagnostics: RuntimeDiagnostics): void
  uiZoom?: number
  onUiZoomChange?(zoom: number): void
  updateState?: SystemUpdateCheckState | null
  onUpdateStateChange?(state: SystemUpdateCheckState): void
  onOpenUpdateModal?(latestState?: SystemUpdateCheckState | null): void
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
  const [startingProfile, setStartingProfile] = useState<'vocal' | 'full' | 'directml' | null>(null)
  const [engineDirBusy, setEngineDirBusy] = useState(false)
  const [engineDirError, setEngineDirError] = useState('')
  const [runtimeLog, setRuntimeLog] = useState<RuntimeLogTail | null>(null)
  const [runtimeLogOpen, setRuntimeLogOpen] = useState(false)
  const [runtimeLogLoading, setRuntimeLogLoading] = useState(false)
  const [runtimeLogError, setRuntimeLogError] = useState('')
  const [localUpdateState, setLocalUpdateState] = useState<SystemUpdateCheckState | null>(null)
  const [updateError, setUpdateError] = useState('')
  const updateState = props.updateState !== undefined ? props.updateState : localUpdateState
  const updateStateRef = useRef<SystemUpdateCheckState | null>(updateState)
  updateStateRef.current = updateState
  const commitUpdateState = useCallback((raw: SystemUpdateCheckState | null | undefined) => {
    const valid = extractSystemUpdateState(raw)
    if (!valid) return
    setLocalUpdateState(valid)
    props.onUpdateStateChange?.(valid)
  }, [props.onUpdateStateChange])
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
  const [flashExperimental, setFlashExperimental] = useState<boolean>(() => safeStorageGet('bdf_studio_enable_flash') === 'on')
  const mirrorExplicitRef = useRef(hasExplicitChinaMirrorPref())
  const [useChinaMirror, setUseChinaMirror] = useState<boolean>(() => readUseChinaMirrorPref(locale))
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
    safeStorageSet(CHINA_MIRROR_STORAGE_KEY, next ? '1' : '0')
  }, [])

  const handleToggleFlashExperimental = useCallback((next: boolean) => {
    setFlashExperimental(next)
    safeStorageSet('bdf_studio_enable_flash', next ? 'on' : 'off')
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('bdf-flash-experimental-change'))
    }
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
            commitUpdateState(state)
            scheduleUpdatePoll(generation, attempt + 1)
          } else {
            commitUpdateState({ ...state, status: 'idle' })
          }
          return
        }
        commitUpdateState(state)
      }).catch(() => {
        if (!alive()) return
        const prev = updateStateRef.current
        if (prev && prev.status === 'checking') {
          commitUpdateState({ ...prev, status: 'idle' })
        }
      })
    }, attempt === 0 ? 1200 : 1000)
  }, [commitUpdateState])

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
    setUpdateError('')
    try {
      const started = await api.startSystemUpdateCheck(force, { useChinaMirror })
      if (!alive()) return
      commitUpdateState(started)
      if (started.status === 'checking') scheduleUpdatePoll(generation, 0)
    } catch (err) {
      if (alive()) {
        setUpdateError(err instanceof Error ? err.message : String(err))
        const prev = updateStateRef.current
        if (prev && prev.status === 'checking') {
          commitUpdateState({ ...prev, status: 'idle' })
        }
      }
    }
  }, [commitUpdateState, scheduleUpdatePoll, useChinaMirror])

  const handleToggleAutoCheck = useCallback(async (checked: boolean) => {
    const prev = updateStateRef.current
    setUpdateError('')
    if (prev) commitUpdateState({ ...prev, auto_check: checked })
    try {
      const next = await api.updateSystemUpdatePreferences({ auto_check: checked })
      if (updateCheckActiveRef.current) commitUpdateState(next)
    } catch (err) {
      if (updateCheckActiveRef.current) {
        if (prev) commitUpdateState(prev)
        setUpdateError(err instanceof Error ? err.message : String(err))
      }
    }
  }, [commitUpdateState])

  useEffect(() => {
    if (props.updateState !== undefined) return
    const unsub = subscribeServerEvent('system_update', event => {
      if (!updateCheckActiveRef.current) return
      const parsed = parseSystemUpdateEventData(event.data)
      if (parsed) {
        commitUpdateState(parsed)
      }
    })
    const unsubReconnect = subscribeServerReconnect(() => {
      if (!updateCheckActiveRef.current) return
      api.systemUpdateCheckStatus().then(state => {
        if (updateCheckActiveRef.current) commitUpdateState(state)
      }).catch(() => {})
    })
    return () => {
      unsub()
      unsubReconnect()
    }
  }, [commitUpdateState, props.updateState])

  useEffect(() => {
    if (props.updateState !== undefined) return
    let cancelled = false
    const generation = updateCheckGenerationRef.current
    api.systemUpdateCheckStatus().then(state => {
      if (cancelled || !updateCheckActiveRef.current || updateCheckGenerationRef.current !== generation) return
      commitUpdateState(state)
      if (state.status === 'checking') {
        scheduleUpdatePoll(generation, 0)
      }
    }).catch(() => {})
    return () => {
      cancelled = true
    }
  }, [commitUpdateState, props.updateState, scheduleUpdatePoll])

  const startInstall = async (profile: 'vocal' | 'full' | 'directml') => {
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

  const chooseEngineRootFolder = async () => {
    const currentRoot = data?.engine_env?.ai_root || ''
    setEngineDirError('')
    setEngineDirBusy(true)
    try {
      const picked = await openDesktopFolderDialog({ directory: currentRoot || undefined })
      if (!picked || !picked.ok || picked.canceled || !picked.paths?.length) return
      const next = await api.updateSystemEngineEnv({ ai_root: picked.paths[0] })
      if (mountedRef.current) {
        setData(prev => (prev ? { ...prev, engine_env: next } : prev))
        void refresh()
        if (!props.installState) {
          const seq = ++localInstallSeqRef.current
          void api.systemInstallStatus().then(status => {
            if (mountedRef.current && localInstallSeqRef.current === seq) setLocalInstall(status)
          }).catch(() => {})
        }
      }
    } catch (err: any) {
      if (mountedRef.current) setEngineDirError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current) setEngineDirBusy(false)
    }
  }

  const resetEngineRootFolder = async () => {
    setEngineDirError('')
    setEngineDirBusy(true)
    try {
      const next = await api.updateSystemEngineEnv({ reset: true })
      if (mountedRef.current) {
        setData(prev => (prev ? { ...prev, engine_env: next } : prev))
        void refresh()
        if (!props.installState) {
          const seq = ++localInstallSeqRef.current
          void api.systemInstallStatus().then(status => {
            if (mountedRef.current && localInstallSeqRef.current === seq) setLocalInstall(status)
          }).catch(() => {})
        }
      }
    } catch (err: any) {
      if (mountedRef.current) setEngineDirError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current) setEngineDirBusy(false)
    }
  }

  const openEngineFolder = async (folderPath: string) => {
    if (!folderPath) return
    setEngineDirError('')
    const res = await revealDesktopPath(folderPath)
    if (res && !res.ok && mountedRef.current) {
      setEngineDirError(res.error || t('Unable to open folder'))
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
  const engineEnv = data?.engine_env
  const engineNeedsUpgrade = Boolean(engineEnv?.needs_upgrade)
  const engineInstalledProfile = (engineEnv?.installed_profile || '').toLowerCase()
  const showEngineDirControls = Boolean(isTauriDesktop() && engineEnv?.mode === 'bundled')
  const showFullSuiteButton = !engineNeedsUpgrade || engineInstalledProfile !== 'full'
  const upgradeTargetProfile: 'vocal' | 'full' = engineInstalledProfile === 'full' ? 'full' : 'vocal'
  const gpuVendor = data?.gpu?.vendor ?? null
  const isAmdDriverOutdated = Boolean(gpuVendor === 'amd' && data?.gpu?.rocm_supported && data?.gpu?.driver_ok === false)
  const isLegacyNonComputeGpu = Boolean(data?.gpu?.name && gpuVendor && gpuVendor !== 'nvidia' && data?.gpu?.compute_supported === false)
  const dmlAccelerated = Boolean(data?.diffsinger?.onnxruntime_gpu_ready)
  const amdDriverUrl = locale === 'zh-CN'
    ? 'https://www.amd.com/zh-cn/support/download/drivers.html'
    : 'https://www.amd.com/en/support/download/drivers.html'
  const installRunning = effectiveInstall?.status === 'running'
  const installPercent = Math.round((effectiveInstall?.progress || 0) * 100)
  const showFlashRow = Boolean(flashStatus?.available || flashExperimental)
  const dsVoicebankItems = dsCatalog.filter(item => item.category === 'diffsinger_voicebank')
  const dsVocoderById = new Map(dsCatalog.filter(item => item.category === 'diffsinger_vocoder').map(item => [item.id, item]))
  const pairedVocoderIds = new Set(dsVoicebankItems.map(item => item.recommended_vocoder_id).filter(Boolean) as string[])
  const standaloneVocoders = dsCatalog.filter(item => item.category === 'diffsinger_vocoder' && !pairedVocoderIds.has(item.id))

  return (
    <section id="inspector-system" className="side-section sys-diag-panel">
      <div className="panel-title sys-diag-title-row">
        <span>{t('Setup & Diagnostics')}</span>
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

      {/* Section 1: General Preferences (Compact Unified Card) */}
      <div className="sys-diag-group-heading">{t('General Preferences')}</div>

      <div className="sys-diag-card sys-pref-unified-card">
        <div className="sys-pref-row">
          <strong>{t('UI scale')}</strong>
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
            <span className="sys-diag-status-chip is-info mono" data-testid="ui-zoom-percent">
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

        <div className="sys-pref-row">
          <div className="sys-pref-label-stack">
            <strong>{t('China mirror acceleration')}</strong>
          </div>
          <DawCheckbox
            className="sys-install-mirror-toggle"
            ariaLabel={t('Use China download mirror')}
            checked={useChinaMirror}
            disabled={installRunning}
            onChange={handleToggleChinaMirror}
          />
        </div>

        {updateState && (
          <div className="sys-pref-row">
            <div className="sys-pref-label-stack">
              <strong>{t('Automatic update checks')}</strong>
            </div>
            <DawCheckbox
              ariaLabel={t('Automatic update checks')}
              checked={updateState.auto_check !== false}
              onChange={checked => void handleToggleAutoCheck(checked)}
            />
          </div>
        )}

        {updateState && (() => {
          const dl = updateState.download
          const dlStatus = dl?.status || 'idle'
          const latestVer = updateState.latest_version || updateState.tag_name || dl?.version || ''
          const dlPct = dl && dl.total_bytes > 0
            ? Math.min(100, Math.round((dl.downloaded_bytes / dl.total_bytes) * 100))
            : 0
          const safeHtmlUrl = updateState.html_url && /^https:\/\//i.test(updateState.html_url.trim())
            ? updateState.html_url.trim()
            : null
          const isUpdateAvailable = updateState.status === 'update_available' || dlStatus !== 'idle'
          const updateActionLabel = dlStatus === 'ready'
            ? t('Restart and install')
            : dlStatus === 'probing' || dlStatus === 'downloading' || dlStatus === 'verifying'
              ? t('View progress')
              : dlStatus === 'paused'
                ? t('Continue download')
                : dlStatus === 'error'
                  ? t('View details')
                  : t('Update now')
          const showRecheckIcon = isUpdateAvailable && (dlStatus === 'idle' || dlStatus === 'error')

          return (
            <div className="sys-pref-row sys-update-card" aria-live="polite">
              <span className="sys-pref-version-wrap">
                <strong>{t('BDF Studio {version}', { version: updateState.current_version })}</strong>
                {updateError ? (
                  <span className="sys-update-status is-warn">{formatRuntimeMessage(updateError, locale)}</span>
                ) : updateState.status === 'checking' && dlStatus === 'idle' ? (
                  <span className="sys-diag-muted">{t('Checking for updates…')}</span>
                ) : updateState.status === 'current' && dlStatus === 'idle' ? (
                  <span className="sys-diag-muted">{t('You are up to date')}</span>
                ) : updateState.status === 'unavailable' && dlStatus === 'idle' ? (
                  <span className="sys-diag-muted">
                    {updateState.error ? formatRuntimeMessage(updateState.error, locale) : t('Update check unavailable offline')}
                  </span>
                ) : isUpdateAvailable ? (
                  dlStatus === 'ready' ? (
                    <span className="sys-update-status is-ready">
                      {t('{version} is ready to install', { version: latestVer })}
                    </span>
                  ) : dlStatus === 'probing' ? (
                    <span className="sys-update-status is-active">{t('Selecting fastest download source')}</span>
                  ) : dlStatus === 'downloading' ? (
                    <span className="sys-update-status is-active">
                      {t('Downloading {version} {percent}%', { version: latestVer, percent: dlPct })}
                    </span>
                  ) : dlStatus === 'paused' ? (
                    <span className="sys-update-status is-warn">
                      {t('Paused {percent}%', { percent: dlPct })}
                    </span>
                  ) : dlStatus === 'verifying' ? (
                    <span className="sys-update-status is-active">{t('Verifying installer integrity')}</span>
                  ) : dlStatus === 'error' ? (
                    <span className="sys-update-status is-warn">
                      {dl?.error_code === 'checksum_mismatch'
                        ? t('Installer verification failed')
                        : dl?.error_code === 'insufficient_disk_space'
                          ? t('Insufficient disk space')
                          : dl?.error_code === 'io_error'
                            ? t('Failed to save installer file')
                            : t('Download interrupted')}
                    </span>
                  ) : (
                    <span className="sys-update-status is-available">
                      {t('Version {version} is available', { version: latestVer })}
                    </span>
                  )
                ) : null}
              </span>
              <div className="sys-update-actions">
                {isUpdateAvailable ? (
                  <>
                    {showRecheckIcon && (
                      <button
                        type="button"
                        className="sys-update-check-btn is-icon-only"
                        title={t('Check again')}
                        aria-label={t('Check again')}
                        onClick={() => void runUpdateCheck(true)}
                      >
                        <RefreshCw size={12} aria-hidden="true" />
                      </button>
                    )}
                    {props.onOpenUpdateModal ? (
                      <button
                        type="button"
                        className="sys-update-primary-btn"
                        data-testid="sys-update-primary-btn"
                        onClick={() => props.onOpenUpdateModal?.(updateState)}
                      >
                        {updateActionLabel}
                      </button>
                    ) : dlStatus === 'idle' && safeHtmlUrl ? (
                      <a
                        className="sys-update-primary-btn"
                        data-testid="sys-update-primary-btn"
                        href={safeHtmlUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {t('Open download page')}
                      </a>
                    ) : null}
                  </>
                ) : (
                  <button
                    type="button"
                    className="sys-update-check-btn"
                    disabled={updateState.status === 'checking'}
                    onClick={() => void runUpdateCheck(true)}
                  >
                    {updateState.status === 'idle' || updateState.status === 'checking' ? t('Check for updates') : t('Check again')}
                  </button>
                )}
              </div>
            </div>
          )
        })()}
      </div>

      {/* Section 2: Models & Diagnostics (PD-25) */}
      <div className="sys-diag-group-heading">{t('Models & Diagnostics')}</div>

      <div className={isLegacyNonComputeGpu && dmlAccelerated ? 'sys-diag-card sys-legacy-gpu-card' : 'sys-install-card'}>
        {isLegacyNonComputeGpu ? (
          dmlAccelerated ? (
            <>
              <div className="sys-install-head">
                <strong>{t('AI Engines')}</strong>
                <span className="sys-diag-status-chip is-ready">{t('DiffSinger Accelerated')}</span>
              </div>
              <div className="sys-diag-sub">
                {t('Current GPU supports DiffSinger acceleration; SoulX-Singer and ACE-Step 1.5 are not supported.')}
              </div>
            </>
          ) : (
            <>
              <div className="sys-install-head">
                <strong>{t('AI Engines')}</strong>
              </div>
              <div className="sys-install-actions">
                <button
                  type="button"
                  className="sys-install-btn is-primary"
                  disabled={installRunning || startingProfile !== null}
                  onClick={() => void startInstall('directml')}
                >
                  <Download size={12} aria-hidden="true" />
                  <span>{t('Enable DiffSinger GPU Acceleration')}</span>
                </button>
              </div>
              <div className="sys-diag-sub">{t('SoulX-Singer and ACE-Step 1.5 are not supported on this GPU.')}</div>
            </>
          )
        ) : (
          <>
            <div className="sys-install-head">
              <strong>{t('One-Click AI Engine Installer')}</strong>
              {engineNeedsUpgrade ? (
                <span className="sys-diag-status-chip is-partial">{t('Engine Update Pending')}</span>
              ) : vocalReady && musicReady ? (
                <span className="sys-diag-status-chip is-ready">{t('Full Suite Ready')}</span>
              ) : vocalReady ? (
                <span className="sys-diag-status-chip is-ready">{t('Engine Ready')}</span>
              ) : null}
            </div>
            {isAmdDriverOutdated && (
              <div className="sys-driver-warn-bar" role="status">
                <span>
                  {t('AMD driver {version} is outdated; update to {min}+ first', {
                    version: data?.gpu?.driver_version || '',
                    min: data?.gpu?.min_driver_version || '26.2.2',
                  })}
                </span>
                <a
                  className="sys-driver-warn-link"
                  href={amdDriverUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {t('Download driver')}
                </a>
              </div>
            )}
            <div className="sys-install-actions">
              <button
                type="button"
                className="sys-install-btn is-primary"
                disabled={installRunning || startingProfile !== null || isAmdDriverOutdated}
                onClick={() => void startInstall(engineNeedsUpgrade ? upgradeTargetProfile : 'vocal')}
              >
                <Download size={12} aria-hidden="true" />
                <span>{engineNeedsUpgrade ? t('Update AI Engine Environment') : t('Install Vocal Engine (Fast)')}</span>
                <small>
                  {engineNeedsUpgrade
                    ? t('Updates dependencies only; keeps existing models')
                    : t('DiffSinger / SoulX vocal runtime')}
                </small>
              </button>
              {showFullSuiteButton && (
                <button
                  type="button"
                  className="sys-install-btn"
                  disabled={installRunning || startingProfile !== null || isAmdDriverOutdated}
                  onClick={() => void startInstall('full')}
                >
                  <Download size={12} aria-hidden="true" />
                  <span>{t('Install Full AI Suite')}</span>
                  <small>{t('Vocal + ACE-Step 1.5 music (~12 GB+)')}</small>
                </button>
              )}
            </div>
          </>
        )}

        {showEngineDirControls && engineEnv && (
          <>
            <div className="sys-engine-dir-divider" />
            <div className="sys-engine-dir-field">
              <div className="sys-engine-dir-top">
                <label htmlFor="bdf-engine-ai-root">{t('Models & Dependencies Folder')}</label>
                <button
                  type="button"
                  className="sys-engine-link-btn"
                  disabled={engineDirBusy || !engineEnv.ai_root}
                  onClick={() => void openEngineFolder(engineEnv.ai_root)}
                >
                  {t('Open Folder')}
                </button>
              </div>
              <div className="sys-engine-dir-row">
                <input id="bdf-engine-ai-root" type="text" readOnly value={engineEnv.ai_root} />
                <button
                  type="button"
                  className="sys-engine-dir-btn"
                  disabled={engineDirBusy || installRunning}
                  onClick={() => void chooseEngineRootFolder()}
                >
                  {t('Choose Folder')}
                </button>
              </div>
              {engineEnv.previous_ai_root_has_files && engineEnv.previous_ai_root && (
                <div className="sys-engine-move-notice" role="status">
                  <span>{t('No models or dependencies found in the new folder. Move files from the previous folder or reinstall.')}</span>
                  <button
                    type="button"
                    className="sys-engine-link-btn"
                    onClick={() => void openEngineFolder(engineEnv.previous_ai_root)}
                  >
                    {t('Open Previous Folder')}
                  </button>
                </div>
              )}
              {engineDirError && <div className="error-banner">{engineDirError}</div>}
              <div className="sys-engine-dir-footer">
                <button
                  type="button"
                  className="sys-engine-link-btn"
                  disabled={engineDirBusy || installRunning || engineEnv.is_default_ai_root}
                  onClick={() => void resetEngineRootFolder()}
                >
                  {t('Reset Default')}
                </button>
              </div>
            </div>
          </>
        )}

        {installActionError && (
          <div className="error-banner">{t('Failed to start installation: {error}', { error: installActionError })}</div>
        )}

        {installRunning && effectiveInstall && (
          <div className="sys-install-progress-box">
            <div className="sys-install-progress-row">
              <span>{effectiveInstall.stage || t('Starting installation…')}</span>
              <strong className="mono">{installPercent}%</strong>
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
                {t('Please restart BDF Studio before first render so GPU drivers load cleanly.')}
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

          <div className="sys-diag-card sys-hw-unified-card">
            <div className="sys-hw-row">
              <div className="sys-hw-head">
                <span className="sys-diag-model-name">
                  <span
                    className={`sys-diag-dot ${
                      data.gpu.status === 'ok' || (isLegacyNonComputeGpu && dmlAccelerated)
                        ? 'is-ok'
                        : data.gpu.status === 'warning'
                          ? 'is-warn'
                          : 'is-muted'
                    }`}
                    aria-hidden="true"
                  />
                  <strong>{t('GPU')}</strong>
                </span>
                <span
                  className={`sys-diag-status-chip ${data.gpu.status === 'ok' ? 'is-ready' : data.gpu.status === 'warning' ? 'is-partial' : 'is-muted'}`}
                  title={isLegacyNonComputeGpu ? t('Supports DiffSinger acceleration; SoulX-Singer and ACE-Step 1.5 are not supported on this GPU') : undefined}
                >
                  {data.gpu.status === 'ok'
                    ? t('Ready')
                    : isAmdDriverOutdated
                      ? t('Update driver')
                      : data.gpu.status === 'warning'
                        ? t('Partial')
                        : t('CPU')}
                </span>
              </div>
              <div className="sys-diag-tags">
                {data.gpu.name ? (
                  <>
                    <span className="sys-diag-tag is-neutral">{data.gpu.name}</span>
                    {data.gpu.total_gb !== null && data.gpu.free_gb !== null && (
                      <span className="sys-diag-tag is-neutral mono">
                        {t('Free {free} / {total} GB', {
                          free: (data.gpu.free_gb ?? 0).toFixed(1),
                          total: (data.gpu.total_gb ?? 0).toFixed(1),
                        })}
                      </span>
                    )}
                  </>
                ) : (
                  <span className="sys-diag-tag is-neutral">{t('No GPU detected (CPU mode)')}</span>
                )}
              </div>
            </div>

            <div className="sys-hw-row">
              <div className="sys-hw-head">
                <span className="sys-diag-model-name">
                  <span className={`sys-diag-dot ${data.ffmpeg.status === 'ok' ? 'is-ok' : data.ffmpeg.status === 'warning' ? 'is-warn' : 'is-err'}`} aria-hidden="true" />
                  <strong>{t('FFmpeg')}</strong>
                </span>
                <span className={`sys-diag-status-chip ${data.ffmpeg.status === 'ok' ? 'is-ready' : data.ffmpeg.status === 'warning' ? 'is-partial' : 'is-missing'}`}>
                  {data.ffmpeg.ffmpeg_path && data.ffmpeg.ffprobe_path
                    ? data.ffmpeg.status === 'ok'
                      ? t('Ready')
                      : t('Partial')
                    : t('Not installed')}
                </span>
              </div>
              <div className="sys-diag-tags">
                <span className={`sys-diag-tag ${data.ffmpeg.has_rubberband ? 'is-ok' : 'is-err'}`}>librubberband</span>
              </div>
            </div>

            <div className="sys-hw-row">
              <div className="sys-hw-head">
                <span className="sys-diag-model-name">
                  <span className={`sys-diag-dot ${data.memory.status === 'ok' ? 'is-ok' : data.memory.status === 'warning' ? 'is-warn' : 'is-muted'}`} aria-hidden="true" />
                  <strong>{t('Memory')}</strong>
                </span>
                <span className={`sys-diag-status-chip ${data.memory.status === 'ok' ? 'is-ready' : data.memory.status === 'warning' ? 'is-partial' : 'is-muted'}`}>
                  {data.memory.status === 'ok' ? t('Ready') : t('Partial')}
                </span>
              </div>
              <div className="sys-diag-tags">
                <span className="sys-diag-tag is-neutral mono">
                  {data.memory.physical_total_gb !== null
                    ? t('Physical {gb} GB', { gb: data.memory.physical_total_gb.toFixed(1) })
                    : '-'}
                </span>
                {data.memory.is_windows && data.memory.pagefile_headroom_gb !== null && (
                  <span className="sys-diag-tag is-neutral mono">
                    {t('Virtual {gb} GB', { gb: data.memory.pagefile_headroom_gb.toFixed(1) })}
                  </span>
                )}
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
                  {model.id === 'soulx_singer' && (
                    <div className="sys-diag-sub">{t('Optional engine for zero-shot voice cloning and SVC conversion')}</div>
                  )}
                  {model.installed_voices && model.installed_voices.length > 0 && (
                    <div className="sys-diag-sub">
                      {t('{count} cached voices', { count: model.installed_voices.length })}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className="sys-diag-section">
            <div className="sys-diag-section-title">
              <Zap size={12} aria-hidden="true" />
              <span>{t('Open DiffSinger Voicebanks')}</span>
            </div>
            <div className="sys-diag-model-list">
              <div className="sys-diag-model-row">
                <div className="sys-diag-model-top">
                  <span className="sys-diag-model-name">
                    <span className={`sys-diag-dot ${diffsingerReady ? 'is-ok' : 'is-warn'}`} aria-hidden="true" />
                    {t('DiffSinger (ONNX) Default Engine')}
                  </span>
                  <span className={`sys-diag-status-chip ${diffsingerReady ? 'is-ready' : 'is-muted'}`}>
                    {diffsingerReady ? t('Ready') : t('Install Voicebank')}
                  </span>
                </div>
                <div className="sys-diag-sub">
                  {diffsingerReady
                    ? t('{banks} voicebank(s), {vocoders} vocoder(s) ready', {
                        banks: data.diffsinger?.voicebanks_count ?? 0,
                        vocoders: data.diffsinger?.vocoders_count ?? 0,
                      })
                    : t('Recommended default vocal engine. One-click install a voicebank and paired vocoder below.')}
                </div>
              </div>
              {dsError && <div className="error-banner">{dsError}</div>}
              {dsVoicebankItems.map(item => {
                const running = dsBusyIds.includes(item.id) || item.job?.state === 'downloading' || item.job?.state === 'verifying' || item.job?.state === 'installing' || item.job?.state === 'queued'
                const mb = Math.max(1, Math.round(item.size_bytes / (1024 * 1024)))
                const displayName = locale === 'zh-CN' ? item.name_zh : item.name
                const pairedVocoder = item.recommended_vocoder_id ? dsVocoderById.get(item.recommended_vocoder_id) : undefined
                const vocRunning = pairedVocoder && (dsBusyIds.includes(pairedVocoder.id) || isActiveCatalogJobState(pairedVocoder.job?.state))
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
                            title={pairedVocoder ? t('Installs voicebank and paired vocoder automatically') : t('One-Click Install')}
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
                      <span className="sys-catalog-meta-pill mono">{mb} MB</span>
                      <span className="sys-catalog-meta-pill" title={item.license}>{shortLicenseBadge(item.license, locale)}</span>
                    </div>
                    {pairedVocoder && (
                      <div className="sys-catalog-paired-vocoder">
                        <span className="sys-catalog-paired-label">
                          {t('Paired vocoder')}: {locale === 'zh-CN' ? pairedVocoder.name_zh : pairedVocoder.name}
                        </span>
                        {pairedVocoder.installed ? (
                          <span className="sys-diag-status-chip is-ready">{t('Installed')}</span>
                        ) : (
                          <button
                            type="button"
                            className="sys-diag-copy-btn sys-catalog-install-btn"
                            data-catalog-install-id={pairedVocoder.id}
                            disabled={Boolean(vocRunning || running)}
                            onClick={() => void handleInstallDiffSinger(pairedVocoder.id)}
                          >
                            {vocRunning ? `${Math.round((pairedVocoder.job?.progress ?? 0) * 100)}%` : t('Install')}
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
              {standaloneVocoders.map(voc => {
                const running = dsBusyIds.includes(voc.id) || isActiveCatalogJobState(voc.job?.state)
                const mb = Math.max(1, Math.round(voc.size_bytes / (1024 * 1024)))
                const displayName = locale === 'zh-CN' ? voc.name_zh : voc.name
                return (
                  <div key={voc.id} className="sys-diag-model-row sys-catalog-row">
                    <div className="sys-diag-model-top">
                      <span className="sys-diag-model-name" title={displayName}>{displayName}</span>
                      <div className="sys-diag-inline-actions">
                        {voc.installed ? (
                          <span className="sys-diag-status-chip is-ready">{t('Installed')}</span>
                        ) : (
                          <button
                            type="button"
                            className="sys-diag-copy-btn sys-catalog-install-btn"
                            data-catalog-install-id={voc.id}
                            disabled={running}
                            onClick={() => void handleInstallDiffSinger(voc.id)}
                          >
                            {running ? `${Math.round((voc.job?.progress ?? 0) * 100)}%` : t('Install')}
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="sys-diag-sub">{locale === 'zh-CN' ? (voc.notes_zh || voc.notes) : voc.notes}</div>
                    <div className="sys-catalog-meta">
                      <span className="sys-catalog-meta-pill mono">{mb} MB</span>
                      <span className="sys-catalog-meta-pill" title={voc.license}>{shortLicenseBadge(voc.license, locale)}</span>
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
                  <span className={`sys-diag-status-chip ${soundfontsInfo?.fluidsynth?.available ? 'is-ready' : 'is-muted'}`}>
                    {soundfontsInfo?.fluidsynth?.available ? t('Ready') : t('Install SF2')}
                  </span>
                </div>
                <div className="sys-diag-sub">
                  {soundfontsInfo?.fluidsynth?.soundfont_path
                    ? t('SoundFont loaded')
                    : t('Install an open GM SoundFont (.sf2) below for richer piano, guitar, and orchestral playback.')}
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
                      <span className="sys-catalog-meta-pill mono">{mb} MB</span>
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
              {showFlashRow && (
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
                      ? t('Local Flash service connected')
                      : t('Local Flash service is not running')}
                  </div>
                </div>
              )}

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
                    ? soulxWorker.alive
                      ? t('Warm worker active ({hits}/{renders} cached hits)', { hits: soulxWorker.warm_hits, renders: soulxWorker.renders_completed })
                      : t('Loaded on demand when using SoulX-Singer')
                    : t('Checking worker status…')}
                </div>
              </div>
            </div>
          </div>

          {data.warnings.length > 0 && (
            <div className="sys-diag-section">
              <div className="sys-diag-section-title">
                <AlertTriangle size={12} aria-hidden="true" />
                <span>{t('Notices')}</span>
              </div>
              <div className="sys-diag-notice-box">
                <ul className="sys-diag-warnings">
                  {data.warnings.map((warning, idx) => {
                    const modelMatch = warning.match(/^Model checkpoints not ready for:\s*(.+?)\.\s*Local authoring works, but real neural synthesis requires running bootstrap_models\.py\.$/)
                    if (modelMatch) {
                      return (
                        <li key={idx}>
                          <span>{t('Some AI engines are not installed yet ({models}). Install them with the one-click buttons above.', { models: modelMatch[1] })}</span>
                        </li>
                      )
                    }
                    const pagefileMatch = warning.match(/^Windows pagefile headroom is\s*([0-9.]+)\s*GB \(< 8 GB\); enable a system-managed pagefile to prevent os error 1455 \/ (?:CUDA|GPU) commit OOM\.$/)
                    if (pagefileMatch) {
                      return <li key={idx}>{t('Windows virtual memory headroom is low ({gb} GB). Enable system-managed pagefile to avoid GPU out-of-memory errors.', { gb: pagefileMatch[1] })}</li>
                    }
                    return <li key={idx}>{t(warning)}</li>
                  })}
                </ul>
                {!vocalReady && !isLegacyNonComputeGpu && !isAmdDriverOutdated && (
                  <button
                    type="button"
                    className="sys-diag-copy-btn sys-notice-install-btn"
                    disabled={installRunning || startingProfile !== null}
                    onClick={() => void startInstall('vocal')}
                  >
                    {t('Install Vocal Engine')}
                  </button>
                )}
              </div>
            </div>
          )}

          <DawDisclosure
            className="sys-diag-section sys-diag-details"
            summaryClassName="sys-diag-row-btn"
            summary={<><Cpu size={13} aria-hidden="true" /><span>{t('Technical details & runtime logs')}</span></>}
          >
            <div className="sys-tech-details-body">
              <div className="sys-tech-kv-list">
                <div><span>{t('Platform')}</span><span className="mono">{data.platform.system} ({data.platform.machine}) / Python {data.platform.python_version}</span></div>
                {data.gpu.driver_version && (
                  <div><span>{t('GPU driver')}</span><span className="mono">{data.gpu.driver_version}</span></div>
                )}
                <div>
                  <span>{t('Torch')}</span>
                  <span className="mono">
                    {data.gpu.torch_installed
                      ? `${data.gpu.torch_version || 'ok'}${
                          data.gpu.torch_hip_version
                            ? ` (ROCm ${data.gpu.torch_hip_version})`
                            : data.gpu.torch_cuda_version
                              ? ` (CUDA ${data.gpu.torch_cuda_version})`
                              : ' (CPU)'
                        }`
                      : t('Not installed')}
                  </span>
                </div>
                {data.diffsinger?.active_backend && (
                  <div>
                    <span>{t('DiffSinger runtime')}</span>
                    <span className="mono">
                      {data.diffsinger.active_backend === 'directml'
                        ? 'DirectML'
                        : data.diffsinger.active_backend.toUpperCase()}
                    </span>
                  </div>
                )}
                {soulxWorker && <div><span>{t('Worker PID')}</span><span className="mono">{soulxWorker.pid ?? '—'} (idle {Math.round(soulxWorker.idle_timeout_s || 0)}s)</span></div>}
                {soundfontsInfo?.fluidsynth?.soundfont_path && <div><span>{t('Active SoundFont')}</span><span className="mono">{soundfontsInfo.fluidsynth.soundfont_path}</span></div>}
                {data.models.filter(m => m.missing.length > 0).map(m => (
                  <div key={m.id}><span>{t(m.name)}</span><span className="mono">{t('Missing: {items}', { items: m.missing.join(', ') })}</span></div>
                ))}
              </div>
              <DawCheckbox
                className="sys-flash-exp-toggle"
                checked={flashExperimental}
                onChange={handleToggleFlashExperimental}
                label={t('Show ACE Music Flash experimental entry')}
              />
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
                {runtimeLog?.path && <div className="sys-log-path mono">{runtimeLog.path}</div>}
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
            </div>
          </DawDisclosure>

          <DawDisclosure
            className="sys-diag-section sys-diag-details"
            summaryClassName="sys-diag-row-btn"
            summary={<><Terminal size={13} aria-hidden="true" /><span>{t('Advanced Setup & Mirror Commands')}</span></>}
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
            summaryClassName="sys-diag-row-btn"
            summary={<><FileText size={13} aria-hidden="true" /><span>{t('Open-Source Engines & Licenses')}</span></>}
          >
            <div className="sys-diag-cmd-list">
              <div className="sys-diag-cmd-card">
                <div className="sys-diag-cmd-head">
                  <span>{t('Vocal, Music, MIDI & Desktop Attribution')}</span>
                </div>
                <div className="sys-diag-sub">
                  {t('SoulX-Singer (Apache-2.0), VocalSet (CC BY 4.0), OpenUtau & DiffSinger ONNX / NSF-HiFiGAN (MIT), CHiAKi DiffSinger, Qixuan v2.7.0, Keiro Revenant, Nishiren DS, CHiAKi Vocoder (Apache-2.0), OpenVPI NSF-HiFiGAN (CC BY-NC-SA 4.0), ACE-Step 1.5 & ACE Music v1 Flash (Apache-2.0), MIDI-DDSP (Apache-2.0), FluidSynth (LGPL-2.1), GeneralUser GS / FluidR3_GM, Demucs (MIT), ONNX Runtime & Tauri v2.')}
                </div>
              </div>
            </div>
          </DawDisclosure>
        </>
      )}
    </section>
  )
}
