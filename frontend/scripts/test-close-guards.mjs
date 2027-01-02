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
    /const saveProjectAndExitDesktop = useCallback\(async \(\) => \{[\s\S]{0,600}if \(transactionBase\.current !== null\) \{\s*endTransactionRef\.current\(\)\s*\}\s*const current = projectRef\.current/,
  )
})
