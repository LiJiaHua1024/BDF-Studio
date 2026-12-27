# Lyric Video (MV) Design Rules

These rules apply to every archetype rendered by `frontend/src/mv/`. They exist because the previous FFmpeg-filter renderer scored 3.86/10 in the Stage 3 visual review (`artifacts/qa_inventory/STAGE3_VISUAL_CRITIQUE.json`) and the failures were consistent: hard-edged boxes, single-character lines, both lyric rows wiping at once, half-dead spectra, a forced watermark, and 8-bit banding.

## Pipeline

- One renderer, `MvRenderer.render(t)`, is a pure function of time, scene, and timeline. The in-app preview and the exported MP4 run the same code; export happens in a headless Chromium page (`frontend/mv-render.html`) driven by `bdf_studio/exporters/mv_video.py`.
- WebGL2 draws the background and the final composite (vignette, grain, dither). Canvas 2D draws everything on top (cover, record, lyrics, visualizers) and is uploaded as a premultiplied texture.
- Music data comes from `bdf_studio/core/mv_timeline.py`: lyric lines with per-syllable timing from the vocal notes, beats and bars from the tempo/meter maps, chord changes, band energy and a 32-band log spectrum from the rendered master, coarse sections, and cover colours.

## Variety without randomness

- Six archetypes (cover lyrics, vertical short, kinetic type, cinema subtitles, vinyl, visualizer) are default recipes over five swappable modules: background, lyric display, audio visual, colours/font, finish.
- The creator's cover art is the main differentiator: it drives the background and the palette.
- Every layout choice that varies uses `scene.seed`. "New variation" changes the seed; the same seed always renders the same video.
- Motion follows the music, scaled by intensity (calm 0.35, groove 0.7, stage 1.0): section loudness drives background breathing and flow speed, downbeats drive small pulses only in louder sections, lyric timing drives text animation.

## Typography

- Only the current line wipes. Past lines are fully sung at reduced opacity; upcoming lines are unsung at reduced opacity. Inactive lines scale to 0.94 (list) or 0.8 (focus) instead of changing weight, so nothing reflows.
- Line breaking: at most two rows (three for kinetic stacks); balanced break points; kinsoku rules (no closing punctuation at a row start, no opening punctuation at a row end); never break inside a Latin word; no single-character rows. Lines that still do not fit shrink in 8% steps.
- Lines come from rests (at least 0.28 s or 0.6 beat), line-ending punctuation, and a length cap (15 CJK units or 7.5 s, split at the widest gap near the middle). Single-token lines are folded into a neighbour when the gap is under 1.2 s.
- Fonts: Noto Sans SC / Noto Serif SC first (shipped with Windows 11), then Source Han, PingFang, Microsoft YaHei / Songti, then Japanese fallbacks. Weight carries hierarchy; colour is reserved for the accent.

## Layout and safe areas

- Landscape: lyric blocks stay inside 7% side margins and above 15% from the bottom (cinema subtitles sit above the letterbox bar).
- Portrait 9:16: content stays between 10% and 75% of the height and left of 84–86% of the width, clear of short-video captions and the right-hand button column.
- Each archetype has one dominant element (cover, record, ring, or the kinetic line).

## Surfaces and colour

- No default watermark. Title and artist are part of the layout and can be hidden.
- No neon glow, cyan-purple gradients, glowing orbs, glass cards, or hard-edged placeholder boxes. Shadows are neutral and soft.
- Backgrounds behind text are capped in luminance (archetype-specific ceiling, 0.2–0.32) and always get grain plus 1/255 dither to prevent banding after platform re-encoding.
- Cover palettes are rebuilt in OKLCH: base at L≈0.17, secondary at L≈0.36, accent at L≈0.8 with limited chroma, text near white.

## Review gate

Every archetype is checked with contact sheets (5 frames × 16:9 and 9:16) from the studio demo project with and without cover art before release. A regression in any of the rules above is a release blocker.
