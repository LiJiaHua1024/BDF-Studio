# 更新日志

本文件记录 **BDF Studio** 的主要版本变更。

## [0.1.3] - 2027-01-02

关窗与未保存状态保护修复、顶栏 MIDI Clock 布局修复及更新日志控件清理。

### 修复与改进

- **进行中事务的未保存状态保护**：将打开中的编辑事务（`transactionBase`）纳入桌面端 `desktopHasUnsavedChanges` 检查，在事务开始、提交与取消时同步桌面脏状态；在「保存并退出」前先提交活跃事务，避免误保存事务前的旧快照。
- **Flash 面板草稿关窗拦截**：ACE Music Flash 面板打开且存在未保存的 ABC 乐谱或歌词草稿时上报脏状态，主窗口关窗确认框会禁用「保存并退出」并提示返回面板处理或选择「不保存退出」。
- **浏览器模式离开提醒**：在非 Tauri 浏览器环境下，为主窗口和独立子窗口增加 `beforeunload` 未保存更改确认监听，保留原有音频释放监听且不影响桌面端关窗流程。
- **顶栏 MIDI Clock 按钮布局修复**：修复桌面、窄屏及缩放视口下顶部传输栏 `.midi-clock-toggle` 按钮宽度截断与元素重叠问题，并补充 1920x1080 端到端防裁切断言。
- **更新日志折叠控件与导入清理**：将 `ReleaseNotesMarkdown.tsx` 中的原生 `<details>`/`<summary>` 替换为自定义折叠按钮以满足无原生控件检查，并清理更新模块、镜像探测脚本及测试中的冗余导入。

<details>
<summary>English Summary</summary>

**BDF Studio v0.1.3** fixes unsaved-changes close guards across desktop and browser modes, resolves top-bar MIDI clock clipping, and cleans up the update release notes renderer:

- **Active Transaction Close Guard**: Includes open `transactionBase` state in `desktopHasUnsavedChanges`, syncs desktop dirty state across transaction begin/end/cancel, and commits any active transaction before reading `projectRef` on save-and-exit so the latest edits are saved instead of the pre-transaction snapshot.
- **Flash Score Draft Close Guard**: Reports open `FlashScorePanel` ABC/lyrics dirty state to the main window close guard, disabling save-and-exit while drafts remain unsaved and prompting users to return to the panel or exit without saving.
- **Browser Mode `beforeunload` Warning**: Adds separate `beforeunload` confirmation listeners in `App` and `SubWindowApp` outside Tauri when unsaved changes exist, keeping audio unload cleanup and desktop close behavior unchanged.
- **MIDI Clock Button Layout**: Overrides the fixed transport icon width for `.midi-clock-toggle` across desktop, narrow, and zoomed viewports to prevent label truncation and overlap, with a 1920x1080 E2E clipping check.
- **Update Notes Disclosure & Import Cleanup**: Replaces native `<details>`/`<summary>` in `ReleaseNotesMarkdown.tsx` with a custom disclosure button and removes unused imports in the updater module, mirror probe script, and updater tests.

</details>

## [0.1.2] - 2027-01-02

新增应用内自动更新体系，覆盖版本静默检测、镜像自动测速、多线程续传下载与无向导覆盖安装重启。

### 新增与改进

- **静默检查与左下角版本入口**：主界面底部左下角常驻低调版本号，启动延迟与每 6 小时后台静默检查更新（设置页支持开关，默认开启，30 分钟本地防抖）；发现新版本时仅亮静止青色提示点，不主动弹窗打断创作；支持「忽略此版本」与手动检查轻提示。
- **更新详情弹窗与 Markdown 日志渲染**：点击版本入口展示版本对比、安装包大小、发布日期与完整更新日志（支持多级标题、嵌套列表、代码块、表格及 `<details>` 折叠块），并在同一窗口底部原位切换下载、暂停、校验与重启状态；便携版与 `--web` 模式自动降级为外链下载。
- **动态镜像测速、多线程下载与 SHA-256 校验**：发版流水线自动生成 `latest.json` 并同步至 `release-meta` 分支，配合每日定时巡检的动态加速池 `mirrors.json`；下载前本机并发测速自动选择最快有效源，支持 4–6 线程分段下载、断点续传、磁盘空间预检与下载后强制 SHA-256 校验。
- **自动安装交接与工程恢复**：Windows 安装版支持在检查未保存更改与后台任务后，自动拉起原生 NSIS 进度安装（`/P /R /UPDATE`，跳过向导与完成页，保留原有桌面快捷方式状态），装完自动重启新版、恢复更新前打开的工程并清理旧版缓存安装包。

