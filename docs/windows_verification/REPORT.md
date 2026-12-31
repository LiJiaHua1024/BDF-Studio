# BDF Studio Windows 10/11 真机深度验证报告

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

基准：`origin/main` `c254b7423e62f046b1bd02187c8f1ae1984a21d5`（`c254b74`），工作分支 `feat/windows-and-studio-demo-v2`。
宿主机：Windows Server 2022 Standard (Build 20348, NT 10.0)，PowerShell 5.1，Python 3.13.12，Node v24.22.2 / npm 11.19.1，FFmpeg 9.0.2（rubberband/libass/drawtext/loudnorm 可用），NVIDIA Tesla T4（驱动 596.86，CUDA 13.2，15GB VRAM）。宿主机已本会话创建 24GB 页面文件以消除 Windows commit-limit 假 OOM。

## 本轮验证结论（c254b74）

| 阶段 | 内容 | 结果 |
|------|------|------|
| 前端 | `npm ci`、`npm run build` | PASS（生产 bundle 0 错误；最终 `index-C5IAryqO.css` 209.60 kB、`index-1j1J-m1z.js` 1,026.00 kB） |
| 启动脚本 | `start.ps1` / `start.bat` 冷启动与热启动 | PASS（四次 `/api/health` 均 OK，退出后零残留 `bdf_studio.server.app` Python 进程） |
| 指定测试矩阵 | 用户指定 11 个 pytest 文件（fixture orchestration） | PASS，`156 passed in 207.16s` |
| Studio Demo API | `POST /api/projects/studio-demo` | PASS，HTTP 200，6 个 vocal clips，105 个 notes，自动绑定 `premade-soulx-demo-zh` |
| 浏览器 UI | Edge/Chrome 工作台中文与英文、`Pitch control` | PASS（Auto→Melody 持久化、Undo→Auto、改 Score 后刷新仍持久化；中文显示 `音高控制`） |
| 中文/空格路径导出 | `export/wav`、`export/mp3`、`export/mp4` | PASS（HTTP 200；WAV 22,418,846 bytes，MP3 3,116,204 bytes，MP4 6,970,368 bytes；中文歌词抽帧目检无豆腐块/乱码） |
| 真 GPU Studio Demo | `python scripts/render_gpu_studio_demo.py`（未设置 fixture） | PASS，`ok=true`、`failures=[]`；详见 `docs/gpu_studio_demo/REPORT.md` |

## 本轮修复的缺陷与验收质量问题

1. **Chocolatey 安装的 FluidSynth 在 Windows 上无法被 ctypes 发现**：Chocolatey 只把 shim 放进 `PATH`（`C:\ProgramData\chocolatey\bin\fluidsynth.exe`），真实 `libfluidsynth-3.dll` 位于 `C:\tools\fluidsynth\bin`，因此 `ctypes.util.find_library()` 与 DLL 名回退全部失败；Runtime Diagnostics 会误判 GM 后端缺失并退化为 preview synth。修复：`bdf_studio/engines/fluidsynth.py` 新增 `BDF_STUDIO_FLUIDSYNTH_DLL` 显式覆盖，并直接探测 Chocolatey 与常见 Program Files 安装布局。测试：`tests/test_fluidsynth_engine.py::test_windows_fluidsynth_candidates_include_chocolatey_dll_layout`，真机 `fluidsynth_status()` 实测 `available=True, version=2.4.7` 且发现 `FluidR3_GM.sf2`。
2. **ACE-Step source-tree 引导漏装推理依赖**：上游 `pyproject.toml` 声明但 `requirements.txt` 漏掉 `diskcache`、`pytorch-wavelets`、`pywavelets`；BDF Studio 不安装受 `Python<3.13` 限制的上游包，而是直接运行 source-tree CLI，导致 Runtime Diagnostics 的 `acestep_15` 为 partial。修复：`scripts/bootstrap_models.py` 在 ACE requirements 后显式安装这些推理依赖，并抽出可测试的 `pip_install_packages()`。测试：`tests/test_bootstrap_hardware_requirements.py::test_pip_install_packages_preserves_mirror_and_package_order`。
3. **GPU Studio Demo 验收脚本的 fixture 拦截是死代码**：脚本先 `pop()` 再检查 `BDF_STUDIO_CI_SYNTH_FIXTURE`，即使外部环境误设为 `1` 也不会报错。修复：`scripts/render_gpu_studio_demo.py::reject_fixture_mode()` 先读取再清除，并用 `tests/test_gpu_acceptance_contract.py::test_studio_demo_renderer_rejects_fixture_before_clearing` 固化。
4. **ACE-Step 伴奏在段落边界产生过硬打击瞬态**：首轮真实 GPU 渲染的其他门禁已通过，但 master 在 `40s/52s/64s` 附近出现刷鼓/镲片类大斜率瞬态，`worst_max_sample_step=0.318272`，超过 `<0.22` 接缝门禁。修复：`STUDIO_DEMO_BGM_CAPTION` 明确要求柔和圆润刷鼓攻击并避免四小节段落边界硬重拍军鼓/镲片瞬态；`tests/test_studio_demo_project.py::test_studio_demo_bgm_prompt_constrains_boundary_percussion` 固化。第二轮完全 fresh render（6 段 SVS `0 cache reuse(s)`）后门禁降为 `0.150831` 并全绿。
5. **全仓 lint 门禁与 CI 覆盖不一致**：`c254b74` 基线直接运行用户要求的 `ruff check bdf_studio scripts tests` 失败（大量既有测试风格/导入/盲异常问题），而 CI 只检查窄子集。本轮对测试与脚本做机械 lint 清理，将 `B017` 盲异常收窄到 pydantic `ValidationError`、修复 Playwright console handler 闭包绑定，并把 CI lint 扩大为同一个全仓命令；最终全仓 ruff 通过。

