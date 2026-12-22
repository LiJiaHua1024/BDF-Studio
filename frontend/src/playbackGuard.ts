export interface ResumableAudioContextLike {
  readonly state: string
  resume(): Promise<void>
}

export function withPlaybackTimeout<T>(
  promise: Promise<T>,
  timeoutMs: number,
  message: string,
  onTimeout?: () => void,
): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | null = null
  const timeoutPromise = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      timer = null
      try {
        onTimeout?.()
      } catch {
        // Ignore cleanup errors during timeout abort.
      }
      reject(new Error(message))
    }, timeoutMs)
  })
  return Promise.race([promise, timeoutPromise]).finally(() => {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  })
}

export function isPlaybackStartStale(
  starting: boolean | undefined,
  startingSince: number | undefined,
  nowMs: number,
  staleThresholdMs = 4000,
): boolean {
  if (!starting) return false
  if (typeof startingSince !== 'number' || !Number.isFinite(startingSince) || startingSince <= 0) {
    return true
  }
  return nowMs - startingSince >= staleThresholdMs
}

export async function ensureRunningContextWithRebuild<TCtx extends ResumableAudioContextLike>(options: {
  acquire: () => TCtx
  ensureRunning: (ctx: TCtx, timeoutMs: number) => Promise<boolean>
  resetContext: () => void
  firstAttemptTimeoutMs?: number
  rebuildAttemptTimeoutMs?: number
}): Promise<TCtx | null> {
  const firstTimeout = options.firstAttemptTimeoutMs ?? 1500
  const rebuildTimeout = options.rebuildAttemptTimeoutMs ?? 2000

  let firstCtx: TCtx | null = null
  try {
    firstCtx = options.acquire()
    if (await options.ensureRunning(firstCtx, firstTimeout)) {
      return firstCtx
    }
  } catch {
    // Fall through to rebuild a fresh AudioContext.
  }

  // First context failed to resume (e.g. wedged WASAPI session after abrupt close);
  // close & discard it, then rebuild once inside the active user gesture.
  try {
    options.resetContext()
  } catch {
    // Best-effort cleanup before creating a fresh context.
  }

  try {
    const freshCtx = options.acquire()
    if (await options.ensureRunning(freshCtx, rebuildTimeout)) {
      return freshCtx
    }
  } catch {
    // Fall through to final cleanup.
  }

  // Never leave a wedged AudioContext cached for the next Play click.
  try {
    options.resetContext()
  } catch {
    // Ignore cleanup errors.
  }
  return null
}
