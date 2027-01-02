import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const srcDir = join(__dirname, '..', 'src')

test('desktopHasUnsavedChanges and transaction lifecycle sync desktop dirty state', () => {
  const app = readFileSync(join(srcDir, 'App.tsx'), 'utf-8')
  assert.match(
    app,
    /const desktopHasUnsavedChanges = useCallback\(\(\) => \{[\s\S]*?\|\| transactionBase\.current !== null[\s\S]*?\}, \[\]\)/,
  )
  assert.match(
    app,
    /const beginTransaction = useCallback\([\s\S]*?if \(isTauriDesktop\(\) && transactionBase\.current !== null\) void setDesktopDirtyState\(true\)\s*\}, \[\]\)/,
  )
  assert.match(
    app,
    /const endTransaction = useCallback\([\s\S]*?if \(isTauriDesktop\(\) && !desktopHasUnsavedChanges\(\)\) void setDesktopDirtyState\(false\)\s*\}, \[scheduleSave, rememberUndoSignature, recordServerSnapshot, desktopHasUnsavedChanges\]\)/,
  )
  assert.match(
    app,
    /const cancelTransaction = useCallback\([\s\S]*?if \(isTauriDesktop\(\) && !desktopHasUnsavedChanges\(\)\) void setDesktopDirtyState\(false\)\s*\}, \[scheduleSave, recordServerSnapshot, setProjectRef, desktopHasUnsavedChanges\]\)/,
  )
  assert.match(
    app,
    /const saveProjectAndExitDesktop = useCallback\(async \(\) => \{[\s\S]{0,900}if \(transactionBase\.current !== null\) \{\s*endTransactionRef\.current\(\)\s*\}\s*const current = projectRef\.current/,
  )
})

test('FlashScorePanel reports open dirty drafts to App close guard', () => {
  const flash = readFileSync(join(srcDir, 'components/FlashScorePanel.tsx'), 'utf-8')
  const app = readFileSync(join(srcDir, 'App.tsx'), 'utf-8')
  assert.match(flash, /onDirtyChange\?: \(dirty: boolean\) => void/)
  assert.match(flash, /onDirtyChange\?\.\(props\.open && \(abcDirty \|\| lyricsDirty\)\)/)
  assert.match(flash, /onDirtyChange\?\.\(false\)/)
  assert.match(app, /\|\| flashDraftDirtyRef\.current/)
  assert.match(app, /\[saveState, crossWindowConflict, flashDraftDirty, project\?\.id, desktopHasUnsavedChanges\]/)
  assert.match(app, /onDirtyChange=\{handleFlashDirtyChange\}/)
  assert.match(app, /if \(flashDraftDirtyRef\.current\)/)
  assert.match(app, /disabled=\{closePrompt\.busy \|\| closePrompt\.dirtySubWindows\.length > 0 \|\| flashDraftDirty\}/)
})

test('browser mode warns via beforeunload when unsaved changes exist in main or subwindow', () => {
  const app = readFileSync(join(srcDir, 'App.tsx'), 'utf-8')
  const sub = readFileSync(join(srcDir, 'components/SubWindowApp.tsx'), 'utf-8')
  assert.match(
    app,
    /if \(isTauriDesktop\(\)\) return\s*const warnUnsavedBeforeUnload = \(event: BeforeUnloadEvent\) => \{\s*if \(!desktopHasUnsavedChanges\(\)\) return\s*event\.preventDefault\(\)\s*event\.returnValue = ''\s*\}\s*window\.addEventListener\('beforeunload', warnUnsavedBeforeUnload\)/,
  )
  assert.match(
    sub,
    /if \(isTauriDesktop\(\)\) return\s*const warnUnsavedBeforeUnload = \(event: BeforeUnloadEvent\) => \{\s*if \(!subwindowHasUnsavedChanges\(\)\) return\s*event\.preventDefault\(\)\s*event\.returnValue = ''\s*\}\s*window\.addEventListener\('beforeunload', warnUnsavedBeforeUnload\)/,
  )
})
