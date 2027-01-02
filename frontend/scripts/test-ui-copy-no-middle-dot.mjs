import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const frontendDir = join(__dirname, '..')
const repoRoot = join(frontendDir, '..')
const zhCnDir = join(frontendDir, 'src', 'i18n', 'zhCN')
const splashFile = join(repoRoot, 'src-tauri', 'splash', 'index.html')

const MIDDLE_DOT = '·'

function decodeStringLiteral(raw, quote) {
  let out = ''
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i]
    if (ch !== '\\') {
      out += ch
      continue
    }
    i++
    if (i >= raw.length) break
    const next = raw[i]
    if (next === 'n') out += '\n'
    else if (next === 'r') out += '\r'
    else if (next === 't') out += '\t'
    else if (next === '\\') out += '\\'
    else if (next === quote) out += quote
    else if (next === "'" || next === '"' || next === '`') out += next
    else out += next
  }
  return out
}

// Only the translated value (right side of "key": "value") is user-visible copy;
// the English lookup keys intentionally keep their original punctuation.
const ENTRY_RE = /^\s*(['"])((?:\\.|[^\\])*?)\1\s*:\s*(['"])((?:\\.|[^\\])*?)\3\s*,?\s*$/
const DYNAMIC_TEMPLATE_RE = /=>\s*`([^`]*)`/g

function scanZhCnValues() {
  const hits = []
  let valueCount = 0
  for (const entry of readdirSync(zhCnDir)) {
    if (!entry.endsWith('.ts')) continue
    const filePath = join(zhCnDir, entry)
    const lines = readFileSync(filePath, 'utf8').split('\n')
    lines.forEach((line, index) => {
      const m = ENTRY_RE.exec(line)
      if (m) {
        valueCount++
        const value = decodeStringLiteral(m[4], m[3])
        if (value.includes(MIDDLE_DOT)) hits.push({ file: entry, line: index + 1, value })
        return
      }
      for (const tm of line.matchAll(DYNAMIC_TEMPLATE_RE)) {
        valueCount++
        if (tm[1].includes(MIDDLE_DOT)) hits.push({ file: entry, line: index + 1, value: tm[1] })
      }
    })
  }
  return { hits, valueCount }
}

test('zh-CN translated values never use the middle dot separator', () => {
  const { hits, valueCount } = scanZhCnValues()
  console.log(`[ui-copy] scanned ${valueCount} zh-CN translated values: ${hits.length} middle-dot hits (${MIDDLE_DOT})`)
  for (const hit of hits) console.error(`  MIDDLE-DOT ${hit.file}:${hit.line} -> ${JSON.stringify(hit.value)}`)
  assert.equal(hits.length, 0, `${hits.length} zh-CN translated value(s) still contain the middle dot separator`)
})

test('desktop splash page contains no middle dot separator', () => {
  const html = readFileSync(splashFile, 'utf8')
  const count = html.split(MIDDLE_DOT).length - 1
  console.log(`[ui-copy] splash/index.html middle dot occurrences: ${count}`)
  assert.equal(count, 0, 'src-tauri/splash/index.html must not contain the middle dot separator')
})
