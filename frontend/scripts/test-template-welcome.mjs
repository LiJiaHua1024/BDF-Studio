import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-template-welcome-'))
symlinkSync(fileURLToPath(new URL('../node_modules', import.meta.url)), join(outDir, 'node_modules'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/welcomeTemplates.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  FIRST_RUN_WELCOME_DISMISSED_KEY,
  isBlankDefaultProject,
  shouldShowFirstRunTemplateWizard,
  builtinTemplateName,
  builtinTemplateDescription,
} = require(join(outDir, 'welcomeTemplates.js'))

function blankProject() {
  return {
    title: 'Untitled BDF Studio Project',
    chord_track: { clips: [] },
    video_track: { clip: null },
    master_effects: [],
    tracks: [{
      type: 'vocal',
      notes: [],
      clips: [],
      midi_clips: [],
      vocal_clips: [],
      breaths: [],
      effects: [],
      unison_voices: [],
      render_path: null,
      reference_voice_path: null,
      automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
    }],
  }
}

test('blank default project detection is strict and content-aware', () => {
  assert.equal(isBlankDefaultProject(blankProject()), true)
  assert.equal(isBlankDefaultProject({ ...blankProject(), title: 'Untitled BDF Studio Project' }), true)
  assert.equal(isBlankDefaultProject({ ...blankProject(), title: 'Renamed' }), false)
  const withNote = blankProject()
  withNote.tracks[0].notes.push({ id: 'n' })
  assert.equal(isBlankDefaultProject(withNote), false)
  const withAutomation = blankProject()
  withAutomation.tracks[0].automation.volume.push({ ticks: 0, value: 1 })
  assert.equal(isBlankDefaultProject(withAutomation), false)
  assert.equal(isBlankDefaultProject(null), false)
})

test('first-run visibility requires fresh/blank workspace and is suppressed after dismissal', () => {
  assert.equal(FIRST_RUN_WELCOME_DISMISSED_KEY, 'bdf_studio_first_run_template_welcome_dismissed')
  assert.equal(shouldShowFirstRunTemplateWizard({ workspaceWasEmpty: true, projectCount: 0, project: blankProject(), dismissed: false }), true)
  assert.equal(shouldShowFirstRunTemplateWizard({ workspaceWasEmpty: false, projectCount: 1, project: blankProject(), dismissed: false }), true)
  assert.equal(shouldShowFirstRunTemplateWizard({ workspaceWasEmpty: false, projectCount: 1, project: blankProject(), dismissed: false, hasCorruptProjects: true }), false)
  assert.equal(shouldShowFirstRunTemplateWizard({ workspaceWasEmpty: false, projectCount: 1, project: blankProject(), dismissed: true }), false)
  assert.equal(shouldShowFirstRunTemplateWizard({ workspaceWasEmpty: false, projectCount: 2, project: blankProject(), dismissed: false }), false)
  const nonblank = blankProject()
  nonblank.tracks[0].clips.push({ id: 'clip' })
  assert.equal(shouldShowFirstRunTemplateWizard({ workspaceWasEmpty: false, projectCount: 1, project: nonblank, dismissed: false }), false)
})

test('built-in template display helpers choose truthful bilingual fields', () => {
  const template = {
    id: 'pop-ballad-4x4',
    name: 'Pop Ballad 4/4',
    name_zh: '流行抒情 4/4',
    description: 'English description',
    description_zh: '中文描述',
  }
  assert.equal(builtinTemplateName(template, 'en'), 'Pop Ballad 4/4')
  assert.equal(builtinTemplateName(template, 'zh-CN'), '流行抒情 4/4')
  assert.equal(builtinTemplateDescription(template, 'zh'), '中文描述')
})

test('template package API and desktop token payloads are wired explicitly', () => {
  const apiSource = readFileSync(new URL('../src/api.ts', import.meta.url), 'utf8')
  assert.match(apiSource, /\/api\/builtin-project-templates/)
  assert.match(apiSource, /\/api\/projects\/builtin-templates\/\$\{encodeURIComponent\(templateId\)\}/)
  assert.match(apiSource, /\/api\/templates\/import/)
  assert.match(apiSource, /\/api\/desktop\/import\/template/)
  assert.match(apiSource, /\/api\/desktop\/export\/template/)
  assert.match(apiSource, /template_id: templateId, target_path: targetPath/)

  const transportSource = readFileSync(new URL('../src/components/TransportBar.tsx', import.meta.url), 'utf8')
  assert.match(transportSource, /templatePackageInputRef/)
  assert.match(transportSource, /accept="\.zip"/)
  assert.match(transportSource, /exportDesktopTemplatePackage\(item\.id, targetPath, desktopSessionToken\(\)\)/)
  assert.match(transportSource, /importDesktopTemplatePackage\(dialog\.path, desktopSessionToken\(\)\)/)
  assert.match(transportSource, /\.bdf-template\.zip/)

  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  assert.match(appSource, /shouldShowFirstRunTemplateWizard/)
  assert.match(appSource, /FirstRunWelcomeCard/)
  assert.match(appSource, /createBuiltinTemplateProject\(templateId, title\)/)
})
