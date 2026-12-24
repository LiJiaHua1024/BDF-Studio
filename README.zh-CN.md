<div align="center">
  <img src="frontend/public/bdf-studio-icon-256.png" width="96" height="96" alt="BDF Studio Logo" />
  <h1>BDF Studio</h1>
  <p><strong>本地优先的开源 AI 歌声合成与多轨音乐制作工作站（DAW）。</strong></p>
  <p>
    零闭源声库绑定、零强制云端账号、零 API Key——在本地完成词曲编排、AI 演唱渲染、音频变形与母带混音。
  </p>
  <p>
    <a href="README.md">English</a> | 简体中文
  </p>
  <p>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml"><img src="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-00C8FF.svg" alt="License Apache-2.0" /></a>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/releases"><img src="https://img.shields.io/github/v/release/LiJiaHua1024/BDF-Studio?include_prereleases&amp;color=268BFF" alt="GitHub Release" /></a>
  </p>
</div>

<p align="center">
  <img src="docs/screenshots/01_canvas.png" alt="BDF Studio 多轨编曲主画布" width="100%" />
</p>

---

## 核心特性

- **双核本地 AI 歌声合成**
  - **OpenUtau DiffSinger ONNX**（`CPU` / NVIDIA `CUDA` / Windows `DirectML`）：流畅支持普通话、粤语、英语与日语（`ja`）本地声库演唱；集成真实 `pitch.onnx` AI 音高曲线叠加与一键落盘（Bake）、`Modulation (5)` 幅度缩放、`Air`/`Tension`/`Energy`/`Falsetto`/`Gender` 真神经表现力通道、钢琴卷帘逐音素边界拖拽与多说话人 `spk_embed` VoiceMix 混声。
  - **SoulX-Singer SVS / SVC**（常驻 GPU 热 Worker）：支持 10 秒零样本参考声源音色克隆与歌声转换（SVC），具备严格 0 ms 节拍锚定与歌手舒适音区智能移调引导。
- **AI 编曲成曲与分轨闭环**
  - **ACE Music v1 Flash** 本地 HTTP 客户端：支持无损 ABC 乐谱直出完整 48 kHz 立体声编曲、段落风格 Cover / Retake（`abc_prefix`）、Video Composer 视频配乐及一键 `Flash → Demucs → Vocal-to-MIDI` 扒谱精修闭环。
  - 集成 **ACE-Step 1.5**（`Vocal2BGM`、`Lego` 叠奏、区间重绘 `Repaint`、音效生成）、**Demucs**（`htdemucs` 人声伴奏分离）与 **Piper TTS** 语音分镜生成。
- **全功能多轨 DAW 工作区**
  - 全局多段 BPM 变速曲线与分节拍号轨、交互式和弦轨与钢琴卷帘自动 `Scale`/`Chord` 音阶折叠、双声道 Rubber Band 音频时间变形（Audio Warp）、自动等功率淡入淡出、通道条与效果机架（`EQ 3`、`Vocal EQ`、`Vocal Comp`、`De-Esser`、`Studio Reverb`、`Master Limiter` + 空间声场 `Room Effect`）、隔离式原生 `VST3`/`AU`/`LV2` 插件挂载，以及支持 `\kf` 逐字高亮的 `.mp4` 卡拉 OK 导出。
- **开放工程互操作与自动化**
  - 双向支持 OpenUtau `.ustx`、Synthesizer V `.svp`、UtaFormatix `.ufdata` 与标准 MIDI（`.mid`），支持 `.vpr` 与 LRC 导出及 MusicXML（`.xml`/`.mxl`）导入，并向下兼容历史 `.bdfproj` 工程与 `.bdf-template.zip` 工程模板包。
  - 原生提供原子级 CLI 工具 `bdf-tool` 与 `bdf-mcp` MCP 服务（`stdio` / `streamable-http`），便于 AI Agent 或脚本自动化驱动。

