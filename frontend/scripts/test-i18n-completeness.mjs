import assert from 'node:assert/strict'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const frontendDir = join(__dirname, '..')
const srcDir = join(frontendDir, 'src')
const zhCnDir = join(srcDir, 'i18n', 'zhCN')

function walkFiles(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    const st = statSync(full)
    if (st.isDirectory()) {
      if (entry === '__tests__' || entry === 'node_modules') continue
      walkFiles(full, out)
    } else if (/\.(ts|tsx)$/.test(entry) && !/\.test\.(ts|tsx)$/.test(entry)) {
      out.push(full)
    }
  }
  return out
}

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
    else if (next === '\'' || next === '"' || next === '`') out += next
    else if (next === 'u') {
      if (raw[i + 1] === '{') {
        const end = raw.indexOf('}', i + 2)
        if (end !== -1) {
          out += String.fromCodePoint(parseInt(raw.slice(i + 2, end), 16))
          i = end
        }
      } else {
        const hex = raw.slice(i + 1, i + 5)
        if (/^[0-9a-fA-F]{4}$/.test(hex)) {
          out += String.fromCharCode(parseInt(hex, 16))
          i += 4
        }
      }
    } else if (next === 'x') {
      const hex = raw.slice(i + 1, i + 3)
      if (/^[0-9a-fA-F]{2}$/.test(hex)) {
        out += String.fromCharCode(parseInt(hex, 16))
        i += 2
      }
    } else {
      out += next
    }
  }
  return out
}

function stripCommentsPreservingLines(src) {
  // Preserve single/double-quoted strings (e.g. "audio/*") while replacing comments with spaces/newlines
  return src.replace(
    /('(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*")|\/\*[\s\S]*?\*\/|\/\/[^\n]*/g,
    (match, str) => (str ? str : match.replace(/[^\n]/g, ' ')),
  )
}

function collectZhCnKeys() {
  const keys = new Set()
  const keyRe = /^\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")\s*:/
  for (const entry of readdirSync(zhCnDir)) {
    if (!entry.endsWith('.ts') || entry === 'index.ts') continue
    const filePath = join(zhCnDir, entry)
    const lines = stripCommentsPreservingLines(readFileSync(filePath, 'utf8')).split('\n')
    for (const line of lines) {
      const m = keyRe.exec(line)
      if (m) {
        const lit = m[1]
        const quote = lit[0]
        keys.add(decodeStringLiteral(lit.slice(1, -1), quote))
      }
    }
  }
  return keys
}

function collectStaticTCalls() {
  const calls = []
  const files = walkFiles(srcDir)
  // Match t('...') / t("...") or i18n.t('...') / i18n.t("..."), including multiline calls
  const callRe = /(?<![\w$.])(?:i18n\.)?t\(\s*('(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*")\s*(?:,|\))/g
  for (const filePath of files) {
    const rel = relative(frontendDir, filePath).replace(/\\/g, '/')
    if (rel.startsWith('src/i18n/')) continue
    const stripped = stripCommentsPreservingLines(readFileSync(filePath, 'utf8'))
    callRe.lastIndex = 0
    let m
    while ((m = callRe.exec(stripped)) !== null) {
      const lit = m[1]
      const quote = lit[0]
      const line = stripped.slice(0, m.index).split('\n').length
      calls.push({
        file: rel,
        line,
        key: decodeStringLiteral(lit.slice(1, -1), quote),
      })
    }
  }
  return calls
}

test('all static literal t(...) calls in frontend/src exist in zh-CN dictionary', () => {
  const dictKeys = collectZhCnKeys()
  const calls = collectStaticTCalls()
  const missing = []
  for (const call of calls) {
    if (!dictKeys.has(call.key)) {
      missing.push(call)
    }
  }
  const uniqueMissing = new Set(missing.map(m => m.key))
  console.log(`[i18n-completeness] scanned ${calls.length} static t(...) calls against ${dictKeys.size} zh-CN keys: ${uniqueMissing.size} unique missing (${missing.length} occurrences)`)
  if (missing.length > 0) {
    for (const item of missing) {
      console.error(`  MISSING ${item.file}:${item.line} -> ${JSON.stringify(item.key)}`)
    }
  }
  assert.equal(missing.length, 0, `${uniqueMissing.size} unique static t(...) key(s) (${missing.length} occurrences) missing from zh-CN dictionary`)
})
