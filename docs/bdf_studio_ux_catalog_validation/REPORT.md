# BDF Studio UX Polish, IME Isolation & DiffSinger Catalog Expansion Validation Report

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

- **Branch**: `feat/ux-polish-and-catalog-expansion` (branched from `main` `83ae500`)
- **Date**: 2026-12-15
- **Version Scope**: Keeps `0.5.0` release baseline untouched (pre-QA consolidation prior to post-QA `BDF Studio` formal release; no git tags or GitHub Releases created/modified).
- **Execution Environment**: Linux x86_64 CPU (`8` cores, `15.9 GB` RAM), ONNX Runtime `CPUExecutionProvider`, Python `.venv`, headless Google Chrome (Playwright E2E).

---

## 1. Track 1 — Interactive "跟手性" UX Polish & CPU DiffSinger Out-of-the-Box Flow

### 1.1 Implemented Guardrails & Keyboard Layering
- **IME Composition Safety (`isImeComposing` / `keyCode === 229`)**:
  - Exported shared `ImeKeyboardEventLike` and `isImeComposing(event)` in [`frontend/src/shortcuts.ts`](../../frontend/src/shortcuts.ts) (guarding `matchesShortcut`), plus dependency-free `isImeComposingEvent(event)` inside [`frontend/src/hooks/useDismissibleLayer.ts`](../../frontend/src/hooks/useDismissibleLayer.ts).
  - Protected inline note lyric editor (`.lyric-editor`), batch lyrics panel (`.batch-lyric-editor`), inline phoneme editor, chord lane editor (`.chord-editor-panel`), transport inputs, mixer modals, lanes, track actions, and global drawers in `App.tsx`, `PianoRoll.tsx`, `ChordLane.tsx`, `TrackList.tsx`, `FirstRunWelcomeCard.tsx`, `DawModal.tsx`, `TransportBar.tsx`, `MixerPanel.tsx`, `SignatureLane.tsx`, `TempoLane.tsx`, `ArrangementView.tsx`, `GeneralMidiEditor.tsx`, `AutomationLane.tsx`, `SoundPool.tsx`, `VideoMonitor.tsx`, `SubWindowApp.tsx`, and `RenderPanel.tsx`.
  - Confirming Chinese/Japanese IME candidate words with `Enter` or cancelling IME composition with `Escape` while composing no longer prematurely commits partial Romanized/unfinished text or closes editors.
- **Modal Focus Isolation (`[role="dialog"]`)**:
  - Editor & workspace global shortcut handlers bail out whenever the active event target lies inside `[role="dialog"]`, preventing `Delete`, `ArrowUp`, `B`, etc. inside dialogs (including non-input focus inside `ShortcutHelp`) from mutating selected notes, pitches, or tools underneath.
- **Layered Escape & Click-Outside Dismissal**:
  - Registered `batchLyricEditorRef` and `chordEditorRef` on `useDismissibleLayer` and added `stopPropagation()` on nested inline `Escape` handlers so dismissing `.lyric-editor`, `.batch-lyric-editor`, `.chord-editor-panel`, or `[role="dialog"]` peels only the topmost layer without tearing down underlying clip/drawer views.
- **CPU / GPU DiffSinger Out-of-the-Box Routing & Diagnostics UI**:
  - Added `SoulXSingerEngine.availability_error()` (`bdf_studio/engines/soulx.py`) and updated `RenderService._resolve_track_vocal_engine()` (`bdf_studio/server/render_service.py`) so non-fixture `auto` vocal tracks route automatically to `diffsinger` when SoulX-Singer is missing and a compatible DiffSinger voicebank + vocoder is ready (while preserving fixture mode and unit-test stubs).
  - Updated `frontend/src/App.tsx`, `RenderPanel.tsx`, and `SystemDiagnosticsPanel.tsx` to treat `diffsinger.ready` as `vocalEngineReady`, subscribe to `diffsinger_library` SSE diagnostics refreshes, display all catalog voicebanks (replacing the 3-item truncation with a scrollable `.ds-catalog-list`), and expose an **Open DiffSinger Voicebanks (CPU / GPU Ready)** card in Runtime Diagnostics.

