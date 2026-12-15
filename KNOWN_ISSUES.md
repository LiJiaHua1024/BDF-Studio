# Known Issues & Technical Boundaries

This register documents factual capability limits, external runtime dependencies, and intentional design boundaries in **BDF Studio (`v0.5.0`)**. Issues verified during GPU and DiffSinger validation runs are archived in [`docs/gpu_v04_validation/`](docs/gpu_v04_validation/REPORT.md), [`docs/diffsinger_v05_validation/`](docs/diffsinger_v05_validation/REPORT.md), [`docs/bdf_studio_phase3_phase4_validation/`](docs/bdf_studio_phase3_phase4_validation/REPORT.md), and [`docs/bdf_studio_ux_catalog_validation/`](docs/bdf_studio_ux_catalog_validation/REPORT.md).

---

## 1. Vocal Synthesis & Expressive Controls

- **Engine Capability Split**:
  - **DiffSinger ONNX (`bdf_studio/engines/diffsinger.py`)**: Supports CPU (`CPUExecutionProvider`), NVIDIA (`CUDAExecutionProvider`), and Windows DirectML (`DmlExecutionProvider`); supports Mandarin (`zh`), Cantonese (`yue`), English (`en`), and Japanese (`ja`); provides real neural `pitch.onnx` AI Pitch overlay/bake + `Modulation (5)` scaling, per-phoneme timing drag, neural expression (`breathiness`/`Air`, `tension`/`Tension`, `energy`/`Energy`, `voicing`/`Falsetto`, `gender`/`Gender`) when declared in `dsconfig.yaml`, and convex `spk_embed` VoiceMix on multi-speaker (`>= 2`) voicebanks. In non-fixture `auto` mode, tracks route automatically to installed DiffSinger engines when SoulX-Singer is absent. In-app catalog vocoders retain upstream licensing (`CHiAKi NSF-HiFiGAN Vocoder`: `Apache-2.0`; `OpenVPI PC-NSF-HiFiGAN` / `NSF-HiFiGAN`: `CC BY-NC-SA 4.0`).
  - **SoulX-Singer (`bdf_studio/engines/soulx.py`, `soulx_worker.py`)**: Requires PyTorch CUDA for practical generation latency and focuses on 10-second zero-shot cloning and SVC. SoulX does not provide a Japanese phone set (requests forced to `soulx` reject `ja` cleanly), exposes no pre-render neural AI Pitch curve, and treats `Dynamic`/`Air`/`Energy`/`Tension`/`Falsetto`/`Breath` as explicitly labeled post-render DSP adjustments rather than neural vocal-tract conditioning.
- **VoiceMix Scope**: Real speaker-embedding interpolation is available only on multi-speaker DiffSinger ONNX voicebanks. Single-speaker DiffSinger banks and SoulX-Singer tracks reject VoiceMix rather than faking it via waveform crossfading.
- **Bundled Voice Prompts**: `bdf_studio/resources/premade_voices/` includes two unmodified Apache-2.0 SoulX demo clips normalized dynamically to `-18 dB` RMS at synthesis time (`prepare_normalized_reference`). Production singers and DiffSinger voicebanks/vocoders are installed by users into `BDF_STUDIO_DATA_DIR` via the in-app catalog or local OpenUtau package import.
- **SoulX English ASR Fallback**: If a full NVIDIA NeMo Parakeet ASR stack is not present in the GPU environment, SoulX English reference preprocessing falls back automatically to local `faster-whisper` word timestamps (`scripts/patches/soulx_english_asr_fallback.patch`).

## 2. Accompaniment, Audio & External Runtimes

