# BDF Studio Architecture & Engineering Guide

**BDF Studio** (`bdf_studio`, package `bdf-studio`, `v0.5.0`) is a local-first, open-source AI singing synthesis and multi-track music production workstation. It combines a high-frame-rate browser DAW canvas (`frontend/`), an atomic local FastAPI backend (`bdf_studio/server/`), isolated GPU/CPU neural synthesis adapters (`bdf_studio/engines/`), and a zero-console native Windows desktop shell (`src-tauri/` + Tauri v2, with pywebview and `--web` browser fallbacks).

---

## 1. High-Level System Architecture

```text
+-----------------------------------------------------------------------+
|  Desktop / Browser UI (frontend/: React 19, TypeScript, HTML5 Canvas) |
|  Transport · Arrangement · Piano Roll · Audio Warp · Mixer · Inspector|
|  desktopBridge.ts (Tauri v2 IPC | pywebview API | Web fallback)       |
+---------------------------+---------------------------+---------------+
                            | REST + SSE + Range Media  | CLI / MCP
                            v                           v
+-----------------------------------------------------------------------+
|  Local Workstation Backend (bdf_studio/)                              |
|  - server/app.py: FastAPI API, SSE EventBus, loopback upload/export   |
|  - server/render_service.py: Cancellable FIFO job queue & clip cache  |
|  - server/bootstrap_manager.py: Graphical setup & dependency runner   |
|  - core/: Domain state, editing, timing, F0/phonemes, DSP, interop    |
|  - cli.py (bdf-tool) & mcp_server.py (bdf-mcp stdio/streamable-http)  |
+---------------------------+-------------------------------------------+
                            | VRAMManager Mutual Exclusion & Subprocesses
                            v
+-----------------------------------------------------------------------+
|  Open-Source Engine Adapters (bdf_studio/engines/)                    |
|  - diffsinger.py: OpenUtau DiffSinger ONNX (CPU / CUDA / DirectML)    |
|  - soulx.py + soulx_worker.py: Persistent SoulX-Singer SVS / SVC GPU  |
|  - acestep.py: ACE-Step 1.5 (Vocal2BGM / Lego / Repaint / text2music) |
|  - acemusic_flash.py: Optional local `acemusic` HTTP loopback client  |
|  - separation.py (Demucs) · fluidsynth.py · speech.py · plugins.py    |
+-----------------------------------------------------------------------+
```

---

## 2. Backend & Engine Modules (`bdf_studio/`)

### 2.1 Core Domain & DSP (`bdf_studio/core/`)

- **Project Data & Atomic Persistence (`models.py`, `project_store.py`, `platform_utils.py`)**: Projects serialize cleanly via Pydantic models with schema validation and crash-safe atomic writes (`fsync` + temporary file + `atomic_replace`). Windows concurrent readers use `FILE_SHARE_DELETE` (`read_text_shared`) with `exclusive_file_lock`.
- **Musical Timing (`timing.py`)**: Denominator-aware piecewise variable tempo and measure-addressed time signature math shared across arrangement editing, piano roll grids, audio warp target ticks, and score interchange. Straight linear tempo segments use exact logarithmic integration/inversion; curved segments evaluate a deterministic 64-piece linear approximation.
- **Voice, Phonemes & Pitch (`phonemes.py`, `pronunciation.py`, `pitch.py`, `expression.py`, `breath.py`)**:
  - Beat-anchored vowel alignment (default pre-onset consonants within 40–90 ms).
  - Mandarin (`pypinyin`), Cantonese (`pycantonese`), English (`cmudict` / `nltk` fallback), and Japanese (`diffsinger_phonemes.py` Kana/Romaji + `dsdict-*.yaml`).
  - Clip-local vocal rendering (`vocal_rendering.py`) with per-clip content fingerprints (`render_fingerprint.py`, matched verbatim by `frontend/src/renderFingerprint.ts`) and whole-track conservative fallback when cross-clip boundaries require it.
