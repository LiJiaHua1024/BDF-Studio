import { useSyncExternalStore } from 'react'
import { shortcutVersion, subscribeShortcuts } from './shortcuts'

export function useShortcutVersion() {
  return useSyncExternalStore(subscribeShortcuts, shortcutVersion, shortcutVersion)
}
