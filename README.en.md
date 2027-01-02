<div align="center">
  <img src="frontend/public/bdf-studio-icon-256.png" width="92" height="92" alt="BDF Studio Logo" />
  <h1>BDF Studio</h1>
  <p>Local-first open-source AI singing synthesis and multi-track music production workstation</p>
  <p>
    <a href="README.md">简体中文</a> | English
  </p>
  <p>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml"><img src="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-00C8FF.svg" alt="License Apache-2.0" /></a>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/releases"><img src="https://img.shields.io/github/v/release/LiJiaHua1024/BDF-Studio?include_prereleases&amp;color=268BFF" alt="GitHub Release" /></a>
  </p>
  <p>
    <a href="#features--interface">Features</a> |
    <a href="#why-bdf-studio">Comparison</a> |
    <a href="#verification">Verification</a> |
    <a href="#hardware--engine-support">Hardware</a> |
    <a href="#quick-start">Quick Start</a> |
    <a href="#open-source-engines--licenses">Licenses</a>
  </p>
</div>

<p align="center">
  <img src="docs/screenshots/en/01_workspace.png" alt="BDF Studio Multi-Track Arrangement Workspace" width="100%" />
</p>

**BDF Studio** is a local-first open-source music workstation built for individual creators and developers who want scriptable or agent-driven audio workflows. It brings AI singing synthesis, a multi-track Piano Roll, stereo Audio Warp, a vertical channel-strip mixer with isolated native VST3 hosting, local AI accompaniment and stem separation, and dynamic lyric-video export into one offline desktop application. Projects are stored locally as editable white-box `.bdfproj` files with no account or cloud subscription required.

---

## Features & Interface

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/en/02_piano_roll.png" alt="Vocal Piano Roll, Phoneme Strips, and Expression Curves" />
      <h4><strong>Dual-Core Local AI Singing</strong></h4>
      <p>Built-in <strong>DiffSinger ONNX</strong> engine directly compatible with open OpenUtau voicebanks across ZH, YUE, EN, and JA, with phoneme and neural expression editing; optional <strong>SoulX-Singer</strong> for zero-shot cloning and SVC.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/en/03_audio_warp.png" alt="Dual-Channel Stereo Waveform and Audio Warp Editor" />
      <h4><strong>Multi-Track Arrangement &amp; Audio Warp</strong></h4>
      <p>Variable tempo curves, Chord Track scale folding, hardware MIDI and calibrated audio recording, plus non-destructive Rubber Band Audio Warp and vocal-to-MIDI extraction.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/en/04_mixer_fx.png" alt="Vertical Channel-Strip Mixer and Studio FX Rack" />
      <h4><strong>Vertical Mixer &amp; VST3 FX Rack</strong></h4>
      <p>Vertical channel-strip console with a pop-out window, bus routing, LUFS metering, built-in vocal effects, and process-isolated native VST3 / AU / LV2 offline rendering.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/en/05_lyric_mv.png" alt="Lyric Video Styles and Export Panel" />
      <h4><strong>AI Accompaniment, Stems &amp; Lyric Video</strong></h4>
      <p>Integrates local <strong>ACE Music v1 Flash</strong>, <strong>ACE-Step 1.5</strong>, <strong>Demucs</strong>, and <strong>Piper</strong>, plus royalty-free dynamic lyric-video templates with 1080p H.264/AAC export.</p>
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="54%" valign="middle">
      <img src="docs/screenshots/en/06_setup_catalog.png" alt="Curated DiffSinger Voicebank Catalog and Engine Diagnostics" />
    </td>
    <td width="46%" valign="top">
      <h4><strong>Catalog, Interchange &amp; Automation</strong></h4>
      <ul>
        <li>One-click HTTPS + SHA-256 catalog inside Setup for open DiffSinger voicebanks, vocoders, and GM SoundFonts.</li>
        <li>Bi-directional <code>.ustx</code>, <code>.svp</code>, <code>.ufdata</code>, and <code>.mid</code> interchange, plus <code>.mxl</code> import and <code>.vpr</code> / LRC export.</li>
        <li>Native <code>bdf-tool</code> CLI and <code>bdf-mcp</code> server (<code>stdio</code> / <code>streamable-http</code>) for scriptable and agent workflows.</li>
      </ul>
    </td>
  </tr>
</table>

---

## Why BDF Studio

Existing music tools tend to split across three disconnected categories: open-source vocal editors focus on single-track tuning and require external software for arrangement, mixing, and video; commercial subscription vocal workstations bundle an integrated experience but lock creators into closed voicebanks and cloud accounts with no agent automation; prompt-based black-box AI generators output a single uneditable stereo mixdown.

BDF Studio combines editable local white-box projects, open community DiffSinger voicebanks, multi-track arrangement and mixing, local AI accompaniment/stems, and CLI/MCP automation in one offline workstation:

