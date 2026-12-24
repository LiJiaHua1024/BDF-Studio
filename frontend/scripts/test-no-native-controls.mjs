import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseSync } from 'rolldown/experimental'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_DIR = path.resolve(__dirname, '..')
const SRC_DIR = path.join(FRONTEND_DIR, 'src')
const DAW_PRIMITIVES_DIR = path.join(SRC_DIR, 'components', 'daw')
const SPLASH_HTML = path.resolve(FRONTEND_DIR, '..', 'src-tauri', 'splash', 'index.html')
const INDEX_HTML = path.join(FRONTEND_DIR, 'index.html')

const BANNED_JSX_TAGS = new Set([
  'audio',
  'select',
  'option',
  'optgroup',
  'datalist',
  'iframe',
  'progress',
  'meter',
  'dialog',
  'details',
  'summary',
])

const DAW_BRIDGE_TAGS = {
  'DawAudioPlayer.tsx': { tag: 'audio', requiredClass: 'bdf-audio-hidden' },
  'DawSelect.tsx': { tag: 'select', requiredClass: 'bdf-select-native', childTags: new Set(['option', 'optgroup']) },
}

const DAW_BRIDGE_INPUTS = {
  'DawCheckbox.tsx': { type: 'checkbox', requiredClass: 'bdf-checkbox-native' },
  'DawColorSwatch.tsx': { type: 'color', requiredClass: 'bdf-color-native' },
  'DawSlider.tsx': { type: 'range', requiredClass: 'bdf-slider-native' },
}

const ALLOWED_INPUT_TYPES = new Set(['', 'text', 'password', 'email'])

const BANNED_WINDOW_DIALOGS = new Set(['alert', 'confirm', 'prompt'])

function walk(dir, extensions) {
  const out = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      out.push(...walk(full, extensions))
    } else if (extensions.some(ext => entry.name.endsWith(ext))) {
      out.push(full)
    }
  }
  return out
}

function isInsideDawPrimitives(filePath) {
  const rel = path.relative(DAW_PRIMITIVES_DIR, filePath)
  return Boolean(rel) && !rel.startsWith('..') && !path.isAbsolute(rel)
}

function lineColAt(text, offset) {
  let line = 1
  let lastNl = -1
  for (let i = 0; i < offset && i < text.length; i++) {
    if (text.charCodeAt(i) === 10) {
      line++
      lastNl = i
    }
  }
  return { line, col: offset - lastNl }
}

function getJsxAttr(opening, name) {
  for (const attr of opening.attributes || []) {
    if (attr.type === 'JSXAttribute' && attr.name?.type === 'JSXIdentifier' && attr.name.name === name) {
      return attr
    }
  }
  return null
}

function getStaticString(attr) {
  if (!attr || !attr.value) return null
  if (attr.value.type === 'Literal' && typeof attr.value.value === 'string') return attr.value.value
  if (attr.value.type === 'JSXExpressionContainer') {
    const expr = attr.value.expression
    if (expr?.type === 'Literal' && typeof expr.value === 'string') return expr.value
    if (expr?.type === 'TemplateLiteral' && expr.expressions.length === 0 && expr.quasis.length === 1) {
      return expr.quasis[0].value.cooked
    }
  }
  return null
}

function isStaticFalse(attr) {
  if (!attr || !attr.value) return false
  if (attr.value.type === 'JSXExpressionContainer') {
    const expr = attr.value.expression
    return expr?.type === 'Literal' && expr.value === false
  }
  return false
}

