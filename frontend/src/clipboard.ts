/**
 * Safely read text from the browser system clipboard without letting
 * unpermitted or headless permission prompts hang paste operations forever.
 */
export async function readSystemClipboardTextSafe(timeoutMs = 150): Promise<string | null> {
  if (typeof navigator === 'undefined' || !navigator.clipboard?.readText) return null
  let permTimerId: ReturnType<typeof setTimeout> | undefined
  try {
    if (navigator.permissions?.query) {
      const status = await Promise.race([
        navigator.permissions.query({ name: 'clipboard-read' as PermissionName }).catch(() => null),
        new Promise<null>(resolve => {
          permTimerId = setTimeout(() => resolve(null), 50)
        }),
      ])
      if (status?.state === 'denied') return null
    }
  } catch {
    // Some WebViews omit clipboard-read from the Permissions API; continue to bounded readText.
  } finally {
    if (permTimerId !== undefined) clearTimeout(permTimerId)
  }
  let timerId: ReturnType<typeof setTimeout> | undefined
  try {
    const readPromise = Promise.resolve()
      .then(() => navigator.clipboard.readText())
      .catch(() => null)
    const timeoutPromise = new Promise<null>(resolve => {
      timerId = setTimeout(() => resolve(null), timeoutMs)
    })
    return await Promise.race([readPromise, timeoutPromise])
  } catch {
    return null
  } finally {
    if (timerId !== undefined) clearTimeout(timerId)
  }
}

const COPYABLE_UI_SELECTOR = [
  'input',
  'textarea',
  '[contenteditable]:not([contenteditable="false"])',
  'pre',
  'code',
  '.sys-install-log',
  '.sys-runtime-log-content',
  '.sys-install-feedback',
  '.error-banner',
  '.job-message',
  '.v2-track-job-status',
  '.bdf-render-alert',
  '.sys-log-path',
  '.sys-diag-warnings',
  '.sys-diag-sub',
  '.sys-install-desc',
  '.sys-install-mirror-note',
  '.add-layer-error',
  '.add-layer-warning',
  '.handoff-error',
  '.latency-calibration-error',
  '.inline-error',
  '.sound-pool-error',
].join(', ')

/** Return true when the user currently has non-empty DOM text highlighted. */
export function hasActiveTextSelection(): boolean {
  if (typeof window === 'undefined' || !window.getSelection) return false
  return Boolean(window.getSelection()?.toString().trim())
}

/** Return true when right-clicking a selectable text region or non-empty selection. */
export function isCopyableContextMenuTarget(target: Element | EventTarget | null): boolean {
  if (hasActiveTextSelection()) return true
  if (!(target instanceof Element)) return false
  return Boolean(target.closest(COPYABLE_UI_SELECTOR))
}

/** Copy text reliably in desktop WebViews and loopback HTTP origins. */
export async function copyTextToClipboard(value: string): Promise<boolean> {
  const text = String(value ?? '')
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Fallback below handles non-secure loopback origins or WebView permissions.
    }
  }
  if (typeof document === 'undefined') return false
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.style.position = 'fixed'
  textarea.style.left = '-9999px'
  document.body.appendChild(textarea)
  textarea.select()
  let copied = false
  try {
    copied = document.execCommand('copy')
  } finally {
    document.body.removeChild(textarea)
  }
  return copied
}
