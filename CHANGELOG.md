# 更新日志

本文件记录 **BDF Studio** 的主要版本变更。

## [0.3.0] - 2027-01-02

新增独立持久化 AI 引擎环境与自定义存储目录、渐进式 MCP 网关与层级化 CLI、统一音乐单位解析换算，并消除 Windows 安装程序在覆盖升级期间的界面卡顿。

### 新增与改进

- **独立持久化 AI 引擎环境与自定义存储目录**：新增独立持久化 Python 引擎环境管理、兼容清单追踪与可配置的 AI 存储目录，并在「工作室 → 环境」提供存储路径管理控件；远程模式下自动隐藏宿主机敏感路径并加锁防止并发安装冲突；Windows 覆盖升级时保留已安装的 AI 引擎环境与模型，卸载时提供按需清理选项。
- **DiffSinger 推理隔离与多引擎统一路由**：将 DiffSinger CUDA/ROCm ONNX 推理迁入独立常驻工作进程，接入显存调度、标准输出协议隔离、进程内环境探测缓存与非阻塞状态上报；SoulX-Singer、ACE-Step、Demucs、faster-whisper 与中文 Piper 合成统一路由至隔离引擎环境，并在存储目录调整后实时刷新路径。
- **渐进式 MCP 网关与层级化 CLI**：默认 MCP 工具面收口为 `bdf_help`、`bdf_call`、`musical_convert` 三个入口工具，支持声明式多步 `steps` 流水线、递归 `select` 字段裁剪、自纠偏参数校验提示与 `--legacy-tools` 兼容模式；内置覆盖全部注册操作的双语 12 域工具目录，新增与之共享目录和单位转换器的层级化 CLI，并保持原有扁平 `bdf-tool` 命令兼容。
- **统一音乐单位解析与换算**：新增 `musical_units` 音乐单位解析、换算与响应标注模块，支持从 1 开始的 `bar:beat`、音符时值、科学音高、和弦记号、顺序休止、片段局部坐标，以及变拍号和变速曲线下的精确时间计算。
- **消除 Inno Setup 升级界面卡顿**：将 `stop-processes.ps1` 前置至固实压缩第 0 块并对 `bdf-studio.exe` 设置 `solidbreak`，避免安装启动前整包解压丢弃；将阻塞式 `[InstallDelete]` 替换为同卷原子重命名加消息泵异步删除（带重解析点跳过与失败回滚）；无运行中进程时跳过 PowerShell 启动，交互安装改用带 Windows 消息泵的异步 `ShellExecuteExW` 等待并复用单次 `Win32_Process` 快照。

<details>
<summary>English Summary</summary>

**BDF Studio v0.3.0** introduces a persistent isolated AI engine environment with custom storage, a progressive-disclosure MCP gateway and hierarchical CLI with unified musical units, and non-blocking Inno Setup upgrades:

- **Persistent Isolated AI Engine Environment & Custom Storage**: Adds an isolated persistent Python environment with manifest compatibility tracking, configurable AI storage folders under System Diagnostics, remote-mode path redaction, and install-concurrency guards; preserves persistent AI directories across Windows installer upgrades with optional cleanup on uninstall.
- **Isolated DiffSinger Worker & Unified Engine Routing**: Moves DiffSinger CUDA/ROCm ONNX inference into a dedicated warm worker with VRAM coordination, stdout protocol isolation, cached in-process environment probes, and non-blocking status reporting; routes SoulX-Singer, ACE-Step, Demucs, faster-whisper, and Chinese Piper synthesis through the isolated engine environment with live path refreshes.
- **Progressive-Disclosure MCP Gateway & Hierarchical CLI**: Replaces the default flat MCP tool list with `bdf_help`, `bdf_call`, and `musical_convert`, adding declarative multi-step `steps` pipelines, recursive `select` field projection, self-healing validation hints, `--legacy-tools` compatibility, a bilingual 12-domain tool catalog, and a matching hierarchical CLI alongside legacy `bdf-tool` commands.
- **Unified Musical-Unit Parsing & Conversion**: Adds `musical_units` parsing, conversion, and response annotation covering 1-based `bar:beat`, note durations, scientific pitches, chord symbols, sequential rests, clip-local coordinates, and exact variable-meter/tempo-ramp math.
- **Non-Blocking Inno Setup Upgrades**: Moves `stop-processes.ps1` to solid chunk 0 with `solidbreak` on `bdf-studio.exe`, replaces blocking `[InstallDelete]` with atomic same-volume rename and message-pumping post-install deletion (skipping reparse points with rollback support), skips PowerShell when no matching processes are running, and waits asynchronously via `ShellExecuteExW` with a single-snapshot process lookup.