### 1.2 Playwright E2E Verification (`tests/test_ux_polish_ime_focus_e2e.py`)
Executed serially against the built Vite bundle (`frontend/dist`) and live FastAPI server in headless Chromium:
- `test_ux_ime_modal_focus_and_layered_dismissal_browser`: **PASSED** — Verified IME `isComposing: true` / `keyCode: 229` ignores `Enter`/`Escape` in `.lyric-editor`, normal `Enter` persists `"晚"`, `Delete`/`ArrowUp`/`b` inside `ShortcutHelp` `[role="dialog"]` leave notes & active tool intact, `.batch-lyric-editor` & `.chord-editor-panel` dismiss on click-outside and topmost `Escape` without closing PianoRoll, and `/?lang=zh-CN` loads with `0` console/page errors.
- `test_cpu_diffsinger_ready_suppresses_setup_nudge_and_shows_catalog_browser`: **PASSED** — With `fixture_mode: False`, missing SoulX-Singer, and a ready DiffSinger bank + vocoder on CPU, confirmed `.bdf-setup-nudge` does not appear and the Setup (`system`) tab shows **Vocal Engine Ready** alongside the full **Open DiffSinger Voicebanks (CPU / GPU Ready)** catalog (`Qixuan v2.7.0`, `Keiro Revenant v170`, `Nishiren DS v2.1`).

---

## 2. Track 2 — Verified Open DiffSinger & SoundFont Catalog + Real CPU Synthesis Audition

### 2.1 Verified Checksums & Audited Licenses (`bdf_studio/core/open_catalog.py`)
All external binaries were verified via real downloads in `/tmp/bdf_catalog_verify/` (never committed into git):

| Catalog ID | Category | Upstream Package / Asset | Verified Size (bytes) | Verified SHA-256 | License |
|---|---|---|---:|---|---|
| `chiaki_v181` | `diffsinger_voicebank` | CHiAKi (OpenUtau DiffSinger ONNX) | `473,000,000` | `3fed3be7766f8f5c87be031fa808f74b7fdfa87a5db5fc3577839dcb84668ef8` | CHiAKi Community Voicebank Terms (Free Creator Use) |
| `qixuan_v270` | `diffsinger_voicebank` | Qixuan v2.7.0 (`Qixuan_v2.7.0_DiffSinger_OpenUtau.zip`) | `420,707,627` | `fe8ee7c95883d327a2b7facbbe832a7a53e1344918dc791ca83fc23b08034110` | Qixuan Terms of Use (Free Creator & Commercial w/ Attribution) |
| `keiro_v170` | `diffsinger_voicebank` | Keiro Revenant v170 (`Keiro_Revenant_v170.zip`) | `433,349,930` | `a939d699d7d21cf4668a025224eee84cbe201da232968721c38bb6903f51d6cd` | LUNAI Project Terms of Use (Non-Commercial Free w/ Credit) |
| `nishiren_v21` | `diffsinger_voicebank` | Nishiren DS v2.1 (`Nishiren.Diffsinger.v2.1.zip`) | `623,822,790` | `138baf89820fc9084fc8b2313cb80b3f6ab0974009e2b3638646d7036f73a5c7` | Nishiren Terms of Service (Non-Commercial Free w/ Attribution) |
| `chiaki_vocoder_2026_12_1` | `diffsinger_vocoder` | `chiaki_vocoder_2026.12.1.oudep` | `52,661,227` | `1dbaa89352dc8438522d041c3b48a8b0f4c1e759e48eac71620534f01ca93263` | Apache-2.0 |
| `openvpi_pc_nsf_hifigan_2025_02` | `diffsinger_vocoder` | `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02.oudep` | `52,760,610` | `ba7d43142d41f6900c8264b5662ca7125a50feb8760bb8b9615c61a8f5e6902e` | CC BY-NC-SA 4.0 *(corrected from Apache-2.0)* |
| `openvpi_nsf_hifigan_2024_02` | `diffsinger_vocoder` | `nsf_hifigan_44.1k_hop512_128bin_2024.02.oudep` | `52,893,206` | `ab949b2a6a85dd638888d03d8e9566fab5bffe18cc5377ec32a8d264d92feee2` | CC BY-NC-SA 4.0 *(corrected from Apache-2.0)* |
| `generaluser_gs_1471` | `gm_soundfont` | `GeneralUser_GS.sf2` | `31,281,186` | `f45b6b4a68b6bf3d792fcbb6d7de24dc701a0f89c5900a21ef3aaece993b839a` | GeneralUser GS License v2.0 |
| `fluidr3_gm` | `gm_soundfont` | `FluidR3_GM.sf2` | `148,398,306` | `74594e8f4250680adf590507a306655a299935343583256f3b722c48a1bc1cb0` | MIT |

