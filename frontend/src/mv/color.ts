// Colour handling in OKLab/OKLCH so lightness adjustments stay perceptually even.

export type RGB = [number, number, number] // 0..1

export function hexToRgb(hex: string): RGB {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) return [0.5, 0.5, 0.5]
  const n = parseInt(m[1], 16)
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255]
}

export function rgbToHex([r, g, b]: RGB): string {
  const c = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 255).toString(16).padStart(2, '0')
  return `#${c(r)}${c(g)}${c(b)}`
}

const toLinear = (c: number) => (c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4))
const toSrgb = (c: number) => (c <= 0.0031308 ? 12.92 * c : 1.055 * Math.pow(c, 1 / 2.4) - 0.055)

export function rgbToOklch(rgb: RGB): [number, number, number] {
  const [r, g, b] = rgb.map(toLinear)
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return [L, Math.hypot(A, B), Math.atan2(B, A)]
}

export function oklchToRgb([L, C, H]: [number, number, number]): RGB {
  const A = C * Math.cos(H)
  const B = C * Math.sin(H)
  const l = Math.pow(L + 0.3963377774 * A + 0.2158037573 * B, 3)
  const m = Math.pow(L - 0.1055613458 * A - 0.0638541728 * B, 3)
  const s = Math.pow(L - 0.0894841775 * A - 1.291485548 * B, 3)
  const r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
  const g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
  const b = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
  return [toSrgb(Math.max(0, r)), toSrgb(Math.max(0, g)), toSrgb(Math.max(0, b))].map(v => Math.min(1, Math.max(0, v))) as RGB
}

/** A tone of `hex` for surfaces and shadows. Grey stays grey: chroma is never forced onto it. */
export function shade(hex: string, l: number, minC: number, maxC: number): string {
  const [, C] = rgbToOklch(hexToRgb(hex))
  return tone(hex, { l, c: C < 0.02 ? C : Math.min(maxC, Math.max(minC, C)) })
}

/** Return the colour with OKLCH lightness/chroma replaced (or clamped) to target ranges. */
export function tone(hex: string, opts: { l?: number; c?: number; maxC?: number; minC?: number; h?: number }): string {
  const [L, C, H] = rgbToOklch(hexToRgb(hex))
  let c = opts.c ?? C
  if (opts.maxC !== undefined) c = Math.min(c, opts.maxC)
  if (opts.minC !== undefined) c = Math.max(c, opts.minC)
  return rgbToHex(oklchToRgb([opts.l ?? L, c, opts.h ?? H]))
}

/** Blend in OKLCH along the shorter hue arc, so two-hue gradients never turn muddy in the middle. */
export function mixOklch(a: string, b: string, t: number): string {
  const [l1, c1, h1] = rgbToOklch(hexToRgb(a))
  const [l2, c2, h2] = rgbToOklch(hexToRgb(b))
  const dh = Math.atan2(Math.sin(h2 - h1), Math.cos(h2 - h1))
  return rgbToHex(oklchToRgb([l1 + (l2 - l1) * t, c1 + (c2 - c1) * t, h1 + dh * t]))
}

export function mixHex(a: string, b: string, t: number): string {
  const x = hexToRgb(a)
  const y = hexToRgb(b)
  return rgbToHex([x[0] + (y[0] - x[0]) * t, x[1] + (y[1] - x[1]) * t, x[2] + (y[2] - x[2]) * t])
}

export function rgba(hex: string, alpha: number): string {
  const [r, g, b] = hexToRgb(hex)
  return `rgba(${Math.round(r * 255)},${Math.round(g * 255)},${Math.round(b * 255)},${alpha.toFixed(3)})`
}