- **Audio Editing, Warp & Mastering (`audio.py`, `audio_editing.py`, `effects.py`, `crossfade.py`, `consolidation.py`, `freeze.py`)**:
  - Real decoded waveform peaks, clip trims/gains/fades, automatic equal-power crossfades, FFmpeg/Rubber Band piecewise warp markers, reverse-with-warp mirroring, `-3 dBFS` normalization, and monophonic pYIN + `faster-whisper` Audio-to-MIDI extraction.
  - Per-track inserts (`Vocal EQ`, `EQ 3`, `Vocal Comp` / `little_compressor`, `Studio Reverb` / `little_reverb`, `De-Esser` / `little_deesser`, `Master Limiter` / `little_limiter`), `Room Effect` spatial filtering, and pre-master/master timeline export (`exporters/master.py`).
- **Curated Asset Catalog (`open_catalog.py`, `diffsinger_library.py`, `voice_library.py`)**: Installs third-party open voicebanks (`CHiAKi v1.8.1`), vocoders (`nsf_hifigan`), and free GM SoundFonts (`GeneralUser GS`, `FluidR3 GM`) solely into the user's runtime `BDF_STUDIO_DATA_DIR` with HTTPS enforcement, SHA-256 verification, and `.sf2` RIFF/sfbk container checks. No weights or proprietary voice catalogs are bundled in git.

### 2.2 Synthesis & Separation Engines (`bdf_studio/engines/`)

- **`DiffSingerEngine` (`diffsinger.py`, `diffsinger_phonemes.py`)**:
  - Validates upstream OpenUtau DiffSinger ONNX graphs (`dsconfig.yaml`, `dur.onnx`, `linguistic.onnx`, `pitch.onnx`, `variance.onnx`, `acoustic.onnx`, and `nsf_hifigan`).
  - Supports multi-language G2P (`zh`/`yue`/`en`/`ja`), lazy per-language `yaml.BaseLoader` dictionary caching, hot ONNX `InferenceSession` caching, true `pitch.onnx` AI Pitch overlay/bake & `Modulation (5)` scaling, neural conditioning channels (`breathiness`, `tension`, `energy`, `voicing`, `gender`), and convex `spk_embed` VoiceMix on multi-speaker banks.
  - Dynamically selects `CUDAExecutionProvider` (NVIDIA) or `DmlExecutionProvider` (Windows DirectML) inside `VRAMManager` before falling back to `CPUExecutionProvider`.
- **`SoulXSingerEngine` (`soulx.py`, `soulx_worker.py`)**:
  - Persistent warm GPU worker process eliminates repeated PyTorch/CUDA/model cold-start overhead on consecutive renders, reusing `-18 dB` RMS normalized zero-shot references and content-hashed preprocessing caches (`BDF_STUDIO_SOULX_CACHE`), with configurable idle eviction (`BDF_STUDIO_SOULX_IDLE_TIMEOUT_S`) and explicit unload (`/api/system/soulx-worker/unload`).
- **`ACEStepEngine` (`acestep.py`, `_acestep_runner.py`) & `Demucs` (`separation.py`)**:
  - Executed inside isolated subprocesses serialized by `VRAMManager` for `Vocal2BGM` (`complete`), instrumental `lego` layer addition, interval `repaint`, sound generation, and `htdemucs` stem separation.
- **`ACEMusicFlashClient` (`acemusic_flash.py`) & ABC Exporter (`exporters/abc_score.py`)**:
  - Loopback HTTP client (`BDF_STUDIO_ACEMUSIC_URL` or `127.0.0.1:23765..23784`) driving a user-installed `acemusic` daemon for 48 kHz streaming song generation, Cover/Retake (`abc_prefix`), Video Composer scoring, and Flash -> Demucs -> Vocal-to-MIDI workflows, exporting lossless ABC scores directly from project notes/chords without CC-BY-NC dependencies.
- **`FluidSynth` (`fluidsynth.py`), `Piper` (`speech.py`), `MIDI-DDSP` (`midi_ddsp.py`), & Native Plugins (`plugins.py`)**:
  - General MIDI rendering via system FluidSynth + catalog/local `.sf2` with deterministic preview fallback; offline Piper speech storyboards; optional isolated VST3/AU/LV2 native effect hosting via `pedalboard` subprocesses (`bdf_studio/engines/plugins.py`).

### 2.3 Resource Scheduling (`VRAMManager`)

