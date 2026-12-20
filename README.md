<div align="center">
  <img src="frontend/public/bdf-studio-icon-256.png" width="96" height="96" alt="BDF Studio Logo" />
  <h1>BDF Studio</h1>
  <p><strong>Local-first open AI singing &amp; multi-track music production DAW workstation.</strong></p>
  <p>
    Compose expressive vocals, instrumental stems, and mastered mixes locally—zero proprietary voice locks, zero mandatory cloud accounts.
  </p>
  <p>
    English | <a href="README.zh-CN.md">简体中文</a>
  </p>
  <p>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml"><img src="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-00C8FF.svg" alt="License Apache-2.0" /></a>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/releases"><img src="https://img.shields.io/github/v/release/LiJiaHua1024/BDF-Studio?include_prereleases&amp;color=268BFF" alt="GitHub Release" /></a>
  </p>
</div>

<p align="center">
  <img src="docs/screenshots/01_canvas.png" alt="BDF Studio Multi-Track Arrangement Canvas" width="100%" />
</p>

---

## Key Capabilities

- **Dual-Core Local AI Singing**
  - **OpenUtau DiffSinger ONNX** (`CPU`, NVIDIA `CUDA`, Windows `DirectML`): fast local voicebank rendering across Mandarin, Cantonese, English, and Japanese (`ja`) with `pitch.onnx` AI Pitch overlay & one-click bake, `Modulation (5)` scaling, neural `Air`/`Tension`/`Energy`/`Falsetto`/`Gender` control channels, inline phoneme-boundary drag, and multi-speaker `spk_embed` VoiceMix.
  - **SoulX-Singer SVS / SVC** (persistent warm CUDA worker): 10-second zero-shot vocal cloning and singing voice conversion with beat-anchored onset precision and comfort-range transposition guidance.
- **AI Accompaniment & Stem Workflows**
  - **ACE Music v1 Flash** local HTTP client for lossless ABC score-to-song generation, section cover/retake (`abc_prefix`), video scoring, and one-click `Flash → Demucs → Vocal-to-MIDI` loops.
  - **ACE-Step 1.5** (`Vocal2BGM`, `Lego` layer addition, interval `Repaint`, `Sound Generator`), **Demucs** (`htdemucs`) stem separation, and **Piper TTS** speech storyboards.
- **Complete Multi-Track DAW Workspace**
  - Variable tempo curves, sectioned time signatures, interactive Chord Track with automatic Piano Roll `Scale`/`Chord` folding, dual-channel Rubber Band Audio Warp markers, equal-power crossfades, track inserts (`EQ 3`, `Vocal EQ`, `Vocal Comp`, `De-Esser`, `Studio Reverb`, `Master Limiter`) + spatial `Room Effect`, isolated native `VST3`/`AU`/`LV2` hosting, and synchronized karaoke `.mp4` MV export.
- **Open Project Interchange & Agent Automation**
  - Bi-directional `.ustx` (OpenUtau), `.svp` (Synthesizer V JSON), `.ufdata` (UtaFormatix), `.vpr`, Standard MIDI+LRC, and MusicXML import/export, alongside full backward read compatibility for legacy `.openace.json` projects and `.openace-template.zip` template bundles.
  - Headless scriptability via `bdf-tool` CLI and `bdf-mcp` Model Context Protocol server (`stdio` / `streamable-http`).

---

## Workstation Tour

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/02_clip_editor.png" alt="Vocal Piano Roll & Expression Automation" />
      <p align="center"><strong>Vocal Piano Roll &amp; Expressive Lanes</strong><br />Lyrics, vibrato waves, per-phoneme timing strips, AI Pitch bake, and smooth neural expression curves.</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/03_audio_warp.png" alt="Dual-Channel Stereo Audio Warp Editor" />
      <p align="center"><strong>Stereo Waveform &amp; Audio Warp</strong><br />Non-destructive Rubber Band warp markers, pitch/formant shifting, tempo beat sync, and Vocal-to-MIDI extraction.</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/04_fx_room.png" alt="Mixer Channel Strips and FX Rack" />
      <p align="center"><strong>Mixer &amp; Studio FX Rack</strong><br />1:1 track-aligned horizontal strips, bus routing, stereo LUFS/TP metering, `EQ 3`, `De-Esser`, `Vocal Comp`, and spatial Room acoustics.</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/05_studio_drawer.png" alt="Studio Inspector & Engine Controls" />
      <p align="center"><strong>Studio Inspector &amp; Voice Catalog</strong><br />Curated HTTPS/SHA-256 DiffSinger voicebank &amp; GM SoundFont setup, comfort pitch analysis, and engine diagnostics.</p>
    </td>
  </tr>
</table>

---

## Compute & Engine Matrix

