import type { Project, Track, VocalClip } from './types'
import { bpmAt, normalizedSignatureMap, normalizedTempoMap } from './tempo'

function numberText(value: number): string {
  if (value === 0) return '0'
  const text = value.toFixed(9).replace(/0+$/, '').replace(/\.$/, '')
  return text && text !== '-0' ? text : '0'
}

export function canonicalJson(value: any): string {
  if (value === null || value === undefined) return 'null'
  if (typeof value === 'string') return JSON.stringify(value)
  if (typeof value === 'number') return numberText(value)
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`
  return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(',')}}`
}

export function fnv1a64(text: string): string {
  let value = 0xcbf29ce484222325n
  const prime = 0x100000001b3n
  const mask = 0xffffffffffffffffn
  for (const byte of new TextEncoder().encode(text)) {
    value ^= BigInt(byte)
    value = (value * prime) & mask
  }
  return value.toString(16).padStart(16, '0')
}

function normalizeNoteForFingerprint(note: any): Record<string, any> {
  const lyricVerses: Record<string, string> = {}
  if (note.lyric_verses && typeof note.lyric_verses === 'object') {
    for (const [key, value] of Object.entries(note.lyric_verses)) {
      if (value !== undefined && value !== null) lyricVerses[String(key)] = String(value)
    }
  }
  return {
    start_ticks: Math.trunc(Number(note.start_ticks ?? 0)),
    duration_ticks: Math.trunc(Number(note.duration_ticks ?? 1)),
    pitch: Math.trunc(Number(note.pitch ?? 60)),
    lyric: String(note.lyric ?? ''),
    lyric_verses: lyricVerses,
    language: note.language ?? null,
    velocity: Math.trunc(Number(note.velocity ?? 90)),
    phonemes: Array.isArray(note.phonemes)
      ? note.phonemes.map((phoneme: any) => ({
          symbol: String(phoneme.symbol ?? ''),
          start_ms: Number(phoneme.start_ms ?? 0),
          duration_ms: Number(phoneme.duration_ms ?? 0),
          is_vowel: Boolean(phoneme.is_vowel ?? false),
          locked: Boolean(phoneme.locked ?? false),
        }))
      : [],
    pitch_curve: Array.isArray(note.pitch_curve)
      ? note.pitch_curve.map((point: any) => ({
          offset_ms: Number(point.offset_ms ?? 0),
          cents: Number(point.cents ?? 0),
        }))
      : [],
    pitch_snap_first: Boolean(note.pitch_snap_first ?? true),
    pitch_modulation: Number(note.pitch_modulation ?? 1),
    vibrato: note.vibrato == null
      ? null
      : {
          start_ratio: Number(note.vibrato.start_ratio ?? 0.55),
          depth_cents: Number(note.vibrato.depth_cents ?? 35),
          frequency_hz: Number(note.vibrato.frequency_hz ?? 5.4),
          phase: Number(note.vibrato.phase ?? 0),
          attack_ratio: Number(note.vibrato.attack_ratio ?? 0),
          release_ratio: Number(note.vibrato.release_ratio ?? 0),
        },
    techniques: Array.isArray(note.techniques) ? note.techniques.map(String) : [],
  }
}

