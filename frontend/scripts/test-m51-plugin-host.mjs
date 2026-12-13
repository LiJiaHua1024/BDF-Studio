import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const types = read('../src/types.ts')
const api = read('../src/api.ts')
const mixer = read('../src/components/MixerPanel.tsx')
const app = read('../src/App.tsx')
const styles = read('../src/styles.css')
const zh = read('../src/i18n/zhCN/tracksMixer.ts')
const packageJson = read('../package.json')

test('M5.1 external plugin schema and scan metadata are typed end-to-end', () => {
  for (const pattern of [
    "type: BuiltInEffectType | 'external_plugin'",
    'external_plugin?: ExternalPluginSettings | null',
    'interface ExternalPluginParameterMetadata',
    'parameters: Record<string, PluginParameterScalar>',
    'interface PluginDescriptor',
    "kind: 'effect' | 'instrument' | 'unknown'",
    'interface PluginHostCapabilities',
    'install_hint: string',
    'interface PluginScanResult',
    'errors: { path: string; error: string }[]',
  ]) assert.ok(types.includes(pattern), `types.ts missing ${pattern}`)
})

test('M5.1 API exposes capabilities, isolated scan, and atomic mount endpoint', () => {
  for (const pattern of [
    "pluginCapabilities: () => request<PluginHostCapabilities>('/api/plugins/capabilities')",
    "scanPlugins: (paths: string[] = []) => request<PluginScanResult>('/api/plugins/scan'",
    'addExternalPluginEffect',
    '/external-plugin-effects',
    "owner: 'track' | 'bus' | 'master'",
  ]) assert.ok(api.includes(pattern), `api.ts missing ${pattern}`)
})

test('FX Library contains an honest native-plugin browser rather than faked built-ins', () => {
  for (const pattern of [
    "'plugins'",
    'Native Plugins',
    'Plugin folder path',
    'Scan default folders',
    'pluginScan.errors',
    'data-plugin-path',
    'Instrument plugins require MIDI routing and cannot be inserted yet.',
    'plugin.kind === \'effect\'',
    'onInsertExternalPlugin',
    'api.saveProject(props.project)',
    'api.addExternalPluginEffect(props.project.id',
    'api.getProject(props.project.id)',
    'props.onProjectAdopted(fresh, undoBase)',
  ]) assert.ok(mixer.includes(pattern), `MixerPanel missing ${pattern}`)
  assert.ok(!mixer.includes('VST3/AU hosting are not copied or faked'), 'stale no-host disclaimer must not remain in the active UI copy')
})

test('native insert editor uses real metadata controls and explicitly bypasses realtime preview', () => {
  for (const pattern of [
    'function ExternalPluginEffectControls',
    'data-plugin-parameter',
    'Realtime preview honestly bypasses this native insert because WebAudio cannot execute VST3/AU code. Freeze and offline export render the real plugin; Bounce keeps it editable downstream.',
    'parameter.default_value',
    'parameter.minimum',
    'parameter.maximum',
    'parameter.options',
    'discreteNumericOptions',
    'onPatchParameter(parameter.name, Number(event.target.value))',
    'patchPluginParameter',
    'parameters: { ...(effect.external_plugin.parameters || {}), [name]: value }',
  ]) assert.ok(mixer.includes(pattern), `MixerPanel parameter editor missing ${pattern}`)
})

test('realtime WebAudio graph does not substitute an approximation for native plugins', () => {
  const chainStart = app.indexOf('function effectChainTail')
  const chainEnd = app.indexOf('function createTrackGraph', chainStart)
  const chain = chainStart >= 0 && chainEnd > chainStart ? app.slice(chainStart, chainEnd) : app
  assert.ok(chain.includes("effect.type === 'eq3'"))
  assert.ok(!chain.includes('processExternalPlugin'), 'native DSP must not be faked in WebAudio')
  assert.ok(!chain.match(/external_plugin[\s\S]{0,240}createDynamicsCompressor/), 'external plugins must not be approximated as compressors')
  assert.ok(!chain.match(/external_plugin[\s\S]{0,240}createConvolver/), 'external plugins must not be approximated as reverbs')
})

test('plugin browser controls are styled without horizontal overflow and bilingual copy exists', () => {
  for (const pattern of ['.plugin-browser', '.plugin-scan-controls', '.plugin-card', '.external-plugin-realtime-note', '.external-plugin-param', 'overflow-wrap: anywhere']) {
    assert.ok(styles.includes(pattern), `styles.css missing ${pattern}`)
  }
  for (const key of ['Native Plugins', 'Scan default folders', 'Realtime preview honestly bypasses this native insert because WebAudio cannot execute VST3/AU code. Freeze and offline export render the real plugin; Bounce keeps it editable downstream.', 'Instrument plugins require MIDI routing and cannot be inserted yet.']) {
    assert.ok(zh.includes(`'${key}':`), `zh-CN missing ${key}`)
  }
  assert.ok(packageJson.includes('test-m51-plugin-host.mjs'), 'package.json must run the M5.1 structural test')
})
