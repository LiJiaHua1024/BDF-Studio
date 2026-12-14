# Changelog

All notable changes to OpenACE are documented in this file.

## [0.3.0] - 2026-12-14

Full workstation parity & hardening release (M1–M6): native desktop polish and starter templates, dictionary pronunciation & chord-aware harmonies, pro Aux/Bus mixer and Freeze/Bounce, independent Add-a-Layer & Music Enhancer workflows, non-destructive Video transforms & dynamic lyric MV templates, optional VST3/AU hosting, external DAW handoff with MIDI Clock sync, 60+ schema/concurrency/interchange hardenings, and the updated forward roadmap in [docs/ROADMAP.md](docs/ROADMAP.md).

### Highlights
- **Desktop Shell & First-Run Onboarding (M1)**: Frameless dark/native desktop chrome (`openace-desktop`), native open/save/folder dialogs, manual GitHub update checker (`openace.core.desktop_files`), OS desktop launcher helpers, and first-run starter welcome card with 4 editable CC0-style templates plus portable `.openace-template.zip` packages.
- **Writing & Productivity Aids (M2)**: Dictionary-backed Mandarin/Cantonese heteronym pronunciation picker (`Alt+P`), deterministic chord-aware harmony track generation, customizable Shortcut Center with conflict checking, and per-clip vocal render progress/revisioned rendered waveforms.
- **Pro DAW Mixer & Arrangement Precision (M3)**: Aux/Bus track routing with post-fader sends and pre-fader Solo/PFL, track Freeze & Bounce-in-Place, real-time EBU R128 Momentary/Short-term/Integrated LUFS & True-Peak metering, and cross-track object snapping in Arrangement.
- **Creative AI Workflows & Video/MV Authoring (M4)**: Dedicated Add-a-Layer (`lego`) and Music Enhancer (`cover` A/B versioned comparison) panels, AudioWorklet loopback latency calibration wizard, Sound Generator loop-ready beat-quantized crossfade DSP + Sound Pool, Speech Storyboard & Creative Library media samples, non-destructive Video picture scale/offset/fade transforms, and 4 zero-copyright dynamic lyric MV templates with live PNG cover frame previews.
- **Extensibility & External DAW Collaboration (M5)**: Optional `pedalboard` native VST3/AU effect insert hosting with process-isolated scanning and bounded offline tail preservation (`openace/engines/plugins.py`); atomic external DAW handoff packages/stems/clip mirrors, hotfolder watcher, MIDI Clock / SPP transport sync, and cross-platform Windows `C:`-drive handoff path policy fix (`openace/core/handoff.py`).
- **Reliability & Strict Agent Parity Hardening (M6)**: 60+ targeted fixes including cooperative `project_mutation_lock` request serialization, strict `extra="forbid"` schemas across all 92 REST `*Request` models and FastMCP tools, discoverable harmony/karaoke vocabularies, VOCALOID5-shaped `.vpr` / fixed-PPQ `.ufdata` / meter-aligned `.ustx` interchange fixes, visible recovery entries for corrupt projects, fail-closed media deletion guards, additive multi-clip deletion, and serialized desktop subwindow close/project-sync state.
- **Forward Product Roadmap ([docs/ROADMAP.md](docs/ROADMAP.md))**: Captured post-v0.3.0 core synthesis architecture prioritizing `ACE Music v1 Flash` local HTTP (`127.0.0.1:23765`) ABC Score-to-Song integration and persistent warm SoulX-Singer worker + default UX overhaul for `v0.4.0`, followed by `DiffSinger` precision SVS in `v0.5.0`.

## [0.2.1] - 2026-12-11

Out-of-the-box onboarding UX, native desktop WebView window shell, Windows dark DWM titlebar, and Git-free / NumPy-2.x-safe installer fixes.

### Highlights
- **Native Desktop WebView Window & Dark Titlebar (`openace-desktop`)**: Wrapped OpenACE in a standalone `pywebview` native window (Edge WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux) with Windows 10/11 dark DWM titlebar styling (`#101115` caption/border) on both main and child windows, live `BroadcastChannel` + SSE-synced standalone sub-windows (`mixer`, `video`, `setup`, `jobs`), browser reload/print/context-menu guards, and automatic `--web` browser fallback.
- **In-App One-Click AI Installer & Live Guide Preview**: Added guided in-app **Fast Install (Vocal only)** and **Full Install** controls inside Setup with real-time SSE install logs, bundled `Open Demo Voice · Mandarin` / `English` automatic fallback so unconfigured vocal tracks synthesize immediately, unrendered vocal track live guide preview during playback, and unified click-outside / `Escape` dismissal across popovers and modals.
- **Windows Installer & Launcher Hardening**: Preserved full parent environment inheritance (`PATH`, `SystemRoot`, `ComSpec`, proxy settings) in `BootstrapInstallManager`, added Windows `git` discovery alongside a pure-Python GitHub ZIP download and unified-diff patching fallback for Git-free environments, preserved NumPy 2.x / SciPy / Numba ABI wheels without downgrading locked Windows `.pyd` extensions, isolated NLTK downloads into fresh subprocesses, and added automatic NumPy/SciPy self-heal checks in `start.bat` and `start.ps1`.

## [0.2.0] - 2026-12-11

Major acoustic quality, direct ACE-Step execution, Windows bootstrap, and pre-release reliability release validated on real NVIDIA Tesla T4 GPUs (Linux & Windows Server 2022).