| Engine / Feature | CPU Only (Out of the Box) | GPU Accelerated | Notes |
|---|---|---|---|
| **DiffSinger ONNX** (Vocal SVS) | `ONNX Runtime` CPU (`~1.3× RTF`) | NVIDIA `CUDA` / Windows `DirectML` | Zero git-bundled weights; curated catalog (`CHiAKi`, `nsf_hifigan`) or `.ustx`/`.ouvb` import |
| **FluidSynth** (General MIDI) | Native CPU SF2 synth | — | Curated `GeneralUser GS` / `FluidR3 GM` installer; modeled preview fallback |
| **DSP / Warp / Mastering** | 48 kHz internal engine | — | Requires `ffmpeg` with `librubberband` & `libass` (bundled in Windows installer) |
| **SoulX-Singer** (SVS / SVC) | — | NVIDIA `CUDA` (~8–12 GB VRAM) | Persistent warm worker managed with `VRAMManager` mutual exclusion |
| **ACE-Step 1.5 & Demucs** | — | NVIDIA `CUDA` (~10–12 GB VRAM) | Isolated subprocess scheduling (`Vocal2BGM`, `Lego`, `Repaint`, `htdemucs`) |
| **ACE Music v1 Flash** | — | Local `acemusic` HTTP daemon | Loopback client (`127.0.0.1:23765..23784`); recommend `--staged` on 16 GB VRAM cards |

---

## Quick Start

### Path A: Windows Desktop Installer (Recommended · Zero Console)

1. Download **`BDFStudio-Setup-x64.exe`** from [GitHub Releases](https://github.com/LiJiaHua1024/BDF-Studio/releases) (or the latest green workflow artifact `BDFStudio-Setup-x64-windows`).
2. Run the installer and launch **BDF Studio** from your Desktop or Start Menu — built on **Tauri v2 + WebView2** with an embedded Python 3.12 CPU runtime, pre-installed core packages, portable FFmpeg, and zero terminal windows.
3. Open **Studio Inspector → Setup** inside the app to install open DiffSinger voicebanks (`CHiAKi v1.8.1`), GM SoundFonts, or optional CUDA GPU engines cleanly into your user data folder.

### Path B: From Source (Linux / macOS / Remote GPU `--web`)

```bash
git clone https://github.com/LiJiaHua1024/BDF-Studio.git
cd BDF-Studio

# 1. Install Python workstation + frontend bundle
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cd frontend && npm ci && npm run build && cd ..

# 2. Launch local server in browser mode (or headless web server for remote GPUs)
.venv/bin/bdf-server --open-browser              # Local browser mode
.venv/bin/bdf-server --host 0.0.0.0 --port 8787  # Remote GPU --web mode (auto-generates API token)
```

**Optional GPU / Audio stack & automation CLIs:**

```bash
.venv/bin/pip install -e ".[gpu]"
.venv/bin/python scripts/bootstrap_models.py   # Pull external SoulX / ACE-Step models if desired

.venv/bin/bdf-tool --help                      # Atomic CLI project & render control
.venv/bin/bdf-mcp                              # MCP server (stdio / streamable-http)
```

---

## Third-Party Open-Source Engines & Attributions

BDF Studio distributes application code under the **Apache License 2.0** (`LICENSE`), does **not** bundle proprietary voicebanks or model checkpoints in git, and gratefully builds upon the open-source ecosystem:

| Project / Library | Role in BDF Studio | License |
|---|---|---|
| [OpenUtau](https://github.com/stakira/OpenUtau) / [DiffSinger](https://github.com/openvpi/DiffSinger) & `nsf_hifigan` | Precision ONNX singing voice synthesis & `.ustx` interchange schema | MIT / Apache-2.0 / GPL-3.0 upstream schemas |
| [SoulX-Singer](https://github.com/Soul-AILab/SoulX-Singer) | Zero-shot SVS/SVC synthesis & Apache-2.0 bundled prompt references | Apache-2.0 |
| [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5) | Accompaniment generation (`Vocal2BGM`, `Lego`, `Repaint`, `text2music`) | MIT |
| [ACE Music V1 Flash](https://github.com/ACE-Music/ACE-Music-V1-Flash) | Optional local `acemusic` HTTP full-song & ABC score backend | Code Apache-2.0 / Weights Community License |
| [Demucs](https://github.com/facebookresearch/demucs) | Local vocal / instrumental stem separation (`htdemucs`) | MIT |
| [FluidSynth](https://github.com/FluidSynth/fluidsynth) & [Piper TTS](https://github.com/rhasspy/piper) | SoundFont GM synthesis and offline neural speech generation | LGPL-2.1 / MIT |
| [FFmpeg](https://ffmpeg.org/) & [Rubber Band](https://breakfastquay.com/rubberband/) | Time-stretching, pitch/formant DSP, media decoding, and karaoke `.mp4` muxing | LGPL/GPL (binary distribution per component build) |
| [Tauri v2](https://v2.tauri.app/), [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/) & [Vite](https://vite.dev/) | Cross-platform desktop shell, local API backend, and DAW UI | Apache-2.0 / MIT |

---

## Documentation

- [System Architecture & Developer Guide](docs/ARCHITECTURE.md)
- [Known Issues & Technical Boundaries](KNOWN_ISSUES.md)
- [Roadmap & Validation Reports](docs/ROADMAP.md)
- [Changelog](CHANGELOG.md)
- [Contributing Guidelines](CONTRIBUTING.md)
- [License (Apache-2.0)](LICENSE)