export function vocalRenderInputHash(project: Project, track: Track): string {
  const disabledClipIds = new Set((((track as any).vocal_clips || []) as any[]).filter(clip => clip.disabled).map(clip => clip.id))
  const disabledSpans = (((track as any).vocal_clips || []) as any[])
    .filter(clip => clip.disabled)
    .map(clip => [Number(clip.start_ticks), Number(clip.start_ticks) + Number(clip.duration_ticks)])
  const notes = [...track.notes]
    .filter(note => !(note as any).clip_id || !disabledClipIds.has((note as any).clip_id))
    .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
    .map(normalizeNoteForFingerprint)
  const breaths = [...((track as any).breaths || [])]
    .filter((breath: any) => !disabledSpans.some(([start, end]) => Number(breath.start_ticks) >= start && Number(breath.start_ticks) < end))
    .sort((a: any, b: any) => a.start_ticks - b.start_ticks || a.duration_ticks - b.duration_ticks || String(a.id).localeCompare(String(b.id)))
    .map((breath: any) => ({
      start_ticks: Math.trunc(Number(breath.start_ticks ?? 0)),
      duration_ticks: Math.trunc(Number(breath.duration_ticks ?? 120)),
      intensity: Number(breath.intensity ?? 1),
      timbre: String(breath.timbre ?? 'natural'),
    }))
  const tempoMap: { ticks: number; bpm: number; curve?: 'step' | 'linear'; curve_mid_bpm: number | null }[] = []
  for (const point of [...(project.tempo_map || [])].filter(point => point.ticks > 0).sort((a, b) => a.ticks - b.ticks)) {
    const normalized = { ticks: Math.trunc(point.ticks), bpm: Math.min(360, Math.max(1, point.bpm)), curve: point.curve || 'step' as const, curve_mid_bpm: point.curve_mid_bpm ?? null }
    if (tempoMap.length && tempoMap[tempoMap.length - 1].ticks === normalized.ticks) tempoMap[tempoMap.length - 1] = normalized
    else tempoMap.push(normalized)
  }
  tempoMap.unshift({ ticks: 0, bpm: Math.min(360, Math.max(1, project.bpm)), curve: 'step', curve_mid_bpm: null })
  const automation = { ...(track.automation as any) }
  const activeClips = (((track as any).vocal_clips || []) as any[])
    .filter(clip => !clip.disabled)
    .sort((a: any, b: any) => (Number(a.start_ticks) - Number(b.start_ticks)) || String(a.id).localeCompare(String(b.id)))
  for (const lane of ['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender'] as const) {
    const byTick = new Map<number, any>()
    for (const point of (automation[lane] || []) as any[]) byTick.set(Math.trunc(Number(point.ticks)), point)
    for (const clip of activeClips) {
      const clipStart = Number(clip.start_ticks)
      const clipEnd = clipStart + Number(clip.duration_ticks)
      for (const point of (((clip.automation || {})[lane] || []) as any[])) {
        const ptTicks = Number(point.ticks)
        if (ptTicks >= clipStart && ptTicks <= clipEnd) byTick.set(Math.trunc(ptTicks), point)
      }
    }
    const merged = Array.from(byTick.values()).sort((a: any, b: any) => Number(a.ticks) - Number(b.ticks))
    if (lane === 'gender' && merged.length === 0) {
      delete automation.gender
    } else {
      automation[lane] = merged
    }
  }
  delete automation.volume
  delete automation.pan
  if (!automation.gender?.length) delete automation.gender
  for (const key of Object.keys(automation)) {
    automation[key] = (automation[key] || []).map((point: any) => {
      const copy: Record<string, any> = {
        ticks: Math.trunc(Number(point.ticks ?? 0)),
        value: Number(point.value ?? 0),
        curve: String(point.curve || 'linear'),
      }
      if (point.voiced != null) copy.voiced = Boolean(point.voiced)
      if (point.absolute_pitch != null) copy.absolute_pitch = Number(point.absolute_pitch)
      return copy
    })
  }
  const payload: Record<string, any> = {
    automation,
    breaths,
    language: track.language,
    notes,
    ppq: project.ppq,
    reference_voice_path: track.reference_voice_path ?? null,
    tempo_map: tempoMap,
    voice_id: (track as any).voice_id ?? null,
    unison_enabled: Boolean((track as any).unison_enabled),
    unison_offset_ms: Number((track as any).unison_offset_ms ?? 12),
    unison_spread: Number((track as any).unison_spread ?? 0.5),
    unison_voices: (((track as any).unison_voices || []) as any[]).map(voice => ({
      voice_id: String(voice.voice_id ?? 'zero-shot-reference'),
      reference_voice_path: voice.reference_voice_path ?? null,
      gain: Number(voice.gain ?? 1),
    })),
  }
  const controlMode = (track as any).vocal_control_mode || 'auto'
  if (controlMode !== 'auto') payload.vocal_control_mode = controlMode
  const pitchShift = Math.trunc(Number((track as any).vocal_pitch_shift || 0))
  if (pitchShift !== 0) payload.vocal_pitch_shift = pitchShift
  if (Boolean((track as any).vocal_auto_shift)) payload.vocal_auto_shift = true
  const vocalEngine = (track as any).vocal_engine || 'auto'
  if (vocalEngine !== 'auto') payload.vocal_engine = vocalEngine
  const dsVb = String((track as any).diffsinger_voicebank_id || '')
  if (dsVb) payload.diffsinger_voicebank_id = dsVb
  const dsVoc = String((track as any).diffsinger_vocoder_id || '')
  if (dsVoc) payload.diffsinger_vocoder_id = dsVoc
  const dsMix = (track as any).diffsinger_speaker_mix
  if (dsMix && typeof dsMix === 'object' && Object.keys(dsMix).length > 0) {
    const cleanMix: Record<string, number> = {}
    for (const key of Object.keys(dsMix).sort()) cleanMix[key] = Number(dsMix[key])
    payload.diffsinger_speaker_mix = cleanMix
  }
  const dsSteps = Math.trunc(Number((track as any).diffsinger_steps ?? 20))
  if (dsSteps !== 20) payload.diffsinger_steps = dsSteps
  const dsDepth = Number((track as any).diffsinger_depth ?? 1)
  if (Math.abs(dsDepth - 1) > 1e-9) payload.diffsinger_depth = dsDepth
  const dsLang = String((track as any).diffsinger_language || '')
  if (dsLang) payload.diffsinger_language = dsLang
  return fnv1a64(canonicalJson(payload))
}