Because workstation GPUs commonly have 8–16 GB VRAM, `bdf_studio/engines/vram.py` enforces mutual exclusion across heavyweight neural model families using an explicit file lock (`BDF_STUDIO_VRAM_LOCK_PATH`):
- Never holds `SoulX-Singer`, `ACE-Step 1.5`, `Demucs`, `faster-whisper` CUDA, and GPU `DiffSinger` sessions resident simultaneously unless explicitly scheduled.
- Unloads the active resident worker before invoking another GPU model family, with telemetry via NVML/`nvidia-smi` avoiding unnecessary parent-process CUDA contexts.

---

## 3. Acoustic Invariants & Truth Discipline

BDF Studio treats the following engineering rules as non-negotiable invariants enforced by automated tests (`tests/test_acoustic_invariants.py`, `tests/test_fixture_pipeline.py`, `tests/test_render_fingerprint.py`):

1. **No Fake Production Audio**: Production render paths never substitute sine waves, white noise, or silence when models or FFmpeg are missing. Deterministic test synthesis lives strictly inside `bdf_studio/engines/fixture.py` and refuses execution unless `BDF_STUDIO_CI_SYNTH_FIXTURE=1`.
2. **Pitch Integrity**: Transposition and synthesis never silently octave-fold or clamp out-of-range notes; F0 smoothing filters unvoiced 0 Hz gaps and isolated octave spikes without flattening genuine melodic leaps.
3. **Phoneme & Timing Integrity**: Unknown lyrics and vowel-less manual overrides fail loudly instead of substituting placeholder `"la"` syllables.
4. **Honest Mixing & Calibration Bounds**: Internal DSP and mastering target **48 kHz** output and enforce `true_peak <= -1.0 dBTP` via true-peak safety limiting (`Master Limiter` / mastering export).

---

## 4. Desktop Shell & Frontend (`src-tauri/`, `bdf_studio/desktop.py`, `frontend/`)

- **Tauri v2 Native Desktop (`src-tauri/src/lib.rs`)**:
  - Launches headless Python backend (`python -m bdf_studio.server.app`) using `CREATE_NO_WINDOW` on Windows, displays an immediate `#070b12` native Splash (`src-tauri/splash/index.html`) with expandable `desktop_sidecar.log` diagnostics, registers `.ustx`/`.svp`/`.bdfproj`/`.openace` file associations, and routes native file dialogs and window controls via Tauri IPC commands.
  - Packaged on CI (`build-tauri-windows`) into `BDFStudio-Setup-x64.exe` (NSIS) using `scripts/stage_tauri_windows_runtime.py` with standalone Python 3.12, pure-CPU core dependencies, and portable FFmpeg (`librubberband` + `libass`).
- **Pywebview & Browser `--web` Modes (`bdf_studio/desktop.py`, `frontend/src/desktopBridge.ts`)**:
  - `desktopBridge.ts` abstracts Tauri `invoke`, `pywebview` Python bridge calls, and standard browser web mode transparently. Desktop file/dialog/export endpoints authenticate using `x-bdf-studio-desktop-token` (accepting legacy `x-openace-desktop-token`).
  - Running `bdf-server` or `--web` exposes the full React DAW over HTTP/SSE for Linux/macOS or remote GPU workstations without desktop dependencies (non-loopback `--host 0.0.0.0` bindings automatically require a bearer/session API token generated at startup or supplied via `--api-token` / `BDF_STUDIO_API_TOKEN`).
- **Design System (`frontend/src/styles/`)**:
  - Built on custom `Daw*` UI controls (`frontend/src/components/daw/`), midnight-navy to ice-cyan token variables (`--bdf-*` in `tokens.css`), canvas-accelerated piano roll/arrangement/waveform rendering, and complete English/Simplified Chinese (`frontend/src/i18n/zhCN/`) localization.

---

## 5. Automation Interfaces & Configuration

### CLI Entrypoints (`pyproject.toml`)

