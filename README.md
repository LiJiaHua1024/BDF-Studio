<div align="center">
  <img src="frontend/public/bdf-studio-icon-256.png" width="92" height="92" alt="BDF Studio Logo" />
  <h1>BDF Studio</h1>
  <p>本地优先的开源 AI 歌声合成与多轨音乐制作工作站</p>
  <p>
    简体中文 | <a href="README.en.md">English</a>
  </p>
  <p>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml"><img src="https://github.com/LiJiaHua1024/BDF-Studio/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-00C8FF.svg" alt="License Apache-2.0" /></a>
    <a href="https://github.com/LiJiaHua1024/BDF-Studio/releases"><img src="https://img.shields.io/github/v/release/LiJiaHua1024/BDF-Studio?include_prereleases&amp;color=268BFF" alt="GitHub Release" /></a>
  </p>
  <p>
    <a href="#功能与界面">功能与界面</a> |
    <a href="#为什么做-bdf-studio">定位与对比</a> |
    <a href="#质量验证">质量验证</a> |
    <a href="#硬件要求与引擎支持">硬件支持</a> |
    <a href="#快速开始">快速开始</a> |
    <a href="#第三方开源项目与许可">开源许可</a>
  </p>
</div>

<p align="center">
  <img src="docs/screenshots/zh/01_workspace.png" alt="BDF Studio 多轨编曲主工作区" width="100%" />
</p>

BDF Studio 是一个开源的本地音乐制作工作站，面向个人创作者，也支持通过命令行与 MCP 接入自动化工作流。它将 AI 歌声合成、多轨钢琴卷帘、音频变形（Audio Warp）、纵向混音台与原生 VST3 效果链、本地 AI 伴奏与分轨，以及动态歌词 MV 导出整合在同一个离线桌面应用中。全部工程以白盒 `.bdfproj` 格式保存在本地，无需账号与云端订阅。

---

## 功能与界面

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/zh/02_piano_roll.png" alt="钢琴卷帘、音素与表现力曲线" />
      <h4>本地双核 AI 歌声合成</h4>
      <p>默认使用内置 <b>DiffSinger ONNX</b> 推理管线（支持纯 CPU、NVIDIA CUDA 与 Windows DirectML），直接兼容开源社区通用的 OpenUtau DiffSinger 声库格式，无需安装 OpenUtau。覆盖普通话、粤语、英语与日语（内置汉字转假名），提供 <code>pitch.onnx</code> 音高预测与一键固化、句级增量缓存、逐音素边界拖拽、神经表现力通道（气声、张力、能量、假声、声线性别）及多说话人 VoiceMix；另可选 <b>SoulX-Singer</b> 做短参考音频零样本克隆与 SVC 歌声转换。</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/zh/03_audio_warp.png" alt="双声道音频波形与 Audio Warp" />
      <h4>多轨编曲与双声道 Audio Warp</h4>
      <p>支持多段变速曲线、分节拍号轨、交互式和弦轨与钢琴卷帘音阶/和弦折叠，支持外部 MIDI 硬件与声学延迟校准录音；内置基于 Rubber Band 的非破坏式双声道 Audio Warp 标尺、升降调与共振峰调整，以及人声音频提取 MIDI。</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/zh/04_mixer_fx.png" alt="纵向通道条混音台与效果链" />
      <h4>纵向混音台、独立子窗与 VST3 效果链</h4>
      <p>采用纵向通道条混音台（可弹出为独立原生桌面窗口）、编组总线与 EBU R128 LUFS / 真峰值监测；内置参数均衡、人声压缩、齿音消除、工作室混响与母带限幅器，并支持进程隔离的原生 VST3 / AU / LV2 插件扫描与离线渲染。</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/zh/05_lyric_mv.png" alt="歌词 MV 视觉风格与导出面板" />
      <h4>AI 伴奏、分轨、口播与歌词 MV 导出</h4>
      <p>接入本地 <b>ACE Music v1 Flash</b>（ABC 乐谱成曲、局部 Retake、视频配乐）、<b>ACE-Step 1.5</b>（人声配伴奏、叠加乐器层、区间重绘、音效生成）、<b>Demucs</b> 人声伴奏分轨与 <b>Piper</b> 离线语音分镜；内置多套无版权动态歌词 MV 模板，支持 16:9 / 9:16 / 1:1 实时预览与 1080p H.264/AAC 导出。</p>
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="54%" valign="middle">
      <img src="docs/screenshots/zh/06_setup_catalog.png" alt="开箱声库目录与引擎状态" />
    </td>
    <td width="46%" valign="top">
      <h4>开箱声库目录、白盒互通与 Agent 自动化</h4>
      <ul>
        <li>内置 HTTPS 与 SHA-256 校验目录，在软件内一键安装开源 DiffSinger 声库、声码器与 GM 音色库，或导入本地 OpenUtau 格式声库包。</li>
        <li>双向互通 <code>.ustx</code>（OpenUtau）、<code>.svp</code>（Synthesizer V JSON）、<code>.ufdata</code>（UtaFormatix）与标准 MIDI（<code>.mid</code>）；支持 MusicXML（<code>.xml</code> / <code>.mxl</code>）导入以及 <code>.vpr</code>、LRC 导出。</li>
        <li>原生提供原子级命令行 <code>bdf-tool</code> 与标准 MCP 服务端 <code>bdf-mcp</code>（<code>stdio</code> / <code>streamable-http</code>），支持脚本与 AI Agent 编排工程、渲染人声与导出成品。</li>
      </ul>
    </td>
  </tr>