type FingerprintTempoPoint = { ticks: number; bpm: number; curve?: 'step' | 'linear'; curve_mid_bpm?: number | null }

function rawCurveBpmAt(startBpm: number, endBpm: number, ratio: number, curveMidBpm: number): number {
  const control = Math.min(360, Math.max(1, 2 * curveMidBpm - 0.5 * (startBpm + endBpm)))
  const curved = (1 - ratio) ** 2 * startBpm + 2 * (1 - ratio) * ratio * control + ratio ** 2 * endBpm
  return Math.min(360, Math.max(1, curved))
}

function curvedTempoTickScale(points: FingerprintTempoPoint[], offsetTicks: number): number {
  for (let index = 1; index < points.length; index += 1) {
    const previous = points[index - 1]
    const point = points[index]
    if (point.curve === 'linear' && point.curve_mid_bpm != null && Math.trunc(point.ticks) > Math.trunc(offsetTicks)) {
      const span = Math.trunc(point.ticks) - Math.trunc(previous.ticks)
      if (span > 0 && span % 64 !== 0) return 64
    }
  }
  return 1
}

function expandedExactTempoMap(points: FingerprintTempoPoint[], tickScale = 1, offsetTicks = 0): FingerprintTempoPoint[] | null {
  const expanded: FingerprintTempoPoint[] = [{ ...points[0], ticks: Math.trunc(points[0].ticks) * tickScale }]
  for (let index = 1; index < points.length; index += 1) {
    const previous = points[index - 1]
    const point = points[index]
    if (point.curve === 'linear' && point.curve_mid_bpm != null && Math.trunc(point.ticks) <= Math.trunc(offsetTicks)) {
      expanded.push({ ...point, ticks: Math.trunc(point.ticks) * tickScale })
    } else if (point.curve === 'linear' && point.curve_mid_bpm != null) {
      const scaledStart = Math.trunc(previous.ticks) * tickScale
      const scaledEnd = Math.trunc(point.ticks) * tickScale
      const span = scaledEnd - scaledStart
      const pieces = 64
      if (span <= 0 || span % pieces !== 0) return null
      for (let piece = 1; piece < pieces; piece += 1) {
        expanded.push({
          ticks: Math.trunc(scaledStart + span * piece / pieces),
          bpm: Number(rawCurveBpmAt(previous.bpm, point.bpm, piece / pieces, point.curve_mid_bpm).toFixed(9)),
          curve: 'linear',
          curve_mid_bpm: null,
        })
      }
      expanded.push({ ...point, ticks: scaledEnd, curve: 'linear', curve_mid_bpm: null })
    } else {
      expanded.push({ ...point, ticks: Math.trunc(point.ticks) * tickScale })
    }
  }
  return expanded
}