### Highlights
- **Natural Score-Controlled Singing (`--control score` default & `Pitch control` UI)**: SoulX-Singer defaults cleanly to natural score-guided synthesis (`vocal_control_mode`: `auto` / `score` / `melody`, `vocal-clip-v4` cache key) for human expression, vibrato, scoops, and breath intakes—raising Studio Demo dry vocal Whisper ASR intelligibility from `0.639` to `0.973` (`20.0 cents` median F0 error), alongside verified physical T4 multilingual `--control score` samples for English (`1.0` ASR), Cantonese (`0.8–0.9` ASR), and Mandarin/English mixed singing ([docs/gpu_v02_validation/REPORT.md](docs/gpu_v02_validation/REPORT.md)).
- **Built-In Studio Demo & One-Click Launch**: Added the F-major Mandarin ballad demo project `OpenACE Studio Demo：晚风与星海` (`POST /api/projects/studio-demo` + one-click **Open Studio Demo** button inside `Project Library`), paired with a vocal-pocket BGM mix (`0.56` volume + `2400 Hz / -2.0 dB` EQ raising master lyric ASR from `46/74` to `69/74`) and melisma-folded karaoke ASS/LRC subtitles (`0` trailing `-` hyphens).
- **Direct ACE-Step 1.5 Runner & Physical T4 Validation**: Replaced upstream `cli.py` TOML invocation with `openace.engines._acestep_runner` so `chunk_mask_mode`, `repaint_mode`, `repaint_strength`, `cover_noise_strength`, Base-model `dcw_enabled=False`, `guidance_scale=7.0`, and `lego` 50-step explicit masks reach `AceStepHandler` intact—fixing repaint silent holes (`-64.32 dB -> -16.94 dB` interior RMS) and `lego` Base-model distortion (`sub20hz 0.0228 -> 0.0012`) on real NVIDIA Tesla T4.
- **DSP, DAW & Interoperability Upgrades**: Polyphase anti-aliasing resampling (eliminating `12 kHz` mirroring), clip-local consonant pre-roll preservation, breath sibilant suppression, offline reverb/room convolution gain normalization & decaying tails across tracks/master, vectorized curved tempo inversion, multitrack audio consolidation, vocal `lego` layering, FluidSynth GM SF2 discovery on Windows (Chocolatey / env override), synchronized multi-lane GM controller editing, and MusicXML timewise/grace/multi-verse support.
- **Reliability, Diagnostics & Pre-Release Hardening**: Added the Studio Runtime Diagnostics panel, Windows prebuilt-wheel & ACE-Step dependency bootstrap (`diskcache`, `pytorch-wavelets`, `pywavelets`), and 12 pre-release P1 reliability fixes—thread-safe SSE event bus, `RLock`-guarded render cancellation & `jobs.json` persistence, fresh per-request REST MP4 master rendering, CLI/MCP dynamic loopback port discovery, ACE-Step 10.5 GB T4 VRAM budget, SoulX reference sidecar isolation, malformed UFDATA/USTX/MusicXML 422 hardening, POSIX SIGKILL zombie reaping, silence loudness NaN guard, and stricter launcher partial-venv probes.

## [0.1.0] - 2026-12-07

First public open-source release of **OpenACE**, a local-first virtual singer and AI music production workstation with MCP-native automation.

### Highlights
- **V2.5 Clean-Room Dark Workstation UI**: Canvas/React workstation with custom `components/daw/` controls, Clip Editor, Audio Warp Editor, FX/Room Effect, Studio Inspector Drawer, and live `EN / 简体中文` i18n switching (`?lang=zh` / `?lang=en`).
- **Vocal Synthesis & Audio Workflows**:
  - Zero-shot **SoulX-Singer** SVS and **SoulX-Singer-SVC** support for Mandarin (`zh`), Cantonese (`yue`), English (`en`), `mixed`, and `mixed-yue` with beat-anchored phoneme timing and continuous pitch/vibrato/dynamic expression lanes.
  - **ACE-Step 1.5** accompaniment (`vocal2bgm` / `complete`), instrument layers (`lego`), stem extraction (`extract`), cover/enhance (`cover`), `repaint`, and lyric-guided `text2music` (with T4 `fp32` / `bfloat16` safeguards eliminating DC collapse).
  - Local CPU authoring, Piper TTS speech synthesis, pYIN Audio-to-MIDI, `faster-whisper` ASR lyrics, `Demucs` stem separation, Rubber Band Audio Warp, EBU R128 `-14.0 LUFS` mastering, ASS `\kf` karaoke MP4 export, and cross-DAW interchange (`.ustx`, `.svp`, `.vpr`, `.ufdata`, `.mid`/`.lrc`, `.musicxml`).
- **Agent-Native Automation**: Atomic CLI (`openace-tool`), MCP server (`openace-mcp` over `stdio` and `streamable-http`), and FastAPI SSE browser live sync.
- **Full Windows 10/11 & Linux Real-GPU Support**:
  - Cross-platform file locking (`msvcrt` + Win32 `FILE_SHARE_DELETE` shared reads + rename-aside atomic saves), FFmpeg filter path escaping with CJK fonts (`Microsoft YaHei` on Windows), `taskkill /T /F` process-tree cancellation, CUDA DLL discovery, `start.bat` & `start.ps1` launchers, and prebuilt-UI Release bundles requiring no Node.js.
  - Verified on both Linux NVIDIA Tesla T4 ([docs/gpu_verification_t4/](docs/gpu_verification_t4/)) and Windows Server 2022 + NVIDIA Tesla T4 ([docs/windows_verification/REPORT.md](docs/windows_verification/REPORT.md)).
- **Cross-Platform CI & Release Packaging**: GitHub Actions `ubuntu-latest` + `windows-latest` CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) and automated prebuilt-UI release packaging ([.github/workflows/release.yml](.github/workflows/release.yml)).