---

## 界面导览

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/02_clip_editor.png" alt="人声钢琴卷帘与表现力包络编辑器" />
      <p align="center"><strong>钢琴卷帘与表现力编辑</strong><br />歌词、颤音波形、逐音素边界条、AI Pitch 预测曲线与柔滑的青蓝神经表现力包络。</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/03_audio_warp.png" alt="双声道音频时间变形（Audio Warp）编辑器" />
      <p align="center"><strong>双声道波形与 Audio Warp</strong><br />非破坏式 Rubber Band 弹性标尺、无损升降调/共振峰偏移、工程小节吸附与音频转 MIDI。</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/04_fx_room.png" alt="多轨混音台与空间效果器机架" />
      <p align="center"><strong>混音台与效果器机架</strong><br />1:1 轨道对齐横向混音条、Bus 总线、立体声 LUFS/TP 表头、`EQ 3`/`De-Esser`/`Vocal Comp` 与空间声场面板。</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/05_studio_drawer.png" alt="Studio 检查器与声库目录配置" />
      <p align="center"><strong>Studio 检查器与开箱向导</strong><br />内置 HTTPS/SHA-256 校验的 DiffSinger 声库与 GM SoundFont 一键安装目录、舒适音域提示与引擎路由。</p>
    </td>
  </tr>
</table>

---

## 计算硬件与引擎对照表

| 引擎 / 功能 | 纯 CPU 开箱运行 | GPU 加速推理 | 说明 |
|---|---|---|---|
| **DiffSinger ONNX**（主力歌声引擎） | `ONNX Runtime` CPU（约 `1.3× RTF`） | NVIDIA `CUDA` / Windows `DirectML` | 零内置权重；支持软件内目录安装 `CHiAKi` / `nsf_hifigan` 或导入 `.ustx`/`.ouvb` |
| **FluidSynth**（通用 MIDI） | 原生 CPU SoundFont 合成 | — | 支持一键安装开源 `GeneralUser GS` / `FluidR3 GM`；无库时自动回退建模试听音色 |
| **DSP / Warp / 导出** | 48 kHz 内部实时与离线管线 | — | 需具备 `librubberband` 与 `libass` 的 FFmpeg（Windows 安装包已自带便携版） |
| **SoulX-Singer**（克隆 / SVC） | — | NVIDIA `CUDA`（建议 ≥8–12 GB 显存） | 常驻热 Worker 复用进程，通过 `VRAMManager` 自动互斥协调显存 |
| **ACE-Step 1.5 & Demucs** | — | NVIDIA `CUDA`（建议 ≥10–12 GB 显存） | 独立子进程按需加载，负责 `Vocal2BGM`、`Lego`、`Repaint` 与 `htdemucs` 分轨 |
| **ACE Music v1 Flash** | — | 本地 `acemusic` HTTP 守护进程 | 通过本地回环接口通信（`127.0.0.1:23765..23784`）；16 GB 显存建议使用 `--staged` 启动 |

---

## 快速上手

### 方式 A：Windows 桌面安装版（推荐 · 零黑框即点即用）

