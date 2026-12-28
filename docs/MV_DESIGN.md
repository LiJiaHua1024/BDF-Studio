# Lyric Video (MV) Design Rules

These rules apply to every look rendered by `frontend/src/mv/`. They exist because the previous FFmpeg-filter renderer scored 3.86/10 in the Stage 3 visual review (`artifacts/qa_inventory/STAGE3_VISUAL_CRITIQUE.json`) and the failures were consistent: hard-edged boxes, single-character lines, both lyric rows wiping at once, half-dead spectra, a forced watermark, and 8-bit banding.

## Pipeline

- One renderer, `MvRenderer.render(t)`, is a pure function of time, scene, and timeline. The in-app preview and the exported MP4 run the same code; export happens in a headless Chromium page (`frontend/mv-render.html`) driven by `bdf_studio/exporters/mv_video.py`.
- Canvas 2D draws the whole frame. A WebGL2 pass adds vignette, grain and dither.
- Music data comes from `bdf_studio/core/mv_timeline.py`: lyric lines with per-syllable timing from the vocal notes, beats and bars from the tempo/meter maps, chord changes, band energy and a 32-band log spectrum from the rendered master, coarse sections, and cover colours.

## Looks

Each look owns its whole frame, lyrics included. Apart from the poster, a look is built around one object: it shows the cover, sits on flat colour taken from the cover, keeps the lyric in one place and moves slowly.

| `archetype` | Look | Source |
| --- | --- | --- |
| `cover_lyrics` | Film strip: each line has its own frame of the artwork; the strip glides on to the next | `film.ts` |
| `portrait` | Arch window: the artwork through a tall doorway, nested arches breathing around it; made for 9:16 | `arch.ts` |
| `kinetic` | Poster: a different composition for every line | `looks.ts` |
| `cinema` | Gallery: the framed artwork on a wall under a picture light, lyrics set in serif like exhibition text | `gallery.ts` |
| `score` | Melody capsules: every syllable a capsule at its sung pitch, filling as it passes the playhead | `capsules.ts` |
| `vinyl` | Lyrics ride the rim of a turning record | `circles.ts` |
| `visualizer` | Breathing concentric rings with a radial spectrum around the artwork | `circles.ts` |
| `cassette` | A tape with the artwork on its label; the tape moves from reel to reel with the song | `cassette.ts` |

## Variety without randomness

- The creator's cover art is the main differentiator: it fills the objects and drives the colours. An uploaded background image or video replaces it as the big picture.
- Colours come from the cover: its liveliest hue (saturation counts most at mid lightness) and, when the art has one at least 60 degrees away, a second hue. Grey artwork gives a black-and-white video; a preset hue is never forced onto it.
- "New variation" steps `scene.seed` by one, so each press changes the composition and the colour scheme together. The default seed, 1, is the first composition; the same seed always renders the same video.
- A title card opens the song and closes it when the tail is long enough, so intros and outros are designed frames.
- The visualizer look accepts the `visualizer` setting (ring, bars, wave, melody, none). `background` and `lyrics` in stored scenes are ignored.
- Rotation is slow on purpose: a record turns once in 30 s and a tape reel once in 6 s. Real record speed strobes on a large picture.

## Continuity

- Every value the renderer draws is a continuous function of time. Nothing switches on or off at a syllable, line or beat boundary; it wipes, fades or slides.
- A karaoke wipe uses one gradient fill per glyph at every progress value. Switching between a solid fill and a gradient, or adding and removing a stroke or shadow, changes the glyph's weight and reads as a jump.
- Canvas snaps text baselines to whole pixels. Text that moves is drawn into a bitmap first and the bitmap is placed at fractional positions; text that does not move is revealed with a mask.
- `tests/test_mv_export.py` samples every look 1 ms apart across syllable boundaries and fails if a boundary changes more pixels than the motion beside it.
- Motion follows the music, scaled by intensity (calm 0.35, groove 0.7, stage 1.0): downbeats drive small pulses only in louder sections, band energy drives the rings, the arches and the picture light, lyric timing drives text animation.

## Typography

- Only the current line wipes.
- Line breaking: at most two rows; balanced break points; kinsoku rules (no closing punctuation at a row start, no opening punctuation at a row end); never break inside a Latin word; no single-character rows. Lines that still do not fit shrink in 8% steps.
- Lines come from rests (at least 0.28 s or 0.6 beat), line-ending punctuation, and a length cap (15 CJK units or 7.5 s, split at the widest gap near the middle). Single-token lines are folded into a neighbour when the gap is under 1.2 s.
- Fonts: Noto Sans SC / Noto Serif SC first (shipped with Windows 11), then Source Han, PingFang, Microsoft YaHei / Songti, then Japanese fallbacks. A heavy glyph is never thickened further with a stroke: dense characters lose their counters.

## Layout and safe areas

- Portrait 9:16: lyric content stays between 10% and 75% of the height and left of 84–86% of the width, clear of short-video captions and the right-hand button column. Artwork and colour fields may bleed to the edges.
- Title and artist never sit under or over lyrics.

## Surfaces and colour

- No default watermark. Title and artist are part of the layout and can be hidden.
- No neon glow, cyan-purple gradients, glowing orbs, glass cards, or hard-edged placeholder boxes. Shadows are neutral and soft.
- Every frame gets grain plus 1/255 dither to prevent banding after platform re-encoding.
- Cover palettes are rebuilt in OKLCH.

## Review gate

Every look is checked with contact sheets (several frames in 16:9 and 9:16) from the studio demo project with and without cover art before release. A regression in any of the rules above is a release blocker.
