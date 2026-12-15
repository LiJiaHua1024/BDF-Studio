[English](README.md) | **简体中文**

# BDF Studio *（原 OpenACE）*

[![CI](https://github.com/LiJiaHua1024/OpenACE/actions/workflows/ci.yml/badge.svg)](https://github.com/LiJiaHua1024/OpenACE/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/LiJiaHua1024/OpenACE)](https://github.com/LiJiaHua1024/OpenACE/releases)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**BDF Studio**（由 **OpenACE** 品牌演进而来，完全向后兼容历史 OpenACE 工程 JSON、CLI 命令与本地浏览器配置）是一个本地优先、开源的虚拟歌手与 AI 音乐制作 DAW 工作站——坚持完全洁净室设计，仓库内不打包任何商业闭源歌手声库、不夹带商业图标/字体资产、也不绑定任何云端 API Key。

- **Tauri v2 零黑框原生桌面端 + 深海午夜蓝界面**：Windows 端由 CI 自动打包 `BDFStudio-Setup-x64.exe`（NSIS 安装包内嵌独立 Python 3.12、纯 CPU 核心依赖、便携完整版 FFmpeg 与深色渐进启动页，双击零黑框运行），同时完整保留 `--web` / `openace-server` 浏览器与远程 Linux GPU 模式；支持顶部 **EN / 中文** 一键切换，`1400×900@2x` 实测 3,000 音符 `59.26 FPS` 播放 / `59.50 FPS` 流畅滚动
- **OpenUtau DiffSinger + 零样本 SoulX-Singer 双内核与开箱目录**：支持软件内 HTTPS/SHA-256 安全一键安装合规开源 DiffSinger 声库、声码器与轻量 GM SoundFont 音色库，适配 ONNX Runtime GPU（NVIDIA `CUDA` 与 Windows `DirectML`，自动回退 CPU），接通神经 `Gender`（`GENC`）、一键 **Bake AI Pitch** 落盘微调与 `Modulation (5)` 曲线缩放
- **无显卡也可完整编曲调音**：全套钢琴卷帘、普通话/粤语/日语/英语歌词音素、和弦轨、Audio Warp、混音效果链与 `.ustx`/`.svp`/`.vpr`/`.ufdata`/`.mid`/MP4 导出均支持纯 CPU 运行
- **Agent 原生自动化**：内置原子 CLI（`openace-tool`）、MCP 服务（`openace-mcp`）以及实时 FastAPI SSE 浏览器无刷新同步

![OpenACE V2.5 全屏编排画布](docs/screenshots/01_canvas.png)

---

## 工作站界面概览

| 单行极简 Clip Editor 钢琴卷帘 | 立体声 Audio Warp 音频编辑器 |
|---|---|
| ![Clip Editor](docs/screenshots/02_clip_editor.png) | ![Audio Warp Editor](docs/screenshots/03_audio_warp.png) |
| 悬浮圆角编辑器集成 `38px` 单行工具栏、支持中文/英文/粤语 `[音素]` 标签、轨道色梯度面积填充表情包络、`Global` 旋钮与底部胶囊参数切换器。 | 连续实心填充 `L/R` 双声道包络波形、音乐小节拍号刻度尺、盾牌形白色 Warp 标记、`Gain`/`Pitch`/`Formant` 横向旋钮与音频 AI 工具。 |

| 推开式 FX / Room 面板与横向混音台 | 可收回分标签 Studio Inspector 抽屉 |
|---|---|
| ![FX Panel and Mixer](docs/screenshots/04_fx_room.png) | ![Studio Inspector Drawer](docs/screenshots/05_studio_drawer.png) |
| 左侧 `296px` 推开式 `FX Panel`（`EQ3`、`VERB`、`EQV`、`COMP`、`DES`、`LIM` + 透视梯形 `Room Effect` 声场舞台）配合 `1:1` 行高同步混音条。 | 按需展开右侧抽屉（`Voice`、`Lyrics`、`AI`、`Library`、`Jobs`、`Export`），日常编曲让主画布保持全屏呼吸感。 |

### Phase 3 & Phase 4：BDF Studio 品牌升级、Tauri v2 零黑框桌面版与 DiffSinger 开箱闭环（[docs/bdf_studio_phase3_phase4_validation/REPORT.md](docs/bdf_studio_phase3_phase4_validation/REPORT.md)）

- **合规 DiffSinger 与 GM 音色库一键安装目录（`openace/core/open_catalog.py`）：** 在 Studio Setup、CLI 与 MCP 内置 HTTPS + SHA-256/`RIFF`/`sfbk` 安全校验流式安装器，一键拉取社区开源 DiffSinger 声库（`chiaki_v181`）、`nsf_hifigan` 声码器及 GM 音色库（`GeneralUser_GS.sf2` / `FluidR3_GM.sf2`），仓库零权重残留，并优先加载用户安装的 SoundFont。
- **GPU 加速（`CUDA` / Windows `DirectML`）、神经 `Gender`、`Modulation (5)` 与 `AI Pitch` 落盘编辑：** `DiffSingerEngine` 通过 `VRAMManager` 互斥调度 `CUDAExecutionProvider` 与 Windows `DmlExecutionProvider` 并自动回退 CPU；打通神经 `Gender`（`GENC`）通道至表现力曲线、`.ustx`、`renderFingerprint` 与 REST/CLI/MCP；支持一键将 AI Pitch **Bake 落盘** 为可编辑曲线、选区重算及按 `Modulation (5)` 缩放起伏幅度。
- **Tauri v2 零黑框原生壳与开源许可署名：** `src-tauri/` 以 WebView2 静默拉起本地 FastAPI Sidecar（`CREATE_NO_WINDOW`），配合深海午夜蓝 `#070B12`–`#1E2D44` / 冰白 `#E8F3FF` / 青蓝渐变 `#00F5FF`–`#268BFF` 启动页与工作站主题；效果器显示名独立重命名为 `Vocal Comp`、`Studio Reverb`、`De-Esser`、`Master Limiter`（兼容旧工程 `little_*` 键名），并保留 `--web` 模式与系统诊断抽屉内的 **Open-Source Engines & Licenses（开源引擎与许可致谢）** 面板。

### v0.5.0 DiffSinger ONNX 精准合成、日语解锁、VoiceMix 与音素边界拖拽

- **OpenUtau DiffSinger ONNX 引擎与按轨路由（`auto` / `diffsinger` / `soulx`）：** 支持目录与 `.zip`/`.ouvb`/`.oudep` 声库/声码器安全导入，动态适配 `linguistic`/`dur`/`pitch`/`variance`/`acoustic.onnx` 真实张量签名与对数基底转换，提供热 ONNX Session 复用（AI Pitch 热预测仅 `0.533 s`，纯 CPU 合成约 `1.3x` 实时率）以及真神经 `Air`/`Tension`/`Energy`/`Falsetto` 表现力驱动；真实 **CHiAKi v1.8.1** 中英日多语种盲听报告见 [docs/diffsinger_v05_validation/REPORT.md](docs/diffsinger_v05_validation/REPORT.md)。
- **日语（`ja`）解锁、VoiceMix、逐音素拖拽与 Flash v2：** 内置纯 Python 假名/罗马音前端与惰性 `yaml.BaseLoader` 词典缓存；多说话人 DiffSinger 声库支持真 `spk_embed` 加权 **VoiceMix**；钢琴卷帘音符下方新增可开关的内联音素时值微调条（`Phonemes` + `Sync AI Phonemes`）并直传 `acoustic.onnx`；补齐 `.ustx` 曲线偏移与完整 `.svp` 导入器；`ACE Music v1 Flash` 全面接入 Video Composer（≤600s）、Music Enhancer、`abc_prefix` 前缀重绘及 Flash→Demucs→Vocal-to-MIDI 闭环。

### v0.4.0 真机 GPU 核心歌唱体验与 Flash 曲谱成歌

- **ACE Music v1 Flash 曲谱成歌（`Flash 曲谱成歌`）：** 零 `SheetSage2` 依赖将 OpenACE 人声旋律、歌词、和弦轨、速度/拍号与可选 MIDI 无损导出为 ABC 乐谱，对接用户本地安装的 `acemusic` HTTP 服务（`127.0.0.1:23765–23784`，OpenACE 不夹带模型权重），支持 `48 kHz` 立体声边生成边流式试听、分段重绘（Retake）以及一键导入编排 + `Demucs` 人声/伴奏分轨。16 GB 显存显卡（如 Tesla T4）建议使用 `acemusic service start --staged` 启动以留出分轨余量。
- **SoulX-Singer 常驻 GPU 热引擎与新手调音辅助：** 消除每次渲染反复冷加载模型，在 Tesla T4 实测将重复渲染从冷启 `59.11 s` 降至端到端 **`13.35 s`**（纯推理 **`10.18 s`**），显式卸载并隔离 `faster-whisper` CUDA 子进程后显存完整退回基线；新增 `-18 dB` RMS 无损参考响度规范化、钢琴卷帘舒适音域引导带与一键适配移调（`vocal_pitch_shift` / `vocal_auto_shift`）、`Score / Melody` 真实模式提示、新手自动填词开关以及一键 `OpenACE Vocal Polish` 人声润色效果链。物理 Tesla T4 实测报告见 [docs/gpu_v04_validation/REPORT.md](docs/gpu_v04_validation/REPORT.md)。

### v0.2.0 真机 GPU 试听演示与内置示例工程

- **自然乐谱控制演唱（`--control score` 默认，ASR 清晰度 `0.973`）**：点击顶栏 `工程管理器` → **打开示例工程**（对接 `POST /api/projects/studio-demo`）即可一键加载 F 大调内置示例曲《`OpenACE Studio Demo：晚风与星海`》，也可在渲染面板按轨切换 **音高控制**（`自动 / 乐谱 / 旋律`）。真实 Tesla T4 成品试听见 [docs/gpu_studio_demo/REPORT.md](docs/gpu_studio_demo/REPORT.md)（[成品母带 MP3](docs/gpu_studio_demo/studio_demo_master_192k.mp3) / [自然人声干声 MP3](docs/gpu_studio_demo/studio_demo_vocal_dry_192k.mp3)）。
- **多语种与 ACE-Step 物理显卡验证**：英语（`1.0` ASR）、粤语（`yue`，`0.8–0.9` ASR）、中英混合 `--control score` 干声，以及 `repaint`、`complete`（`Vocal2BGM`）、`lego` 弦乐分层与 `cover` 音乐增强的真实 T4 实测样本见 [docs/gpu_v02_validation/REPORT.md](docs/gpu_v02_validation/REPORT.md)。

### 首次启动模板与可移植歌曲模板包

- **干净的首次引导卡**：在全新工作区或只有未改动空白默认工程时，OpenACE 只显示一次可关闭的本地引导卡，可一键打开 Studio Demo、从空白工程开始，或从 4 个原创 CC0 风格基础模板创建完全可编辑工程（流行抒情 4/4、国风五声编配、电子四拍、四部清唱和声）。
- **本地可移植模板包**：工程库中的用户模板可导出/导入 `.openace-template.zip`，包内带有 schema/manifest 校验、路径安全 zip 条目、SHA-256 素材完整性校验、可移植素材引用以及有界的自定义声库引用元数据。这只是本地文件包迁移能力，并不声称对齐 ACE 社区/云端 Creative Library。

### 多音字发音与和声写作辅助

- **词典多音字直选**：在钢琴卷帘中，单个普通话/粤语汉字音符可通过右键“音素”编辑器或 `Alt+P` 查看真实的 `pypinyin` / rime-cantonese 候选读音。选择可渲染读音会写入精确的 SoulX 音节级覆盖；缺少上游音素表 token 的读音会被明确禁用而不是猜测替代，同时支持恢复自动读音，并通过真实指纹机制让已渲染人声正确变脏。
- **确定性智能和声轨**：人声轨右键菜单一键创建普通、可继续编辑的上方/下方三度、五度或高低八度和声轨。存在和弦事件时使用明确记录的和弦调式推断三度/五度性质；没有和弦时使用用户指定的备用调性/音阶。声部延迟与音量可调，源轨绝不会被覆盖；这是 OpenACE 的确定性写作辅助，不声称复刻 ACE 专有智能和声算法。

### 渲染进度与快捷键中心

- **Clip 原位人声渲染反馈**：Clip 级人声任务发布真实逐 Clip 进度；编排界面会在精确的 Clip 几何位置显示被动排队/进度覆盖层，钢琴卷帘状态胶囊在可用时显示当前 Clip 进度，完成后的 Clip 渲染会以修剪前导静音后的真实解码波形原地显示，而不是永远停留在音符缩略图。
- **可搜索、可自定义的快捷键中心**：按 `?` 或走带帮助按钮打开双语快捷键速查。编曲、钢琴卷帘、混音台与走带动画作统一经过注册表解析；可改键和弦会按浏览器/桌面配置本地持久化，硬冲突会被拒绝，单项重置/全部恢复默认可用；浏览器接管的粘贴、鼠标手势、方向键微调和虚拟钢琴字母键明确标记为仅参考。

---

## CPU 与 NVIDIA GPU 能力对照

OpenACE 将 **DAW 界面编辑 / DSP 混音 / 工程互导**（纯 CPU 可用）与 **重型神经网络渲染**（需要显卡）清晰解耦：

| 功能模块 | 纯 CPU 机器可用？ | 需要 NVIDIA GPU (~12GB 显存)？ | 说明 |
|---|:---:|:---:|---|
| 多轨编排、钢琴卷帘、歌词、音素编辑、音高/颤音/动态包络 | ✅ 支持 | — | 完整工程编辑、WebAudio 实时回放、撤销/重做与 60FPS 界面 |
| 混音台（`EQ3`/压缩/限幅/去齿音/人声EQ/Room声场）、Audio Warp、母带/MP4 导出 | ✅ 支持 | — | 本地 DSP、Rubber Band 代理变速变调、EBU R128 `-14.0 LUFS` 与卡拉OK视频导出 |
| 和弦轨、视频轨、General MIDI 片段、麦克风与 Web MIDI 录音 | ✅ 支持 | — | 和弦轨/MIDI 使用本地建模钢琴实时试听并参与母带导出 |
| 跨 DAW 格式互导（`.ustx`、`.svp`、`.vpr`、`.ufdata`、`.mid`/`.lrc`、MusicXML） | ✅ 支持 | — | 可在 CPU 端完成调声，并完整往返 `.ustx` 与 `.svp` 工程 |
| DiffSinger ONNX 专业歌声合成（中/英/日/粤、AI Pitch、VoiceMix） | ✅ 支持（纯 CPU 可跑） | ⚡ 更快 | 基于 `onnxruntime` 常驻热缓存，纯 CPU 可出声，GPU 可进一步提速 |
| 语音合成（Piper ONNX）、音频扒谱（pYIN）、本地 ASR 扒词（`faster-whisper`） | ✅ 支持 | ⚡ 可选 | Piper 默认固定 CPU（`use_cuda=False`）直接可用；`faster-whisper` 兼容 CPU/GPU |
| AI 歌声合成（`SoulX-Singer` SVS）与 AI 翻唱转换（`SoulX-Singer-SVC`） | — | ✅ 必需 | 常驻热推理 Worker（T4 复用纯推理约 `10.2 s`）配合 `VRAMManager` 互斥防爆显存 |
| 曲谱一键生成完整歌曲（`ACE Music v1 Flash` 本地服务） | — | ⚡ 可选 (8–16GB+) | 对接本地 `acemusic` HTTP 守护进程（16 GB 显卡搭配 Demucs 建议加 `--staged`） |
| AI 伴奏 / Vocal2BGM / 局部重绘（`ACE-Step 1.5`）与人声伴奏分轨（`Demucs`） | — | ✅ 必需 | 支持 `ACE-Step` `complete`/`repaint`/`text2music` 与 `htdemucs` 分轨 |

> **严格反假音频原则：** 生产渲染绝不会用正弦波或噪声冒充真实 AI 歌声。仅当显式设置 `OPENACE_CI_SYNTH_FIXTURE=1` 时，才启用带有明确标识的电子测试占位音，专门用于在无 GPU 的 CPU 环境调试前端界面与编排流程。

---

## 声库运作机制与洁净室版权边界

OpenACE 仓库中**不包含任何 ACE Studio 商业歌手声库、人物头像、商业字体或模型权重**：

- **零样本参考音色（Zero-Shot）**：底层 **SoulX-Singer** 只需输入一段数秒钟的参考干声（`.wav`/`.mp3`/`.flac`）即可提取声纹特征并按乐谱演唱，不依赖闭源商业打包声库。
- **内置 2 条开源演示参考干声**：自带来自 SoulX-Singer 官方 Apache-2.0 示例的两条只读干声（`Open Demo Voice · Mandarin` 与 `Open Demo Voice · English`），供快速测试零样本流程。
- **本地自定义声库**：用户可上传或拖入任意干净干声素材，OpenACE 会自动测量峰值、削波率、RMS 与有声时长，支持无损裁剪另存为副本来管理，并可构建本地 **Unison 合声预设**（最多 8 层声部及本地偏移/声场扩展）。
- **权重与源码分离拉取**：运行 `scripts/bootstrap_models.py` 或 `scripts/verify_local_gpu.py` 时，才会免 API Key 从公开开源仓库/HuggingFace 镜像下载权重至本地 `external/` 与 `models/` 目录。

---

## 支持的演唱语言

| 轨道 / 单音符语言 | 音素前端引擎 | 支持状态 | 说明 |
|---|---|:---:|---|
| 普通话 (`zh`) | `pypinyin` 严格声韵母切分 | ✅ 支持 | 支持转音延音符号 `-`、单音符语言覆盖、辅音 40–90ms 前置 |
| 粤语 (`yue`) | `pycantonese`（含声调粤拼） | ✅ 支持 | 编辑器显式拆解声母/韵腹/韵尾，映射为 `yue_*` SoulX 音素 |
| 英语 (`en`) | CMUdict → ARPAbet | ✅ 支持 | 英文音节切分并将元音起点精确对齐至节拍线 |
| 中英混唱 (`mixed`) | 汉字/英文自动分段（`zh_*` + `en_*`） | ✅ 支持 | 同轨支持中英混合编排，自动标记主导语言预处理元数据 |
| 粤英混唱 (`mixed-yue`) | 汉字/英文分段（`yue_*` + `en_*`） | ✅ 支持 | 显式选择粤英模式后按粤语音素与英文字典混合发声 |
| 日语 (`ja`) | 纯 Python 假名/罗马音 + `dsdict-ja.yaml` | ✅ 支持 (DiffSinger) | `v0.5.0` 起由 OpenUtau DiffSinger ONNX 原生支持（强制切回 `soulx` 仍显式报错） |

---

## 声学与工程不变量

OpenACE 将以下 4 条核心规则作为硬性质量门禁与自动化回归测试：

1. **转调音程守恒**：整体移调严格保持半音相对音程，绝不偷偷做八度折叠或音域截断。
2. **基频 F0 净化**：无声段（`0 Hz`）准确屏蔽（诊断图谱中为 `NaN`，SoulX 元数据中显式清浊音标记），仅修复孤立八度跳变而不压扁真实大跳旋律。
3. **元音绝对拍点锚定**：音符元音起点精确落在节拍起始处（`0 ms`），起音前辅音严格约束在 `40–90 ms` 先导区间。
4. **未知歌词显式报错**：遇到生僻词或不支持的文字直接提示错误，绝不静默替换为占位音节 `"啦 / la"`。

---

## 快速上手

### 1. 纯 CPU 本地运行（UI 体验 / 编曲调校 / 工程互转）

**前置依赖：** Python `>= 3.10`、Node.js `>= 18`（仅初次编译前端需要），以及系统 `PATH` 中可用的 **完整版 `ffmpeg`**（用于响度母带、Audio Warp 变速变调与 MP4 视频导出，Windows 需含 `librubberband` 与 `libass`）。

#### Linux / macOS

> **免装 Node.js 懒人方案**：直接前往 [GitHub Releases](https://github.com/LiJiaHua1024/OpenACE/releases) 下载 `OpenACE-*-unix-prebuilt-ui.tar.gz` 预构建压缩包解压后运行 `./start.sh`，无需安装 Node.js。

```bash
git clone https://github.com/LiJiaHua1024/OpenACE.git
cd OpenACE

# 一键启动（自动初始化 .venv、安装基础依赖、构建前端并启动本地服务）
OPENACE_CI_SYNTH_FIXTURE=1 ./start.sh
```

或分步手动执行：

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cd frontend && npm install && npm run build && cd ..

# 启动服务（无显卡测试演唱流程需携带 OPENACE_CI_SYNTH_FIXTURE=1）
OPENACE_CI_SYNTH_FIXTURE=1 .venv/bin/openace-server
```

#### Windows 10 / 11

> **推荐方案（免环境依赖、零黑框双击安装 `BDFStudio-Setup-x64.exe`）：** 直接从 [GitHub Actions CI](https://github.com/LiJiaHua1024/OpenACE/actions)（及后续 Release）下载 **`BDFStudio-Setup-x64-windows`** 构建产物并安装 `BDFStudio-Setup-x64.exe`——内嵌独立便携 Python 3.12、纯 CPU 核心依赖、完整版便携 FFmpeg 与文件关联（`.ustx`/`.svp`/`.bdfproj`/`.openace`），打开即见深色启动页与折叠技术日志，全程绝不弹出黑框。
>
> **便携预构建解压方案：** 如需纯解压/开发部署，也可解压 `*-windows-prebuilt-ui.zip` 后运行 `start.bat` 或 `start.ps1`（加 `--web` / `-Web` 切换纯浏览器网页模式）。

```powershell
# 推荐先安装完整版 FFmpeg（自带 librubberband + libass），安装后重开终端使其生效
winget install Gyan.FFmpeg

git clone https://github.com/LiJiaHua1024/OpenACE.git
cd OpenACE

# 双击 start.bat，或运行 PowerShell 一键启动原生桌面窗口：
powershell -ExecutionPolicy Bypass -File .\start.ps1
# 若需使用普通浏览器网页模式：
powershell -ExecutionPolicy Bypass -File .\start.ps1 -Web -OpenBrowser
```

网页模式下浏览器访问 **<http://127.0.0.1:8787>**。

桌面模式会为工程、音频、MIDI 与视频文件选择使用系统原生“打开/保存”对话框；对话框只负责选择路径，真实导入/导出仍复用现有验证过的处理管线。导出文件先生成标准产物，再原子复制到用户选择的目标位置；渲染/导出结果可在系统文件管理器中显示。主窗口关闭时若工程有未保存更改，会提供“保存并退出 / 不保存退出 / 取消”三种选择；浏览器模式保持原有文件选择与下载行为不变。Setup 运行诊断面板提供手动、非阻塞的 GitHub 版本检查，OpenACE 启动时不会主动访问更新服务。

### 2. 完整神经网络 GPU 部署（需约 12 GB 显存 NVIDIA 显卡）

**Linux：**

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[gpu]'

# 拉取上游 SoulX-Singer / ACE-Step 1.5 源码与公开权重并做全流程自检
.venv/bin/python scripts/verify_local_gpu.py --hf-endpoint https://hf-mirror.com  # 可选国内镜像

# 不加 fixture 环境变量，正式启用真实 AI 推理
.venv/bin/openace-server
```

**Windows 10 / 11（NVIDIA 显卡 + CUDA 12 驱动）：**

```powershell
# 自动优先安装 CUDA 版 PyTorch（避免 pip 拉到纯 CPU 轮子）、跳过不兼容的 Linux flash-attn、
# 以 CRLF 兼容模式打入上游补丁、下载公开权重并启动服务：
powershell -ExecutionPolicy Bypass -File .\start.ps1 -WithGpu -OpenBrowser
# 如需 HuggingFace 国内镜像，追加：-HfEndpoint https://hf-mirror.com
```

参考干声预处理结果与 SVC F0 提取会基于内容哈希原子缓存在 `external/.cache/soulx`（可通过 `OPENACE_SOULX_CACHE` 环境变量自定义路径），同一音色二次渲染无需重复分析。在 ~12 GB 显存显卡上同时使用 `faster-whisper` 扒词与 ACE-Step 1.5（峰值约 `10.5 GB`）时，建议设置 `OPENACE_WHISPER_DEVICE=cpu` 避免 Whisper 常驻占用约 2 GB CUDA 显存。真实 NVIDIA T4 验收证据归档在 [docs/gpu_studio_demo/](docs/gpu_studio_demo/)、[docs/gpu_v02_validation/](docs/gpu_v02_validation/)、[docs/gpu_verification_t4/](docs/gpu_verification_t4/) 与 [docs/windows_verification/REPORT.md](docs/windows_verification/REPORT.md)。

---

## CLI 命令行、MCP 与跨软件互操作

### 原子命令行工具（`openace-tool`）

```bash
openace-tool create-project --title "星夜序曲"
openace-tool add-track <project-id> --name Lead --language zh
openace-tool add-note <project-id> <track-id> --start 0 --duration 480 --pitch 64 --lyric 星
openace-tool validate <project-id>
openace-tool export <project-id> svp output.svp
OPENACE_CI_SYNTH_FIXTURE=1 openace-tool render-vocal <project-id> <track-id>
```

### MCP 自动化接口（`openace-mcp`）

```bash
openace-mcp --transport stdio
openace-mcp --transport streamable-http --host 127.0.0.1 --port 8788
```

通过 `openace-tool` 或 `openace-mcp` 对工程所做的改动，会自动通过 `/api/internal/project-updated` 推送本地 SSE 事件，已打开的浏览器界面会实时刷新同步。

### 支持互导的工程与音视频格式

| 格式 | 导入 | 导出 | 说明 |
|---|:---:|:---:|---|
| OpenUtau `.ustx`（含音频的 `.zip`） | ✅ | ✅ | 双向完整映射 `UNote`、颤音 `in/out`、`dyn`/`pitd` 曲线及 `wave_parts` 音频片 |
| Synthesizer V `.svp` | — | ✅ | 确定性 UUID、blick 精细时值及 `pitchDelta`/响度/张力/气声包络 |
| UtaFormatix `.ufdata` | ✅ | ✅ | 多轨人声、歌词、音素、分段曲速、拍号及阶梯音高曲线 |
| VOCALOID `.vpr` | — | ✅ | VOCALOID5 形态的 stored sequence schema；使用兜底 voice compID，不声称歌手/音素映射 |
| 标准 MIDI + LRC / MusicXML (`.mid`, `.xml`, `.mxl`) | ✅ | ✅ | 支持拖放直接进编排画布，含复音自动分轨与 General MIDI 模式 |
| 音频母带与卡拉OK视频 (`.wav`/`.mp3`/`.flac`/`.ogg`/`.mp4`，支持 `.ape` 导入) | ✅ | ✅ | 二遍法 `-14.0 LUFS` / `-1.0 dBTP` 母带校准及 ASS `\kf` 逐字高亮 MP4 导出 |

---

## 仓库目录与延伸文档

- [openace/core/](openace/core/) — 工程数据模型、分段曲速/拍号数学、音素校验、F0 不变量、效果器/声场/Warp/Unison 核心
- [openace/engines/](openace/engines/) — SoulX-Singer / SVC、ACE-Step 1.5、Demucs、Piper、MIDI-DDSP 适配器、串行显存调度 `VRAMManager` 与测试占位器
- [openace/server/](openace/server/) — FastAPI 后端、持久化可断点恢复/可取消任务队列、SSE 推送与媒体服务
- [openace/exporters/](openace/exporters/) 与 [openace/importers/](openace/importers/) — 跨软件工程编解码与母带渲染
- [frontend/](frontend/) — React + Vite + Canvas V2.5 工作站前端（含 `components/daw/` 定制暗色控件库与 `src/i18n/` 零依赖中英双语切换）
- [scripts/](scripts/) — 模型权重拉取（`bootstrap_models.py`）、MIDI-DDSP 环境装配（`setup_midi_ddsp.sh`）与 GPU 验收脚本（`verify_local_gpu.py`）
- [skills/openace/](skills/openace/) — Agent 协作技能描述

### 坦诚边界与详细审计文档

- **[PARITY_MATRIX.md](PARITY_MATRIX.md)** — 逐项能力对照与真实现状矩阵（含 P0~P3 各功能实际边界）
- **[KNOWN_ISSUES.md](KNOWN_ISSUES.md)** — 已知限制、未实现项、显式 OpenACE 工程解释与合规边界
- **[VERIFICATION_REPORT.md](VERIFICATION_REPORT.md)** — 完整测试报告（含 v0.2.0 Studio Demo 与多语种/ACE-Step T4 验证 [docs/gpu_studio_demo/](docs/gpu_studio_demo/)、[docs/gpu_v02_validation/](docs/gpu_v02_validation/)、基线 T4 验收 [docs/gpu_verification_t4/](docs/gpu_verification_t4/)、Windows Server 2022 + T4 真机全链路验收 [docs/windows_verification/REPORT.md](docs/windows_verification/REPORT.md)、V2.5 `59.26 FPS` / `59.50 FPS` 流畅度实测及浏览器 E2E 通过项）
- **[docs/TECHNICAL_NOTES.md](docs/TECHNICAL_NOTES.md)** — 各模块历史技术架构与工程细节长文档
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — 开发者贡献指南、洁净室/真音频规范与双端测试命令
- **[CHANGELOG.md](CHANGELOG.md)** — 版本更新日志

开源协议：**Apache-2.0**（见 [LICENSE](LICENSE) 与 [pyproject.toml](pyproject.toml)）。