## 本轮关键实测记录

### 启动脚本与进程清理

临时验证 harness 按真实命令分别冷/热启动 `start.ps1` 与 `start.bat`：

- `ps1-cold`：健康检查 18.63s 后 OK，总耗时 23.46s，taskkill 进程树后 `residual_server_processes=[]`。
- `ps1-hot`：健康检查 16.05s 后 OK，总耗时 16.29s，零残留。
- `bat-cold`：健康检查 30.11s 后 OK，总耗时 30.38s，零残留。
- `bat-hot`：健康检查 7.60s 后 OK，总耗时 7.84s，零残留。

启动日志包含 FastAPI lifespan deprecation warning，但不影响启动、健康检查或退出清理。

### Studio Demo API 与浏览器 UI

真实 uvicorn 服务下创建工程返回：

- 标题：`BDF Studio Studio Demo：晚风与星海`
- vocal clips：`Verse 1A`、`Verse 1B`、`Pre-Chorus`、`Chorus 1`、`Chorus 2`、`Outro`
- notes：105
- voice：`premade-soulx-demo-zh`

浏览器以可见控件完成以下操作，API 只读校验持久化：

1. 英文 UI 显示 `Pitch control`，选项为 `Auto / Score / Melody`。
2. `Auto → Melody` 后服务端 `tracks[0].vocal_control_mode == "melody"`。
3. 点击 Undo 后 UI 与服务端均回到 `"auto"`。
4. 改为 `Score` 并刷新页面后，UI 与服务端仍为 `"score"`。
5. 中文 UI 显示 `音高控制` 与本地化选项，刷新后控制台无应用错误。

### 中文/空格路径导出

服务数据目录与下载目录均包含中文和空格（例如 `C:\Users\Administrator\AppData\Local\Temp\BDF Studio export 抽帧 中文`）。在 fixture orchestration 模式下先完成 6 段 clip-local 人声编排渲染，再实测：

- `GET /api/projects/{id}/export/wav`：HTTP 200，`audio/wav`，22,418,846 bytes。
- `GET /api/projects/{id}/export/mp3`：HTTP 200，`audio/mpeg`，3,116,204 bytes。
- `GET /api/projects/{id}/export/mp4`：HTTP 200，`video/mp4`，6,970,368 bytes。
- MP4 抽帧目检：标题 `BDF Studio Studio Demo：晚风与星海` 与歌词 `晚风轻轻吹过窗台-` 均正确渲染，无豆腐块/乱码；中文 Content-Disposition 使用 UTF-8 filename 编码。

## 上一轮 d5f55a9 已固化修复（仍然有效）

上一轮 Windows 验证已修复并仍被本轮回归覆盖：PowerShell 5.1 原生 stderr 探测终止、base dependencies 缺 scipy/numba、FFmpeg filtergraph 撇号转义、Windows 原子保存 vs 并发读者、MIDI-DDSP 脚本执行不可移植、测试 Linux 硬编码、Windows CUDA torch 钉版、py3.13 上游 pins 调整、MSVC vcvarsall 注入、平台盲区测试契约。详细历史记录见 git 历史中的前一版本报告；本轮未重复列出所有证据文件。

## 兼容性保证

本轮 FluidSynth 修复只增加 Windows 候选路径与显式环境变量，不改变 Linux/macOS 的 `ctypes.util.find_library("fluidsynth")` 行为；SoundFont 搜索仍优先 `BDF_STUDIO_FLUIDSYNTH_SF2`，之后才是平台默认路径。fixture 拦截、lint 清理、ACE 依赖引导与 Studio Demo prompt 均为跨平台改动，并已由本地 pytest/compileall/ruff 与 CI 全仓 lint 门禁覆盖。