function envelopeValue(points: any[], ticks: number): number {
  const ordered = [...points].sort((a, b) => Number(a.ticks) - Number(b.ticks))
  if (!ordered.length) return 0.5
  if (ticks <= Number(ordered[0].ticks)) return Number(ordered[0].value)
  if (ticks >= Number(ordered[ordered.length - 1].ticks)) return Number(ordered[ordered.length - 1].value)
  for (let index = 0; index < ordered.length - 1; index += 1) {
    const left = ordered[index]
    const right = ordered[index + 1]
    if (Number(left.ticks) <= ticks && ticks <= Number(right.ticks)) {
      if ((left.curve || 'linear') === 'step') return Number(ticks >= Number(right.ticks) ? right.value : left.value)
      const span = Math.max(1e-9, Number(right.ticks) - Number(left.ticks))
      const ratio = (ticks - Number(left.ticks)) / span
      return Number(left.value) + (Number(right.value) - Number(left.value)) * ratio
    }
  }
  return Number(ordered[ordered.length - 1].value)
}

function localizedEnvelopeSegment(points: any[], start: number, end: number): any[] {
  const ordered = [...points].sort((a, b) => Number(a.ticks) - Number(b.ticks))
  if (!ordered.length) return []
  const firstTick = Math.trunc(Number(ordered[0].ticks))
  const lastTick = Math.trunc(Number(ordered[ordered.length - 1].ticks))

  const boundaryAttrs = (targetTick: number): { absolutePitch: number | null; voiced: boolean | null; curve: string } => {
    let voicedState: boolean | null = null
    for (const pt of ordered) {
      if (Math.trunc(Number(pt.ticks)) <= targetTick) {
        if (pt.voiced !== undefined && pt.voiced !== null) voicedState = Boolean(pt.voiced)
      } else {
        break
      }
    }
    if (targetTick < firstTick) {
      return { absolutePitch: null, voiced: voicedState, curve: 'step' }
    }
    if (targetTick > lastTick) {
      return { absolutePitch: null, voiced: voicedState, curve: 'linear' }
    }
    if (targetTick === firstTick) {
      return { absolutePitch: ordered[0].absolute_pitch ?? null, voiced: voicedState, curve: ordered[0].curve || 'linear' }
    }
    if (targetTick === lastTick) {
      return { absolutePitch: ordered[ordered.length - 1].absolute_pitch ?? null, voiced: voicedState, curve: ordered[ordered.length - 1].curve || 'linear' }
    }
    for (let index = 0; index < ordered.length - 1; index += 1) {
      const left = ordered[index]
      const right = ordered[index + 1]
      const lt = Math.trunc(Number(left.ticks))
      const rt = Math.trunc(Number(right.ticks))
      if (lt <= targetTick && targetTick <= rt) {
        const lAbs = left.absolute_pitch ?? null
        const rAbs = right.absolute_pitch ?? null
        let absVal: number | null = null
        if (left.curve === 'step') {
          absVal = targetTick >= rt ? rAbs : lAbs
        } else if (lAbs !== null && rAbs !== null) {
          const span = Math.max(1e-9, rt - lt)
          const ratio = (targetTick - lt) / span
          absVal = Number(lAbs) + (Number(rAbs) - Number(lAbs)) * ratio
        } else if (targetTick === lt) {
          absVal = lAbs
        } else if (targetTick === rt) {
          absVal = rAbs
        }
        return { absolutePitch: absVal, voiced: voicedState, curve: left.curve || 'linear' }
      }
    }
    return { absolutePitch: null, voiced: voicedState, curve: 'linear' }
  }

  const buildPoint = (ticks: number, value: number, curve: string, voiced: boolean | null, absolutePitch: number | null) => {
    const point: any = { ticks, value, curve }
    if (voiced !== null) point.voiced = voiced
    if (absolutePitch !== null) point.absolute_pitch = absolutePitch
    return point
  }

  const localized: any[] = []
  if (!ordered.some(point => Math.trunc(Number(point.ticks)) === start)) {
    const skipStart = (
      (start < firstTick && ordered[0].absolute_pitch != null)
      || (start > lastTick && ordered[ordered.length - 1].absolute_pitch != null)
    )
    if (!skipStart) {
      const attrs = boundaryAttrs(start)
      localized.push(buildPoint(0, envelopeValue(ordered, start), attrs.curve, attrs.voiced, attrs.absolutePitch))
    }
  }
  for (const point of ordered) {
    const tick = Math.trunc(Number(point.ticks))
    if (tick >= start && tick < end) localized.push({ ...point, ticks: tick - start })
  }
  const skipEnd = (
    (end > lastTick && ordered[ordered.length - 1].absolute_pitch != null)
    || (end < firstTick && ordered[0].absolute_pitch != null)
  )
  if (!skipEnd) {
    const attrs = boundaryAttrs(end)
    localized.push(buildPoint(Math.max(1, end - start), envelopeValue(ordered, end), 'linear', attrs.voiced, attrs.absolutePitch))
  }
  return localized
}