- **ACE Music v1 Flash (`acemusic`) Integration**: BDF Studio connects only as a loopback HTTP client (`127.0.0.1:23765..23784` or `BDF_STUDIO_ACEMUSIC_URL`) to a user-installed `acemusic` daemon. On **16 GB VRAM GPUs**, running `acemusic` without `--staged` idles near `~13.6 GiB` VRAM and can starve subsequent Demucs stem separation; start the daemon with `acemusic service start --staged` (`~5.96 GiB` idle / `~12.68 GiB` peak).
- **Audio Tools & FFmpeg Dependencies**: Piecewise Audio Warp, Rubber Band pitch/speed transforms, `.ape` decode, and `.mp4` MV export require FFmpeg compiled with `librubberband` and `libass` (bundled inside the Windows NSIS installer; must be present on `PATH` for source/Linux installs).
- **General MIDI SoundFont Fallback**: Offline master/stem export renders GM MIDI tracks through `FluidSynth` + a catalog-installed or local `.sf2` (`GeneralUser GS`, `FluidR3 GM`) whenever available; hosts without a system FluidSynth library or `.sf2` fall back transparently to a modeled triangle-plus-octave preview.
- **Optional Legacy MIDI-DDSP Engine**: Because upstream `midi-ddsp`/`crepe` requires deprecated `pkg_resources` and `packaging==20.9` constraints incompatible with modern Python packaging tooling, legacy TensorFlow MIDI-DDSP installation may fail on clean environments unless installed into a dedicated legacy isolated environment. SVS, SoulX, DiffSinger, ACE-Step, Flash, Demucs, and FluidSynth operate independently of MIDI-DDSP.
- **Third-Party Native Plug-ins (`VST3`/`AU`/`LV2`)**: Native plug-in scanning and offline rendering run in isolated `pedalboard` subprocesses (`bdf_studio/engines/plugins.py`). Real-time browser WebAudio audition intentionally bypasses native plug-ins rather than simulating them.

## 3. Interchange Format Boundaries

- **UtaFormatix `.ufdata`**: Represents vocal scores (notes, lyrics, stepped pitch automation, piecewise tempo labels). Continuous linear pitch curves, explicit voiceless flags, audio/GM clips, and curved tempo ramps are omitted or densified to stepped events rather than misrepresented.
- **OpenUtau `.ustx`**: Preserves notes, lyrics, multi-voice/pitch curves, `genc`/expression lanes, and tempo/meter maps; per-clip gain has no standard `UWavePart` representation, and uploaded standalone `.ustx` files cannot resolve unbundled relative WAV paths outside `.zip` packages.
- **Synthesizer V `.svp`**: Supports documented open JSON fields (`tempo`, `meter`, `blick` note timing, `vibrato`, `attributes.dur`, pitch/loudness/tension/breathiness/voicing anchors, Japanese kana detection). Binary/encrypted commercial extensions and proprietary vocal modes are rejected/omitted.
- **MusicXML & Karaoke Video**: Compressed `.mxl` and `partwise`/`timewise` XML preserve lyrics verses and bounded `<grace/>` onsets; Linux hosts missing CJK system fonts (`fonts-noto-cjk`) may show tofu glyphs when burning Chinese/Japanese `.mp4` karaoke subtitles.

## 4. Desktop Shell & Browser Playback

- **Tauri v2 vs Legacy / Web Shells**: Standard Windows end-user distribution uses `BDFStudio-Setup-x64.exe` (Tauri v2 + WebView2 + embedded Python 3.12 CPU runtime + portable FFmpeg). Linux/macOS and remote GPU workflows use `bdf-server --web` or `bdf-desktop` (`pywebview`). Installing GPU engines (`torch` + CUDA, SoulX, ACE-Step) inside Tauri installs remains a separate optional GPU step via the Studio Setup wizard or `scripts/bootstrap_models.py`.
- **Browser WebAudio Cold Start & Latency Estimation**: First transport playback after page load may incur ~1–2 s browser audio-device startup delay; a built-in clock watchdog recovers once from host audio stalls and surfaces explicit errors if hardware output remains unavailable. Microphone latency auto-estimation relies on browser-reported device metrics plus an optional local acoustic chirp loopback wizard, not kernel/ASIO driver telemetry.

## 5. Legacy Namespace Compatibility

To avoid breaking existing user projects saved before the `OpenACE -> BDF Studio` package rename, BDF Studio retains backward-compatible read support for:
- Project files named `*.openace.json`, `"Untitled OpenACE Project"` titles, and `little_*` built-in FX `type` identifiers.
- Portable template archives named `*.openace-template.zip` and `application: "openace"` clipboard envelopes.
- Browser `localStorage` keys (`openace_*`), legacy `x-openace-desktop-token` desktop file headers, `%LOCALAPPDATA%/OpenACE/soundfonts`, and `OPENACE_*` environment variable fallbacks when the corresponding `BDF_STUDIO_*` variable is unset.