</table>

---

## 为什么做 BDF Studio

在个人音乐创作里，开源人声编辑器通常只覆盖单轨调教，完整编曲与混音需要跨多个软件导出导入；商业订阅制一体化 AI 歌声工作站使用顺手，但绑定闭源声库与账号体系，无法挂载社区开源声库或脚本自动化；黑盒提示词 AI 成曲工具出片快，却只能得到不可拆改的混合音轨。

BDF Studio 把离线白盒工程、开源 DiffSinger 社区声库、多轨编曲混音、本地 AI 伴奏分轨与自动化控制面整合到同一套本地应用中：

| 维度 | OpenUtau 类纯人声编辑器 | 商业订阅制歌声工作站 | 黑盒 AI 成曲工具 | BDF Studio |
| --- | --- | --- | --- | --- |
| 本地离线与开源声库 | 支持 | 不支持（闭源声库） | 多数为云端黑盒 | 支持（内置 DiffSinger 目录与本地导入） |
| 逐音符、音素与包络白盒编辑 | 支持 | 支持 | 不支持 | 支持 |
| 多轨编曲、Audio Warp 与混音台 | 极简混音 | 较完整 | 无 | 支持（含独立混音台子窗与离线 VST3） |
| 本地 AI 伴奏生成与人声分轨联动 | 无 | 有限或无 | 主功能 | 支持（Flash / ACE-Step / Demucs） |
| 命令行与 AI Agent 控制 | 无 | 无 | 仅 Web 或 API | 原生 `bdf-tool` CLI 与 `bdf-mcp` |

---

## 质量验证

单纯堆砌模拟环境下的单元测试数量并不足以代表桌面软件的实际可用性。BDF Studio 在质量与界面收尾上投入了大量工程时间，建立了一套覆盖功能、声学、视觉与打包的验证体系（方法说明与实测记录见 [docs/VERIFICATION.md](docs/VERIFICATION.md)，已知边界见 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)）：