</details>

## [0.2.1] - 2027-01-02

修复应用内自动更新在开始下载后弹窗变空的回归缺陷，并改进设置页更新交互、左下角状态定位、下载续传可靠性与桌面安装退出时序。

### 修复与改进

- **修复应用内更新 SSE 推送解包缺陷**：主界面与设置页订阅 `system_update` 事件流时正确解包 `payload` 并校验状态字段，修复选源结束后更新弹窗版本号、更新日志与操作按钮丢失及左下角版本入口消失的问题；同步补齐断线重连状态恢复与国内镜像偏好键名一致性。
- **改进设置页更新卡片与左下角锚定布局**：发现新版本后将右侧主操作按钮直接切换为「立即更新」（下载中显示进度与「查看进度」，就绪态显示「立即重启并安装」），并保留轻量重查图标按钮；修复打开右侧检查器抽屉及窄屏/缩放视口下左下角版本与进度指示器偏移到中间 Dock 栏且提示气泡被裁切的问题。
- **加固更新安装守卫与错误反馈**：未保存更改与后台任务同时存在时，点击「保存并更新」保存完成后会继续进入后台任务中断确认，并拦截 Flash 未保存草稿与子窗口未保存更改；守卫确认失败与下载请求失败独立显示具体错误，避免静默停滞或误报安装器启动失败。
- **加固下载测速、续传与校验链路**：修复 GitHub API 304 ETag 缓存丢失 `SHA256SUMS.txt` 的问题；强制执行缓存与安装前 SHA-256 校验，离线检查失败时保留已下载就绪的安装包，新版本元数据不再误删旧版本缓存；加固探测超时容错、逐跳 HTTPS 重定向校验、`Content-Range` 偏移校验、写入刷盘与单线程降级，并区分磁盘 IO 错误与网络中断。
- **修复桌面安装交接与升级清理脚本**：`desktop_launch_update_installer` 改为在停止内嵌 Python 侧车后再释放单实例锁，避免退出窗口期内并发启动冲突；修复 `stop-processes.ps1` 在旧主进程尚未完全退出时跳过父进程 `bdf-studio.exe` 的问题，并在旧版 NSIS 被动迁移路径的 `wpPreparing` 阶段保留原有桌面快捷方式状态。

<details>
<summary>English Summary</summary>

**BDF Studio v0.2.1** fixes the blank update dialog regression triggered after source selection and hardens the in-app updater UI, downloader reliability, and desktop installer handoff:

- **SSE `system_update` Envelope Unwrapping**: Properly unwraps `EventBus` `{type, time, payload}` envelopes in both the main shell and Setup panel, preventing update state corruption (`v → ` empty dialog and disappearing version trigger) when download progress events arrive; adds reconnect resync and unifies the China mirror storage key.
- **Setup Update Card & Bottom-Left Anchor Layout**: Replaces the primary "Check again" button with direct state actions ("Update now", "View progress", "Restart and install") while keeping a compact recheck icon button; keeps the bottom-left version/progress trigger anchored at the bottom-left edge when the right inspector drawer is open or in narrow/zoomed viewports without clipping popovers.
- **Install Guard & Error Handling**: Preserves the active background-task confirmation after saving unsaved edits, checks Flash drafts and dirty subwindows before restarting, surfaces guard and download-start errors without mislabeling them as installer launch failures, and clears stale reopen-project state if launching the installer fails.
- **Downloader, Mirror Racing & Checksum Hardening**: Preserves `SHA256SUMS.txt` across GitHub API 304 ETag hits, requires non-empty SHA-256 verification before promoting or launching cached installers, preserves ready installers across offline check failures, prevents newer release metadata from deleting older cached installers, and hardens mirror race timeouts, manual HTTPS redirect validation, `Content-Range` offset checks, disk flush ordering, single-stream fallback, and disk I/O error classification.
- **Desktop Handoff & Installer Cleanup**: Releases the single-instance lock only after stopping the Python sidecar during update restarts, updates `stop-processes.ps1` so an exiting parent `bdf-studio.exe` is not skipped, and preserves desktop shortcut preferences during legacy NSIS passive updates.

</details>

## [0.2.0] - 2027-01-02