export function luminance(hex: string): number {
  const [r, g, b] = hexToRgb(hex).map(toLinear)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

export function contrastRatio(a: string, b: string): number {
  const la = luminance(a)
  const lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

export interface Palette {
  /** Deep background tone. */
  base: string
  /** Secondary field colour used in gradients. */
  mid: string
  /** Highlight colour used sparingly (sung text accent, rules, bars). */
  accent: string
  /** Primary text colour. */
  ink: string
  light: boolean
}

const PRESETS: Record<string, Palette> = {
  dusk: { base: '#15121f', mid: '#4a3152', accent: '#eaa77e', ink: '#f7f2ec', light: false },
  ocean: { base: '#0a1520', mid: '#1f4660', accent: '#86cbd8', ink: '#eef6f8', light: false },
  forest: { base: '#0e1611', mid: '#2e4630', accent: '#cfdc9a', ink: '#f2f4ea', light: false },
  ember: { base: '#170e0b', mid: '#5a2a1b', accent: '#eda45c', ink: '#f8efe5', light: false },
  sakura: { base: '#1c1418', mid: '#64394a', accent: '#f4b8c6', ink: '#fcf2f4', light: false },
  mono: { base: '#0d0d0e', mid: '#2e2e31', accent: '#dcdcdc', ink: '#f5f5f5', light: false },
  paper: { base: '#ede6da', mid: '#d6c9b5', accent: '#c4513a', ink: '#1e1b18', light: true },
}

export const PRESET_PALETTE_NAMES = Object.keys(PRESETS)

export function presetPalette(name: string): Palette {
  return PRESETS[name] ?? PRESETS.dusk
}

/** Saturation counts most at mid lightness, so a pale glow or a near-black never wins the theme. */
const liveliness = (s: { L: number; C: number }) => s.C * (1 - Math.abs(s.L - 0.65))

export function isGreyArt(colors: string[]): boolean {
  return colors.length > 0 && colors.every(hex => rgbToOklch(hexToRgb(hex))[1] < 0.025)
}

// Black-and-white art gets a black-and-white video: paper, night, white.
const NEUTRALS: Palette[] = [
  { base: '#e9e6e0', mid: '#d6d2cb', accent: '#2a2a2c', ink: '#151515', light: true },
  { base: '#151517', mid: '#2d2d31', accent: '#d9d6cf', ink: '#f0eee9', light: false },
  { base: '#f7f5f1', mid: '#e6e2db', accent: '#716d67', ink: '#1d1c1b', light: true },
]

export function neutralPalette(index: number): Palette {
  return NEUTRALS[((index % NEUTRALS.length) + NEUTRALS.length) % NEUTRALS.length]
}

/** The cover's liveliest colour and the most contrasting hue next to it, for two-tone looks. */
export function pickDuo(colors: string[], fallback: { vivid: string; second: string }): { vivid: string; second: string } {
  if (!colors.length) return fallback
  const scored = colors.map(hex => {
    const [L, C, H] = rgbToOklch(hexToRgb(hex))
    return { hex, L, C, H }
  })
  const vivid = [...scored].sort((a, b) => liveliness(b) - liveliness(a))[0]
  if (vivid.C < 0.02) return fallback
  const apart = (h: number) => Math.abs(Math.atan2(Math.sin(h - vivid.H), Math.cos(h - vivid.H)))
  const second = [...scored].filter(s => s.C > 0.035).sort((a, b) => apart(b.H) * Math.min(b.C, 0.1) - apart(a.H) * Math.min(a.C, 0.1))[0]
  // A neighbouring hue only muddies the dark tones: stay with one hue unless the art has a real second one.
  return { vivid: vivid.hex, second: second && apart(second.H) > Math.PI / 3 ? second.hex : vivid.hex }
}

export function customPalette(colors: string[], fallback: Palette): Palette {
  const [base, mid, accent, ink] = colors
  const p: Palette = {
    base: base ?? fallback.base,
    mid: mid ?? fallback.mid,
    accent: accent ?? fallback.accent,
    ink: ink ?? fallback.ink,
    light: false,
  }
  p.light = luminance(p.base) > 0.4
  if (!ink) p.ink = p.light ? '#1c1a18' : '#f6f3ee'
  return p
}