- 语法树（AST）覆盖校验：通过脚本解析后端 Python、桌面端 Rust 与前端 TypeScript/JSX，将全仓接口、命令、配置项与界面控件归入能力族并映射到黑盒契约清单，构建阶段自动检验映射完整性与中英文词条完整度。
- 跨平台自动化 CI：GitHub Actions 覆盖 Linux 与 Windows 单元测试、前端构建校验、多路真浏览器 E2E、无模拟桩引擎契约测试，以及 Windows 安装包编译、WebView2 启动冒烟、进程树清理与热覆盖升级。
- 无模拟桩真机与桌面实测：在真实 Windows 桌面与 NVIDIA GPU 环境下关闭模拟桩，覆盖真实第三方格式样本（`.ustx` / `.svp` / `.ufdata` / `.mid` / `.mxl`）导入与二次编辑保存、多套本地引擎实跑与 <= -1.0 dBTP 母带真峰值校验、真实音频环回与外部硬件 MIDI 联调、长时间连续非缓存渲染稳定性测试，以及正式 Windows 安装包的完整安装、渲染、导出、热覆盖升级与卸载检验。
- 人工逐屏视觉定稿：对主工作区、混音台、效果链、独立子窗、多档缩放与歌词 MV 模板逐屏审核，清理原生浏览器控件外泄与排版错位，确保桌面端开箱观感一致。

---

## 硬件要求与引擎支持

| 引擎或功能 | 纯 CPU 开箱运行 | GPU 加速 | 说明 |
| --- | --- | --- | --- |
| DiffSinger ONNX（默认歌声） | 支持（ONNX Runtime CPU） | NVIDIA CUDA / Windows DirectML | 可在软件内目录安装开源声库（如绮萱、CHiAKi）或导入本地 `.ouvb` / `.zip` |
| FluidSynth（通用 MIDI） | 支持 | — | 可一键安装 `GeneralUser GS` / `FluidR3 GM`；未安装时自动回退内置预览音色 |
| DSP / Audio Warp / 母带导出 | 支持（48 kHz 管线） | — | 需要含 `librubberband` 的 FFmpeg（Windows 安装包已自带便携版） |
| Piper 本地口播 | 支持 | — | 英文开箱可用；中文音色需可选 `[speech-zh]` 依赖 |
| SoulX-Singer（零样本 / SVC） | 不推荐 | NVIDIA CUDA（建议 8–12 GB 显存） | 常驻热 Worker，空闲自动卸载回收显存 |
| ACE-Step 1.5 与 Demucs | 不推荐 | NVIDIA CUDA（建议 10–12 GB 显存） | 独立子进程调度，12 GB 显存默认启用自适应 offload |
| ACE Music v1 Flash | — | 本地 `acemusic` HTTP 服务（8–16 GB 显存） | 默认仅连回环地址，12–16 GB 显存建议使用 `acemusic service start --staged` |

---

## 快速开始

### Windows 桌面安装包（推荐）