Windows 安装程序迁移至 Inno Setup 7，并新增 Windows AMD 显卡识别、开箱 DirectML 加速与实验性 AMD ROCm 7.2.1 一键配置。

### 新增与改进

- **Windows 安装包迁移至 Inno Setup 7**：将桌面安装程序由旧版 NSIS 切换为 Inno Setup 7（`BDFStudio-Setup-x64.exe`），提供现代 Windows 11 动态浅色/深色向导与简体中文/英文界面，保持单用户免提权安装。
- **更安全的覆盖升级、卸载与旧版 NSIS 原地迁移**：升级与卸载时自动停止运行中的桌面端与内嵌 Python 侧车进程，仅清理 `resources\runtime` 运行时目录并保留同目录用户附加文件，卸载时自动备份并恢复 `.ustx` / `.svp` / `.bdfproj` 的第三方关联；旧版 `v0.1.0` 至 `v0.1.3` 客户端通过应用内更新传入 `/P /UPDATE` 时，由 Inno Setup 在进程内以无向导进度模式完成原地迁移、清理旧版卸载项并保留原有的桌面快捷方式状态。
- **Windows AMD GPU 检测与开箱 DirectML 加速**：新增原生 Windows DXGI 显卡与显存枚举及 AMD Adrenalin 驱动版本检测，接入诊断面板与 `VRAMManager` 显存调度；Windows 安装包内置 `onnxruntime-directml`，使 DiffSinger ONNX 在 AMD、Intel 及非 CUDA 显卡上开箱启用 DirectX 12 加速（自动过滤 WARP 等软件适配器，遇单模型驱动异常时按模型回退 CPU）。
- **实验性 AMD ROCm 7.2.1 Windows PyTorch 安装与自检工具**：在「工作室 → 环境」中识别官方 ROCm 7.2.1 Windows 支持矩阵内的 Radeon RX 9000、主流 RX 7000 及 Ryzen AI Max / 300 核显，提供依赖一键配置、Adrenalin 26.2.2 最低驱动版本检查与官方驱动入口、MIOpen 快速内核选择及 Windows `torch.distributed` 兼容垫片，并对老旧显卡隐藏不支持的重型 PyTorch 模型安装项；同步新增独立免配置自检脚本 `scripts/bdf_amd_selfcheck.bat`。

<details>
<summary>English Summary</summary>

**BDF Studio v0.2.0** migrates the Windows desktop installer from NSIS to Inno Setup 7 and adds Windows AMD GPU detection, out-of-the-box DirectML acceleration, and experimental AMD ROCm 7.2.1 bootstrap support:

- **Inno Setup 7 Windows Installer**: Replaces Tauri's legacy NSIS bundle with a per-user Inno Setup 7 installer (`BDFStudio-Setup-x64.exe`) featuring modern dynamic Windows 11 light/dark styling and Simplified Chinese / English UI.
- **Safer Upgrades, Uninstall & Legacy NSIS Migration**: Stops running app and bundled Python sidecar processes before overwrite-upgrade or uninstall, cleans only `resources\runtime` while preserving user side-files, and backs up/restores third-party `.ustx` / `.svp` / `.bdfproj` associations on uninstall. Legacy `v0.1.0`–`v0.1.3` NSIS clients passing `/P /UPDATE` migrate in-place inside the Inno Setup wizard while removing legacy NSIS entries and preserving desktop shortcut preferences.
- **Windows AMD GPU Detection & Bundled DirectML**: Adds native Windows DXGI adapter/VRAM enumeration and AMD Adrenalin driver probing wired into runtime diagnostics and `VRAMManager`. The Windows installer now bundles `onnxruntime-directml` so DiffSinger ONNX uses DirectX 12 acceleration out of the box on AMD, Intel, and non-CUDA GPUs, skipping software adapters and falling back per-model to CPU on driver errors.
- **Experimental AMD ROCm 7.2.1 Bootstrap & Self-Check**: Adds official AMD ROCm 7.2.1 Windows PyTorch bootstrap support for supported Radeon RX 9000, select RX 7000, and Ryzen AI Max / 300 GPUs (Windows 11, Adrenalin 26.2.2+), including MIOpen fast kernel selection, a Windows `torch.distributed` shim for ACE-Step/SoulX workers, driver gating with official download links, legacy GPU hiding for unsupported heavy PyTorch models, and the standalone `scripts/bdf_amd_selfcheck.bat` diagnostic script.

</details>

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