const CONTINUATION_LYRICS = new Set(['-', '+'])
const REST_LYRICS = new Set(['', '_', 'sp', 'ap', 'sil', 'pau', 'br', 'r'])

function continuationSeedForClip(track: Track, members: any[]): any | null {
  const first = members[0]
  if (!first || !CONTINUATION_LYRICS.has(String(first.lyric || '').trim())) return null
  const disabledClipIds = new Set((((track as any).vocal_clips || []) as any[]).filter(clip => clip.disabled).map(clip => clip.id))
  const activeNotes = [...track.notes]
    .filter(note => !(note as any).clip_id || !disabledClipIds.has((note as any).clip_id))
    .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch)
  let source: any = null
  let prevEndTicks: number | null = null
  const maxContinuationGapTicks = 480 * 4
  for (const note of activeNotes) {
    if (prevEndTicks !== null && Number(note.start_ticks) - prevEndTicks > maxContinuationGapTicks) {
      source = null
    }
    if (note.id === first.id) break
    const lyric = String(note.lyric || '').trim()
    if (REST_LYRICS.has(lyric.toLowerCase())) source = null
    else if (!CONTINUATION_LYRICS.has(lyric)) source = note
    prevEndTicks = Number(note.start_ticks) + Number(note.duration_ticks)
  }
  if (!source) return null
  return {
    lyric: source.lyric,
    language: source.language || track.language,
    phoneme_symbols: [...(source.phonemes || [])].map((phoneme: any) => phoneme.symbol),
  }
}

function seededClipFingerprint(baseHash: string, continuationSeed: any | null): string {
  if (!continuationSeed) return baseHash
  return fnv1a64(canonicalJson({ base_hash: baseHash, continuation_seed: continuationSeed }))
}

