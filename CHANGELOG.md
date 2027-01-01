# 更新日志

本文件记录 **BDF Studio** 的主要版本变更。

## [0.1.0] - 2027-01-01

**BDF Studio** 首个正式公开发布版本——面向创作者的本地优先开源 AI 歌声合成与多轨音频工作站。

### 核心特性

- **本地双核歌声合成**
  - **DiffSinger ONNX**：内置推理管线（支持 CPU / NVIDIA CUDA / Windows DirectML），直接兼容开源 OpenUtau 声库与声码器（`.zip` / `.ouvb` / `.oudep`），支持中、粤、英、日四语演唱、AI 音高预测与烘焙、神经表现力曲线（气声 / 张力 / 能量 / 假声 / 性别）、多说话人 `VoiceMix` 及钢琴卷帘内联音素边界拖拽；软件内「工作室 → 设置」提供经 HTTPS 与 SHA-256 校验的一键声库与 GM 音色库目录。
  - **SoulX-Singer（可选 GPU 引擎）**：常驻热进程支持零样本歌声合成（SVS）与歌声转换（SVC），空闲自动卸载显存，并与其余重型模型通过 `VRAMManager` 互斥调度。
- **多轨 DAW 编辑与混音**
  - 编排区支持变速曲线、变拍号、和弦轨与跨轨吸附；钢琴卷帘支持中/日文输入法安全隔离、批量填词与多音字选音；内置双声道 Rubber Band 非破坏式 Audio Warp、pYIN 人声转 MIDI、硬件 MIDI 与延迟校准录音、MIDI Clock 同步及外部 DAW 交接。
  - 纵向通道条混音台支持独立同步子窗、编组总线、冻结/原位并轨、实时 EBU R128 LUFS 与 `-1.0 dBTP` 真峰值母带限制、内置人声效果链（EQ / 压缩 / 混响 / 齿音消除 / 母带限制器），以及进程隔离的原生 VST3 / AU / LV2 插件托管。
- **AI 伴奏、分轨、语音与歌词 MV**
  - 集成 **ACE Music v1 Flash** 本地乐谱成曲、**ACE-Step 1.5**（人声配伴奏 / 补轨 / 重绘 / 翻唱 / 文生音乐）、**Demucs** 分轨、**Piper** 离线配音分镜与 **FluidSynth** GM 演奏；内置多套无版权动态歌词 MV 模板，支持 1080p H.264/AAC MP4 导出（无硬件 WebGL2 / 编码器时自动软件回退）。
- **原生桌面端与开放互通**
  - 基于 **Tauri v2** 的无黑框 Windows 桌面壳，支持中英双语切换、窗口几何与缩放比例记忆、未保存关窗保护及 `.bdfproj` / `.ustx` / `.svp` 文件关联；同时提供 `--web` 浏览器远程模式、`bdf-tool` CLI 与 `bdf-mcp` MCP 服务端。
  - 支持 `.ustx`、`.svp`、`.ufdata`、`.mid`、`.musicxml` / `.mxl` 导入与 `.vpr` / `.lrc` 导出。

### 首次使用提示

- Windows 桌面安装版已内置独立 Python 运行时与便携版 FFmpeg，**不含大模型权重**；安装后在「工作室 → 设置」按需一键下载开源 DiffSinger 声库与 GM 音色库，或配置本机 GPU 引擎。
- 已知兼容边界与硬件依赖见 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)，完整使用说明见 [README.md](README.md) / [README.en.md](README.en.md)。

<details>
<summary>English Summary</summary>

**BDF Studio v0.1.0** is the first formal public release of the local-first, open-source AI singing synthesis and multi-track music production workstation:

- **Dual Local Singing Engines**: Built-in DiffSinger ONNX (CPU / CUDA / DirectML, OpenUtau `.zip`/`.ouvb`/`.oudep` voicebanks, ZH/YUE/EN/JA, AI Pitch, neural variance curves, VoiceMix, in-app SHA-256 catalog) and optional persistent warm SoulX-Singer GPU worker (SVS / SVC).
- **Multi-Track DAW & Mixing**: Variable tempo/meter/chord tracks, IME-safe Piano Roll, dual-channel Rubber Band Audio Warp, hardware MIDI & latency-calibrated recording, vertical channel-strip Mixer with Aux/Bus, EBU R128 LUFS / `-1.0 dBTP` mastering, built-in vocal FX, and isolated VST3/AU/LV2 hosting.
- **AI Music, Speech & Lyric MV**: ACE Music v1 Flash, ACE-Step 1.5, Demucs, Piper, FluidSynth, and 1080p H.264/AAC dynamic lyric MV export with software fallback.
- **Desktop & Interop**: Zero-console Tauri v2 Windows installer (`BDFStudio-Setup-x64.exe`), `--web` server mode, `.ustx`/`.svp`/`.ufdata`/`.mid`/`.musicxml`/`.vpr`/`.lrc` interchange, `bdf-tool` CLI, and `bdf-mcp` MCP server.

</details>

## [早期开发记录]

`v0.1.0` 正式发布前的内部原型迭代与阶段性验证记录完整保留在 Git 提交历史及 `docs/` 验证报告中。
