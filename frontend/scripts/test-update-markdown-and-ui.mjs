import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const __dirname = dirname(fileURLToPath(import.meta.url))
const frontendDir = join(__dirname, '..')
const repoRoot = join(frontendDir, '..')

async function withFrontendModule(modulePath, fn) {
  const server = await createServer({
    root: frontendDir,
    logLevel: 'silent',
    server: { middlewareMode: true },
    appType: 'custom',
  })
  try {
    const mod = await server.ssrLoadModule(modulePath)
    return await fn(mod)
  } finally {
    await server.close()
  }
}

async function withParserModule(fn) {
  return withFrontendModule('/src/components/ReleaseNotesMarkdown.tsx', fn)
}

test('parseReleaseMarkdown covers every syntax construct used in CHANGELOG.md and GFM', async () => {
  await withParserModule(async ({ parseReleaseMarkdown }) => {
    const changelog = readFileSync(join(repoRoot, 'CHANGELOG.md'), 'utf8')
    const blocks = parseReleaseMarkdown(changelog)

    assert.ok(blocks.some(b => b.type === 'heading' && b.level === 1), 'expected H1 heading')
    assert.ok(blocks.some(b => b.type === 'heading' && b.level === 2), 'expected H2 heading')
    assert.ok(blocks.some(b => b.type === 'heading' && b.level === 3), 'expected H3 heading')
    assert.ok(blocks.some(b => b.type === 'details' && /English Summary/i.test(b.summary)), 'expected <details><summary> block')

    const lists = blocks.filter(b => b.type === 'list')
    assert.ok(lists.length >= 2, 'expected bullet lists from CHANGELOG.md')
    const hasNestedList = lists.some(list =>
      list.items.some(item => item.children.some(child => child.type === 'list')),
    )
    assert.ok(hasNestedList, 'expected nested bullet list support for indented sub-items in CHANGELOG.md')

    // Verify extended GFM constructs: table, fenced code, blockquote, ordered list, hr
    const extended = [
      '### Matrix',
      '',
      '| Platform | Asset |',
      '| --- | --- |',
      '| Windows | `BDFStudio-Setup-x64.exe` |',
      '',
      '> Quote with **bold** and ~~strike~~',
      '',
      '```bash',
      './start.sh',
      '```',
      '',
      '1. First',
      '2. Second',
      '',
      '---',
    ].join('\n')
    const extBlocks = parseReleaseMarkdown(extended)
    assert.ok(extBlocks.some(b => b.type === 'table' && b.headers.length === 2 && b.rows.length === 1))
    assert.ok(extBlocks.some(b => b.type === 'blockquote'))
    assert.ok(extBlocks.some(b => b.type === 'code' && b.content.includes('./start.sh')))
    assert.ok(extBlocks.some(b => b.type === 'list' && b.ordered === true && b.items.length === 2))
    assert.ok(extBlocks.some(b => b.type === 'hr'))
  })
})

test('parseSystemUpdateEventData unwraps SSE EventBus envelopes and rejects malformed payloads', async () => {
  await withFrontendModule('/src/updateEvents.ts', async ({ extractSystemUpdateState, parseSystemUpdateEventData }) => {
    const payload = {
      status: 'update_available',
      current_version: '0.1.3',
      latest_version: '0.2.0',
      tag_name: 'v0.2.0',
      html_url: 'https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0',
      release_notes: '## 0.2.0\n- Inno Setup 7',
      can_auto_install: true,
      asset_url: 'https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe',
      asset_sha256: '0'.repeat(64),
      download: {
        status: 'downloading',
        version: '0.2.0',
        downloaded_bytes: 50_000_000,
        total_bytes: 453_747_916,
        speed_bps: 8_500_000,
        eta_seconds: 47,
        threads: 6,
      },
    }
    const sseEnvelope = JSON.stringify({
      type: 'system_update',
      time: 1798882900.123,
      payload,
    })

    const unwrapped = parseSystemUpdateEventData(sseEnvelope)
    assert.ok(unwrapped, 'expected SSE envelope to unwrap into SystemUpdateCheckState')
    assert.equal(unwrapped.current_version, '0.1.3')
    assert.equal(unwrapped.latest_version, '0.2.0')
    assert.equal(unwrapped.download?.status, 'downloading')
    assert.equal(unwrapped.download?.downloaded_bytes, 50_000_000)

    // Direct HTTP JSON responses remain accepted.
    const direct = extractSystemUpdateState(payload)
    assert.equal(direct?.latest_version, '0.2.0')

    // Envelope without a valid inner payload must be rejected instead of corrupting UI state.
    assert.equal(parseSystemUpdateEventData(JSON.stringify({ type: 'system_update', time: 1 })), null)
    assert.equal(parseSystemUpdateEventData(JSON.stringify({ type: 'system_update', payload: { foo: 'bar' } })), null)
    assert.equal(parseSystemUpdateEventData('not-json'), null)
  })
})

test('Update UI source contains zero middle-dot separators', () => {
  const files = [
    join(frontendDir, 'src', 'components', 'UpdateModal.tsx'),
    join(frontendDir, 'src', 'components', 'StudioDock.tsx'),
    join(frontendDir, 'src', 'components', 'ReleaseNotesMarkdown.tsx'),
  ]
  for (const file of files) {
    const src = readFileSync(file, 'utf8')
    assert.ok(!src.includes('\u00b7'), `${file} must not contain middle-dot separator`)
  }
})