export function vocalClipRenderInputHash(project: Project, track: Track, clip: VocalClip): string | null {
  if (clip.disabled) return null
  const members = [...track.notes]
    .filter(note => (note as any).clip_id === clip.id)
    .sort((a, b) => a.start_ticks - b.start_ticks || a.pitch - b.pitch || String(a.id).localeCompare(String(b.id)))
  if (!members.length) return null
  const start = Math.trunc(clip.start_ticks)
  const end = start + Math.trunc(clip.duration_ticks)
  if (members.some(note => note.start_ticks < start || note.start_ticks + note.duration_ticks > end)) return null
  const normalizedTempoPoints = normalizedTempoMap(project)
  const tempoTickScale = curvedTempoTickScale(normalizedTempoPoints, start)
  const exactTempoPoints = expandedExactTempoMap(normalizedTempoPoints, tempoTickScale, start)
  if (!exactTempoPoints) return null
  const tempoPoints = exactTempoPoints
  const lanes = ['pitch_cents', 'dynamic', 'air', 'falsetto', 'tension', 'energy', 'gender']
  const automation: any = { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] }
  for (const lane of lanes) {
    const legacyPoints = [...(((track.automation as any) || {})[lane] || [])]
    const legacyTicks = legacyPoints.map((point: any) => Math.trunc(Number(point.ticks)))
    if (new Set(legacyTicks).size !== legacyTicks.length) return null
    const rawClipPoints = [...((((clip.automation as any) || {})[lane]) || [])]
      .filter((point: any) => Number(point.ticks) >= start && Number(point.ticks) <= end)
    const byTick = new Map<number, any>()
    for (const point of legacyPoints) byTick.set(Math.trunc(Number(point.ticks)), { ...point })
    for (const point of rawClipPoints) byTick.set(Math.trunc(Number(point.ticks)), { ...point })
    const merged = localizedEnvelopeSegment(
      Array.from(byTick.values()),
      start,
      end,
    ).map((point: any) => ({ ...point, ticks: Math.trunc(Number(point.ticks)) * tempoTickScale }))
    if (lane !== 'gender' || merged.length > 0) {
      automation[lane] = merged
    }
  }
  const localTrack: Track = {
    ...track,
    notes: members.map(note => ({ ...note, start_ticks: Math.trunc(note.start_ticks - start) * tempoTickScale, duration_ticks: Math.trunc(note.duration_ticks) * tempoTickScale })),
    breaths: [...((track as any).breaths || [])]
      .filter((breath: any) => Number(breath.start_ticks) >= start && Number(breath.start_ticks) < end)
      .map((breath: any) => ({ ...breath, start_ticks: Math.trunc(Number(breath.start_ticks) - start) * tempoTickScale, duration_ticks: Math.trunc(Number(breath.duration_ticks)) * tempoTickScale })),
    automation,
    vocal_clips: [],
    clips: [],
    midi_clips: [],
  } as Track
  const localProject: Project = {
    ...project,
    bpm: bpmAt(project, start),
    ppq: Math.trunc(project.ppq) * tempoTickScale,
    tempo_map: tempoPoints.slice(1)
      .map(point => ({ ...point, ticks: Math.trunc(point.ticks) - start * tempoTickScale }))
      .filter(point => point.ticks > 0),
    tracks: [localTrack],
  }
  const continuationSeed = continuationSeedForClip(track, members)
  if (CONTINUATION_LYRICS.has(String(members[0].lyric || '').trim()) && !continuationSeed) return null
  return seededClipFingerprint(vocalRenderInputHash(localProject, localTrack), continuationSeed)
}


