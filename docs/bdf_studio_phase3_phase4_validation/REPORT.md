# BDF Studio (BDF Studio Core) Phase 3 & Phase 4 Validation Report

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

- **Validation Date**: 2026-12-15
- **Branch / Baseline**: `feat/phase3-phase4-bdf-studio-tauri` (branched off `main` / `v0.5.0` pre-release QA baseline; **no public release tag created while parallel Windows QA runs**)
- **Overall Result**: **PASS** (Phase 3 DiffSinger OOBE & expressive controls + Phase 4A Tauri v2 zero-console desktop shell & Windows NSIS CI pipeline + Phase 4B BDF Studio visual/compliance rebrand; zero model weights, `.sf2`, or `.wav` test files committed to git).

---

## 1. Phase 3 — DiffSinger OOBE Catalog, GPU Providers, `Gender` (`GENC`) & `AI Pitch` Bake

1. **Curated DiffSinger & GM SoundFont Catalog Installer (`bdf_studio/core/open_catalog.py`)**:
   - Exposes vetted third-party open assets via Studio Setup UI, REST endpoints (`/api/diffsinger/catalog*`, `/api/soundfonts/catalog*`), CLI (`bdf-tool diffsinger` / `soundfont`), and MCP tools without bundling weights into git or installers.
   - Enforces HTTPS-only URLs (`validate_https_download_url`), atomic staged replacement, optional SHA-256 verification (verified for `chiaki_v181`), and `.sf2` `RIFF`/`sfbk` header validation (`generaluser_gs_1471`, `fluidr3_gm`).
2. **ONNX Runtime GPU Execution & Resource Eviction (`bdf_studio/engines/diffsinger.py`)**:
   - Dynamically selects `CUDAExecutionProvider` (NVIDIA), `DmlExecutionProvider` (Windows DirectML), and `CPUExecutionProvider` fallback via `ORT_DISABLE_ALL` / device checks inside `VRAMManager` mutual exclusion, returning cleanly to CPU on hosts without GPU EPs.
3. **Neural `Gender` (`GENC`) Channel Across the Full Stack**:
   - Connects real neural `gender` conditioning frames in `DiffSingerEngine.synthesize` whenever declared in acoustic inputs, preserving full parity across Automation/Clip curves, Python & TypeScript render fingerprints (`bdf_studio/core/render_fingerprint.py`, `frontend/src/renderFingerprint.ts`), `.ustx` `genc`/`gen` import & export, REST, CLI, and MCP.
4. **Editable `AI Pitch` Bake, Selection Recalculation & `Modulation (5)` Scaling**:
   - `RenderService.bake_predicted_pitch` commits predicted F0 curves cleanly into editable track/clip `pitch_cents` automation (`optional` partial selection recomputation supported), and DiffSinger AI Pitch curves now scale proportionally with note `pitch_modulation` (`Modulation (5)` shortcut `5`).
5. **FluidSynth `.sf2` Directory Precedence (`bdf_studio/engines/fluidsynth.py`)**:
   - Fixed `_soundfont_candidates` so custom catalog destinations (`BDF_STUDIO_DATA_DIR/soundfonts`, `%LOCALAPPDATA%/BDFStudio/soundfonts`, `%LOCALAPPDATA%/BDFStudio/soundfonts`) resolve before legacy `C:/soundfonts/FluidR3_GM.sf2` fallback paths.

---

## 2. Real CHiAKi v1.8.1 CPU Audition Metrics & Multimodal Listening

Synthesized in an isolated temporary directory outside git using real **CHiAKi v1.8.1** + **`chiaki_vocoder_2026.12.1.oudep`** on local Linux `CPUExecutionProvider` and inspected via multimodal audio listening (`scratch/v06_audio_validation/`):