function isHiddenFileInput(opening, sourceText) {
  const hiddenAttr = getJsxAttr(opening, 'hidden')
  if (hiddenAttr && !isStaticFalse(hiddenAttr)) return true
  const styleAttr = getJsxAttr(opening, 'style')
  if (styleAttr && typeof styleAttr.start === 'number' && typeof styleAttr.end === 'number') {
    const raw = sourceText.slice(styleAttr.start, styleAttr.end)
    if (/display\s*:\s*['"]none['"]/.test(raw)) return true
  }
  const classVal = getStaticString(getJsxAttr(opening, 'className'))
  if (classVal && /\b(sr-only|visually-hidden)\b/.test(classVal)) return true
  return false
}

function walkAst(node, visitor) {
  if (!node || typeof node !== 'object') return
  visitor(node)
  for (const key of Object.keys(node)) {
    if (key === 'start' || key === 'end' || key === 'loc') continue
    const val = node[key]
    if (Array.isArray(val)) {
      for (const item of val) {
        if (item && typeof item === 'object' && typeof item.type === 'string') {
          walkAst(item, visitor)
        }
      }
    } else if (val && typeof val === 'object' && typeof val.type === 'string') {
      walkAst(val, visitor)
    }
  }
}

const violations = []

function report(filePath, text, offset, rule, detail) {
  const { line, col } = lineColAt(text, offset || 0)
  const rel = path.relative(FRONTEND_DIR, filePath).replace(/\\/g, '/')
  violations.push(`${rel}:${line}:${col} [${rule}] ${detail}`)
}

const scannedFiles = walk(SRC_DIR, ['.ts', '.tsx'])

for (const filePath of scannedFiles) {
  const insideDaw = isInsideDawPrimitives(filePath)
  const dawBase = insideDaw ? path.basename(filePath) : ''
  const text = fs.readFileSync(filePath, 'utf8')
  const parsed = parseSync(filePath, text)
  if (parsed.errors && parsed.errors.length > 0) {
    violations.push(`${path.relative(FRONTEND_DIR, filePath)} [parse-error] ${parsed.errors[0].message}`)
    continue
  }

  walkAst(parsed.program, node => {
    if (node.type === 'JSXOpeningElement' && node.name?.type === 'JSXIdentifier') {
      const tag = node.name.name
      if (BANNED_JSX_TAGS.has(tag)) {
        const bridge = insideDaw ? DAW_BRIDGE_TAGS[dawBase] : null
        const classes = getStaticClasses(node)
        const allowedBridge = Boolean(
          bridge && (
            (bridge.tag === tag && classes.includes(bridge.requiredClass)) ||
            (bridge.childTags && bridge.childTags.has(tag))
          ),
        )
        if (!allowedBridge) {
          report(
            filePath,
            text,
            node.start,
            'no-native-tag',
            `Native <${tag}> is forbidden outside documented hidden DAW bridge primitives; use the matching DAW primitive.`,
          )
        }
      } else if (tag === 'video') {
        const controlsAttr = getJsxAttr(node, 'controls')
        if (!controlsAttr || !isStaticFalse(controlsAttr)) {
          report(
            filePath,
            text,
            node.start,
            'video-hardening',
            '<video> must explicitly specify controls={false}.',
          )
        }
        if (!getJsxAttr(node, 'disablePictureInPicture')) {
          report(
            filePath,
            text,
            node.start,
            'video-hardening',
            '<video> must specify disablePictureInPicture.',
          )
        }
      } else if (tag === 'input') {
        const typeAttr = getJsxAttr(node, 'type')
        const staticType = getStaticString(typeAttr)
        if (typeAttr && staticType === null) {
          report(
            filePath,
            text,
            node.start,
            'no-dynamic-input-type',
            'Dynamic <input type={...}> is forbidden; specify a static text/password/email/hidden-file type or use a DAW primitive.',
          )
        } else {
          const typeVal = (staticType || '').toLowerCase()
          if (typeVal === 'file') {
            if (!isHiddenFileInput(node, text)) {
              report(
                filePath,
                text,
                node.start,
                'no-visible-file-input',
                'Visible <input type="file"> is forbidden; use <DawFileTrigger> or mark it hidden.',
              )
            }
          } else if (!ALLOWED_INPUT_TYPES.has(typeVal)) {
            const bridge = insideDaw ? DAW_BRIDGE_INPUTS[dawBase] : null
            const classes = getStaticClasses(node)
            const allowedBridge = Boolean(bridge && bridge.type === typeVal && classes.includes(bridge.requiredClass))
            if (!allowedBridge) {
              report(
                filePath,
                text,
                node.start,
                'no-native-input',
                `Native <input type="${typeVal}"> is forbidden outside documented hidden DAW bridge primitives; use DAW primitives or text+inputMode.`,
              )
            }
          }
        }
      }
    }

    if (node.type === 'CallExpression') {
      const callee = node.callee
      if (callee?.type === 'Identifier' && BANNED_WINDOW_DIALOGS.has(callee.name)) {
        report(
          filePath,
          text,
          node.start,
          'no-native-dialog',
          `Native ${callee.name}() is forbidden; use dawConfirm() or dawPrompt() from components/daw/.`,
        )
      } else if (
        callee?.type === 'MemberExpression' &&
        !callee.computed &&
        callee.object?.type === 'Identifier' &&
        (callee.object.name === 'window' || callee.object.name === 'globalThis') &&
        callee.property?.type === 'Identifier' &&
        BANNED_WINDOW_DIALOGS.has(callee.property.name)
      ) {
        report(
          filePath,
          text,
          node.start,
          'no-native-dialog',
          `Native ${callee.object.name}.${callee.property.name}() is forbidden; use dawConfirm() or dawPrompt() from components/daw/.`,
        )
      }
    }
  })
}

const forbiddenHtmlTags = ['<details', '<summary', '<select', '<option', '<optgroup', '<datalist', '<iframe', '<audio', '<progress']
for (const [htmlPath, label, rule] of [
  [SPLASH_HTML, '../src-tauri/splash/index.html', 'splash-native-tag'],
  [INDEX_HTML, 'index.html', 'index-native-tag'],
]) {
  if (fs.existsSync(htmlPath)) {
    const html = fs.readFileSync(htmlPath, 'utf8').replace(/<!--[\s\S]*?-->/g, '').toLowerCase()
    for (const tag of forbiddenHtmlTags) {
      if (html.includes(tag)) {
        violations.push(`${label} [${rule}] Found forbidden ${tag}> in HTML entry.`)
      }
    }
  }
}

const tokensCss = fs.readFileSync(path.join(SRC_DIR, 'styles', 'tokens.css'), 'utf8')
if (!/button\s*\{[^}]*appearance\s*:\s*none/s.test(tokensCss)) {
  violations.push('src/styles/tokens.css [css-foundation] Missing global button { appearance: none } reset.')
}

const mainStylesCss = fs.readFileSync(path.join(SRC_DIR, 'styles.css'), 'utf8')
if (!/\.media-smart-collections\s+button\b/.test(mainStylesCss)) {
  violations.push('src/styles.css [orphan-button-regression] Missing .media-smart-collections button styling.')
}

const primitivesCss = fs.readFileSync(path.join(SRC_DIR, 'styles', 'primitives.css'), 'utf8')
for (const bridgeClass of ['.bdf-select-native', '.bdf-checkbox-native', '.bdf-slider-native', '.bdf-color-native', '.bdf-audio-hidden']) {
  if (!primitivesCss.includes(bridgeClass)) {
    violations.push(`src/styles/primitives.css [daw-bridge] Missing hidden bridge rule for ${bridgeClass}.`)
  }
}

const cssFiles = walk(SRC_DIR, ['.css'])
const allCss = cssFiles.map(f => fs.readFileSync(f, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')).join('\n')
const cssClassSet = new Set()
const buttonParentClassSet = new Set()
for (const m of allCss.matchAll(/\.([a-zA-Z_-][a-zA-Z0-9_-]*)/g)) {
  cssClassSet.add(m[1])
}
for (const m of allCss.matchAll(/\.([a-zA-Z_-][a-zA-Z0-9_-]*)[^,{;]*\bbutton\b/g)) {
  buttonParentClassSet.add(m[1])
}

function getStaticClasses(opening) {
  const classes = []
  for (const attr of opening.attributes || []) {
    if (attr.type !== 'JSXAttribute' || attr.name?.name !== 'className' || !attr.value) continue
    if (attr.value.type === 'Literal' && typeof attr.value.value === 'string') {
      classes.push(...attr.value.value.split(/\s+/).filter(Boolean))
    } else if (attr.value.type === 'JSXExpressionContainer') {
      const collect = n => {
        if (!n || typeof n !== 'object') return
        if (n.type === 'Literal' && typeof n.value === 'string') {
          classes.push(...n.value.split(/\s+/).filter(Boolean))
        } else if (n.type === 'TemplateElement' && n.value?.cooked) {
          classes.push(...n.value.cooked.split(/\s+/).filter(Boolean))
        }
        for (const k of Object.keys(n)) {
          if (k === 'start' || k === 'end') continue
          const v = n[k]
          if (Array.isArray(v)) v.forEach(collect)
          else if (v && typeof v === 'object') collect(v)
        }
      }
      collect(attr.value.expression)
    }
  }
  return classes
}

for (const filePath of walk(SRC_DIR, ['.tsx'])) {
  const text = fs.readFileSync(filePath, 'utf8')
  const parsed = parseSync(filePath, text)
  if (parsed.errors && parsed.errors.length > 0) continue

  function visitButtons(node, ancestorClasses) {
    if (!node || typeof node !== 'object') return
    let nextAncestors = ancestorClasses
    if (node.type === 'JSXElement' && node.openingElement?.name?.type === 'JSXIdentifier') {
      const tag = node.openingElement.name.name
      const ownClasses = getStaticClasses(node.openingElement)
      if (tag === 'button') {
        const styledByAncestor = ancestorClasses.some(c => buttonParentClassSet.has(c))
        if (ownClasses.length === 0) {
          if (!styledByAncestor) {
            report(
              filePath,
              text,
              node.openingElement.start,
              'unstyled-bare-button',
              'Bare <button> has no className and no styled button-container ancestor in CSS.',
            )
          }
        } else if (!ownClasses.some(c => cssClassSet.has(c)) && !styledByAncestor) {
          report(
            filePath,
            text,
            node.openingElement.start,
            'orphan-button-class',
            `<button className="${ownClasses.join(' ')}"> has no matching CSS rule or button-container ancestor.`,
          )
        }
      }
      if (ownClasses.length > 0) {
        nextAncestors = [...ancestorClasses, ...ownClasses]
      }
    }
    for (const key of Object.keys(node)) {
      if (key === 'start' || key === 'end' || key === 'loc') continue
      const val = node[key]
      if (Array.isArray(val)) {
        for (const item of val) {
          if (item && typeof item === 'object' && typeof item.type === 'string') visitButtons(item, nextAncestors)
        }
      } else if (val && typeof val === 'object' && typeof val.type === 'string') {
        visitButtons(val, nextAncestors)
      }
    }
  }

  visitButtons(parsed.program, [])
}

if (violations.length > 0) {
  console.error(`Native control gate FAILED (${violations.length} violation${violations.length === 1 ? '' : 's'}):`)
  for (const item of violations) console.error(`  - ${item}`)
  process.exit(1)
}

console.log(`test-no-native-controls: PASS (0 native control or orphan-button violations across ${scannedFiles.length} TS/TSX files, ${cssFiles.length} CSS files, and splash/)`)