export function hasFreshIndependentVocalRender(project: Project, track: Track, allowUnownedBreaths = false): boolean {
  if (track.type !== 'vocal' || track.vocal_render_mode !== 'clip_local') return false
  const clips = (((track as any).vocal_clips || []) as any[])
  if (!clips.length) return false
  const byId = new Map(clips.map(clip => [clip.id, clip]))
  const disabled = new Set(clips.filter(clip => clip.disabled).map(clip => clip.id))
  const activeNotes = [...track.notes].filter(note => !disabled.has((note as any).clip_id))
  if (!activeNotes.length) return false
  const used = new Map<string, any>()
  for (const note of activeNotes) {
    const clip = byId.get((note as any).clip_id)
    if (!clip || clip.disabled) return false
    used.set(clip.id, clip)
  }
  const spans = [...used.values()].map(clip => [Number(clip.start_ticks), Number(clip.start_ticks) + Number(clip.duration_ticks)])
  const disabledSpans = clips.filter(clip => clip.disabled).map(clip => [Number(clip.start_ticks), Number(clip.start_ticks) + Number(clip.duration_ticks)])
  for (const breath of ((track as any).breaths || []) as any[]) {
    if (disabledSpans.some(([start, end]) => Number(breath.start_ticks) >= start && Number(breath.start_ticks) < end)) continue
    if (!allowUnownedBreaths && !spans.some(([start, end]) => Number(breath.start_ticks) >= start && Number(breath.start_ticks) < end)) return false
  }
  for (const clip of used.values()) {
    if (!clip.render_path || !clip.render_fingerprint) return false
    if (vocalClipRenderInputHash(project, track, clip) !== clip.render_fingerprint) return false
  }
  return true
}

export function hasFreshIndependentVocalGenerationMix(project: Project, track: Track): boolean {
  return hasFreshIndependentVocalRender(project, track, true)
}

export function vocalRenderIsStale(project: Project, track: Track): boolean {
  if (track.type !== 'vocal') return false
  if (!track.render_path) return false
  if (!track.render_fingerprint) return true
  return track.render_fingerprint !== vocalRenderInputHash(project, track)
}

export function vocalRenderPathUsableForPlayback(project: Project, track: Track): boolean {
  if (track.type !== 'vocal' || !track.render_path) return false
  const disabled = new Set((((track as any).vocal_clips || []) as any[]).filter(clip => clip.disabled).map(clip => clip.id))
  const activeNotes = (track.notes || []).filter(note => !(note as any).clip_id || !disabled.has((note as any).clip_id))
  if (!activeNotes.length) return false
  if (track.render_fingerprint && track.render_fingerprint !== vocalRenderInputHash(project, track)) return false
  return true
}

export function instrumentRenderInputHash(project: Project, track: Track): string {
  const clips = [...(track.midi_clips || [])]
    .sort((a, b) => Number(a.start_ticks) - Number(b.start_ticks) || String(a.id).localeCompare(String(b.id)))
    .map(clip => {
      const copy: Record<string, any> = { ...clip }
      delete copy.id
      if (Array.isArray(copy.notes)) {
        copy.notes = copy.notes.map((note: any) => {
          if (!note || typeof note !== 'object') return note
          const noteCopy = { ...note }
          delete noteCopy.id
          return noteCopy
        })
      }
      return copy
    })
  const payload = {
    backend: track.instrument_backend ?? 'auto',
    instrument: track.instrument_name ?? null,
    midi_program: track.midi_program ?? 0,
    midi_clips: clips,
    ppq: project.ppq,
    signature_map: normalizedSignatureMap(project).map(point => ({
      bar: Math.trunc(Number(point.bar ?? 0)),
      numerator: Math.trunc(Number(point.numerator ?? 4)),
      denominator: Math.trunc(Number(point.denominator ?? 4)),
    })),
    tempo_map: normalizedTempoMap(project).map(point => ({
      ticks: Math.trunc(Number(point.ticks ?? 0)),
      bpm: Number(point.bpm ?? project.bpm),
      curve: point.curve || 'step',
      curve_mid_bpm: point.curve_mid_bpm ?? null,
    })),
    instrument_unison_enabled: Boolean(track.instrument_unison_enabled),
    instrument_unison_offset_ms: Number(track.instrument_unison_offset_ms ?? 14),
    instrument_unison_spread: Number(track.instrument_unison_spread ?? 0.55),
    instrument_unison_layers: (track.instrument_unison_layers || []).map((layer: any) => {
      const copy: Record<string, any> = { ...layer }
      delete copy.id
      return copy
    }),
  }
  return fnv1a64(canonicalJson(payload))
}

export const instrument_render_input_hash = instrumentRenderInputHash