### 2.2 Multi-Layout Discovery & Dictionary Performance Fixes Discovered in Real Inference
- **LUNAI `configs/` + Nishiren `dsvocoder/` Compatibility (`bdf_studio/core/diffsinger_library.py`)**:
  - Skipped `"configs"` in display-name suffixes, scanned `config_dir / sub_name / "dsconfig.yaml"` and `config_dir / "dsdur" / "dsdict-*.yaml"`, added `dsvocoder` bundled vocoder resolution, and updated `resolve_vocoder_for_voicebank()` to prefer compatible `standalone` vocoders before another bank's `bundled` vocoder when `bundled_vocoder_id` is `None` (ensuring Qixuan uses standalone `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02` rather than Nishiren's bundled `gda_pc-hifigan`).
- **`openvpi_nsf_hifigan_2024_02` Match Token Isolation (`bdf_studio/core/open_catalog.py`)**:
  - Tightened `match_tokens` to avoid substring false-positive matches against `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02`.
- **Large `dsdict*.yaml` Streaming Parser & Deferred `"default"` Loading (`bdf_studio/engines/diffsinger_phonemes.py`)**:
  - Qixuan ships a `27.6 MB` `dsdur/dsdict.yaml` (~2.25M lines) and `14.0 MB` `dsdur/dsdict-zh.yaml` (1.13M lines); pure-Python `yaml.BaseLoader` originally stalled >5 minutes and grew RSS to `4.25 GB`.
  - Added streaming block-YAML parser `_merge_dsdict_fast` (with atomic flow-YAML bailout to `yaml.CBaseLoader` -> `yaml.BaseLoader`), deferred oversized `"default"` `dsdict.yaml` (`> 256 KiB`) when language-specific `dsdict-<lang>.yaml` exists, and added `zh/<syl>` key lookup — reducing Qixuan cold CPU synthesis (including dictionary load + ONNX init + synthesis + vocoding) from `>5m` to **`18.72s`**.

### 2.3 Real CPU Synthesis & Multi-Speaker VoiceMix Metrics (`force_cpu=True`, `steps=16`, `44.1 kHz`)

