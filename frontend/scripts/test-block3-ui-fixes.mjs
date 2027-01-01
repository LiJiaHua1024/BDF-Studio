import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

test('ArrangementView uses legal stem default, normalizes complex warp mode, localizes st, and attaches v2-audio-pan-slider', () => {
  const src = read('../src/components/ArrangementView.tsx')
  assert.doesNotMatch(src, /setClipExtractTrack\('other'\)/)
  assert.match(src, /function defaultExtractStemForTrack/)
  assert.match(src, /function normalizeWarpMode[\s\S]*?mode === 'complex'/)
  assert.match(src, /value=\{normalizeWarpMode\(clip\.warp_mode\)\}/)
  assert.doesNotMatch(src, /<span className="audio-knob-unit">st<\/span>/)
  assert.match(src, /className="v2-audio-pan-slider"/)
})

test('MixerPanel uses real array indices for filtered FX chain and wraps external plugin params cleanly', () => {
  const src = read('../src/components/MixerPanel.tsx')
  assert.match(src, /\.map\(\(effect, realIndex\) => \(\{ effect, realIndex \}\)\)\s*\.filter\(\(\{ effect \}\) => !\(eqEffect && effect\.id === eqEffect\.id\)\)\s*\.map\(\(\{ effect, realIndex: index \}\) =>/)
  assert.match(src, /className="external-plugin-params"/)
  assert.match(src, /function formatPluginParamValue/)
  assert.doesNotMatch(src, /M5\.1|honestly bypasses|not faked in this version/)
  const zh = read('../src/i18n/zhCN/tracksMixer.ts')
  assert.match(zh, /'In': '输入'/)
  assert.match(zh, /'Listen Sibilance': '监听齿音'/)
  assert.match(src, /vendorCounts/)
})

test('MusicEnhancerPanel disposes AudioContext on project switch and startCompare catch', () => {
  const src = read('../src/components/MusicEnhancerPanel.tsx')
  const projectSwitchBlock = src.match(/useEffect\(\(\) => \{\s*genSeqRef\.current \+= 1[\s\S]*?\}, \[props\.project\.id\]\)/)
  assert.ok(projectSwitchBlock, 'project switch useEffect missing')
  assert.match(projectSwitchBlock[0], /disposePlayer\(\)/)
  const catchBlock = src.match(/\} catch \(error\) \{\s*if \(abRequestSeqRef\.current === seq && abRequestRef\.current === job\.id\) \{[\s\S]*?\}/)
  assert.ok(catchBlock, 'startCompare catch block missing')
  assert.match(catchBlock[0], /disposePlayer\(\)/)
})

test('RenderPanel Vocal Polish FX is idempotent and handles empty sample target select', () => {
  const src = read('../src/components/RenderPanel.tsx')
  assert.match(src, /if \(existingPolishCount > 0\)/)
  assert.match(src, /if \(seen\.has\(pType\)\) continue/)
  assert.match(src, /No compatible target track/)
})

test('Stage 4B MV fixes: legacy migration, blob URL revocation, mixed title spaces, vinyl/score hide background, zero dead karaoke CSS, zero libass chip', () => {
  const mvTypes = read('../src/mv/types.ts')
  assert.match(mvTypes, /export function migrateLegacyKaraokeStyle/)
  assert.match(mvTypes, /'live-stage-pulse': 'kinetic'/)
  assert.match(mvTypes, /export function resolveProjectMvScene/)

  const mvPanel = read('../src/components/MvPanel.tsx')
  assert.match(mvPanel, /if \(result\.scene && typeof result\.scene === 'object'\) setServerScene\(result\.scene\)/)
  assert.match(mvPanel, /resolveProjectMvScene/)
  assert.match(mvPanel, /scene\.archetype !== 'vinyl' && scene\.archetype !== 'score'/)
  assert.doesNotMatch(mvPanel, /ImageIcon/)

  const renderer = read('../src/mv/renderer.ts')
  const revokes = renderer.match(/URL\.revokeObjectURL/g) || []
  assert.ok(revokes.length >= 4, `expected >= 4 revokeObjectURL calls, got ${revokes.length}`)

  const looks = read('../src/mv/looks.ts')
  assert.match(looks, /function tokenizeTitleWords/)
  assert.doesNotMatch(looks, /title\.replace\(\/\\s\+\/g, ''\)/)

  const css = read('../src/styles/v2-studio.css') + read('../src/styles/inspector-modals.css') + read('../src/styles.css')
  assert.doesNotMatch(css, /\.karaoke-/)
  assert.match(read('../src/styles/inspector-modals.css'), /\.mv-archetypes\s*\{\s*display:\s*grid;\s*grid-template-columns:\s*repeat\(2, minmax\(0, 1fr\)\)/)

  const sysDiag = read('../src/components/SystemDiagnosticsPanel.tsx')
  assert.doesNotMatch(sysDiag, /libass/)
})

test('Module D fixes: no duplicate GM clip input, Handoff collapsible, AddLayer singular, Flash ACE Music casing & key localization, latency desktop copy', () => {
  const gm = read('../src/components/GeneralMidiEditor.tsx')
  assert.doesNotMatch(gm, /v2-gm-clip-name/)
  const handoff = read('../src/components/HandoffPanel.tsx')
  assert.match(handoff, /const panelOpen = expanded \?\? handoffEnabled\b/)
  assert.doesNotMatch(handoff, /expanded \|\| handoffEnabled/)
  const addLayer = read('../src/components/AddLayerPanel.tsx')
  assert.match(addLayer, /count === 1 \? t\('1 candidate'\)/)
  const flash = read('../src/components/FlashScorePanel.tsx')
  assert.doesNotMatch(flash, /Local acemusic service|Start acemusic service/)
  assert.match(flash, /t\('\{note\} major'/)
  const wizard = read('../src/components/LatencyCalibrationWizard.tsx')
  assert.doesNotMatch(wizard, /This browser does not expose|for this site/)
  const storyboard = read('../src/components/SpeechStoryboard.tsx')
  assert.doesNotMatch(storyboard, /`Invalid number for \$\{/)
  const v2 = read('../src/styles/v2-studio.css')
  assert.match(v2, /\.ai-accordion-card\s*\{\s*flex-shrink:\s*0;/)
  assert.match(v2, /\.transport-bar \.transport-loudness-pill/)
  assert.doesNotMatch(v2, /\.transport-bar \.loudness-pill\b/)
  assert.doesNotMatch(v2, /\.latency-calibration-route/)
})
