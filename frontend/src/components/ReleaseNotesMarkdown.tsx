import { Fragment, useState, type ReactNode } from 'react'

export type MarkdownBlock =
  | { type: 'heading'; level: number; text: string }
  | { type: 'paragraph'; text: string }
  | { type: 'list'; ordered: boolean; items: MarkdownListItem[] }
  | { type: 'code'; lang: string; content: string }
  | { type: 'blockquote'; blocks: MarkdownBlock[] }
  | { type: 'table'; headers: string[]; rows: string[][] }
  | { type: 'hr' }
  | { type: 'details'; summary: string; blocks: MarkdownBlock[] }

export interface MarkdownListItem {
  text: string
  children: MarkdownBlock[]
}

const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*$/
const HR_RE = /^(?:[-*_]\s*){3,}$/
const FENCE_RE = /^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)\s*$/
const UL_ITEM_RE = /^(\s*)[-*+]\s+(.*)$/
const OL_ITEM_RE = /^(\s*)\d+[.)]\s+(.*)$/
const DETAILS_OPEN_RE = /^<details(?:\s[^>]*)?>\s*$/i
const DETAILS_CLOSE_RE = /^<\/details>\s*$/i
const SUMMARY_INLINE_RE = /^<summary(?:\s[^>]*)?>(.*?)<\/summary>\s*$/i
const TABLE_SEP_RE = /^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/

function splitTableRow(line: string): string[] {
  let trimmed = line.trim()
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1)
  if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1)
  return trimmed.split('|').map(cell => cell.trim())
}

function isBlockStarter(lines: string[], idx: number): boolean {
  const line = lines[idx]
  if (!line || !line.trim()) return true
  const trimmed = line.trim()
  if (HEADING_RE.test(trimmed)) return true
  if (HR_RE.test(trimmed)) return true
  if (FENCE_RE.test(trimmed)) return true
  if (trimmed.startsWith('>')) return true
  if (UL_ITEM_RE.test(line) || OL_ITEM_RE.test(line)) return true
  if (DETAILS_OPEN_RE.test(trimmed) || DETAILS_CLOSE_RE.test(trimmed)) return true
  if (trimmed.includes('|') && idx + 1 < lines.length && TABLE_SEP_RE.test(lines[idx + 1])) return true
  return false
}

function parseList(lines: string[], startIdx: number): { block: MarkdownBlock; nextIdx: number } {
  const firstLine = lines[startIdx]
  const ordered = OL_ITEM_RE.test(firstLine)
  const firstMatch = ordered ? OL_ITEM_RE.exec(firstLine)! : UL_ITEM_RE.exec(firstLine)!
  const baseIndent = firstMatch[1].replace(/\t/g, '  ').length

  const items: MarkdownListItem[] = []
  let i = startIdx

  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      // Blank line ends list unless another item at same or deeper indent follows.
      let look = i + 1
      while (look < lines.length && !lines[look].trim()) look += 1
      if (look >= lines.length) {
        i = look
        break
      }
      const nextMatch = UL_ITEM_RE.exec(lines[look]) || OL_ITEM_RE.exec(lines[look])
      const nextIndent = nextMatch ? nextMatch[1].replace(/\t/g, '  ').length : -1
      if (nextIndent >= baseIndent) {
        i = look
        continue
      }
      break
    }

    const match = ordered ? OL_ITEM_RE.exec(line) : UL_ITEM_RE.exec(line)
    const anyListMatch = UL_ITEM_RE.exec(line) || OL_ITEM_RE.exec(line)
    const indent = anyListMatch
      ? anyListMatch[1].replace(/\t/g, '  ').length
      : (line.match(/^(\s*)/)?.[1] || '').replace(/\t/g, '  ').length

    if (match && indent === baseIndent) {
      const itemTextParts = [match[2].trim()]
      const childLines: string[] = []
      i += 1
      while (i < lines.length) {
        const sub = lines[i]
        if (!sub.trim()) {
          let look = i + 1
          while (look < lines.length && !lines[look].trim()) look += 1
          if (look < lines.length) {
            const lookIndent = (lines[look].match(/^(\s*)/)?.[1] || '').replace(/\t/g, '  ').length
            if (lookIndent > baseIndent) {
              childLines.push('')
              i += 1
              continue
            }
          }
          break
        }
        const subList = UL_ITEM_RE.exec(sub) || OL_ITEM_RE.exec(sub)
        const subIndent = (sub.match(/^(\s*)/)?.[1] || '').replace(/\t/g, '  ').length
        if (subList && subIndent <= baseIndent) break
        if (subList && subIndent > baseIndent) {
          childLines.push(sub.slice(Math.min(sub.length, baseIndent + 2)))
          i += 1
          continue
        }
        if (subIndent > baseIndent) {
          if (childLines.length > 0) {
            childLines.push(sub.slice(Math.min(sub.length, baseIndent + 2)))
          } else {
            itemTextParts.push(sub.trim())
          }
          i += 1
          continue
        }
        break
      }
      items.push({
        text: itemTextParts.join(' '),
        children: childLines.length > 0 ? parseReleaseMarkdown(childLines.join('\n')) : [],
      })
      continue
    }

    if (anyListMatch && indent > baseIndent && items.length > 0) {
      const nested = parseList(lines, i)
      items[items.length - 1].children.push(nested.block)
      i = nested.nextIdx
      continue
    }

    break
  }

  return {
    block: { type: 'list', ordered, items },
    nextIdx: i,
  }
}