| Dimension | OpenUtau-style Vocal Editors | Commercial Subscription Workstations | Black-Box AI Generators | **BDF Studio** |
| --- | --- | --- | --- | --- |
| **Offline & open voicebanks** | Yes | No (proprietary voicebanks) | Mostly cloud black-box | **Yes** (built-in DiffSinger catalog & import) |
| **Note / phoneme / curve editing** | Yes | Yes | No | **Yes** |
| **Multi-track DAW, Audio Warp & mixer** | Minimal mixing | Integrated | None | **Yes** (with pop-out mixer & offline VST3) |
| **Local AI accompaniment & stems** | None | Limited or none | Core function | **Yes** (Flash / ACE-Step / Demucs) |
| **CLI & AI Agent control** | None | None | Web / API only | **Native `bdf-tool` CLI & `bdf-mcp`** |

---

## Verification

Unit-test counts executed under mocked fixtures do not prove that a desktop music application works end-to-end. BDF Studio maintains a four-layer verification process across functionality, audio invariants, desktop packaging, and visual polish (methodology and release test snapshots in [docs/VERIFICATION.md](docs/VERIFICATION.md); documented limits in [KNOWN_ISSUES.md](KNOWN_ISSUES.md)):

- **AST surface coverage checks**: automated scripts parse Python, Rust, and TypeScript/JSX to map routes, CLI/MCP commands, Tauri IPC handlers, settings, and UI controls into capability families and black-box contracts, verifying mapping and bilingual i18n completeness on every build.
- **Cross-platform CI**: GitHub Actions runs Linux and Windows unit suites, frontend build and dictionary checks, multi-shard real-browser E2E suites, non-fixture engine contract checks, and Windows Inno Setup installer builds with real WebView2 startup smoke, process-tree cleanup, and live overwrite-upgrade verification.
- **Non-fixture hardware and desktop runs**: tested on real Windows desktop and NVIDIA GPU hardware with simulation fixtures disabled across third-party project interchange (`.ustx`, `.svp`, `.ufdata`, `.mid`, `.mxl`) import + re-save, local multi-engine rendering with `<= -1.0 dBTP` master true-peak checks, live audio loopback and hardware MIDI, extended uncached stability runs, and full end-to-end checks on the packaged Windows installer (install, render, export, hot overwrite-upgrade, and clean uninstall).
- **Manual screen-by-screen UI review**: workspace, mixer, FX rack, pop-out subwindows, multi-scale DPI views, and lyric-video templates are manually audited to eliminate unstyled native browser controls and layout clipping.

---

## Hardware & Engine Support

| Engine / Feature | CPU Only (Out of the Box) | GPU Accelerated | Notes |
| --- | --- | --- | --- |
| **DiffSinger ONNX** (default vocals) | Supported (ONNX Runtime CPU) | NVIDIA CUDA / Windows DirectML (bundled) | Install open voicebanks (such as Qixuan or CHiAKi) via Setup or import local `.ouvb` / `.zip`; Windows installer ships DirectML acceleration out of the box |
| **FluidSynth** (General MIDI) | Supported | — | Install `GeneralUser GS` / `FluidR3 GM` via Setup; falls back to modeled preview if absent |
| **DSP / Audio Warp / Master Export** | Supported (48 kHz pipeline) | — | Requires FFmpeg with `librubberband` (bundled in the Windows installer) |
| **Piper Local Speech** | Supported | — | English works out of the box; Chinese voices require optional `[speech-zh]` extra |
| **SoulX-Singer** (Zero-shot / SVC) | Not recommended | NVIDIA CUDA (8–12 GB VRAM); Windows AMD ROCm 7.2.1 (RX 9000 / select RX 7000 / Ryzen AI Max, experimental) | Persistent warm worker with automatic idle VRAM unload; AMD requires Adrenalin 26.2.2+ |
| **ACE-Step 1.5 & Demucs** | Not recommended | NVIDIA CUDA (10–12 GB VRAM); Windows AMD ROCm 7.2.1 (experimental) | Isolated subprocess scheduling with adaptive offload on 12 GB GPUs |
| **ACE Music v1 Flash** | — | Local `acemusic` HTTP daemon (8–16 GB VRAM) | Loopback client by default; `acemusic service start --staged` recommended on 12–16 GB GPUs |

---

## Quick Start

### Windows Desktop Installer (Recommended)