1. 前往 [GitHub Releases](https://github.com/LiJiaHua1024/BDF-Studio/releases)（或最新全绿 CI 构建产物 `BDFStudio-Setup-x64-windows`）下载 **`BDFStudio-Setup-x64.exe`**。
2. 双击安装即可通过桌面或开始菜单启动 **BDF Studio**：基于 **Tauri v2 + WebView2** 构建，已内嵌独立 Python 3.12 CPU 运行时、核心依赖与便携完整版 FFmpeg，启动全程无黑色命令行窗口干扰。
3. 进入软件右侧 **Studio 检查器 → 设置（Setup）**，即可一键安装开源 DiffSinger 声库（如 `CHiAKi v1.8.1`）、开源 GM 音色库或可选的 CUDA GPU 推理组件。

### 方式 B：源码运行（Linux / macOS / 远程 GPU `--web` 模式）

```bash
git clone https://github.com/LiJiaHua1024/BDF-Studio.git
cd BDF-Studio

# 1. 安装后端工作站包与构建前端生产静态资源
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cd frontend && npm ci && npm run build && cd ..

# 2. 启动本地浏览器模式，或以无头 Web 服务挂载远程 GPU 工作站
.venv/bin/bdf-server --open-browser              # 本地浏览器模式
.venv/bin/bdf-server --host 0.0.0.0 --port 8787  # 远程 GPU --web 模式（自动生成 API Token）
```

**可选安装 CUDA GPU 引擎栈与自动化 CLI / MCP：**

```bash
.venv/bin/pip install -e ".[gpu]"
.venv/bin/python scripts/bootstrap_models.py   # 按需拉取外部 SoulX / ACE-Step 模型

.venv/bin/bdf-tool --help                      # 命令行工程操作与渲染工具
.venv/bin/bdf-mcp                              # MCP 协议服务端（stdio / streamable-http）
```

---

## 第三方开源项目与许可致谢

BDF Studio 主体代码遵循 **Apache License 2.0**（见 [LICENSE](LICENSE)），Git 仓库不捆绑任何闭源声库或大模型权重，并向以下优秀开源项目致谢：

| 开源项目 / 引擎 | 在 BDF Studio 中的角色 | 上游开源协议 |
|---|---|---|
| [OpenUtau](https://github.com/stakira/OpenUtau) / [DiffSinger](https://github.com/openvpi/DiffSinger) & `nsf_hifigan` | 高精度 ONNX 歌声合成架构与 `.ustx` 互操作格式 | MIT / Apache-2.0 / GPL-3.0 上游规范 |
| [SoulX-Singer](https://github.com/Soul-AILab/SoulX-Singer) | 零样本歌声克隆/SVC 合成及附带 Apache-2.0 示例干声参考 | Apache-2.0 |
| [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5) | `Vocal2BGM`、`Lego` 叠奏、局部重绘与器乐生成 | MIT |
| [ACE Music V1 Flash](https://github.com/ACE-Music/ACE-Music-V1-Flash) | 可选本地常驻 `acemusic` HTTP 极速全曲/乐谱伴奏后端 | 代码 Apache-2.0 / 权重遵循社区许可 |
| [Demucs](https://github.com/facebookresearch/demucs) | 本地人声与伴奏高质量分轨（`htdemucs`） | MIT |
| [FluidSynth](https://github.com/FluidSynth/fluidsynth) & [Piper TTS](https://github.com/rhasspy/piper) | SoundFont 通用 MIDI 演奏与离线神经语音朗读 | LGPL-2.1 / MIT |
| [FFmpeg](https://ffmpeg.org/) & [Rubber Band](https://breakfastquay.com/rubberband/) | 音频变速/变调/共振峰处理、编解码与 `.mp4` 卡拉 OK 合成 | LGPL / GPL（按组件分发说明） |
| [Tauri v2](https://v2.tauri.app/)、[FastAPI](https://fastapi.tiangolo.com/)、[React](https://react.dev/) & [Vite](https://vite.dev/) | 跨平台原生桌面外壳、高性能本地服务与多轨工作站界面 | Apache-2.0 / MIT |

---

## 相关文档

- [系统架构与开发规范（docs/ARCHITECTURE.md）](docs/ARCHITECTURE.md)
- [已知问题与技术边界（KNOWN_ISSUES.md）](KNOWN_ISSUES.md)
- [路线图与真机验收报告（docs/ROADMAP.md）](docs/ROADMAP.md)
- [更新日志（CHANGELOG.md）](CHANGELOG.md)
- [贡献指南（CONTRIBUTING.md）](CONTRIBUTING.md)
- [开源许可协议（Apache-2.0）](LICENSE)
