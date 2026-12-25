import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import { createRequire, Module } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(__dirname, '..')
const srcDir = path.join(frontendDir, 'src')
const require = createRequire(import.meta.url)
const frontendNodeModules = path.join(frontendDir, 'node_modules')
process.env.NODE_PATH = process.env.NODE_PATH
  ? `${frontendNodeModules}${path.delimiter}${process.env.NODE_PATH}`
  : frontendNodeModules
Module._initPaths()

const outDir = fs.mkdtempSync(path.join(tmpdir(), 'bdf-studio-stage-a5-'))
execFileSync(process.execPath, [
  path.join(frontendDir, 'node_modules', 'typescript', 'bin', 'tsc'),
  'src/i18n/index.tsx',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--jsx', 'react-jsx',
  '--esModuleInterop',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })

const i18n = require(path.join(outDir, 'i18n', 'index.js'))

test.after(() => {
  try { fs.rmSync(outDir, { recursive: true, force: true }) } catch {}
})

test('i18n formatRuntimeMessage redacts path+query token combinations without trailing double brackets', () => {
  const cases = [
    {
      raw: 'C:\\Users\\qa\\synth.py?token=TOK123 Bearer SEC456',
      expectedEn: '[local-path]?token=[REDACTED] Bearer [REDACTED]',
      forbidden: ['TOK123', 'SEC456', 'synth.py', 'C:\\Users', ']]'],
    },
    {
      raw: '/Users/qa/synth.py?token=TOK123&api_key=KEY789 Bearer SEC456',
      expectedEn: '[local-path]?token=[REDACTED]&api_key=[REDACTED] Bearer [REDACTED]',
      forbidden: ['TOK123', 'KEY789', 'SEC456', '/Users/qa', ']]'],
    },
    {
      raw: 'http://127.0.0.1:18901/api/files?path=C:\\Users\\qa\\synth.py&token=TOK123',
      expectedEn: 'http://127.0.0.1:18901/api/files?path=[local-path]&token=[REDACTED]',
      forbidden: ['TOK123', 'synth.py', 'C:\\Users', ']]'],
    },
    {
      raw: 'C:\\Users\\qa\\dir\\token=TOK123 Bearer SEC456',
      expectedEn: '[local-path] Bearer [REDACTED]',
      forbidden: ['TOK123', 'SEC456', 'C:\\Users', ']]'],
    },
    {
      raw: 'Authorization: Bearer SEC456 X-BDF-Studio-Desktop-Token: DTOK999 token=TOK123',
      expectedEn: 'Authorization: Bearer [REDACTED] X-BDF-Studio-Desktop-Token: [REDACTED] token=[REDACTED]',
      forbidden: ['SEC456', 'DTOK999', 'TOK123', ']]'],
    },
  ]

  for (const item of cases) {
    const outEn = i18n.formatRuntimeMessage(item.raw, 'en')
    const outZh = i18n.formatRuntimeMessage(item.raw, 'zh-CN')
    assert.equal(outEn, item.expectedEn)
    assert.equal(outEn.includes(']]'), false, `double bracket in EN: ${outEn}`)
    assert.equal(outZh.includes(']]'), false, `double bracket in ZH: ${outZh}`)
    assert.equal(i18n.formatRuntimeMessage(outEn, 'en'), outEn, 'redaction must be idempotent')
    for (const secret of item.forbidden) {
      assert.equal(outEn.includes(secret), false, `EN leaked ${secret}: ${outEn}`)
      assert.equal(outZh.includes(secret), false, `ZH leaked ${secret}: ${outZh}`)
    }
  }
})

test('XG-01: drag transactions suspend autosave, defer SSE, keep uncommitted sigs off map, and bind DawKnob window listeners once', () => {
  const appSrc = fs.readFileSync(path.join(srcDir, 'App.tsx'), 'utf8')
  const autoSrc = fs.readFileSync(path.join(srcDir, 'components/AutomationLane.tsx'), 'utf8')
  const knobSrc = fs.readFileSync(path.join(srcDir, 'components/daw/DawKnob.tsx'), 'utf8')

  assert.match(appSrc, /if \(transactionBase\.current !== null\) \{\s*deferredSaveAfterTxRef\.current = true\s*return\s*\}/)
  assert.match(appSrc, /const deferTxSave = transient && transactionBase\.current !== null/)
  assert.match(appSrc, /transactionLocalMutationRef\.current = transactionBase\.current !== null/)
  assert.match(autoSrc, /globalDragPendingCommitRef/)
  assert.match(autoSrc, /expectedGlobalLaneSigRef\.current = globalDragStartSigRef\.current/)
  assert.match(knobSrc, /window\.addEventListener\('keydown', onWindowKeyDown, true\)[\s\S]{0,260}\}, \[\]\)/)
})

test('NOTE-06 & XG-04: CSS zoom preserves 3-column mixer-open grid and <=959px drawer clears clip editor with CSS hygiene intact', () => {
  const v2Css = fs.readFileSync(path.join(srcDir, 'styles/v2-studio.css'), 'utf8')
  assert.match(v2Css, /html\[data-zoom-w~="1180"\] \.workspace-grid:not\(\.mixer-open\)/)
  assert.match(v2Css, /html\[data-zoom-w~="1180"\] \.workspace-grid\.mixer-open\s*\{\s*grid-template-columns: 68px 248px minmax\(0, 1fr\);/)
  assert.match(v2Css, /html\[data-zoom-w~="980"\] \.workspace-grid\.mixer-open\s*\{\s*grid-template-columns: 68px 204px minmax\(0, 1fr\);/)
  assert.match(v2Css, /@media \(max-width: 959px\)[\s\S]*?\.workspace-grid\[data-studio-drawer="open"\]\s*\{\s*padding-right: 260px;/)
  assert.match(v2Css, /@media \(max-width: 780px\)[\s\S]*?\.workspace-grid\[data-studio-drawer="open"\]\s*\{\s*padding-right: 220px;/)
  assert.equal(v2Css.includes('!important'), false, 'v2-studio.css must contain zero !important declarations')
})