| Output WAV | Voicebank & Speaker Mix | Lang | Duration | Elapsed | RTF | RMS / Peak | Centroid | Vocoder |
|---|---|---|---:|---:|---:|---|---:|---|
| `keiro_en_standard.wav` | Keiro (`standard: 1.0`) | `en` | `5.95s` | `8.35s` *(cold)* | `1.40x` | `-23.9 / -9.8 dBFS` | `3167 Hz` | `tgm_hifigan_v110` *(bundled)* |
| `keiro_en_solid.wav` | Keiro (`solid: 1.0`) | `en` | `5.95s` | `6.79s` | `1.14x` | `-20.4 / -6.0 dBFS` | `2747 Hz` | `tgm_hifigan_v110` |
| `keiro_en_mellow.wav` | Keiro (`mellow: 1.0`) | `en` | `5.95s` | `6.64s` | `1.12x` | `-27.7 / -15.9 dBFS` | `3594 Hz` | `tgm_hifigan_v110` |
| `keiro_en_mix_50_50.wav` | Keiro (`standard: 0.5, solid: 0.5`) | `en` | `5.95s` | `6.81s` | `1.15x` | `-21.5 / -6.1 dBFS` | `2802 Hz` | `tgm_hifigan_v110` |
| `keiro_zh_standard.wav` | Keiro (`standard: 1.0`) | `zh` | `3.99s` | `4.61s` | `1.15x` | `-25.1 / -11.6 dBFS` | `2764 Hz` | `tgm_hifigan_v110` |
| `nishiren_en_standard.wav` | Nishiren (`Standard: 1.0`) | `en` | `5.95s` | `10.40s` *(cold)* | `1.75x` | `-17.7 / -3.8 dBFS` | `2614 Hz` | `gda_pc-hifigan` *(bundled)* |
| `nishiren_en_power.wav` | Nishiren (`Power: 1.0`) | `en` | `5.95s` | `6.40s` | `1.07x` | `-18.6 / -3.8 dBFS` | `2743 Hz` | `gda_pc-hifigan` |
| `nishiren_en_soft.wav` | Nishiren (`Soft: 1.0`) | `en` | `5.95s` | `6.36s` | `1.07x` | `-18.4 / -6.0 dBFS` | `2488 Hz` | `gda_pc-hifigan` |
| `nishiren_en_mix_50_50.wav` | Nishiren (`Power: 0.5, Soft: 0.5`) | `en` | `5.95s` | `6.36s` | `1.07x` | `-19.9 / -4.7 dBFS` | `2605 Hz` | `gda_pc-hifigan` |
| `nishiren_zh_standard.wav` | Nishiren (`Standard: 1.0`) | `zh` | `3.99s` | `4.19s` | `1.05x` | `-17.5 / -6.0 dBFS` | `2324 Hz` | `gda_pc-hifigan` |
| `qixuan_zh_ballad.wav` | Qixuan v2.7.0 (single-speaker) | `zh` | `5.30s` | `18.72s` *(cold)* | `3.53x` | `-24.5 / -11.4 dBFS` | `3603 Hz` | `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02` |

#### Multi-Speaker `spk_embed` VoiceMix Spectral Separation
- **Keiro (`standard` vs `solid` vs `mix_50_50`)**:
  - `L2(standard, solid) = 0.5474` (`cos_dist = 0.14980`)
  - `L2(standard, mix_50_50) = 0.3387` (`cos_dist = 0.05737`)
  - `L2(solid, mix_50_50) = 0.2808` (`cos_dist = 0.03941`)
- **Nishiren (`Power` vs `Soft` vs `mix_50_50`)**:
  - `L2(Power, Soft) = 0.5902` (`cos_dist = 0.17415`)
  - `L2(Power, mix_50_50) = 0.3738` (`cos_dist = 0.06985`)
  - `L2(Soft, mix_50_50) = 0.3008` (`cos_dist = 0.04524`)

### 2.4 Honest Multimodal Audio Audition Notes
Every voicebank was inspected directly via multimodal audio input (`read_file` on synthesized WAVs):
- **Keiro Revenant v170**: Warm baritone English singing (`"Star light shines so bright tonight"`) with accurate pitch tracking, clean consonants (`"shines"`, `"bright"`, `"tonight"`), distinct timbre shift from relaxed `standard` to fuller chest-forward `solid` and intermediate `mix_50_50`; Mandarin `"晚风轻吹"` tracks pitch cleanly with mild multilingual accent on `"吹"`.
- **Nishiren DS v2.1**: Expressive contralto timbre with unmistakable contrast between bright edgy `Power` (`2743 Hz` centroid), airy gentle `Soft` (`2488 Hz`), and centered `Power 0.5 + Soft 0.5` (`2605 Hz`) VoiceMix; clean English cadence and legible Mandarin with slight foreign nasal coloring on `"晚"`.
- **Qixuan v2.7.0**: Native, crisp, bright young female Mandarin pronunciation on `"晚风吹过星海"` (`C4–A4`) with natural breath release, smooth pitch transitions, zero static/clipping, and no noticeable foreign accent.
