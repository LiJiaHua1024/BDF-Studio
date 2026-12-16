/**
 * Safely read text from the browser system clipboard without letting
 * unpermitted or headless permission prompts hang paste operations forever.
 */
export async function readSystemClipboardTextSafe(timeoutMs = 150): Promise<string | null> {
  if (typeof navigator === 'undefined' || !navigator.clipboard?.readText) return null
  try {
    if (navigator.permissions?.query) {
      const status = await Promise.race([
        navigator.permissions.query({ name: 'clipboard-read' as PermissionName }).catch(() => null),
        new Promise<null>(resolve => setTimeout(() => resolve(null), 50)),
      ])
      if (status?.state === 'denied') return null
    }
  } catch {
    // Some WebViews omit clipboard-read from the Permissions API; continue to bounded readText.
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
