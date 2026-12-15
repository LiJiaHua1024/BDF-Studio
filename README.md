**English** | [简体中文](README.zh-CN.md)

# BDF Studio *(formerly OpenACE)*

[![CI](https://github.com/LiJiaHua1024/OpenACE/actions/workflows/ci.yml/badge.svg)](https://github.com/LiJiaHua1024/OpenACE/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/LiJiaHua1024/OpenACE)](https://github.com/LiJiaHua1024/OpenACE/releases)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**BDF Studio** (evolved cleanly from **OpenACE**, maintaining full backward compatibility with legacy OpenACE project JSON, CLI commands, and local profiles) is a local-first, open-source virtual singer & AI music production DAW workstation—built cleanly with zero bundled proprietary voicebanks, zero commercial visual/font assets, and zero cloud API-key lock-in.

- **Tauri v2 zero-console native desktop shell + Ocean Midnight UI:** Ships a double-click Windows NSIS installer (`BDFStudio-Setup-x64.exe` with embedded Python 3.12 runtime, pure-CPU core dependencies, and portable FFmpeg) featuring a dark splash progress screen and collapsed technical logs, while preserving `--web` / `openace-server` mode for Linux/remote GPU workflows, built-in **EN / 简体中文** switching, and `59.26 FPS` playback / `59.50 FPS` scroll at `1400×900@2x` with 3,000 notes
- **Open DiffSinger & Zero-Shot SoulX voice architecture:** Supports curated in-app HTTPS/SHA-256 OpenUtau DiffSinger voicebank + `nsf_hifigan` + GM SoundFont installation alongside **SoulX-Singer** (Apache-2.0), ONNX Runtime GPU acceleration (`CUDAExecutionProvider` / Windows `DmlExecutionProvider` with CPU fallback), neural `Gender` (`GENC`), editable **Bake AI Pitch**, and `Modulation (5)` scaling—keeping code, model weights, and voice references cleanly separated
- **Full CPU DAW editing & cross-software export** (`.ustx`, `.svp`, `.vpr`, `.ufdata`, `.mid` + `.lrc`, MusicXML, WAV, lyric MP4) even without a GPU
- **Agent-native automation** via CLI (`openace-tool`), MCP (`openace-mcp`), and real-time FastAPI SSE UI sync

![OpenACE V2.5 Fullscreen Canvas](docs/screenshots/01_canvas.png)

---

## Workstation Visual Tour

| Unified Single-Row Clip Editor | Stereo Audio Warp Editor |
|---|---|
| ![Clip Editor](docs/screenshots/02_clip_editor.png) | ![Audio Warp Editor](docs/screenshots/03_audio_warp.png) |
| Floating rounded editor with unified `38px` top bar, Piano Roll with Mandarin/English/Cantonese `[phoneme]` tags, area-filled expression curves, `Global` knob, and bottom pill switcher. | Dual-channel filled `L/R` waveform envelope, musical bar/beat ruler, shield-pill Warp markers, horizontal `Gain`/`Pitch`/`Formant` knobs, and Rubber Band / AI tools. |

| Push-Aside FX & Room Effect + Horizontal Mixer | Retractable Tabbed Studio Inspector |
|---|---|
| ![FX Panel and Mixer](docs/screenshots/04_fx_room.png) | ![Studio Inspector Drawer](docs/screenshots/05_studio_drawer.png) |
| Left-docked `FX Panel` (`Basic Effects`: `EQ3`, `VERB`, `EQV`, `COMP`, `DES`, `LIM` + perspective `Room Effect`) paired with `1:1` scroll-synced stereo faders. | On-demand inspector drawer (`Voice`, `Lyrics`, `AI`, `Library`, `Jobs`, `Export`) leaving the full arrangement canvas uncluttered at rest. |

### Phase 3 & Phase 4 — BDF Studio Identity, Tauri v2 Desktop Shell & DiffSinger OOBE (`docs/bdf_studio_phase3_phase4_validation/REPORT.md`)

- **Curated DiffSinger & GM SoundFont Installer (`openace/core/open_catalog.py`):** Install community OpenUtau DiffSinger banks (`chiaki_v181`), `nsf_hifigan` vocoders, and GM SoundFonts (`GeneralUser_GS.sf2`, `FluidR3_GM.sf2`) inside Studio Setup, CLI, or MCP over verified HTTPS + SHA-256/`RIFF`/`sfbk` validation with zero weights bundled in git, and FluidSynth configured to prioritize user-downloaded SoundFonts first.
- **GPU DiffSinger (`CUDA` / Windows `DirectML`), Neural `Gender`, `Modulation (5)` & Editable `AI Pitch` Bake:** `DiffSingerEngine` dispatches ONNX Runtime sessions across CUDA, Windows DirectML, and CPU fallback inside `VRAMManager`; exposes neural `Gender` (`GENC`) end-to-end (automation, `.ustx`, fingerprints, REST/CLI/MCP); and supports one-click **Bake to Pitch Curve**, partial-selection recalc, and `Modulation (5)` scaling of AI Pitch curves.
- **Tauri v2 Zero-Console Shell & Brand Compliance:** `src-tauri/` hosts WebView2 and a silent FastAPI sidecar (`CREATE_NO_WINDOW`) behind an Ocean Midnight (`#070B12`–`#1E2D44`) / Cyan-Blue (`#00F5FF`–`#268BFF`) splash & workstation palette, with original FX display names (`Vocal Comp`, `Studio Reverb`, `De-Esser`, `Master Limiter` preserving legacy `little_*` JSON keys), `--web` mode preserved, and an in-app **Open-Source Engines & Licenses** disclosure (`SoulX-Singer`, `ACE-Step`, `ACE Music v1 Flash`, `OpenUtau DiffSinger`, `Piper`, `Demucs`, `FluidSynth`).

### v0.5.0 DiffSinger ONNX SVS, Japanese, VoiceMix, Phoneme Drag & Flash v2

- **OpenUtau DiffSinger ONNX Core (`auto` / `diffsinger` / `soulx` routing):** Import any OpenUtau-compatible DiffSinger voicebank (directory, `.zip`, `.ouvb`) and `nsf_hifigan` vocoder (`.oudep`), inspect true `linguistic` / `dur` / `pitch` / `variance` / `acoustic` ONNX signatures dynamically, run warm cached `onnxruntime` sessions (`0.533 s` warm AI Pitch overlay, `~1.3x RTF` on CPU for 2 bars), drive true neural `Air` / `Tension` / `Energy` / `Falsetto` variance embeddings where supported, and audition real Mandarin/Japanese/English CHiAKi v1.8.1 validation metrics in [docs/diffsinger_v05_validation/REPORT.md](docs/diffsinger_v05_validation/REPORT.md).
- **Japanese (`ja`) & Expressive Control:** Pure-Python Hiragana/Katakana/Romaji G2P + lazy `yaml.BaseLoader` `dsdict-*.yaml` caching unlocks native Japanese singing; multi-speaker DiffSinger voicebanks expose true convex `spk_embed` **VoiceMix**; Piano Roll adds an inline visual per-phoneme timing drag strip (`Phonemes` + `Sync AI Phonemes`) feeding edited `durations` directly into `acoustic.onnx`; `.ustx` (DiffSinger curves & offsets) and new `.svp` project imports round-trip cleanly alongside `ACE Music v1 Flash` in Video Composer (`≤600 s`), Music Enhancer, `abc_prefix` retake, and `Flash → Demucs → Vocal-to-MIDI`.

### v0.4.0 Real-GPU Core Singing & Flash Score-to-Song

- **ACE Music v1 Flash Score-to-Song (`Flash Score`):** Exports OpenACE vocal notes, lyrics, Chord Track symbols, tempo/meter, and optional MIDI directly into lossless ABC notation (zero `SheetSage2` dependency) and drives a user-installed local `acemusic` HTTP daemon (`127.0.0.1:23765–23784`, weights never bundled) with real-time `48 kHz` stereo streaming preview, forked-session retake, and one-click arrangement import + optional `Demucs htdemucs` stem split. On 16 GB VRAM GPUs (e.g., Tesla T4), launch Flash with `acemusic service start --staged` for Demucs headroom.
- **SoulX-Singer Persistent Warm Worker & Vocal Assist:** Eliminates per-render model cold reloads on GPU (cutting Tesla T4 repeat SVS renders from `59.11 s` cold to **`13.35 s`** end-to-end / **`10.18 s`** pure inference, while explicit unload + CUDA `faster-whisper` subprocess isolation returns VRAM cleanly to baseline), adds `-18 dB` RMS non-destructive reference normalization, Piano Roll comfort pitch-range guides, auto/suggested semitone shifting (`vocal_pitch_shift` / `vocal_auto_shift`), explicit `Score / Melody` effective mode visibility, opt-in beginner auto-fill lyrics, and one-click `OpenACE Vocal Polish` EQ/Comp/Reverb polish. Verified on physical NVIDIA Tesla T4 in [docs/gpu_v04_validation/REPORT.md](docs/gpu_v04_validation/REPORT.md).

### v0.2.0 Real-GPU Listening Showcase & Studio Demo

- **Natural `--control score` Singing (`0.973` ASR clarity)** — Open `Project Library` → **Open Studio Demo** (`POST /api/projects/studio-demo`) for the built-in F-major ballad `OpenACE Studio Demo：晚风与星海`, or switch per-track **Pitch control** (`Auto / Score / Melody`). Listen directly to physical Tesla T4 outputs in [docs/gpu_studio_demo/REPORT.md](docs/gpu_studio_demo/REPORT.md) ([studio_demo_master_192k.mp3](docs/gpu_studio_demo/studio_demo_master_192k.mp3), [studio_demo_vocal_dry_192k.mp3](docs/gpu_studio_demo/studio_demo_vocal_dry_192k.mp3)).
- **Multilingual & ACE-Step Physical T4 Validation** — English (`1.0` ASR), Cantonese (`yue`, `0.8–0.9` ASR), and Mandarin/English mixed `--control score` dry vocals alongside real `repaint`, `complete` (`Vocal2BGM`), `lego` strings layering, and `cover` enhancement samples live in [docs/gpu_v02_validation/REPORT.md](docs/gpu_v02_validation/REPORT.md).

### First-Run Templates & Portable Song Templates

- **Clean first-run starter card:** On a fresh or untouched-blank workspace, OpenACE shows one dismissible local-first card for opening the Studio Demo, starting blank, or creating editable projects from four original CC0-style starter skeletons (Pop Ballad 4/4, Chinese Pentatonic Arrangement, Electronic Four-on-the-Floor, and SATB A Cappella).
- **Portable local template packages:** Project Library templates can be exported/imported as `.openace-template.zip` files with schema/manifest validation, path-safe zip members, SHA-256-checked media assets, portable asset references, and bounded custom voice-reference metadata. This is local file-package portability only—not ACE community/cloud Creative Library parity.

### Pronunciation & Harmony Writing Aids

- **Dictionary heteronym quick selection:** In the Piano Roll, a single Mandarin/Cantonese Han lyric note can open real `pypinyin` / rime-cantonese pronunciation candidates from the right-click phoneme editor or `Alt+P`. Choosing a renderable reading writes an exact SoulX syllable-level override, marks missing upstream phoneset readings as unavailable instead of guessing, supports reset-to-automatic, and invalidates the real vocal-render fingerprint.
- **Deterministic harmony tracks:** A vocal track's context menu can create one ordinary editable harmony vocal track using upper/lower thirds, fifths, or octaves. Chord-track events choose documented chord-scale third/fifth quality when present; otherwise the explicit fallback key/scale is used. Voice delay and volume are adjustable, source tracks are never overwritten, and this is an open deterministic writing aid rather than a reproduction of ACE's proprietary smart-harmony logic.

### Render Progress & Shortcut Center

- **In-place vocal render feedback:** Clip-local vocal jobs publish truthful per-clip progress; arrangement clips show passive queued/progress overlays at their exact geometry, the Piano Roll status pill exposes clip-specific progress when available, and finished clip renders are drawn as decoded waveforms in place (with pre-roll trimming) instead of permanent note thumbnails.
- **Searchable customizable shortcuts:** Press `?` or the transport help button to open a bilingual shortcut reference. Arrangement, Piano Roll, Mixer, and Transport actions resolve through one registry; remappable chords persist locally per browser/desktop profile, hard conflicts are rejected, reset/reset-all restore defaults, and browser-controlled paste, mouse gestures, arrow nudging, and virtual-piano note letters remain explicitly reference-only.

---

## CPU vs. NVIDIA GPU Capability Matrix

OpenACE cleanly separates **DAW authoring, DSP mixing, and score interoperability** (which run completely on CPU) from **heavy neural audio synthesis** (which requires an NVIDIA GPU):

| Capability | Works on CPU-Only Machine? | Requires NVIDIA GPU (~12 GB VRAM)? | Notes |
|---|:---:|:---:|---|
| Arrangement, Piano Roll, Lyrics, Phonemes, Pitch/Vibrato/Automation | ✅ Yes | — | Full multi-track timeline, WebAudio playback, Undo/Redo, and 60FPS UI |
| Mixer (`EQ3`, Compressor, Limiter, De-Esser, Vocal EQ, Room), Audio Warp, Master WAV / MP4 Export | ✅ Yes | — | Local DSP, Rubber Band proxy warp, EBU R128 `-14.0 LUFS` export, ffmpeg MP4 karaoke |
| Chord Track, Video Track, General MIDI Clips, Recording (Mic & Web MIDI) | ✅ Yes | — | FluidSynth GM SF2 export when installed (documented fallback otherwise); Video monitor & audio detach |
| Format Interop (`.ustx`, `.svp`, `.vpr`, `.ufdata`, `.mid`/`.lrc`, `.musicxml`) | ✅ Yes | — | Author & tune in OpenACE on CPU with full `.ustx`/`.svp` round-trip interchange |
| OpenUtau DiffSinger ONNX Singing (`zh`/`ja`/`en`/`yue`, AI Pitch, VoiceMix) | ✅ Yes (`~1.3x` CPU RTF) | ⚡ Faster | Runs on CPU via `onnxruntime` with warm sessions; optional GPU acceleration |
| Speech Generator (Piper TTS), Audio-to-MIDI (pYIN), ASR Lyrics (`faster-whisper`) | ✅ Yes | ⚡ Optional | Piper runs `use_cuda=False` cleanly on CPU; `faster-whisper` runs on CPU or GPU |
| Neural Singing (`SoulX-Singer` SVS) & Voice Conversion (`SoulX-Singer-SVC`) | — | ✅ Required | Persistent warm GPU worker (`~10.2 s` T4 inference repeat hit) + `VRAMManager` eviction |
| Score-to-Song Full Song (`ACE Music v1 Flash` local daemon) | — | ✅ Optional (8–16 GB+) | Optional local `acemusic` HTTP service (`--staged` recommended on 16 GB GPUs with Demucs) |
| Accompaniment / Vocal2BGM / Repaint (`ACE-Step 1.5`) & Stem Split (`Demucs`) | — | ✅ Required | `ACE-Step` `complete` / `repaint` / `text2music` and `htdemucs` separation |

> **Anti-Fake-Audio Policy:** Production builds never fake AI singing with sine waves or noise generators. `OPENACE_CI_SYNTH_FIXTURE=1` enables a clearly labeled electronic test fixture strictly for CI/UI orchestration on CPU-only machines.

---

## Voice Library & Clean-Room IP Separation

OpenACE does **not** bundle proprietary ACE Studio singers, commercial avatars, proprietary fonts, or model weights inside this repository:

- **Zero-Shot Conditioning:** SoulX-Singer synthesizes singing from any clean few-second dry vocal reference WAV/MP3/FLAC rather than fixed closed-source voice packs.
- **Bundled Open Demo Prompts:** Two immutable **Apache-2.0** SoulX-Singer demo references (`Open Demo Voice · Mandarin` and `Open Demo Voice · English`) are bundled for testing zero-shot workflows.
- **Custom Local Voice Library:** Upload or drag custom voice samples into OpenACE's voice library (`All`, `Demo`, `User`, `Likes`, `Recent`), inspect measured peak/clipping/RMS/voiced duration metrics, trim non-destructively into custom copies, or build local **Unison** presets (up to 8 layers with local offset/spread).
- **Separate Model Bootstrap:** Open model code (`SoulX-Singer`, `ACE-Step 1.5`) and public HuggingFace weights are fetched separately into `external/` and `models/` by `scripts/bootstrap_models.py` / `scripts/verify_local_gpu.py`.

---

## Supported Vocal Languages

| Track / Note Language | Phoneme Frontend | Status | Notes |
|---|---|:---:|---|
| Mandarin (`zh`) | `pypinyin` + strict initial/final split | ✅ Supported | Supports melisma `-`, per-note overrides, 40–90 ms consonant pre-onset |
| Cantonese (`yue`) | `pycantonese` (tone-bearing Jyutping) | ✅ Supported | Explicit onset/nucleus/coda editing & `yue_*` SoulX phones |
| English (`en`) | CMUdict → ARPAbet | ✅ Supported | Word/phoneme decomposition anchored at first vowel |
| Mixed Mandarin + English (`mixed`) | Script segmentation (`zh_*` + `en_*`) | ✅ Supported | Dominant-language conditioning with mixed phoneme metadata |
| Mixed Cantonese + English (`mixed-yue`) | Script segmentation (`yue_*` + `en_*`) | ✅ Supported | Explicit Cantonese/English track & per-note overrides |
| Japanese (`ja`) | Pure-Python Kana/Romaji + `dsdict-ja.yaml` | ✅ Supported (DiffSinger) | Unlocked in `v0.5.0` via OpenUtau DiffSinger ONNX (`soulx` engine still rejects `ja`) |

---

## Acoustic Invariants

OpenACE treats the following invariants as hard correctness gates:

1. **Interval Conservation:** Transposition shifts uniformly in semitones with zero octave folding or range clamping.
2. **F0 Hygiene:** Unvoiced `0 Hz` frames are masked cleanly (`NaN` in diagnostics, valid UV handling in SoulX metadata) and isolated octave jumps are corrected without flattening intentional leaps.
3. **Beat-Anchored Phonemes:** The primary vowel starts at exact beat onset (`0 ms`), while pre-vowel consonants sit in the `40–90 ms` pre-onset zone.
4. **Strict Lyric Errors:** Unknown words or unsupported scripts raise explicit validation errors instead of silently rendering placeholder `"啦 / la"`.

---

## Quick Start

### 1. Local Workstation (CPU / UI & DAW Workflow)

**Prerequisites:** Python `>= 3.10`, Node.js `>= 18` (only needed to build the frontend), and `ffmpeg` in `PATH` (for WAV loudness normalization, Audio Warp, & karaoke MP4 export — on Windows, use a full build with `librubberband` and `libass`).

#### Linux / macOS

> **Zero-Node Quick Option:** Download the `OpenACE-*-unix-prebuilt-ui.tar.gz` archive from [GitHub Releases](https://github.com/LiJiaHua1024/OpenACE/releases), extract it, and run `./start.sh` directly without Node.js.

```bash
git clone https://github.com/LiJiaHua1024/OpenACE.git
cd OpenACE

# Quick launch (creates .venv, installs ., builds frontend if missing, starts server)
OPENACE_CI_SYNTH_FIXTURE=1 ./start.sh
```

Or step-by-step:

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cd frontend && npm install && npm run build && cd ..

# Run server (fixture flag only needed if testing vocal render orchestration on CPU)
OPENACE_CI_SYNTH_FIXTURE=1 .venv/bin/openace-server
```

#### Windows 10 / 11

> **Recommended Zero-Prerequisite Desktop Installer (`BDFStudio-Setup-x64.exe`):** Download the `BDFStudio-Setup-x64-windows` artifact from [GitHub Actions CI](https://github.com/LiJiaHua1024/OpenACE/actions) (or future Releases) and run `BDFStudio-Setup-x64.exe`—zero Python, zero Node.js, and zero console windows (`Tauri v2` + WebView2 + embedded Python 3.12 runtime + portable FFmpeg + `.ustx`/`.svp`/`.bdfproj`/`.openace` associations).
>
> **Portable Prebuilt UI Bundle Option:** Alternatively extract `OpenACE-*-windows-prebuilt-ui.zip` / `BDFStudio-*-windows-prebuilt-ui.zip` and double-click `start.bat` (or `start.ps1`)—passes `--web` / `-Web` when you want browser mode.

```powershell
# Recommended: install full FFmpeg (includes librubberband + libass) and restart terminal
winget install Gyan.FFmpeg

git clone https://github.com/LiJiaHua1024/OpenACE.git
cd OpenACE

# Double-click start.bat or run PowerShell launcher for the native desktop window:
powershell -ExecutionPolicy Bypass -File .\start.ps1
# Browser mode instead of desktop window:
powershell -ExecutionPolicy Bypass -File .\start.ps1 -Web -OpenBrowser
# Optional native Windows titlebar fallback instead of the frameless OpenACE strip:
powershell -ExecutionPolicy Bypass -File .\start.ps1 -NativeFrame
# Equivalent advanced override: set OPENACE_NATIVE_FRAME=1 before launch.
# Foreground diagnostic mode when troubleshooting startup:
powershell -ExecutionPolicy Bypass -File .\start.ps1 -Console
# Install per-user Desktop + Start Menu shortcuts that launch silently with pythonw.exe:
powershell -ExecutionPolicy Bypass -File .\start.ps1 -InstallShortcut
# The shortcut installer can also be inspected/run directly:
.venv\Scripts\python.exe scripts\install_desktop_shortcut.py --dry-run
```

Desktop mode starts silently through `pythonw.exe` when the environment is ready, shows an instant dark Splash page while the local engine becomes healthy, and writes rotating UTF-8 runtime logs to `data\logs\openace.log` (`openace.log.1` and later are rotated backups). Use `start.bat --console` or `start.ps1 -Console` for a foreground diagnostic console. The Setup / Runtime Diagnostics panel also includes **View runtime log** and **Open log directory** actions.

The native shell persists its main-window position/size/maximized state plus the geometry and popped-out state of the Mixer, Video, Setup, and Jobs subwindows in `data\desktop_state.json` (or `%OPENACE_DATA_DIR%\desktop_state.json`). Saved positions are checked against the currently connected monitors before restoration so unplugging an external display does not leave windows off-screen. Previously open subwindows reopen after the local engine is healthy; use `start.ps1 -NoRestoreSubwindows`, `start.bat --no-restore-subwindows`, or `OPENACE_RESTORE_SUBWINDOWS=0` to opt out for a launch while still remembering geometry.

Desktop mode uses native Open/Save dialogs for project, audio, MIDI, and video file selection; the dialogs choose paths only, while the existing real importers/exporters perform the work. Exports are still generated by the normal validated pipeline and then atomically copied to the chosen target, render/export results can be revealed in the OS file manager, and closing the main window with unsaved project changes offers **Save and exit**, **Exit without saving**, or **Cancel**. Browser mode keeps the existing file-input/download behavior. The Setup diagnostics panel includes a manual non-blocking GitHub release check; OpenACE does not contact the update service at startup.

In browser mode, open **<http://127.0.0.1:8787>**.

### 2. Full Neural GPU Installation (~12 GB NVIDIA GPU)

**Linux:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[gpu]'

# Clone upstream SoulX-Singer / ACE-Step 1.5, fetch weights, and run production smoke check
.venv/bin/python scripts/verify_local_gpu.py --hf-endpoint https://hf-mirror.com  # optional mirror

# Start workstation without fixture mode for real neural inference
.venv/bin/openace-server
```

**Windows 10 / 11 (NVIDIA GPU + CUDA 12 driver):**

```powershell
# Automatically installs CUDA PyTorch wheels first, skips incompatible Linux flash-attn builds,
# applies Windows CRLF-safe upstream patches, fetches weights, and starts the server:
powershell -ExecutionPolicy Bypass -File .\start.ps1 -WithGpu -OpenBrowser
# Optional HF mirror: add -HfEndpoint https://hf-mirror.com
```

Persistent SoulX reference preprocessing and SVC F0 caches are stored atomically in `external/.cache/soulx` (override with `OPENACE_SOULX_CACHE`). On ~12 GB GPUs when combining `faster-whisper` ASR workflows with ACE-Step 1.5 (`~10.5 GB` peak), set `OPENACE_WHISPER_DEVICE=cpu` so Whisper does not hold ~2 GB of CUDA memory resident. Real NVIDIA Tesla T4 verification artifacts live in [docs/gpu_studio_demo/](docs/gpu_studio_demo/), [docs/gpu_v02_validation/](docs/gpu_v02_validation/), [docs/gpu_verification_t4/](docs/gpu_verification_t4/), and [docs/windows_verification/REPORT.md](docs/windows_verification/REPORT.md).

---

## CLI, MCP & Interoperability

### Atomic CLI (`openace-tool`)

```bash
openace-tool create-project --title "Starlight"
openace-tool add-track <project-id> --name Lead --language zh
openace-tool add-note <project-id> <track-id> --start 0 --duration 480 --pitch 64 --lyric 星
openace-tool validate <project-id>
openace-tool export <project-id> svp output.svp
OPENACE_CI_SYNTH_FIXTURE=1 openace-tool render-vocal <project-id> <track-id>
```

### Model Context Protocol (`openace-mcp`)

```bash
openace-mcp --transport stdio
openace-mcp --transport streamable-http --host 127.0.0.1 --port 8788
```

External edits performed through `openace-tool` or `openace-mcp` publish loopback SSE notifications to `/api/internal/project-updated` so an open browser workstation updates live without reloading.

### Project & Audio Formats

| Format | Import | Export | Notes |
|---|:---:|:---:|---|
| OpenUtau `.ustx` (`.zip` w/ audio) | ✅ | ✅ | Bidirectional `UNote`, vibrato `in/out`, `dyn`/`pitd` curves, `wave_parts` |
| Synthesizer V `.svp` | — | ✅ | Deterministic UUIDs, blicks timing, `pitchDelta`/loudness/tension/breathiness |
| UtaFormatix `.ufdata` | ✅ | ✅ | Tracks, lyrics, phonemes, piecewise tempo, time signatures, step pitch |
| VOCALOID `.vpr` | — | ✅ | VOCALOID5-shaped stored sequence schema; fallback voice compID, no singer/phoneme mapping claimed |
| Standard MIDI + LRC / MusicXML (`.mid`, `.xml`, `.mxl`) | ✅ | ✅ | Arrangement drag-drop import & polyphonic split/general MIDI support |
| Audio Masters & Video (`.wav`, `.mp3`, `.flac`, `.ogg`, `.mp4`, `.ape` import) | ✅ | ✅ | Two-pass `-14.0 LUFS` / `-1.0 dBTP` WAV mastering & ASS `\kf` karaoke MP4 |

---

## Repository Structure & Documentation

- [openace/core/](openace/core/) — Project schema, piecewise tempo/meter math, phoneme validators, F0 invariants, DSP/FX, warp, unison & libraries
- [openace/engines/](openace/engines/) — Adapters for SoulX-Singer/SVC, ACE-Step 1.5, Demucs, Piper TTS, MIDI-DDSP, serialized `VRAMManager`, and isolated test fixture
- [openace/server/](openace/server/) — FastAPI server, durable job queue, SSE sync, uploads, and media serving
- [openace/exporters/](openace/exporters/) & [openace/importers/](openace/importers/) — Interoperability codecs & EBU R128 mastering
- [frontend/](frontend/) — React + Vite + HTML5 Canvas V2.5 workstation UI (`components/daw/` custom dark controls, `src/i18n/` zero-dependency EN/zh-CN UI i18n)
- [scripts/](scripts/) — Model bootstrap (`bootstrap_models.py`), MIDI-DDSP setup (`setup_midi_ddsp.sh`), and local GPU verifier (`verify_local_gpu.py`)
- [skills/openace/](skills/openace/) — Agent workflow skill

### Honest Project Status & Further Reading

- **[PARITY_MATRIX.md](PARITY_MATRIX.md)** — Capability-by-capability adversarial audit against ACE Studio workflows
- **[KNOWN_ISSUES.md](KNOWN_ISSUES.md)** — Explicit unsupported features, approximations, and clean-room boundaries
- **[VERIFICATION_REPORT.md](VERIFICATION_REPORT.md)** — Full verification report (v0.2.0 Studio Demo & multilingual/ACE-Step T4 validation in [docs/gpu_studio_demo/](docs/gpu_studio_demo/) and [docs/gpu_v02_validation/](docs/gpu_v02_validation/), baseline T4 acceptance in [docs/gpu_verification_t4/](docs/gpu_verification_t4/), Windows Server 2022 + T4 acceptance in [docs/windows_verification/REPORT.md](docs/windows_verification/REPORT.md), V2.5 `59.26 FPS` / `59.50 FPS` UI proof, and browser E2E results)
- **[docs/TECHNICAL_NOTES.md](docs/TECHNICAL_NOTES.md)** — Detailed engineering architecture & per-feature implementation notes
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — Contributor guidelines, clean-room/truthfulness rules, and cross-platform test commands
- **[CHANGELOG.md](CHANGELOG.md)** — Release notes and version history

License: **Apache-2.0** (see [LICENSE](LICENSE) and [pyproject.toml](pyproject.toml)).