export function parseReleaseMarkdown(source: string): MarkdownBlock[] {
  const normalized = String(source || '').replace(/\r\n?/g, '\n')
  const lines = normalized.split('\n')
  const blocks: MarkdownBlock[] = []
  let i = 0

  while (i < lines.length) {
    const raw = lines[i]
    const trimmed = raw.trim()
    if (!trimmed) {
      i += 1
      continue
    }

    // <details><summary>...</summary> ... </details>
    if (DETAILS_OPEN_RE.test(trimmed)) {
      let summary = ''
      const innerLines: string[] = []
      i += 1
      let depth = 1
      while (i < lines.length) {
        const cur = lines[i]
        const curTrim = cur.trim()
        if (DETAILS_OPEN_RE.test(curTrim)) {
          depth += 1
          innerLines.push(cur)
          i += 1
          continue
        }
        if (DETAILS_CLOSE_RE.test(curTrim)) {
          depth -= 1
          i += 1
          if (depth === 0) break
          innerLines.push(cur)
          continue
        }
        if (!summary && depth === 1) {
          const sm = SUMMARY_INLINE_RE.exec(curTrim)
          if (sm) {
            summary = sm[1].trim()
            i += 1
            continue
          }
        }
        innerLines.push(cur)
        i += 1
      }
      blocks.push({
        type: 'details',
        summary: summary || 'Details',
        blocks: parseReleaseMarkdown(innerLines.join('\n')),
      })
      continue
    }

    // Fenced code block
    const fence = FENCE_RE.exec(trimmed)
    if (fence) {
      const markerChar = fence[1][0]
      const markerLen = fence[1].length
      const lang = fence[2] || ''
      const codeLines: string[] = []
      i += 1
      while (i < lines.length) {
        const endTrim = lines[i].trim()
        if (endTrim.startsWith(markerChar.repeat(markerLen)) && endTrim.replace(new RegExp(`\\${markerChar}`, 'g'), '').trim() === '') {
          i += 1
          break
        }
        codeLines.push(lines[i])
        i += 1
      }
      blocks.push({ type: 'code', lang, content: codeLines.join('\n') })
      continue
    }

    // Heading
    const heading = HEADING_RE.exec(trimmed)
    if (heading) {
      blocks.push({ type: 'heading', level: heading[1].length, text: heading[2].trim() })
      i += 1
      continue
    }

    // Horizontal rule
    if (HR_RE.test(trimmed)) {
      blocks.push({ type: 'hr' })
      i += 1
      continue
    }

    // Blockquote
    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''))
        i += 1
      }
      blocks.push({ type: 'blockquote', blocks: parseReleaseMarkdown(quoteLines.join('\n')) })
      continue
    }

    // GFM Table
    if (trimmed.includes('|') && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1])) {
      const headers = splitTableRow(lines[i])
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(splitTableRow(lines[i]))
        i += 1
      }
      blocks.push({ type: 'table', headers, rows })
      continue
    }

    // Unordered / Ordered list (with nested children)
    if (UL_ITEM_RE.test(raw) || OL_ITEM_RE.test(raw)) {
      const parsed = parseList(lines, i)
      blocks.push(parsed.block)
      i = parsed.nextIdx
      continue
    }

    // Paragraph (join contiguous non-starter lines)
    const paraLines: string[] = [trimmed]
    i += 1
    while (i < lines.length && !isBlockStarter(lines, i)) {
      paraLines.push(lines[i].trim())
      i += 1
    }
    blocks.push({ type: 'paragraph', text: paraLines.join(' ') })
  }

  return blocks
}