| Command | Target | Purpose |
|---|---|---|
| `bdf-desktop` | `bdf_studio.desktop:main` | Desktop launcher with splash, multi-window management, and `--web` fallback |
| `bdf-server` | `bdf_studio.server.app:run` | Headless HTTP + SSE workstation server (`http://127.0.0.1:8787`) |
| `bdf-tool` | `bdf_studio.cli:main` | Atomic CLI for project creation, editing, rendering, interop, and diagnostics |
| `bdf-mcp` | `bdf_studio.mcp_server:main` | MCP server (`stdio` / `streamable-http`) exposing validated DAW operations |
| `bdf-install-shortcut` | `bdf_studio.core.desktop_shortcut:main` | Per-user Windows Desktop & Start Menu shortcut installer |

### Primary Environment Variables (`BDF_STUDIO_*`)

All variables resolve `BDF_STUDIO_<KEY>` first and fall back to historical `OPENACE_<KEY>` aliases via `bdf_studio.core.platform_utils.env_get`:

- `BDF_STUDIO_HOST`, `BDF_STUDIO_PORT`, `BDF_STUDIO_DATA_DIR`, `BDF_STUDIO_FRONTEND_DIST`, `BDF_STUDIO_WEB`
- `BDF_STUDIO_DESKTOP_SHELL`, `BDF_STUDIO_NATIVE_FRAME`, `BDF_STUDIO_RESTORE_SUBWINDOWS`
- `BDF_STUDIO_DIFFSINGER_DIR`, `BDF_STUDIO_DIFFSINGER_VOCODER_DIR`, `BDF_STUDIO_DIFFSINGER_PROVIDER`, `BDF_STUDIO_DIFFSINGER_CPU`
- `BDF_STUDIO_SOULX_REPO`, `BDF_STUDIO_SOULX_CACHE`, `BDF_STUDIO_SOULX_WARM_WORKER`, `BDF_STUDIO_SOULX_IDLE_TIMEOUT_S`
- `BDF_STUDIO_ACESTEP_REPO`, `BDF_STUDIO_ACEMUSIC_URL`, `BDF_STUDIO_VRAM_BUDGET_GB`, `BDF_STUDIO_VRAM_LOCK_PATH`
- `BDF_STUDIO_FLUIDSYNTH_DLL`, `BDF_STUDIO_FLUIDSYNTH_SF2`, `BDF_STUDIO_PLUGIN_PATHS`
- `BDF_STUDIO_WHISPER_MODEL`, `BDF_STUDIO_WHISPER_DEVICE`, `BDF_STUDIO_WHISPER_COMPUTE_TYPE`
- `BDF_STUDIO_CI_SYNTH_FIXTURE` (strictly `0` in production; `1` for fixture CI orchestration only)

---

## 6. Project, Interchange & Repository Layout

- **Supported Import / Export Formats**:
  - Projects: BDF Studio / legacy OpenACE JSON (`.bdfproj`, `.openace.json`) and portable template packages (`.openace-template.zip`).
  - Scores & Multi-Track Projects: UtaFormatix `.ufdata`, OpenUtau `.ustx`, Synthesizer V `.svp`, VOCALOID `.vpr`, Standard MIDI `.mid` + `.lrc`, MusicXML `.musicxml`/`.xml`/`.mxl`.
  - Audio & Video: WAV, FLAC, MP3, OGG, APE (via FFmpeg), karaoke `.mp4` MV export (`libass` `\kf`), scoring video `.mp4`.

```text
bdf_studio/
  core/          Domain models, persistence, timing, DSP, catalog, interop logic
  engines/       DiffSinger, SoulX, ACE-Step, Flash client, Demucs, FluidSynth, plugins
  exporters/     Master/stem WAV, ABC, MIDI/LRC, USTX, SVP, UFDATA, VPR, Video MP4
  importers/     Audio+ASR, MIDI, MusicXML, USTX, SVP, UFDATA
  resources/     Bundled Apache-2.0 voice prompts, phoneset snapshot, BDF icons
  server/        FastAPI app, SSE event bus, render service, bootstrap install manager
frontend/
  src/           React DAW UI, Canvas editors, audio engine, desktop bridge, i18n
src-tauri/       Rust Tauri v2 desktop wrapper, capabilities, dark splash, icons
scripts/         Model/dependency bootstrapper, icon generator, Tauri staging, GPU verifiers
skills/bdf-studio/ Agent skill documentation for bdf-tool & bdf-mcp
tests/           Backend unit, acoustic contract, portability, and Playwright E2E tests
```