1. Download **`BDFStudio-Setup-x64.exe`** from [GitHub Releases](https://github.com/LiJiaHua1024/BDF-Studio/releases). The installer packages Tauri v2 + WebView2 with an embedded Python 3.12 runtime (including Windows DirectML acceleration) and portable FFmpeg with zero console windows (the installer is currently unsigned, so Windows SmartScreen prompts are expected on first run).
2. Install and launch from the Start Menu. Open the built-in demo project or open **Studio → Setup** to install open DiffSinger voicebanks, GM SoundFonts, or optional GPU engine components (auto-detects NVIDIA CUDA and supported Windows AMD ROCm GPUs).

### From Source (Linux / macOS / Remote GPU)

Python dependencies are managed with [uv](https://docs.astral.sh/uv/) (requires Python 3.12, Node.js 20+, and `ffmpeg` on `PATH`):

```bash
git clone https://github.com/LiJiaHua1024/BDF-Studio.git
cd BDF-Studio

uv sync --extra dev
npm --prefix frontend ci
npm --prefix frontend run build

# Launch local browser mode
uv run bdf-server --open-browser
```

<details>
<summary>Expand: NVIDIA CUDA / VST3 / Chinese Piper setup, remote GPU server, environment variables, and CLI / MCP</summary>

#### 1. Enable NVIDIA CUDA GPU engines (with optional native plug-ins & Chinese Piper)

```bash
uv sync --extra dev --extra gpu --extra plugins --extra speech-zh
# Upstream piper-tts and g2pW declare CPU onnxruntime; restore CUDA onnxruntime-gpu after sync
uv run --no-sync python scripts/bootstrap_models.py --ensure-ort-gpu
uv run --no-sync bdf-server --open-browser
```

#### 2. Remote GPU server mode (auto-generates API token)

```bash
uv run --no-sync bdf-server --host 0.0.0.0 --port 8787
```

#### 3. CLI & MCP server

`bdf-mcp` uses a progressive-disclosure gateway by default, exposing 3 fixed meta-tools (`bdf_help`, `bdf_call`, `musical_convert`) instead of registering every flat schema upfront. Both `bdf-mcp` and hierarchical `bdf-tool` share the same 12-domain catalog and unified musical unit parser (`1:1` bar:beat, `1/4` note values, `C4` / `F#4` pitch names, `Am7` chord symbols), plus declarative `steps` batching and `select` field projection.

```bash
# Hierarchical progressive-disclosure CLI (legacy flat subcommands remain supported)
uv run --no-sync bdf-tool --help
uv run --no-sync bdf-tool vocal_notes --help
uv run --no-sync bdf-tool convert --bpm 120 --time-signature 3/4 --positions 1:1,3:2.5 --pitches C4,F#4

# Default 3-tool MCP gateway (stdio)
uv run --no-sync bdf-mcp
# Streamable HTTP transport:
# uv run --no-sync bdf-mcp --transport streamable-http
# Legacy full flat-tool registration for older scripts:
# uv run --no-sync bdf-mcp --legacy-tools
```

#### 4. Common environment variables

- `BDF_STUDIO_DATA_DIR`: override project, voicebank, render cache, and log directory.
- `HF_ENDPOINT=https://hf-mirror.com`: custom Hugging Face mirror for model downloads.
- `BDF_STUDIO_BROWSER`: explicit path to Chrome / Edge / Chromium for lyric-video export.
- `BDF_STUDIO_ALLOW_REMOTE_FLASH=1`: opt in to non-loopback `acemusic` HTTP endpoints.

</details>

---

## Open-Source Engines & Licenses

BDF Studio application code is licensed under Apache License 2.0 ([LICENSE](LICENSE)). The two bundled dry vocal demo prompts are derived from VocalSet under CC BY 4.0 ([NOTICE.md](bdf_studio/resources/premade_voices/NOTICE.md)). Neither the repository nor the desktop installer bundles proprietary voicebanks or model weights.

| Project / Library | Role in BDF Studio | Upstream License |
| --- | --- | --- |
| [OpenUtau](https://github.com/stakira/OpenUtau) / [DiffSinger](https://github.com/openvpi/DiffSinger) | ONNX singing synthesis architecture and `.ustx` / voicebank interchange format | MIT / Apache-2.0 / GPL-3.0 |
| [SoulX-Singer](https://github.com/Soul-AILab/SoulX-Singer) | Optional zero-shot SVS / SVC synthesis engine | Apache-2.0 |
| [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5) | Local accompaniment, layer addition, repaint, and sound generation | MIT |
| [ACE Music V1 Flash](https://github.com/ACE-Music/ACE-Music-V1-Flash) | Optional local HTTP ABC score-to-song and video scoring backend | Code Apache-2.0 / Weights Community License |
| [Demucs](https://github.com/facebookresearch/demucs) | Local vocal and instrumental stem separation (`htdemucs`) | MIT |
| [FluidSynth](https://github.com/FluidSynth/fluidsynth) & [Piper TTS](https://github.com/rhasspy/piper) | SoundFont GM synthesis and offline neural speech generation | LGPL-2.1 / MIT |
| [FFmpeg](https://ffmpeg.org/) & [Rubber Band](https://breakfastquay.com/rubberband/) | Time-stretching, pitch/formant DSP, decoding, and lyric-video muxing | LGPL / GPL |
| [Tauri v2](https://v2.tauri.app/), [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/), [Vite](https://vite.dev/) | Desktop shell, local backend service, and DAW UI | Apache-2.0 / MIT |

---

<div align="center">
  <a href="docs/VERIFICATION.md">Verification</a> |
  <a href="docs/ARCHITECTURE.md">Architecture</a> |
  <a href="KNOWN_ISSUES.md">Known Issues</a> |
  <a href="CHANGELOG.md">Changelog</a> |
  <a href="CONTRIBUTING.md">Contributing</a> |
  <a href="LICENSE">Apache-2.0</a>
</div>
