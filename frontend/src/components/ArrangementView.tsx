import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { api, authedFetch, renderFileUrl } from '../api'
import { formatRuntimeMessage, tStatus, tr, useI18n } from '../i18n'
import { DawKnob, DawSelect, DawSlider, SegmentedControl, dawConfirm } from './daw'
import { crossfadeGainAt, crossfadeGainFromIntervals, crossfadeIntervals, midiCrossfadeGainAt, midiCrossfadeIntervals } from '../crossfade'
import type { ArrangementScoreSelection, AudioClip, MidiClip, Note, Project, RenderJob, TimelineState, Track, VocalClip, WarpMarker } from '../types'
import { frozenTrackIsFresh } from '../freeze'
import { gridStepTicks, snapTicksToStep, sliceMidiControllerCurves, type GridSnapMode } from '../types'
import { barForTick, barTicks as musicalBarTicks, beatUnitTicks, isBeatStart, isMeasureStart, signatureAtTick, ticksForBar, secondsBetweenTicks, secondsToTicks, secondsToTicksFrom, tickDurationSeconds, ticksToSeconds } from '../tempo'
import { zoomTimelineAt } from '../timelineZoom'
import { getLiveScrollTicks, subscribeTimelineScroll } from '../timelineScrollStore'
import { closeAudioContextRef } from '../audioContextCleanup'
import { useDismissibleLayer } from '../hooks/useDismissibleLayer'
import { useDevicePixelRatioChange } from '../hooks/useDevicePixelRatioChange'
import { readSystemClipboardTextSafe } from '../clipboard'
import { desktopSessionToken, isDesktopWebView, openDesktopFileDialog, saveDesktopFileDialog } from '../desktopBridge'
import { safeStorageGet, safeStorageSet } from '../safeStorage'
import { chooseArrangementSnapDelta, type ArrangementSnapEdge } from '../arrangementSnap'
import { formatChord, formatPlatformChord, isImeComposing, isShortcutCaptureEvent, matchesShortcut, shortcutBindings } from '../shortcuts'
import { hasActiveTextSelection } from '../clipboard'
import { useShortcutVersion } from '../shortcutHooks'
import { edgeAxisScrollVelocity, edgeScrollDistancePx } from '../edgeAutoScroll'

const LABEL_WIDTH = 0
const RULER_HEIGHT = 24

function tryExtractPcmWavPeaks(
  arrayBuffer: ArrayBuffer,
  bins = 1024,
): { peaks: Float32Array; leftPeaks: Float32Array; rightPeaks: Float32Array; channels: number; durationSeconds: number } | null {
  if (arrayBuffer.byteLength < 44) return null
  const view = new DataView(arrayBuffer)
  if (view.getUint32(0, false) !== 0x52494646 || view.getUint32(8, false) !== 0x57415645) return null
  let offset = 12
  let audioFormat = 0
  let channels = 0
  let sampleRate = 0
  let bitsPerSample = 0
  let dataOffset = -1
  let dataLength = 0
  while (offset + 8 <= arrayBuffer.byteLength) {
    const chunkId = view.getUint32(offset, false)
    const chunkSize = view.getUint32(offset + 4, true)
    const body = offset + 8
    if (chunkId === 0x666d7420 && body + 16 <= arrayBuffer.byteLength) {
      audioFormat = view.getUint16(body, true)
      channels = view.getUint16(body + 2, true)
      sampleRate = view.getUint32(body + 4, true)
      bitsPerSample = view.getUint16(body + 14, true)
    } else if (chunkId === 0x64617461) {
      dataOffset = body
      dataLength = Math.min(chunkSize, arrayBuffer.byteLength - body)
      break
    }
    offset = body + chunkSize + (chunkSize & 1)
  }
  const isPcm = audioFormat === 1 && (bitsPerSample === 16 || bitsPerSample === 24)
  const isFloat = audioFormat === 3 && bitsPerSample === 32
  if ((!isPcm && !isFloat) || channels < 1 || sampleRate < 1 || dataOffset < 0 || dataLength <= 0) return null
  const bytesPerSample = bitsPerSample >> 3
  const frameStride = bytesPerSample * channels
  const totalFrames = Math.floor(dataLength / frameStride)
  if (totalFrames <= 0) return null
  const peaks = new Float32Array(bins)
  const leftPeaks = new Float32Array(bins)
  const rightPeaks = new Float32Array(bins)
  const readSample = (bytePos: number): number => {
    if (audioFormat === 3) return Math.min(1, Math.abs(view.getFloat32(bytePos, true)))
    if (bitsPerSample === 16) return Math.abs(view.getInt16(bytePos, true)) / 32768
    const b0 = view.getUint8(bytePos)
    const b1 = view.getUint8(bytePos + 1)
    const b2 = view.getInt8(bytePos + 2)
    const signed = (b2 << 16) | (b1 << 8) | b0
    return Math.abs(signed) / 8388608
  }
  for (let bin = 0; bin < bins; bin++) {
    const start = Math.floor((bin / bins) * totalFrames)
    const end = Math.max(start + 1, Math.floor(((bin + 1) / bins) * totalFrames))
    const step = Math.max(1, Math.floor((end - start) / 24))
    let peakL = 0
    let peakR = 0
    for (let frame = start; frame < end; frame += step) {
      const pos = dataOffset + frame * frameStride
      const s0 = readSample(pos)
      const s1 = channels > 1 ? readSample(pos + bytesPerSample) : s0
      if (s0 > peakL) peakL = s0
      if (s1 > peakR) peakR = s1
    }
    leftPeaks[bin] = peakL
    rightPeaks[bin] = peakR
    peaks[bin] = Math.max(peakL, peakR)
  }
  return { peaks, leftPeaks, rightPeaks, channels, durationSeconds: totalFrames / sampleRate }
}
const ROW_HEIGHT = 62
const CLIP_TOP_OFFSET = 3
const CLIP_HEADER_HEIGHT = 19
const CLIP_HEADER_BOTTOM = CLIP_TOP_OFFSET + CLIP_HEADER_HEIGHT

function hexChannels(color: string): [number, number, number] {
  const normalized = color.trim().replace('#', '')
  const value = normalized.length === 3 ? normalized.split('').map(ch => ch + ch).join('') : normalized.padEnd(6, '0').slice(0, 6)
  return [parseInt(value.slice(0, 2), 16) || 0, parseInt(value.slice(2, 4), 16) || 0, parseInt(value.slice(4, 6), 16) || 0]
}

function colorAlpha(color: string, alpha: number) {
  const [r, g, b] = hexChannels(color)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function shadeColor(color: string, amount: number) {
  const [r, g, b] = hexChannels(color)
  const mix = (channel: number) => Math.max(0, Math.min(255, Math.round(amount >= 0 ? channel + (255 - channel) * amount : channel * (1 + amount))))
  return `rgb(${mix(r)}, ${mix(g)}, ${mix(b)})`
}

function stereoEnvelopePolygonPath(samples: { xPct: number; peakL: number; peakR: number }[], channel: 'L' | 'R', centerY: number, maxAmp: number, scale = 1): string {
  if (!samples.length) return ''
  const upper: string[] = []
  const lower: string[] = []
  for (let index = 0; index < samples.length; index++) {
    const sample = samples[index]
    const x = (Math.max(0, Math.min(100, sample.xPct)) * 10).toFixed(1)
    const peak = channel === 'L' ? sample.peakL : sample.peakR
    const amp = Math.max(0.7, Math.min(1, peak) * maxAmp * scale)
    upper.push(`${index === 0 ? 'M' : 'L'}${x},${(centerY - amp).toFixed(1)}`)
    lower.push(`L${x},${(centerY + amp).toFixed(1)}`)
  }
  lower.reverse()
  return `${upper.join(' ')} ${lower.join(' ')} Z`
}

function clipTextColor(color: string) {
  const [r, g, b] = hexChannels(color)
  const luminance = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
  return luminance > 0.34 ? '#101216' : '#f3f5f8'
}

function fittedCanvasText(ctx: CanvasRenderingContext2D, text: string, maxWidth: number) {
  if (ctx.measureText(text).width <= maxWidth) return text
  const ellipsis = '…'
  let low = 0
  let high = text.length
  while (low < high) {
    const mid = Math.ceil((low + high) / 2)
    if (ctx.measureText(text.slice(0, mid) + ellipsis).width <= maxWidth) low = mid
    else high = mid - 1
  }
  return low > 0 ? text.slice(0, low) + ellipsis : ''
}
const vocalNoteGroupsCache = new WeakMap<Note[], { ppq: number; length: number; groups: { start: number; end: number; count: number }[] }>()

function vocalNoteGroups(track: Track, ppq: number) {
  const cached = vocalNoteGroupsCache.get(track.notes)
  if (cached && cached.ppq === ppq && cached.length === track.notes.length) return cached.groups
  const groups: { start: number; end: number; count: number }[] = []
  const sorted = [...track.notes].sort((a, b) => a.start_ticks - b.start_ticks)
  for (const note of sorted) {
    const last = groups[groups.length - 1]
    if (last && note.start_ticks - last.end <= ppq * 2) {
      last.end = note.start_ticks + note.duration_ticks
      last.count++
    } else groups.push({ start: note.start_ticks, end: note.start_ticks + note.duration_ticks, count: 1 })
  }
  vocalNoteGroupsCache.set(track.notes, { ppq, length: track.notes.length, groups })
  return groups
}

function drawClipPreviewNotes<T extends { pitch: number }>(
  ctx: CanvasRenderingContext2D,
  notes: T[],
  x: number,
  w: number,
  bodyTop: number,
  bodyH: number,
  canvasWidth: number,
  getStartRatio: (note: T) => number,
  getWidthRatio: (note: T) => number,
) {
  if (!notes.length) return
  let low = notes[0].pitch
  let high = notes[0].pitch
  for (let i = 1; i < notes.length; i++) {
    const p = notes[i].pitch
    if (p < low) low = p
    if (p > high) high = p
  }
  const span = Math.max(8, high - low + 2)
  const centerPitch = (low + high) / 2
  const minPitch = centerPitch - span / 2
  const innerW = Math.max(1, w - 6)
  const step = Math.max(1, Math.floor(notes.length / 260))
  ctx.beginPath()
  for (let i = 0; i < notes.length; i += step) {
    const note = notes[i]
    const nx = x + 3 + Math.max(0, getStartRatio(note)) * innerW
    const nw = Math.max(2, getWidthRatio(note) * innerW)
    if (nx + nw < LABEL_WIDTH || nx > canvasWidth) continue
    const ny = bodyTop + 4 + (1 - (note.pitch - minPitch) / span) * (bodyH - 10)
    ctx.rect(Math.floor(nx), Math.floor(ny), Math.max(2, Math.round(nw)), 2)
  }
  ctx.fill()
}

function vocalClipViews(track: Track, ppq: number) {
  const durable = track.vocal_clips || []
  if (durable.length) {
    return durable.map(clip => ({
      id: clip.id,
      start: clip.start_ticks,
      end: clip.start_ticks + clip.duration_ticks,
      count: track.notes.filter(note => note.clip_id === clip.id).length,
      name: clip.name || 'Vocal Clip',
      disabled: !!clip.disabled,
      color: clip.color || null,
    }))
  }
  return vocalNoteGroups(track, ppq).map(group => ({ id: null as string | null, ...group, name: `${group.count} notes`, disabled: false, color: null as string | null }))
}

function waveformCacheKey(path: string, revision?: number, fingerprint?: string | null) {
  return revision || fingerprint ? `${path}#v${revision || 0}:${fingerprint || 'unversioned'}` : path
}

function vocalWaveformSource(project: Project, track: Track, clip: VocalClip | null, startTicks: number) {
  if (clip?.render_path) {
    return {
      path: clip.render_path,
      cacheKey: waveformCacheKey(clip.render_path, clip.render_revision, clip.render_fingerprint),
      offsetSeconds: Math.max(0, Number(clip.render_preroll_seconds || 0)),
    }
  }
  if (track.render_path) {
    return {
      path: track.render_path,
      cacheKey: waveformCacheKey(track.render_path, track.render_revision, track.render_fingerprint),
      offsetSeconds: ticksToSeconds(project, Math.max(0, startTicks)),
    }
  }
  return null
}

const CLIP_COLORS = ['#7c5cff', '#2fb996', '#e6a23c', '#e45c7a', '#46a3ff', '#9b7e46']

function clampClipFades(clip: { duration_ticks?: number | null; fade_in_ticks?: number; fade_out_ticks?: number }) {
  const dur = Math.max(0, Math.round(clip.duration_ticks || 0))
  const clampedIn = Math.min(Math.max(0, Math.round(clip.fade_in_ticks || 0)), dur)
  const clampedOut = Math.min(Math.max(0, Math.round(clip.fade_out_ticks || 0)), Math.max(0, dur - clampedIn))
  clip.fade_in_ticks = clampedIn
  clip.fade_out_ticks = clampedOut
}
const ACESTEP_STEM_TRACKS = ['woodwinds', 'brass', 'fx', 'synth', 'strings', 'percussion', 'keyboard', 'guitar', 'bass', 'drums', 'backing_vocals', 'vocals']

function defaultExtractStemForTrack(trackType?: string): string {
  return trackType === 'vocal' ? 'vocals' : 'keyboard'
}

function normalizeWarpMode(mode?: string): 'crisp' | 'mixed' | 'smooth' {
  if (mode === 'smooth') return 'smooth'
  if (mode === 'mixed' || mode === 'complex') return 'mixed'
  return 'crisp'
}

const ARRANGEMENT_CLIPBOARD_STORAGE_KEY = 'bdf-studio-arrangement-clipboard-v1'

type ArrangementClipboardSnapshot = {
  audio: { trackId: string; clip: AudioClip; relativeStart: number }[]
  midi: { sourceTrackId: string; sourceTrackType: string; clip: MidiClip; relativeStart: number }[]
  vocalRange: { sourceTrackId: string; notes: Note[]; rangeRelativeStart?: number }[]
  vocalWhole: { sourceTrackId: string; payload: any } | null
}

function isClipboardObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function finiteClipboardNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function validClipboardTimedLyric(value: unknown) {
  return isClipboardObject(value)
    && typeof value.text === 'string'
    && finiteClipboardNumber(value.start) && value.start >= 0
    && finiteClipboardNumber(value.end) && value.end > value.start
}

function validClipboardWarpMarker(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.source_seconds)
    && finiteClipboardNumber(value.target_seconds)
}

function validClipboardAudioClip(value: unknown) {
  if (!isClipboardObject(value) || typeof value.path !== 'string' || !value.path) return false
  if (!finiteClipboardNumber(value.start_ticks) || value.start_ticks < 0) return false
  if (value.duration_ticks !== undefined && value.duration_ticks !== null && (!finiteClipboardNumber(value.duration_ticks) || value.duration_ticks <= 0)) return false
  for (const key of ['offset_ticks', 'fade_in_ticks', 'fade_out_ticks']) {
    if (value[key] !== undefined && (!finiteClipboardNumber(value[key]) || value[key] < 0)) return false
  }
  if (value.transcribed_lyrics !== undefined && (!Array.isArray(value.transcribed_lyrics) || !value.transcribed_lyrics.every(validClipboardTimedLyric))) return false
  for (const key of ['beat_times', 'downbeat_times']) {
    if (value[key] !== undefined && (!Array.isArray(value[key]) || !value[key].every(finiteClipboardNumber))) return false
  }
  if (value.processing_history !== undefined && (!Array.isArray(value.processing_history) || !value.processing_history.every(isClipboardObject))) return false
  if (value.warp_markers !== undefined && (!Array.isArray(value.warp_markers) || !value.warp_markers.every(validClipboardWarpMarker))) return false
  if (value.warp_source !== undefined && value.warp_source !== null && !isClipboardObject(value.warp_source)) return false
  return true
}

function clipboardIntegerInRange(value: unknown, low: number, high: number): value is number {
  return Number.isInteger(value) && typeof value === 'number' && value >= low && value <= high
}

function validClipboardMidiNote(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.start_ticks) && value.start_ticks >= 0
    && finiteClipboardNumber(value.duration_ticks) && value.duration_ticks > 0
    && clipboardIntegerInRange(value.pitch, 0, 127)
    && (value.velocity === undefined || clipboardIntegerInRange(value.velocity, 1, 127))
    && (value.articulation === undefined || ['smart', 'general', 'legato', 'glissando', 'pizzicato', 'tremolo', 'scoop', 'arp-fall', 'mute'].includes(String(value.articulation)))
}

function validClipboardControllerPoint(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.tick) && value.tick >= 0
    && Number.isInteger(value.value)
}

function validClipboardMidiClip(value: unknown) {
  if (!isClipboardObject(value)) return false
  if (!finiteClipboardNumber(value.start_ticks) || value.start_ticks < 0) return false
  if (!finiteClipboardNumber(value.duration_ticks) || value.duration_ticks <= 0) return false
  if (!Array.isArray(value.notes) || !value.notes.every(validClipboardMidiNote)) return false
  if (value.controller_curves !== undefined) {
    if (!isClipboardObject(value.controller_curves)) return false
    for (const [key, points] of Object.entries(value.controller_curves)) {
      if (!Array.isArray(points) || !points.every(validClipboardControllerPoint)) return false
      const pitchBend = key === 'pitch_bend'
      const expression = ['vibrato', 'brightness', 'volume', 'attack'].includes(key)
      const cc = /^cc(?:[0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])$/.test(key)
      if (!pitchBend && !expression && !cc) return false
      for (const point of points as unknown[]) {
        const pointValue = (point as { value?: number }).value
        if (!Number.isInteger(pointValue) || (pitchBend ? pointValue < -8192 || pointValue > 8191 : pointValue < 0 || pointValue > 127)) return false
      }
    }
  }
  return true
}

function validClipboardPhoneme(value: unknown) {
  return isClipboardObject(value)
    && typeof value.symbol === 'string'
    && (value.start_ms === undefined || finiteClipboardNumber(value.start_ms))
    && (value.duration_ms === undefined || finiteClipboardNumber(value.duration_ms))
    && (value.is_vowel === undefined || typeof value.is_vowel === 'boolean')
    && (value.locked === undefined || typeof value.locked === 'boolean')
}

function validClipboardPitchPoint(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.offset_ms)
    && finiteClipboardNumber(value.cents)
}

function validClipboardVibrato(value: unknown) {
  if (value === undefined || value === null) return true
  if (!isClipboardObject(value)) return false
  return ['start_ratio', 'depth_cents', 'frequency_hz', 'phase', 'attack_ratio', 'release_ratio'].every(key => (
    value[key] === undefined || finiteClipboardNumber(value[key])
  ))
}

function validClipboardVocalNote(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.start_ticks) && value.start_ticks >= 0
    && finiteClipboardNumber(value.duration_ticks) && value.duration_ticks > 0
    && clipboardIntegerInRange(value.pitch, 0, 127)
    && (value.lyric === undefined || typeof value.lyric === 'string')
    && (value.velocity === undefined || Number.isInteger(value.velocity))
    && (value.phonemes === undefined || (Array.isArray(value.phonemes) && value.phonemes.every(validClipboardPhoneme)))
    && (value.pitch_curve === undefined || (Array.isArray(value.pitch_curve) && value.pitch_curve.every(validClipboardPitchPoint)))
    && validClipboardVibrato(value.vibrato)
    && (value.techniques === undefined || (Array.isArray(value.techniques) && value.techniques.every(item => typeof item === 'string')))
}

function validClipboardBreath(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.start_ticks) && value.start_ticks >= 0
    && (value.duration_ticks === undefined || (finiteClipboardNumber(value.duration_ticks) && value.duration_ticks > 0))
    && (value.intensity === undefined || (finiteClipboardNumber(value.intensity) && value.intensity >= 0 && value.intensity <= 2))
    && (value.timbre === undefined || value.timbre === 'soft' || value.timbre === 'natural' || value.timbre === 'strong')
}

function validClipboardEnvelopePoint(value: unknown) {
  return isClipboardObject(value)
    && finiteClipboardNumber(value.ticks) && value.ticks >= 0
    && finiteClipboardNumber(value.value)
    && (value.curve === undefined || typeof value.curve === 'string')
}

function validClipboardWholeVocalAutomation(value: unknown) {
  if (value === undefined) return true
  if (!isClipboardObject(value)) return false
  return ['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender'].every(lane => (
    value[lane] === undefined || (Array.isArray(value[lane]) && value[lane].every(validClipboardEnvelopePoint))
  ))
}

function validClipboardWholeVocalPayload(value: unknown) {
  if (!isClipboardObject(value) || !isClipboardObject(value.clip)) return false
  if (!finiteClipboardNumber(value.clip.duration_ticks) || value.clip.duration_ticks <= 0) return false
  if (!validClipboardWholeVocalAutomation(value.clip.automation)) return false
  if (value.notes !== undefined && (!Array.isArray(value.notes) || !value.notes.every(validClipboardVocalNote))) return false
  if (value.breaths !== undefined && (!Array.isArray(value.breaths) || !value.breaths.every(validClipboardBreath))) return false
  return true
}

const ARRANGEMENT_SYSTEM_CLIPBOARD_KIND = 'bdf-studio-arrangement-clipboard'

function arrangementClipboardSystemPayload(snapshot: ArrangementClipboardSnapshot) {
  return {
    application: 'bdf-studio',
    kind: ARRANGEMENT_SYSTEM_CLIPBOARD_KIND,
    version: 1,
    ...snapshot,
  }
}

function validArrangementClipboardSnapshotData(value: unknown): value is ArrangementClipboardSnapshot {
  if (!isClipboardObject(value) || value.version !== 1) return false
  const audioValid = Array.isArray(value.audio) && value.audio.every(item => (
    isClipboardObject(item) && typeof item.trackId === 'string' && validClipboardAudioClip(item.clip) && finiteClipboardNumber(item.relativeStart)
  ))
  const midiValid = Array.isArray(value.midi) && value.midi.every(item => (
    isClipboardObject(item) && typeof item.sourceTrackId === 'string' && typeof item.sourceTrackType === 'string'
    && validClipboardMidiClip(item.clip) && finiteClipboardNumber(item.relativeStart)
  ))
  const vocalRangeValid = Array.isArray(value.vocalRange) && value.vocalRange.every(item => (
    isClipboardObject(item) && typeof item.sourceTrackId === 'string' && Array.isArray(item.notes) && item.notes.length > 0 && item.notes.every(validClipboardVocalNote)
    && (item.rangeRelativeStart === undefined || finiteClipboardNumber(item.rangeRelativeStart))
  ))
  const vocalWholeValid = value.vocalWhole === null || (isClipboardObject(value.vocalWhole) && typeof value.vocalWhole.sourceTrackId === 'string' && validClipboardWholeVocalPayload(value.vocalWhole.payload))
  if (!audioValid || !midiValid || !vocalRangeValid || !vocalWholeValid) return false
  const snapshot = value as unknown as ArrangementClipboardSnapshot
  return Boolean(snapshot.audio.length || snapshot.midi.length || snapshot.vocalRange.length || snapshot.vocalWhole)
}

async function readSystemArrangementClipboard(): Promise<{ snapshot: ArrangementClipboardSnapshot | null; error: string }> {
  try {
    const text = await readSystemClipboardTextSafe()
    if (!text) return { snapshot: null, error: '' }
    if (!text.includes(ARRANGEMENT_SYSTEM_CLIPBOARD_KIND)) return { snapshot: null, error: '' }
    let parsed: unknown
    try {
      parsed = JSON.parse(text)
    } catch {
      return { snapshot: null, error: tr('system clipboard contains malformed BDF Studio arrangement data; paste was not changed') }
    }
    if (!isClipboardObject(parsed) || parsed.application !== 'bdf-studio' || parsed.kind !== ARRANGEMENT_SYSTEM_CLIPBOARD_KIND) return { snapshot: null, error: '' }
    const snapshot = {
      version: parsed.version,
      audio: parsed.audio,
      midi: parsed.midi,
      vocalRange: parsed.vocalRange,
      vocalWhole: parsed.vocalWhole,
    }
    if (!validArrangementClipboardSnapshotData(snapshot)) {
      return { snapshot: null, error: tr('system clipboard contains invalid BDF Studio arrangement data; paste was not changed') }
    }
    return {
      snapshot: {
        audio: snapshot.audio,
        midi: snapshot.midi,
        vocalRange: snapshot.vocalRange,
        vocalWhole: snapshot.vocalWhole,
      },
      error: '',
    }
  } catch {
    // Clipboard permissions/security context are optional; internal clipboard remains the fallback.
    return { snapshot: null, error: '' }
  }
}

function loadArrangementClipboard(): ArrangementClipboardSnapshot {
  const empty: ArrangementClipboardSnapshot = { audio: [], midi: [], vocalRange: [], vocalWhole: null }
  try {
    const raw = safeStorageGet(ARRANGEMENT_CLIPBOARD_STORAGE_KEY)
    if (!raw) return empty
    const parsed = JSON.parse(raw)
    if (!parsed || parsed.version !== 1) return empty
    return {
      audio: Array.isArray(parsed.audio) ? parsed.audio.filter((item: unknown) => (
        isClipboardObject(item) && typeof item.trackId === 'string' && validClipboardAudioClip(item.clip) && finiteClipboardNumber(item.relativeStart)
      )) as ArrangementClipboardSnapshot['audio'] : [],
      midi: Array.isArray(parsed.midi) ? parsed.midi.filter((item: unknown) => (
        isClipboardObject(item) && typeof item.sourceTrackId === 'string' && typeof item.sourceTrackType === 'string'
        && validClipboardMidiClip(item.clip) && finiteClipboardNumber(item.relativeStart)
      )) as ArrangementClipboardSnapshot['midi'] : [],
      vocalRange: Array.isArray(parsed.vocalRange) ? parsed.vocalRange.filter((item: unknown) => (
        isClipboardObject(item) && typeof item.sourceTrackId === 'string' && Array.isArray(item.notes) && item.notes.length > 0 && item.notes.every(validClipboardVocalNote)
        && (item.rangeRelativeStart === undefined || finiteClipboardNumber(item.rangeRelativeStart))
      )) as ArrangementClipboardSnapshot['vocalRange'] : [],
      vocalWhole: isClipboardObject(parsed.vocalWhole) && typeof parsed.vocalWhole.sourceTrackId === 'string' && validClipboardWholeVocalPayload(parsed.vocalWhole.payload)
        ? parsed.vocalWhole as ArrangementClipboardSnapshot['vocalWhole']
        : null,
    }
  } catch {
    return empty
  }
}

interface Props {
  project: Project
  renderJobs?: RenderJob[]
  selectedTrackId?: string
  playheadTicks: number
  editorAnchorTicks?: number
  audioEditorRequest?: { trackId: string; clipId: string; nonce: number } | null
  audioEditorToggleRequest?: { trackId: string; clipId: string; nonce: number } | null
  audioEditorCloseNonce?: number
  clipEditorWinnerKind?: 'audio' | 'midi' | 'vocal' | null
  clipEditorWinnerTrackId?: string
  clipEditorWinnerClipId?: string
  clipEditorWinnerRevision?: number
  audioEditorDock?: HTMLDivElement | null
  onAudioEditorOwnerChange?(owner: { trackId: string; clipId: string; anchorTicks: number } | null): void
  onSelect(trackId: string): void
  onSeek(ticks: number): void
  beginTransaction(explicitBase?: Project): void
  endTransaction(): void
  cancelTransaction?(): void
  updateProject(mutator: (project: Project) => void, transient?: boolean, skipSave?: boolean, undoKey?: string): void
  timeline: TimelineState
  onTimelineChange(timeline: TimelineState, options?: { systemGenerated?: boolean; sourceId?: string }): void
  repaintRange: { start: number; end: number }
  onRepaintRange(range: { start: number; end: number }): void
  loopRange?: { start: number; end: number } | null
  loopEnabled?: boolean
  onLoopRange(range: { start: number; end: number } | null): void
  onLoopToggle?(): void
  onSelectClip?(clip: AudioClip): void
  onSelectMidiClip?(trackId: string, clipId: string): void
  onSelectVocalClip?(trackId: string, clipId: string): void
  onOpenEditor?(): void
  selectedMidiClipId?: string
  selectedVocalClipId?: string
  onScoreSelectionChange?(selection: ArrangementScoreSelection | null): void
  voicePlacement?: { id: string; name: string; path: string } | null
  onVoicePlacementChange?(voice: { id: string; name: string; path: string } | null): void
  onFlushSave?: () => Promise<boolean>
  onProjectAdopted?(project: Project, undoBase?: Project): void
  onBounceInPlace?(trackId: string, clipId: string | null, destination: 'replace' | 'new_track'): Promise<void>
}

interface DragState {
  kind: 'clip' | 'notes' | 'trim-left' | 'trim-right' | 'stretch-right' | 'fade-in' | 'fade-out' | 'slip' | 'midi-clip' | 'midi-resize' | 'midi-fade-in' | 'midi-fade-out' | 'range-move' | 'vocal-range-move' | 'vocal-clip' | 'vocal-resize-left' | 'vocal-resize-right'
  trackId: string
  startX: number
  startY: number
  clipId?: string
  originalStart: number
  originalDuration?: number
  originalOffset?: number
  originalOutputOffset?: number
  originalOutputGraphEndTicks?: number
  originalFade?: number
  originalFadeIn?: number
  originalFadeOut?: number
  pairedClipId?: string
  pairedOriginalFade?: number
  originalMidiSourceType?: Track['type']
  noteOriginals?: Record<string, number>
  breathOriginals?: Record<string, number>
  automationOriginals?: Record<string, { ticks: number; [key: string]: any }[]>
  clipOriginals?: { trackId: string; trackIndex: number; clipId: string; startTicks: number; durationTicks: number }[]
  clipAssignments?: Record<string, string>
  rangeStartTicks?: number
  rangeEndTicks?: number
  rangeItems?: RangeClipItem[]
  rangePieces?: { trackId: string; kind: 'audio' | 'midi'; clipId: string; originalStart: number }[]
  rangeSplitDone?: boolean
  rangeDeltaTicks?: number
  rangeTrackDelta?: number
  rangeSourceKind?: 'audio' | 'midi'
  vocalTrackIds?: string[]
  mediaTrackIds?: string[]
}

interface RangeClipItem {
  trackId: string
  clipId: string
  kind: 'audio' | 'midi'
}

interface RangeSelectionState {
  startTicks: number
  endTicks: number
  items: RangeClipItem[]
  scoreTrackIds?: string[]
}

interface WaveformData {
  peaks: Float32Array
  leftPeaks: Float32Array
  rightPeaks: Float32Array
  channels: number
  durationSeconds: number
}

export default function ArrangementView(props: Props) {
  const { locale, t } = useI18n()
  useShortcutVersion()
  const bindingHint = (id: string) => shortcutBindings(id).map(formatChord).join(' / ')
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const wrapSizeRef = useRef({ width: 0, height: 0 })
  const [wrapResizeVersion, setWrapResizeVersion] = useState(0)
  const arrangementRef = useRef<HTMLDivElement | null>(null)
  const clipEditorRef = useRef<HTMLDivElement | null>(null)
  const [arrangementScrollTop, setArrangementScrollTop] = useState(0)
  const [snapGuideTicks, setSnapGuideTicks] = useState<number | null>(null)
  const scrollTicksRef = useRef(props.timeline.scrollTicks)
  const prevPropScrollRef = useRef(props.timeline.scrollTicks)
  if (prevPropScrollRef.current !== props.timeline.scrollTicks) {
    prevPropScrollRef.current = props.timeline.scrollTicks
    scrollTicksRef.current = props.timeline.scrollTicks
  }
  const pxPerBeat = props.timeline.pxPerBeat
  const drawRef = useRef<() => void>(() => {})
  const playheadOverlayRef = useRef<HTMLDivElement | null>(null)
  const playheadTicksRef = useRef(props.playheadTicks)
  playheadTicksRef.current = props.playheadTicks
  const ppqRef = useRef(props.project.ppq)
  ppqRef.current = props.project.ppq
  const projectIdRef = useRef(props.project.id)
  const projectEpochRef = useRef(0)
  if (projectIdRef.current !== props.project.id) {
    projectIdRef.current = props.project.id
    projectEpochRef.current += 1
  }
  const projectRef = useRef(props.project)
  projectRef.current = props.project
  function commitAsyncServerMutation(
    targetProjectId: string,
    undoBase: Project,
    mutator: (project: Project) => void,
    expectedEpoch: number,
  ): boolean {
    if (projectIdRef.current !== targetProjectId) return false
    if (projectEpochRef.current !== expectedEpoch) return false
    props.beginTransaction(undoBase)
    try {
      props.updateProject(project => {
        if (project.id !== targetProjectId) return
        mutator(project)
      }, true)
    } finally {
      props.endTransaction()
    }
    return true
  }
  const pxPerBeatRef = useRef(pxPerBeat)
  pxPerBeatRef.current = pxPerBeat
  const dragRef = useRef<DragState | null>(null)
  const edgePointerRef = useRef<{ clientX: number; clientY: number; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean } | null>(null)
  const edgeScrollTicksRef = useRef(props.timeline.scrollTicks)
  const edgeScrollApplyRef = useRef<(deltaTicks: number) => number>(() => 0)
  const edgeScrollRafRef = useRef(0)
  const startEdgeScrollLoopRef = useRef<() => void>(() => {})
  const arrangementDragUpdateRef = useRef<(clientX: number, clientY: number, ctrlKey?: boolean, metaKey?: boolean, shiftKey?: boolean, altKey?: boolean) => void>(() => {})
  const repaintDragRef = useRef<{ anchorTicks: number; currentTicks: number } | null>(null)
  const loopDragRef = useRef<{ mode: 'create' | 'move' | 'resize-start' | 'resize-end'; anchorTicks: number; startX: number; moved: boolean; originalStart?: number; originalEnd?: number } | null>(null)
  const [waveforms, setWaveforms] = useState<Record<string, WaveformData>>({})
  const [waveformFailures, setWaveformFailures] = useState<Record<string, boolean>>({})
  const [waveformRetryNonce, setWaveformRetryNonce] = useState(0)
  const [menu, setMenu] = useState<{ x: number; y: number; trackId: string; clipId: string | null; midiClipId?: string | null; vocalClipId?: string | null; ticks: number } | null>(null)
  const arrangementMenuRef = useRef<HTMLDivElement | null>(null)
  useDismissibleLayer(Boolean(menu), () => setMenu(null), arrangementMenuRef)
  const [clipEditorTarget, setClipEditorTarget] = useState<{ trackId: string; clipId: string } | null>(null)
  const clipEditorOpenedAnchorRef = useRef(0)
  const clipEditorOpenedWinnerRevisionRef = useRef(0)

  function canOpenAudioClipEditor(track: Track | undefined, clip: AudioClip | undefined): boolean {
    if (!track || !clip) return false
    if (track.type === 'audio' || track.type === 'accompaniment') return true
    return Boolean(track.frozen?.audio_clip_id) && track.frozen?.audio_clip_id === clip.id && frozenTrackIsFresh(props.project, track)
  }

  useEffect(() => {
    const request = props.audioEditorRequest
    if (!request) return
    const track = props.project.tracks.find(item => item.id === request.trackId)
    const clip = track?.clips.find(item => item.id === request.clipId)
    if (canOpenAudioClipEditor(track, clip)) {
      clipEditorOpenedAnchorRef.current = props.editorAnchorTicks ?? props.playheadTicks
      clipEditorOpenedWinnerRevisionRef.current = props.clipEditorWinnerRevision || 0
      setClipEditorTarget({ trackId: track!.id, clipId: clip!.id })
    }
  }, [props.audioEditorRequest])

  useEffect(() => {
    const request = props.audioEditorToggleRequest
    if (!request) return
    const track = props.project.tracks.find(item => item.id === request.trackId)
    const clip = track?.clips.find(item => item.id === request.clipId)
    if (!canOpenAudioClipEditor(track, clip)) return
    clipEditorOpenedAnchorRef.current = props.editorAnchorTicks ?? props.playheadTicks
    clipEditorOpenedWinnerRevisionRef.current = props.clipEditorWinnerRevision || 0
    setClipEditorTarget(current => current?.trackId === track!.id && current.clipId === clip!.id ? null : { trackId: track!.id, clipId: clip!.id })
  }, [props.audioEditorToggleRequest])

  useEffect(() => {
    if (!clipEditorTarget) return
    const track = props.project.tracks.find(item => item.id === clipEditorTarget.trackId)
    const clip = track?.clips.find(item => item.id === clipEditorTarget.clipId)
    if (!canOpenAudioClipEditor(track, clip)) {
      setClipEditorTarget(null)
    }
  }, [props.project, clipEditorTarget])

  useEffect(() => {
    props.onAudioEditorOwnerChange?.(clipEditorTarget ? { ...clipEditorTarget, anchorTicks: clipEditorOpenedAnchorRef.current } : null)
  }, [clipEditorTarget])

  useEffect(() => {
    if (!props.audioEditorCloseNonce) return
    setClipEditorTarget(null)
  }, [props.audioEditorCloseNonce])

  useEffect(() => {
    if (!clipEditorTarget) return
    const anchorTicks = props.editorAnchorTicks ?? props.playheadTicks
    const winnerRevision = props.clipEditorWinnerRevision || 0
    if (anchorTicks === clipEditorOpenedAnchorRef.current && winnerRevision === clipEditorOpenedWinnerRevisionRef.current) return
    const winnerTrack = props.project.tracks.find(item => item.id === props.clipEditorWinnerTrackId)
    const winnerClip = winnerTrack?.clips.find(item => item.id === props.clipEditorWinnerClipId)
    if (props.clipEditorWinnerKind === 'audio' && winnerTrack && winnerClip) {
      if (winnerClip.id !== clipEditorTarget.clipId || winnerTrack.id !== clipEditorTarget.trackId) {
        clipEditorOpenedAnchorRef.current = anchorTicks
        clipEditorOpenedWinnerRevisionRef.current = winnerRevision
        setClipEditorTarget({ trackId: winnerTrack.id, clipId: winnerClip.id })
      }
      return
    }
    if (props.clipEditorWinnerKind === 'midi' || props.clipEditorWinnerKind === 'vocal') {
      clipEditorOpenedAnchorRef.current = anchorTicks
      clipEditorOpenedWinnerRevisionRef.current = winnerRevision
      setClipEditorTarget(null)
    }
  }, [props.editorAnchorTicks, props.playheadTicks, props.project, props.clipEditorWinnerKind, props.clipEditorWinnerTrackId, props.clipEditorWinnerClipId, props.clipEditorWinnerRevision, clipEditorTarget])
  const [selectedClips, setSelectedClips] = useState<{ trackId: string; clipId: string }[]>([])
  const [marquee, setMarquee] = useState<{ startX: number; startY: number; currentX: number; currentY: number; additive: boolean } | null>(null)
  const marqueeRef = useRef(marquee)
  marqueeRef.current = marquee
  const [rangeSelection, setRangeSelection] = useState<RangeSelectionState | null>(null)
  const [vocalRangeDragPreview, setVocalRangeDragPreview] = useState<{ startTicks: number; endTicks: number; deltaTicks: number; trackIds: string[] } | null>(null)

  const coveredSelectionTrackIds = rangeSelection ? [...new Set([...(rangeSelection.scoreTrackIds || []), ...rangeSelection.items.map(item => item.trackId)])].sort() : []
  const scoreSelectionKey = rangeSelection ? `${rangeSelection.startTicks}:${rangeSelection.endTicks}:${scoreExportTrackIds(rangeSelection).join(',')}:${coveredSelectionTrackIds.join(',')}` : ''
  useEffect(() => {
    if (!rangeSelection) {
      props.onScoreSelectionChange?.(null)
      return
    }
    const trackIds = scoreExportTrackIds(rangeSelection)
    const coveredTrackIds = [...new Set([...(rangeSelection.scoreTrackIds || []), ...rangeSelection.items.map(item => item.trackId)])].sort()
    props.onScoreSelectionChange?.(trackIds.length || coveredTrackIds.length ? { startTicks: rangeSelection.startTicks, endTicks: rangeSelection.endTicks, trackIds, coveredTrackIds } : null)
  }, [scoreSelectionKey])
  const arrangementHoverRef = useRef(false)
  const mediaDropIndicatorRef = useRef<HTMLDivElement | null>(null)
  const [clipProcessing, setClipProcessing] = useState('')
  const [clipToolError, setClipToolError] = useState('')
  const [clipToolNotice, setClipToolNotice] = useState('')
  const [warpDragPreview, setWarpDragPreview] = useState<{ clipId: string; markerId: string; targetSeconds: number; targets?: Record<string, number> } | null>(null)
  const [warpMarkerSelection, setWarpMarkerSelection] = useState<{ clipId: string; ids: string[]; anchorId?: string } | null>(null)
  const [clipEditorMenu, setClipEditorMenu] = useState<{ x: number; y: number; trackId: string; clipId: string; targetSeconds: number; markerId?: string } | null>(null)
  const clipEditorMenuRef = useRef<HTMLDivElement | null>(null)
  useDismissibleLayer(Boolean(clipEditorMenu), () => setClipEditorMenu(null), clipEditorMenuRef)
  const [clipExtractTrack, setClipExtractTrack] = useState('vocals')
  const [clipEditorViews, setClipEditorViews] = useState<Record<string, { start: number; zoom: number }>>({})
  const [pitchShiftDraft, setPitchShiftDraft] = useState(0)
  const [formantShiftDraft, setFormantShiftDraft] = useState(0)
  const [gainDraft, setGainDraft] = useState('0')
  const gainInputFocusedRef = useRef(false)
  const [audioToolsOpen, setAudioToolsOpen] = useState(false)
  const audioToolsTriggerRef = useRef<HTMLButtonElement | null>(null)
  const audioToolsPopoverRef = useRef<HTMLDivElement | null>(null)
  useDismissibleLayer(audioToolsOpen, () => setAudioToolsOpen(false), [audioToolsTriggerRef, audioToolsPopoverRef])
  const pitchShiftInputRef = useRef<HTMLInputElement | null>(null)
  const formantShiftInputRef = useRef<HTMLInputElement | null>(null)

  const activeEditorClip = clipEditorTarget
    ? props.project.tracks.find(item => item.id === clipEditorTarget.trackId)?.clips.find(item => item.id === clipEditorTarget.clipId)
    : undefined
  const activeEditorGain = activeEditorClip?.gain_db || 0

  useEffect(() => {
    gainInputFocusedRef.current = false
    setPitchShiftDraft(0)
    setFormantShiftDraft(0)
    if (pitchShiftInputRef.current) pitchShiftInputRef.current.value = '0'
    if (formantShiftInputRef.current) formantShiftInputRef.current.value = '0'
    setAudioToolsOpen(false)
    if (clipEditorTarget) {
      const targetTrack = props.project.tracks.find(item => item.id === clipEditorTarget.trackId)
      if (targetTrack && targetTrack.type !== 'vocal') {
        setClipExtractTrack(defaultExtractStemForTrack(targetTrack.type))
      } else {
        setClipExtractTrack('vocals')
      }
    }
  }, [clipEditorTarget?.clipId])

  useEffect(() => {
    if (!gainInputFocusedRef.current) setGainDraft(String(activeEditorGain))
  }, [clipEditorTarget?.clipId, activeEditorGain])

  useEffect(() => {
    setWarpMarkerSelection(current => (current && clipEditorTarget && current.clipId === clipEditorTarget.clipId ? current : null))
  }, [clipEditorTarget?.trackId, clipEditorTarget?.clipId])
  const stretchInputRef = useRef<HTMLInputElement | null>(null)
  const bpmInputRef = useRef<HTMLInputElement | null>(null)
  const bounceSeqRef = useRef(0)
  const midiImportTargetRef = useRef<{ projectId: string; trackId: string; ticks: number } | null>(null)
  const prevProjectIdRef = useRef(props.project.id)
  useEffect(() => {
    if (prevProjectIdRef.current === props.project.id) return
    prevProjectIdRef.current = props.project.id
    bounceSeqRef.current += 1
    gainInputFocusedRef.current = false
    midiImportTargetRef.current = null
    setRangeSelection(null)
    setSelectedClips([])
    setClipEditorTarget(null)
    setWarpMarkerSelection(null)
    setMenu(null)
    setClipEditorMenu(null)
    setClipToolError('')
    setClipToolNotice('')
    setVocalRangeDragPreview(null)
    setMarquee(null)
    setWaveformFailures({})
    setClipProcessing('')
    setWarpDragPreview(null)
    setSnapGuideTicks(null)
    dragRef.current = null
    loopDragRef.current = null
    repaintDragRef.current = null
    for (const cleanup of Array.from(activeWindowDragCleanupsRef.current)) cleanup()
  }, [props.project.id])

  function retryWaveform(cacheKey: string) {
    if (!cacheKey) return
    waveformCache.current.delete(cacheKey)
    setWaveformFailures(current => {
      if (!current[cacheKey]) return current
      const next = { ...current }
      delete next[cacheKey]
      return next
    })
    setWaveformRetryNonce(count => count + 1)
  }
  const mediaDropLeaveTimer = useRef<number | null>(null)
  const [initialArrangementClipboard] = useState(loadArrangementClipboard)
  const clipClipboardRef = useRef(initialArrangementClipboard.audio)
  const vocalRangeClipboardRef = useRef(initialArrangementClipboard.vocalRange)
  const vocalWholeClipClipboardRef = useRef(initialArrangementClipboard.vocalWhole)
  const midiClipClipboardRef = useRef(initialArrangementClipboard.midi)
  const midiImportInputRef = useRef<HTMLInputElement | null>(null)
  const [, setClipClipboardVersion] = useState(0)

  function persistArrangementClipboard() {
    const snapshot: ArrangementClipboardSnapshot = {
      audio: clipClipboardRef.current,
      midi: midiClipClipboardRef.current,
      vocalRange: vocalRangeClipboardRef.current,
      vocalWhole: vocalWholeClipClipboardRef.current,
    }
    safeStorageSet(ARRANGEMENT_CLIPBOARD_STORAGE_KEY, JSON.stringify({ version: 1, ...snapshot }))
    try {
      if (navigator.clipboard?.writeText) {
        void navigator.clipboard.writeText(JSON.stringify(arrangementClipboardSystemPayload(snapshot))).catch(() => {})
      }
    } catch {
      // System clipboard access is best-effort; browser-local clipboard semantics remain authoritative fallback.
    }
  }
  const waveformCache = useRef(new Map<string, Promise<WaveformData>>())
  const audioContextRef = useRef<AudioContext | null>(null)
  const ppq = props.project.ppq
  const snapGrid = gridStepTicks(props.timeline, ppq, false) ?? Math.max(1, Math.round(ppq / 4))
  const musicalSnapStep = gridStepTicks(props.timeline, ppq, true)
  const snapMusicalTicks = (ticks: number) => snapTicksToStep(ticks, musicalSnapStep)
  const snapMusicalDelta = (ticks: number) => musicalSnapStep === null ? Math.round(ticks) : Math.round(ticks / musicalSnapStep) * musicalSnapStep


  function movingClipSnapGeometry(drag: DragState): { edges: ArrangementSnapEdge[]; movingClipIds: Set<string> } {
    const movingClipIds = new Set<string>()
    const edges: ArrangementSnapEdge[] = []
    const pushClip = (clipId: string | undefined, startTicks: number | undefined, durationTicks: number | undefined) => {
      if (!clipId || startTicks === undefined || durationTicks === undefined || !Number.isFinite(startTicks) || !Number.isFinite(durationTicks)) return
      movingClipIds.add(clipId)
      edges.push({ ticks: startTicks }, { ticks: startTicks + durationTicks })
    }
    if (drag.kind === 'clip') {
      if (drag.clipOriginals?.length) {
        for (const original of drag.clipOriginals) pushClip(original.clipId, original.startTicks, original.durationTicks)
      } else {
        pushClip(drag.clipId, drag.originalStart, drag.originalDuration)
      }
    } else if (drag.kind === 'midi-clip' || drag.kind === 'vocal-clip') {
      pushClip(drag.clipId, drag.originalStart, drag.originalDuration)
    }
    return { edges, movingClipIds }
  }

  function arrangementReferenceClipEdges(movingClipIds: Set<string>): ArrangementSnapEdge[] {
    const edges: ArrangementSnapEdge[] = []
    const push = (clipId: string | undefined, startTicks: number, durationTicks: number) => {
      if (!clipId || movingClipIds.has(clipId) || !Number.isFinite(startTicks) || !Number.isFinite(durationTicks) || durationTicks <= 0) return
      edges.push({ ticks: startTicks }, { ticks: startTicks + durationTicks })
    }
    for (const track of props.project.tracks) {
      for (const clip of hitAudioClipList(track)) push(clip.id, clip.start_ticks, clipDuration(clip))
      for (const clip of track.midi_clips || []) push(clip.id, clip.start_ticks, clip.duration_ticks)
      for (const clip of track.vocal_clips || []) push(clip.id, clip.start_ticks, clip.duration_ticks)
    }
    return edges
  }

  function arrangementDragSnapDelta(drag: DragState, rawDeltaTicks: number, temporaryBypass: boolean) {
    const geometry = movingClipSnapGeometry(drag)
    const result = chooseArrangementSnapDelta({
      rawDeltaTicks,
      gridDeltaTicks: snapMusicalDelta(rawDeltaTicks),
      thresholdTicks: (8 / Math.max(1, pxPerBeat)) * ppq,
      snappingEnabled: !temporaryBypass && musicalSnapStep !== null && geometry.edges.length > 0,
      movingEdges: geometry.edges,
      referenceEdges: arrangementReferenceClipEdges(geometry.movingClipIds),
    })
    if (geometry.edges.length) setSnapGuideTicks(result.guideTicks)
    return result.deltaTicks
  }

  const xForTick = (ticks: number) => LABEL_WIDTH + ((ticks - scrollTicksRef.current) / ppq) * pxPerBeat
  const tickForX = (x: number) => Math.max(0, Math.round(scrollTicksRef.current + ((x - LABEL_WIDTH) / pxPerBeat) * ppq))

  edgeScrollApplyRef.current = deltaTicks => {
    if (!Number.isFinite(deltaTicks) || deltaTicks === 0) return 0
    const current = edgeScrollTicksRef.current
    const next = Math.max(0, current + deltaTicks)
    const applied = next - current
    if (!applied) return 0
    edgeScrollTicksRef.current = next
    const deltaPx = (applied / ppq) * pxPerBeat
    if (dragRef.current) dragRef.current.startX -= deltaPx
    if (loopDragRef.current) loopDragRef.current.startX -= deltaPx
    setMarquee(currentMarquee => currentMarquee ? { ...currentMarquee, startX: currentMarquee.startX - deltaPx } : currentMarquee)
    // Edge auto-scroll is a user drag gesture; suspend follow-playback so the two scroll loops never fight (fe-arrange-04).
    props.onTimelineChange({ ...props.timeline, scrollTicks: next }, { systemGenerated: false, sourceId: 'arrangement-edge-scroll' })
    return applied
  }

  useEffect(() => {
    edgeScrollTicksRef.current = props.timeline.scrollTicks
  }, [props.timeline.scrollTicks])

  useEffect(() => {
    let lastTime = performance.now()
    const frame = (now: number) => {
      const elapsedMs = Math.max(0, now - lastTime)
      lastTime = now
      const pointerPosition = edgePointerRef.current
      const dragActive = Boolean(dragRef.current || loopDragRef.current || repaintDragRef.current || marqueeRef.current)
      const viewport = arrangementRef.current
      if (!pointerPosition || !dragActive || !viewport) {
        edgeScrollRafRef.current = 0
        return
      }
      const rect = viewport.getBoundingClientRect()
      const velocityX = edgeAxisScrollVelocity(pointerPosition.clientX - rect.left, rect.width)
      const velocityY = edgeAxisScrollVelocity(pointerPosition.clientY - rect.top, rect.height)
      let scrolled = false
      if (velocityX) {
        const distancePx = edgeScrollDistancePx(velocityX, elapsedMs)
        const deltaTicks = (distancePx / Math.max(1, pxPerBeat)) * ppq
        scrolled = edgeScrollApplyRef.current(deltaTicks) !== 0
      }
      if (velocityY) {
        const before = viewport.scrollTop
        viewport.scrollTop += edgeScrollDistancePx(velocityY, elapsedMs)
        scrolled = scrolled || viewport.scrollTop !== before
      }
      if (scrolled) arrangementDragUpdateRef.current(pointerPosition.clientX, pointerPosition.clientY, pointerPosition.ctrlKey, pointerPosition.metaKey, pointerPosition.shiftKey, pointerPosition.altKey)
      edgeScrollRafRef.current = window.requestAnimationFrame(frame)
    }
    startEdgeScrollLoopRef.current = () => {
      if (edgeScrollRafRef.current) return
      lastTime = performance.now()
      edgeScrollRafRef.current = window.requestAnimationFrame(frame)
    }
    if (edgePointerRef.current && (dragRef.current || loopDragRef.current || repaintDragRef.current || marqueeRef.current)) {
      startEdgeScrollLoopRef.current()
    }
    return () => {
      if (edgeScrollRafRef.current) {
        window.cancelAnimationFrame(edgeScrollRafRef.current)
        edgeScrollRafRef.current = 0
      }
    }
  }, [ppq, pxPerBeat])

  useEffect(() => () => closeAudioContextRef(audioContextRef), [])

  const activeWindowDragCleanupsRef = useRef<Set<() => void>>(new Set())
  useEffect(() => () => {
    for (const cleanup of Array.from(activeWindowDragCleanupsRef.current)) cleanup()
  }, [])

  function registerWindowPointerDrag(
    onMove: (native: PointerEvent) => void,
    onCommit: (native: PointerEvent) => void,
    onCancel?: () => void,
    button: number = 0,
  ) {
    let settled = false
    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', handleCancel)
      window.removeEventListener('blur', handleCancel)
      activeWindowDragCleanupsRef.current.delete(forceCancel)
    }
    const onUp = (native: PointerEvent) => {
      if (native.button !== button) return
      if (settled) return
      settled = true
      cleanup()
      onCommit(native)
    }
    const handleCancel = () => {
      if (settled) return
      settled = true
      cleanup()
      onCancel?.()
    }
    const forceCancel = handleCancel
    activeWindowDragCleanupsRef.current.add(forceCancel)
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', handleCancel)
    window.addEventListener('blur', handleCancel)
  }

  useEffect(() => {
    const onLoopShortcut = (event: KeyboardEvent) => {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      if (!matchesShortcut(event, 'arrangement.loop-from-selection')) return
      const targetElement = event.target instanceof Element ? event.target : null
      if (targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
      event.preventDefault()
      event.stopPropagation()
      if (props.loopEnabled) {
        props.onLoopToggle?.()
        return
      }
      if (selectedClips.length) {
        const items = clipSelectionItems()
        if (items.length) {
          const start = Math.min(...items.map(item => item.clip.start_ticks))
          const end = Math.max(...items.map(item => item.clip.start_ticks + clipDuration(item.clip)))
          if (end > start) {
            props.onLoopRange({ start, end })
            return
          }
        }
      }
      if (rangeSelection && rangeSelection.endTicks > rangeSelection.startTicks) {
        props.onLoopRange({ start: rangeSelection.startTicks, end: rangeSelection.endTicks })
        return
      }
      if (props.selectedMidiClipId) {
        const preferredTrack = props.project.tracks.find(item => item.id === props.selectedTrackId)
        const midiClip = (preferredTrack?.midi_clips || []).find(item => item.id === props.selectedMidiClipId)
          || props.project.tracks.flatMap(item => item.midi_clips || []).find(item => item.id === props.selectedMidiClipId)
        if (midiClip && midiClip.duration_ticks > 0) {
          props.onLoopRange({ start: midiClip.start_ticks, end: midiClip.start_ticks + midiClip.duration_ticks })
          return
        }
      }
      if (props.selectedVocalClipId) {
        const preferredTrack = props.project.tracks.find(item => item.id === props.selectedTrackId)
        const vocalClip = (preferredTrack?.vocal_clips || []).find(item => item.id === props.selectedVocalClipId)
          || props.project.tracks.flatMap(item => item.vocal_clips || []).find(item => item.id === props.selectedVocalClipId)
        if (vocalClip && vocalClip.duration_ticks > 0) {
          props.onLoopRange({ start: vocalClip.start_ticks, end: vocalClip.start_ticks + vocalClip.duration_ticks })
          return
        }
      }
      props.onLoopToggle?.()
    }
    window.addEventListener('keydown', onLoopShortcut)
    return () => window.removeEventListener('keydown', onLoopShortcut)
  }, [selectedClips, rangeSelection, props.selectedTrackId, props.selectedMidiClipId, props.selectedVocalClipId, props.project, props.loopEnabled, props.onLoopRange, props.onLoopToggle])

  function insertWarpMarkerAtPlayhead(targetItem: { trackId: string; clipId: string }, clip: AudioClip, visibleSeconds: number) {
    if (!clip.warp_active) return
    const graphOriginTicks = clip.start_ticks - outputCropOffsetTicks(clip)
    const cropStartSeconds = secondsBetweenTicks(props.project, graphOriginTicks, clip.start_ticks)
    const targetSeconds = ticksToSeconds(props.project, props.playheadTicks) - ticksToSeconds(props.project, graphOriginTicks)
    if (targetSeconds < cropStartSeconds - 0.001 || targetSeconds > cropStartSeconds + visibleSeconds + 0.001) return
    insertWarpMarker(targetItem, clip, visibleSeconds, targetSeconds)
  }

  useEffect(() => {
    const onKeyDownCapture = (event: KeyboardEvent) => {
      const targetElement = event.target instanceof Element ? event.target : null
      if (isImeComposing(event) || targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]') || isShortcutCaptureEvent(event)) return
      if (!arrangementHoverRef.current || !matchesShortcut(event, 'arrangement.consolidate') || !selectedClips.length) return
      event.preventDefault()
      event.stopImmediatePropagation()
      const frozenSelected = selectedClips.map(item => trackById(item.trackId)).find(track => Boolean(track?.frozen))
      if (frozenSelected) {
        setClipToolError(frozenTrackMessage(frozenSelected))
        return
      }
      void consolidateClips({ trackId: selectedClips[0].trackId, clipId: selectedClips[0].clipId })
    }
    window.addEventListener('keydown', onKeyDownCapture, true)
    return () => window.removeEventListener('keydown', onKeyDownCapture, true)
  }, [selectedClips, props.project])

  useEffect(() => {
    const onClipboardShortcut = (event: KeyboardEvent) => {
      const targetElement = event.target instanceof Element ? event.target : null
      if (isImeComposing(event) || targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]') || isShortcutCaptureEvent(event)) return
      if (!matchesShortcut(event, 'arrangement.copy') || hasActiveTextSelection()) return
      if (!arrangementHoverRef.current) return
      const handled = copyArrangementSelectionShortcut()
      if (!handled) return
      event.preventDefault()
      event.stopImmediatePropagation()
    }
    window.addEventListener('keydown', onClipboardShortcut, true)
    return () => window.removeEventListener('keydown', onClipboardShortcut, true)
  }, [rangeSelection, selectedClips, props.project, props.selectedTrackId, props.selectedMidiClipId, props.selectedVocalClipId, props.playheadTicks])

  const arrangementPasteHandlerRef = useRef<(event: ClipboardEvent) => void>(() => {})
  arrangementPasteHandlerRef.current = (event: ClipboardEvent) => {
    const targetElement = event.target instanceof Element ? event.target : null
    if (targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
    if (!arrangementHoverRef.current) return
    const text = event.clipboardData?.getData('text/plain') || ''
    const markedSystemPayload = text.includes('bdf-studio-arrangement-clipboard')
    const hasInternalClipboard = Boolean(
      clipClipboardRef.current.length || midiClipClipboardRef.current.length || vocalRangeClipboardRef.current.length || vocalWholeClipClipboardRef.current
    )
    if (!markedSystemPayload && !hasInternalClipboard) return
    event.preventDefault()
    event.stopImmediatePropagation()
    void pasteArrangementClipboardShortcutAsync()
  }

  useEffect(() => {
    const onArrangementPaste = (event: ClipboardEvent) => arrangementPasteHandlerRef.current(event)
    window.addEventListener('paste', onArrangementPaste, true)
    return () => window.removeEventListener('paste', onArrangementPaste, true)
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const targetElement = event.target instanceof Element ? event.target : null
      if (!matchesShortcut(event, 'arrangement.delete')) return
      if (isImeComposing(event) || targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]') || isShortcutCaptureEvent(event)) return
      const activeWarpSelection = Boolean(clipEditorTarget && warpMarkerSelection && warpMarkerSelection.clipId === clipEditorTarget.clipId && warpMarkerSelection.ids.length)
      if (!arrangementHoverRef.current || rangeSelection || activeWarpSelection) return
      if (selectedClips.length) {
        event.preventDefault()
        event.stopImmediatePropagation()
        deleteClip({ trackId: selectedClips[0].trackId, clipId: selectedClips[0].clipId })
        return
      }
      const selectedTrack = props.project.tracks.find(track => track.id === props.selectedTrackId)
      if (selectedTrack && !selectedTrack.frozen && props.selectedMidiClipId && (selectedTrack.midi_clips || []).some(clip => clip.id === props.selectedMidiClipId)) {
        event.preventDefault()
        event.stopImmediatePropagation()
        deleteMidiClip({ trackId: selectedTrack.id, midiClipId: props.selectedMidiClipId })
        return
      }
      if (selectedTrack && !selectedTrack.frozen && props.selectedVocalClipId && (selectedTrack.vocal_clips || []).some(clip => clip.id === props.selectedVocalClipId)) {
        event.preventDefault()
        event.stopImmediatePropagation()
        void deleteVocalClip({ trackId: selectedTrack.id, vocalClipId: props.selectedVocalClipId })
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [selectedClips, rangeSelection, warpMarkerSelection, clipEditorTarget, props.project, props.selectedTrackId, props.selectedMidiClipId, props.selectedVocalClipId])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      const targetElement = event.target instanceof Element ? event.target : null
      if (matchesShortcut(event, 'arrangement.insert-warp-marker')) {
        if (targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
        if (!clipEditorTarget) return
        const track = props.project.tracks.find(item => item.id === clipEditorTarget.trackId)
        const clip = track?.clips.find(item => item.id === clipEditorTarget.clipId)
        if (!clip || track?.frozen) return
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        const visibleSeconds = tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks || 0)
        insertWarpMarkerAtPlayhead(clipEditorTarget, clip, visibleSeconds)
        return
      }
      if (!matchesShortcut(event, 'arrangement.delete')) return
      if (targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
      if (!clipEditorTarget || !warpMarkerSelection || warpMarkerSelection.clipId !== clipEditorTarget.clipId || !warpMarkerSelection.ids.length) return
      const track = props.project.tracks.find(item => item.id === clipEditorTarget.trackId)
      const clip = track?.clips.find(item => item.id === clipEditorTarget.clipId)
      if (!clip || track?.frozen) return
      const visibleSeconds = tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks || 0)
      const markers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
      const removable = markers.some((item, index) => index > 0 && index < markers.length - 1 && warpMarkerSelection.ids.includes(item.id))
      if (!removable) return
      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()
      deleteSelectedWarpMarkers(clipEditorTarget, clip, visibleSeconds)
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [clipEditorTarget, warpMarkerSelection, selectedClips, props.project, props.playheadTicks])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isImeComposing(event) || isShortcutCaptureEvent(event)) return
      const targetElement = event.target instanceof Element ? event.target : null
      if (targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
      if (clipEditorTarget && warpMarkerSelection && warpMarkerSelection.clipId === clipEditorTarget.clipId && warpMarkerSelection.ids.length) return
      if (!matchesShortcut(event, 'arrangement.delete') || !rangeSelection || !arrangementHoverRef.current) return
      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()
      deleteSelectedRange()
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [rangeSelection, props.project, clipEditorTarget, warpMarkerSelection])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return
      const targetElement = event.target instanceof Element ? event.target : null
      if (targetElement?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]')) return
      if (!matchesShortcut(event, 'arrangement.toggle-disabled')) return
      if (!arrangementHoverRef.current) return
      if (rangeSelection) {
        event.preventDefault()
        event.stopImmediatePropagation()
        toggleSelectedRangeDisabled()
        return
      }
      if (selectedClips.length) {
        event.preventDefault()
        event.stopImmediatePropagation()
        toggleSelectedClipsDisabled()
        return
      }
      const selectedTrack = props.project.tracks.find(track => track.id === props.selectedTrackId)
      if (selectedTrack && !selectedTrack.frozen && props.selectedMidiClipId && (selectedTrack.midi_clips || []).some(clip => clip.id === props.selectedMidiClipId)) {
        event.preventDefault()
        event.stopImmediatePropagation()
        toggleMidiClipDisabled({ trackId: selectedTrack.id, midiClipId: props.selectedMidiClipId })
        return
      }
      if (selectedTrack && !selectedTrack.frozen && props.selectedVocalClipId && (selectedTrack.vocal_clips || []).some(clip => clip.id === props.selectedVocalClipId)) {
        event.preventDefault()
        event.stopImmediatePropagation()
        void toggleVocalClipDisabled({ trackId: selectedTrack.id, vocalClipId: props.selectedVocalClipId })
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  })

  useEffect(() => {
    const element = clipEditorRef.current
    if (!element) return
    const preventEditorWheelDefault = (event: WheelEvent) => {
      const targetElement = event.target instanceof Element ? event.target : null
      if ((event.ctrlKey || event.metaKey) && targetElement?.closest('.audio-clip-ruler, .audio-clip-waveform')) event.preventDefault()
    }
    element.addEventListener('wheel', preventEditorWheelDefault, { passive: false })
    return () => element.removeEventListener('wheel', preventEditorWheelDefault)
  })

  useEffect(() => {
    let cancelled = false
    const sources = new Map<string, string>()
    for (const track of props.project.tracks) {
      for (const clip of track.clips) sources.set(clip.path, clip.path)
      if (track.render_path) sources.set(waveformCacheKey(track.render_path, track.render_revision, track.render_fingerprint), track.render_path)
      for (const clip of track.vocal_clips || []) {
        if (clip.render_path) sources.set(waveformCacheKey(clip.render_path, clip.render_revision, clip.render_fingerprint), clip.render_path)
      }
    }
    for (const [cacheKey, path] of sources) {
      if (!path || waveforms[cacheKey] || waveformFailures[cacheKey]) continue
      if (!waveformCache.current.has(cacheKey)) {
        waveformCache.current.set(cacheKey, (async () => {
          const url = renderFileUrl(path)
          if (!url) throw new Error('no render URL')
          const response = await authedFetch(url)
          if (!response.ok) throw new Error(`waveform fetch failed: ${response.status}`)
          const rawBytes = await response.arrayBuffer()
          const bins = 1024
          const directWav = tryExtractPcmWavPeaks(rawBytes, bins)
          if (directWav) return directWav
          audioContextRef.current ||= new AudioContext()
          const buffer = await audioContextRef.current.decodeAudioData(rawBytes)
          const peaks = new Float32Array(bins)
          const leftPeaks = new Float32Array(bins)
          const rightPeaks = new Float32Array(bins)
          const channels = Math.max(1, buffer.numberOfChannels)
          const ch0 = buffer.getChannelData(0)
          const ch1 = channels > 1 ? buffer.getChannelData(1) : ch0
          for (let bin = 0; bin < bins; bin++) {
            const start = Math.floor((bin / bins) * ch0.length)
            const end = Math.max(start + 1, Math.floor(((bin + 1) / bins) * ch0.length))
            const step = Math.max(1, Math.floor((end - start) / 24))
            let peakL = 0
            let peakR = 0
            for (let i = start; i < end; i += step) {
              peakL = Math.max(peakL, Math.abs(ch0[i]))
              peakR = Math.max(peakR, Math.abs(ch1[i]))
            }
            leftPeaks[bin] = peakL
            rightPeaks[bin] = peakR
            peaks[bin] = Math.max(peakL, peakR)
          }
          return { peaks, leftPeaks, rightPeaks, channels, durationSeconds: buffer.duration }
        })())
      }
      waveformCache.current.get(cacheKey)!
        .then(peaks => {
          if (!cancelled) {
            setWaveforms(current => current[cacheKey] ? current : { ...current, [cacheKey]: peaks })
            setWaveformFailures(current => {
              if (!current[cacheKey]) return current
              const next = { ...current }
              delete next[cacheKey]
              return next
            })
          }
        })
        .catch(() => {
          waveformCache.current.delete(cacheKey)
          if (!cancelled) setWaveformFailures(current => current[cacheKey] ? current : { ...current, [cacheKey]: true })
        })
    }
    return () => { cancelled = true }
  }, [props.project, waveforms, waveformFailures, waveformRetryNonce])

  useEffect(() => {
    const canvas = canvasRef.current
    const parent = canvas?.parentElement
    if (!canvas || !parent) return
    const syncSize = () => {
      const rect = parent.getBoundingClientRect()
      if (rect.width !== wrapSizeRef.current.width || rect.height !== wrapSizeRef.current.height) {
        wrapSizeRef.current = { width: rect.width, height: rect.height }
        setWrapResizeVersion(version => version + 1)
      }
    }
    syncSize()
    const observer = new ResizeObserver(syncSize)
    observer.observe(parent)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const parent = canvas.parentElement!
    const draw = () => {
      const cached = wrapSizeRef.current
      const rect = cached.width > 0 && cached.height > 0 ? cached : parent.getBoundingClientRect()
      if (cached.width <= 0 || cached.height <= 0) wrapSizeRef.current = { width: rect.width, height: rect.height }
      const dpr = window.devicePixelRatio || 1
      const pixelWidth = Math.max(1, Math.floor(rect.width * dpr))
      const pixelHeight = Math.max(1, Math.floor(rect.height * dpr))
      if (canvas.width !== pixelWidth) canvas.width = pixelWidth
      if (canvas.height !== pixelHeight) canvas.height = pixelHeight
      if (canvas.style.width !== `${rect.width}px`) canvas.style.width = `${rect.width}px`
      if (canvas.style.height !== `${rect.height}px`) canvas.style.height = `${rect.height}px`
      const ctx = canvas.getContext('2d')
      if (!ctx) return
      ctx.save(); ctx.scale(dpr, dpr)
      const width = rect.width
      const height = rect.height
      ctx.fillStyle = '#0b111b'; ctx.fillRect(0, 0, width, height)
      const liveScroll = scrollTicksRef.current
      const barTicks = musicalBarTicks(props.project, liveScroll)
      const endTicks = liveScroll + ((width - LABEL_WIDTH) / pxPerBeat) * ppq + barTicks

      props.project.tracks.forEach((track, index) => {
        const y = RULER_HEIGHT + index * ROW_HEIGHT
        ctx.fillStyle = index % 2 ? '#0b111b' : '#0e1623'
        ctx.fillRect(0, y, width, ROW_HEIGHT)
        if (track.id === props.selectedTrackId) {
          ctx.fillStyle = 'rgba(0, 200, 255, 0.095)'; ctx.fillRect(0, y, width, ROW_HEIGHT)
        }
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.06)'
        ctx.beginPath(); ctx.moveTo(0, Math.floor(y) + 0.5); ctx.lineTo(width, Math.floor(y) + 0.5); ctx.stroke()
      })

      const barXs: number[] = []
      const beatXs: number[] = []
      const subXs: number[] = []
      for (let t = Math.floor(liveScroll / snapGrid) * snapGrid; t < endTicks; t += snapGrid) {
        if (!isMeasureStart(props.project, t) && !isBeatStart(props.project, t)) {
          const x = Math.floor(xForTick(t)) + 0.5
          if (x >= LABEL_WIDTH && x <= width) subXs.push(x)
        }
      }
      const firstGridBar = Math.max(0, barForTick(props.project, liveScroll))
      for (let bar = firstGridBar; ; bar++) {
        const barStart = ticksForBar(props.project, bar)
        if (barStart >= endTicks) break
        if (barStart >= liveScroll - barTicks) {
          const x = Math.floor(xForTick(barStart)) + 0.5
          if (x >= LABEL_WIDTH && x <= width) barXs.push(x)
        }
        const unit = beatUnitTicks(props.project, barStart)
        const nextBarStart = ticksForBar(props.project, bar + 1)
        for (let bt = barStart + unit; bt < nextBarStart - 0.5; bt += unit) {
          if (bt >= endTicks) break
          if (bt >= liveScroll - unit) {
            const x = Math.floor(xForTick(bt)) + 0.5
            if (x >= LABEL_WIDTH && x <= width) beatXs.push(x)
          }
        }
      }
      if (subXs.length) {
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.025)'
        ctx.beginPath()
        for (const x of subXs) { ctx.moveTo(x, RULER_HEIGHT); ctx.lineTo(x, height) }
        ctx.stroke()
      }
      if (beatXs.length) {
        ctx.setLineDash([2, 3])
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.055)'
        ctx.beginPath()
        for (const x of beatXs) { ctx.moveTo(x, RULER_HEIGHT); ctx.lineTo(x, height) }
        ctx.stroke()
        ctx.setLineDash([])
      }
      if (barXs.length) {
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.11)'
        ctx.beginPath()
        for (const x of barXs) { ctx.moveTo(x, RULER_HEIGHT); ctx.lineTo(x, height) }
        ctx.stroke()
      }
      ctx.fillStyle = '#15161a'; ctx.fillRect(0, arrangementScrollTop, width, RULER_HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.045)'; ctx.beginPath(); ctx.moveTo(LABEL_WIDTH - .5, 0); ctx.lineTo(LABEL_WIDTH - .5, height); ctx.stroke()

      props.project.tracks.forEach((track, index) => {
        const y = RULER_HEIGHT + index * ROW_HEIGHT
        const hasFx = (track.effects || []).length > 0
        const frozenActive = frozenTrackIsFresh(props.project, track)
        const frozenCacheId = track.frozen?.audio_clip_id || null
        if (LABEL_WIDTH >= 44) {
          ctx.fillStyle = track.solo ? 'rgba(245, 158, 11, 0.20)' : '#172336'
          ctx.beginPath(); ctx.roundRect(21, y + 13, 22, 15, 4); ctx.fill()
          ctx.fillStyle = track.solo ? '#fde68a' : '#5f6573'
          ctx.font = '700 8.5px Inter, system-ui, sans-serif'
          ctx.textAlign = 'center'
          ctx.fillText('S', 32, y + 23.5)

          ctx.fillStyle = hasFx ? 'rgba(0, 200, 255, 0.24)' : '#172336'
          ctx.beginPath(); ctx.roundRect(21, y + 33, 22, 15, 4); ctx.fill()
          ctx.fillStyle = hasFx ? '#eef1f6' : '#5f6573'
          ctx.fillText('FX', 32, y + 43.5)
          ctx.textAlign = 'left'
          if (track.frozen) {
            ctx.fillStyle = frozenActive ? 'rgba(37, 125, 165, 0.92)' : 'rgba(154, 100, 31, 0.92)'
            ctx.beginPath(); ctx.roundRect(45, y + 13, 15, 15, 4); ctx.fill()
            ctx.strokeStyle = '#eef8ff'
            ctx.lineWidth = 1.2
            ctx.beginPath()
            for (const angle of [0, Math.PI / 3, (2 * Math.PI) / 3]) {
              const dx = Math.cos(angle) * 4.2
              const dy = Math.sin(angle) * 4.2
              ctx.moveTo(52.5 - dx, y + 18.5 - dy)
              ctx.lineTo(52.5 + dx, y + 18.5 + dy)
            }
            ctx.stroke()
          }
        }

        const clipTop = y + CLIP_TOP_OFFSET
        const clipH = ROW_HEIGHT - CLIP_TOP_OFFSET * 2
        const headerH = CLIP_HEADER_HEIGHT
        const bodyTop = clipTop + headerH
        const bodyH = clipH - headerH

        if (track.type === 'vocal' && !frozenActive) {
          const trackVocalGroups = vocalClipViews(track, ppq)
          for (const group of trackVocalGroups) {
            const x = xForTick(group.start)
            const w = Math.max(10, ((group.end - group.start) / ppq) * pxPerBeat)
            if (x + w <= LABEL_WIDTH || x > width) continue
            const clipColor = group.color || track.color
            const r = Math.min(5, w / 2)
            const offscreenEdge = x < LABEL_WIDTH || x + w > width
            const vx1 = Math.max(LABEL_WIDTH, x)
            const vx2 = Math.min(width, x + w)
            const vw = Math.max(0, vx2 - vx1)
            const clipSelected = !!group.id && props.selectedVocalClipId === group.id && track.id === props.selectedTrackId
            ctx.save()
            ctx.beginPath()
            if (offscreenEdge) ctx.rect(vx1, clipTop, vw, clipH)
            else ctx.rect(LABEL_WIDTH, clipTop, Math.max(0, width - LABEL_WIDTH), clipH)
            ctx.clip()
            ctx.beginPath()
            ctx.roundRect(x, clipTop, w, clipH, r)
            ctx.clip()
            ctx.fillStyle = group.disabled ? 'rgba(67, 70, 79, 0.45)' : colorAlpha(clipColor, 0.34)
            ctx.fillRect(vx1, clipTop, vw, clipH)
            ctx.fillStyle = group.disabled ? '#43464f' : clipColor
            ctx.fillRect(vx1, clipTop, vw, headerH)
            if (w > 22) {
              ctx.fillStyle = group.disabled ? '#d0d5df' : clipTextColor(clipColor)
              ctx.font = '600 10.5px Inter, system-ui, sans-serif'
              const labelX = Math.max(LABEL_WIDTH + 6, x + 6)
              const label = fittedCanvasText(ctx, group.name, Math.max(0, x + w - labelX - 6))
              if (label) ctx.fillText(label, labelX, clipTop + 13)
            }
            const durableClip = group.id ? (track.vocal_clips || []).find(clip => clip.id === group.id) || null : null
            const renderedSource = vocalWaveformSource(props.project, track, durableClip, group.start)
            const renderedWaveform = renderedSource ? waveforms[renderedSource.cacheKey] : null
            const groupNotes = !group.id && trackVocalGroups.length === 1
              ? track.notes
              : track.notes.filter(note => (
                  group.id ? note.clip_id === group.id : (note.start_ticks >= group.start && note.start_ticks <= group.end)
                ))
            if (renderedWaveform && renderedSource) {
              const visibleDuration = Math.max(0.001, tickDurationSeconds(props.project, group.start, Math.max(1, group.end - group.start)))
              const sourceDuration = Math.max(0.001, renderedWaveform.durationSeconds)
              const startRatio = Math.max(0, Math.min(1, renderedSource.offsetSeconds / sourceDuration))
              const endRatio = Math.max(startRatio, Math.min(1, (renderedSource.offsetSeconds + visibleDuration) / sourceDuration))
              const centerY = bodyTop + bodyH * 0.52
              const maxAmp = bodyH * 0.39
              const usable = Math.max(1, Math.floor(w - 8))
              const tops: [number, number][] = []
              ctx.fillStyle = group.disabled ? 'rgba(91, 97, 111, 0.30)' : 'rgba(11, 13, 17, 0.82)'
              for (let px = 0; px < usable; px++) {
                const ratio = startRatio + (px / usable) * (endRatio - startRatio)
                const index = Math.min(renderedWaveform.peaks.length - 1, Math.floor(ratio * renderedWaveform.peaks.length))
                const amp = Math.max(0.55, renderedWaveform.peaks[index] * maxAmp)
                tops.push([x + 4 + px, centerY - amp])
              }
              if (tops.length) {
                ctx.beginPath()
                ctx.moveTo(tops[0][0], centerY)
                for (const [wx, top] of tops) ctx.lineTo(wx, top)
                for (let index = tops.length - 1; index >= 0; index--) {
                  const [wx, top] = tops[index]
                  ctx.lineTo(wx, centerY + (centerY - top))
                }
                ctx.closePath()
                ctx.fill()
              }
            } else if (groupNotes.length && !group.disabled) {
              const totalSpanTicks = Math.max(1, group.end - group.start)
              ctx.fillStyle = 'rgba(12, 14, 18, 0.78)'
              drawClipPreviewNotes(
                ctx,
                groupNotes,
                x,
                w,
                bodyTop,
                bodyH,
                width,
                note => (note.start_ticks - group.start) / totalSpanTicks,
                note => note.duration_ticks / totalSpanTicks,
              )
            }
            ctx.restore()
            ctx.save()
            ctx.beginPath()
            ctx.rect(LABEL_WIDTH, clipTop, Math.max(0, width - LABEL_WIDTH), clipH)
            ctx.clip()
            ctx.strokeStyle = clipSelected ? '#ffffff' : (group.disabled ? '#555863' : colorAlpha(clipColor, 0.76))
            ctx.lineWidth = clipSelected ? 1.8 : 1
            ctx.beginPath()
            ctx.roundRect(x + 0.5, clipTop + 0.5, Math.max(1, w - 1), clipH - 1, r)
            ctx.stroke()
            ctx.restore()
            ctx.lineWidth = 1
          }
        }
        for (const midiClip of (frozenActive ? [] : track.midi_clips || [])) {
          const x = xForTick(midiClip.start_ticks)
          const w = Math.max(14, (midiClip.duration_ticks / ppq) * pxPerBeat)
          if (x + w <= LABEL_WIDTH || x > width) continue
          const r = Math.min(5, w / 2)
          const clipSelected = props.selectedMidiClipId === midiClip.id && track.id === props.selectedTrackId
          const clipColor = midiClip.color || track.color || '#5aa7ff'
          const offscreenMidiEdge = x < LABEL_WIDTH || x + w > width
          const mx1 = Math.max(LABEL_WIDTH, x)
          const mx2 = Math.min(width, x + w)
          const mw = Math.max(0, mx2 - mx1)
          ctx.save()
          ctx.beginPath()
          if (offscreenMidiEdge) ctx.rect(mx1, clipTop, mw, clipH)
          else ctx.rect(LABEL_WIDTH, clipTop, Math.max(0, width - LABEL_WIDTH), clipH)
          ctx.clip()
          ctx.beginPath()
          ctx.roundRect(x, clipTop, w, clipH, r)
          ctx.clip()
          ctx.fillStyle = midiClip.disabled ? 'rgba(67, 70, 79, 0.45)' : colorAlpha(clipColor, 0.32)
          ctx.fillRect(mx1, clipTop, mw, clipH)
          ctx.fillStyle = midiClip.disabled ? '#43464f' : clipColor
          ctx.fillRect(mx1, clipTop, mw, headerH)
          if (w > 32) {
            ctx.fillStyle = midiClip.disabled ? '#d0d5df' : clipTextColor(clipColor)
            ctx.font = '600 10.5px Inter, system-ui, sans-serif'
            const labelX = Math.max(LABEL_WIDTH + 6, x + 6)
            const label = fittedCanvasText(ctx, midiClip.name || 'MIDI', Math.max(0, x + w - labelX - 6))
            if (label) ctx.fillText(label, labelX, clipTop + 13)
          }
          const visibleNotes = (midiClip.notes || []).filter(note => note.start_ticks < midiClip.duration_ticks)
          if (visibleNotes.length) {
            ctx.fillStyle = midiClip.disabled ? 'rgba(137, 145, 166, 0.4)' : 'rgba(12, 14, 18, 0.80)'
            drawClipPreviewNotes(
              ctx,
              visibleNotes,
              x,
              w,
              bodyTop,
              bodyH,
              width,
              note => note.start_ticks / midiClip.duration_ticks,
              note => Math.min(note.duration_ticks, midiClip.duration_ticks - note.start_ticks) / midiClip.duration_ticks,
            )
          } else if (w > 64) {
            ctx.fillStyle = 'rgba(220, 226, 238, 0.45)'; ctx.font = '500 8.5px Inter, system-ui, sans-serif'; ctx.fillText(t('double-click to edit'), x + 6, bodyTop + bodyH - 8)
          }
          const midiFadeInWidth = Math.min(w / 2, ((midiClip.fade_in_ticks || 0) / ppq) * pxPerBeat)
          const midiFadeOutWidth = Math.min(w / 2, ((midiClip.fade_out_ticks || 0) / ppq) * pxPerBeat)
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.72)'
          ctx.lineWidth = 1
          if (midiFadeInWidth > 1) {
            ctx.beginPath(); ctx.moveTo(x + 1, clipTop + clipH - 2); ctx.lineTo(x + midiFadeInWidth, bodyTop + 1); ctx.stroke()
          }
          if (midiFadeOutWidth > 1) {
            ctx.beginPath(); ctx.moveTo(x + w - midiFadeOutWidth, bodyTop + 1); ctx.lineTo(x + w - 1, clipTop + clipH - 2); ctx.stroke()
          }
          if (midiFadeInWidth > 1 || clipSelected) {
            ctx.fillStyle = '#ffffffd8'
            ctx.fillRect(x + Math.max(2, midiFadeInWidth) - 2, bodyTop + 2, 4, 5)
          }
          if (midiFadeOutWidth > 1 || clipSelected) {
            ctx.fillStyle = '#ffffffd8'
            ctx.fillRect(x + w - Math.max(2, midiFadeOutWidth) - 2, bodyTop + 2, 4, 5)
          }
          for (const interval of midiCrossfadeIntervals(track, midiClip)) {
            const sx = xForTick(interval.startTicks)
            const ex = xForTick(interval.endTicks)
            if (ex < x || sx > x + w) continue
            ctx.fillStyle = 'rgba(255, 255, 255, 0.12)'
            ctx.fillRect(sx, bodyTop, ex - sx, bodyH)
            ctx.strokeStyle = 'rgba(255, 255, 255, 0.75)'
            ctx.lineWidth = 1.2
            ctx.beginPath()
            for (let step = 0; step <= 12; step++) {
              const position = interval.startTicks + (interval.endTicks - interval.startTicks) * step / 12
              const gx = xForTick(position)
              const gain = midiCrossfadeGainAt(track, midiClip, position)
              const gy = clipTop + clipH - 3 - gain * (bodyH - 6)
              if (step === 0) ctx.moveTo(gx, gy)
              else ctx.lineTo(gx, gy)
            }
            ctx.stroke()
            if (interval.role === 'incoming' && ex - sx > 34) {
              ctx.fillStyle = '#e5ebf5'
              ctx.font = '600 7.5px Inter, system-ui, sans-serif'
              ctx.fillText('XF', sx + Math.max(3, (ex - sx) / 2 - 6), bodyTop + 10)
            }
          }
          if (midiClip.disabled) {
            ctx.fillStyle = 'rgba(8, 9, 12, 0.55)'; ctx.fillRect(x, bodyTop, w, bodyH)
            ctx.fillStyle = '#aeb6c9'; ctx.font = '8.5px Inter, system-ui, sans-serif'; if (w > 46) ctx.fillText(t('Disabled'), x + 6, clipTop + clipH - 7)
          }
          ctx.restore()
          ctx.save()
          ctx.beginPath()
          ctx.rect(LABEL_WIDTH, clipTop, Math.max(0, width - LABEL_WIDTH), clipH)
          ctx.clip()
          ctx.strokeStyle = clipSelected ? '#ffffff' : (midiClip.disabled ? '#555863' : colorAlpha(clipColor, 0.76))
          ctx.lineWidth = clipSelected ? 1.8 : 1
          ctx.beginPath()
          ctx.roundRect(x + 0.5, clipTop + 0.5, Math.max(1, w - 1), clipH - 1, r)
          ctx.stroke()
          ctx.restore()
          ctx.lineWidth = 1
        }
        for (const clip of track.clips) {
          const isFrozenCacheClip = Boolean(frozenCacheId && clip.id === frozenCacheId)
          if (track.frozen && (frozenActive ? !isFrozenCacheClip : isFrozenCacheClip)) continue
          const duration = clip.duration_ticks || ppq * 8
          const x = xForTick(clip.start_ticks)
          const w = Math.max(14, (duration / ppq) * pxPerBeat)
          if (x + w <= LABEL_WIDTH) continue
          const ax1 = Math.max(LABEL_WIDTH, x)
          const aw = x + w - ax1
          const offscreenAudioEdge = x < LABEL_WIDTH
          const r = Math.min(5, w / 2)
          const clipColor = clip.color || track.color || '#25b995'
          const clipSelected = selectedClips.some(item => item.trackId === track.id && item.clipId === clip.id)
          ctx.save()
          ctx.beginPath(); ctx.rect(LABEL_WIDTH, clipTop, Math.max(0, width - LABEL_WIDTH), clipH); ctx.clip()
          ctx.beginPath(); ctx.roundRect(x, clipTop, w, clipH, r); ctx.clip()
          ctx.fillStyle = clip.disabled ? 'rgba(67, 70, 79, 0.45)' : colorAlpha(clipColor, 0.38)
          ctx.fillRect(x, clipTop, w, clipH)
          ctx.fillStyle = clip.disabled ? '#43464f' : clipColor
          ctx.fillRect(x, clipTop, w, headerH)
          if (w > 32) {
            ctx.fillStyle = clip.disabled ? '#d0d5df' : clipTextColor(clipColor)
            ctx.font = '600 10.5px Inter, system-ui, sans-serif'
            const labelX = Math.max(LABEL_WIDTH + 6, x + 6)
            const bpmText = clip.analyzed_bpm && w > 110 ? `${clip.analyzed_bpm.toFixed(1)} BPM` : ''
            let bpmReserve = 6
            if (bpmText) {
              ctx.save()
              ctx.font = '600 8px Inter, system-ui, sans-serif'
              bpmReserve = Math.ceil(ctx.measureText(bpmText).width) + 12
              ctx.restore()
            }
            const hasFx = Boolean((clip.processing_history || []).length && w > 120)
            const fxReserve = hasFx ? 18 : 0
            const rightReserve = bpmReserve + fxReserve
            const label = fittedCanvasText(ctx, clip.label || t('Audio'), Math.max(0, x + w - labelX - rightReserve))
            if (label) ctx.fillText(label, labelX, clipTop + 13)
            if (hasFx) {
              ctx.fillStyle = 'rgba(16, 18, 22, 0.72)'; ctx.font = '700 8px Inter, system-ui, sans-serif'
              ctx.fillText('FX', x + w - bpmReserve - fxReserve + 2, clipTop + 13)
            }
            if (bpmText) {
              ctx.fillStyle = 'rgba(16, 18, 22, 0.72)'; ctx.font = '600 8px Inter, system-ui, sans-serif'
              ctx.textAlign = 'right'
              ctx.fillText(bpmText, x + w - 6, clipTop + 13)
              ctx.textAlign = 'left'
            }
          }
          const waveform = waveforms[clip.path]
          if (waveform) {
            const centerL = bodyTop + bodyH * 0.28
            const centerR = bodyTop + bodyH * 0.72
            const maxAmp = bodyH * 0.22
            ctx.strokeStyle = 'rgba(14, 16, 20, 0.22)'
            ctx.lineWidth = 1
            ctx.beginPath()
            ctx.moveTo(x + 2, centerL); ctx.lineTo(x + w - 2, centerL)
            ctx.moveTo(x + 2, centerR); ctx.lineTo(x + w - 2, centerR)
            ctx.stroke()

            ctx.strokeStyle = clip.disabled ? 'rgba(137, 145, 166, 0.35)' : 'rgba(14, 16, 20, 0.82)'
            ctx.lineWidth = 1
            const usable = Math.max(1, w - 6)
            const sourceOffset = secondsBetweenTicks(props.project, clip.start_ticks - (clip.offset_ticks || 0), clip.start_ticks)
            const visibleDuration = tickDurationSeconds(props.project, clip.start_ticks, duration)
            const startRatio = Math.max(0, Math.min(1, sourceOffset / Math.max(0.001, waveform.durationSeconds)))
            const endRatio = Math.max(startRatio, Math.min(1, (sourceOffset + visibleDuration) / Math.max(0.001, waveform.durationSeconds)))
            // Pre-compute fades and crossfade intervals once per clip outside the per-pixel loop (fe-arrange-02).
            const fadeIn = Math.min(Math.max(0, clip.fade_in_ticks || 0), duration)
            const fadeOut = Math.min(Math.max(0, clip.fade_out_ticks || 0), Math.max(0, duration - fadeIn))
            const clipCrossfades = crossfadeIntervals(track, clip)
            ctx.beginPath()
            for (let px = 0; px < usable; px++) {
              const ratio = startRatio + (px / usable) * (endRatio - startRatio)
              const index = Math.min(waveform.peaks.length - 1, Math.floor(ratio * waveform.peaks.length))
              const clipTickPosition = (px / usable) * duration
              const manualFadeGain = Math.min(
                fadeIn ? Math.max(0, Math.min(1, clipTickPosition / fadeIn)) : 1,
                fadeOut ? Math.max(0, Math.min(1, (duration - clipTickPosition) / fadeOut)) : 1,
              )
              const fadeGain = manualFadeGain * crossfadeGainFromIntervals(clipCrossfades, clip.start_ticks + clipTickPosition)
              const amp = Math.max(0.5, waveform.peaks[index] * maxAmp * fadeGain)
              const wx = x + 3 + px + 0.5
              ctx.moveTo(wx, centerL - amp); ctx.lineTo(wx, centerL + amp)
              ctx.moveTo(wx, centerR - amp); ctx.lineTo(wx, centerR + amp)
            }
            ctx.stroke()
          } else if (w > 74) {
            ctx.fillStyle = 'rgba(220, 226, 238, 0.45)'; ctx.font = '8px Inter, system-ui, sans-serif'; ctx.fillText(t(waveformFailures[clip.path] ? 'Waveform unavailable' : 'analyzing waveform…'), x + 6, bodyTop + bodyH - 8)
          }
          const transcribedLyrics = clip.transcribed_lyrics || []
          if (transcribedLyrics.length) {
            const lyricSourceOffset = secondsBetweenTicks(props.project, clip.start_ticks - (clip.offset_ticks || 0), clip.start_ticks)
            const lyricVisibleDuration = tickDurationSeconds(props.project, clip.start_ticks, duration)
            const lyricVisibleEnd = lyricSourceOffset + lyricVisibleDuration
            ctx.font = '500 8px Inter, system-ui, sans-serif'
            let lastLyricX = -Infinity
            for (const word of transcribedLyrics) {
              if (word.end < lyricSourceOffset || word.start > lyricVisibleEnd) continue
              const localStart = Math.max(0, word.start - lyricSourceOffset)
              const tickPosition = clip.start_ticks + secondsToTicksFrom(props.project, clip.start_ticks, localStart)
              const lyricX = xForTick(tickPosition)
              if (lyricX < x - 1 || lyricX > x + w - 4) continue
              const drawX = Math.max(lyricX, x + 4)
              if (drawX - lastLyricX < 18) continue
              ctx.fillStyle = 'rgba(243, 245, 248, 0.86)'
              ctx.fillText(word.text, drawX, clipTop + clipH - 5, Math.max(18, x + w - drawX - 5))
              lastLyricX = drawX
            }
          }
          const fadeInWidth = Math.min(w / 2, ((clip.fade_in_ticks || 0) / ppq) * pxPerBeat)
          const fadeOutWidth = Math.min(w / 2, ((clip.fade_out_ticks || 0) / ppq) * pxPerBeat)
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.72)'
          ctx.lineWidth = 1
          if (fadeInWidth > 1) {
            ctx.beginPath(); ctx.moveTo(x + 1, clipTop + clipH - 2); ctx.lineTo(x + fadeInWidth, bodyTop + 1); ctx.stroke()
          }
          if (fadeOutWidth > 1) {
            ctx.beginPath(); ctx.moveTo(x + w - fadeOutWidth, bodyTop + 1); ctx.lineTo(x + w - 1, clipTop + clipH - 2); ctx.stroke()
          }
          if (fadeInWidth > 1 || clipSelected) {
            ctx.fillStyle = '#ffffffd8'
            ctx.fillRect(x + Math.max(2, fadeInWidth) - 2, bodyTop + 2, 4, 5)
          }
          if (fadeOutWidth > 1 || clipSelected) {
            ctx.fillStyle = '#ffffffd8'
            ctx.fillRect(x + w - Math.max(2, fadeOutWidth) - 2, bodyTop + 2, 4, 5)
          }
          for (const interval of crossfadeIntervals(track, clip)) {
            const sx = xForTick(interval.startTicks)
            const ex = xForTick(interval.endTicks)
            if (ex < x || sx > x + w) continue
            ctx.fillStyle = 'rgba(255, 255, 255, 0.12)'
            ctx.fillRect(sx, bodyTop, ex - sx, bodyH)
            ctx.strokeStyle = 'rgba(255, 255, 255, 0.75)'
            ctx.lineWidth = 1.2
            ctx.beginPath()
            for (let step = 0; step <= 12; step++) {
              const position = interval.startTicks + (interval.endTicks - interval.startTicks) * step / 12
              const gx = xForTick(position)
              const gain = crossfadeGainAt(track, clip, position)
              const gy = clipTop + clipH - 3 - gain * (bodyH - 6)
              if (step === 0) ctx.moveTo(gx, gy)
              else ctx.lineTo(gx, gy)
            }
            ctx.stroke()
            if (interval.role === 'incoming' && ex - sx > 34) {
              ctx.fillStyle = '#e5ebf5'
              ctx.font = '600 7.5px Inter, system-ui, sans-serif'
              ctx.fillText('XF', sx + 3, bodyTop + 10)
            }
          }
          if (clip.disabled) {
            ctx.fillStyle = 'rgba(8, 9, 12, 0.55)'
            ctx.fillRect(x, bodyTop, w, bodyH)
            ctx.fillStyle = '#aeb6c9'
            ctx.font = '8.5px Inter, system-ui, sans-serif'
            if (w > 46) ctx.fillText(t('Disabled'), x + 6, clipTop + clipH - 7)
          }
          ctx.restore()
          ctx.save()
          ctx.beginPath()
          ctx.rect(LABEL_WIDTH, clipTop, Math.max(0, width - LABEL_WIDTH), clipH)
          ctx.clip()
          ctx.strokeStyle = clipSelected ? '#ffffff' : (clip.disabled ? '#555863' : colorAlpha(clipColor, 0.76))
          ctx.lineWidth = clipSelected ? 1.8 : 1
          ctx.beginPath()
          if (offscreenAudioEdge) {
            ctx.roundRect(x + 0.5, clipTop + 0.5, Math.max(1, w - 1), clipH - 1, r)
          } else {
            ctx.roundRect(x + 0.5, clipTop + 0.5, Math.max(1, w - 1), clipH - 1, r)
          }
          ctx.stroke()
          ctx.restore()
          ctx.lineWidth = 1
        }
      })
      if ((rangeSelection && rangeSelection.endTicks > rangeSelection.startTicks) || vocalRangeDragPreview || marquee) {
        ctx.save()
        ctx.beginPath()
        ctx.rect(LABEL_WIDTH, RULER_HEIGHT, Math.max(0, width - LABEL_WIDTH), Math.max(0, height - RULER_HEIGHT))
        ctx.clip()
        if (rangeSelection && rangeSelection.endTicks > rangeSelection.startTicks) {
          for (const item of rangeSelection.items) {
            const trackIndex = props.project.tracks.findIndex(trackItem => trackItem.id === item.trackId)
            if (trackIndex < 0) continue
            const track = props.project.tracks[trackIndex]
            const clipStartEnd = item.kind === 'audio'
              ? (() => {
                const clip = track.clips.find(clipItem => clipItem.id === item.clipId)
                return clip ? { start: clip.start_ticks, end: clip.start_ticks + clipDuration(clip) } : null
              })()
              : (() => {
                const clip = (track.midi_clips || []).find(clipItem => clipItem.id === item.clipId)
                return clip ? { start: clip.start_ticks, end: clip.start_ticks + clip.duration_ticks } : null
              })()
            if (!clipStartEnd) continue
            const selStart = Math.max(rangeSelection.startTicks, clipStartEnd.start)
            const selEnd = Math.min(rangeSelection.endTicks, clipStartEnd.end)
            if (selEnd <= selStart) continue
            const sx = xForTick(selStart)
            const ex = xForTick(selEnd)
            const y = RULER_HEIGHT + trackIndex * ROW_HEIGHT
            ctx.fillStyle = '#ffffff24'
            ctx.fillRect(sx, y + 4, ex - sx, ROW_HEIGHT - 8)
            ctx.strokeStyle = '#ffffffc8'
            ctx.setLineDash([3, 2])
            ctx.strokeRect(sx + .5, y + 4.5, ex - sx - 1, ROW_HEIGHT - 9)
            ctx.setLineDash([])
          }
          for (const trackId of scoreExportTrackIds(rangeSelection)) {
            const trackIndex = props.project.tracks.findIndex(trackItem => trackItem.id === trackId)
            if (trackIndex < 0) continue
            const track = props.project.tracks[trackIndex]
            if (track.type !== 'vocal') continue
            const y = RULER_HEIGHT + trackIndex * ROW_HEIGHT
            for (const group of vocalClipViews(track, ppq)) {
              const selStart = Math.max(rangeSelection.startTicks, group.start)
              const selEnd = Math.min(rangeSelection.endTicks, group.end)
              if (selEnd <= selStart) continue
              const sx = xForTick(selStart)
              const ex = xForTick(selEnd)
              ctx.fillStyle = '#ffffff24'
              ctx.fillRect(sx, y + 4, ex - sx, ROW_HEIGHT - 8)
              ctx.strokeStyle = '#ffffffc8'
              ctx.setLineDash([3, 2])
              ctx.strokeRect(sx + .5, y + 4.5, ex - sx - 1, ROW_HEIGHT - 9)
              ctx.setLineDash([])
            }
          }
        }
        if (vocalRangeDragPreview) {
          for (const [previewIndex, previewTrackId] of vocalRangeDragPreview.trackIds.entries()) {
            const trackIndex = props.project.tracks.findIndex(track => track.id === previewTrackId)
            if (trackIndex < 0) continue
            const sx = xForTick(Math.max(0, vocalRangeDragPreview.startTicks + vocalRangeDragPreview.deltaTicks))
            const ex = xForTick(Math.max(0, vocalRangeDragPreview.endTicks + vocalRangeDragPreview.deltaTicks))
            const y = RULER_HEIGHT + trackIndex * ROW_HEIGHT
            ctx.fillStyle = '#8f7cff42'
            ctx.fillRect(sx, y + 4, ex - sx, ROW_HEIGHT - 8)
            ctx.strokeStyle = '#d8d0ff'
            ctx.setLineDash([5, 3])
            ctx.lineWidth = 1.6
            ctx.strokeRect(sx + .5, y + 4.5, ex - sx - 1, ROW_HEIGHT - 9)
            ctx.setLineDash([])
            ctx.lineWidth = 1
            ctx.fillStyle = '#f2efff'
            ctx.font = '9px Inter'
            if (previewIndex === 0 && ex - Math.max(LABEL_WIDTH, sx) > 58) {
              const mixedPreview = vocalRangeDragPreview.trackIds.some(trackId => props.project.tracks.find(track => track.id === trackId)?.type !== 'vocal')
              ctx.fillText(mixedPreview ? t('move arrangement range') : t('move vocal range'), Math.max(LABEL_WIDTH + 5, sx + 5), y + 21)
            }
          }
        }
        if (marquee) {
          const x1 = Math.min(marquee.startX, marquee.currentX)
          const x2 = Math.max(marquee.startX, marquee.currentX)
          const y1 = Math.min(marquee.startY, marquee.currentY)
          const y2 = Math.max(marquee.startY, marquee.currentY)
          ctx.fillStyle = '#7c8cff18'
          ctx.fillRect(x1, y1, x2 - x1, y2 - y1)
          ctx.strokeStyle = '#aab6ffcc'
          ctx.setLineDash([4, 3])
          ctx.strokeRect(x1 + .5, y1 + .5, x2 - x1, y2 - y1)
          ctx.setLineDash([])
        }
        ctx.restore()
      }
      ctx.fillStyle = '#15161a'
      ctx.fillRect(0, arrangementScrollTop, width, RULER_HEIGHT)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'
      ctx.beginPath(); ctx.moveTo(0, arrangementScrollTop + RULER_HEIGHT - .5); ctx.lineTo(width, arrangementScrollTop + RULER_HEIGHT - .5); ctx.stroke()
      for (let bar = Math.max(0, barForTick(props.project, liveScroll)); ; bar++) {
        const barStart = ticksForBar(props.project, bar)
        if (barStart >= endTicks) break
        const unit = beatUnitTicks(props.project, barStart)
        const nextBarStart = ticksForBar(props.project, bar + 1)
        for (let bt = barStart; bt < nextBarStart - 0.5; bt += unit) {
          if (bt >= endTicks) break
          const x = Math.floor(xForTick(bt)) + 0.5
          if (x < LABEL_WIDTH || x > width) continue
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.14)'
          ctx.beginPath(); ctx.moveTo(x, arrangementScrollTop + RULER_HEIGHT - 3); ctx.lineTo(x, arrangementScrollTop + RULER_HEIGHT); ctx.stroke()
        }
      }
      const bodyTopY = arrangementScrollTop + RULER_HEIGHT
      ctx.save()
      ctx.beginPath()
      ctx.rect(LABEL_WIDTH, 0, Math.max(0, width - LABEL_WIDTH), height)
      ctx.clip()
      ctx.fillStyle = '#8e94a3'
      ctx.font = '500 10px Inter, system-ui, sans-serif'
      for (let bar = barForTick(props.project, liveScroll); ticksForBar(props.project, bar) < endTicks; bar++) {
        const tick = ticksForBar(props.project, bar)
        if (tick >= liveScroll - barTicks) ctx.fillText(String(bar + 1), xForTick(tick) + 4, arrangementScrollTop + 16)
      }
      if (props.loopRange && props.loopRange.end > props.loopRange.start) {
        const sx = xForTick(props.loopRange.start)
        const ex = xForTick(props.loopRange.end)
        if (ex >= LABEL_WIDTH && sx < width) {
          ctx.fillStyle = props.loopEnabled ? 'rgba(59, 130, 246, 0.14)' : 'rgba(59, 130, 246, 0.06)'
          ctx.fillRect(sx, bodyTopY, ex - sx, Math.max(0, height - bodyTopY))
          const rulerTop = arrangementScrollTop + 2
          const rulerBottom = arrangementScrollTop + RULER_HEIGHT - 2
          ctx.fillStyle = props.loopEnabled ? '#1d4ed8' : '#252f46'
          ctx.fillRect(sx, rulerTop, ex - sx, rulerBottom - rulerTop)
          ctx.strokeStyle = props.loopEnabled ? '#60a5fa' : '#60a5fa66'
          ctx.lineWidth = 1.5
          ctx.strokeRect(sx, rulerTop, ex - sx, rulerBottom - rulerTop)
          ctx.fillStyle = props.loopEnabled ? '#93c5fd' : '#64748b'
          ctx.fillRect(sx - 2, rulerTop, 4, rulerBottom - rulerTop)
          ctx.fillRect(ex - 2, rulerTop, 4, rulerBottom - rulerTop)
          ctx.font = '600 9.5px Inter, system-ui, sans-serif'
          const loopLabelStart = Math.max(LABEL_WIDTH + 5, sx + 6)
          const loopLabelMaxW = ex - loopLabelStart - 4
          if (props.loopEnabled && loopLabelMaxW > 18) ctx.fillText(t('loop'), loopLabelStart, arrangementScrollTop + 16, loopLabelMaxW)
        }
      }
      if (props.repaintRange.end > props.repaintRange.start) {
        const startTicks = secondsToTicks(props.project, props.repaintRange.start)
        const endTicks = secondsToTicks(props.project, props.repaintRange.end)
        const sx = xForTick(startTicks)
        const ex = xForTick(endTicks)
        if (ex >= LABEL_WIDTH && sx < width) {
          ctx.fillStyle = '#f4b94224'
          ctx.fillRect(sx, bodyTopY, ex - sx, Math.max(0, height - bodyTopY))
          ctx.strokeStyle = '#f4b942'
          ctx.lineWidth = 1.5
          ctx.strokeRect(sx, bodyTopY, ex - sx, Math.max(0, height - bodyTopY))
          ctx.fillStyle = '#ffd27a'
          ctx.font = '10px Inter'
          const repaintLabelStart = Math.max(LABEL_WIDTH + 5, sx + 5)
          const repaintLabelMaxW = ex - repaintLabelStart - 4
          if (repaintLabelMaxW > 6) {
            ctx.save()
            const labelText = t('repaint region')
            const textW = Math.min(repaintLabelMaxW, ctx.measureText(labelText).width)
            const badgeW = textW + 10
            const loopBlocksRuler = Boolean(props.loopEnabled && props.loopRange && props.loopRange.end > props.loopRange.start && (ex - sx) < 120)
            const badgeX = Math.max(LABEL_WIDTH + 22, Math.min(ex - badgeW - 4, sx + 5))
            const badgeY = loopBlocksRuler ? Math.max(bodyTopY + 4, height - 20) : arrangementScrollTop + 4
            const finalX = loopBlocksRuler ? Math.max(LABEL_WIDTH + 5, sx + 5) : badgeX
            ctx.fillStyle = 'rgba(34, 26, 10, 0.94)'
            ctx.beginPath()
            ctx.roundRect(finalX, badgeY, badgeW, 16, 4)
            ctx.fill()
            ctx.strokeStyle = 'rgba(244, 185, 66, 0.72)'
            ctx.lineWidth = 1
            ctx.stroke()
            ctx.fillStyle = '#ffd27a'
            ctx.textBaseline = 'middle'
            ctx.fillText(labelText, finalX + 5, badgeY + 8, Math.max(4, badgeW - 10))
            ctx.restore()
          }
        }
      }
      ctx.restore()
      if (snapGuideTicks !== null) {
        const guideX = Math.floor(xForTick(snapGuideTicks)) + 0.5
        if (guideX >= LABEL_WIDTH && guideX <= width) {
          ctx.strokeStyle = '#67e8f9'
          ctx.lineWidth = 1.5
          ctx.beginPath()
          ctx.moveTo(guideX, bodyTopY)
          ctx.lineTo(guideX, height)
          ctx.stroke()
          ctx.lineWidth = 1
        }
      }

      ctx.restore()
    }
    drawRef.current = draw
    draw()
  }, [props.project, props.selectedTrackId, props.selectedMidiClipId, props.selectedVocalClipId, props.repaintRange, props.loopRange, props.loopEnabled, waveforms, selectedClips, marquee, rangeSelection, vocalRangeDragPreview, snapGuideTicks, arrangementScrollTop, pxPerBeat, ppq, snapGrid, wrapResizeVersion, locale, t])

  useDevicePixelRatioChange(() => {
    drawRef.current()
  })

  useEffect(() => {
    return subscribeTimelineScroll((nextScroll, sourceId) => {
      if (sourceId === 'piano-roll') return
      scrollTicksRef.current = nextScroll
      edgeScrollTicksRef.current = nextScroll
      drawRef.current()
      const el = playheadOverlayRef.current
      if (el) {
        const px = LABEL_WIDTH + ((playheadTicksRef.current - nextScroll) / ppqRef.current) * pxPerBeatRef.current
        if (px < LABEL_WIDTH) {
          el.style.display = 'none'
        } else {
          el.style.display = ''
          el.style.transform = `translateX(${px}px)`
        }
      }
    })
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const handleNativeWheel = (event: WheelEvent) => {
      const unitScale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1
      const deltaX = event.deltaX * unitScale
      const deltaY = event.deltaY * unitScale
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault()
        const rect = canvas.getBoundingClientRect()
        props.onTimelineChange(zoomTimelineAt({ ...props.timeline, scrollTicks: getLiveScrollTicks() }, event.clientX - rect.left, LABEL_WIDTH, deltaY > 0 ? .9 : 1.1, ppq))
      } else if (event.shiftKey) {
        event.preventDefault()
        props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaY * 2 + deltaX * 2) }, { sourceId: 'arrangement' })
      } else if (deltaX) {
        event.preventDefault()
        props.onTimelineChange({ ...props.timeline, scrollTicks: Math.max(0, getLiveScrollTicks() + deltaX * 2) }, { sourceId: 'arrangement' })
      }
    }
    canvas.addEventListener('wheel', handleNativeWheel, { passive: false })
    return () => canvas.removeEventListener('wheel', handleNativeWheel)
  }, [props.timeline, props.onTimelineChange, pxPerBeat])

  function pointer(event: React.PointerEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    return { x: event.clientX - rect.left, y: event.clientY - rect.top }
  }

  function trackAt(y: number) {
    const index = Math.floor((y - RULER_HEIGHT) / ROW_HEIGHT)
    return index >= 0 ? props.project.tracks[index] : undefined
  }

  function trackById(trackId: string): Track | undefined {
    return props.project.tracks.find(item => item.id === trackId)
  }

  function frozenTrackMessage(track: Track): string {
    return t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: track.name })
  }

  function hitAudioClipList(track: Track) {
    const frozenActive = frozenTrackIsFresh(props.project, track)
    const cacheId = track.frozen?.audio_clip_id || null
    if (!track.frozen) return track.clips
    return track.clips.filter(clip => frozenActive ? clip.id === cacheId : clip.id !== cacheId)
  }

  function frozenSourceHidden(track: Track) {
    return frozenTrackIsFresh(props.project, track)
  }

  function noteGroups(track: Track) {
    const groups: { start: number; end: number; noteIds: string[] }[] = []
    const sorted = [...track.notes].sort((a, b) => a.start_ticks - b.start_ticks)
    for (const note of sorted) {
      const end = note.start_ticks + note.duration_ticks
      const last = groups[groups.length - 1]
      if (last && note.start_ticks - last.end <= ppq * 2) {
        last.end = end
        last.noteIds.push(note.id)
      } else {
        groups.push({ start: note.start_ticks, end, noteIds: [note.id] })
      }
    }
    return groups
  }

  function clipDuration(clip: any) {
    return clip.duration_ticks || ppq * 8
  }

  function clipAt(track: Track, x: number) {
    // Hit testing must match canvas paint order: later clips are drawn on top,
    // so the visible/topmost overlapping clip receives the pointer first.
    return [...hitAudioClipList(track)].reverse().find(clip => {
      const duration = clipDuration(clip)
      const x1 = xForTick(clip.start_ticks)
      const x2 = x1 + Math.max(14, (duration / ppq) * pxPerBeat)
      return x >= x1 && x <= x2
    })
  }

  function midiClipAt(track: Track, x: number): MidiClip | undefined {
    return [...(frozenSourceHidden(track) ? [] : track.midi_clips || [])].reverse().find(clip => {
      const x1 = xForTick(clip.start_ticks)
      const x2 = x1 + Math.max(14, (clip.duration_ticks / ppq) * pxPerBeat)
      return x >= x1 && x <= x2
    })
  }

  function vocalClipAt(track: Track, x: number) {
    return [...(frozenSourceHidden(track) ? [] : track.vocal_clips || [])].reverse().find(clip => {
      const x1 = xForTick(clip.start_ticks)
      const x2 = x1 + Math.max(10, (clip.duration_ticks / ppq) * pxPerBeat)
      return x >= x1 && x <= x2
    })
  }

  function vocalClipEdgeAt(track: Track, x: number) {
    for (const clip of [...(frozenSourceHidden(track) ? [] : track.vocal_clips || [])].reverse()) {
      const x1 = xForTick(clip.start_ticks)
      const x2 = x1 + Math.max(10, (clip.duration_ticks / ppq) * pxPerBeat)
      if (Math.abs(x - x1) <= 6) return { clip, edge: 'left' as const }
      if (Math.abs(x - x2) <= 6) return { clip, edge: 'right' as const }
    }
    return null
  }

  function vocalClipMoveValid(track: Track, memberNotes: Note[], deltaTicks: number, movingIds: Set<string>, originalStarts: Record<string, number>, movingClipId: string | undefined, clipStart: number, clipDuration: number) {
    const clipEnd = clipStart + clipDuration
    const boundaryClear = (track.vocal_clips || []).every(other => {
      if (other.id === movingClipId) return true
      const otherEnd = other.start_ticks + other.duration_ticks
      return clipEnd <= other.start_ticks || clipStart >= otherEnd
    })
    if (!boundaryClear) return false
    return memberNotes.every(note => {
      const start = (originalStarts[note.id] ?? note.start_ticks) + deltaTicks
      const end = start + note.duration_ticks
      return track.notes.every(other => {
        if (movingIds.has(other.id)) return true
        const otherEnd = other.start_ticks + other.duration_ticks
        return end <= other.start_ticks || start >= otherEnd
      })
    })
  }

  function midiClipRightEdgeAt(track: Track, x: number): MidiClip | undefined {
    return [...(frozenSourceHidden(track) ? [] : track.midi_clips || [])].reverse().find(clip => {
      const x1 = xForTick(clip.start_ticks)
      const x2 = x1 + Math.max(14, (clip.duration_ticks / ppq) * pxPerBeat)
      return Math.abs(x - x2) <= 6
    })
  }

  function midiClipFadeAt(track: Track, x: number, y: number) {
    const trackIndex = props.project.tracks.findIndex(item => item.id === track.id)
    const rowY = RULER_HEIGHT + trackIndex * ROW_HEIGHT
    const bodyTop = rowY + CLIP_TOP_OFFSET + CLIP_HEADER_HEIGHT
    if (y < bodyTop + 1 || y > bodyTop + 9) return null
    const hits: Array<{ clip: MidiClip; edge: 'in' | 'out'; position: number }> = []
    for (const clip of [...(frozenSourceHidden(track) ? [] : track.midi_clips || [])].reverse()) {
      const x1 = xForTick(clip.start_ticks)
      const width = Math.max(14, (clip.duration_ticks / ppq) * pxPerBeat)
      const x2 = x1 + width
      const fadeInEnd = x1 + Math.min(width / 2, ((clip.fade_in_ticks || 0) / ppq) * pxPerBeat)
      const fadeOutStart = x2 - Math.min(width / 2, ((clip.fade_out_ticks || 0) / ppq) * pxPerBeat)
      if ((clip.fade_in_ticks || 0) > 0 && Math.abs(x - fadeInEnd) <= 8) hits.push({ clip, edge: 'in', position: fadeInEnd })
      else if ((clip.fade_out_ticks || 0) > 0 && Math.abs(x - fadeOutStart) <= 8) hits.push({ clip, edge: 'out', position: fadeOutStart })
      else if (Math.abs(x - x1) <= 8) hits.push({ clip, edge: 'in', position: x1 })
      else if (Math.abs(x - x2) <= 8) hits.push({ clip, edge: 'out', position: x2 })
    }
    const incoming = hits.find(hit => hit.edge === 'in')
    const outgoing = hits.find(hit => hit.edge === 'out')
    if (incoming && outgoing && Math.abs(incoming.position - outgoing.position) <= 4) {
      return { ...incoming, pairedClip: outgoing.clip, pairedEdge: 'out' as const }
    }
    return hits[0] || null
  }

  function clipFadeAt(track: Track, x: number, y: number) {
    const trackIndex = props.project.tracks.findIndex(item => item.id === track.id)
    const rowY = RULER_HEIGHT + trackIndex * ROW_HEIGHT
    const bodyTop = rowY + CLIP_TOP_OFFSET + CLIP_HEADER_HEIGHT
    if (y < bodyTop + 1 || y > bodyTop + 9) return null
    for (const clip of [...hitAudioClipList(track)].reverse()) {
      const duration = clipDuration(clip)
      const x1 = xForTick(clip.start_ticks)
      const width = Math.max(14, (duration / ppq) * pxPerBeat)
      const x2 = x1 + width
      const fadeInEnd = x1 + Math.min(width / 2, ((clip.fade_in_ticks || 0) / ppq) * pxPerBeat)
      const fadeOutStart = x2 - Math.min(width / 2, ((clip.fade_out_ticks || 0) / ppq) * pxPerBeat)
      if ((clip.fade_in_ticks || 0) > 0 && Math.abs(x - fadeInEnd) <= 8) return { clip, edge: 'in' as const }
      if ((clip.fade_out_ticks || 0) > 0 && Math.abs(x - fadeOutStart) <= 8) return { clip, edge: 'out' as const }
      if (Math.abs(x - x1) <= 8) return { clip, edge: 'in' as const }
      if (Math.abs(x - x2) <= 8) return { clip, edge: 'out' as const }
    }
    return null
  }

  function clipEdgeAt(track: Track, x: number) {
    for (const clip of [...hitAudioClipList(track)].reverse()) {
      const duration = clipDuration(clip)
      const x1 = xForTick(clip.start_ticks)
      const x2 = x1 + Math.max(14, (duration / ppq) * pxPerBeat)
      if (Math.abs(x - x1) <= 6) return { clip, edge: 'left' as const }
      if (Math.abs(x - x2) <= 6) return { clip, edge: 'right' as const }
    }
    return null
  }

  function noteGroupAt(track: Track, x: number) {
    if (frozenSourceHidden(track)) return undefined
    return noteGroups(track).find(group => {
      const x1 = xForTick(group.start)
      const x2 = xForTick(group.end)
      return x >= x1 && x <= x2
    })
  }

  function selectionHas(trackId: string, clipId: string) {
    return selectedClips.some(item => item.trackId === trackId && item.clipId === clipId)
  }

  function clipSelectionItems(selection = selectedClips) {
    return selection.flatMap(item => {
      const track = props.project.tracks.find(trackItem => trackItem.id === item.trackId)
      const clip = track?.clips.find(clipItem => clipItem.id === item.clipId)
      return track && clip ? [{ trackId: item.trackId, clipId: item.clipId, clip }] : []
    })
  }

  function selectWholeClipRange(trackId: string, kind: 'audio' | 'midi', clipId: string) {
    const track = props.project.tracks.find(item => item.id === trackId)
    if (!track || track.frozen) return
    if (kind === 'audio') {
      const clip = track.clips.find(item => item.id === clipId)
      if (!clip) return
      setRangeSelection({ startTicks: clip.start_ticks, endTicks: clip.start_ticks + clipDuration(clip), items: [{ trackId, kind, clipId }] })
    } else {
      const clip = (track.midi_clips || []).find(item => item.id === clipId)
      if (!clip) return
      setRangeSelection({ startTicks: clip.start_ticks, endTicks: clip.start_ticks + clip.duration_ticks, items: [{ trackId, kind, clipId }], scoreTrackIds: [trackId] })
    }
  }

  function clipInSelectedRange(trackId: string, kind: 'audio' | 'midi', clipId: string, x: number) {
    if (!rangeSelection) return false
    const ticks = tickForX(x)
    return ticks >= rangeSelection.startTicks && ticks < rangeSelection.endTicks &&
      rangeSelection.items.some(item => item.trackId === trackId && item.kind === kind && item.clipId === clipId)
  }

  function scoreExportTrackIds(selection: RangeSelectionState) {
    const ids = new Set(selection.scoreTrackIds || [])
    for (const item of selection.items) {
      if (item.kind === 'midi') ids.add(item.trackId)
    }
    return [...ids].sort()
  }

  function scoreSelectionExportUrl(fmt: 'mid' | 'ufdata') {
    if (!rangeSelection) return ''
    return api.exportUrl(props.project.id, fmt, { start: rangeSelection.startTicks, end: rangeSelection.endTicks }, { track_ids: scoreExportTrackIds(rangeSelection).join(',') })
  }

  async function exportSelectedScore(fmt: 'mid' | 'ufdata') {
    if (!rangeSelection) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const browserUrl = scoreSelectionExportUrl(fmt)
    const closeAndDownload = () => {
      window.location.href = browserUrl
      setMenu(null)
    }
    if (!isDesktopWebView()) {
      closeAndDownload()
      return
    }
    const extension = fmt === 'mid' ? '.mid' : '.ufdata'
    const stem = (props.project.title || 'bdf-studio').trim().replace(/[\\/:*?"<>|]+/g, '_') || 'bdf-studio'
    const dialog = await saveDesktopFileDialog({
      save_filename: `${stem}_selection${extension}`,
      file_types: [`${fmt === 'mid' ? 'MIDI' : 'UFDATA'} file (*${extension})`],
    })
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    if (!dialog) {
      closeAndDownload()
      return
    }
    if (!dialog.ok) {
      setClipToolError(dialog.error || t('Native save dialog failed'))
      return
    }
    if (dialog.canceled || !dialog.path) return
    let targetPath = dialog.path
    if (!targetPath.toLowerCase().endsWith(extension.toLowerCase())) targetPath += extension
    try {
      await api.exportDesktopProject({
        project_id: targetProjectId,
        fmt,
        target_path: targetPath,
        start_ticks: Math.round(rangeSelection.startTicks),
        end_ticks: Math.round(rangeSelection.endTicks),
        track_ids: scoreExportTrackIds(rangeSelection).join(','),
      }, desktopSessionToken())
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    }
  }

  async function flushBeforeServerOp(targetProjectId?: string, expectedEpoch?: number): Promise<boolean> {
    const resolvedProjectId = targetProjectId ?? props.project.id
    const resolvedEpoch = expectedEpoch ?? projectEpochRef.current
    if (props.onFlushSave) {
      const ok = await props.onFlushSave()
      if (!ok && projectIdRef.current === resolvedProjectId && projectEpochRef.current === resolvedEpoch) {
        setClipToolError(t('Save failed; could not sync latest arrangement edits before server operation'))
      }
      return ok
    }
    await api.saveProject(props.project)
    return true
  }

  function beginRangeMove(track: Track, pos: { x: number; y: number }, sourceClipId: string, sourceKind: 'audio' | 'midi') {
    if (!rangeSelection) return
    if (beginVocalRangeMove(track, pos, true)) return
    const movableRangeItems = rangeSelection.items.filter(item => {
      const owner = props.project.tracks.find(candidate => candidate.id === item.trackId)
      return owner && !owner.frozen
    })
    if (!movableRangeItems.length) return
    props.beginTransaction()
    dragRef.current = {
      kind: 'range-move',
      trackId: track.id,
      startX: pos.x,
      startY: pos.y,
      originalStart: rangeSelection.startTicks,
      clipId: sourceClipId,
      rangeSourceKind: sourceKind,
      rangeStartTicks: rangeSelection.startTicks,
      rangeEndTicks: rangeSelection.endTicks,
      rangeItems: movableRangeItems.map(item => ({ ...item })),
      rangePieces: [],
      rangeSplitDone: false,
      rangeDeltaTicks: 0,
    }
    setMenu(null)
  }


  function draggableVocalRangeIds(selection: RangeSelectionState | null) {
    if (!selection) return []
    return vocalRangeTrackIds(selection)
  }

  function mixedRangeMediaTrackIds(selection: RangeSelectionState | null) {
    if (!selection) return []
    return [...new Set(selection.items.map(item => item.trackId).filter(trackId => {
      const track = props.project.tracks.find(item => item.id === trackId)
      return track && track.type !== 'vocal' && !track.frozen
    }))]
  }

  function orderedRangeTrackIds(trackIds: string[]) {
    const wanted = new Set(trackIds)
    return props.project.tracks.filter(track => wanted.has(track.id)).map(track => track.id)
  }

  function verticalVocalRangeTargets(trackIds: string[], requestedTrackDelta: number) {
    const vocalLanes = props.project.tracks.map((track, index) => ({ track, index })).filter(item => item.track.type === 'vocal' && !item.track.frozen)
    const lanePositions = trackIds.map(trackId => vocalLanes.findIndex(item => item.track.id === trackId))
    if (!vocalLanes.length || lanePositions.some(position => position < 0)) return { trackDelta: 0, targetIds: trackIds }
    const minimum = Math.min(...lanePositions)
    const maximum = Math.max(...lanePositions)
    const trackDelta = Math.max(-minimum, Math.min(vocalLanes.length - 1 - maximum, requestedTrackDelta))
    const targetIds = trackIds.map((trackId, index) => vocalLanes[lanePositions[index] + trackDelta]?.track.id || trackId)
    return { trackDelta, targetIds }
  }

  function verticalArrangementRangeTargets(mediaTrackIds: string[], vocalTrackIds: string[], items: RangeClipItem[], requestedTrackDelta: number) {
    const typedTargets = (trackIds: string[], types: string[]) => {
      const lanes = props.project.tracks.filter(track => types.includes(track.type) && !track.frozen)
      const positions = trackIds.map(trackId => lanes.findIndex(track => track.id === trackId))
      if (!trackIds.length || !lanes.length || positions.some(position => position < 0)) {
        return { targetIds: trackIds, trackDelta: 0 }
      }
      const minimum = Math.min(...positions)
      const maximum = Math.max(...positions)
      const trackDelta = Math.max(-minimum, Math.min(lanes.length - 1 - maximum, requestedTrackDelta))
      return { targetIds: trackIds.map((trackId, index) => lanes[positions[index] + trackDelta]?.id || trackId), trackDelta }
    }
    const audioSourceIds = mediaTrackIds.filter(trackId => items.some(item => item.trackId === trackId && item.kind === 'audio'))
    const midiSourceIds = mediaTrackIds.filter(trackId => items.some(item => item.trackId === trackId && item.kind === 'midi'))
    const audio = typedTargets(audioSourceIds, ['audio', 'accompaniment'])
    const midi = typedTargets(midiSourceIds, ['midi', 'ai_instrument'])
    const vocal = verticalVocalRangeTargets(vocalTrackIds, requestedTrackDelta)
    const targetBySource = new Map<string, string>()
    audioSourceIds.forEach((trackId, index) => targetBySource.set(trackId, audio.targetIds[index] || trackId))
    midiSourceIds.forEach((trackId, index) => targetBySource.set(trackId, midi.targetIds[index] || trackId))
    vocalTrackIds.forEach((trackId, index) => targetBySource.set(trackId, vocal.targetIds[index] || trackId))
    const sourceIds = [...mediaTrackIds, ...vocalTrackIds]
    const targetIds = sourceIds.map(trackId => targetBySource.get(trackId) || trackId)
    const changed = targetIds.some((trackId, index) => trackId !== sourceIds[index])
    const appliedDelta = requestedTrackDelta >= 0
      ? Math.max(audio.trackDelta, midi.trackDelta, vocal.trackDelta)
      : Math.min(audio.trackDelta, midi.trackDelta, vocal.trackDelta)
    return { trackDelta: changed ? appliedDelta : 0, targetIds }
  }

  function clipRangeMoveFloor(track: Track, startTicks: number, endTicks: number) {
    const starts = [
      ...track.clips
        .filter(clip => clip.start_ticks < endTicks && clip.start_ticks + clipDuration(clip) > startTicks)
        .map(clip => Math.max(clip.start_ticks, startTicks)),
      ...(track.midi_clips || [])
        .filter(clip => clip.start_ticks < endTicks && clip.start_ticks + clip.duration_ticks > startTicks)
        .map(clip => Math.max(clip.start_ticks, startTicks)),
    ]
    return starts.length ? Math.min(...starts) : startTicks
  }

  function vocalRangeMoveFloor(track: Track, startTicks: number, endTicks: number) {
    const starts = track.notes
      .filter(note => note.start_ticks < endTicks && note.start_ticks + note.duration_ticks > startTicks)
      .map(note => Math.max(note.start_ticks, startTicks))
    return starts.length ? Math.min(...starts) : startTicks
  }

  function beginVocalRangeMove(track: Track, pos: { x: number; y: number }, allowMediaStart = false) {
    const vocalTrackIds = draggableVocalRangeIds(rangeSelection)
    const mediaTrackIds = mixedRangeMediaTrackIds(rangeSelection)
    if (!rangeSelection || !(vocalTrackIds.includes(track.id) || (allowMediaStart && mediaTrackIds.includes(track.id)))) return false
    const previewTrackIds = orderedRangeTrackIds([...mediaTrackIds, ...vocalTrackIds])
    dragRef.current = {
      kind: 'vocal-range-move',
      trackId: track.id,
      startX: pos.x,
      startY: pos.y,
      originalStart: rangeSelection.startTicks,
      rangeStartTicks: rangeSelection.startTicks,
      rangeEndTicks: rangeSelection.endTicks,
      rangeDeltaTicks: 0,
      vocalTrackIds,
      mediaTrackIds,
      rangeItems: rangeSelection.items.map(item => ({ ...item })),
    }
    setVocalRangeDragPreview({ startTicks: rangeSelection.startTicks, endTicks: rangeSelection.endTicks, deltaTicks: 0, trackIds: previewTrackIds })
    setClipToolError('')
    setMenu(null)
    return true
  }

  async function finishVocalRangeMove(drag: DragState) {
    const trackIds = drag.vocalTrackIds || []
    const startTicks = drag.rangeStartTicks || 0
    const endTicks = drag.rangeEndTicks || startTicks
    const deltaTicks = drag.rangeDeltaTicks || 0
    const trackDelta = drag.rangeTrackDelta || 0
    const mediaTrackIds = drag.mediaTrackIds || []
    if (!trackIds.length && !mediaTrackIds.length) return
    if (!deltaTicks && !trackDelta) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      // The copy atom shares the same boundary splitter and performs the
      // non-mutating sustained-vowel/vibrato validation before move commits.
      for (const trackId of trackIds) {
        await api.copyVocalRange(targetProjectId, trackId, startTicks, endTicks)
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      }
      const response = mediaTrackIds.length
        ? await api.moveArrangementRange(targetProjectId, mediaTrackIds, trackIds, startTicks, endTicks, deltaTicks, trackDelta)
        : await api.moveVocalRanges(targetProjectId, trackIds, startTicks, endTicks, deltaTicks, trackDelta)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const appliedDelta = Number(response.delta_ticks ?? deltaTicks)
      const targetTrackIds = trackIds.map(trackId => response.vocal_tracks?.find((item: any) => item.track_id === trackId)?.target_track_id || response.tracks?.find((item: any) => item.track_id === trackId)?.target_track_id || trackId)
      const targetMediaTrackIds = mediaTrackIds.map(trackId => response.media_tracks?.find((item: any) => item.track_id === trackId)?.target_track_id || trackId)
      const mutationTrackIds = [...new Set([...mediaTrackIds, ...targetMediaTrackIds, ...trackIds, ...targetTrackIds])]
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => mediaTrackIds.length
        ? mergeArrangementRangeMutation(project, response.project, mutationTrackIds, undoBase)
        : mergeVocalRangeMutation(project, response.project, mutationTrackIds, undoBase), epoch)) return
      const movedStart = Math.max(0, startTicks + appliedDelta)
      const movedEnd = movedStart + (endTicks - startTicks)
      const movedItems: RangeClipItem[] = []
      if (mediaTrackIds.length) {
        for (const trackId of targetMediaTrackIds) {
          const serverTrack = response.project?.tracks?.find((track: any) => track.id === trackId)
          for (const clip of serverTrack?.clips || []) {
            if (clip.start_ticks < movedEnd && clip.start_ticks + (clip.duration_ticks || ppqRef.current * 8) > movedStart) {
              movedItems.push({ trackId, kind: 'audio', clipId: clip.id })
            }
          }
          for (const clip of serverTrack?.midi_clips || []) {
            if (clip.start_ticks < movedEnd && clip.start_ticks + clip.duration_ticks > movedStart) {
              movedItems.push({ trackId, kind: 'midi', clipId: clip.id })
            }
          }
        }
      }
      setRangeSelection({ startTicks: movedStart, endTicks: movedEnd, items: movedItems, scoreTrackIds: orderedRangeTrackIds(targetTrackIds) })
    } catch (error) {
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      setClipToolError(arrangementErrorDetail(error))
      setRangeSelection({ startTicks, endTicks, items: (drag.rangeItems || []).map(item => ({ ...item })), scoreTrackIds: trackIds })
    }
  }

  function onPointerDown(event: React.PointerEvent) {
    handleCanvasPointerDown(event)
    if (dragRef.current || loopDragRef.current || repaintDragRef.current || marqueeRef.current) {
      startEdgeScrollLoopRef.current()
    }
  }

  function handleCanvasPointerDown(event: React.PointerEvent) {
    edgePointerRef.current = { clientX: event.clientX, clientY: event.clientY, ctrlKey: Boolean(event.ctrlKey), metaKey: Boolean(event.metaKey), shiftKey: Boolean(event.shiftKey), altKey: Boolean(event.altKey) }
    const pos = pointer(event)
    setWarpMarkerSelection(null)
    if (event.button !== 0) return
    if (event.altKey && pos.x >= LABEL_WIDTH) {
      const ticks = tickForX(pos.x)
      repaintDragRef.current = { anchorTicks: ticks, currentTicks: ticks }
      props.onRepaintRange({
        start: ticksToSeconds(props.project, ticks),
        end: ticksToSeconds(props.project, ticks) + 0.001,
      })
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    if (pos.y >= arrangementScrollTop && pos.y < arrangementScrollTop + RULER_HEIGHT && pos.x < LABEL_WIDTH) return
    if (pos.y >= arrangementScrollTop && pos.y < arrangementScrollTop + RULER_HEIGHT && pos.x >= LABEL_WIDTH) {
      const existing = props.loopRange && props.loopRange.end > props.loopRange.start ? props.loopRange : null
      if (existing) {
        const sx = xForTick(existing.start)
        const ex = xForTick(existing.end)
        const edgeSlop = 7
        if (Math.abs(pos.x - sx) <= edgeSlop) {
          loopDragRef.current = { mode: 'resize-start', anchorTicks: tickForX(pos.x), startX: pos.x, moved: false, originalStart: existing.start, originalEnd: existing.end }
          canvasRef.current?.setPointerCapture(event.pointerId)
          return
        }
        if (Math.abs(pos.x - ex) <= edgeSlop) {
          loopDragRef.current = { mode: 'resize-end', anchorTicks: tickForX(pos.x), startX: pos.x, moved: false, originalStart: existing.start, originalEnd: existing.end }
          canvasRef.current?.setPointerCapture(event.pointerId)
          return
        }
        if (pos.x > sx && pos.x < ex) {
          loopDragRef.current = { mode: 'move', anchorTicks: tickForX(pos.x), startX: pos.x, moved: false, originalStart: existing.start, originalEnd: existing.end }
          canvasRef.current?.setPointerCapture(event.pointerId)
          return
        }
      }
      loopDragRef.current = { mode: 'create', anchorTicks: tickForX(pos.x), startX: pos.x, moved: false }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    if (props.voicePlacement && pos.y >= arrangementScrollTop + RULER_HEIGHT) {
      if (pos.x < LABEL_WIDTH) {
        setClipToolError(t('Click inside the musical canvas to place the armed voice'))
        return
      }
      const rawTicks = tickForX(pos.x)
      const ticks = event.altKey ? rawTicks : snapMusicalTicks(rawTicks)
      if (placeVoiceAt(props.voicePlacement, trackAt(pos.y), ticks)) props.onVoicePlacementChange?.(null)
      return
    }
    const track = trackAt(pos.y)
    if (!track) return
    props.onSelect(track.id)
    if (pos.x < LABEL_WIDTH) return
    if (track.type === 'midi' || track.type === 'ai_instrument') {
      const midiFade = midiClipFadeAt(track, pos.x, pos.y)
      if (midiFade) {
        if (track.frozen) {
          setClipToolError(frozenTrackMessage(track))
          return
        }
        selectMidiClipExclusive(track.id, midiFade.clip.id)
        props.beginTransaction()
        dragRef.current = {
          kind: midiFade.edge === 'in' ? 'midi-fade-in' : 'midi-fade-out',
          trackId: track.id,
          startX: pos.x,
          startY: pos.y,
          clipId: midiFade.clip.id,
          originalStart: midiFade.clip.start_ticks,
          originalDuration: midiFade.clip.duration_ticks,
          originalFade: midiFade.edge === 'in' ? (midiFade.clip.fade_in_ticks || 0) : (midiFade.clip.fade_out_ticks || 0),
          pairedClipId: 'pairedClip' in midiFade ? midiFade.pairedClip.id : undefined,
          pairedOriginalFade: 'pairedClip' in midiFade ? (midiFade.pairedClip.fade_out_ticks || 0) : undefined,
        }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      const midiEdge = midiClipRightEdgeAt(track, pos.x)
      if (midiEdge) {
        if (track.frozen) {
          setClipToolError(frozenTrackMessage(track))
          return
        }
        selectMidiClipExclusive(track.id, midiEdge.id)
        props.beginTransaction()
        dragRef.current = { kind: 'midi-resize', trackId: track.id, startX: pos.x, startY: pos.y, clipId: midiEdge.id, originalStart: midiEdge.start_ticks, originalDuration: midiEdge.duration_ticks }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      const midiClip = midiClipAt(track, pos.x)
      const midiRowY = RULER_HEIGHT + props.project.tracks.findIndex(trackItem => trackItem.id === track.id) * ROW_HEIGHT
      if (midiClip && !track.frozen && pos.y <= midiRowY + CLIP_HEADER_BOTTOM && clipInSelectedRange(track.id, 'midi', midiClip.id, pos.x)) {
        beginRangeMove(track, pos, midiClip.id, 'midi')
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      if (midiClip && event.button === 0 && pos.y > midiRowY + CLIP_HEADER_BOTTOM) {
        const additive = event.ctrlKey || event.metaKey
        if (!additive) setSelectedClips([])
        setMarquee({ startX: pos.x, startY: pos.y, currentX: pos.x, currentY: pos.y, additive })
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      if (midiClip) {
        selectMidiClipExclusive(track.id, midiClip.id)
        setRangeSelection(null)
        if (track.frozen) return
        props.beginTransaction()
        dragRef.current = { kind: 'midi-clip', trackId: track.id, startX: pos.x, startY: pos.y, clipId: midiClip.id, originalStart: midiClip.start_ticks, originalDuration: midiClip.duration_ticks, originalMidiSourceType: track.type, clipAssignments: { [midiClip.id]: track.id } }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
    }
    if (track.type === 'vocal') {
      const vocalClip = vocalClipAt(track, pos.x)
      const vocalRowY = RULER_HEIGHT + props.project.tracks.findIndex(trackItem => trackItem.id === track.id) * ROW_HEIGHT
      const ticksAtPointer = tickForX(pos.x)
      const selectionTouchesThisVocalTrack = Boolean(rangeSelection && ticksAtPointer >= rangeSelection.startTicks && ticksAtPointer < rangeSelection.endTicks && scoreExportTrackIds(rangeSelection).includes(track.id))
      const vocalEdge = vocalClipEdgeAt(track, pos.x)
      if (vocalEdge && event.button === 0) {
        selectVocalClipExclusive(track.id, vocalEdge.clip.id)
        if (track.frozen) {
          setClipToolError(frozenTrackMessage(track))
          return
        }
        props.beginTransaction()
        dragRef.current = { kind: vocalEdge.edge === 'left' ? 'vocal-resize-left' : 'vocal-resize-right', trackId: track.id, startX: pos.x, startY: pos.y, clipId: vocalEdge.clip.id, originalStart: vocalEdge.clip.start_ticks, originalDuration: vocalEdge.clip.duration_ticks }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      if (vocalClip && !track.frozen && selectionTouchesThisVocalTrack && pos.y <= vocalRowY + CLIP_HEADER_BOTTOM && beginVocalRangeMove(track, pos)) {
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      if (vocalClip && event.button === 0 && pos.y > vocalRowY + CLIP_HEADER_BOTTOM) {
        const additive = event.ctrlKey || event.metaKey
        if (!additive) setSelectedClips([])
        setMarquee({ startX: pos.x, startY: pos.y, currentX: pos.x, currentY: pos.y, additive })
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
      if (vocalClip) {
        selectVocalClipExclusive(track.id, vocalClip.id)
        setRangeSelection(null)
        if (track.frozen) return
        props.beginTransaction()
        const noteOriginals: Record<string, number> = {}
        for (const note of track.notes) if (note.clip_id === vocalClip.id) noteOriginals[note.id] = note.start_ticks
        const breathOriginals: Record<string, number> = {}
        const vocalClipEnd = vocalClip.start_ticks + vocalClip.duration_ticks
        for (const breath of track.breaths || []) {
          if (breath.start_ticks >= vocalClip.start_ticks && breath.start_ticks < vocalClipEnd) {
            breathOriginals[breath.id] = breath.start_ticks
          }
        }
        const automationOriginals: Record<string, { ticks: number; [key: string]: any }[]> = {}
        for (const lane of ['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender']) {
          automationOriginals[lane] = (((vocalClip.automation as any)?.[lane] || []) as { ticks: number; [key: string]: any }[]).map(point => ({ ...point }))
        }
        dragRef.current = {
          kind: 'vocal-clip',
          trackId: track.id,
          startX: pos.x,
          startY: pos.y,
          clipId: vocalClip.id,
          originalStart: vocalClip.start_ticks,
          originalDuration: vocalClip.duration_ticks,
          noteOriginals,
          breathOriginals,
          automationOriginals,
          clipAssignments: { [vocalClip.id]: track.id },
        }
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
    }
    const fadeHit = clipFadeAt(track, pos.x, pos.y)
    if (fadeHit) {
      if (track.frozen) {
        setClipToolError(frozenTrackMessage(track))
        return
      }
      props.beginTransaction()
      dragRef.current = {
        kind: fadeHit.edge === 'in' ? 'fade-in' : 'fade-out',
        trackId: track.id,
        startX: pos.x,
        startY: pos.y,
        clipId: fadeHit.clip.id,
        originalStart: fadeHit.clip.start_ticks,
        originalDuration: clipDuration(fadeHit.clip),
        originalFade: fadeHit.edge === 'in' ? (fadeHit.clip.fade_in_ticks || 0) : (fadeHit.clip.fade_out_ticks || 0),
      }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    const edgeHit = clipEdgeAt(track, pos.x)
    if (edgeHit) {
      props.onSelectClip?.(edgeHit.clip)
      if (track.frozen) {
        setClipToolError(frozenTrackMessage(track))
        return
      }
      props.beginTransaction()
      const dragGeometry = arrangementClipDragGeometry(edgeHit.clip)
      dragRef.current = {
        kind: edgeHit.edge === 'left' ? 'trim-left' : (event.shiftKey ? 'stretch-right' : 'trim-right'),
        trackId: track.id,
        startX: pos.x,
        startY: pos.y,
        clipId: edgeHit.clip.id,
        originalStart: edgeHit.clip.start_ticks,
        originalDuration: clipDuration(edgeHit.clip),
        originalOffset: edgeHit.clip.offset_ticks || 0,
        originalOutputOffset: dragGeometry.outputOffset,
        originalOutputGraphEndTicks: dragGeometry.outputGraphEndTicks,
        originalFadeIn: edgeHit.clip.fade_in_ticks || 0,
        originalFadeOut: edgeHit.clip.fade_out_ticks || 0,
      }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    const clip = clipAt(track, pos.x)
    const audioRowY = RULER_HEIGHT + props.project.tracks.findIndex(trackItem => trackItem.id === track.id) * ROW_HEIGHT
    if (clip && !event.ctrlKey && !event.metaKey && !event.shiftKey && pos.y <= audioRowY + CLIP_HEADER_BOTTOM && clipInSelectedRange(track.id, 'audio', clip.id, pos.x)) {
      if (!track.frozen) {
        beginRangeMove(track, pos, clip.id, 'audio')
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
    }
    if (clip && event.button === 0 && pos.y > audioRowY + CLIP_HEADER_BOTTOM) {
      const additive = event.ctrlKey || event.metaKey
      if (!additive) setSelectedClips([])
      setMarquee({ startX: pos.x, startY: pos.y, currentX: pos.x, currentY: pos.y, additive })
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    if (clip) {
      const additive = event.ctrlKey || event.metaKey
      if (additive) {
        setSelectedClips(current => selectionHas(track.id, clip.id)
          ? current.filter(item => !(item.trackId === track.id && item.clipId === clip.id))
          : [...current, { trackId: track.id, clipId: clip.id }])
        setRangeSelection(null)
        return
      }
      const nextSelection = selectionHas(track.id, clip.id) && selectedClips.length > 1
        ? selectedClips
        : [{ trackId: track.id, clipId: clip.id }]
      setSelectedClips(nextSelection)
      setRangeSelection(null)
      props.onSelectClip?.(clip)
      if (track.frozen) return
      const clipOriginals = clipSelectionItems(nextSelection).map(item => ({
        trackId: item.trackId,
        trackIndex: props.project.tracks.findIndex(trackItem => trackItem.id === item.trackId),
        clipId: item.clipId,
        startTicks: item.clip.start_ticks,
        durationTicks: clipDuration(item.clip),
      }))
      props.beginTransaction()
      const dragGeometry = arrangementClipDragGeometry(clip)
      dragRef.current = {
        kind: event.shiftKey && nextSelection.length === 1 ? 'slip' : 'clip',
        trackId: track.id,
        startX: pos.x,
        startY: pos.y,
        clipId: clip.id,
        originalStart: clip.start_ticks,
        originalDuration: clipDuration(clip),
        originalOffset: clip.offset_ticks || 0,
        originalOutputOffset: dragGeometry.outputOffset,
        originalOutputGraphEndTicks: dragGeometry.outputGraphEndTicks,
        clipOriginals,
        clipAssignments: Object.fromEntries(clipOriginals.map(item => [item.clipId, item.trackId])),
      }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    const group = noteGroupAt(track, pos.x)
    const vocalRowY = RULER_HEIGHT + props.project.tracks.findIndex(trackItem => trackItem.id === track.id) * ROW_HEIGHT
    const ticksAtPointer = tickForX(pos.x)
    const selectedVocalTrackIds = rangeSelection && ticksAtPointer >= rangeSelection.startTicks && ticksAtPointer < rangeSelection.endTicks
      ? draggableVocalRangeIds(rangeSelection)
      : []
    const selectionTouchesThisVocalTrack = Boolean(rangeSelection && ticksAtPointer >= rangeSelection.startTicks && ticksAtPointer < rangeSelection.endTicks && scoreExportTrackIds(rangeSelection).includes(track.id))
    if (group && !track.frozen && selectionTouchesThisVocalTrack && pos.y <= vocalRowY + CLIP_HEADER_BOTTOM) {
      if (selectedVocalTrackIds.includes(track.id) && beginVocalRangeMove(track, pos)) {
        canvasRef.current?.setPointerCapture(event.pointerId)
        return
      }
    }
    if (group) {
      if (track.frozen) return
      props.beginTransaction()
      const noteOriginals: Record<string, number> = {}
      for (const note of track.notes) if (group.noteIds.includes(note.id)) noteOriginals[note.id] = note.start_ticks
      dragRef.current = { kind: 'notes', trackId: track.id, startX: pos.x, startY: pos.y, originalStart: group.start, noteOriginals }
      canvasRef.current?.setPointerCapture(event.pointerId)
      return
    }
    const additive = event.ctrlKey || event.metaKey
    if (!additive) setSelectedClips([])
    setMarquee({ startX: pos.x, startY: pos.y, currentX: pos.x, currentY: pos.y, additive })
    canvasRef.current?.setPointerCapture(event.pointerId)
    startEdgeScrollLoopRef.current()
  }

  function onPointerMove(event: React.PointerEvent) {
    edgePointerRef.current = { clientX: event.clientX, clientY: event.clientY, ctrlKey: Boolean(event.ctrlKey), metaKey: Boolean(event.metaKey), shiftKey: Boolean(event.shiftKey), altKey: Boolean(event.altKey) }
    if (dragRef.current || loopDragRef.current || repaintDragRef.current || marqueeRef.current) {
      startEdgeScrollLoopRef.current()
    }
    const pos = pointer(event)
    const loopDrag = loopDragRef.current
    if (loopDrag) {
      if (Math.abs(pos.x - loopDrag.startX) > 4) loopDrag.moved = true
      if (!loopDrag.moved) return
      const snap = snapMusicalTicks
      const minimum = Math.max(1, snapGrid)
      if (loopDrag.mode === 'create') {
        const currentTicks = snap(tickForX(pos.x))
        const anchorTicks = snap(loopDrag.anchorTicks)
        const start = Math.min(anchorTicks, currentTicks)
        const end = Math.max(anchorTicks, currentTicks)
        if (end - start >= minimum) props.onLoopRange({ start, end })
      } else if (loopDrag.originalStart !== undefined && loopDrag.originalEnd !== undefined) {
        if (loopDrag.mode === 'move') {
          const delta = snapMusicalDelta(((pos.x - loopDrag.startX) / pxPerBeat) * ppq)
          const span = loopDrag.originalEnd - loopDrag.originalStart
          const start = Math.max(0, loopDrag.originalStart + delta)
          props.onLoopRange({ start, end: start + span })
        } else {
          const currentTicks = snap(tickForX(pos.x))
          if (loopDrag.mode === 'resize-start') {
            const start = Math.max(0, Math.min(loopDrag.originalEnd - minimum, currentTicks))
            props.onLoopRange({ start, end: loopDrag.originalEnd })
          } else {
            const end = Math.max(loopDrag.originalStart + minimum, currentTicks)
            props.onLoopRange({ start: loopDrag.originalStart, end })
          }
        }
      }
      return
    }
    if (marquee) {
      setMarquee(current => current ? { ...current, currentX: pos.x, currentY: pos.y } : current)
      return
    }
    const repaintDrag = repaintDragRef.current
    if (repaintDrag) {
      repaintDrag.currentTicks = tickForX(pos.x)
      const startTicks = Math.min(repaintDrag.anchorTicks, repaintDrag.currentTicks)
      const endTicks = Math.max(repaintDrag.anchorTicks, repaintDrag.currentTicks)
      props.onRepaintRange({
        start: ticksToSeconds(props.project, startTicks),
        end: ticksToSeconds(props.project, endTicks),
      })
      return
    }
    const drag = dragRef.current
    if (!drag) {
      const inStickyRuler = pos.y >= arrangementScrollTop && pos.y < arrangementScrollTop + RULER_HEIGHT
      const hoverTrack = inStickyRuler ? null : trackAt(pos.y)
      const edge = hoverTrack && pos.x >= LABEL_WIDTH ? clipEdgeAt(hoverTrack, pos.x) : null
      const hoverClip = hoverTrack && pos.x >= LABEL_WIDTH ? clipAt(hoverTrack, pos.x) : null
      const midiEdge = (hoverTrack?.type === 'midi' || hoverTrack?.type === 'ai_instrument') && pos.x >= LABEL_WIDTH ? midiClipRightEdgeAt(hoverTrack, pos.x) : null
      const midiHover = (hoverTrack?.type === 'midi' || hoverTrack?.type === 'ai_instrument') && pos.x >= LABEL_WIDTH ? midiClipAt(hoverTrack, pos.x) : null
      const vocalHover = hoverTrack?.type === 'vocal' && pos.x >= LABEL_WIDTH ? vocalClipAt(hoverTrack, pos.x) : null
      const vocalEdgeHover = hoverTrack?.type === 'vocal' && pos.x >= LABEL_WIDTH ? vocalClipEdgeAt(hoverTrack, pos.x) : null
      let cursor = (edge || midiEdge || vocalEdgeHover) ? 'ew-resize' : 'default'
      if (!edge && !midiEdge && !vocalEdgeHover && (hoverClip || midiHover || vocalHover) && hoverTrack) {
        const hoverRowY = RULER_HEIGHT + props.project.tracks.findIndex(trackItem => trackItem.id === hoverTrack.id) * ROW_HEIGHT
        cursor = pos.y <= hoverRowY + CLIP_HEADER_BOTTOM ? 'grab' : 'crosshair'
      }
      if (!edge && !midiEdge && hoverTrack?.type === 'vocal' && rangeSelection) {
        const hoverRowY = RULER_HEIGHT + props.project.tracks.findIndex(trackItem => trackItem.id === hoverTrack.id) * ROW_HEIGHT
        const hoverTicks = tickForX(pos.x)
        if (draggableVocalRangeIds(rangeSelection).includes(hoverTrack.id) && hoverTicks >= rangeSelection.startTicks && hoverTicks < rangeSelection.endTicks && pos.y <= hoverRowY + CLIP_HEADER_BOTTOM) cursor = 'grab'
      }
      if (!edge && pos.y >= arrangementScrollTop && pos.y < arrangementScrollTop + RULER_HEIGHT && props.loopRange) {
        const sx = xForTick(props.loopRange.start)
        const ex = xForTick(props.loopRange.end)
        if (Math.abs(pos.x - sx) <= 7 || Math.abs(pos.x - ex) <= 7) cursor = 'ew-resize'
        else if (pos.x > sx && pos.x < ex) cursor = 'grab'
      }
      if (canvasRef.current) canvasRef.current.style.cursor = cursor
      return
    }
    const rawDeltaTicks = ((pos.x - drag.startX) / pxPerBeat) * ppq
    const objectSnapDrag = drag.kind === 'clip' || drag.kind === 'midi-clip' || drag.kind === 'vocal-clip'
    const deltaTicks = objectSnapDrag
      ? arrangementDragSnapDelta(drag, rawDeltaTicks, Boolean(event.ctrlKey || event.metaKey))
      : snapMusicalDelta(rawDeltaTicks)
    if (!objectSnapDrag) setSnapGuideTicks(null)
    if (drag.kind === 'vocal-range-move') {
      const floorStart = Math.min(...[...(drag.vocalTrackIds || []), ...(drag.mediaTrackIds || [])].map(trackId => {
        const track = props.project.tracks.find(item => item.id === trackId)
        if (!track) return drag.rangeStartTicks || 0
        return track.type === 'vocal'
          ? vocalRangeMoveFloor(track, drag.rangeStartTicks || 0, drag.rangeEndTicks || 0)
          : clipRangeMoveFloor(track, drag.rangeStartTicks || 0, drag.rangeEndTicks || 0)
      }))
      if (!Number.isFinite(floorStart)) return
      const allowedDelta = Math.max(deltaTicks, -floorStart)
      const rawTrackDelta = (pos.y - drag.startY) / ROW_HEIGHT
      const requestedTrackDelta = rawTrackDelta >= 0 ? Math.floor(rawTrackDelta + 0.5) : Math.ceil(rawTrackDelta - 0.5)
      const vocalOnly = !(drag.mediaTrackIds || []).length
      const vertical = vocalOnly
        ? verticalVocalRangeTargets(drag.vocalTrackIds || [], requestedTrackDelta)
        : verticalArrangementRangeTargets(drag.mediaTrackIds || [], drag.vocalTrackIds || [], drag.rangeItems || [], requestedTrackDelta)
      const previewTrackIds = orderedRangeTrackIds(vertical.targetIds)
      if (drag.rangeDeltaTicks !== allowedDelta || drag.rangeTrackDelta !== vertical.trackDelta) {
        drag.rangeDeltaTicks = allowedDelta
        drag.rangeTrackDelta = vertical.trackDelta
        setVocalRangeDragPreview({ startTicks: drag.rangeStartTicks || 0, endTicks: drag.rangeEndTicks || 0, deltaTicks: allowedDelta, trackIds: previewTrackIds })
      }
      return
    }
    if (drag.kind === 'range-move' && deltaTicks === 0 && !drag.rangeSplitDone) return
    props.updateProject(project => {
      if (drag.kind === 'range-move') {
        const hasMovableRangeTrack = (drag.rangeItems || []).some(item => {
          const rangeTrack = project.tracks.find(trackItem => trackItem.id === item.trackId)
          return Boolean(rangeTrack && !rangeTrack.frozen)
        })
        if (!drag.rangeSplitDone && !hasMovableRangeTrack) return
        if (!drag.rangeSplitDone) {
          const movedPieces: { trackId: string; kind: 'audio' | 'midi'; clipId: string; originalStart: number }[] = []
          for (const item of drag.rangeItems || []) {
            const rangeTrack = project.tracks.find(trackItem => trackItem.id === item.trackId)
            if (!rangeTrack || rangeTrack.frozen) continue
            if (item.kind === 'audio') {
              const clipIndex = rangeTrack.clips.findIndex(clipItem => clipItem.id === item.clipId)
              const source = clipIndex >= 0 ? rangeTrack.clips[clipIndex] : undefined
              if (!source) continue
              const overlapStart = Math.max(source.start_ticks, drag.rangeStartTicks || 0)
              const overlapEnd = Math.min(source.start_ticks + clipDuration(source), drag.rangeEndTicks || 0)
              if (overlapEnd <= overlapStart) continue
              const pieces = splitAudioClipRangeLocal(source, drag.rangeStartTicks || 0, drag.rangeEndTicks || 0)
              const selectedPiece = pieces.find(piece => piece.start_ticks === overlapStart && clipDuration(piece) === overlapEnd - overlapStart)
              if (!selectedPiece) continue
              rangeTrack.clips.splice(clipIndex, 1, ...pieces)
              rangeTrack.clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
              movedPieces.push({ trackId: rangeTrack.id, kind: 'audio', clipId: selectedPiece.id, originalStart: overlapStart })
            } else {
              const clips = rangeTrack.midi_clips || []
              const clipIndex = clips.findIndex(clipItem => clipItem.id === item.clipId)
              const source = clipIndex >= 0 ? clips[clipIndex] : undefined
              if (!source) continue
              const overlapStart = Math.max(source.start_ticks, drag.rangeStartTicks || 0)
              const overlapEnd = Math.min(source.start_ticks + source.duration_ticks, drag.rangeEndTicks || 0)
              if (overlapEnd <= overlapStart) continue
              const pieces = splitMidiClipRangeLocal(source, drag.rangeStartTicks || 0, drag.rangeEndTicks || 0)
              const selectedPiece = pieces.find(piece => piece.start_ticks === overlapStart && piece.duration_ticks === overlapEnd - overlapStart)
              if (!selectedPiece) continue
              clips.splice(clipIndex, 1, ...pieces)
              rangeTrack.midi_clips = clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
              movedPieces.push({ trackId: rangeTrack.id, kind: 'midi', clipId: selectedPiece.id, originalStart: overlapStart })
            }
          }
          drag.rangePieces = movedPieces
          drag.rangeSplitDone = true
        }
        const pieces = drag.rangePieces || []
        if (!pieces.length) return
        const minStart = Math.min(...pieces.map(item => item.originalStart))
        const allowedDelta = Math.max(deltaTicks, -minStart)
        drag.rangeDeltaTicks = allowedDelta
        for (const piece of pieces) {
          const rangeTrack = project.tracks.find(trackItem => trackItem.id === piece.trackId)
          if (!rangeTrack || rangeTrack.frozen) continue
          if (piece.kind === 'audio') {
            const clip = rangeTrack.clips.find(item => item.id === piece.clipId)
            if (clip) clip.start_ticks = Math.max(0, piece.originalStart + allowedDelta)
            rangeTrack.clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
          } else {
            const clip = (rangeTrack.midi_clips || []).find(item => item.id === piece.clipId)
            if (clip) clip.start_ticks = Math.max(0, piece.originalStart + allowedDelta)
            rangeTrack.midi_clips?.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
          }
        }
        return
      }
      if (drag.kind === 'clip' && drag.clipOriginals?.length) {
        const minStart = Math.min(...drag.clipOriginals.map(item => item.startTicks))
        const allowedDelta = Math.max(deltaTicks, -minStart)
        const rawTrackDelta = (pos.y - drag.startY) / ROW_HEIGHT
        const requestedTrackDelta = rawTrackDelta >= 0 ? Math.floor(rawTrackDelta + 0.5) : Math.ceil(rawTrackDelta - 0.5)
        const laneIndexes = project.tracks
          .map((trackItem, index) => ({ trackItem, index }))
          .filter(item => !item.trackItem.frozen && (item.trackItem.type === 'audio' || item.trackItem.type === 'accompaniment'))
          .map(item => item.index)
        const lanePositions = drag.clipOriginals.map(item => laneIndexes.indexOf(item.trackIndex))
        const movablePositions = lanePositions.filter(position => position >= 0)
        const minLanePosition = movablePositions.length ? Math.min(...movablePositions) : 0
        const maxLanePosition = movablePositions.length ? Math.max(...movablePositions) : 0
        const trackDelta = movablePositions.length
          ? Math.max(-minLanePosition, Math.min(laneIndexes.length - 1 - maxLanePosition, requestedTrackDelta))
          : 0
        for (const original of drag.clipOriginals) {
          const currentTrackId = drag.clipAssignments?.[original.clipId] || original.trackId
          const sourceTrack = project.tracks.find(item => item.id === currentTrackId)
          const clipIndex = sourceTrack?.clips.findIndex(item => item.id === original.clipId) ?? -1
          if (!sourceTrack || sourceTrack.frozen || clipIndex < 0) continue
          const originalLanePosition = laneIndexes.indexOf(original.trackIndex)
          const targetTrack = originalLanePosition >= 0
            ? project.tracks[laneIndexes[originalLanePosition + trackDelta]]
            : sourceTrack
          if (!targetTrack || targetTrack.frozen) continue
          const [clip] = sourceTrack.clips.splice(clipIndex, 1)
          clip.start_ticks = original.startTicks + allowedDelta
          targetTrack.clips.push(clip)
          targetTrack.clips.sort((a, b) => a.start_ticks - b.start_ticks)
          if (drag.clipAssignments) drag.clipAssignments[clip.id] = targetTrack.id
        }
        return
      }
      if (drag.kind === 'vocal-resize-left' || drag.kind === 'vocal-resize-right') {
        const resizeTrack = project.tracks.find(item => item.id === drag.trackId)
        const clip = (resizeTrack?.vocal_clips || []).find(item => item.id === drag.clipId)
        if (!resizeTrack || resizeTrack.frozen || !clip) return
        const snap = Math.max(1, snapGrid)
        if (drag.kind === 'vocal-resize-left') {
          const end = drag.originalStart + drag.originalDuration
          const start = Math.max(0, Math.min(end - snap, drag.originalStart + deltaTicks))
          clip.start_ticks = start
          clip.duration_ticks = end - start
        } else {
          clip.duration_ticks = Math.max(snap, drag.originalDuration + deltaTicks)
        }
        return
      }
      if (drag.kind === 'vocal-clip') {
        let sourceTrack = project.tracks.find(item => item.id === (drag.clipAssignments?.[drag.clipId || ''] || drag.trackId))
        let clip = (sourceTrack?.vocal_clips || []).find(item => item.id === drag.clipId)
        if (!clip) {
          for (const candidate of project.tracks) {
            const found = (candidate.vocal_clips || []).find(item => item.id === drag.clipId)
            if (found) {
              sourceTrack = candidate
              clip = found
              break
            }
          }
        }
        if (!sourceTrack || sourceTrack.frozen || !clip) return
        const memberIds = new Set(Object.keys(drag.noteOriginals || {}))
        const breathIds = new Set(Object.keys(drag.breathOriginals || {}))
        const memberNotes = sourceTrack.notes.filter(note => memberIds.has(note.id))
        const allowedDelta = Math.max(deltaTicks, -drag.originalStart)
        const originalTrackIndex = project.tracks.findIndex(item => item.id === drag.trackId)
        const vocalLaneIndexes = project.tracks
          .map((trackItem, index) => ({ trackItem, index }))
          .filter(item => !item.trackItem.frozen && item.trackItem.type === 'vocal')
          .map(item => item.index)
        const originalLanePosition = vocalLaneIndexes.indexOf(originalTrackIndex)
        const rawTrackDelta = (pos.y - drag.startY) / ROW_HEIGHT
        const requestedTrackDelta = rawTrackDelta >= 0 ? Math.floor(rawTrackDelta + 0.5) : Math.ceil(rawTrackDelta - 0.5)
        const targetLanePosition = originalLanePosition >= 0 && vocalLaneIndexes.length
          ? Math.max(0, Math.min(vocalLaneIndexes.length - 1, originalLanePosition + requestedTrackDelta))
          : vocalLaneIndexes.indexOf(project.tracks.indexOf(sourceTrack))
        const requestedTarget = targetLanePosition >= 0 ? project.tracks[vocalLaneIndexes[targetLanePosition]] : sourceTrack
        const candidates = [requestedTarget, sourceTrack].filter((item, index, items): item is Track => Boolean(item) && !item.frozen && items.indexOf(item) === index)
        const destination = candidates.find(candidate => vocalClipMoveValid(candidate, memberNotes, allowedDelta, memberIds, drag.noteOriginals || {}, drag.clipId, Math.max(0, drag.originalStart + allowedDelta), drag.originalDuration || clip.duration_ticks))
        if (!destination) return
        if (destination.id !== sourceTrack.id) {
          const clipIndex = (sourceTrack.vocal_clips || []).findIndex(item => item.id === clip.id)
          if (clipIndex < 0) return
          sourceTrack.vocal_clips.splice(clipIndex, 1)
          const movingNotes = sourceTrack.notes.filter(note => memberIds.has(note.id))
          sourceTrack.notes = sourceTrack.notes.filter(note => !memberIds.has(note.id))
          destination.vocal_clips = [...(destination.vocal_clips || []), clip]
          destination.notes.push(...movingNotes)
          if (breathIds.size) {
            const movingBreaths = (sourceTrack.breaths || []).filter(breath => breathIds.has(breath.id))
            sourceTrack.breaths = (sourceTrack.breaths || []).filter(breath => !breathIds.has(breath.id))
            destination.breaths = [...(destination.breaths || []), ...movingBreaths]
          }
          if (drag.clipAssignments) drag.clipAssignments[clip.id] = destination.id
        }
        clip.start_ticks = Math.max(0, drag.originalStart + allowedDelta)
        for (const lane of ['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender']) {
          const originals = drag.automationOriginals?.[lane]
          if (originals && clip.automation) {
            ;(clip.automation as any)[lane] = originals
              .map(point => ({ ...point, ticks: Math.max(0, point.ticks + allowedDelta) }))
              .sort((a, b) => a.ticks - b.ticks)
          }
        }
        for (const note of destination.notes) {
          if (memberIds.has(note.id)) note.start_ticks = Math.max(0, (drag.noteOriginals?.[note.id] ?? note.start_ticks) + allowedDelta)
        }
        for (const breath of destination.breaths || []) {
          if (breathIds.has(breath.id)) breath.start_ticks = Math.max(0, (drag.breathOriginals?.[breath.id] ?? breath.start_ticks) + allowedDelta)
        }
        destination.vocal_clips = [...(destination.vocal_clips || [])].sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        destination.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        destination.breaths = [...(destination.breaths || [])].sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        sourceTrack.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        sourceTrack.breaths = [...(sourceTrack.breaths || [])].sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        return
      }
      const track = project.tracks.find(t => t.id === drag.trackId)
      if (!track || track.frozen) return
      if (drag.kind === 'midi-clip' || drag.kind === 'midi-resize' || drag.kind === 'midi-fade-in' || drag.kind === 'midi-fade-out') {
        const currentTrackId = drag.clipId ? (drag.clipAssignments?.[drag.clipId] || drag.trackId) : drag.trackId
        const sourceTrack = project.tracks.find(item => item.id === currentTrackId)
        const clip = (sourceTrack?.midi_clips || []).find(item => item.id === drag.clipId)
        if (!sourceTrack || sourceTrack.frozen || !clip || drag.originalDuration === undefined) return
        if (drag.kind === 'midi-clip') {
          clip.start_ticks = Math.max(0, drag.originalStart + deltaTicks)
          const originalTrackIndex = project.tracks.findIndex(item => item.id === drag.trackId)
          const laneIndexes = project.tracks
            .map((trackItem, index) => ({ trackItem, index }))
            .filter(item => !item.trackItem.frozen && (item.trackItem.type === 'midi' || item.trackItem.type === 'ai_instrument'))
            .map(item => item.index)
          const originalLanePosition = laneIndexes.indexOf(originalTrackIndex)
          const rawTrackDelta = (pos.y - drag.startY) / ROW_HEIGHT
          const requestedTrackDelta = rawTrackDelta >= 0 ? Math.floor(rawTrackDelta + 0.5) : Math.ceil(rawTrackDelta - 0.5)
          if (originalLanePosition >= 0 && laneIndexes.length) {
            const targetLanePosition = Math.max(0, Math.min(laneIndexes.length - 1, originalLanePosition + requestedTrackDelta))
            const targetTrack = project.tracks[laneIndexes[targetLanePosition]]
            if (targetTrack && !targetTrack.frozen && targetTrack.id !== sourceTrack.id) {
              const clipIndex = sourceTrack.midi_clips.findIndex(item => item.id === clip.id)
              if (clipIndex >= 0) {
                sourceTrack.midi_clips.splice(clipIndex, 1)
                targetTrack.midi_clips ||= []
                targetTrack.midi_clips.push(clip)
                if (drag.clipAssignments) drag.clipAssignments[clip.id] = targetTrack.id
                targetTrack.midi_clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
              }
            }
          }
          sourceTrack.midi_clips?.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        } else if (drag.kind === 'midi-resize') {
          clip.duration_ticks = Math.max(snapGrid, drag.originalDuration + deltaTicks)
          clampClipFades(clip)
          sourceTrack.midi_clips?.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        } else {
          if (drag.originalFade === undefined) return
          const maxFade = Math.max(0, Math.floor(drag.originalDuration / 2))
          const signedDelta = drag.kind === 'midi-fade-in' ? deltaTicks : -deltaTicks
          const fade = Math.max(0, Math.min(maxFade, drag.originalFade + signedDelta))
          if (drag.kind === 'midi-fade-in') clip.fade_in_ticks = Math.min(fade, Math.max(0, clip.duration_ticks - (clip.fade_out_ticks || 0)))
          else clip.fade_out_ticks = Math.min(fade, Math.max(0, clip.duration_ticks - (clip.fade_in_ticks || 0)))
          if (drag.pairedClipId && drag.pairedOriginalFade !== undefined) {
            const paired = (sourceTrack.midi_clips || []).find(item => item.id === drag.pairedClipId)
            if (paired) {
              const pairedMax = Math.max(0, Math.floor(paired.duration_ticks / 2))
              // Explicit bounded interpretation for coincident overlap handles: one drag
              // edits the complementary pair together instead of making the lower clip unreachable.
              paired.fade_out_ticks = Math.max(0, Math.min(pairedMax, Math.max(0, paired.duration_ticks - (paired.fade_in_ticks || 0)), drag.pairedOriginalFade - deltaTicks))
            }
          }
        }
        return
      }
      if (drag.kind === 'clip') {
        const clip = track.clips.find(item => item.id === drag.clipId)
        if (clip) clip.start_ticks = Math.max(0, drag.originalStart + deltaTicks)
      } else if (drag.kind === 'fade-in' || drag.kind === 'fade-out') {
        const clip = track.clips.find(item => item.id === drag.clipId)
        if (!clip || drag.originalDuration === undefined || drag.originalFade === undefined) return
        const maxFade = Math.max(0, Math.floor(drag.originalDuration / 2))
        const signedDelta = drag.kind === 'fade-in' ? deltaTicks : -deltaTicks
        const fade = Math.max(0, Math.min(maxFade, drag.originalFade + signedDelta))
        const dur = Math.max(0, clip.duration_ticks ?? drag.originalDuration)
        if (drag.kind === 'fade-in') clip.fade_in_ticks = Math.min(fade, Math.max(0, dur - (clip.fade_out_ticks || 0)))
        else clip.fade_out_ticks = Math.min(fade, Math.max(0, dur - (clip.fade_in_ticks || 0)))
      } else if (drag.kind === 'slip') {
        const clip = track.clips.find(item => item.id === drag.clipId)
        if (!clip || drag.originalDuration === undefined || drag.originalOffset === undefined) return
        const waveform = waveforms[clip.path]
        const outputOffset = drag.originalOutputOffset ?? drag.originalOffset
        const sourceEndTicks = drag.originalOutputGraphEndTicks ?? (waveform ? Math.round(secondsToTicksFrom(props.project, drag.originalStart - outputOffset, waveform.durationSeconds)) : Infinity)
        const maxOffset = Math.max(0, sourceEndTicks - drag.originalDuration)
        const nextOutputOffset = Math.max(0, Math.min(maxOffset, outputOffset + deltaTicks))
        const unwarpedBaseOffset = clipUsesUnwarpedWarpSource(clip) ? (((clip.warp_source as { offset_ticks?: number }).offset_ticks as number | undefined) || 0) : 0
        clip.offset_ticks = unwarpedBaseOffset + nextOutputOffset
      } else if (drag.kind === 'trim-left' || drag.kind === 'trim-right' || drag.kind === 'stretch-right') {
        const clip = track.clips.find(item => item.id === drag.clipId)
        if (!clip || drag.originalDuration === undefined || drag.originalOffset === undefined) return
        const minimum = snapGrid
        if (drag.kind === 'trim-left') {
          const outputOffset = drag.originalOutputOffset ?? drag.originalOffset
          const maxDelta = drag.originalDuration - minimum
          const minDelta = -Math.min(drag.originalStart, outputOffset)
          const appliedDelta = Math.max(minDelta, Math.min(maxDelta, deltaTicks))
          const unwarpedBaseOffset = clipUsesUnwarpedWarpSource(clip) ? (((clip.warp_source as { offset_ticks?: number }).offset_ticks as number | undefined) || 0) : 0
          clip.start_ticks = drag.originalStart + appliedDelta
          clip.offset_ticks = Math.max(unwarpedBaseOffset, drag.originalOffset + appliedDelta)
          clip.duration_ticks = drag.originalDuration - appliedDelta
          clampClipFades(clip)
        } else if (drag.kind === 'stretch-right') {
          const minDuration = Math.max(minimum, Math.ceil(drag.originalDuration / 2))
          const maxDuration = Math.max(minDuration, drag.originalDuration * 2)
          clip.duration_ticks = Math.max(minDuration, Math.min(maxDuration, drag.originalDuration + deltaTicks))
          clampClipFades(clip)
        } else {
          const waveform = waveforms[clip.path]
          const outputOffset = drag.originalOutputOffset ?? drag.originalOffset
          const sourceEndTicks = drag.originalOutputGraphEndTicks ?? (waveform ? Math.round(secondsToTicksFrom(props.project, drag.originalStart - outputOffset, waveform.durationSeconds)) : Infinity)
          const maxDuration = Math.max(minimum, sourceEndTicks - outputOffset)
          clip.duration_ticks = Math.max(minimum, Math.min(maxDuration, drag.originalDuration + deltaTicks))
          clampClipFades(clip)
        }
      } else if (drag.noteOriginals) {
        const minStart = Math.min(...Object.values(drag.noteOriginals))
        const allowedDelta = Math.max(deltaTicks, -minStart)
        for (const note of track.notes) {
          const original = drag.noteOriginals[note.id]
          if (original !== undefined) note.start_ticks = original + allowedDelta
        }
        track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
      }
    }, true, drag.kind === 'range-move' || drag.kind === 'stretch-right' || drag.kind === 'vocal-resize-left' || drag.kind === 'vocal-resize-right')
  }

  arrangementDragUpdateRef.current = (clientX, clientY, ctrlKey, metaKey, shiftKey, altKey) => {
    if (shiftKey || altKey) {
      onPointerMove({ clientX, clientY, ctrlKey: Boolean(ctrlKey), metaKey: Boolean(metaKey), shiftKey: Boolean(shiftKey), altKey: Boolean(altKey) } as React.PointerEvent)
    } else {
      onPointerMove({ clientX, clientY, ctrlKey: Boolean(ctrlKey), metaKey: Boolean(metaKey) } as React.PointerEvent)
    }
  }

  function releasePointerCaptureSafe(pointerId: number) {
    try {
      if (canvasRef.current?.hasPointerCapture?.(pointerId)) {
        canvasRef.current.releasePointerCapture(pointerId)
      }
    } catch {
      // Ignore already-released or uncaptured pointers.
    }
  }

  function onPointerUp(event: React.PointerEvent) {
    if (event.button !== 0) {
      if (!loopDragRef.current && !marquee && !repaintDragRef.current && !dragRef.current && event.buttons === 0) {
        releasePointerCaptureSafe(event.pointerId)
      }
      return
    }
    setSnapGuideTicks(null)
    edgePointerRef.current = null
    const pos = pointer(event)
    const loopDrag = loopDragRef.current
    if (loopDrag) {
      if (!loopDrag.moved) {
        if (loopDrag.mode === 'create') props.onSeek(loopDrag.anchorTicks)
        else props.onLoopToggle?.()
      }
      loopDragRef.current = null
      releasePointerCaptureSafe(event.pointerId)
      return
    }
    if (marquee) {
      const x1 = Math.min(marquee.startX, marquee.currentX)
      const x2 = Math.max(marquee.startX, marquee.currentX)
      const y1 = Math.min(marquee.startY, marquee.currentY)
      const y2 = Math.max(marquee.startY, marquee.currentY)
      if (x2 - x1 > 4) {
        const hits: { trackId: string; clipId: string }[] = []
        const rangeItems: RangeClipItem[] = []
        const scoreTrackIds = new Set<string>()
        const startTicks = Math.max(0, snapMusicalTicks(tickForX(x1)))
        const endTicks = Math.max(0, snapMusicalTicks(tickForX(x2)))
        props.project.tracks.forEach((track, trackIndex) => {
          const rowTop = RULER_HEIGHT + trackIndex * ROW_HEIGHT + 6
          const rowBottom = rowTop + ROW_HEIGHT - 12
          if (rowBottom < y1 || rowTop > y2) return
          for (const clip of hitAudioClipList(track)) {
            const duration = clipDuration(clip)
            const clipStart = clip.start_ticks
            const clipEnd = clipStart + duration
            const clipX1 = xForTick(clipStart)
            const clipX2 = clipX1 + Math.max(14, (duration / ppq) * pxPerBeat)
            if (clipX2 >= x1 && clipX1 <= x2) hits.push({ trackId: track.id, clipId: clip.id })
            if (!track.frozen && clipEnd > startTicks && clipStart < endTicks) rangeItems.push({ trackId: track.id, clipId: clip.id, kind: 'audio' })
          }
          if (!track.frozen && !frozenSourceHidden(track)) {
            for (const clip of track.midi_clips || []) {
              const clipEnd = clip.start_ticks + clip.duration_ticks
              if (clipEnd > startTicks && clip.start_ticks < endTicks) {
                rangeItems.push({ trackId: track.id, clipId: clip.id, kind: 'midi' })
                scoreTrackIds.add(track.id)
              }
            }
            if (track.type === 'vocal' && vocalClipViews(track, ppq).some(group => group.end > startTicks && group.start < endTicks)) {
              scoreTrackIds.add(track.id)
            }
          }
        })
        setSelectedClips(current => marquee.additive ? Array.from(new Map([...current, ...hits].map(item => [`${item.trackId}:${item.clipId}`, item])).values()) : hits)
        if (endTicks > startTicks && (rangeItems.length || scoreTrackIds.size)) {
          const newScoreTrackIds = [...scoreTrackIds].sort()
          setRangeSelection(current => {
            if (!marquee.additive || !current || current.startTicks !== startTicks || current.endTicks !== endTicks) {
              return { startTicks, endTicks, items: rangeItems, scoreTrackIds: newScoreTrackIds }
            }
            const merged = Array.from(new Map([...current.items, ...rangeItems].map(item => [`${item.kind}:${item.trackId}:${item.clipId}`, item])).values())
            const mergedScoreTrackIds = [...new Set([...(current.scoreTrackIds || []), ...newScoreTrackIds])].sort()
            return { startTicks, endTicks, items: merged, scoreTrackIds: mergedScoreTrackIds }
          })
        } else setRangeSelection(null)
      } else if (!marquee.additive) setRangeSelection(null)
      setMarquee(null)
    }
    repaintDragRef.current = null
    if (dragRef.current) {
      const drag = dragRef.current
      if (drag.kind === 'vocal-resize-left' || drag.kind === 'vocal-resize-right') {
        const track = props.project.tracks.find(item => item.id === drag.trackId)
        const clip = track?.vocal_clips?.find(item => item.id === drag.clipId)
        const startTicks = clip?.start_ticks ?? drag.originalStart ?? 0
        const endTicks = startTicks + (clip?.duration_ticks ?? drag.originalDuration ?? 1)
        dragRef.current = null
        releasePointerCaptureSafe(event.pointerId)
        if (track?.frozen || (startTicks === drag.originalStart && endTicks === drag.originalStart + (drag.originalDuration || 0))) {
          props.endTransaction()
          return
        }
        props.updateProject(project => {
          const restoreTrack = project.tracks.find(item => item.id === drag.trackId)
          const restoreClip = restoreTrack?.vocal_clips?.find(item => item.id === drag.clipId)
          if (restoreClip) {
            restoreClip.start_ticks = drag.originalStart
            restoreClip.duration_ticks = drag.originalDuration || restoreClip.duration_ticks
          }
        }, true, true)
        props.endTransaction()
        const targetProjectId = props.project.id
        const epoch = projectEpochRef.current
        void (async () => {
          try {
            if (!(await flushBeforeServerOp())) return
            if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
            const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
            const undoTrack = undoBase.tracks.find(item => item.id === drag.trackId)
            const undoClip = undoTrack?.vocal_clips?.find(item => item.id === drag.clipId)
            if (undoClip) {
              undoClip.start_ticks = drag.originalStart
              undoClip.duration_ticks = drag.originalDuration || undoClip.duration_ticks
            }
            const response = await api.resizeVocalClip(targetProjectId, drag.trackId, drag.clipId!, startTicks, endTicks)
            if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
            if (response.project && response.project.id === undoBase.id) {
              props.onProjectAdopted?.(response.project, undoBase)
            }
          } catch (error) {
            if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
          }
        })()
        return
      }
      if (drag.kind === 'vocal-range-move') {
        dragRef.current = null
        setVocalRangeDragPreview(null)
        releasePointerCaptureSafe(event.pointerId)
        void finishVocalRangeMove(drag)
        return
      }
      if (drag.kind === 'range-move') {
        const delta = drag.rangeDeltaTicks || 0
        if (!drag.rangeSplitDone && drag.clipId && drag.rangeSourceKind) {
          selectWholeClipRange(drag.trackId, drag.rangeSourceKind, drag.clipId)
        }
        if (drag.rangeSplitDone && drag.rangePieces?.length) {
          const originalRangeStart = drag.rangeStartTicks || 0
          const originalRangeEnd = drag.rangeEndTicks || originalRangeStart
          const movedStart = Math.max(0, originalRangeStart + delta)
          setRangeSelection({
            startTicks: movedStart,
            endTicks: movedStart + (originalRangeEnd - originalRangeStart),
            items: drag.rangePieces.map(item => ({ trackId: item.trackId, kind: item.kind, clipId: item.clipId })),
          })
        }
        dragRef.current = null
        props.endTransaction()
        releasePointerCaptureSafe(event.pointerId)
        return
      }
      if (drag.kind === 'stretch-right' && drag.clipId && drag.originalDuration) {
        const track = props.project.tracks.find(item => item.id === drag.trackId)
        const clip = track?.clips.find(item => item.id === drag.clipId)
        const finalDuration = Math.max(1, clip?.duration_ticks || drag.originalDuration)
        const factor = drag.originalDuration / finalDuration
        props.updateProject(project => {
          const restoreTrack = project.tracks.find(item => item.id === drag.trackId)
          const restoreClip = restoreTrack?.clips.find(item => item.id === drag.clipId)
          if (restoreClip) {
            restoreClip.duration_ticks = drag.originalDuration!
            if (drag.originalFadeIn !== undefined) restoreClip.fade_in_ticks = drag.originalFadeIn
            if (drag.originalFadeOut !== undefined) restoreClip.fade_out_ticks = drag.originalFadeOut
          }
        }, true, true)
        dragRef.current = null
        props.endTransaction()
        if (Math.abs(factor - 1) > 0.000001) {
          void processClip({ trackId: drag.trackId, clipId: drag.clipId }, 'time_stretch', { tempoFactor: factor })
        }
        releasePointerCaptureSafe(event.pointerId)
        return
      }
      const clickDistance = Math.hypot(pos.x - drag.startX, pos.y - drag.startY)
      if ((drag.kind === 'clip' || drag.kind === 'midi-clip') && clickDistance <= 3 && drag.clipId && (!drag.clipOriginals || drag.clipOriginals.length <= 1)) {
        selectWholeClipRange(drag.trackId, drag.kind === 'clip' ? 'audio' : 'midi', drag.clipId)
      }
      const assignments = drag.clipAssignments
      if (assignments) {
        setSelectedClips(current => current.map(item => assignments[item.clipId] ? { trackId: assignments[item.clipId], clipId: item.clipId } : item))
        if (drag.kind === 'midi-clip' && drag.clipId && assignments[drag.clipId]) {
          const finalTrackId = assignments[drag.clipId]
          const finalClipId = drag.clipId
          if (drag.originalMidiSourceType === 'ai_instrument') {
            props.updateProject(project => {
              const finalTrack = project.tracks.find(item => item.id === finalTrackId)
              if (!finalTrack || finalTrack.frozen || finalTrack.type !== 'midi') return
              const movedClip = (finalTrack.midi_clips || []).find(item => item.id === finalClipId)
              if (!movedClip) return
              // Moving an AI-instrument MIDI clip onto a General MIDI track converts its
              // articulation/expression subset on commit rather than destructively mid-drag.
              movedClip.notes.forEach(note => { note.articulation = 'smart' })
              if (movedClip.controller_curves) {
                delete movedClip.controller_curves.vibrato
                delete movedClip.controller_curves.brightness
                delete movedClip.controller_curves.volume
                delete movedClip.controller_curves.attack
              }
            }, true)
          }
          selectMidiClipExclusive(finalTrackId, finalClipId)
        }
        if (drag.kind === 'vocal-clip' && drag.clipId && assignments[drag.clipId]) {
          selectVocalClipExclusive(assignments[drag.clipId], drag.clipId)
        }
      }
      dragRef.current = null
      props.endTransaction()
    }
    releasePointerCaptureSafe(event.pointerId)
  }

  function cancelActiveCanvasDrag() {
    setSnapGuideTicks(null)
    edgePointerRef.current = null
    loopDragRef.current = null
    setMarquee(null)
    repaintDragRef.current = null
    setVocalRangeDragPreview(null)
    if (dragRef.current) {
      const drag = dragRef.current
      dragRef.current = null
      if (props.cancelTransaction) {
        if (drag.kind !== 'vocal-range-move') props.cancelTransaction()
      } else {
        if ((drag.kind === 'vocal-resize-left' || drag.kind === 'vocal-resize-right') && drag.clipId) {
          props.updateProject(project => {
            const restoreTrack = project.tracks.find(item => item.id === drag.trackId)
            const restoreClip = restoreTrack?.vocal_clips?.find(item => item.id === drag.clipId)
            if (restoreClip) {
              restoreClip.start_ticks = drag.originalStart
              restoreClip.duration_ticks = drag.originalDuration || restoreClip.duration_ticks
            }
          }, true, true)
        } else if (drag.kind === 'stretch-right' && drag.clipId && drag.originalDuration) {
          props.updateProject(project => {
            const restoreTrack = project.tracks.find(item => item.id === drag.trackId)
            const restoreClip = restoreTrack?.clips.find(item => item.id === drag.clipId)
            if (restoreClip) {
              restoreClip.duration_ticks = drag.originalDuration!
              if (drag.originalFadeIn !== undefined) restoreClip.fade_in_ticks = drag.originalFadeIn
              if (drag.originalFadeOut !== undefined) restoreClip.fade_out_ticks = drag.originalFadeOut
            }
          }, true, true)
        }
        if (drag.kind !== 'vocal-range-move') props.endTransaction()
      }
    }
  }

  const cancelActiveCanvasDragRef = useRef(cancelActiveCanvasDrag)
  cancelActiveCanvasDragRef.current = cancelActiveCanvasDrag
  useEffect(() => {
    const onBlur = () => {
      if (dragRef.current || loopDragRef.current || repaintDragRef.current || marqueeRef.current) {
        cancelActiveCanvasDragRef.current()
      }
    }
    window.addEventListener('blur', onBlur)
    return () => window.removeEventListener('blur', onBlur)
  }, [])

  function onPointerCancel(event: React.PointerEvent) {
    cancelActiveCanvasDrag()
    releasePointerCaptureSafe(event.pointerId)
  }


  function cloneMidiClip(clip: MidiClip): MidiClip {
    return JSON.parse(JSON.stringify(clip))
  }

  function freshMidiClip(clip: MidiClip, startTicks: number): MidiClip {
    return {
      ...cloneMidiClip(clip),
      id: `midiclip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
      start_ticks: Math.max(0, Math.round(startTicks)),
      notes: (clip.notes || []).map(note => ({ ...note, id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}` })),
    }
  }

  function midiMenuClip(menuItem: { trackId: string; midiClipId?: string | null }) {
    const track = props.project.tracks.find(item => item.id === menuItem.trackId)
    const clip = track?.midi_clips?.find(item => item.id === menuItem.midiClipId)
    return track && clip ? { track, clip } : null
  }

  function vocalMenuClip(menuItem: { trackId: string; vocalClipId?: string | null }) {
    const track = props.project.tracks.find(item => item.id === menuItem.trackId)
    const clip = track?.vocal_clips?.find(item => item.id === menuItem.vocalClipId)
    return track && clip ? { track, clip } : null
  }

  function setVocalClipColor(menuItem: { trackId: string; vocalClipId?: string | null }, color: string | null) {
    const item = vocalMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      const track = project.tracks.find(trackItem => trackItem.id === item.track.id)
      const clip = track?.vocal_clips?.find(clipItem => clipItem.id === item.clip.id)
      if (clip && track && !track.frozen) clip.color = color
    }, false, false, `vocal-clip-color-${item.clip.id}-${color || 'track'}`)
    setMenu(null)
  }

  function copyMidiClip(menuItem: { trackId: string; midiClipId?: string | null }) {
    if (rangeIncludes(menuItem)) { copySelectedRange(); return }
    const item = midiMenuClip(menuItem)
    if (!item) return
    midiClipClipboardRef.current = [{ sourceTrackId: item.track.id, sourceTrackType: item.track.type, clip: cloneMidiClip(item.clip), relativeStart: 0 }]
    clipClipboardRef.current = []
    vocalRangeClipboardRef.current = []
    vocalWholeClipClipboardRef.current = null
    persistArrangementClipboard()
    setClipClipboardVersion(version => version + 1)
    setMenu(null)
  }

  function duplicateMidiClip(menuItem: { trackId: string; midiClipId?: string | null }) {
    if (rangeIncludes(menuItem)) { duplicateSelectedRange(); return }
    const item = midiMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    let duplicateId = ''
    props.updateProject(project => {
      const track = project.tracks.find(trackItem => trackItem.id === item.track.id)
      const source = track?.midi_clips?.find(clipItem => clipItem.id === item.clip.id)
      if (!track || track.frozen || !source) return
      const duplicate = freshMidiClip(source, source.start_ticks + source.duration_ticks)
      track.midi_clips.push(duplicate)
      track.midi_clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
      duplicateId = duplicate.id
    }, false)
    if (duplicateId) selectMidiClipExclusive(item.track.id, duplicateId)
    setMenu(null)
  }

  function deleteMidiClip(menuItem: { trackId: string; midiClipId?: string | null }) {
    if (rangeIncludes(menuItem)) { deleteSelectedRange(); return }
    const item = midiMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      const track = project.tracks.find(trackItem => trackItem.id === item.track.id)
      if (track && !track.frozen) track.midi_clips = (track.midi_clips || []).filter(clipItem => clipItem.id !== item.clip.id)
    }, false)
    setMenu(null)
  }

  function toggleMidiClipDisabled(menuItem: { trackId: string; midiClipId?: string | null }) {
    const item = midiMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      const track = project.tracks.find(trackItem => trackItem.id === item.track.id)
      const clip = track?.midi_clips?.find(clipItem => clipItem.id === item.clip.id)
      if (clip && track && !track.frozen) clip.disabled = !clip.disabled
    }, false)
    setMenu(null)
  }

  async function runMidiClipImport(file: File | null, localPath: string, target: { trackId: string; ticks: number }) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const targetTrack = props.project.tracks.find(item => item.id === target.trackId)
    if (targetTrack?.frozen) {
      setClipToolError(frozenTrackMessage(targetTrack))
      return
    }
    setClipProcessing('midi-import')
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      let imported: { project: Project } | null = null
      if (localPath) {
        imported = await api.importDesktopMidiClips({ project_id: targetProjectId, path: localPath, start_ticks: target.ticks, track_id: target.trackId }, desktopSessionToken())
      } else if (file) {
        imported = await api.importMidiClips(targetProjectId, file, target.ticks, target.trackId)
      }
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      if (imported?.project && imported.project.id === undoBase.id) {
        props.onProjectAdopted?.(imported.project, undoBase)
      }
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
  }

  async function openMidiClipImport(menuItem: { trackId: string; ticks: number }) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const targetTrack = props.project.tracks.find(item => item.id === menuItem.trackId)
    if (targetTrack?.frozen) {
      setClipToolError(frozenTrackMessage(targetTrack))
      setMenu(null)
      return
    }
    const target = { projectId: targetProjectId, trackId: menuItem.trackId, ticks: snapMusicalTicks(menuItem.ticks) }
    midiImportTargetRef.current = target
    setMenu(null)
    if (!isDesktopWebView()) {
      midiImportInputRef.current?.click()
      return
    }
    const dialog = await openDesktopFileDialog({
      file_types: ['MIDI files (*.mid;*.midi)'],
      allow_multiple: false,
    })
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch || midiImportTargetRef.current !== target) return
    const selected = dialog?.ok && !dialog.canceled ? dialog.path : ''
    if (!selected) {
      if (!dialog) midiImportInputRef.current?.click()
      return
    }
    midiImportTargetRef.current = null
    await runMidiClipImport(null, selected, target)
  }

  async function onMidiClipImportFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    const target = midiImportTargetRef.current
    midiImportTargetRef.current = null
    event.target.value = ''
    if (!file || !target || target.projectId !== projectIdRef.current) return
    await runMidiClipImport(file, '', target)
  }

  function setMidiClipColor(menuItem: { trackId: string; midiClipId?: string | null }, color: string | null) {
    const item = midiMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      const track = project.tracks.find(trackItem => trackItem.id === item.track.id)
      const clip = track?.midi_clips?.find(clipItem => clipItem.id === item.clip.id)
      if (clip && track && !track.frozen) clip.color = color
    }, false, false, `midi-clip-color-${item.clip.id}-${color || 'track'}`)
    setMenu(null)
  }

  function setAudioClipColor(menuItem: { trackId: string; clipId: string | null }, color: string | null) {
    const items = operationClips(menuItem)
    if (!items.length) return
    const editable = items.filter(item => !trackById(item.trackId)?.frozen)
    if (!editable.length) {
      const owner = trackById(items[0].trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      for (const item of editable) {
        const track = project.tracks.find(trackItem => trackItem.id === item.trackId)
        const clip = track?.clips.find(clipItem => clipItem.id === item.clipId)
        if (clip && track && !track.frozen) clip.color = color
      }
    }, false, false, `audio-clip-color-${editable.map(item => item.clipId).join('-')}-${color || 'track'}`)
    setMenu(null)
  }

  function cloneClip(clip: AudioClip): AudioClip {
    return JSON.parse(JSON.stringify(clip))
  }

  function makeAudioClipPiece(source: AudioClip, startTicks: number, endTicks: number, fresh: boolean): AudioClip {
    const clipStart = source.start_ticks
    const clipEnd = clipStart + clipDuration(source)
    const start = Math.max(clipStart, Math.round(startTicks))
    const end = Math.min(clipEnd, Math.round(endTicks))
    const piece = cloneClip(source)
    piece.id = fresh ? `clip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}` : source.id
    piece.start_ticks = start
    piece.duration_ticks = end - start
    piece.offset_ticks = Math.max(0, (source.offset_ticks || 0) + (start - clipStart))
    if (start > clipStart) piece.fade_in_ticks = 0
    if (end < clipEnd) piece.fade_out_ticks = 0
    piece.fade_in_ticks = Math.min(piece.fade_in_ticks || 0, piece.duration_ticks || 0)
    piece.fade_out_ticks = Math.min(piece.fade_out_ticks || 0, piece.duration_ticks || 0)
    return piece
  }

  function cutAudioClipRangeLocal(source: AudioClip, startTicks: number, endTicks: number): AudioClip[] {
    const clipStart = source.start_ticks
    const clipEnd = clipStart + clipDuration(source)
    const overlapStart = Math.max(clipStart, startTicks)
    const overlapEnd = Math.min(clipEnd, endTicks)
    if (overlapEnd <= overlapStart) return [source]
    if (overlapStart <= clipStart && overlapEnd >= clipEnd) return []
    const spans: [number, number][] = []
    if (overlapStart > clipStart) spans.push([clipStart, overlapStart])
    if (overlapEnd < clipEnd) spans.push([overlapEnd, clipEnd])
    return spans.map(([start, end], index) => makeAudioClipPiece(source, start, end, index > 0))
  }

  function splitAudioClipRangeLocal(source: AudioClip, startTicks: number, endTicks: number): AudioClip[] {
    const clipStart = source.start_ticks
    const clipEnd = clipStart + clipDuration(source)
    const overlapStart = Math.max(clipStart, startTicks)
    const overlapEnd = Math.min(clipEnd, endTicks)
    if (overlapEnd <= overlapStart || (overlapStart <= clipStart && overlapEnd >= clipEnd)) return [source]
    const spans: [number, number][] = []
    if (overlapStart > clipStart) spans.push([clipStart, overlapStart])
    spans.push([overlapStart, overlapEnd])
    if (overlapEnd < clipEnd) spans.push([overlapEnd, clipEnd])
    return spans.map(([start, end], index) => makeAudioClipPiece(source, start, end, index > 0))
  }

  function makeMidiClipPiece(source: MidiClip, startTicks: number, endTicks: number, fresh: boolean): MidiClip {
    const clipStart = source.start_ticks
    const clipEnd = clipStart + source.duration_ticks
    const start = Math.max(clipStart, Math.round(startTicks))
    const end = Math.min(clipEnd, Math.round(endTicks))
    const localStart = start - clipStart
    const localEnd = end - clipStart
    const piece = cloneMidiClip(source)
    piece.id = fresh ? `midiclip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}` : source.id
    piece.start_ticks = start
    piece.duration_ticks = end - start
    piece.notes = (source.notes || []).flatMap(note => {
      const noteEnd = note.start_ticks + note.duration_ticks
      const overlapStart = Math.max(note.start_ticks, localStart)
      const overlapEnd = Math.min(noteEnd, localEnd)
      if (overlapEnd <= overlapStart) return []
      return [{
        ...note,
        id: `midinote_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
        start_ticks: overlapStart - localStart,
        duration_ticks: overlapEnd - overlapStart,
      }]
    })
    if (localStart > 0) piece.fade_in_ticks = 0
    if (end < clipEnd) piece.fade_out_ticks = 0
    piece.fade_in_ticks = Math.min(piece.fade_in_ticks || 0, piece.duration_ticks)
    piece.fade_out_ticks = Math.min(piece.fade_out_ticks || 0, piece.duration_ticks)
    piece.controller_curves = sliceMidiControllerCurves(source.controller_curves, localStart, localEnd)
    return piece
  }

  function cutMidiClipRangeLocal(source: MidiClip, startTicks: number, endTicks: number): MidiClip[] {
    const clipStart = source.start_ticks
    const clipEnd = clipStart + source.duration_ticks
    const overlapStart = Math.max(clipStart, startTicks)
    const overlapEnd = Math.min(clipEnd, endTicks)
    if (overlapEnd <= overlapStart) return [source]
    if (overlapStart <= clipStart && overlapEnd >= clipEnd) return []
    const spans: [number, number][] = []
    if (overlapStart > clipStart) spans.push([clipStart, overlapStart])
    if (overlapEnd < clipEnd) spans.push([overlapEnd, clipEnd])
    return spans.map(([start, end], index) => makeMidiClipPiece(source, start, end, index > 0))
  }

  function splitMidiClipRangeLocal(source: MidiClip, startTicks: number, endTicks: number): MidiClip[] {
    const clipStart = source.start_ticks
    const clipEnd = clipStart + source.duration_ticks
    const overlapStart = Math.max(clipStart, startTicks)
    const overlapEnd = Math.min(clipEnd, endTicks)
    if (overlapEnd <= overlapStart || (overlapStart <= clipStart && overlapEnd >= clipEnd)) return [source]
    const spans: [number, number][] = []
    if (overlapStart > clipStart) spans.push([clipStart, overlapStart])
    spans.push([overlapStart, overlapEnd])
    if (overlapEnd < clipEnd) spans.push([overlapEnd, clipEnd])
    return spans.map(([start, end], index) => makeMidiClipPiece(source, start, end, index > 0))
  }

  function rangeIncludes(menuItem: { trackId: string; clipId?: string | null; midiClipId?: string | null }) {
    if (!rangeSelection) return false
    const clipId = menuItem.clipId || menuItem.midiClipId
    return Boolean(clipId && rangeSelection.items.some(item => item.trackId === menuItem.trackId && item.clipId === clipId))
  }

  function selectedAudioPiece(pieces: AudioClip[], overlapStart: number, overlapEnd: number) {
    return pieces.find(piece => piece.start_ticks === overlapStart && clipDuration(piece) === overlapEnd - overlapStart)
  }

  function selectedMidiPiece(pieces: MidiClip[], overlapStart: number, overlapEnd: number) {
    return pieces.find(piece => piece.start_ticks === overlapStart && piece.duration_ticks === overlapEnd - overlapStart)
  }

  function toggleSelectedRangeDisabled() {
    if (!rangeSelection) return
    const selection = rangeSelection
    const sourceClips = selection.items.flatMap(item => {
      const track = props.project.tracks.find(trackItem => trackItem.id === item.trackId)
      if (!track || track.frozen) return []
      const clip = item.kind === 'audio'
        ? track.clips.find(clipItem => clipItem.id === item.clipId)
        : (track.midi_clips || []).find(clipItem => clipItem.id === item.clipId)
      return clip ? [clip] : []
    })
    if (!sourceClips.length) return
    const enable = sourceClips.every(clip => clip.disabled)
    const remapped: RangeClipItem[] = []
    props.updateProject(project => {
      for (const item of selection.items) {
        const track = project.tracks.find(trackItem => trackItem.id === item.trackId)
        if (!track || track.frozen) continue
        if (item.kind === 'audio') {
          const index = track.clips.findIndex(clipItem => clipItem.id === item.clipId)
          const source = index >= 0 ? track.clips[index] : undefined
          if (!source) continue
          const overlapStart = Math.max(selection.startTicks, source.start_ticks)
          const overlapEnd = Math.min(selection.endTicks, source.start_ticks + clipDuration(source))
          const pieces = splitAudioClipRangeLocal(source, selection.startTicks, selection.endTicks)
          const selected = selectedAudioPiece(pieces, overlapStart, overlapEnd)
          if (!selected) continue
          selected.disabled = !enable
          track.clips.splice(index, 1, ...pieces)
          track.clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
          remapped.push({ trackId: track.id, kind: 'audio', clipId: selected.id })
        } else {
          const clips = track.midi_clips || []
          const index = clips.findIndex(clipItem => clipItem.id === item.clipId)
          const source = index >= 0 ? clips[index] : undefined
          if (!source) continue
          const overlapStart = Math.max(selection.startTicks, source.start_ticks)
          const overlapEnd = Math.min(selection.endTicks, source.start_ticks + source.duration_ticks)
          const pieces = splitMidiClipRangeLocal(source, selection.startTicks, selection.endTicks)
          const selected = selectedMidiPiece(pieces, overlapStart, overlapEnd)
          if (!selected) continue
          selected.disabled = !enable
          clips.splice(index, 1, ...pieces)
          track.midi_clips = clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
          remapped.push({ trackId: track.id, kind: 'midi', clipId: selected.id })
        }
      }
    }, false, false, `range-toggle-disabled-${selection.startTicks}-${selection.endTicks}`)
    if (remapped.length > 0) {
      setRangeSelection({ startTicks: selection.startTicks, endTicks: selection.endTicks, items: remapped, scoreTrackIds: selection.scoreTrackIds })
    }
    setMenu(null)
  }

  async function duplicateSelectedRange() {
    if (!rangeSelection) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const selection = rangeSelection
    const span = selection.endTicks - selection.startTicks
    setClipToolError('')
    try {
      // The backend transaction needs the current arrangement truth, including any
      // not-yet-saved local clip edits. Saving first is content-neutral; the actual
      // duplicate is still one server-side atomic operation.
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const mediaTrackIds = mixedRangeMediaTrackIds(selection)
      const vocalTrackIds = vocalRangeTrackIds(selection).filter(trackId => {
        const track = props.project.tracks.find(item => item.id === trackId)
        return Boolean(track?.notes.some(note => note.start_ticks < selection.endTicks && note.start_ticks + note.duration_ticks > selection.startTicks))
      })
      if (!mediaTrackIds.length && !vocalTrackIds.length) {
        setMenu(null)
        return
      }

      const response = await api.duplicateArrangementRange(
        targetProjectId,
        mediaTrackIds,
        vocalTrackIds,
        selection.startTicks,
        selection.endTicks,
      )
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const serverProject = response.project
      const mutatedTrackIds = [...new Set([...mediaTrackIds, ...vocalTrackIds])]
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => mergeArrangementRangeMutation(project, serverProject, mutatedTrackIds, undoBase), epoch)) return

      const remapped: RangeClipItem[] = []
      for (const trackResult of response.tracks || []) {
        for (const clip of trackResult.audio_clips || []) {
          remapped.push({ trackId: trackResult.track_id, kind: 'audio', clipId: clip.id })
        }
        for (const clip of trackResult.midi_clips || []) {
          remapped.push({ trackId: trackResult.track_id, kind: 'midi', clipId: clip.id })
        }
      }
      if (remapped.length || Number(response.vocal_notes_duplicated || 0) > 0) {
        setRangeSelection({ startTicks: selection.startTicks + span, endTicks: selection.endTicks + span, items: remapped, scoreTrackIds: selection.scoreTrackIds })
      }
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  function vocalRangeTrackIds(selection: RangeSelectionState) {
    return scoreExportTrackIds(selection).filter(trackId => {
      const track = props.project.tracks.find(item => item.id === trackId)
      return Boolean(track && track.type === 'vocal' && !track.frozen)
    })
  }

  function arrangementErrorDetail(error: unknown) {
    const raw = error instanceof Error ? error.message : String(error)
    const extracted = raw.match(/"detail":"([^"]+)"/)?.[1] || raw.replace(/^\d+: /, '')
    return formatRuntimeMessage(extracted, locale)
  }

  function selectMidiClipExclusive(trackId: string, clipId: string) {
    setSelectedClips([])
    props.onSelectMidiClip?.(trackId, clipId)
  }

  function selectVocalClipExclusive(trackId: string, clipId: string) {
    setSelectedClips([])
    props.onSelectVocalClip?.(trackId, clipId)
  }

  function trackPayloadFingerprint(track: Track | undefined, includeMedia: boolean): string {
    if (!track) return ''
    return JSON.stringify(includeMedia
      ? { notes: track.notes, vocal_clips: track.vocal_clips || [], automation: track.automation, breaths: track.breaths || [], clips: track.clips, midi_clips: track.midi_clips || [] }
      : { notes: track.notes, vocal_clips: track.vocal_clips || [], automation: track.automation, breaths: track.breaths || [] })
  }

  function mergeByIdPreservingLocal<T extends { id: string }>(
    currentItems: T[] | undefined,
    baseItems: T[] | undefined,
    incomingItems: T[] | undefined,
  ): T[] {
    const current = Array.isArray(currentItems) ? currentItems : []
    const baseIds = new Set((Array.isArray(baseItems) ? baseItems : []).map(item => item.id))
    const currentIds = new Set(current.map(item => item.id))
    const added = (Array.isArray(incomingItems) ? incomingItems : []).filter(item => !baseIds.has(item.id) && !currentIds.has(item.id))
    return [...current, ...added]
  }

  function mergeVocalRangeMutation(project: Project, serverProject: any, trackIds: string[], undoBase?: Project) {
    let preservedLocalEdits = false
    for (const trackId of trackIds) {
      const target = project.tracks.find(track => track.id === trackId)
      const incoming = serverProject?.tracks?.find((track: any) => track.id === trackId)
      if (!target || !incoming) continue
      const baseTrack = undoBase?.tracks.find(track => track.id === trackId)
      const targetFp = trackPayloadFingerprint(target, false)
      const baseFp = baseTrack ? trackPayloadFingerprint(baseTrack, false) : ''
      const incomingFp = trackPayloadFingerprint(incoming, false)
      if (baseTrack && targetFp !== baseFp && targetFp !== incomingFp) {
        // Track was modified locally while the request was in flight: preserve local edits and only merge newly added items (fe-arrange-05).
        target.notes = mergeByIdPreservingLocal(target.notes, baseTrack.notes, incoming.notes)
        target.vocal_clips = mergeByIdPreservingLocal(target.vocal_clips, baseTrack.vocal_clips, incoming.vocal_clips)
        target.breaths = mergeByIdPreservingLocal(target.breaths, baseTrack.breaths, incoming.breaths)
        preservedLocalEdits = true
        continue
      }
      target.notes = incoming.notes
      target.vocal_clips = incoming.vocal_clips || []
      target.automation = incoming.automation
      target.breaths = incoming.breaths || []
    }
    if (preservedLocalEdits) {
      setClipToolError(t('Preserved concurrent local edits made while the previous arrangement operation was completing.'))
    }
  }

  function mergeArrangementRangeMutation(project: Project, serverProject: any, trackIds: string[], undoBase?: Project) {
    let preservedLocalEdits = false
    for (const trackId of trackIds) {
      const target = project.tracks.find(track => track.id === trackId)
      const incoming = serverProject?.tracks?.find((track: any) => track.id === trackId)
      if (!target || !incoming) continue
      const baseTrack = undoBase?.tracks.find(track => track.id === trackId)
      const targetFp = trackPayloadFingerprint(target, true)
      const baseFp = baseTrack ? trackPayloadFingerprint(baseTrack, true) : ''
      const incomingFp = trackPayloadFingerprint(incoming, true)
      if (baseTrack && targetFp !== baseFp && targetFp !== incomingFp) {
        target.notes = mergeByIdPreservingLocal(target.notes, baseTrack.notes, incoming.notes)
        target.vocal_clips = mergeByIdPreservingLocal(target.vocal_clips, baseTrack.vocal_clips, incoming.vocal_clips)
        target.breaths = mergeByIdPreservingLocal(target.breaths, baseTrack.breaths, incoming.breaths)
        target.clips = mergeByIdPreservingLocal(target.clips, baseTrack.clips, incoming.clips)
        target.midi_clips = mergeByIdPreservingLocal(target.midi_clips, baseTrack.midi_clips, incoming.midi_clips)
        preservedLocalEdits = true
        continue
      }
      target.notes = incoming.notes
      target.vocal_clips = incoming.vocal_clips || []
      target.automation = incoming.automation
      target.breaths = incoming.breaths || []
      target.clips = incoming.clips
      target.midi_clips = incoming.midi_clips
    }
    if (preservedLocalEdits) {
      setClipToolError(t('Preserved concurrent local edits made while the previous arrangement operation was completing.'))
    }
  }


  async function toggleVocalClipDisabled(menuItem: { trackId: string; vocalClipId?: string | null }) {
    const item = vocalMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const response = await api.setVocalClipDisabled(targetProjectId, item.track.id, item.clip.id, !item.clip.disabled)
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        const target = project.tracks.find(track => track.id === item.track.id)
        const incoming = response.project?.tracks?.find((track: any) => track.id === item.track.id)
        if (target && incoming) target.vocal_clips = incoming.vocal_clips || []
      }, epoch)) return
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  async function splitVocalClipAtCursor(menuItem: { trackId: string; vocalClipId?: string | null; ticks: number }) {
    const item = vocalMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const response = await api.splitVocalClip(targetProjectId, item.track.id, item.clip.id, snapMusicalTicks(menuItem.ticks))
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        const target = project.tracks.find(track => track.id === item.track.id)
        const incoming = response.project?.tracks?.find((track: any) => track.id === item.track.id)
        if (target && incoming) {
          target.notes = incoming.notes
          target.vocal_clips = incoming.vocal_clips || []
        }
      }, epoch)) return
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  async function copyVocalClip(menuItem: { trackId: string; vocalClipId?: string | null }) {
    const item = vocalMenuClip(menuItem)
    if (!item) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const payload = await api.copyVocalClip(targetProjectId, item.track.id, item.clip.id)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      vocalWholeClipClipboardRef.current = { sourceTrackId: item.track.id, payload }
      vocalRangeClipboardRef.current = []
      clipClipboardRef.current = []
      midiClipClipboardRef.current = []
      persistArrangementClipboard()
      setClipClipboardVersion(version => version + 1)
      setClipToolError('')
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  async function duplicateVocalClip(menuItem: { trackId: string; vocalClipId?: string | null }) {
    const item = vocalMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const shift = Math.max(snapGrid, item.clip.duration_ticks)
      const response = await api.duplicateVocalClip(targetProjectId, item.track.id, item.clip.id, item.clip.start_ticks + shift)
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        const target = project.tracks.find(track => track.id === item.track.id)
        const incoming = response.project?.tracks?.find((track: any) => track.id === item.track.id)
        if (target && incoming) {
          target.notes = incoming.notes
          target.vocal_clips = incoming.vocal_clips || []
          target.automation = incoming.automation
          target.breaths = incoming.breaths || []
        }
      }, epoch)) return
      if (response.clip_id) selectVocalClipExclusive(item.track.id, response.clip_id)
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  async function deleteVocalClip(menuItem: { trackId: string; vocalClipId?: string | null }) {
    const item = vocalMenuClip(menuItem)
    if (!item) return
    if (item.track.frozen) {
      setClipToolError(frozenTrackMessage(item.track))
      setMenu(null)
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const response = await api.deleteVocalClip(targetProjectId, item.track.id, item.clip.id)
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        const target = project.tracks.find(track => track.id === item.track.id)
        const incoming = response.project?.tracks?.find((track: any) => track.id === item.track.id)
        if (target && incoming) {
          target.notes = incoming.notes
          target.vocal_clips = incoming.vocal_clips || []
          target.automation = incoming.automation
          target.breaths = incoming.breaths || []
        }
      }, epoch)) return
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  async function copyVocalSelection(selection: RangeSelectionState, targetProjectId = props.project.id) {
    const epoch = projectEpochRef.current
    const vocalTrackIds = vocalRangeTrackIds(selection)
    if (!vocalTrackIds.length) return []
    if (!(await flushBeforeServerOp())) throw new Error(t('Save failed; could not sync latest arrangement edits before server operation'))
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return null
    const items: { sourceTrackId: string; notes: Note[]; rangeRelativeStart?: number }[] = []
    for (const trackId of vocalTrackIds) {
      const result = await api.copyVocalRange(targetProjectId, trackId, selection.startTicks, selection.endTicks)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return null
      const track = projectRef.current.tracks.find(item => item.id === trackId)
      const overlapStarts = (track?.notes || [])
        .filter(note => note.start_ticks < selection.endTicks && note.start_ticks + note.duration_ticks > selection.startTicks)
        .map(note => Math.max(note.start_ticks, selection.startTicks))
      const firstOverlapStart = overlapStarts.length ? Math.min(...overlapStarts) : selection.startTicks
      if (result.notes.length) items.push({ sourceTrackId: trackId, notes: result.notes, rangeRelativeStart: firstOverlapStart - selection.startTicks })
    }
    return items
  }

  async function runVocalRangeMutation(selection: RangeSelectionState, operation: 'split' | 'delete' | 'move', deltaTicks = 0, targetProjectId = props.project.id) {
    const epoch = projectEpochRef.current
    const vocalTrackIds = vocalRangeTrackIds(selection)
    if (!vocalTrackIds.length) return null
    if (!(await flushBeforeServerOp())) throw new Error(t('Save failed; could not sync latest arrangement edits before server operation'))
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return null
    // Copy is a non-mutating validation pass using the same boundary splitter. It
    // catches sustained-vowel/vibrato transition failures before any track is mutated.
    for (const trackId of vocalTrackIds) {
      await api.copyVocalRange(targetProjectId, trackId, selection.startTicks, selection.endTicks)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return null
    }
    const rollbackSnapshot = JSON.parse(JSON.stringify(projectRef.current)) as Project
    let serverProject: any = null
    let mutatedTracks = 0
    try {
      for (const trackId of vocalTrackIds) {
        const response = await api.vocalRangeOperation(targetProjectId, trackId, operation, {
          start_ticks: selection.startTicks,
          end_ticks: selection.endTicks,
          delta_ticks: deltaTicks,
        })
        mutatedTracks += 1
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return null
        serverProject = response.project
      }
    } catch (error) {
      if (mutatedTracks > 0 && projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        try {
          await api.saveProject(rollbackSnapshot)
        } catch {
          // Preserve the original mutation error if rollback save also fails.
        }
      }
      throw error
    }
    return { serverProject, vocalTrackIds }
  }

  function copiedPartPasteError(menuTrack: Track, clipboard?: ArrangementClipboardSnapshot): string | null {
    const audioClipboard = clipboard ? clipboard.audio : clipClipboardRef.current
    const midiClipboard = clipboard ? clipboard.midi : midiClipClipboardRef.current
    const vocalClipboard = clipboard ? clipboard.vocalRange : vocalRangeClipboardRef.current
    const wholeVocalClipboard = clipboard ? clipboard.vocalWhole : vocalWholeClipClipboardRef.current
    if (!audioClipboard.length && !midiClipboard.length && !vocalClipboard.length && !wholeVocalClipboard) return t('copy an arrangement clip or selected part first')
    if (wholeVocalClipboard && menuTrack.type !== 'vocal') return t('vocal clip paste target must be a vocal track')
    if (wholeVocalClipboard && menuTrack.frozen) return frozenTrackMessage(menuTrack)
    const populatedTypes = [audioClipboard.length, midiClipboard.length, vocalClipboard.length, wholeVocalClipboard ? 1 : 0].filter(Boolean).length
    for (const item of audioClipboard) {
      const sourceTrack = props.project.tracks.find(track => track.id === item.trackId)
      const singleAudioClipboard = populatedTypes === 1 && audioClipboard.length === 1
      const targetTrack = singleAudioClipboard ? menuTrack : (sourceTrack || menuTrack)
      if (!targetTrack || (targetTrack.type !== 'audio' && targetTrack.type !== 'accompaniment')) return t('audio paste target must be an audio or accompaniment track')
      if (targetTrack.frozen) return frozenTrackMessage(targetTrack)
    }
    for (const item of midiClipboard) {
      const sourceTrack = props.project.tracks.find(track => track.id === item.sourceTrackId)
      const singleMidiClipboard = populatedTypes === 1 && midiClipboard.length === 1
      const targetTrack = singleMidiClipboard ? menuTrack : (sourceTrack || menuTrack)
      if (!targetTrack || (targetTrack.type !== 'midi' && targetTrack.type !== 'ai_instrument')) return t('MIDI paste target must be a MIDI or AI-instrument track')
      if (targetTrack.frozen) return frozenTrackMessage(targetTrack)
    }
    for (const item of vocalClipboard) {
      const sourceTrack = props.project.tracks.find(track => track.id === item.sourceTrackId)
      const singleVocalClipboard = populatedTypes === 1 && vocalClipboard.length === 1
      if (!singleVocalClipboard && !sourceTrack) return t('mixed or multi-track vocal paste requires the original vocal source tracks')
      const targetTrack = singleVocalClipboard ? menuTrack : sourceTrack
      if (!targetTrack || targetTrack.type !== 'vocal') return t('vocal paste target must be a vocal track')
      if (targetTrack.frozen) return frozenTrackMessage(targetTrack)
    }
    return null
  }

  function copyArrangementSelectionShortcut(): boolean {
    if (rangeSelection) {
      void copySelectedRange()
      return true
    }
    if (selectedClips.length) {
      copyClip({ trackId: selectedClips[0].trackId, clipId: selectedClips[0].clipId })
      return true
    }
    const selectedTrack = props.project.tracks.find(track => track.id === props.selectedTrackId)
    if (selectedTrack && props.selectedMidiClipId && (selectedTrack.midi_clips || []).some(clip => clip.id === props.selectedMidiClipId)) {
      copyMidiClip({ trackId: selectedTrack.id, midiClipId: props.selectedMidiClipId })
      return true
    }
    if (selectedTrack && props.selectedVocalClipId && (selectedTrack.vocal_clips || []).some(clip => clip.id === props.selectedVocalClipId)) {
      void copyVocalClip({ trackId: selectedTrack.id, vocalClipId: props.selectedVocalClipId })
      return true
    }
    return false
  }

  function arrangementPasteTargetTrack(clipboard: ArrangementClipboardSnapshot): Track | undefined {
    const selectedTrack = props.project.tracks.find(track => track.id === props.selectedTrackId)
    const populatedTypes = [clipboard.audio.length, clipboard.midi.length, clipboard.vocalRange.length, clipboard.vocalWhole ? 1 : 0].filter(Boolean).length
    let targetTrack = selectedTrack
    if (populatedTypes === 1) {
      if (clipboard.vocalWhole || clipboard.vocalRange.length) {
        if (!targetTrack || targetTrack.type !== 'vocal') {
          targetTrack = props.project.tracks.find(track => track.type === 'vocal' && !track.frozen)
            || props.project.tracks.find(track => track.type === 'vocal')
        }
      } else if (clipboard.midi.length) {
        if (!targetTrack || (targetTrack.type !== 'midi' && targetTrack.type !== 'ai_instrument')) {
          targetTrack = props.project.tracks.find(track => (track.type === 'midi' || track.type === 'ai_instrument') && !track.frozen)
            || props.project.tracks.find(track => track.type === 'midi' || track.type === 'ai_instrument')
        }
      } else if (clipboard.audio.length) {
        if (!targetTrack || (targetTrack.type !== 'audio' && targetTrack.type !== 'accompaniment')) {
          targetTrack = props.project.tracks.find(track => (track.type === 'audio' || track.type === 'accompaniment') && !track.frozen)
            || props.project.tracks.find(track => track.type === 'audio' || track.type === 'accompaniment')
        }
      }
    }
    return targetTrack || props.project.tracks.find(track => !track.frozen) || props.project.tracks[0]
  }

  async function pasteArrangementClipboardShortcutAsync() {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const systemClipboard = await readSystemArrangementClipboard()
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    const activeClipboard: ArrangementClipboardSnapshot = systemClipboard.snapshot ?? {
      audio: clipClipboardRef.current,
      midi: midiClipClipboardRef.current,
      vocalRange: vocalRangeClipboardRef.current,
      vocalWhole: vocalWholeClipClipboardRef.current,
    }
    const targetTrack = arrangementPasteTargetTrack(activeClipboard)
    if (!targetTrack) return
    await pasteCopiedPart({ trackId: targetTrack.id, ticks: props.playheadTicks })
  }

  async function pasteCopiedPart(menuItem: { trackId: string; ticks: number }) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const systemClipboard = await readSystemArrangementClipboard()
    if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    if (systemClipboard.error) {
      setClipToolError(systemClipboard.error)
      return
    }
    const activeClipboard: ArrangementClipboardSnapshot = systemClipboard.snapshot ?? {
      audio: clipClipboardRef.current,
      midi: midiClipClipboardRef.current,
      vocalRange: vocalRangeClipboardRef.current,
      vocalWhole: vocalWholeClipClipboardRef.current,
    }
    const audioClipboard = activeClipboard.audio
    const midiClipboard = activeClipboard.midi
    const vocalClipboard = activeClipboard.vocalRange
    const wholeVocalClipboard = activeClipboard.vocalWhole
    if (!activeClipboard.audio.length && !activeClipboard.midi.length && !activeClipboard.vocalRange.length && !activeClipboard.vocalWhole) {
      setClipToolError(t('copy an arrangement clip or selected part first'))
      return
    }
    const menuTrack = props.project.tracks.find(track => track.id === menuItem.trackId)
    if (!menuTrack) return
    const targetError = copiedPartPasteError(menuTrack, activeClipboard)
    if (targetError) {
      setClipToolError(targetError)
      setMenu(null)
      return
    }
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const groupStart = snapMusicalTicks(menuItem.ticks)
      if (wholeVocalClipboard) {
        const response = await api.pasteVocalClip(targetProjectId, menuTrack.id, wholeVocalClipboard.payload, groupStart)
        if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
          const target = project.tracks.find(track => track.id === menuTrack.id)
          const incoming = response.project?.tracks?.find((track: any) => track.id === menuTrack.id)
          if (target && incoming) {
            target.notes = incoming.notes
            target.vocal_clips = incoming.vocal_clips || []
            target.automation = incoming.automation
            target.breaths = incoming.breaths || []
          }
        }, epoch)) return
        if (response.clip_id) selectVocalClipExclusive(menuTrack.id, response.clip_id)
        setMenu(null)
        return
      }
      const populatedTypes = [audioClipboard.length, midiClipboard.length, vocalClipboard.length].filter(Boolean).length

      const audioItems = audioClipboard.map(item => {
        const sourceTrack = props.project.tracks.find(track => track.id === item.trackId)
        const singleAudioClipboard = populatedTypes === 1 && audioClipboard.length === 1
        const targetTrack = singleAudioClipboard ? menuTrack : (sourceTrack || menuTrack)
        if (!targetTrack || (targetTrack.type !== 'audio' && targetTrack.type !== 'accompaniment')) {
          throw new Error(t('audio paste target must be an audio or accompaniment track'))
        }
        return { track_id: targetTrack.id, clip: item.clip, relative_start: item.relativeStart }
      })

      const midiItems = midiClipboard.map(item => {
        const sourceTrack = props.project.tracks.find(track => track.id === item.sourceTrackId)
        const singleMidiClipboard = populatedTypes === 1 && midiClipboard.length === 1
        const targetTrack = singleMidiClipboard ? menuTrack : (sourceTrack || menuTrack)
        if (!targetTrack || (targetTrack.type !== 'midi' && targetTrack.type !== 'ai_instrument')) {
          throw new Error(t('MIDI paste target must be a MIDI or AI-instrument track'))
        }
        return { track_id: targetTrack.id, clip: item.clip, relative_start: item.relativeStart }
      })

      const vocalItems = vocalClipboard.map(item => {
        const sourceTrack = props.project.tracks.find(track => track.id === item.sourceTrackId)
        const singleVocalClipboard = populatedTypes === 1 && vocalClipboard.length === 1
        if (!singleVocalClipboard && !sourceTrack) {
          throw new Error(t('mixed or multi-track vocal paste requires the original vocal source tracks; recreate the missing track or copy the selection again'))
        }
        const targetTrack = singleVocalClipboard ? menuTrack : sourceTrack
        if (!targetTrack || targetTrack.type !== 'vocal') throw new Error(t('vocal paste target must be a vocal track'))
        return { track_id: targetTrack.id, notes: item.notes, relative_start: item.rangeRelativeStart || 0 }
      })

      const response = await api.pasteArrangementRange(targetProjectId, {
        audio_items: audioItems,
        midi_items: midiItems,
        vocal_items: vocalItems,
      }, groupStart)
      const serverProject = response.project
      const mutatedTrackIds = [...new Set<string>((response.tracks || []).map((item: any) => String(item.track_id)))]
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => mergeArrangementRangeMutation(project, serverProject, mutatedTrackIds, undoBase), epoch)) return

      const nextSelection: { trackId: string; clipId: string }[] = []
      for (const trackResult of response.tracks || []) {
        for (const clip of trackResult.audio_clips || []) nextSelection.push({ trackId: trackResult.track_id, clipId: clip.id })
      }
      if (nextSelection.length) setSelectedClips(nextSelection)
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  async function copySelectedRange() {
    if (!rangeSelection) return
    const selection = rangeSelection
    const audioItems: { trackId: string; clip: AudioClip; relativeStart: number }[] = []
    const midiItems: { sourceTrackId: string; sourceTrackType: string; clip: MidiClip; relativeStart: number }[] = []
    for (const item of selection.items) {
      const track = props.project.tracks.find(trackItem => trackItem.id === item.trackId)
      if (!track) continue
      if (item.kind === 'audio') {
        const clip = track.clips.find(clipItem => clipItem.id === item.clipId)
        if (!clip) continue
        const start = Math.max(selection.startTicks, clip.start_ticks)
        const end = Math.min(selection.endTicks, clip.start_ticks + clipDuration(clip))
        if (end > start) audioItems.push({ trackId: track.id, clip: makeAudioClipPiece(clip, start, end, true), relativeStart: start - selection.startTicks })
      } else {
        const clip = (track.midi_clips || []).find(clipItem => clipItem.id === item.clipId)
        if (!clip) continue
        const start = Math.max(selection.startTicks, clip.start_ticks)
        const end = Math.min(selection.endTicks, clip.start_ticks + clip.duration_ticks)
        if (end > start) midiItems.push({ sourceTrackId: track.id, sourceTrackType: track.type, clip: makeMidiClipPiece(clip, start, end, true), relativeStart: start - selection.startTicks })
      }
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    let vocalItems: { sourceTrackId: string; notes: Note[] }[] | null = []
    try {
      vocalItems = await copyVocalSelection(selection, targetProjectId)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
      return
    }
    if (vocalItems === null || projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
    if (!audioItems.length && !midiItems.length && !vocalItems.length) return
    clipClipboardRef.current = audioItems
    midiClipClipboardRef.current = midiItems
    vocalRangeClipboardRef.current = vocalItems
    vocalWholeClipClipboardRef.current = null
    persistArrangementClipboard()
    setClipClipboardVersion(version => version + 1)
    setMenu(null)
  }

  function mutateAudioMidiRangeLocal(project: Project, selection: RangeSelectionState, operation: 'delete' | 'split') {
    for (const item of selection.items) {
      const track = project.tracks.find(trackItem => trackItem.id === item.trackId)
      if (!track || track.frozen) continue
      if (item.kind === 'audio') {
        const index = track.clips.findIndex(clipItem => clipItem.id === item.clipId)
        if (index >= 0) {
          const pieces = operation === 'delete'
            ? cutAudioClipRangeLocal(track.clips[index], selection.startTicks, selection.endTicks)
            : splitAudioClipRangeLocal(track.clips[index], selection.startTicks, selection.endTicks)
          track.clips.splice(index, 1, ...pieces)
          track.clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        }
      } else {
        const clips = track.midi_clips || []
        const index = clips.findIndex(clipItem => clipItem.id === item.clipId)
        if (index >= 0) {
          const pieces = operation === 'delete'
            ? cutMidiClipRangeLocal(clips[index], selection.startTicks, selection.endTicks)
            : splitMidiClipRangeLocal(clips[index], selection.startTicks, selection.endTicks)
          clips.splice(index, 1, ...pieces)
          track.midi_clips = clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
        }
      }
    }
  }

  async function mutateSelectedRange(operation: 'delete' | 'split') {
    if (!rangeSelection) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const selection = rangeSelection
    setClipToolError('')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const vocalMutation = await runVocalRangeMutation(selection, operation, 0, targetProjectId)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        if (vocalMutation) mergeVocalRangeMutation(project, vocalMutation.serverProject, vocalMutation.vocalTrackIds, undoBase)
        mutateAudioMidiRangeLocal(project, selection, operation)
      }, epoch)) return
      setRangeSelection(null)
      setSelectedClips([])
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  function deleteSelectedRange() {
    void mutateSelectedRange('delete')
  }

  function splitSelectedRange() {
    void mutateSelectedRange('split')
  }

  function operationClips(menuItem: { trackId: string; clipId: string | null }) {
    const useSelection = menuItem.clipId && selectionHas(menuItem.trackId, menuItem.clipId) && selectedClips.length > 1
    if (useSelection) return clipSelectionItems()
    const track = props.project.tracks.find(item => item.id === menuItem.trackId)
    const clip = track?.clips.find(item => item.id === menuItem.clipId)
    return track && clip ? [{ trackId: track.id, clipId: clip.id, clip }] : []
  }

  function toggleClipsDisabled(items: { trackId: string; clipId: string; clip: AudioClip }[]) {
    if (!items.length) return
    const editable = items.filter(item => !trackById(item.trackId)?.frozen)
    if (!editable.length) {
      const owner = trackById(items[0].trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    const enable = editable.every(item => item.clip.disabled)
    props.updateProject(project => {
      for (const item of editable) {
        const track = project.tracks.find(trackItem => trackItem.id === item.trackId)
        const clip = track?.clips.find(clipItem => clipItem.id === item.clipId)
        if (clip && track && !track.frozen) clip.disabled = !enable
      }
    }, false)
    setMenu(null)
  }

  function toggleSelectedClipsDisabled() {
    toggleClipsDisabled(clipSelectionItems())
  }

  function copyClip(menuItem: { trackId: string; clipId: string | null }) {
    if (rangeIncludes(menuItem)) { copySelectedRange(); return }
    const items = operationClips(menuItem)
    if (!items.length) return
    const minStart = Math.min(...items.map(item => item.clip.start_ticks))
    clipClipboardRef.current = items.map(item => ({
      trackId: item.trackId,
      clip: cloneClip(item.clip),
      relativeStart: item.clip.start_ticks - minStart,
    }))
    midiClipClipboardRef.current = []
    vocalRangeClipboardRef.current = []
    vocalWholeClipClipboardRef.current = null
    persistArrangementClipboard()
    setClipClipboardVersion(version => version + 1)
    setMenu(null)
  }

  function duplicateClip(menuItem: { trackId: string; clipId: string | null }) {
    if (rangeIncludes(menuItem)) { duplicateSelectedRange(); return }
    const items = operationClips(menuItem)
    if (!items.length) return
    const editable = items.filter(item => !trackById(item.trackId)?.frozen)
    if (!editable.length) {
      const owner = trackById(items[0].trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    const minStart = Math.min(...editable.map(item => item.clip.start_ticks))
    const groupEnd = Math.max(...editable.map(item => item.clip.start_ticks + clipDuration(item.clip)))
    const shift = Math.max(snapGrid, groupEnd - minStart)
    const nextSelection: { trackId: string; clipId: string }[] = []
    props.updateProject(project => {
      for (const item of editable) {
        const track = project.tracks.find(trackItem => trackItem.id === item.trackId)
        if (!track || track.frozen) continue
        const index = track.clips.findIndex(clipItem => clipItem.id === item.clipId)
        if (index < 0) continue
        const id = `clip_${crypto.randomUUID().slice(0, 12)}`
        track.clips.splice(index + 1, 0, {
          ...cloneClip(track.clips[index]),
          id,
          start_ticks: track.clips[index].start_ticks + shift,
        })
        track.clips.sort((a, b) => a.start_ticks - b.start_ticks)
        nextSelection.push({ trackId: track.id, clipId: id })
      }
    }, false)
    if (nextSelection.length) setSelectedClips(nextSelection)
    setMenu(null)
  }

  function deleteClip(menuItem: { trackId: string; clipId: string | null }) {
    if (rangeIncludes(menuItem)) { deleteSelectedRange(); return }
    const items = operationClips(menuItem)
    if (!items.length) return
    const editable = items.filter(item => !trackById(item.trackId)?.frozen)
    if (!editable.length) {
      const owner = trackById(items[0].trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    const skippedFrozen = items.find(item => trackById(item.trackId)?.frozen)
    props.updateProject(project => {
      for (const item of editable) {
        const track = project.tracks.find(trackItem => trackItem.id === item.trackId)
        if (track && !track.frozen) track.clips = track.clips.filter(clipItem => clipItem.id !== item.clipId)
      }
    }, false)
    if (skippedFrozen) {
      const owner = trackById(skippedFrozen.trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
    }
    setSelectedClips(current => current.filter(sel => !editable.some(item => item.trackId === sel.trackId && item.clipId === sel.clipId)))
    setMenu(null)
  }

  function rippleDeleteClip(menuItem: { trackId: string; clipId: string | null }) {
    const items = operationClips(menuItem)
    if (!items.length) return
    const editable = items.filter(item => !trackById(item.trackId)?.frozen)
    if (!editable.length) {
      const owner = trackById(items[0].trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      const byTrack = new Map<string, typeof editable>()
      for (const item of editable) {
        byTrack.set(item.trackId, [...(byTrack.get(item.trackId) || []), item])
      }
      for (const [trackId, trackItems] of byTrack) {
        const track = project.tracks.find(item => item.id === trackId)
        if (!track || track.frozen) continue
        const ordered = [...trackItems].sort((a, b) => a.clip.start_ticks - b.clip.start_ticks)
        const intervals: { start: number; end: number }[] = []
        for (const item of ordered) {
          const startTick = item.clip.start_ticks
          const endTick = item.clip.start_ticks + clipDuration(item.clip)
          const last = intervals[intervals.length - 1]
          if (last && startTick <= last.end) last.end = Math.max(last.end, endTick)
          else intervals.push({ start: startTick, end: endTick })
        }
        const selectedIds = new Set(trackItems.map(item => item.clipId))
        track.clips = track.clips.filter(candidate => !selectedIds.has(candidate.id))
        for (const interval of [...intervals].reverse()) {
          const ripple = interval.end - interval.start
          for (const later of track.clips) {
            if (later.start_ticks >= interval.end) later.start_ticks = Math.max(0, later.start_ticks - ripple)
          }
        }
        track.clips.sort((a, b) => a.start_ticks - b.start_ticks)
      }
    }, false)
    setSelectedClips(current => current.filter(sel => !editable.some(item => item.trackId === sel.trackId && item.clipId === sel.clipId)))
    setMenu(null)
  }

  function splitClip(menuItem: { trackId: string; clipId: string | null; ticks: number }) {
    const owner = trackById(menuItem.trackId)
    if (owner?.frozen) {
      setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === menuItem.trackId)
      if (!track || track.frozen) return
      const index = track.clips.findIndex(item => item.id === menuItem.clipId)
      if (index < 0) return
      const clip = track.clips[index]
      const splitTicks = snapMusicalTicks(menuItem.ticks)
      const duration = clipDuration(clip)
      const end = clip.start_ticks + duration
      if (splitTicks <= clip.start_ticks + ppq / 8 || splitTicks >= end - ppq / 8) return
      const firstDuration = splitTicks - clip.start_ticks
      const cloned = JSON.parse(JSON.stringify(clip)) as AudioClip
      if (Array.isArray(cloned.warp_markers)) {
        cloned.warp_markers = cloned.warp_markers.map(marker => ({
          ...marker,
          id: `warp_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
        }))
      }
      const second: AudioClip = {
        ...cloned,
        id: `clip_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`,
        start_ticks: splitTicks,
        duration_ticks: end - splitTicks,
        offset_ticks: (clip.offset_ticks || 0) + firstDuration,
        fade_in_ticks: 0,
      }
      clip.duration_ticks = firstDuration
      clip.fade_out_ticks = 0
      clampClipFades(clip)
      clampClipFades(second)
      track.clips.splice(index + 1, 0, second)
    }, false)
    setMenu(null)
  }


  function rippleDeleteAcrossTracks(menuItem: { trackId: string; clipId: string | null }) {
    const allItems = operationClips(menuItem)
    if (!allItems.length) return
    const frozenTrackIds = new Set(props.project.tracks.filter(track => track.frozen).map(track => track.id))
    const items = operationClips(menuItem).filter(item => !frozenTrackIds.has(item.trackId))
    if (!items.length) {
      const owner = trackById(allItems[0].trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
      setMenu(null)
      return
    }
    // Reject cross-track ripple delete whenever ANY track is frozen so tempo/signature/chord/video
    // lanes never desynchronize from frozen tracks (fe-arrange-01, matches backend).
    if (frozenTrackIds.size > 0) {
      const frozenTrack = props.project.tracks.find(track => track.frozen)
      if (frozenTrack) setClipToolError(frozenTrackMessage(frozenTrack))
      setMenu(null)
      return
    }
    const skippedFrozen = allItems.find(item => frozenTrackIds.has(item.trackId))
    const ordered = [...items].sort((a, b) => a.clip.start_ticks - b.clip.start_ticks)
    const intervals: { start: number; end: number }[] = []
    for (const item of ordered) {
      const start = item.clip.start_ticks
      const end = item.clip.start_ticks + clipDuration(item.clip)
      const last = intervals[intervals.length - 1]
      if (last && start <= last.end) last.end = Math.max(last.end, end)
      else intervals.push({ start, end })
    }
    // Reject mid-video ripple delete upfront instead of silently truncating the post-range tail (DIFF-GAP-FE-03).
    const existingVideo = props.project.video_track?.clip
    if (existingVideo) {
      const vStart = existingVideo.start_ticks
      const vEnd = vStart + existingVideo.duration_ticks
      if (intervals.some(interval => vStart < interval.start && vEnd > interval.end)) {
        setClipToolError(t('Cannot ripple-delete inside the middle of a video clip because the video track supports only one continuous clip; trim or clear the video clip first.'))
        setMenu(null)
        return
      }
    }
    const rippleLanePoints = <T extends { ticks: number }>(lane: T[], start: number, end: number, ripple: number, keepZero = false) => {
      const shifted = lane
        .filter(point => (keepZero && point.ticks === 0) || point.ticks < start || point.ticks >= end)
        .map(point => (point.ticks >= end ? { ...point, ticks: Math.max(0, point.ticks - ripple) } : point))
        .sort((a, b) => a.ticks - b.ticks)
      const deduped: T[] = []
      for (const point of shifted) {
        if (deduped.length && deduped[deduped.length - 1].ticks === point.ticks) deduped[deduped.length - 1] = point
        else deduped.push(point)
      }
      lane.splice(0, lane.length, ...deduped)
    }
    const selectedIds = new Set(items.map(item => item.clipId))
    props.updateProject(project => {
      for (const track of project.tracks) {
        if (track.frozen) continue
        track.clips = track.clips.filter(candidate => !selectedIds.has(candidate.id))
      }
      for (const interval of [...intervals].reverse()) {
        const ripple = interval.end - interval.start
        if (!frozenTrackIds.size) {
          if (Array.isArray(project.tempo_map)) {
            rippleLanePoints(project.tempo_map, interval.start, interval.end, ripple, true)
          }
          if (project.chord_track?.clips?.length) {
            project.chord_track.clips = project.chord_track.clips.flatMap(cc => {
              const loops = Math.max(0, cc.loop_count || 0) + 1
              const cStart = cc.start_ticks
              const cEnd = cStart + cc.duration_ticks * loops
              if (cEnd <= interval.start) return [cc]
              if (cStart >= interval.end) return [{ ...cc, start_ticks: Math.max(0, cStart - ripple) }]
              if (cStart >= interval.start && cEnd <= interval.end) return []
              const nextStart = cStart >= interval.start ? interval.start : cStart
              const nextEnd = cEnd >= interval.end ? cEnd - ripple : interval.start
              if (nextEnd <= nextStart) return []
              const nextChords = []
              for (let r = 0; r < loops; r += 1) {
                for (const ev of cc.chords || []) {
                  const absStart = cStart + r * cc.duration_ticks + ev.start_ticks
                  const absEnd = absStart + ev.duration_ticks
                  const id = r === 0 ? ev.id : `chord_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`
                  if (absEnd <= interval.start) {
                    nextChords.push({ ...ev, id, start_ticks: absStart - nextStart })
                  } else if (absStart >= interval.end) {
                    nextChords.push({ ...ev, id, start_ticks: Math.max(0, absStart - ripple - nextStart) })
                  } else if (absStart >= interval.start && absEnd <= interval.end) {
                    continue
                  } else {
                    const evStart = absStart >= interval.start ? interval.start : absStart
                    const evEnd = absEnd >= interval.end ? absEnd - ripple : interval.start
                    if (evEnd > evStart) {
                      nextChords.push({ ...ev, id, start_ticks: Math.max(0, evStart - nextStart), duration_ticks: Math.max(1, evEnd - evStart) })
                    }
                  }
                }
              }
              if (!nextChords.length) return []
              nextChords.sort((a, b) => a.start_ticks - b.start_ticks)
              return [{ ...cc, start_ticks: nextStart, duration_ticks: Math.max(1, nextEnd - nextStart), loop_count: 0, chords: nextChords }]
            }).sort((a, b) => a.start_ticks - b.start_ticks)
          }
          if (project.video_track?.clip) {
            const vClip = project.video_track.clip
            const vStart = vClip.start_ticks
            const vEnd = vStart + vClip.duration_ticks
            if (vEnd <= interval.start) {
              // unchanged
            } else if (vStart >= interval.end) {
              vClip.start_ticks = Math.max(0, vStart - ripple)
            } else if (vStart >= interval.start && vEnd <= interval.end) {
              project.video_track.clip = null
            } else if (vStart < interval.start && vEnd > interval.end) {
              vClip.duration_ticks = Math.max(1, interval.start - vStart)
              vClip.fade_out_ticks = 0
              vClip.fade_out_ms = 0
            } else if (vStart < interval.start) {
              vClip.duration_ticks = Math.max(1, interval.start - vStart)
              vClip.fade_out_ticks = 0
              vClip.fade_out_ms = 0
            } else {
              vClip.offset_ticks = Math.max(0, vClip.offset_ticks || 0) + (interval.end - vStart)
              vClip.start_ticks = interval.start
              vClip.duration_ticks = Math.max(1, vEnd - interval.end)
              vClip.fade_in_ticks = 0
              vClip.fade_in_ms = 0
            }
            if (project.video_track.clip) {
              const vc = project.video_track.clip
              vc.fade_in_ticks = Math.min(Math.max(0, vc.fade_in_ticks || 0), vc.duration_ticks)
              vc.fade_out_ticks = Math.min(Math.max(0, vc.fade_out_ticks || 0), Math.max(0, vc.duration_ticks - vc.fade_in_ticks))
              const maxFadeMs = Math.max(0, Math.floor(tickDurationSeconds(project, vc.start_ticks, vc.duration_ticks) * 1000))
              vc.fade_in_ms = Math.min(Math.max(0, vc.fade_in_ms || 0), maxFadeMs)
              vc.fade_out_ms = Math.min(Math.max(0, vc.fade_out_ms || 0), Math.max(0, maxFadeMs - vc.fade_in_ms))
            }
          }
          if (project.signature_map?.length) {
            const baseSig = project.time_signature || { numerator: 4, denominator: 4 }
            const origEntries: { tick: number; numerator: number; denominator: number }[] = [
              { tick: 0, numerator: baseSig.numerator, denominator: baseSig.denominator },
              ...project.signature_map
                .filter(pt => pt.bar > 0)
                .sort((a, b) => a.bar - b.bar)
                .map(pt => ({ tick: ticksForBar(project, pt.bar), numerator: pt.numerator, denominator: pt.denominator })),
            ]
            const sigAtOrigTick = (tick: number) => {
              let active = origEntries[0]
              for (const entry of origEntries) {
                if (entry.tick <= tick) active = entry
                else break
              }
              return active
            }
            const targetEvents = new Map<number, { numerator: number; denominator: number }>()
            for (const entry of origEntries) {
              if (entry.tick < interval.start) {
                targetEvents.set(entry.tick, { numerator: entry.numerator, denominator: entry.denominator })
              }
            }
            const endActive = sigAtOrigTick(interval.end)
            targetEvents.set(interval.start, { numerator: endActive.numerator, denominator: endActive.denominator })
            for (const entry of origEntries) {
              if (entry.tick >= interval.end) {
                targetEvents.set(Math.max(0, entry.tick - ripple), { numerator: entry.numerator, denominator: entry.denominator })
              }
            }
            const sortedTicks = [...targetEvents.keys()].sort((a, b) => a - b)
            const nextBase = targetEvents.get(0) || baseSig
            project.time_signature = { numerator: nextBase.numerator, denominator: nextBase.denominator }
            const nextSigMap: { bar: number; numerator: number; denominator: number }[] = []
            for (const t of sortedTicks) {
              if (t <= 0) continue
              const sig = targetEvents.get(t)!
              const tempProj = { ...project, signature_map: nextSigMap }
              const bar = Math.max(1, barForTick(tempProj, t))
              const prevSig = nextSigMap.length ? nextSigMap[nextSigMap.length - 1] : nextBase
              if (prevSig.numerator === sig.numerator && prevSig.denominator === sig.denominator) continue
              const existingIdx = nextSigMap.findIndex(item => item.bar === bar)
              if (existingIdx >= 0) {
                const prevBeforeExisting = existingIdx > 0 ? nextSigMap[existingIdx - 1] : nextBase
                if (prevBeforeExisting.numerator === sig.numerator && prevBeforeExisting.denominator === sig.denominator) {
                  nextSigMap.splice(existingIdx, 1)
                } else {
                  nextSigMap[existingIdx] = { bar, ...sig }
                }
              } else nextSigMap.push({ bar, ...sig })
              nextSigMap.sort((a, b) => a.bar - b.bar)
            }
            project.signature_map = nextSigMap
          }
        }
        for (const track of project.tracks) {
          if (track.frozen) continue
          track.clips = track.clips
            .flatMap(clip => cutAudioClipRangeLocal(clip, interval.start, interval.end))
            .map(later => (later.start_ticks >= interval.end ? { ...later, start_ticks: Math.max(0, later.start_ticks - ripple) } : later))
          if (track.midi_clips) {
            track.midi_clips = track.midi_clips
              .flatMap(clip => cutMidiClipRangeLocal(clip, interval.start, interval.end))
              .map(later => (later.start_ticks >= interval.end ? { ...later, start_ticks: Math.max(0, later.start_ticks - ripple) } : later))
          }
          track.notes = track.notes.flatMap(note => {
            const nEnd = note.start_ticks + note.duration_ticks
            if (nEnd <= interval.start) return [note]
            if (note.start_ticks >= interval.end) return [{ ...note, start_ticks: Math.max(0, note.start_ticks - ripple) }]
            if (note.start_ticks >= interval.start && nEnd <= interval.end) return []
            const noteStartSec = ticksToSeconds(project, note.start_ticks)
            const cutStartMs = Math.max(0, (ticksToSeconds(project, interval.start) - noteStartSec) * 1000)
            const cutEndMs = Math.max(cutStartMs, (ticksToSeconds(project, interval.end) - noteStartSec) * 1000)
            const cutDurMs = Math.max(0, cutEndMs - cutStartMs)
            // Preserve phoneme timings and pitch_curve slices instead of wiping them on ripple cut (DIFF-GAP-FE-04).
            if (note.start_ticks < interval.start && nEnd > interval.end) {
              const nextDurTicks = Math.max(1, nEnd - note.start_ticks - ripple)
              const nextPhonemes = Array.isArray(note.phonemes)
                ? note.phonemes
                    .filter(ph => ph.start_ms + ph.duration_ms <= cutStartMs || ph.start_ms >= cutEndMs)
                    .map(ph => ph.start_ms >= cutEndMs ? { ...ph, start_ms: Math.max(0, ph.start_ms - cutDurMs) } : { ...ph })
                : note.phonemes
              const nextPitchCurve = Array.isArray(note.pitch_curve)
                ? note.pitch_curve
                    .filter(pt => pt.offset_ms <= cutStartMs || pt.offset_ms >= cutEndMs)
                    .map(pt => pt.offset_ms >= cutEndMs ? { ...pt, offset_ms: Math.max(0, pt.offset_ms - cutDurMs) } : { ...pt })
                : note.pitch_curve
              return [{
                ...note,
                duration_ticks: nextDurTicks,
                phonemes: nextPhonemes,
                pitch_curve: nextPitchCurve,
              }]
            }
            if (note.start_ticks < interval.start) {
              const newDurTicks = Math.max(1, interval.start - note.start_ticks)
              const newDurMs = cutStartMs
              const nextPhonemes = Array.isArray(note.phonemes)
                ? note.phonemes
                    .filter(ph => ph.start_ms < newDurMs)
                    .map(ph => ({ ...ph, duration_ms: Math.max(5, Math.min(ph.duration_ms, newDurMs - ph.start_ms)) }))
                : note.phonemes
              return [{
                ...note,
                duration_ticks: newDurTicks,
                phonemes: nextPhonemes,
                pitch_curve: Array.isArray(note.pitch_curve)
                  ? note.pitch_curve.filter(pt => pt.offset_ms <= newDurMs)
                  : note.pitch_curve,
              }]
            }
            const nextPhonemes = Array.isArray(note.phonemes)
              ? note.phonemes
                  .filter(ph => ph.start_ms + ph.duration_ms > cutEndMs)
                  .map(ph => {
                    const shiftedStart = Math.max(0, ph.start_ms - cutEndMs)
                    const shiftedEnd = Math.max(shiftedStart + 5, ph.start_ms + ph.duration_ms - cutEndMs)
                    return { ...ph, start_ms: shiftedStart, duration_ms: Math.max(5, shiftedEnd - shiftedStart) }
                  })
              : note.phonemes
            const nextPitchCurve = Array.isArray(note.pitch_curve)
              ? note.pitch_curve
                  .filter(pt => pt.offset_ms >= cutEndMs)
                  .map(pt => ({ ...pt, offset_ms: Math.max(0, pt.offset_ms - cutEndMs) }))
              : note.pitch_curve
            return [{
              ...note,
              start_ticks: interval.start,
              duration_ticks: Math.max(1, nEnd - interval.end),
              phonemes: nextPhonemes,
              pitch_curve: nextPitchCurve,
            }]
          })
          if (track.vocal_clips) {
            const sampleEnvelopePoint = <T extends { ticks: number; value: number; curve?: string; absolute_pitch?: number | null; voiced?: boolean | null }>(lane: T[], ticks: number): T | null => {
              if (!lane.length) return null
              const ordered = [...lane].sort((a, b) => a.ticks - b.ticks)
              if (ticks < ordered[0].ticks) return { ...ordered[0], ticks }
              if (ticks === ordered[0].ticks) return { ...ordered[0] }
              if (ticks > ordered[ordered.length - 1].ticks) return { ...ordered[ordered.length - 1], ticks }
              if (ticks === ordered[ordered.length - 1].ticks) return { ...ordered[ordered.length - 1] }
              for (let i = 0; i < ordered.length - 1; i += 1) {
                const left = ordered[i]
                const right = ordered[i + 1]
                if (left.ticks <= ticks && ticks <= right.ticks) {
                  if (ticks === left.ticks) return { ...left }
                  if (ticks === right.ticks) return { ...right }
                  if (left.curve === 'step') return { ...left, ticks }
                  const ratio = (ticks - left.ticks) / Math.max(1, right.ticks - left.ticks)
                  const value = left.value + (right.value - left.value) * ratio
                  const absPitch = left.absolute_pitch != null && right.absolute_pitch != null
                    ? left.absolute_pitch + (right.absolute_pitch - left.absolute_pitch) * ratio
                    : (left.absolute_pitch ?? right.absolute_pitch ?? null)
                  const voiced = left.voiced === right.voiced
                    ? left.voiced
                    : (left.voiced != null ? left.voiced : right.voiced)
                  return { ...left, ticks, value, absolute_pitch: absPitch, voiced }
                }
              }
              return null
            }
            const splitClipIdMap = new Map<string, string>()
            track.vocal_clips = track.vocal_clips.flatMap(vocalClip => {
              const cStart = vocalClip.start_ticks
              const cEnd = cStart + vocalClip.duration_ticks
              if (cEnd <= interval.start) return [vocalClip]
              if (cStart >= interval.start && cEnd <= interval.end) return []
              if (cStart < interval.start && cEnd > interval.end) {
                const right = JSON.parse(JSON.stringify(vocalClip)) as typeof vocalClip
                right.id = `vocalclip_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
                splitClipIdMap.set(vocalClip.id, right.id)
                vocalClip.duration_ticks = Math.max(1, interval.start - cStart)
                right.start_ticks = interval.start
                right.duration_ticks = Math.max(1, cEnd - interval.end)
                vocalClip.render_path = null
                vocalClip.render_revision = 0
                vocalClip.render_fingerprint = null
                vocalClip.render_preroll_seconds = 0
                right.render_path = null
                right.render_revision = 0
                right.render_fingerprint = null
                right.render_preroll_seconds = 0
                const origAuto = (vocalClip.automation || {}) as Record<string, any[]>
                const leftAuto = (vocalClip.automation || {}) as Record<string, any[]>
                const rightAuto = (right.automation || {}) as Record<string, any[]>
                for (const key of Object.keys(origAuto)) {
                  const lane = origAuto[key]
                  if (!Array.isArray(lane)) continue
                  const hasBefore = lane.some(pt => pt.ticks < interval.start)
                  const hasInside = lane.some(pt => pt.ticks >= interval.start && pt.ticks < interval.end)
                  const hasAfter = lane.some(pt => pt.ticks >= interval.end)
                  const leftPt = hasBefore && (hasInside || hasAfter) ? sampleEnvelopePoint(lane, interval.start) : null
                  const rightPt = hasAfter && (hasBefore || hasInside) ? sampleEnvelopePoint(lane, interval.end) : null
                  const leftPoints = lane.filter(pt => pt.ticks < interval.start).map(pt => ({ ...pt }))
                  if (leftPt && !leftPoints.some(pt => pt.ticks === interval.start)) leftPoints.push({ ...leftPt, ticks: interval.start })
                  const rightPoints = lane.filter(pt => pt.ticks >= interval.end).map(pt => ({ ...pt, ticks: Math.max(0, pt.ticks - ripple) }))
                  if (rightPt && !rightPoints.some(pt => pt.ticks === interval.start)) rightPoints.push({ ...rightPt, ticks: interval.start })
                  leftAuto[key] = leftPoints.sort((a, b) => a.ticks - b.ticks)
                  rightAuto[key] = rightPoints.sort((a, b) => a.ticks - b.ticks)
                }
                return [vocalClip, right]
              }
              const nextStart = cStart >= interval.end ? Math.max(0, cStart - ripple) : cStart >= interval.start ? interval.start : cStart
              const nextEnd = cEnd >= interval.end ? cEnd - ripple : interval.start
              if (nextEnd <= nextStart) return []
              vocalClip.start_ticks = nextStart
              vocalClip.duration_ticks = Math.max(1, nextEnd - nextStart)
              if (cStart < interval.end && cEnd > interval.start) {
                vocalClip.render_path = null
                vocalClip.render_revision = 0
                vocalClip.render_fingerprint = null
                vocalClip.render_preroll_seconds = 0
              }
              for (const lane of Object.values(vocalClip.automation || {})) {
                if (Array.isArray(lane)) rippleLanePoints(lane, interval.start, interval.end, ripple)
              }
              return [vocalClip]
            })
            if (splitClipIdMap.size > 0) {
              for (const note of track.notes) {
                if (note.clip_id && splitClipIdMap.has(note.clip_id) && note.start_ticks >= interval.start) {
                  note.clip_id = splitClipIdMap.get(note.clip_id)
                }
              }
            }
          }
          track.breaths = track.breaths.flatMap(breath => {
            const bEnd = breath.start_ticks + (breath.duration_ticks || 0)
            if (breath.start_ticks >= interval.end) return [{ ...breath, start_ticks: Math.max(0, breath.start_ticks - ripple) }]
            if (bEnd <= interval.start) return [breath]
            return []
          })
          for (const lane of Object.values(track.automation)) {
            if (Array.isArray(lane)) rippleLanePoints(lane, interval.start, interval.end, ripple)
          }
          track.clips.sort((a, b) => a.start_ticks - b.start_ticks)
          if (track.midi_clips) track.midi_clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
          if (track.vocal_clips) track.vocal_clips.sort((a, b) => a.start_ticks - b.start_ticks || a.id.localeCompare(b.id))
          track.notes.sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
        }
      }
    }, false)
    if (skippedFrozen) {
      const owner = trackById(skippedFrozen.trackId)
      if (owner) setClipToolError(frozenTrackMessage(owner))
    }
    setSelectedClips(current => current.filter(sel => !items.some(item => item.trackId === sel.trackId && item.clipId === sel.clipId)))
    setMenu(null)
  }


  async function rippleDeleteSelectedTimeRange() {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const startTicks = secondsToTicks(props.project, props.repaintRange.start)
    const endTicks = secondsToTicks(props.project, props.repaintRange.end)
    if (endTicks <= startTicks) return
    const frozenTrack = props.project.tracks.find(track => track.frozen)
    if (frozenTrack) {
      setClipToolError(frozenTrackMessage(frozenTrack))
      setMenu(null)
      return
    }
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      await api.rippleDeleteRange(targetProjectId, startTicks, endTicks)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const updated = await api.getProject(targetProjectId)
      commitAsyncServerMutation(targetProjectId, undoBase, project => {
        project.tracks = updated.tracks
        project.tempo_map = updated.tempo_map
        project.chord_track = updated.chord_track
        project.video_track = updated.video_track
        project.time_signature = updated.time_signature
        project.signature_map = updated.signature_map
      }, epoch)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    } finally {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setMenu(null)
    }
  }

  function inspectFrozenSource(menuItem: { trackId: string; ticks?: number }) {
    const track = props.project.tracks.find(item => item.id === menuItem.trackId)
    if (!track?.frozen) return
    if (track.type === 'midi' || track.type === 'ai_instrument') {
      const clips = [...(track.midi_clips || [])].sort((a, b) => a.start_ticks - b.start_ticks)
      const ticks = menuItem.ticks ?? 0
      const clip = clips.find(item => ticks >= item.start_ticks && ticks < item.start_ticks + item.duration_ticks) || clips[0]
      if (!clip) return
      setClipEditorTarget(null)
      selectMidiClipExclusive(track.id, clip.id)
      props.onSelect(track.id)
      props.onOpenEditor?.()
      setMenu(null)
      return
    }
    if (track.type === 'vocal') {
      const clips = [...(track.vocal_clips || [])].sort((a, b) => a.start_ticks - b.start_ticks)
      const ticks = menuItem.ticks ?? 0
      const clip = clips.find(item => ticks >= item.start_ticks && ticks < item.start_ticks + item.duration_ticks) || clips[0]
      if (!clip) return
      setClipEditorTarget(null)
      selectVocalClipExclusive(track.id, clip.id)
      props.onSelect(track.id)
      props.onOpenEditor?.()
      setMenu(null)
    }
  }

  async function bounceClipInPlace(menuItem: { trackId: string; clipId?: string | null; vocalClipId?: string | null; midiClipId?: string | null }, destination: 'replace' | 'new_track') {
    const clipId = menuItem.clipId || menuItem.vocalClipId || menuItem.midiClipId || null
    if (!clipId || !props.onBounceInPlace) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    const seq = ++bounceSeqRef.current
    setClipToolError('')
    setClipToolNotice('')
    setClipProcessing(`bounce-${destination}`)
    try {
      await props.onBounceInPlace(menuItem.trackId, clipId, destination)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch || bounceSeqRef.current !== seq) return
      setClipToolNotice(destination === 'replace' ? t('Bounced clip in place to editable PCM audio') : t('Bounced clip to a new audio track'))
      setMenu(null)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch && bounceSeqRef.current === seq) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch && bounceSeqRef.current === seq) setClipProcessing('')
    }
  }

  async function handoffClipToDaw(menuItem: { trackId: string; clipId?: string | null; vocalClipId?: string | null; midiClipId?: string | null }, kind: 'audio' | 'vocal' | 'midi') {
    const clipId = kind === 'vocal' ? menuItem.vocalClipId : kind === 'midi' ? menuItem.midiClipId : menuItem.clipId
    if (!clipId) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    setClipToolNotice('')
    setClipProcessing(`handoff-${kind}`)
    try {
      const result = await api.prepareHandoffClip(targetProjectId, menuItem.trackId, kind, clipId)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      setClipToolNotice(t('Handoff clip written atomically: {name}', { name: result.files.find(file => file.role === 'primary')?.file_name || result.primary_path.split(/[\\/]/).pop() || result.primary_path }))
      setMenu(null)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
  }

  async function consolidateClips(menuItem: { trackId: string; clipId: string | null }) {
    const items = operationClips(menuItem)
    setClipToolError('')
    setClipToolNotice('')
    if (!items.length) return
    const frozenOwner = items.map(item => trackById(item.trackId)).find(track => Boolean(track?.frozen))
    if (frozenOwner) {
      setClipToolError(frozenTrackMessage(frozenOwner))
      setMenu(null)
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipProcessing('consolidate')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.consolidateProjectClips(targetProjectId, items.map(item => item.clip.id))
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        for (const row of result.results || []) {
          const index = project.tracks.findIndex(item => item.id === row.track.id)
          if (index >= 0) project.tracks[index] = row.track
        }
      }, epoch)) return
      setSelectedClips((result.results || []).map(row => ({ trackId: row.track.id, clipId: row.clip.id })))
      setClipToolNotice(items.length === 1 ? t('Consolidated 1 clip into real PCM audio') : t('Consolidated {count} clips into real PCM audio', { count: items.length }))
      setMenu(null)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
  }

  const isTrackFrozen = (trackId: string) => Boolean(props.project.tracks.find(item => item.id === trackId)?.frozen)

  async function processClip(menuItem: { trackId: string; clipId: string }, operation: string, options: { pitchSemitones?: number; formantSemitones?: number; tempoFactor?: number } = {}) {
    if (isTrackFrozen(menuItem.trackId)) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    setClipToolNotice('')
    setClipProcessing(operation)
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.processClip(targetProjectId, menuItem.trackId, menuItem.clipId, {
        operation,
        pitch_semitones: options.pitchSemitones || 0,
        formant_semitones: options.formantSemitones || 0,
        tempo_factor: options.tempoFactor,
      })
      commitAsyncServerMutation(targetProjectId, undoBase, project => {
        const track = project.tracks.find(item => item.id === menuItem.trackId)
        const index = track?.clips.findIndex(item => item.id === menuItem.clipId) ?? -1
        if (track && index >= 0) track.clips[index] = result.clip
      }, epoch)
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
  }


  async function applyWarp(targetItem: { trackId: string; clipId: string }, payload: { enabled?: boolean; markers?: WarpMarker[]; reset?: boolean; sync_project?: boolean; mode?: string; set_clip_start?: number; slide?: number }, label = 'warp') {
    if (isTrackFrozen(targetItem.trackId)) return
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    setClipToolNotice('')
    setClipProcessing(label)
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.warpClip(targetProjectId, targetItem.trackId, targetItem.clipId, payload)
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        const track = project.tracks.find(item => item.id === targetItem.trackId)
        const index = track?.clips.findIndex(item => item.id === targetItem.clipId) ?? -1
        if (track && index >= 0) track.clips[index] = result.clip
      }, epoch)) return
      if (payload.enabled === false) setClipToolNotice(t('Warp disabled; original unwarped media restored and markers preserved'))
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipProcessing('')
        setWarpDragPreview(null)
      }
    }
  }

  function elementPositionRatio(element: HTMLElement, clientX: number): number {
    const rect = element.getBoundingClientRect()
    const left = rect.left + element.clientLeft
    return Math.max(0, Math.min(1, (clientX - left) / Math.max(1, element.clientWidth)))
  }

  function clipEditorBounds(clip: AudioClip, totalSeconds: number): { start: number; span: number; zoom: number } {
    const stored = clipEditorViews[clip.id] || { start: 0, zoom: 1 }
    const zoom = Math.max(1, Math.min(64, stored.zoom || 1))
    const span = Math.max(0.001, totalSeconds / zoom)
    const start = Math.max(0, Math.min(Math.max(0, totalSeconds - span), stored.start || 0))
    return { start, span, zoom }
  }

  function updateClipEditorView(clip: AudioClip, totalSeconds: number, start: number, zoom: number) {
    const nextZoom = Math.max(1, Math.min(64, zoom))
    const span = Math.max(0.001, totalSeconds / nextZoom)
    const nextStart = Math.max(0, Math.min(Math.max(0, totalSeconds - span), start))
    setClipEditorViews(current => ({ ...current, [clip.id]: { start: nextStart, zoom: nextZoom } }))
  }

  function zoomClipEditorAt(clip: AudioClip, totalSeconds: number, ratio: number, factor: number) {
    const bounds = clipEditorBounds(clip, totalSeconds)
    const anchor = bounds.start + ratio * bounds.span
    const zoom = Math.max(1, Math.min(64, bounds.zoom * factor))
    const span = totalSeconds / zoom
    updateClipEditorView(clip, totalSeconds, anchor - ratio * span, zoom)
  }

  function clipEditorWheel(event: React.WheelEvent, clip: AudioClip, totalSeconds: number) {
    if (!event.ctrlKey && !event.metaKey) return
    const ratio = elementPositionRatio(event.currentTarget as HTMLElement, event.clientX)
    zoomClipEditorAt(clip, totalSeconds, ratio, Math.exp(-event.deltaY * 0.002))
  }

  function beginClipEditorRulerDrag(event: React.PointerEvent, clip: AudioClip, totalSeconds: number) {
    setWarpMarkerSelection(null)
    if (event.button !== 0) return
    event.preventDefault()
    const element = event.currentTarget as HTMLElement
    const initial = clipEditorBounds(clip, totalSeconds)
    const initialX = event.clientX
    const initialY = event.clientY
    const move = (native: PointerEvent) => {
      const dx = native.clientX - initialX
      const dy = native.clientY - initialY
      if (Math.abs(dy) > Math.abs(dx) && Math.abs(dy) > 2) {
        const center = initial.start + initial.span / 2
        const zoom = Math.max(1, Math.min(64, initial.zoom * Math.exp(-dy * 0.012)))
        updateClipEditorView(clip, totalSeconds, center - totalSeconds / zoom / 2, zoom)
      } else {
        updateClipEditorView(clip, totalSeconds, initial.start - (dx / Math.max(1, element.clientWidth)) * initial.span, initial.zoom)
      }
    }
    registerWindowPointerDrag(move, () => {})
  }

  function beginClipEditorMiddlePan(event: React.PointerEvent, clip: AudioClip, totalSeconds: number) {
    if (event.button !== 1) return
    event.preventDefault()
    event.stopPropagation()
    const element = event.currentTarget as HTMLElement
    const initial = clipEditorBounds(clip, totalSeconds)
    const initialX = event.clientX
    const move = (native: PointerEvent) => updateClipEditorView(clip, totalSeconds, initial.start - ((native.clientX - initialX) / Math.max(1, element.clientWidth)) * initial.span, initial.zoom)
    registerWindowPointerDrag(move, () => {}, undefined, 1)
  }

  function outputCropOffsetTicks(clip: AudioClip): number {
    const snapshot = clip.warp_source as { path?: string; offset_ticks?: number } | undefined
    if (clip.warp_active && snapshot && clip.path === snapshot.path) return (clip.offset_ticks || 0) - ((snapshot.offset_ticks as number | undefined) || 0)
    return clip.offset_ticks || 0
  }

  function clipUsesUnwarpedWarpSource(clip: AudioClip): boolean {
    return Boolean(clip.warp_active && clip.warp_source && clip.path === (clip.warp_source as { path?: string }).path)
  }

  function unwarpedWarpOutputGraphEndSeconds(clip: AudioClip, visibleSeconds: number): number {
    const activeChain = (clip.warp_markers || []).length >= 2 ? warpMarkersFor(clip, visibleSeconds) : []
    return activeChain.length ? activeChain[activeChain.length - 1].target_seconds : warpInputSeconds(clip, visibleSeconds)
  }

  function arrangementClipDragGeometry(clip: AudioClip): { outputOffset: number; outputGraphEndTicks?: number } {
    const outputOffset = outputCropOffsetTicks(clip)
    const visibleSeconds = tickDurationSeconds(props.project, clip.start_ticks, clipDuration(clip))
    return {
      outputOffset,
      outputGraphEndTicks: clipUsesUnwarpedWarpSource(clip)
        ? Math.round(secondsToTicksFrom(props.project, clip.start_ticks - outputOffset, Math.max(0.02, unwarpedWarpOutputGraphEndSeconds(clip, visibleSeconds))))
        : undefined,
    }
  }

  function unwarpedWarpSourceOffsetSeconds(clip: AudioClip): number {
    const snapshot = clip.warp_source as { path?: string; offset_ticks?: number; source_offset_seconds?: number } | undefined
    if (!clip.warp_active || !snapshot || clip.path !== snapshot.path) return 0
    if (typeof snapshot.source_offset_seconds === 'number' && Number.isFinite(snapshot.source_offset_seconds)) return Math.max(0, snapshot.source_offset_seconds)
    const sourceOffsetTicks = Math.max(0, (snapshot.offset_ticks as number | undefined) || 0)
    if (!sourceOffsetTicks) return 0
    return Math.max(0, secondsBetweenTicks(props.project, clip.start_ticks - sourceOffsetTicks, clip.start_ticks))
  }

  function warpEditorTimeToTarget(clip: AudioClip, editorTime: number): number {
    return editorTime - unwarpedWarpSourceOffsetSeconds(clip)
  }

  function warpTargetToEditorTime(clip: AudioClip, targetTime: number): number {
    return targetTime + unwarpedWarpSourceOffsetSeconds(clip)
  }

  function warpInputSeconds(clip: AudioClip, outputSeconds: number): number {
    const frozenVisibleSeconds = clip.warp_source?.visible_seconds as number | undefined
    if (clip.warp_active && frozenVisibleSeconds) return frozenVisibleSeconds
    const sourceDurationTicks = clip.warp_source?.duration_ticks as number | undefined
    return clip.warp_active && sourceDurationTicks ? tickDurationSeconds(props.project, clip.start_ticks, sourceDurationTicks) : outputSeconds
  }

  function activeWarpChain(markers: WarpMarker[], inputSeconds: number): WarpMarker[] {
    const ordered = markers.map(item => ({ ...item })).sort((a, b) => a.source_seconds - b.source_seconds)
    const tolerance = 0.0005
    const startIndex = ordered.findIndex(item => Math.abs(item.source_seconds) <= tolerance && Math.abs(item.target_seconds) <= tolerance)
    const endIndex = ordered.findIndex(item => Math.abs(item.source_seconds - inputSeconds) <= tolerance)
    if (startIndex >= 0 && endIndex > startIndex) return ordered.slice(startIndex, endIndex + 1)
    return ordered
  }

  function warpMarkersFor(clip: AudioClip, visibleSeconds: number): WarpMarker[] {
    const existing = clip.warp_markers || []
    const inputSeconds = warpInputSeconds(clip, visibleSeconds)
    if (existing.length >= 2) return activeWarpChain(existing, inputSeconds)
    return [
      { id: `warp-start-${clip.id}`, source_seconds: 0, target_seconds: 0 },
      { id: `warp-end-${clip.id}`, source_seconds: inputSeconds, target_seconds: visibleSeconds },
    ]
  }

  function warpPayloadPreservingOutsideMarkers(clip: AudioClip, visibleSeconds: number, editedActive: WarpMarker[]): WarpMarker[] {
    const existing = clip.warp_markers || []
    if (!existing.length) return editedActive
    const activeIds = new Set(warpMarkersFor(clip, visibleSeconds).map(item => item.id))
    const outside = existing.filter(item => !activeIds.has(item.id)).map(item => ({ ...item }))
    return [...editedActive, ...outside].sort((a, b) => a.source_seconds - b.source_seconds)
  }

  function isSingleWarpMarkerChain(markers: WarpMarker[]): boolean {
    return markers.length === 2
  }

  function naturalWarpEndTarget(markers: WarpMarker[], inputSeconds: number): number {
    const constrained = [...markers].sort((a, b) => a.source_seconds - b.source_seconds)
      .filter(item => item.source_seconds >= -0.0005 && item.source_seconds <= inputSeconds - 0.0005)
    if (!constrained.length) return inputSeconds
    const last = constrained[constrained.length - 1]
    return last.target_seconds + inputSeconds - last.source_seconds
  }

  function isImplicitWarpEnd(markers: WarpMarker[], inputSeconds: number): boolean {
    const ordered = [...markers].sort((a, b) => a.source_seconds - b.source_seconds)
    const end = [...ordered].reverse().find(item => Math.abs(item.source_seconds - inputSeconds) <= 0.0005)
    return Boolean(end && Math.abs(end.target_seconds - naturalWarpEndTarget(ordered, inputSeconds)) <= 0.0105)
  }

  function withNaturalWarpEnd(markers: WarpMarker[], inputSeconds: number): WarpMarker[] {
    const ordered = [...markers].sort((a, b) => a.source_seconds - b.source_seconds)
    let endIndex = -1
    for (let index = ordered.length - 1; index >= 0; index--) {
      if (Math.abs(ordered[index].source_seconds - inputSeconds) <= 0.0005) {
        endIndex = index
        break
      }
    }
    if (endIndex < 0) return ordered
    return ordered.map((item, index) => index === endIndex ? { ...item, target_seconds: naturalWarpEndTarget(ordered, inputSeconds) } : item)
  }

  function displayWarpTarget(clip: AudioClip, marker: WarpMarker, index: number, markerCount: number): number {
    if (index === 0 && markerCount === 2) return clip.warp_slide_seconds || 0
    if (typeof marker.target_ticks === 'number') {
      const graphOriginTicks = clip.start_ticks - outputCropOffsetTicks(clip)
      return ticksToSeconds(props.project, graphOriginTicks + marker.target_ticks) - ticksToSeconds(props.project, graphOriginTicks)
    }
    return marker.target_seconds
  }

  function snapWarpTargetToProjectGrid(clip: AudioClip, targetSeconds: number, snappingDisabled: boolean): number {
    if (snappingDisabled) return targetSeconds
    const graphOriginTicks = clip.start_ticks - outputCropOffsetTicks(clip)
    const graphOriginSeconds = ticksToSeconds(props.project, graphOriginTicks)
    const absoluteTicks = secondsToTicks(props.project, graphOriginSeconds + targetSeconds)
    const snappedTicks = musicalSnapStep === null ? Math.max(0, Math.round(absoluteTicks)) : Math.max(0, Math.round((absoluteTicks + 0.000001) / musicalSnapStep) * musicalSnapStep)
    return ticksToSeconds(props.project, snappedTicks) - graphOriginSeconds
  }

  function selectWarpMarker(event: React.MouseEvent, clip: AudioClip, marker: WarpMarker, visibleSeconds: number) {
    event.preventDefault()
    event.stopPropagation()
    const ordered = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
    const index = ordered.findIndex(item => item.id === marker.id)
    if (index < 0) return
    setWarpMarkerSelection(previous => {
      const existing = previous?.clipId === clip.id ? previous : null
      if (event.ctrlKey || event.metaKey) {
        const ids = new Set(existing?.ids || [])
        if (ids.has(marker.id)) ids.delete(marker.id)
        else ids.add(marker.id)
        return { clipId: clip.id, ids: Array.from(ids), anchorId: marker.id }
      }
      if (event.shiftKey && existing?.anchorId) {
        const anchorIndex = ordered.findIndex(item => item.id === existing.anchorId)
        if (anchorIndex >= 0) {
          const [from, to] = anchorIndex <= index ? [anchorIndex, index] : [index, anchorIndex]
          return { clipId: clip.id, ids: ordered.slice(from, to + 1).map(item => item.id), anchorId: existing.anchorId }
        }
      }
      return { clipId: clip.id, ids: [marker.id], anchorId: marker.id }
    })
  }

  function deleteSelectedWarpMarkers(targetItem: { trackId: string; clipId: string }, clip: AudioClip, visibleSeconds: number) {
    if (isTrackFrozen(targetItem.trackId) || !warpMarkerSelection || warpMarkerSelection.clipId !== clip.id || !warpMarkerSelection.ids.length) return
    const markers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
    const selected = new Set(warpMarkerSelection.ids)
    const removable = new Set(markers.filter((item, index) => index > 0 && index < markers.length - 1 && selected.has(item.id)).map(item => item.id))
    if (!removable.size) return
    const next = markers.filter(item => !removable.has(item.id))
    setWarpMarkerSelection({ clipId: clip.id, ids: warpMarkerSelection.ids.filter(id => !removable.has(id)) })
    void applyWarp(targetItem, { markers: warpPayloadPreservingOutsideMarkers(clip, visibleSeconds, next) }, 'warp_render')
  }

  function inverseWarpTarget(targetAt: number, markers: WarpMarker[]): number {
    for (let index = 0; index < markers.length - 1; index++) {
      const left = markers[index]
      const right = markers[index + 1]
      if (targetAt >= left.target_seconds && targetAt <= right.target_seconds) {
        const span = right.target_seconds - left.target_seconds
        const ratioInSegment = span > 0 ? (targetAt - left.target_seconds) / span : 0
        return left.source_seconds + ratioInSegment * (right.source_seconds - left.source_seconds)
      }
    }
    return targetAt
  }

  function warpMapSource(sourceAt: number, markers: WarpMarker[]): number {
    for (let index = 0; index < markers.length - 1; index++) {
      const left = markers[index]
      const right = markers[index + 1]
      if (sourceAt >= left.source_seconds && sourceAt <= right.source_seconds) {
        const span = right.source_seconds - left.source_seconds
        const ratioInSegment = span > 0 ? (sourceAt - left.source_seconds) / span : 0
        return left.target_seconds + ratioInSegment * (right.target_seconds - left.target_seconds)
      }
    }
    return sourceAt
  }

  function unwarpedBeatSourceTimes(clip: AudioClip, inputSeconds: number): number[] {
    const frozenSourceOffset = clip.warp_source?.source_offset_seconds as number | undefined
    const sourceOffsetTicks = ((clip.warp_source?.offset_ticks as number | undefined) ?? (clip.offset_ticks || 0))
    const sourceOffset = typeof frozenSourceOffset === 'number' && Number.isFinite(frozenSourceOffset)
      ? Math.max(0, frozenSourceOffset)
      : Math.max(0, secondsBetweenTicks(props.project, clip.start_ticks - sourceOffsetTicks, clip.start_ticks))
    return (((clip.warp_source?.beat_times as number[] | undefined) || clip.beat_times || []) as number[])
      .map(time => time - sourceOffset)
      .filter(time => time >= 0 && time <= inputSeconds)
  }

  function insertWarpMarker(targetItem: { trackId: string; clipId: string }, clip: AudioClip, visibleSeconds: number, targetAt: number, sourceAt?: number) {
    if (isTrackFrozen(targetItem.trackId)) return
    const markers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
    const outputGraphEnd = markers.length ? markers[markers.length - 1].target_seconds : warpInputSeconds(clip, visibleSeconds)
    if (!Number.isFinite(targetAt) || targetAt < -0.0005 || targetAt > outputGraphEnd + 0.0005) return
    const source = sourceAt ?? inverseWarpTarget(targetAt, markers)
    if (markers.some(item => Math.abs(item.source_seconds - source) < 0.025)) return
    markers.push({ id: (crypto.randomUUID ? crypto.randomUUID() : `warp-${Date.now()}`), source_seconds: source, target_seconds: targetAt })
    markers.sort((a, b) => a.source_seconds - b.source_seconds)
    void applyWarp(targetItem, { markers: warpPayloadPreservingOutsideMarkers(clip, visibleSeconds, markers) }, 'warp_render')
  }

  function addWarpMarkerAt(event: React.MouseEvent, targetItem: { trackId: string; clipId: string }, clip: AudioClip, visibleSeconds: number, totalSeconds = visibleSeconds) {
    if (!clip.warp_active || isTrackFrozen(targetItem.trackId)) return
    event.preventDefault()
    event.stopPropagation()
    const ratio = elementPositionRatio(event.currentTarget as HTMLElement, event.clientX)
    const editorBounds = clipEditorBounds(clip, totalSeconds)
    insertWarpMarker(targetItem, clip, visibleSeconds, warpEditorTimeToTarget(clip, editorBounds.start + ratio * editorBounds.span))
  }

  function addSuggestedWarpMarker(targetItem: { trackId: string; clipId: string }, clip: AudioClip, visibleSeconds: number, sourceAt: number) {
    if (isTrackFrozen(targetItem.trackId)) return
    const markers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
    insertWarpMarker(targetItem, clip, visibleSeconds, warpMapSource(sourceAt, markers), sourceAt)
  }

  function openWarpContextMenu(event: React.MouseEvent, targetItem: { trackId: string; clipId: string }, clip: AudioClip, visibleSeconds: number, totalSeconds = visibleSeconds, marker?: WarpMarker) {
    if (!clip.warp_active || isTrackFrozen(targetItem.trackId)) return
    event.preventDefault()
    event.stopPropagation()
    const waveform = (event.currentTarget as HTMLElement).closest('.audio-clip-waveform') as HTMLElement | null
    if (!waveform) return
    const ratio = elementPositionRatio(waveform, event.clientX)
    const editorBounds = clipEditorBounds(clip, totalSeconds)
    setClipEditorMenu({
      x: event.clientX,
      y: event.clientY,
      trackId: targetItem.trackId,
      clipId: targetItem.clipId,
      targetSeconds: marker?.target_seconds ?? warpEditorTimeToTarget(clip, editorBounds.start + ratio * editorBounds.span),
      markerId: marker?.id,
    })
  }

  function beginWarpMarkerDrag(event: React.PointerEvent, targetItem: { trackId: string; clipId: string }, clip: AudioClip, marker: WarpMarker, visibleSeconds: number, totalSeconds = visibleSeconds) {
    if (event.button !== 0 || !clip.warp_active || isTrackFrozen(targetItem.trackId)) return
    const markers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
    const inputSeconds = warpInputSeconds(clip, visibleSeconds)
    const endIsImplicit = isImplicitWarpEnd(markers, inputSeconds)
    const endMarkerId = markers.length ? markers[markers.length - 1].id : ''
    const index = markers.findIndex(item => item.id === marker.id)
    const singleMarkerSlide = index === 0 && isSingleWarpMarkerChain(markers)
    if ((index <= 0 && !singleMarkerSlide) || index > markers.length - 1) return
    event.preventDefault()
    event.stopPropagation()
    const waveform = (event.currentTarget as HTMLElement).closest('.audio-clip-waveform') as HTMLElement | null
    if (!waveform) return
    const rect = waveform.getBoundingClientRect()
    const selectionIds = warpMarkerSelection?.clipId === clip.id && warpMarkerSelection.ids.includes(marker.id) ? warpMarkerSelection.ids : []
    const groupMarkers = singleMarkerSlide ? [] : markers.filter((item, itemIndex) => itemIndex > 0 && selectionIds.includes(item.id))
    const useGroupDrag = groupMarkers.length > 1
    const initialTargets = new Map(groupMarkers.map(item => [item.id, item.target_seconds]))
    let latest = singleMarkerSlide ? (clip.warp_slide_seconds || 0) : marker.target_seconds
    let latestTargets: Record<string, number> | undefined
    let dragging = false
    const targetProjectId = props.project.id
    const targetEpoch = projectEpochRef.current
    const initialClientX = event.clientX
    const update = (clientX: number, nativeEvent?: PointerEvent) => {
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== targetEpoch) return
      if (!dragging && Math.abs(clientX - initialClientX) < 3) return
      dragging = true
      const editorBounds = clipEditorBounds(clip, totalSeconds)
      const deltaSeconds = ((clientX - initialClientX) / Math.max(1, waveform?.clientWidth || rect.width)) * editorBounds.span
      const isEndMarker = index === markers.length - 1
      const lower = singleMarkerSlide ? -visibleSeconds * 0.95 : markers[index - 1].target_seconds + 0.021
      const freeTailDrag = endIsImplicit && index === markers.length - 2 && marker.id !== endMarkerId
      const upper = singleMarkerSlide ? visibleSeconds * 0.95 : (isEndMarker || freeTailDrag ? Math.max(visibleSeconds * 2, markers[markers.length - 1].source_seconds * 4, 20) : markers[index + 1].target_seconds - 0.021)
      const initialTarget = singleMarkerSlide ? (clip.warp_slide_seconds || 0) : marker.target_seconds
      const rawTarget = Math.max(lower, Math.min(upper, initialTarget + deltaSeconds))
      const snappedTarget = snapWarpTargetToProjectGrid(clip, rawTarget, Boolean(nativeEvent?.ctrlKey || nativeEvent?.metaKey))
      latest = Math.max(lower, Math.min(upper, snappedTarget))
      latestTargets = undefined
      if (useGroupDrag) {
        let minimumDelta = -Infinity
        let maximumDelta = Infinity
        for (const item of groupMarkers) {
          const itemIndex = markers.findIndex(candidate => candidate.id === item.id)
          if (itemIndex < 0) continue
          const initialItemTarget = initialTargets.get(item.id) || item.target_seconds
          let predecessor: WarpMarker | undefined
          for (let cursor = itemIndex - 1; cursor >= 0; cursor--) {
            if (!selectionIds.includes(markers[cursor].id)) { predecessor = markers[cursor]; break }
          }
          let successor: WarpMarker | undefined
          for (let cursor = itemIndex + 1; cursor < markers.length; cursor++) {
            if (!selectionIds.includes(markers[cursor].id)) { successor = markers[cursor]; break }
          }
          if (predecessor) minimumDelta = Math.max(minimumDelta, predecessor.target_seconds + 0.021 - initialItemTarget)
          const successorIsImplicitEnd = successor?.id === endMarkerId && endIsImplicit
          if (successor && !successorIsImplicitEnd && successor.id !== endMarkerId) maximumDelta = Math.min(maximumDelta, successor.target_seconds - 0.021 - initialItemTarget)
          if (successor && !successorIsImplicitEnd && successor.id === endMarkerId) maximumDelta = Math.min(maximumDelta, successor.target_seconds - 0.021 - initialItemTarget)
        }
        const desiredDelta = latest - initialTarget
        const groupDelta = Math.max(minimumDelta, Math.min(maximumDelta, desiredDelta))
        latest = initialTarget + groupDelta
        latestTargets = Object.fromEntries(groupMarkers.map(item => [item.id, (initialTargets.get(item.id) || item.target_seconds) + groupDelta]))
      }
      setWarpDragPreview({ clipId: clip.id, markerId: marker.id, targetSeconds: latest, targets: latestTargets })
    }
    const move = (native: PointerEvent) => update(native.clientX, native)
    const commit = () => {
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== targetEpoch) {
        setWarpDragPreview(null)
        return
      }
      const initialTarget = singleMarkerSlide ? (clip.warp_slide_seconds || 0) : marker.target_seconds
      if (!dragging || Math.abs(latest - initialTarget) < 0.001) {
        setWarpDragPreview(null)
        return
      }
      if (singleMarkerSlide) {
        void applyWarp(targetItem, { slide: latest }, 'warp_slide')
        return
      }
      let next = markers.map(item => {
        const groupTarget = latestTargets?.[item.id]
        return item.id === marker.id ? { ...item, target_seconds: latest } : (groupTarget !== undefined ? { ...item, target_seconds: groupTarget } : item)
      })
      if (endIsImplicit && marker.id !== endMarkerId && latestTargets?.[endMarkerId] === undefined) next = withNaturalWarpEnd(next, inputSeconds)
      void applyWarp(targetItem, { markers: warpPayloadPreservingOutsideMarkers(clip, visibleSeconds, next) }, 'warp_render')
    }
    registerWindowPointerDrag(move, commit, () => setWarpDragPreview(null))
  }

  function removeWarpMarker(targetItem: { trackId: string; clipId: string }, clip: AudioClip, marker: WarpMarker, visibleSeconds: number) {
    if (isTrackFrozen(targetItem.trackId)) return
    const markers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
    const index = markers.findIndex(item => item.id === marker.id)
    if (index <= 0 || index >= markers.length - 1) return
    void applyWarp(targetItem, { markers: warpPayloadPreservingOutsideMarkers(clip, visibleSeconds, markers.filter(item => item.id !== marker.id)) }, 'warp_render')
  }

  function deleteWarpMarker(event: React.MouseEvent, targetItem: { trackId: string; clipId: string }, clip: AudioClip, marker: WarpMarker, visibleSeconds: number) {
    event.preventDefault()
    event.stopPropagation()
    removeWarpMarker(targetItem, clip, marker, visibleSeconds)
  }

  function beginClipEditorTrimDrag(event: React.PointerEvent, targetItem: { trackId: string; clipId: string }, clip: AudioClip, edge: 'start' | 'end', editorTotalSeconds: number) {
    setWarpMarkerSelection(null)
    if (event.button !== 0 || isTrackFrozen(targetItem.trackId)) return
    event.preventDefault()
    event.stopPropagation()
    const ruler = (event.currentTarget as HTMLElement).closest('.audio-clip-ruler') as HTMLElement | null
    const waveform = waveforms[clip.path]
    if (!ruler) return
    const rect = ruler.getBoundingClientRect()
    const bounds = clipEditorBounds(clip, editorTotalSeconds)
    const originalStart = clip.start_ticks
    const originalDuration = clip.duration_ticks || 0
    const originalRawOffset = clip.offset_ticks || 0
    const originalFadeIn = clip.fade_in_ticks || 0
    const originalFadeOut = clip.fade_out_ticks || 0
    const originalOffset = clip.warp_active ? outputCropOffsetTicks(clip) : (clip.offset_ticks || 0)
    const unwarpedBaseOffset = clip.warp_active && clip.warp_source && clip.path === (clip.warp_source as { path?: string }).path ? (((clip.warp_source as { offset_ticks?: number }).offset_ticks as number | undefined) || 0) : 0
    const sourceOriginTicks = originalStart - originalOffset
    const originalOffsetSeconds = Math.max(0, secondsBetweenTicks(props.project, sourceOriginTicks, originalStart))
    const originalVisibleSeconds = Math.max(0.001, tickDurationSeconds(props.project, originalStart, originalDuration))
    const originalEndSeconds = originalOffsetSeconds + originalVisibleSeconds
    const initialEdgeSeconds = edge === 'start' ? originalOffsetSeconds : originalEndSeconds
    const usesUnwarpedWarpSource = clipUsesUnwarpedWarpSource(clip)
    const fallbackEndSeconds = Math.max(originalEndSeconds, editorTotalSeconds)
    const endTrimLimitSeconds = usesUnwarpedWarpSource
      ? Math.max(0.02, unwarpedWarpOutputGraphEndSeconds(clip, originalVisibleSeconds))
      : (waveform ? waveform.durationSeconds : fallbackEndSeconds)
    const targetProjectId = props.project.id
    const targetEpoch = projectEpochRef.current
    const initialClientX = event.clientX
    props.beginTransaction()
    const applyAt = (clientX: number) => {
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== targetEpoch) return
      const deltaSeconds = ((clientX - initialClientX) / Math.max(1, ruler.clientWidth)) * bounds.span
      const editorTime = initialEdgeSeconds + deltaSeconds
      props.updateProject(project => {
        const track = project.tracks.find(item => item.id === targetItem.trackId)
        const targetClip = track?.clips.find(item => item.id === targetItem.clipId)
        if (!targetClip) return
        const minimumTicks = Math.max(1, Math.round(secondsToTicksFrom(project, originalStart, 0.02)))
        if (edge === 'start') {
          const boundedTime = Math.max(0, Math.min(originalEndSeconds - 0.02, editorTime))
          const newOffset = Math.max(0, Math.round(secondsToTicksFrom(project, sourceOriginTicks, boundedTime)))
          const minDelta = -Math.min(originalOffset, originalStart)
          const delta = Math.max(minDelta, Math.min(originalDuration - minimumTicks, newOffset - originalOffset))
          targetClip.start_ticks = originalStart + delta
          targetClip.offset_ticks = unwarpedBaseOffset + originalOffset + delta
          targetClip.duration_ticks = originalDuration - delta
          clampClipFades(targetClip)
        } else {
          const boundedTime = Math.max(originalOffsetSeconds + 0.02, Math.min(endTrimLimitSeconds, editorTime))
          const visibleTarget = boundedTime - originalOffsetSeconds
          const maximumTicks = Math.max(minimumTicks, Math.round(secondsToTicksFrom(project, originalStart, Math.max(0.02, endTrimLimitSeconds - originalOffsetSeconds))))
          targetClip.duration_ticks = Math.max(minimumTicks, Math.min(maximumTicks, Math.round(secondsToTicksFrom(project, originalStart, visibleTarget))))
          clampClipFades(targetClip)
        }
      }, true, true)
    }
    let dragging = false
    const move = (native: PointerEvent) => {
      if (!dragging && Math.abs(native.clientX - initialClientX) < 3) return
      dragging = true
      applyAt(native.clientX)
    }
    registerWindowPointerDrag(
      move,
      native => {
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== targetEpoch) return
        if (dragging) applyAt(native.clientX)
        props.endTransaction()
      },
      () => {
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== targetEpoch) return
        if (props.cancelTransaction) {
          props.cancelTransaction()
        } else {
          props.updateProject(project => {
            const track = project.tracks.find(item => item.id === targetItem.trackId)
            const targetClip = track?.clips.find(item => item.id === targetItem.clipId)
            if (!targetClip) return
            targetClip.start_ticks = originalStart
            targetClip.offset_ticks = originalRawOffset
            targetClip.duration_ticks = originalDuration
            targetClip.fade_in_ticks = originalFadeIn
            targetClip.fade_out_ticks = originalFadeOut
          }, true, true)
          props.endTransaction()
        }
      },
    )
  }

  async function extractStemFromClip(targetItem: { trackId: string; clipId: string }, clip: AudioClip) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    setClipToolNotice('')
    setClipProcessing('extract_stem')
    try {
      const job = await api.extractStem(targetProjectId, clip.path, clipExtractTrack, undefined, targetItem.clipId)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      setClipToolNotice(t('Queued {stem} stem extraction ({status}); output will appear as an aligned audio lane', { stem: t(clipExtractTrack.replace('_', ' ')), status: tStatus(job.status, locale) }))
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
  }

  function applyManualClipBpm(menuItem: { trackId: string; clipId: string }, clear = false) {
    if (isTrackFrozen(menuItem.trackId)) return
    setClipToolError('')
    setClipToolNotice('')
    let bpm: number | null = null
    if (!clear) {
      const raw = bpmInputRef.current?.value.trim() || ''
      bpm = Number(raw)
      if (!raw || !Number.isFinite(bpm) || bpm < 30 || bpm > 300) {
        setClipToolError(t('BPM must be blank/cleared or a finite value between 30 and 300'))
        return
      }
    }
    props.beginTransaction()
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === menuItem.trackId)
      const clip = track?.clips.find(item => item.id === menuItem.clipId)
      if (clip) clip.analyzed_bpm = clear ? null : bpm
    }, true)
    props.endTransaction()
  }

  async function vocalToMidi(menuItem: { trackId: string; clipId: string }) {
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipToolError('')
    setClipToolNotice('')
    setClipProcessing('vocal_to_midi')
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.clipVocalToMidi(targetProjectId, menuItem.trackId, menuItem.clipId)
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        project.metadata = result.project.metadata
        const index = project.tracks.findIndex(item => item.id === result.track.id)
        if (index >= 0) project.tracks[index] = result.track
        else project.tracks.push(result.track)
      }, epoch)) return
      const noteCount = Number(result.provenance.note_count || result.track.notes.length)
      const lyricError = String(result.provenance.lyric_error || '')
      setClipToolNotice(lyricError ? t('Created {count} notes; lyrics unavailable: {error}', { count: noteCount, error: lyricError }) : t('Created {count} editable notes', { count: noteCount }))
    } catch (error: any) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) {
        setClipToolError(arrangementErrorDetail(error))
      }
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
  }

  function pitchShiftFromInput(menuItem: { trackId: string; clipId: string }) {
    if (isTrackFrozen(menuItem.trackId)) return
    const semitones = Number(pitchShiftInputRef.current?.value || 0)
    if (!Number.isFinite(semitones) || !semitones) {
      setClipToolError(t('Enter a nonzero pitch shift in semitones'))
      return
    }
    void processClip(menuItem, 'pitch_shift', { pitchSemitones: semitones })
  }

  function formantShiftFromInput(menuItem: { trackId: string; clipId: string }) {
    if (isTrackFrozen(menuItem.trackId)) return
    const semitones = Number(formantShiftInputRef.current?.value || 0)
    if (!Number.isFinite(semitones) || !semitones || Math.abs(semitones) > 12) {
      setClipToolError(t('Enter a nonzero formant shift within ±12 semitones'))
      return
    }
    void processClip(menuItem, 'formant_shift', { formantSemitones: semitones })
  }

  function timeStretchFromInput(menuItem: { trackId: string; clipId: string }) {
    if (isTrackFrozen(menuItem.trackId)) return
    const percent = Number(stretchInputRef.current?.value || 100)
    const factor = percent / 100
    if (!Number.isFinite(factor) || factor < 0.5 || factor > 2 || Math.abs(factor - 1) < 0.000001) {
      setClipToolError(t('Speed must be 50–200% and differ from 100%'))
      return
    }
    void processClip(menuItem, 'time_stretch', { tempoFactor: factor })
  }

  function updateClipGain(menuItem: { trackId: string; clipId: string }, gainDb: number) {
    if (isTrackFrozen(menuItem.trackId)) return
    props.updateProject(project => {
      const track = project.tracks.find(item => item.id === menuItem.trackId)
      const clip = track?.clips.find(item => item.id === menuItem.clipId)
      if (clip) clip.gain_db = Math.max(-24, Math.min(12, gainDb))
    }, false)
  }

  function openClipEditor(target: { trackId: string; clipId: string }) {
    setMenu(null)
    setClipToolNotice('')
    clipEditorOpenedAnchorRef.current = props.editorAnchorTicks ?? props.playheadTicks
    clipEditorOpenedWinnerRevisionRef.current = props.clipEditorWinnerRevision || 0
    props.onAudioEditorOwnerChange?.({ ...target, anchorTicks: clipEditorOpenedAnchorRef.current })
    setClipEditorTarget(target)
  }

  function onDoubleClick(event: React.MouseEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    const pos = { x: event.clientX - rect.left, y: event.clientY - rect.top }
    if (pos.y >= arrangementScrollTop && pos.y < arrangementScrollTop + RULER_HEIGHT) return
    const track = trackAt(pos.y)
    if (!track || pos.x < LABEL_WIDTH) return
    if (frozenSourceHidden(track)) {
      const clip = clipAt(track, pos.x)
      if (clip) openClipEditor({ trackId: track.id, clipId: clip.id })
      return
    }
    if (track.type === 'midi' || track.type === 'ai_instrument') {
      const existing = midiClipAt(track, pos.x)
      if (existing) {
        setClipEditorTarget(null)
        selectMidiClipExclusive(track.id, existing.id)
        props.onOpenEditor?.()
        return
      }
      if (track.frozen) {
        setClipToolError(frozenTrackMessage(track))
        return
      }
      const ticks = snapMusicalTicks(tickForX(pos.x))
      const id = `midiclip_${crypto.randomUUID().slice(0, 12)}`
      props.updateProject(project => {
        const mutableTrack = project.tracks.find(item => item.id === track.id)
        if (!mutableTrack || (mutableTrack.type !== 'midi' && mutableTrack.type !== 'ai_instrument')) return
        mutableTrack.midi_clips = [...(mutableTrack.midi_clips || []), {
          id,
          name: 'MIDI Clip',
          start_ticks: ticks,
          duration_ticks: musicalBarTicks(project, ticks),
          notes: [],
          disabled: false,
        }].sort((a, b) => a.start_ticks - b.start_ticks)
      }, false)
      setClipEditorTarget(null)
      selectMidiClipExclusive(track.id, id)
      props.onOpenEditor?.()
      return
    }
    if (track.type === 'vocal') {
      const tick = tickForX(pos.x)
      const clipViews = vocalClipViews(track, ppq)
      const existing = clipViews.find(group => tick >= group.start && tick < group.end)
      if (existing?.id) {
        setClipEditorTarget(null)
        selectVocalClipExclusive(track.id, existing.id)
        props.onSelect(track.id)
        props.onOpenEditor?.()
        return
      }
      if (track.frozen) {
        setClipToolError(frozenTrackMessage(track))
        return
      }
      const ticks = snapMusicalTicks(tick)
      const durationTicks = musicalBarTicks(props.project, ticks)
      const targetStart = existing ? Math.min(ticks, existing.start) : ticks
      const targetEnd = existing ? Math.max(ticks + durationTicks, existing.end) : ticks + durationTicks
      const targetDuration = Math.max(1, targetEnd - targetStart)
      const wouldOverlap = (track.vocal_clips || []).some(clip => {
        const clipEnd = clip.start_ticks + clip.duration_ticks
        return targetStart < clipEnd && targetEnd > clip.start_ticks
      })
      if (wouldOverlap) {
        setClipToolError(t('Vocal clip cannot overlap an existing vocal clip'))
        return
      }
      setClipToolError('')
      const id = `vocalclip_${crypto.randomUUID().slice(0, 12)}`
      props.updateProject(project => {
        const mutableTrack = project.tracks.find(item => item.id === track.id)
        if (!mutableTrack || mutableTrack.type !== 'vocal') return
        const createdClips = [...(mutableTrack.vocal_clips || [])]
        const adoptGroupClip = (groupStart: number, groupEnd: number, clipId: string, clipDuration: number) => {
          createdClips.push({
            id: clipId,
            name: 'Vocal Clip',
            start_ticks: groupStart,
            duration_ticks: clipDuration,
            disabled: false,
          })
          for (const note of mutableTrack.notes) {
            if (!note.clip_id && note.start_ticks >= groupStart && note.start_ticks < groupEnd) {
              note.clip_id = clipId
            }
          }
        }
        // Preserve any other unclipped orphan groups alongside the targeted clip so
        // creating the first durable VocalClip never hides unclipped notes elsewhere.
        for (const group of clipViews) {
          if (group.id) continue
          if (existing && group.start === existing.start && group.end === existing.end) continue
          const siblingId = `vocalclip_${crypto.randomUUID().slice(0, 12)}`
          adoptGroupClip(group.start, group.end, siblingId, Math.max(1, group.end - group.start))
        }
        adoptGroupClip(targetStart, targetEnd, id, targetDuration)
        mutableTrack.vocal_clips = createdClips.sort((a, b) => a.start_ticks - b.start_ticks)
      }, false)
      setClipEditorTarget(null)
      selectVocalClipExclusive(track.id, id)
      props.onSelect(track.id)
      props.onOpenEditor?.()
      return
    }
    const clip = clipAt(track, pos.x)
    if (clip) openClipEditor({ trackId: track.id, clipId: clip.id })
  }

  function editorVisiblePeaks(clip: AudioClip, count = 120) {
    const waveform = waveforms[clip.path]
    if (!waveform || !waveform.durationSeconds) return [] as number[]
    const sourceOffset = Math.max(0, secondsBetweenTicks(props.project, clip.start_ticks - (clip.offset_ticks || 0), clip.start_ticks))
    const visibleSeconds = Math.max(0.001, tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks || 0))
    const first = Math.max(0, Math.floor((sourceOffset / waveform.durationSeconds) * waveform.peaks.length))
    const last = Math.min(waveform.peaks.length, Math.max(first + 1, Math.ceil(((sourceOffset + visibleSeconds) / waveform.durationSeconds) * waveform.peaks.length)))
    const values: number[] = []
    for (let index = 0; index < count; index++) {
      const start = first + Math.floor((index / count) * (last - first))
      const end = Math.max(start + 1, first + Math.floor(((index + 1) / count) * (last - first)))
      let peak = 0
      for (let bin = start; bin < Math.min(last, end); bin++) peak = Math.max(peak, waveform.peaks[bin] || 0)
      values.push(peak)
    }
    return values
  }

  function onContextMenu(event: React.MouseEvent) {
    event.preventDefault()
    const rect = canvasRef.current!.getBoundingClientRect()
    const pos = { x: event.clientX - rect.left, y: event.clientY - rect.top }
    if (pos.y >= arrangementScrollTop && pos.y < arrangementScrollTop + RULER_HEIGHT) return
    const track = trackAt(pos.y)
    if (!track || pos.x < LABEL_WIDTH) return
    const midiClip = track.type === 'midi' || track.type === 'ai_instrument' ? midiClipAt(track, pos.x) : undefined
    const vocalClip = track.type === 'vocal' ? vocalClipAt(track, pos.x) : undefined
    const clip = midiClip || vocalClip ? undefined : clipAt(track, pos.x)
    if (midiClip) selectMidiClipExclusive(track.id, midiClip.id)
    if (vocalClip) selectVocalClipExclusive(track.id, vocalClip.id)
    if (clip && !selectionHas(track.id, clip.id)) setSelectedClips([{ trackId: track.id, clipId: clip.id }])
    setMenu({ x: event.clientX, y: event.clientY, trackId: track.id, clipId: clip?.id || null, midiClipId: midiClip?.id || null, vocalClipId: vocalClip?.id || null, ticks: tickForX(pos.x) })
  }

  function mediaDropPosition(event: React.DragEvent) {
    const rect = canvasRef.current!.getBoundingClientRect()
    const x = event.clientX - rect.left
    const y = event.clientY - rect.top
    const rawTicks = tickForX(x)
    const ticks = event.altKey ? rawTicks : snapMusicalTicks(rawTicks)
    return { x, y, ticks, track: trackAt(y) }
  }


  function voiceDropPayload(event: React.DragEvent): { id: string; name: string; path: string } | null {
    const raw = event.dataTransfer.getData('application/x-bdf-studio-voice')
    if (!raw) return null
    try {
      const parsed = JSON.parse(raw)
      return parsed?.id && parsed?.path ? { id: String(parsed.id), name: String(parsed.name || 'Voice'), path: String(parsed.path) } : null
    } catch {
      return null
    }
  }

  function placeVoiceAt(voice: { id: string; name: string; path: string }, target: Track | undefined, startTicks: number): boolean {
    if (target && target.type !== 'vocal') {
      setClipToolError(t('Drop/click voices on a vocal lane or empty canvas; typed audio/MIDI lanes cannot host a vocal voice'))
      return false
    }
    if (target?.frozen) {
      setClipToolError(t('Track "{name}" is frozen. Unfreeze it before editing notes, clips, or effects.', { name: target.name }))
      return false
    }
    startTicks = Math.max(0, Math.round(startTicks))
    const ppq = props.project.ppq || 480
    const durationTicks = musicalBarTicks(props.project, startTicks)
    const existingViews = target ? vocalClipViews(target, ppq) : []
    if (target) {
      const endTicks = startTicks + durationTicks
      const overlap = existingViews.some(clip => startTicks < clip.end && endTicks > clip.start)
      if (overlap) {
        setClipToolError(t('Voice placement would overlap an existing vocal clip'))
        return false
      }
    }
    setClipToolError('')
    const trackId = target?.id || `track_${crypto.randomUUID().slice(0, 12)}`
    const clipId = `vocalclip_${crypto.randomUUID().slice(0, 12)}`
    props.updateProject(project => {
      let mutableTrack = target ? project.tracks.find(item => item.id === target.id) : undefined
      if (!mutableTrack) {
        mutableTrack = {
          id: trackId,
          name: voice.name,
          type: 'vocal',
          color: '#7c5cff',
          voice_id: voice.id,
          reference_voice_path: voice.path,
          language: 'zh',
          notes: [],
          clips: [],
          midi_clips: [],
          vocal_clips: [],
          automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
          breaths: [],
          effects: [],
          mute: false,
          solo: false,
          volume: 0.8,
          pan: 0,
          render_path: null,
          render_revision: 0,
        } as Track
        project.tracks.push(mutableTrack)
      } else {
        const adoptedClips = [...(mutableTrack.vocal_clips || [])]
        for (const group of existingViews) {
          if (group.id) continue
          const siblingId = `vocalclip_${crypto.randomUUID().slice(0, 12)}`
          adoptedClips.push({
            id: siblingId,
            name: group.name || 'Vocal Clip',
            start_ticks: group.start,
            duration_ticks: Math.max(1, group.end - group.start),
            disabled: false,
          })
          for (const note of mutableTrack.notes) {
            if (!note.clip_id && note.start_ticks >= group.start && note.start_ticks < group.end) {
              note.clip_id = siblingId
            }
          }
        }
        mutableTrack.vocal_clips = adoptedClips
      }
      mutableTrack.voice_id = voice.id
      mutableTrack.reference_voice_path = voice.path
      mutableTrack.vocal_clips = [...(mutableTrack.vocal_clips || []), {
        id: clipId,
        name: 'Vocal Clip',
        start_ticks: startTicks,
        duration_ticks: durationTicks,
        disabled: false,
      }].sort((a, b) => a.start_ticks - b.start_ticks)
    }, false)
    api.recordVoiceUse(voice.id).catch(() => {})
    props.onSelect(trackId)
    props.onSelectVocalClip?.(trackId, clipId)
    return true
  }

  function handleVoiceDrop(event: React.DragEvent): boolean {
    const voice = voiceDropPayload(event)
    if (!voice) return false
    event.preventDefault()
    const pos = mediaDropPosition(event)
    placeVoiceAt(voice, pos.track, pos.ticks)
    return true
  }

  function externalScoreFiles(event: React.DragEvent): File[] {
    return Array.from(event.dataTransfer.files || []).filter(file => /\.(mid|midi|musicxml|xml|mxl|ufdata)$/i.test(file.name))
  }

  function externalAudioFiles(event: React.DragEvent): File[] {
    return Array.from(event.dataTransfer.files || []).filter(file => /\.(wav|flac|ogg|mp3|m4a|aac|aiff|aif|ape)$/i.test(file.name))
  }

  function externalFileDragMayIncludeMidi(event: React.DragEvent): boolean {
    if (!event.dataTransfer.types.includes('Files')) return false
    const items = Array.from(event.dataTransfer.items || []).filter(item => item.kind === 'file')
    if (!items.length) return true
    return items.some(item => item.kind === 'file')
  }

  async function handleExternalFileDrop(event: React.DragEvent): Promise<boolean> {
    const files = Array.from(event.dataTransfer.files || [])
    if (!files.length) return false
    event.preventDefault()
    const scoreFiles = externalScoreFiles(event)
    const audioFiles = externalAudioFiles(event)
    if (!scoreFiles.length && !audioFiles.length) {
      setClipToolError(t('External arrangement drag supports .mid/.midi/.musicxml/.xml/.mxl/.ufdata score files and .wav/.flac/.ogg/.mp3/.m4a/.aac/.aiff/.aif/.ape audio files'))
      return true
    }
    const mixedFiles = Boolean(scoreFiles.length && audioFiles.length)
    if (scoreFiles.length + audioFiles.length !== files.length) {
      setClipToolError(t('External arrangement file drag does not support mixing supported score/audio files with other file types in one drop'))
      return true
    }
    const pos = mediaDropPosition(event)
    if (!mixedFiles && audioFiles.length === 1 && pos.track && pos.track.type !== 'audio' && pos.track.type !== 'accompaniment') {
      setClipToolError(t('Audio files can only be dropped onto audio/accompaniment tracks or empty arrangement canvas'))
      return true
    }
    if (!mixedFiles && files.length === 1 && pos.track?.frozen) {
      setClipToolError(frozenTrackMessage(pos.track))
      return true
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    setClipProcessing(mixedFiles ? 'mixed-drag-import' : audioFiles.length ? 'audio-drag-import' : 'score-drag-import')
    setClipToolError('')
    try {
      // Persist in-flight local edits first so the server transaction sees the same
      // arrangement truth; imported files themselves remain one atomic backend operation.
      if (!(await flushBeforeServerOp())) return true
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return true
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      let response: { project: Project; tracks: Track[] }
      if (mixedFiles) {
        if (pos.track) {
          setClipToolError(t('Mixed score/audio drag import currently requires an empty arrangement canvas; exact occupied-lane multi-file placement remains undocumented'))
          return true
        }
        response = await api.importArrangementFiles(targetProjectId, files, pos.ticks, event.ctrlKey || event.metaKey)
      } else if (audioFiles.length) {
        const isBatch = audioFiles.length > 1
        if (isBatch && pos.track) {
          setClipToolError(t('Multi-file audio drag import currently requires an empty arrangement canvas; drop files individually onto an existing audio track'))
          return true
        }
        if (!isBatch && pos.track && pos.track.type !== 'audio' && pos.track.type !== 'accompaniment') {
          setClipToolError(t('Audio files can only be dropped onto audio/accompaniment tracks or empty arrangement canvas'))
          return true
        }
        response = await api.importAudioFiles(targetProjectId, audioFiles, pos.ticks, isBatch ? undefined : pos.track?.id)
      } else {
        const file = scoreFiles[0]
        const isMusicXml = /\.(musicxml|xml|mxl)$/i.test(file.name)
        const isUfdata = /\.ufdata$/i.test(file.name)
        const wantsSplitPolyphony = event.ctrlKey || event.metaKey
        const isBatch = scoreFiles.length > 1
        const splitPolyphony = isBatch ? wantsSplitPolyphony : (!isMusicXml && !isUfdata && wantsSplitPolyphony)
        if (isBatch && pos.track) {
          setClipToolError(t('Multi-file score drag import currently requires an empty arrangement canvas; drop files individually onto an existing track'))
          return true
        }
        response = isBatch
          ? await api.importScoreFiles(targetProjectId, scoreFiles, pos.ticks, splitPolyphony)
          : isMusicXml
            ? await api.importMusicXml(targetProjectId, file, pos.ticks, pos.track?.id)
            : isUfdata
              ? await api.importVocalUfdata(targetProjectId, file, pos.ticks, pos.track?.id)
              : await api.importVocalMidi(targetProjectId, file, pos.ticks, pos.track?.id, splitPolyphony)
      }
      if (!commitAsyncServerMutation(targetProjectId, undoBase, project => {
        project.tracks = response.project.tracks
      }, epoch)) return true
      props.onSelect(response.tracks[0]?.id || pos.track?.id || '')
      setMenu(null)
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    } finally {
      if (projectEpochRef.current !== epoch) return
      if (projectIdRef.current === targetProjectId) setClipProcessing('')
    }
    return true
  }

  function clearMediaDropLeaveTimer() {
    if (mediaDropLeaveTimer.current !== null) {
      window.clearTimeout(mediaDropLeaveTimer.current)
      mediaDropLeaveTimer.current = null
    }
  }

  function showMediaDropIndicator(target: { x: number; y: number; height: number }) {
    const indicator = mediaDropIndicatorRef.current
    if (!indicator) return
    indicator.hidden = false
    indicator.style.left = `${target.x}px`
    indicator.style.top = `${target.y}px`
    indicator.style.height = `${target.height}px`
  }

  function hideMediaDropIndicator() {
    const indicator = mediaDropIndicatorRef.current
    if (indicator) indicator.hidden = true
  }

  function clearMediaDropIndicator() {
    clearMediaDropLeaveTimer()
    hideMediaDropIndicator()
  }

  useEffect(() => {
    const clearDragFeedback = () => clearMediaDropIndicator()
    document.addEventListener('dragend', clearDragFeedback, true)
    return () => {
      document.removeEventListener('dragend', clearDragFeedback, true)
      clearMediaDropLeaveTimer()
    }
  }, [])

  function onMediaDragOver(event: React.DragEvent) {
    if (!event.dataTransfer.types.includes('application/x-bdf-studio-media') && !event.dataTransfer.types.includes('application/x-bdf-studio-voice') && !event.dataTransfer.types.includes('application/x-bdf-studio-soundpool') && !event.dataTransfer.types.includes('application/x-bdf-studio-sample') && !externalFileDragMayIncludeMidi(event)) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'copy'
    const pos = mediaDropPosition(event)
    const row = Math.max(0, Math.floor((pos.y - RULER_HEIGHT) / ROW_HEIGHT))
    clearMediaDropLeaveTimer()
    showMediaDropIndicator({ x: xForTick(pos.ticks), y: RULER_HEIGHT + row * ROW_HEIGHT, height: ROW_HEIGHT })
  }

  function onMediaDragLeave(event: React.DragEvent) {
    const nextTarget = event.relatedTarget as Node | null
    if (nextTarget && (event.currentTarget as Node).contains(nextTarget)) return
    clearMediaDropLeaveTimer()
    mediaDropLeaveTimer.current = window.setTimeout(() => {
      mediaDropLeaveTimer.current = null
      hideMediaDropIndicator()
    }, 160)
  }

  async function onMediaDrop(event: React.DragEvent) {
    if (handleVoiceDrop(event)) {
      clearMediaDropIndicator()
      return
    }
    if (await handleExternalFileDrop(event)) {
      clearMediaDropIndicator()
      return
    }
    const sampleDrag = event.dataTransfer.getData('application/x-bdf-studio-sample')
    if (sampleDrag) {
      event.preventDefault()
      const pos = mediaDropPosition(event)
      clearMediaDropIndicator()
      const separator = sampleDrag.indexOf(':')
      const kind = separator > 0 ? sampleDrag.slice(0, separator) : 'audio'
      const sampleId = separator > 0 ? sampleDrag.slice(separator + 1) : sampleDrag
      const isAudioSample = kind === 'audio'
      const isVideoSample = kind === 'video'
      const targetTrack = !isVideoSample && pos.track
        ? (isAudioSample
          ? ((pos.track.type === 'audio' || pos.track.type === 'accompaniment') ? pos.track : undefined)
          : pos.track)
        : undefined
      if (targetTrack?.frozen) {
        setClipToolError(frozenTrackMessage(targetTrack))
        return
      }
      if (!isAudioSample && !isVideoSample && !targetTrack) {
        setClipToolError(t('Drop score samples onto a matching track lane'))
        return
      }
      const targetProjectId = props.project.id
      const epoch = projectEpochRef.current
      try {
        if (!(await flushBeforeServerOp())) return
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
        const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
        const result = isVideoSample
          ? await api.insertVideoSample(targetProjectId, sampleId, pos.ticks)
          : isAudioSample
            ? await api.insertAudioSample(targetProjectId, sampleId, pos.ticks, targetTrack?.id)
            : await api.insertSample(targetProjectId, sampleId, { target_track_id: targetTrack!.id, start_ticks: pos.ticks })
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
        if (result?.project && result.project.id === undoBase.id) {
          props.onProjectAdopted?.(result.project, undoBase)
        }
      } catch (error) {
        if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
      }
      return
    }
    const soundPoolEntryId = event.dataTransfer.getData('application/x-bdf-studio-soundpool')
    if (soundPoolEntryId) {
      event.preventDefault()
      const pos = mediaDropPosition(event)
      clearMediaDropIndicator()
      const soundTarget = pos.track && (pos.track.type === 'audio' || pos.track.type === 'accompaniment') ? pos.track : undefined
      if (soundTarget?.frozen) {
        setClipToolError(frozenTrackMessage(soundTarget))
        return
      }
      const targetProjectId = props.project.id
      const epoch = projectEpochRef.current
      try {
        if (!(await flushBeforeServerOp())) return
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
        const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
        const result = await api.placeSoundPoolEntry(targetProjectId, soundPoolEntryId, pos.ticks, soundTarget?.id)
        if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
        if (result?.project && result.project.id === undoBase.id) {
          props.onProjectAdopted?.(result.project, undoBase)
        }
      } catch (error) {
        if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
      }
      return
    }
    const mediaName = event.dataTransfer.getData('application/x-bdf-studio-media')
    if (!mediaName) {
      clearMediaDropIndicator()
      return
    }
    event.preventDefault()
    const pos = mediaDropPosition(event)
    clearMediaDropIndicator()
    const targetTrack = pos.track && (pos.track.type === 'audio' || pos.track.type === 'accompaniment') ? pos.track : undefined
    if (targetTrack?.frozen) {
      setClipToolError(frozenTrackMessage(targetTrack))
      return
    }
    const targetProjectId = props.project.id
    const epoch = projectEpochRef.current
    try {
      if (!(await flushBeforeServerOp())) return
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      const undoBase = JSON.parse(JSON.stringify(projectRef.current)) as Project
      const result = await api.placeMediaClip(targetProjectId, mediaName, pos.ticks, targetTrack?.id)
      if (projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
      if (result?.project && result.project.id === undoBase.id) {
        props.onProjectAdopted?.(result.project, undoBase)
      }
    } catch (error) {
      if (projectIdRef.current === targetProjectId && projectEpochRef.current === epoch) setClipToolError(arrangementErrorDetail(error))
    }
  }

  const vocalRenderOverlays = props.project.tracks.flatMap((track, trackIndex) => {
    if (track.type !== 'vocal') return []
    const trackJobs = (props.renderJobs || []).filter(job => job.project_id === props.project.id && job.track_id === track.id && job.mode === 'svs_score')
    const activeJob = trackJobs.find(job => job.status === 'running') || trackJobs.find(job => job.status === 'queued')
    const latestTerminalJob = trackJobs.find(job => job.status === 'completed' || job.status === 'failed' || job.status === 'canceled')
    const completedJob = latestTerminalJob?.status === 'completed' ? latestTerminalJob : null
    if (!activeJob && !completedJob) return []
    const y = RULER_HEIGHT + trackIndex * ROW_HEIGHT
    const clipTop = y + 3
    const clipH = ROW_HEIGHT - 6
    return vocalClipViews(track, ppq).flatMap(group => {
      if (group.disabled) return []
      const durableClip = group.id ? (track.vocal_clips || []).find(clip => clip.id === group.id) || null : null
      const renderedSource = vocalWaveformSource(props.project, track, durableClip, group.start)
      const waveformReady = Boolean(renderedSource && waveforms[renderedSource.cacheKey])
      const waveformFailed = Boolean(renderedSource && waveformFailures[renderedSource.cacheKey])
      let fraction: number | null = null
      let queued = false
      if (activeJob) {
        const clipFraction = group.id ? activeJob.clip_progress?.[group.id] : undefined
        fraction = activeJob.status === 'queued' ? 0 : Math.max(0, Math.min(1, clipFraction ?? activeJob.progress ?? 0))
        queued = activeJob.status === 'queued' || fraction === 0
      } else if (completedJob && renderedSource && !waveformReady && !waveformFailed) {
        fraction = 1
      }
      if (fraction === null) return []
      const rawX = xForTick(group.start)
      const rawW = Math.max(10, ((group.end - group.start) / ppq) * pxPerBeat)
      if (rawX + rawW <= LABEL_WIDTH || rawX > window.innerWidth) return []
      const x = Math.max(LABEL_WIDTH, rawX)
      const w = Math.max(0, rawX + rawW - x)
      if (w < 1) return []
      const bodyTopY = arrangementScrollTop + RULER_HEIGHT
      const overlayTop = Math.max(clipTop, bodyTopY)
      const overlayHeight = clipTop + clipH - overlayTop
      if (overlayHeight < 4) return []
      return [{
        key: `${track.id}:${group.id || `legacy-${group.start}`}`,
        x,
        y: overlayTop,
        width: w,
        height: overlayHeight,
        fraction,
        queued,
      }]
    })
  })
  const arrangementContentHeight = Math.max(132, RULER_HEIGHT + props.project.tracks.length * ROW_HEIGHT + 6)
  const arrangementViewportHeight = Math.min(arrangementContentHeight, 210)
  const menuTrack = menu ? props.project.tracks.find(item => item.id === menu.trackId) : undefined
  const copiedPartPasteProblem = !menuTrack
    ? t('copy an arrangement clip or selected part first')
    : menuTrack.frozen
      ? frozenTrackMessage(menuTrack)
      : null
  const midiArrangementMenu = Boolean(menuTrack && (menuTrack.type === 'midi' || menuTrack.type === 'ai_instrument') && !menu?.clipId)
  const vocalArrangementMenu = Boolean(menuTrack && menuTrack.type === 'vocal')
  const vocalClipMenu = Boolean(menu?.vocalClipId)
  const menuWidth = rangeSelection ? 232 : 204
  const baseMenuHeight = midiArrangementMenu ? (menu?.midiClipId ? 396 : 122) : vocalClipMenu ? 342 : menu?.clipId ? 296 : vocalArrangementMenu ? 100 : 74
  const menuHeight = baseMenuHeight + (rangeSelection ? 208 : 0)
  const menuMargin = 4
  const menuLeft = menu ? Math.max(menuMargin, Math.min(menu.x, window.innerWidth - menuWidth - menuMargin)) : 0
  const menuTop = menu ? Math.max(menuMargin, Math.min(menu.y, window.innerHeight - menuHeight - menuMargin)) : 0
  const [clampedMenuPos, setClampedMenuPos] = useState<{ left: number; top: number } | null>(null)
  useLayoutEffect(() => {
    if (!menu) {
      setClampedMenuPos(null)
      return
    }
    const el = arrangementMenuRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const nextLeft = Math.max(menuMargin, Math.min(menu.x, Math.max(menuMargin, window.innerWidth - rect.width - menuMargin)))
    const nextTop = Math.max(menuMargin, Math.min(menu.y, Math.max(menuMargin, window.innerHeight - rect.height - menuMargin)))
    setClampedMenuPos(prev => (prev && prev.left === nextLeft && prev.top === nextTop ? prev : { left: nextLeft, top: nextTop }))
  }, [menu, rangeSelection, midiArrangementMenu, vocalClipMenu])
  const playheadOverlayX = xForTick(props.playheadTicks)

  return (
    <div ref={arrangementRef} className={`arrangement-view${props.voicePlacement ? ' voice-placement-armed' : ''}`} style={{ '--arrangement-viewport-h': `${arrangementViewportHeight}px` } as React.CSSProperties} onPointerEnter={() => { arrangementHoverRef.current = true }} onPointerLeave={() => { arrangementHoverRef.current = false }} onClick={() => setMenu(null)} onScroll={event => setArrangementScrollTop((event.target as HTMLDivElement).scrollTop)}>
      <div className="arrangement-content" style={{ height: arrangementContentHeight }} onDragEnter={onMediaDragOver} onDragOver={onMediaDragOver} onDrop={event => { void onMediaDrop(event) }} onDragLeave={onMediaDragLeave}>
        <canvas ref={canvasRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onLostPointerCapture={onPointerCancel} onDoubleClick={onDoubleClick} onContextMenu={onContextMenu} />
        {vocalRenderOverlays.map(overlay => {
          const percent = overlay.fraction >= 1 ? 100 : Math.min(99, Math.round(overlay.fraction * 100))
          return (
            <div
              key={overlay.key}
              data-testid="vocal-render-progress"
              className={`vocal-render-progress${overlay.queued ? ' is-queued' : ''}`}
              style={{ left: overlay.x, top: overlay.y, width: overlay.width, height: overlay.height }}
              role="progressbar"
              aria-label={t('Vocal render progress')}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
              title={overlay.queued ? tStatus('queued', locale) : t('Vocal render progress {percent}%', { percent })}
            >
              <div className="vocal-render-progress-fill" style={{ width: `${percent}%` }} />
              {overlay.width > 46 && <span>{overlay.queued ? tStatus('queued', locale) : `${percent}%`}</span>}
            </div>
          )
        })}
        <div ref={playheadOverlayRef} className="arrangement-playhead-overlay" style={{ display: playheadOverlayX < LABEL_WIDTH ? 'none' : undefined, transform: `translateX(${playheadOverlayX}px)` }} />
        <div ref={mediaDropIndicatorRef} className="media-drop-indicator" hidden />
        {props.voicePlacement && <div className="voice-placement-hint">{locale === 'zh-CN' ? <>点击人声轨或空白画布放置 <b>{props.voicePlacement.name}</b>；按 Esc 取消</> : <>Click a vocal lane or empty canvas to place <b>{props.voicePlacement.name}</b>; Esc cancels</>}</div>}
        <input ref={midiImportInputRef} className="midi-clip-import-input" type="file" accept=".mid,.midi,audio/midi" style={{ display: 'none' }} onChange={event => { void onMidiClipImportFile(event) }} />
      {menu && (() => {
        const isClipCtx = Boolean(menu.clipId || menu.vocalClipId || menu.midiClipId || rangeSelection)
        const menuHint = (id: string) => formatPlatformChord(shortcutBindings(id)[0] || '')
        return (
        <div ref={arrangementMenuRef} className={`piano-context-menu arrangement-context-menu arrangement-single-col-menu${midiArrangementMenu ? ' midi-arrangement-menu' : ''}${rangeSelection ? ' has-range-selection' : ''}`} style={{ left: clampedMenuPos?.left ?? menuLeft, top: clampedMenuPos?.top ?? menuTop, maxHeight: 'calc(100vh - 8px)', overflowY: 'auto' }} onClick={event => event.stopPropagation()}>
          {rangeSelection && <>
            <button aria-label={t('Copy selected part')} title={`${t('Copy selected part')} (${menuHint('arrangement.copy')})`} onClick={copySelectedRange}><span>{t('Copy selected part')}</span><span className="shortcut-hint">{menuHint('arrangement.copy')}</span></button>
            <button onClick={duplicateSelectedRange}><span>{t('Duplicate selected part')}</span></button>
            <button onClick={splitSelectedRange}><span>{t('Split out selected part')}</span></button>
            <button onClick={toggleSelectedRangeDisabled}><span>{t('Activate/Deactivate selected part')}</span><span className="shortcut-hint">{menuHint('arrangement.toggle-disabled')}</span></button>
            <button className="danger" onClick={deleteSelectedRange}><span>{t('Delete selected part')}</span><span className="shortcut-hint">{menuHint('arrangement.delete')}</span></button>
            {scoreExportTrackIds(rangeSelection).length > 0 && <div className="arrangement-export-actions" onClick={event => event.stopPropagation()}>
              <span>{t('Export selected score')}</span>
              {isDesktopWebView() ? (
                <>
                  <button type="button" onClick={() => void exportSelectedScore('mid')}>MID</button>
                  <button type="button" onClick={() => void exportSelectedScore('ufdata')}>UFDATA</button>
                </>
              ) : (
                <>
                  <a href={scoreSelectionExportUrl('mid')} onClick={() => setMenu(null)}>MID</a>
                  <a href={scoreSelectionExportUrl('ufdata')} onClick={() => setMenu(null)}>UFDATA</a>
                </>
              )}
            </div>}
            <div className="context-menu-sep" aria-hidden="true" />
          </>}
          {!midiArrangementMenu && !vocalClipMenu && <>
            {menu.clipId && <button onClick={() => openClipEditor({ trackId: menu.trackId, clipId: menu.clipId! })}><span>{t('Open audio editor')}</span></button>}
            {menu.clipId && menuTrack?.frozen?.audio_clip_id === menu.clipId && <button onClick={() => inspectFrozenSource(menu)}><span>{t('Inspect frozen source')}</span></button>}
            {menu.clipId && <div className="context-menu-sep" aria-hidden="true" />}
            {menu.clipId && <button aria-label={t('Copy')} title={`${t('Copy')} (${menuHint('arrangement.copy')})`} onClick={() => copyClip(menu)}><span>{t('Copy')}</span><span className="shortcut-hint">{menuHint('arrangement.copy')}</span></button>}
            <button aria-label={t('Paste copied part at cursor')} disabled={Boolean(copiedPartPasteProblem)} title={copiedPartPasteProblem || t('Paste copied clip at cursor')} onClick={() => void pasteCopiedPart(menu)}><span>{t('Paste copied part at cursor / keyboard playhead')}</span><span className="shortcut-hint">{formatPlatformChord('Mod+V')}</span></button>
            {menu.clipId && <button onClick={() => duplicateClip(menu)}><span>{t('Duplicate')}</span></button>}
            {menu.clipId && <button onClick={() => splitClip(menu)}><span>{t('Split at cursor')}</span></button>}
            {menu.clipId && <button onClick={() => toggleClipsDisabled(operationClips(menu))}><span>{operationClips(menu).every(item => item.clip.disabled) ? t('Enable clip') : t('Disable clip')}</span><span className="shortcut-hint">{menuHint('arrangement.toggle-disabled')}</span></button>}
            {menu.clipId && <div className="context-menu-sep" aria-hidden="true" />}
            {menu.clipId && <button disabled={clipProcessing === 'consolidate'} title={t('Consolidate selected clips independently on their audio/accompaniment tracks into real PCM clips')} onClick={() => void consolidateClips(menu)}><span>{t('Consolidate')}</span><span className="shortcut-hint">{menuHint('arrangement.consolidate')}</span></button>}
            {menu.clipId && <button disabled={Boolean(clipProcessing)} onClick={() => void bounceClipInPlace(menu, 'replace')}><span>{t('Bounce clip in place')}</span></button>}
            {menu.clipId && <button disabled={Boolean(clipProcessing)} onClick={() => void bounceClipInPlace(menu, 'new_track')}><span>{t('Bounce clip to new audio track')}</span></button>}
            {menu.clipId && <button data-testid="arrangement-handoff-clip" disabled={Boolean(clipProcessing)} onClick={() => void handoffClipToDaw(menu, 'audio')}><span>{t('Handoff clip to DAW')}</span></button>}
            {menu.clipId && <div className="context-menu-sep" aria-hidden="true" />}
            {menu.clipId && <div className="clip-color-menu" onClick={event => event.stopPropagation()}>
              <span>{t('Clip color')}</span>
              <div className="clip-color-swatches">
                {CLIP_COLORS.map(color => <button key={color} className={`track-color-swatch ${operationClips(menu)[0]?.clip.color === color ? 'active' : ''}`} style={{ background: color }} title={t('Clip color {color}', { color })} onClick={() => setAudioClipColor(menu, color)} />)}
                <button type="button" className="clip-color-reset" title={t('Follow the current track color')} onClick={() => setAudioClipColor(menu, null)}>{t('Track')}</button>
              </div>
            </div>}
            {menu.clipId && <div className="context-menu-sep" aria-hidden="true" />}
            {props.repaintRange.end > props.repaintRange.start && <button onClick={() => { void rippleDeleteSelectedTimeRange() }}><span>{t('Ripple delete time range')}</span></button>}
            {menu.clipId && <button onClick={() => rippleDeleteClip(menu)}><span>{t('Ripple delete')}</span></button>}
            {menu.clipId && <button onClick={() => rippleDeleteAcrossTracks(menu)}><span>{t('Ripple delete across tracks')}</span></button>}
            {menu.clipId && <button className="danger" onClick={() => deleteClip(menu)}><span>{t('Delete')}</span><span className="shortcut-hint">{menuHint('arrangement.delete')}</span></button>}
          </>}
          {vocalClipMenu && <>
            <button onClick={() => {
              if (menu.vocalClipId) {
                setClipEditorTarget(null)
                props.onSelectVocalClip?.(menu.trackId, menu.vocalClipId)
              }
              props.onOpenEditor?.()
              setMenu(null)
            }}><span>{t('Open vocal editor')}</span></button>
            <div className="context-menu-sep" aria-hidden="true" />
            <button aria-label={t('Copy vocal clip')} title={`${t('Copy vocal clip')} (${menuHint('arrangement.copy')})`} onClick={() => void copyVocalClip(menu)}><span>{t('Copy vocal clip')}</span><span className="shortcut-hint">{menuHint('arrangement.copy')}</span></button>
            <button aria-label={t('Paste copied part at cursor')} disabled={Boolean(copiedPartPasteProblem)} title={copiedPartPasteProblem || t('Paste copied clip at cursor')} onClick={() => void pasteCopiedPart(menu)}><span>{t('Paste copied part at cursor / keyboard playhead')}</span><span className="shortcut-hint">{formatPlatformChord('Mod+V')}</span></button>
            <button onClick={() => void duplicateVocalClip(menu)}><span>{t('Duplicate vocal clip')}</span></button>
            <button onClick={() => void splitVocalClipAtCursor(menu)}><span>{t('Split at cursor')}</span></button>
            <button onClick={() => void toggleVocalClipDisabled(menu)}><span>{vocalMenuClip(menu)?.clip.disabled ? t('Activate clip') : t('Deactivate clip')}</span><span className="shortcut-hint">{menuHint('arrangement.toggle-disabled')}</span></button>
            <div className="context-menu-sep" aria-hidden="true" />
            {menu.vocalClipId && <button disabled={Boolean(clipProcessing)} onClick={() => void bounceClipInPlace(menu, 'replace')}><span>{t('Bounce clip in place')}</span></button>}
            {menu.vocalClipId && <button disabled={Boolean(clipProcessing)} onClick={() => void bounceClipInPlace(menu, 'new_track')}><span>{t('Bounce clip to new audio track')}</span></button>}
            {menu.vocalClipId && <button data-testid="arrangement-handoff-clip" disabled={Boolean(clipProcessing)} onClick={() => void handoffClipToDaw(menu, 'vocal')}><span>{t('Handoff clip to DAW')}</span></button>}
            <div className="context-menu-sep" aria-hidden="true" />
            <div className="clip-color-menu" onClick={event => event.stopPropagation()}>
              <span>{t('Clip color')}</span>
              <div className="clip-color-swatches">
                {CLIP_COLORS.map(color => <button key={color} className={`track-color-swatch ${vocalMenuClip(menu)?.clip.color === color ? 'active' : ''}`} style={{ background: color }} title={t('Clip color {color}', { color })} onClick={() => setVocalClipColor(menu, color)} />)}
                <button type="button" className="clip-color-reset" title={t('Follow the current track color')} onClick={() => setVocalClipColor(menu, null)}>{t('Track')}</button>
              </div>
            </div>
            <div className="context-menu-sep" aria-hidden="true" />
            <button className="danger" onClick={() => void deleteVocalClip(menu)}><span>{t('Delete vocal clip')}</span><span className="shortcut-hint">{menuHint('arrangement.delete')}</span></button>
          </>}
          {midiArrangementMenu && <>
            {menu.midiClipId && <button aria-label={t('Copy MIDI clip')} title={`${t('Copy MIDI clip')} (${menuHint('arrangement.copy')})`} onClick={() => copyMidiClip(menu)}><span>{t('Copy MIDI clip')}</span><span className="shortcut-hint">{menuHint('arrangement.copy')}</span></button>}
            <button aria-label={t('Paste copied part at cursor')} disabled={Boolean(copiedPartPasteProblem)} title={copiedPartPasteProblem || t('Paste copied clip at cursor')} onClick={() => void pasteCopiedPart(menu)}><span>{t('Paste copied part at cursor / keyboard playhead')}</span><span className="shortcut-hint">{formatPlatformChord('Mod+V')}</span></button>
            {menu.midiClipId && <button onClick={() => duplicateMidiClip(menu)}><span>{t('Duplicate MIDI clip')}</span></button>}
            {menu.midiClipId && <button onClick={() => toggleMidiClipDisabled(menu)}><span>{midiMenuClip(menu)?.clip.disabled ? t('Enable MIDI clip') : t('Disable MIDI clip')}</span><span className="shortcut-hint">{menuHint('arrangement.toggle-disabled')}</span></button>}
            <div className="context-menu-sep" aria-hidden="true" />
            {menu.midiClipId && <button disabled={Boolean(clipProcessing)} onClick={() => void bounceClipInPlace(menu, 'replace')}><span>{t('Bounce clip in place')}</span></button>}
            {menu.midiClipId && <button disabled={Boolean(clipProcessing)} onClick={() => void bounceClipInPlace(menu, 'new_track')}><span>{t('Bounce clip to new audio track')}</span></button>}
            {menu.midiClipId && <button data-testid="arrangement-handoff-clip" disabled={Boolean(clipProcessing)} onClick={() => void handoffClipToDaw(menu, 'midi')}><span>{t('Handoff clip to DAW')}</span></button>}
            <button disabled={clipProcessing === 'midi-import' || Boolean(menuTrack?.frozen)} title={menuTrack?.frozen ? frozenTrackMessage(menuTrack) : t('Import a MIDI file as clip content at this arrangement position')} onClick={() => void openMidiClipImport(menu)}><span>{clipProcessing === 'midi-import' ? t('Importing MIDI…') : t('Import MIDI as clip here')}</span></button>
            {menu.midiClipId && <>
              <div className="context-menu-sep" aria-hidden="true" />
              <div className="clip-color-menu" onClick={event => event.stopPropagation()}>
                <span>{t('Clip color')}</span>
                <div className="clip-color-swatches">
                  {CLIP_COLORS.map(color => <button key={color} className={`track-color-swatch ${midiMenuClip(menu)?.clip.color === color ? 'active' : ''}`} style={{ background: color }} title={t('Clip color {color}', { color })} onClick={() => setMidiClipColor(menu, color)} />)}
                  <button type="button" className="clip-color-reset" title={t('Follow the current track color')} onClick={() => setMidiClipColor(menu, null)}>{t('Track')}</button>
                </div>
              </div>
              <div className="context-menu-sep" aria-hidden="true" />
              <button className="danger" onClick={() => deleteMidiClip(menu)}><span>{t('Delete MIDI clip')}</span><span className="shortcut-hint">{menuHint('arrangement.delete')}</span></button>
            </>}
          </>}
          {!isClipCtx && (
            <>
              <div className="context-menu-sep" aria-hidden="true" />
              <div className="arrangement-grid-menu" onClick={event => event.stopPropagation()}>
                <span>{t('Grid & Snap')}</span>
                <DawSelect
                  compact
                  ariaLabel={t('Arrangement grid and snap')}
                  value={(props.timeline.gridMode ?? 'fixed') === 'fixed' ? String(props.timeline.gridDivision ?? 4) : (props.timeline.gridMode ?? 'fixed')}
                  onChange={value => {
                    if (value === 'off' || value.startsWith('auto-')) {
                      safeStorageSet('bdf_studio_grid_mode', value)
                      props.onTimelineChange({ ...props.timeline, gridMode: value as GridSnapMode })
                    } else {
                      const division = Number(value)
                      safeStorageSet('bdf_studio_grid_mode', 'fixed')
                      safeStorageSet('bdf_studio_grid_division', String(division))
                      props.onTimelineChange({ ...props.timeline, gridMode: 'fixed', gridDivision: division })
                    }
                  }}
                  options={[
                    { value: 'auto-narrow', label: t('Auto-Narrow') },
                    { value: 'auto-medium', label: t('Auto-Medium') },
                    { value: 'auto-wide', label: t('Auto-Wide') },
                    { value: 'off', label: t('Snap off') },
                    ...Array.from({ length: 16 }, (_, index) => ({ value: String(index + 1), label: t('{count} Cell/Beat', { count: index + 1 }) })),
                  ]}
                />
              </div>
            </>
          )}
        </div>
        )
      })()}
      {clipEditorTarget && props.audioEditorDock ? createPortal((() => {
        const track = props.project.tracks.find(item => item.id === clipEditorTarget.trackId)
        const clip = track?.clips.find(item => item.id === clipEditorTarget.clipId)
        if (!track || !clip) return null
        const target = { trackId: track.id, clipId: clip.id }
        const busy = Boolean(clipProcessing)
        const trackFrozen = Boolean(track.frozen)
        const clipLocked = busy || trackFrozen
        const visibleSeconds = tickDurationSeconds(props.project, clip.start_ticks, clip.duration_ticks || 0)
        const sourceOffsetSeconds = Math.max(0, secondsBetweenTicks(props.project, clip.start_ticks - (clip.offset_ticks || 0), clip.start_ticks))
        const sourceEndSeconds = sourceOffsetSeconds + visibleSeconds
        const waveform = waveforms[clip.path]
        const activeWarpMarkers = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds)
        const warpInputLength = warpInputSeconds(clip, visibleSeconds)
        const warpPreview = clip.warp_active && warpDragPreview?.clipId === clip.id ? warpDragPreview : null
        const warpPreviewIndex = warpPreview ? activeWarpMarkers.findIndex(item => item.id === warpPreview.markerId) : -1
        const singleSlidePreview = Boolean(warpPreview && warpPreviewIndex === 0 && isSingleWarpMarkerChain(activeWarpMarkers))
        const previewWarpMarkersBase = warpPreview && !singleSlidePreview
          ? activeWarpMarkers.map(item => {
            const groupTarget = warpPreview.targets?.[item.id]
            return item.id === warpPreview.markerId ? { ...item, target_seconds: warpPreview.targetSeconds } : (groupTarget !== undefined ? { ...item, target_seconds: groupTarget } : item)
          })
          : activeWarpMarkers
        const previewEndIsImplicit = isImplicitWarpEnd(activeWarpMarkers, warpInputLength)
        const previewEndMarkerId = activeWarpMarkers.length ? activeWarpMarkers[activeWarpMarkers.length - 1].id : ''
        const previewWarpMarkers = warpPreview && !singleSlidePreview && previewEndIsImplicit && warpPreview.markerId !== previewEndMarkerId
          ? withNaturalWarpEnd(previewWarpMarkersBase, warpInputLength)
          : previewWarpMarkersBase
        const previewGraphEnd = warpPreview && !singleSlidePreview ? Math.max(0, ...previewWarpMarkers.map(item => item.target_seconds)) : 0
        const editorTotalSeconds = Math.max(0.001, waveform?.durationSeconds || sourceEndSeconds, previewGraphEnd)
        const editorBounds = clipEditorBounds(clip, editorTotalSeconds)
        const xForEditorTime = (time: number) => ((time - editorBounds.start) / Math.max(0.001, editorBounds.span)) * 100
        const trimStartX = xForEditorTime(sourceOffsetSeconds)
        const trimEndX = xForEditorTime(sourceEndSeconds)
        const slidePreviewDelta = singleSlidePreview ? warpPreview!.targetSeconds - (clip.warp_slide_seconds || 0) : 0
        const remapPreviewTime = (outputTime: number) => {
          if (!warpPreview) return outputTime
          if (singleSlidePreview) return outputTime + slidePreviewDelta
          return warpMapSource(inverseWarpTarget(outputTime, activeWarpMarkers), previewWarpMarkers)
        }
        const waveformSamples: { xPct: number; peakL: number; peakR: number }[] = []
        if (waveform) {
          if (warpPreview) {
            const count = 300
            for (let index = 0; index < count; index++) {
              const baseTime = editorBounds.start + ((index + 0.5) / count) * editorBounds.span
              const center = Math.max(0, Math.min(waveform.peaks.length - 1, Math.floor((baseTime / Math.max(0.001, waveform.durationSeconds)) * waveform.peaks.length)))
              const prev = Math.max(0, center - 1)
              const nextBin = Math.min(waveform.peaks.length - 1, center + 1)
              const peakL = Math.max(waveform.leftPeaks[center] || 0, waveform.leftPeaks[prev] || 0, waveform.leftPeaks[nextBin] || 0)
              const peakR = Math.max(waveform.rightPeaks[center] || 0, waveform.rightPeaks[prev] || 0, waveform.rightPeaks[nextBin] || 0)
              const xPct = xForEditorTime(warpTargetToEditorTime(clip, remapPreviewTime(warpEditorTimeToTarget(clip, baseTime))))
              if (xPct >= -2 && xPct <= 102) waveformSamples.push({ xPct, peakL, peakR })
            }
            waveformSamples.sort((a, b) => a.xPct - b.xPct)
          } else {
            const first = Math.max(0, Math.floor((editorBounds.start / editorTotalSeconds) * waveform.peaks.length))
            const last = Math.min(waveform.peaks.length, Math.max(first + 1, Math.ceil(((editorBounds.start + editorBounds.span) / editorTotalSeconds) * waveform.peaks.length)))
            const count = 360
            for (let index = 0; index < count; index++) {
              const start = first + Math.floor((index / count) * (last - first))
              const end = Math.max(start + 1, first + Math.floor(((index + 1) / count) * (last - first)))
              let peakL = 0
              let peakR = 0
              for (let bin = start; bin < Math.min(last, end); bin++) {
                peakL = Math.max(peakL, waveform.leftPeaks[bin] || 0)
                peakR = Math.max(peakR, waveform.rightPeaks[bin] || 0)
              }
              waveformSamples.push({ xPct: ((index + 0.5) / count) * 100, peakL, peakR })
            }
          }
        }
        const liveBeatTimes = (clip.beat_times || []).map(time => warpTargetToEditorTime(clip, remapPreviewTime(time)))
        const liveDownbeatTimes = (clip.downbeat_times || []).map(time => warpTargetToEditorTime(clip, remapPreviewTime(time)))
        const suggestedWarpBeats = clip.warp_active ? unwarpedBeatSourceTimes(clip, warpInputLength)
          .filter(source => !activeWarpMarkers.some(item => Math.abs(item.source_seconds - source) < 0.025))
          .map(source => ({
            source,
            target: warpMapSource(source, previewWarpMarkers) + (isSingleWarpMarkerChain(previewWarpMarkers) ? (singleSlidePreview ? warpPreview!.targetSeconds : (clip.warp_slide_seconds || 0)) : 0),
          })) : []
        const clipAccent = clip.color || track.color || '#7c6bff'
        const playheadDeltaSec = props.playheadTicks >= clip.start_ticks
          ? secondsBetweenTicks(props.project, clip.start_ticks, props.playheadTicks)
          : -secondsBetweenTicks(props.project, props.playheadTicks, clip.start_ticks)
        const audioPlayheadX = xForEditorTime(sourceOffsetSeconds + playheadDeltaSec)
        const leftOuterPath = stereoEnvelopePolygonPath(waveformSamples, 'L', 50, 44, 1)
        const leftCorePath = stereoEnvelopePolygonPath(waveformSamples, 'L', 50, 44, 0.40)
        const rightOuterPath = stereoEnvelopePolygonPath(waveformSamples, 'R', 150, 44, 1)
        const rightCorePath = stereoEnvelopePolygonPath(waveformSamples, 'R', 150, 44, 0.40)
        const clipStartSeconds = ticksToSeconds(props.project, clip.start_ticks)
        const rulerMinSeconds = Math.max(0, clipStartSeconds + (editorBounds.start - sourceOffsetSeconds))
        const rulerMaxSeconds = Math.max(rulerMinSeconds, clipStartSeconds + (editorBounds.start + editorBounds.span - sourceOffsetSeconds))
        const rulerStartTick = Math.max(0, secondsToTicks(props.project, rulerMinSeconds))
        const rulerEndTick = Math.max(rulerStartTick, secondsToTicks(props.project, rulerMaxSeconds))
        const startBar = Math.max(0, barForTick(props.project, rulerStartTick))
        const endBar = Math.max(startBar, barForTick(props.project, rulerEndTick))
        const approxBeatSec = (60 / Math.max(20, props.project.bpm || 120)) * (4 / Math.max(1, props.project.time_signature?.denominator || 4))
        const rawBeatCount = editorBounds.span / Math.max(0.05, approxBeatSec)
        const beatStep = rawBeatCount > 36 ? 4 : rawBeatCount > 18 ? 2 : 1
        const audioRulerTicks: { label: string; xPct: number; isBar: boolean }[] = []
        for (let bar = startBar; bar <= endBar; bar++) {
          const barStart = ticksForBar(props.project, bar)
          const unit = beatUnitTicks(props.project, barStart)
          const sig = signatureAtTick(props.project, barStart)
          const beatsInBar = Math.max(1, sig.numerator)
          for (let beat = 0; beat < beatsInBar; beat++) {
            const isBar = beat === 0
            if (!isBar && beat % beatStep !== 0) continue
            const tick = barStart + beat * unit
            if (tick > rulerEndTick + unit * 0.1) break
            const timeSec = sourceOffsetSeconds + (ticksToSeconds(props.project, tick) - clipStartSeconds)
            const xPct = xForEditorTime(timeSec)
            if (xPct < 0 || xPct > 100) continue
            audioRulerTicks.push({ label: isBar ? String(bar + 1) : `${bar + 1}.${beat + 1}`, xPct, isBar })
          }
        }
        return (
          <div
            ref={clipEditorRef}
            className="audio-clip-editor v2-audio-editor"
            style={{ '--bdf-audio-accent': clipAccent } as React.CSSProperties}
            onClick={event => event.stopPropagation()}
          >
            <div className="audio-clip-editor-header v2-audio-titlebar">
              <div className="v2-audio-title-left">
                <span className="v2-clip-accent-pill" style={{ background: clipAccent }} aria-hidden="true" />
                <strong>{clip.label || t('Audio clip')}</strong>
                <span className="v2-audio-meta-sub">{track.name}</span>
                <span className="v2-audio-meta-sub mono">{visibleSeconds.toFixed(2)}s</span>
              </div>
              <div className="v2-audio-header-right">
                <button
                  type="button"
                  className="v2-audio-analyze-btn"
                  disabled={clipLocked}
                  onClick={() => { void processClip(target, 'analyze_tempo') }}
                >
                  {clipProcessing === 'analyze_tempo' ? t('Analyzing…') : t('Analyze Tempo')}
                </button>
                <button
                  ref={audioToolsTriggerRef}
                  type="button"
                  className={`v2-audio-tools-trigger ${audioToolsOpen ? 'active' : ''}`}
                  aria-expanded={audioToolsOpen}
                  onClick={() => setAudioToolsOpen(open => !open)}
                >
                  {t('Tempo & Speed')}
                </button>
                <div className="audio-clip-editor-meta">
                  <span className="v2-audio-bpm-badge mono" title={t('Clip detected tempo vs project tempo')}>
                    {clip.analyzed_bpm ? `${t('Original tempo')} ${clip.analyzed_bpm.toFixed(1)}` : t('No BPM')}
                    {' / '}
                    {`${t('Project')} ${props.project.bpm.toFixed(1)} BPM`}
                  </span>
                  <button
                    type="button"
                    className="v2-clip-close-btn"
                    aria-label={t('Close')}
                    title={t('Close Audio Editor')}
                    onClick={() => setClipEditorTarget(null)}
                  >
                    <X size={14} strokeWidth={1.9} aria-hidden="true" />
                    <span className="sr-only">{t('Close')}</span>
                  </button>
                </div>
              </div>
            </div>
            {audioToolsOpen && (
              <div ref={audioToolsPopoverRef} className="v2-audio-tools-popover" onClick={event => event.stopPropagation()}>
                <div className="audio-clip-secondary-controls">
                  <label>
                    BPM
                    <input key={`panel-bpm-${clip.id}:${clip.analyzed_bpm ?? 'blank'}`} ref={bpmInputRef} type="text" inputMode="decimal" defaultValue={clip.analyzed_bpm ?? ''} placeholder="—" disabled={clipLocked} />
                    <button type="button" disabled={clipLocked} onClick={() => applyManualClipBpm(target)}>{t('Set')}</button>
                    <button type="button" disabled={clipLocked || clip.analyzed_bpm == null} onClick={() => applyManualClipBpm(target, true)}>{t('Clear')}</button>
                  </label>
                  <button type="button" disabled={clipLocked || !clip.analyzed_bpm} onClick={() => { void processClip(target, 'align_tempo') }}>{clipProcessing === 'align_tempo' ? t('Aligning…') : t('Align project BPM')}</button>
                  <label>
                    {t('Speed %')}
                    <input key={`panel-speed-${clip.id}`} ref={stretchInputRef} type="text" inputMode="numeric" defaultValue="125" disabled={clipLocked} />
                    <button type="button" disabled={clipLocked} onClick={() => timeStretchFromInput(target)}>{clipProcessing === 'time_stretch' ? t('Stretching…') : t('Apply')}</button>
                  </label>
                </div>
                <div className="audio-clip-editor-note">{t('Non-destructive proxy warp: drag the ruler to pan/zoom, double-click the waveform or press Ctrl/⌘+I to insert markers, drag a lone start marker to slide audio, drag interior/end markers (Ctrl/⌘ bypasses snap), double-click interior markers to delete. Other bake actions require Warp off. Stem extraction sends the audible segment to ACE-Step.').split('Ctrl/⌘+I').join(bindingHint('arrangement.insert-warp-marker'))}</div>
              </div>
            )}
            <div className="audio-clip-editor-body v2-audio-body">
              <div className="audio-clip-sidebar audio-clip-editor-controls">
                <div className="v2-audio-card v2-audio-knobs-card">
                  <div className="audio-knob-row">
                    <div className="audio-knob-cell v2-knob-horiz">
                      <DawKnob
                        size={32}
                        min={-24}
                        max={12}
                        step={0.5}
                        defaultValue={0}
                        bipolar
                        disabled={clipLocked}
                        value={clip.gain_db || 0}
                        label=""
                        ariaLabel={t('Clip gain dB')}
                        onChange={value => {
                          if (trackFrozen) return
                          setGainDraft(String(value))
                          updateClipGain(target, value)
                        }}
                      />
                      <div className="v2-knob-meta">
                        <div className="audio-knob-input-row v2-audio-inline-val">
                          <input
                            key={`panel-gain-${clip.id}`}
                            type="text"
                            inputMode="decimal"
                            disabled={clipLocked}
                            value={gainDraft}
                            onFocus={() => {
                              gainInputFocusedRef.current = true
                            }}
                            onBlur={() => {
                              gainInputFocusedRef.current = false
                              if (trackFrozen) {
                                setGainDraft(String(clip.gain_db || 0))
                                return
                              }
                              const trimmed = gainDraft.trim()
                              const parsed = Number(trimmed)
                              if (trimmed !== '' && trimmed !== '-' && trimmed !== '.' && trimmed !== '-.' && Number.isFinite(parsed)) {
                                const clamped = Math.max(-24, Math.min(12, parsed))
                                if (clamped !== (clip.gain_db || 0)) updateClipGain(target, clamped)
                                setGainDraft(String(clamped))
                              } else {
                                setGainDraft(String(clip.gain_db || 0))
                              }
                            }}
                            onChange={event => {
                              if (trackFrozen) return
                              const raw = event.target.value
                              setGainDraft(raw)
                              const trimmed = raw.trim()
                              if (trimmed !== '' && trimmed !== '-' && trimmed !== '.' && trimmed !== '-.' && !trimmed.endsWith('.')) {
                                const parsed = Number(trimmed)
                                if (Number.isFinite(parsed)) updateClipGain(target, Math.max(-24, Math.min(12, parsed)))
                              }
                            }}
                          />
                          <span className="audio-knob-unit">dB</span>
                        </div>
                        <span className="v2-knob-sublabel">{t('Gain')}</span>
                      </div>
                    </div>
                    <div className="audio-knob-cell v2-knob-horiz">
                      <DawKnob
                        size={32}
                        min={-24}
                        max={24}
                        step={0.5}
                        defaultValue={0}
                        bipolar
                        disabled={clipLocked}
                        value={pitchShiftDraft}
                        label=""
                        ariaLabel={t('Pitch shift semitones')}
                        onChange={value => {
                          if (trackFrozen) return
                          setPitchShiftDraft(value)
                          if (pitchShiftInputRef.current) pitchShiftInputRef.current.value = String(value)
                        }}
                      />
                      <div className="v2-knob-meta">
                        <div className="audio-knob-input-row v2-audio-inline-val">
                          <input
                            key={`panel-pitch-${clip.id}`}
                            ref={pitchShiftInputRef}
                            type="text"
                            inputMode="decimal"
                            disabled={clipLocked}
                            defaultValue="0"
                            onChange={event => {
                              if (trackFrozen) return
                              const trimmed = event.target.value.trim()
                              if (trimmed === '' || trimmed === '-' || trimmed === '.' || trimmed === '-.') return
                              const v = Number(trimmed)
                              if (Number.isFinite(v)) setPitchShiftDraft(Math.max(-24, Math.min(24, v)))
                            }}
                            onKeyDown={event => {
                              if (!isImeComposing(event) && event.key === 'Enter' && !clipLocked) pitchShiftFromInput(target)
                            }}
                          />
                          <span className="audio-knob-unit">{t('st')}</span>
                          <button type="button" className="v2-audio-micro-apply" disabled={clipLocked} onClick={() => pitchShiftFromInput(target)}>{clipProcessing === 'pitch_shift' ? '…' : t('Apply')}</button>
                        </div>
                        <span className="v2-knob-sublabel">{t('Pitch')}</span>
                      </div>
                    </div>
                    <div className="audio-knob-cell v2-knob-horiz">
                      <DawKnob
                        size={32}
                        min={-12}
                        max={12}
                        step={0.5}
                        defaultValue={0}
                        bipolar
                        disabled={clipLocked}
                        value={formantShiftDraft}
                        label=""
                        ariaLabel={t('Formant shift semitones')}
                        onChange={value => {
                          if (trackFrozen) return
                          setFormantShiftDraft(value)
                          if (formantShiftInputRef.current) formantShiftInputRef.current.value = String(value)
                        }}
                      />
                      <div className="v2-knob-meta">
                        <div className="audio-knob-input-row v2-audio-inline-val">
                          <input
                            key={`panel-formant-${clip.id}`}
                            ref={formantShiftInputRef}
                            type="text"
                            inputMode="decimal"
                            disabled={clipLocked}
                            defaultValue="0"
                            onChange={event => {
                              if (trackFrozen) return
                              const trimmed = event.target.value.trim()
                              if (trimmed === '' || trimmed === '-' || trimmed === '.' || trimmed === '-.') return
                              const v = Number(trimmed)
                              if (Number.isFinite(v)) setFormantShiftDraft(Math.max(-12, Math.min(12, v)))
                            }}
                            onKeyDown={event => {
                              if (!isImeComposing(event) && event.key === 'Enter' && !clipLocked) formantShiftFromInput(target)
                            }}
                          />
                          <span className="audio-knob-unit">{t('st')}</span>
                          <button type="button" className="v2-audio-micro-apply" disabled={clipLocked} onClick={() => formantShiftFromInput(target)}>{clipProcessing === 'formant_shift' ? '…' : t('Apply')}</button>
                        </div>
                        <span className="v2-knob-sublabel">{t('Formant')}</span>
                      </div>
                    </div>
                  </div>
                </div>

                <div className="v2-audio-card v2-audio-actions-card">
                  <div className="audio-sidebar-actions">
                    <button type="button" disabled={clipLocked} onClick={() => { void processClip(target, 'normalize') }}>{clipProcessing === 'normalize' ? t('Normalizing…') : t('Normalize -3dB')}</button>
                    <button type="button" disabled={clipLocked} onClick={() => { void processClip(target, 'reverse') }}>{clipProcessing === 'reverse' ? t('Reversing…') : t('Reverse')}</button>
                  </div>
                </div>

                <div className="v2-audio-card v2-audio-warp-card">
                  <div className="v2-audio-card-head">
                    <span className="v2-audio-card-label">{t('Warp')}</span>
                    <SegmentedControl
                      ariaLabel={t('Warp toggle')}
                      disabled={clipLocked}
                      value={clip.warp_active ? 'on' : 'off'}
                      options={[
                        { value: 'off', label: t('Off') },
                        { value: 'on', label: t('ON') },
                      ]}
                      onChange={val => {
                        if ((val === 'on') !== Boolean(clip.warp_active)) {
                          void applyWarp(target, { enabled: val === 'on' }, 'warp_toggle')
                        }
                      }}
                    />
                  </div>
                  <div className="v2-audio-mode-row">
                    <span className="v2-audio-field-label">{t('Mode')}</span>
                    <DawSelect
                      compact
                      disabled={clipLocked}
                      selectClassName="clip-warp-mode-select"
                      ariaLabel={t('Warp mode')}
                      value={normalizeWarpMode(clip.warp_mode)}
                      options={[
                        { value: 'crisp', label: t('Crisp') },
                        { value: 'mixed', label: t('Mixed') },
                        { value: 'smooth', label: t('Smooth') },
                      ]}
                      onChange={value => { void applyWarp(target, { mode: value }, 'warp_mode') }}
                    />
                  </div>
                  <div className="v2-audio-warp-btns">
                    <button type="button" className="v2-audio-sync-btn" disabled={clipLocked || !(clip.downbeat_times || []).length} onClick={async () => {
                      const targetProjectId = props.project.id
                      const epoch = projectEpochRef.current
                      const custom = (clip.warp_markers || []).some(item => Math.abs(item.source_seconds - item.target_seconds) > 0.0005)
                      if (custom) {
                        const confirmed = await dawConfirm(t('Sync to Project overwrites existing warp marker positions. Continue?'))
                        if (!confirmed || projectIdRef.current !== targetProjectId || projectEpochRef.current !== epoch) return
                      }
                      void applyWarp(target, { sync_project: true }, 'warp_sync')
                    }}>{clipProcessing === 'warp_sync' ? t('Syncing…') : t('Sync to Project')}</button>
                    <button type="button" className="v2-audio-reset-btn" disabled={clipLocked || !(clip.warp_markers || []).length} onClick={() => { void applyWarp(target, { reset: true }, 'warp_reset') }}>{clipProcessing === 'warp_reset' ? '…' : t('Reset')}</button>
                  </div>
                </div>

                <div className="v2-audio-card v2-audio-ai-card">
                  <span className="v2-audio-card-label">{t('AI Tools')}</span>
                  <button type="button" disabled={busy} onClick={() => { void vocalToMidi(target) }}>{clipProcessing === 'vocal_to_midi' ? t('Converting…') : t('Audio to MIDI')}</button>
                  <div className="v2-audio-stem-row">
                    <DawSelect
                      compact
                      selectClassName="clip-extract-stem-select"
                      ariaLabel={t('Extract stem')}
                      value={clipExtractTrack}
                      options={ACESTEP_STEM_TRACKS.map(name => ({ value: name, label: t(name.replace('_', ' ')) }))}
                      onChange={value => setClipExtractTrack(value)}
                    />
                    <button type="button" disabled={busy} onClick={() => { void extractStemFromClip(target, clip) }}>{clipProcessing === 'extract_stem' ? t('Queueing…') : t('Extract')}</button>
                  </div>
                </div>
              </div>

              <div className="audio-clip-main v2-audio-main">
                <div className="audio-clip-ruler" title={t('Drag horizontally to pan, vertically to zoom, or Ctrl/⌘+wheel to zoom')} onPointerDown={event => beginClipEditorRulerDrag(event, clip, editorTotalSeconds)} onWheel={event => clipEditorWheel(event, clip, editorTotalSeconds)}>
                  {audioRulerTicks.map(tick => (
                    <span key={tick.label} className={`v2-audio-ruler-tick ${tick.isBar ? 'bar' : ''}`} style={{ left: `${tick.xPct}%` }}>{tick.label}</span>
                  ))}
                  {!trackFrozen && trimStartX >= -1 && trimStartX <= 101 ? <i className="clip-trim-flag clip-trim-start" title={t('Drag to trim or re-extend clip start')} style={{ left: `${Math.max(0, Math.min(100, trimStartX))}%` }} onPointerDown={event => beginClipEditorTrimDrag(event, target, clip, 'start', editorTotalSeconds)} /> : null}
                  {!trackFrozen && trimEndX >= -1 && trimEndX <= 101 ? <i className="clip-trim-flag clip-trim-end" title={t('Drag to trim or re-extend clip end')} style={{ left: `${Math.max(0, Math.min(100, trimEndX))}%` }} onPointerDown={event => beginClipEditorTrimDrag(event, target, clip, 'end', editorTotalSeconds)} /> : null}
                </div>
                <div className="audio-clip-waveform v2-audio-waveform" title={t('Full source waveform with the audible trim range; double-click to add a warp marker; middle-drag to pan')} onDoubleClick={event => addWarpMarkerAt(event, target, clip, visibleSeconds, editorTotalSeconds)} onContextMenu={event => openWarpContextMenu(event, target, clip, visibleSeconds, editorTotalSeconds)} onPointerDown={event => beginClipEditorMiddlePan(event, clip, editorTotalSeconds)} onWheel={event => clipEditorWheel(event, clip, editorTotalSeconds)}>
                  {trimStartX > 0 ? <div className="clip-editor-outside-trim clip-editor-outside-left" style={{ width: `${Math.min(100, trimStartX)}%` }} /> : null}
                  {trimEndX < 100 ? <div className="clip-editor-outside-trim clip-editor-outside-right" style={{ left: `${Math.max(0, trimEndX)}%` }} /> : null}
                  {waveform ? (
                    <svg className="v2-audio-wave-svg" viewBox="0 0 1000 200" preserveAspectRatio="none" aria-hidden="true">
                      {audioRulerTicks.map(tick => (
                        <line
                          key={`grid-${tick.label}`}
                          x1={(tick.xPct * 10).toFixed(1)}
                          y1={0}
                          x2={(tick.xPct * 10).toFixed(1)}
                          y2={200}
                          stroke={tick.isBar ? 'rgba(255,255,255,0.08)' : 'rgba(255,255,255,0.03)'}
                          strokeWidth="1"
                        />
                      ))}
                      <line x1={0} y1={50} x2={1000} y2={50} stroke={clipAccent} strokeOpacity={0.34} strokeWidth="0.9" />
                      <line x1={0} y1={150} x2={1000} y2={150} stroke={clipAccent} strokeOpacity={0.34} strokeWidth="0.9" />
                      {leftOuterPath && <path d={leftOuterPath} fill={clipAccent} fillOpacity={0.86} stroke={clipAccent} strokeWidth={0.4} strokeOpacity={0.95} />}
                      {leftCorePath && <path d={leftCorePath} fill="#ffffff" fillOpacity={0.14} stroke="none" />}
                      {rightOuterPath && <path d={rightOuterPath} fill={clipAccent} fillOpacity={0.86} stroke={clipAccent} strokeWidth={0.4} strokeOpacity={0.95} />}
                      {rightCorePath && <path d={rightCorePath} fill="#ffffff" fillOpacity={0.14} stroke="none" />}
                    </svg>
                  ) : waveformFailures[clip.path] ? (
                    <span className="v2-audio-loading">
                      {t('Waveform unavailable')}
                      {' '}
                      <button type="button" className="mini-action" onClick={event => { event.stopPropagation(); retryWaveform(clip.path) }}>{t('Retry')}</button>
                    </span>
                  ) : (
                    <span className="v2-audio-loading">{t('Loading waveform…')}</span>
                  )}
                  {liveBeatTimes.map((time, index) => {
                    const x = xForEditorTime(time)
                    return x >= 0 && x <= 100 ? <u key={`b${index}`} style={{ left: `${x}%` }} /> : null
                  })}
                  {liveDownbeatTimes.map((time, index) => {
                    const x = xForEditorTime(time)
                    return x >= 0 && x <= 100 ? <s key={`d${index}`} style={{ left: `${x}%` }} /> : null
                  })}
                  {suggestedWarpBeats.map((beat, index) => {
                    const x = xForEditorTime(warpTargetToEditorTime(clip, beat.target))
                    return x >= 0 && x <= 100 ? <button type="button" key={`suggest-${index}`} className="warp-beat-suggestion" disabled={clipLocked} title={t('Insert warp marker at analyzed beat {time}s', { time: beat.source.toFixed(3) })} style={{ left: `${x}%` }} onPointerDown={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()} onClick={event => { event.stopPropagation(); addSuggestedWarpMarker(target, clip, visibleSeconds, beat.source) }} /> : null
                  })}
                  {clip.warp_active && activeWarpMarkers.map(marker => {
                    const markerIndexForDisplay = activeWarpMarkers.findIndex(item => item.id === marker.id)
                    const baseTarget = displayWarpTarget(clip, marker, markerIndexForDisplay, activeWarpMarkers.length)
                    const semanticTarget = warpPreview && !singleSlidePreview ? (previewWarpMarkers.find(item => item.id === marker.id)?.target_seconds ?? baseTarget) : baseTarget
                    const preview = warpDragPreview?.clipId === clip.id && warpDragPreview.markerId === marker.id ? warpDragPreview.targetSeconds : semanticTarget
                    const rawX = xForEditorTime(warpTargetToEditorTime(clip, preview))
                    const x = Math.max(0, Math.min(100, rawX))
                    const index = warpMarkersFor(clip, visibleSeconds).sort((a, b) => a.source_seconds - b.source_seconds).findIndex(item => item.id === marker.id)
                    const isEnd = index === warpMarkersFor(clip, visibleSeconds).length - 1
                    const keepSlideHandleVisible = markerIndexForDisplay === 0 && activeWarpMarkers.length === 2
                    const isDraggingMarker = warpDragPreview?.clipId === clip.id && warpDragPreview.markerId === marker.id
                    return keepSlideHandleVisible || (rawX >= -1 && rawX <= 101) ? <span key={marker.id} className={`warp-marker${isEnd ? ' warp-marker-end' : ''}${warpMarkerSelection?.clipId === clip.id && warpMarkerSelection.ids.includes(marker.id) ? ' selected' : ''}${isDraggingMarker ? ' dragging' : ''}`} title={t('Warp marker source {source}s → target {target}s; drag the single start marker to slide audio, or drag interior/end markers, double-click interior markers to delete', { source: marker.source_seconds.toFixed(3), target: preview.toFixed(3) })} style={{ left: `${x}%` }} onPointerDown={event => beginWarpMarkerDrag(event, target, clip, marker, visibleSeconds, editorTotalSeconds)} onClick={event => selectWarpMarker(event, clip, marker, visibleSeconds)} onDoubleClick={event => deleteWarpMarker(event, target, clip, marker, visibleSeconds)} onContextMenu={event => openWarpContextMenu(event, target, clip, visibleSeconds, editorTotalSeconds, marker)} /> : null
                  })}
                  {audioPlayheadX >= 0 && audioPlayheadX <= 100 && <div className="v2-audio-playhead" style={{ left: `${audioPlayheadX}%` }} aria-hidden="true" />}
                  <em style={{ left: `${trimStartX}%`, width: `${Math.min(1, Math.max(0, clip.fade_in_ticks || 0) / Math.max(1, clip.duration_ticks || 1)) * (visibleSeconds / Math.max(0.001, editorBounds.span)) * 100}%` }} />
                  <b style={{ left: `${trimEndX - Math.min(1, Math.max(0, clip.fade_out_ticks || 0) / Math.max(1, clip.duration_ticks || 1)) * (visibleSeconds / Math.max(0.001, editorBounds.span)) * 100}%`, width: `${Math.min(1, Math.max(0, clip.fade_out_ticks || 0) / Math.max(1, clip.duration_ticks || 1)) * (visibleSeconds / Math.max(0.001, editorBounds.span)) * 100}%` }} />
                </div>
                <div className="v2-audio-zoom-bar" onClick={event => event.stopPropagation()}>
                  <div className="v2-audio-pan-wrap">
                    <span className="v2-audio-bar-label">{t('Scroll')}</span>
                    <DawSlider
                      className="v2-audio-pan-slider"
                      ariaLabel={t('Scroll audio waveform')}
                      min={0}
                      max={Math.max(0.001, editorTotalSeconds - editorBounds.span)}
                      step={0.01}
                      disabled={editorBounds.span >= editorTotalSeconds - 0.001}
                      value={Math.max(0, Math.min(Math.max(0, editorTotalSeconds - editorBounds.span), editorBounds.start))}
                      showValue={false}
                      onChange={nextStart => setClipEditorViews(current => ({
                        ...current,
                        [clip.id]: { start: nextStart, zoom: current[clip.id]?.zoom ?? 1 },
                      }))}
                    />
                  </div>
                  <div className="v2-audio-zoom-wrap">
                    <span className="v2-audio-bar-label">{t('Zoom')}</span>
                    <DawSlider
                      ariaLabel={t('Zoom audio waveform')}
                      min={1}
                      max={16}
                      step={0.1}
                      defaultValue={1}
                      value={clipEditorViews[clip.id]?.zoom ?? 1}
                      showValue={false}
                      onChange={nextZoom => setClipEditorViews(current => {
                        const prev = current[clip.id] || { start: 0, zoom: 1 }
                        const nextSpan = editorTotalSeconds / Math.max(1, nextZoom)
                        const maxStart = Math.max(0, editorTotalSeconds - nextSpan)
                        return { ...current, [clip.id]: { start: Math.max(0, Math.min(maxStart, prev.start)), zoom: nextZoom } }
                      })}
                    />
                    <span className="v2-audio-zoom-readout mono">{(clipEditorViews[clip.id]?.zoom ?? 1).toFixed(1)}×</span>
                  </div>
                </div>
              </div>
            </div>
            {!trackFrozen && clipEditorMenu && clipEditorMenu.clipId === clip.id && clipEditorMenu.trackId === track.id ? <div ref={clipEditorMenuRef} className="warp-context-menu" style={{ left: Math.max(8, Math.min(clipEditorMenu.x, Math.max(8, window.innerWidth - 200))), top: Math.max(8, Math.min(clipEditorMenu.y, Math.max(8, window.innerHeight - 150))) }} onPointerDown={event => event.stopPropagation()} onClick={event => event.stopPropagation()}>
              <button type="button" onClick={() => { insertWarpMarker(target, clip, visibleSeconds, clipEditorMenu.targetSeconds); setClipEditorMenu(null) }}>{t('Insert warp marker')}</button>
              {clipEditorMenu.markerId && (() => {
                const markerIndex = activeWarpMarkers.findIndex(item => item.id === clipEditorMenu.markerId)
                return markerIndex > 0 && markerIndex < activeWarpMarkers.length - 1
              })() ? <button type="button" onClick={() => {
                const marker = activeWarpMarkers.find(item => item.id === clipEditorMenu.markerId)
                if (marker) removeWarpMarker(target, clip, marker, visibleSeconds)
                setClipEditorMenu(null)
              }}>{t('Delete warp marker')}</button> : null}
              <button type="button" onClick={() => { void applyWarp(target, { set_clip_start: clipEditorMenu.targetSeconds }, 'set_clip_start'); setClipEditorMenu(null) }}>{t('Set as clip start')}</button>
              <button type="button" onClick={() => { void applyWarp(target, { reset: true }, 'warp_reset'); setClipEditorMenu(null) }}>{t('Reset all warp markers')}</button>
            </div> : null}
          </div>
        )
      })(), props.audioEditorDock) : null}
      {(clipToolError || clipToolNotice) && <div className="arrangement-tool-feedback" role="status">
        {clipToolError && <div className="clip-tool-error">{clipToolError}</div>}
        {clipToolNotice && <div className="clip-tool-notice">{clipToolNotice}</div>}
      </div>}
      </div>
    </div>
  )
}