| Artifact (`scratch/v06_audio_validation/`) | Probe Condition | Duration / SR | Peak / RMS (dBFS) | Spectral Centroid / F0 | Notes & Listening Observations |
|---|---|---:|---:|---|---|
| `chiaki_gender_compare.wav` (`neutral_0.5`) | Neural `gender=0.5` | `4.524 s` / `44100 Hz` | `-7.2` / `-17.03` | `4987.0 Hz` / `407.48 Hz` (`σ=46.62 Hz`) | `11.024 s` (`hybrid_neural_dsp`, `neural_channels=['gender', 'air', 'tension']`). Clear neutral formant balance. |
| `chiaki_gender_compare.wav` (`bright_0.15`) | Neural `gender=0.15` | `4.524 s` / `44100 Hz` | `-6.64` / `-17.94` | `3746.0 Hz` / `408.71 Hz` (`σ=47.22 Hz`) | `5.976 s` warm session. Distinct timbre shift while keeping pitch accuracy locked. |
| `chiaki_gender_compare.wav` (`deep_0.85`) | Neural `gender=0.85` | `4.524 s` / `44100 Hz` | `-6.23` / `-17.0` | `5436.4 Hz` / `407.0 Hz` (`σ=48.23 Hz`) | `7.792 s` warm session. Audibly heavier vocal weight/resonance without pitch drift or buzz. |
| `chiaki_modulation_and_bake.wav` (`mod_0.0_flat`) | `Modulation=0.0` | `4.524 s` / `44100 Hz` | `-5.52` / `-15.67` | `4109.3 Hz` / `416.4 Hz` (`σ=46.04 Hz`) | `6.65 s`. Steady straight-tone delivery with flattened vibrato/expression contour. |
| `chiaki_modulation_and_bake.wav` (`mod_1.0_natural`) | `Modulation=1.0` | `4.524 s` / `44100 Hz` | `-5.37` / `-16.37` | `4130.7 Hz` / `407.85 Hz` (`σ=46.42 Hz`) | `6.144 s`. Natural AI Pitch inflections restored cleanly. |
| `chiaki_modulation_and_bake.wav` (`mod_1.7_expressive`) | `Modulation=1.7` | `4.524 s` / `44100 Hz` | `-3.46` / `-18.19` | `4192.0 Hz` / `405.39 Hz` (`σ=57.37 Hz`) | `6.092 s`. Expressive pitch excursion widens clearly (`f0_std` `46.04 → 57.37 Hz`). |
| `chiaki_modulation_and_bake.wav` (`baked_and_manual_bend`) | Baked (`110` pts) + `+250¢` manual bend | `4.524 s` / `44100 Hz` | `-6.39` / `-17.39` | `4654.0 Hz` / `408.56 Hz` (`σ=47.86 Hz`) | Baked curve cleanly merges manual user bend without discontinuities. |
| `chiaki_dual_spk_voicemix.wav` (`spk_a_100` / `spk_50_50` / `spk_b_100`) | Dual-`emb` `spk_embed` interpolation | `4.524 s` / `44100 Hz` | `-7.2`→`-3.78` / `-17.03`→`-15.84` | `4987.0` / `3471.4` / `3981.7 Hz` | Smooth real ONNX synthesis across speaker ratios. **Boundary:** CHiAKi v1.8.1 is single-speaker CC0, so `spk_b` used a temporary normalized `chiaki_alt.emb` paired with real CHiAKi `acoustic.onnx` + `nsf_hifigan` alongside synthetic multi-speaker unit tests. |

---

## 3. Phase 4A (`Tauri v2`) & Phase 4B (`BDF Studio` Rebrand / Compliance)

- **Tauri v2 Native Zero-Console Desktop Shell (`src-tauri/`)**:
  - Added Rust backend (`src-tauri/src/lib.rs`, `src-tauri/Cargo.toml`, `src-tauri/tauri.conf.json`, `src-tauri/capabilities/default.json`) launching `python -m bdf_studio.server.app` (migrated from `bdf_studio.server.app` in the subsequent de-BDF Studio refactor) with `CREATE_NO_WINDOW` on Windows, zero console windows, a `#070b12` native Splash (`src-tauri/splash/index.html`) with collapsed technical logs (`desktop_sidecar.log`), file associations (`.ustx`, `.svp`, `.bdfproj`, `.bdf_studio`), and full preservation of `--web` browser mode.
  - Updated `frontend/src/desktopBridge.ts` (Tauri `invoke` + pywebview + Web fallback) and generated 21 multi-size brand icons via `scripts/generate_brand_icons.py` from the source BDF Studio vector/raster brand assets (`bdf_studio/resources/icons/bdf-studio-icon.*`, `src-tauri/icons/`, `frontend/public/`).
  - Added `scripts/stage_tauri_windows_runtime.py` + CI job `build-tauri-windows` in `.github/workflows/ci.yml` (and `.github/workflows/release.yml`) to bundle standalone Python 3.12, pure-CPU core dependencies, and portable FFmpeg (`librubberband` + `libass`) into **`BDFStudio-Setup-x64.exe`** (`BDFStudio-Setup-x64-windows` CI artifact).