function isSafeExternalHref(raw: string): boolean {
  const trimmed = raw.trim()
  return /^https?:\/\//i.test(trimmed)
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = []
  let idx = 0
  let tokenKey = 0

  while (idx < text.length) {
    // Escaped punctuation
    if (text[idx] === '\\' && idx + 1 < text.length && /[\\`*_{}[\]()#+\-.!~]/.test(text[idx + 1])) {
      nodes.push(text[idx + 1])
      idx += 2
      continue
    }

    // Inline code
    if (text[idx] === '`') {
      const end = text.indexOf('`', idx + 1)
      if (end > idx + 1) {
        nodes.push(
          <code key={`${keyPrefix}-c-${tokenKey++}`} className="upd-md-code">
            {text.slice(idx + 1, end)}
          </code>,
        )
        idx = end + 1
        continue
      }
    }

    // Link [label](url)
    if (text[idx] === '[') {
      const closeBracket = text.indexOf(']', idx + 1)
      if (closeBracket > idx + 1 && text[closeBracket + 1] === '(') {
        const closeParen = text.indexOf(')', closeBracket + 2)
        if (closeParen > closeBracket + 2) {
          const label = text.slice(idx + 1, closeBracket)
          const href = text.slice(closeBracket + 2, closeParen).trim()
          if (isSafeExternalHref(href)) {
            nodes.push(
              <a
                key={`${keyPrefix}-a-${tokenKey++}`}
                className="upd-md-link"
                href={href}
                target="_blank"
                rel="noopener noreferrer"
              >
                {renderInline(label, `${keyPrefix}-al-${tokenKey}`)}
              </a>,
            )
          } else {
            nodes.push(<Fragment key={`${keyPrefix}-t-${tokenKey++}`}>{renderInline(label, `${keyPrefix}-tl-${tokenKey}`)}</Fragment>)
          }
          idx = closeParen + 1
          continue
        }
      }
    }

    // Strong **text** or __text__
    if ((text[idx] === '*' && text[idx + 1] === '*') || (text[idx] === '_' && text[idx + 1] === '_')) {
      const marker = text.slice(idx, idx + 2)
      const end = text.indexOf(marker, idx + 2)
      if (end > idx + 2) {
        nodes.push(
          <strong key={`${keyPrefix}-b-${tokenKey++}`}>
            {renderInline(text.slice(idx + 2, end), `${keyPrefix}-bi-${tokenKey}`)}
          </strong>,
        )
        idx = end + 2
        continue
      }
    }

    // Strikethrough ~~text~~
    if (text[idx] === '~' && text[idx + 1] === '~') {
      const end = text.indexOf('~~', idx + 2)
      if (end > idx + 2) {
        nodes.push(
          <del key={`${keyPrefix}-s-${tokenKey++}`}>
            {renderInline(text.slice(idx + 2, end), `${keyPrefix}-si-${tokenKey}`)}
          </del>,
        )
        idx = end + 2
        continue
      }
    }

    // Emphasis *text*
    if (text[idx] === '*' && text[idx + 1] !== ' ') {
      const end = text.indexOf('*', idx + 1)
      if (end > idx + 1 && text[end - 1] !== ' ') {
        nodes.push(
          <em key={`${keyPrefix}-e-${tokenKey++}`}>
            {renderInline(text.slice(idx + 1, end), `${keyPrefix}-ei-${tokenKey}`)}
          </em>,
        )
        idx = end + 1
        continue
      }
    }

    // Consume plain text until next potential syntax character.
    let next = idx + 1
    while (next < text.length && !'`[*_~\\'.includes(text[next])) {
      next += 1
    }
    nodes.push(text.slice(idx, next))
    idx = next
  }

  return nodes
}

function renderBlocks(blocks: MarkdownBlock[], keyPrefix: string, locale: string): ReactNode {
  return blocks.map((block, index) => {
    const key = `${keyPrefix}-${index}`
    switch (block.type) {
      case 'heading': {
        const cls = `upd-md-h upd-md-h${Math.min(4, Math.max(1, block.level))}`
        return <div key={key} className={cls}>{renderInline(block.text, key)}</div>
      }
      case 'paragraph':
        return <p key={key} className="upd-md-p">{renderInline(block.text, key)}</p>
      case 'list': {
        const Tag = block.ordered ? 'ol' : 'ul'
        return (
          <Tag key={key} className={block.ordered ? 'upd-md-ol' : 'upd-md-ul'}>
            {block.items.map((item, itemIdx) => (
              <li key={`${key}-li-${itemIdx}`}>
                <span>{renderInline(item.text, `${key}-li-${itemIdx}`)}</span>
                {item.children.length > 0 && renderBlocks(item.children, `${key}-sub-${itemIdx}`, locale)}
              </li>
            ))}
          </Tag>
        )
      }
      case 'code':
        return (
          <pre key={key} className="upd-md-pre">
            <code>{block.content}</code>
          </pre>
        )
      case 'blockquote':
        return (
          <blockquote key={key} className="upd-md-quote">
            {renderBlocks(block.blocks, `${key}-q`, locale)}
          </blockquote>
        )
      case 'table':
        return (
          <div key={key} className="upd-md-table-wrap">
            <table className="upd-md-table">
              <thead>
                <tr>
                  {block.headers.map((h, hi) => <th key={hi}>{renderInline(h, `${key}-th-${hi}`)}</th>)}
                </tr>
              </thead>
              <tbody>
                {block.rows.map((row, ri) => (
                  <tr key={ri}>
                    {row.map((cell, ci) => <td key={ci}>{renderInline(cell, `${key}-td-${ri}-${ci}`)}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      case 'hr':
        return <hr key={key} className="upd-md-hr" />
      case 'details': {
        const defaultOpen = locale.startsWith('en') && /english/i.test(block.summary)
        return (
          <MarkdownDisclosure
            key={key}
            summary={renderInline(block.summary, `${key}-sum`)}
            defaultOpen={defaultOpen}
          >
            {renderBlocks(block.blocks, `${key}-det`, locale)}
          </MarkdownDisclosure>
        )
      }
    }
  })
}

function MarkdownDisclosure({
  summary,
  defaultOpen,
  children,
}: {
  summary: ReactNode
  defaultOpen: boolean
  children: ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="upd-md-details" data-open={open ? 'true' : 'false'}>
      <button
        type="button"
        className="upd-md-summary"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
      >
        <span className="upd-md-chevron" aria-hidden="true">{open ? '▾' : '▸'}</span>
        <span>{summary}</span>
      </button>
      {open && <div className="upd-md-details-body">{children}</div>}
    </div>
  )
}

export function ReleaseNotesMarkdown({ content, locale = 'zh-CN' }: { content: string; locale?: string }) {
  const blocks = parseReleaseMarkdown(content)
  if (blocks.length === 0) return null
  return <div className="upd-md-root">{renderBlocks(blocks, 'md', locale)}</div>
}