1. 在 [GitHub Releases](https://github.com/LiJiaHua1024/BDF-Studio/releases) 下载 `BDFStudio-Setup-x64.exe`。安装包基于 Tauri v2 与 WebView2，内置独立 Python 3.12 CPU 运行时与便携 FFmpeg，运行无黑框终端（安装包暂未进行代码签名，首次运行系统可能会弹出 SmartScreen 确认提示）。
2. 双击安装后从开始菜单启动，可打开内置示例工程试唱，或在右侧「工作室 → 环境」按需安装开源 DiffSinger 声库、GM 音色库或可选 CUDA GPU 组件。

### 源码运行（Linux / macOS / 远程 GPU）

项目使用 [uv](https://docs.astral.sh/uv/) 管理 Python 依赖（需 Python 3.12、Node.js 20+ 与系统 `ffmpeg`）：

```bash
git clone https://github.com/LiJiaHua1024/BDF-Studio.git
cd BDF-Studio

uv sync --extra dev
npm --prefix frontend ci
npm --prefix frontend run build

# 启动本地浏览器模式
uv run bdf-server --open-browser
```

<details>
<summary>展开：NVIDIA CUDA / VST3 / 中文口播源码配置、远程 GPU 挂载、环境变量与 CLI / MCP</summary>

#### 1. 源码启用 NVIDIA CUDA GPU 引擎（可选附加插件与中文口播）

```bash
uv sync --extra dev --extra gpu --extra plugins --extra speech-zh
# 上游 piper-tts 与 g2pW 声明依赖 CPU 版 onnxruntime，安装后需校正 CUDA 版 onnxruntime-gpu
uv run --no-sync python scripts/bootstrap_models.py --ensure-ort-gpu
uv run --no-sync bdf-server --open-browser
```

#### 2. 远程 GPU 服务器模式（自动启用令牌鉴权）

```bash
uv run --no-sync bdf-server --host 0.0.0.0 --port 8787
```

#### 3. 命令行与 MCP 服务端

```bash
uv run --no-sync bdf-tool --help
uv run --no-sync bdf-mcp
# HTTP 传输模式：
# uv run --no-sync bdf-mcp --transport streamable-http
```

#### 4. 常用环境变量

- `BDF_STUDIO_DATA_DIR`：自定义工程、声库、渲染缓存与日志目录。
- `HF_ENDPOINT=https://hf-mirror.com`：为 Hugging Face 模型下载指定镜像源。
- `BDF_STUDIO_BROWSER`：手动指定歌词 MV 导出使用的 Chrome / Edge / Chromium 路径。
- `BDF_STUDIO_ALLOW_REMOTE_FLASH=1`：显式放行非回环地址的 `acemusic` 服务连接。

</details>

---

## 第三方开源项目与许可

BDF Studio 本体代码采用 Apache License 2.0 协议（见 [LICENSE](LICENSE)），内置的两段演示干声参考基于 VocalSet（CC BY 4.0，见 [NOTICE.md](bdf_studio/resources/premade_voices/NOTICE.md)）。仓库与安装包不捆绑闭源声库或大模型权重，项目基于以下开源组件构建：

| 项目 / 组件 | 用途 | 上游协议 |
| --- | --- | --- |
| [OpenUtau](https://github.com/stakira/OpenUtau) / [DiffSinger](https://github.com/openvpi/DiffSinger) | ONNX 歌声合成架构与 `.ustx` / 开源声库兼容规范 | MIT / Apache-2.0 / GPL-3.0 |
| [SoulX-Singer](https://github.com/Soul-AILab/SoulX-Singer) | 可选零样本 SVS / SVC 歌声合成引擎 | Apache-2.0 |
| [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5) | 本地伴奏、叠奏、局部重绘与音效生成 | MIT |
| [ACE Music V1 Flash](https://github.com/ACE-Music/ACE-Music-V1-Flash) | 可选本地 HTTP ABC 乐谱成曲与视频配乐后端 | 代码 Apache-2.0 / 权重社区协议 |
| [Demucs](https://github.com/facebookresearch/demucs) | 本地人声与伴奏分轨（`htdemucs`） | MIT |
| [FluidSynth](https://github.com/FluidSynth/fluidsynth) 与 [Piper TTS](https://github.com/rhasspy/piper) | SoundFont MIDI 演奏与离线神经语音合成 | LGPL-2.1 / MIT |
| [FFmpeg](https://ffmpeg.org/) 与 [Rubber Band](https://breakfastquay.com/rubberband/) | 音频变速变调、编解码与 MV 视频封装 | LGPL / GPL |
| [Tauri v2](https://v2.tauri.app/)、[FastAPI](https://fastapi.tiangolo.com/)、[React](https://react.dev/)、[Vite](https://vite.dev/) | 桌面外壳、本地后端服务与前端工作站界面 | Apache-2.0 / MIT |

---

<div align="center">
  <a href="docs/VERIFICATION.md">质量验证方法</a> |
  <a href="docs/ARCHITECTURE.md">架构与开发指南</a> |
  <a href="KNOWN_ISSUES.md">已知问题与技术边界</a> |
  <a href="CHANGELOG.md">更新日志</a> |
  <a href="CONTRIBUTING.md">贡献指南</a> |
  <a href="LICENSE">Apache-2.0</a>
</div>