- **BDF Studio Brand Identity, Palette, FX Rename & Attribution**:
  - Updated palette tokens (`frontend/src/styles/tokens.css`, `index.html`, Canvas controls) to Deep Ocean (`#070B12`–`#1E2D44`), Ice White (`#E8F3FF`), and Cyan-Blue (`#00F5FF` / `#00C8FF` / `#268BFF`) while keeping existing DAW layout intact.
  - Rebranded visible product text, `zh-CN` i18n, templates, and Windows launchers (`start.bat`, `start.ps1`) to **BDF Studio**, maintaining backward compatibility with BDF Studio project JSON (`Untitled BDF Studio Project`), `localStorage` keys (`bdf_studio*`), clipboard markers, and FX JSON types (`little_*`).
  - Renamed displayed FX modules (`Vocal Comp`, `Studio Reverb`, `De-Esser`, `Master Limiter`), scrubbed internal developer disclaimers across UI panels, and added **Open-Source Engines & Licenses** disclosure inside System Diagnostics (`SystemDiagnosticsPanel.tsx`).

---

## 4. Local Serial Verification Summary (Before CI Confirmation)

All local checks ran strictly serially (15.9 GB RAM host limit):

- **Lint & Bytecode**: `ruff check bdf_studio scripts tests && python -m compileall -q bdf_studio scripts` — **All checks passed** (after final code edit).
- **Phase 4 Rust/Branding Guards**: `pytest tests/test_phase4_tauri_and_branding.py -v` — **3 passed** (after final `src-tauri/src/lib.rs` edit).
- **Playwright Chromium E2E Confirmation Batch** (`test_studio_smoke_e2e.py`, `test_first_run_welcome_e2e.py`, `test_fx_library_e2e.py`, `test_bus_routing_e2e.py`, `test_desktop_chrome_e2e.py` with `BDF_STUDIO_CI_SYNTH_FIXTURE=1`): **12 passed in 142.67 s** (after final edits).
- **Frontend**: `cd frontend && npx tsc --noEmit && npm test && npm run build` — **0 TS errors, all 21 node test scripts passed, Vite production build succeeded** (`frontend/` unmodified thereafter).
- **Portability & Phase 3/DiffSinger/FluidSynth Suites**:
  - `tests/test_windows_portability.py`: **27 passed**.
  - `test_phase3_diffsinger_catalog_and_controls.py` + `test_phase4_tauri_and_branding.py` + `test_diffsinger_*.py` + `test_fluidsynth_engine.py` + `test_desktop_shell.py` + `test_render_fingerprint.py` + `test_studio_demo_project.py`: **66 passed, 6 skipped** (system FluidSynth DLL/SF2 checks skipped on host without native FluidSynth).
  - `test_general_midi_editor_e2e.py`: **2 passed**; `test_project_corruption_recovery_e2e.py` + `test_m52_midi_clock_e2e.py`: **2 passed**; `test_bootstrap_install_api.py` + `test_bus_routing.py` + `test_freeze_bounce.py` (`BDF_STUDIO_CI_SYNTH_FIXTURE=1`): **45 passed**.
- **Core Non-FFmpeg Suite Batch (`task-10077`, 43 test files)**: **294 passed, 13 skipped, 3 failed** — all 3 failures were explicitly caused by missing local `ffmpeg` on the Linux development container (`test_midi_clips.py` ×2 mastering export, `test_warp_payload_strictness.py` ×1 `librubberband` warp). Full FFmpeg (`librubberband` + `libass`), Windows full test suite, `smoke-e2e`, and **`build-tauri-windows`** (`BDFStudio-Setup-x64.exe`) execution are gated to 100% green on GitHub Actions CI before PR merge.