<details>
<summary>English Summary</summary>

**BDF Studio v0.1.2** introduces an in-app updater with background checks, mirror racing, resumable multi-part downloads, and passive Windows installer handoff:

- **Non-Intrusive Version Entry & Scheduled Checks**: Added a bottom-left version trigger with startup-delayed and 6-hour background checks (toggleable in Settings, 30-minute cooldown), a quiet update indicator dot without unsolicited modals, version skipping, and subtle up-to-date popover feedback.
- **Update Modal & Markdown Release Notes**: Displays version diff, installer size, release date, and full Markdown release notes (headings, nested lists, code blocks, tables, and `<details>` blocks) with in-place download, pause, verify, and restart transitions; portable and `--web` modes link to the release page.
- **Dynamic Mirror Racing, Multi-Part Download & SHA-256**: Publishes `latest.json` to releases and `release-meta` alongside daily mirror health checks (`mirrors.json`); races candidate mirrors locally before running 4–6 thread HTTP Range downloads with persisted resume state, disk space preflight, and mandatory SHA-256 verification.
- **Installer Handoff & Recovery**: Guards unsaved projects and active jobs before launching the verified Windows NSIS installer with `/P /R /UPDATE` (passive progress bar, preserves shortcut choices, auto-relaunch), reopens the previous project on startup, and cleans up obsolete cached installers.

</details>

## [0.1.1] - 2027-01-02

面向 `v0.1.0` 发布后首轮实机反馈的界面修复与交互打磨版本。

### 修复与改进

- **工程库菜单与收藏高亮**：修复工程行 `...` 更多操作菜单缺少浮层样式导致挤扁卡片的问题，支持最底行视口防裁切与 `Esc` 逐层关闭，并修复收藏星标高亮状态。
- **全局轨主音与调式选择器**：放开全部 12 种调式并补齐中文译名（修复打开五声音阶等工程时裸露 `minor_pentatonic` 原始键值的问题），同时为主音下拉框保留充足宽度，避免 `A` / `C#` 等音名被裁切。
- **示例工程与多轨模板入口统一**：工程库「模板」页常驻展示 4 套内置原创多轨模板，点击「打开示例工程」直接切换到模板页自主选择；首次欢迎引导卡移除重复按钮；内置模板的轨道名与片段名按当前中/英文界面纯化，不再中英混写截断。
- **新建与切换工程防连点、防串台**：为新建、复制与切换工程增加单飞互斥与防误双击冷却，修复快速连点生成多余空工程或交替切换串台的问题；当前已是空白默认工程时再点新建给出轻量提示，重名未命名工程自动递增编号。
- **启动画面、后端日志与界面细节**：清理启动 Splash 副标题与日志按钮冗余文案并修复英文日志硬拆词；后端启动/关闭钩子迁移至 FastAPI 标准 `lifespan` 消除启动弃用警告；优化 `/api/health` 冷探测避免阻塞启动；全仓清理中文界面残余中点分隔符并加入自动化防回退检查。

<details>
<summary>English Summary</summary>

**BDF Studio v0.1.1** is a focused polish and bugfix release following `v0.1.0`:

- **Project Library Menu & Pinning**: Fixed missing popover styles on the project row overflow menu (`...`) with viewport-safe bottom-row positioning and layered `Escape` dismissal, and restored starred highlight styling.
- **Global Key & Scale Selectors**: Exposed all 12 localized scales (fixing raw `minor_pentatonic` fallback) and prevented narrow-header clipping on key root labels (`A`, `C#`, etc.).
- **Starter Templates & Demo Flow**: Surfaced all 4 built-in multi-track starter templates permanently in the Project Library Templates tab, routed "Open Studio Demo" to that selector, removed the duplicate button from the first-run welcome card, and localized template track/clip names purely per UI language.
- **Project Creation & Switching Stability**: Added single-flight locking, rapid-click cooldown, blank-project no-op feedback, auto-numbered untitled names, and save/SSE race protection.
- **Splash, Backend Lifespan & Copy Polish**: Cleaned Splash copy and log word-wrapping, migrated FastAPI `@app.on_event` hooks to `lifespan`, added bounded non-blocking VRAM probing on `/api/health`, cleaned middle-dot separators across Chinese UI copy with a regression test, and upgraded GitHub Actions to native Node.js 24 action majors.

</details>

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
