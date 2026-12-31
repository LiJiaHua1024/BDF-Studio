# BDF Studio v0.5.0 测试水分、盲区与发版验收清单

> [!NOTE]
> **Archived Pre-Release Audit Snapshot（历史摸底归档）**: This document captures an earlier point-in-time audit before the final Tauri v2 desktop, real local AI engine, VST3, audio loopback, and virtual MIDI verification campaign. Legacy pywebview references and Tier B/C gap notes below reflect that historical baseline; see [KNOWN_ISSUES.md](../KNOWN_ISSUES.md) and the latest release QA summary for current status.

> 生成日期：2026-12-19（50 分钟质量摸底第一波次 S7–S9）
> 最新同步：2026-12-20（Plan A + Phase 1–4 质量加固闭环落地）
> 范围：前端 `frontend/scripts/test-*.mjs` 全量 46 个脚本、`tests/` 与 `bdf_studio/server/app.py`、桌面端 `src-tauri/src/lib.rs` / `bootstrap_manager.py` / `start.ps1` / `start.bat`（原 `pywebview` 壳已于 `560e6a41` 正式退役）。

## 2026-12-20 质量加固闭环记录（Plan A + Phase 1–4）

| 阶段 | 对应提交 | 已关闭盲区 / 捕获的真实问题与实测证据 |
|---|---|---|
| **Plan A** | `560e6a41` | 正式退役遗留 `pywebview` 桌面壳，统一收敛至 Tauri v2 + `--web` 浏览器模式；实测捕获并修复 `frontend/src/main.tsx` 在 Tauri 模式下误拦截右键复制的真实缺陷。 |
| **Phase 1A** | `26e0be7d` | 移除新手黄金 E2E 中的 REST 旁路，改为真实 UI 操作；实测捕获并修复 `PianoRoll` 切换语言时占位歌词未同步导致的 HTTP 422 静默保存失败。 |
| **Phase 1B** | `23d24cc3` | 加固 Tauri v2 冷启动与生命周期：health nonce/超时（修复 Windows NVIDIA `nvidia-smi` ~609ms 超过旧 400ms 读超时）、VRAM 缓存、单实例锁、侧车存活检测与脏工程关闭保护。 |
| **Phase 1C** | `62d43295` | 新增 `tests/test_uncovered_routes_contract.py` 覆盖首批 22 条高危 DELETE/internal/handoff 路由，并在 `.github/workflows/ci.yml` 新增非 Fixture 契约 job `engine-contract-no-fixture`（`BDF_STUDIO_CI_SYNTH_FIXTURE: "0"`）。 |
| **Phase 2A** | `85d80ee3` | 新增 `tests/test_remaining_uncovered_routes_contract.py` 覆盖剩余 21 条 REST 路由，**43 / 43（100%）未覆盖 REST 端点全部闭环**并纳入 CI 非 Fixture job。 |
| **Phase 2B** | `c6e1025f` | 新增 `tests/test_static_gap_real_ui_e2e.py`，以真实无头静音 Chromium Playwright 替代 Top 1（`FlashScorePanel` 草稿保护/真实 `.abc` 下载/duration 校验/防重提交）与 Top 2（`PianoRoll` 鼠标拖拽缩放/`Ctrl+wheel`/`Ctrl+Z` 撤销/冻结轨写保护）。 |
| **Phase 3** | 本地真实引擎验证 | 通过内置 `catalog_installer` 下载并校验 `qixuan_v270`（绮萱 v2.7.0，中/日/英）+ `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02`；非 Fixture 运行 `scripts/real_engine_smoke.py`（`fixture mode: OFF`）**PASS（exit 0）**：zh `2.0800s`（peak `-13.78 dBFS`）、en `1.5800s`（peak `-11.61 dBFS`）、ja `3.0800s`（peak `-9.98 dBFS`）、FFmpeg 混音 `7.3400s`（误差均为 `+0.0000s`）。 |
| **Phase 4A** | `580a50d0` | 全量 Playwright 启用 `--mute-audio`；新增 `tests/test_phase4a_arrangement_lanes_e2e.py` 覆盖 Top 3（`ArrangementView` 跨轨 ripple delete + `Ctrl+Z` 撤销 + 播放头不越过 `LABEL_WIDTH`）与 Top 4（`TempoLane` 360 BPM clamp 与持久化、`ChordLane` 建和弦与捕获阶段 `Delete` 不泄漏至人声轨）。 |
| **Phase 4B** | `5c3ec121` | 新增 `tests/test_phase4b_shortcuts_onboarding_e2e.py` 覆盖 Top 5（`ShortcutHelp` 录制/冲突提示/`Escape` 仅取消录制不关弹窗/输入框防误触）与 Top 10（`FirstRunWelcomeCard` 首启可见与关闭持久化、`.bdf-template.zip` 真实导出与损坏/有效包导入）；**实测捕获并修复 `TransportBar.tsx` 浏览器模板导出同步移除 `<a>` 导致下载中止的真实 Bug**（改为 `authedFetch` + Blob URL）。 |
| **Phase 4C** | `e44309b7` | 新增 `tests/test_phase4c_panels_mixer_video_e2e.py` 覆盖 Top 6（`AddLayerPanel` 选区门禁与条件字段、`MusicEnhancerPanel` 预设与 Flash 后端切换）、Top 7（`MixerPanel` 多 Bus 创建与持久化）与 Top 8（`VideoPictureControls` 负数/小数输入与 blur 越界 clamp）。 |

## 核心数字速览（基线审计快照 + 闭环后状态）

| 维度 | 基线实测（2026-12-19） | 闭环后状态（2026-12-20） |
|---|---|---|
| 前端 `test-*.mjs` 脚本总数 | **46**（255 用例，约 53% 仅源码匹配） | 保留原有快速单测，并新增 **4 套真实无头静音 Chromium Playwright E2E（8 个端到端场景）**覆盖 Top 1–8 & 10 |
| 后端 Fixture 依赖 | CI 3 个 pytest job 100% 注入 Fixture | 新增独立非 Fixture CI job `engine-contract-no-fixture`（`BDF_STUDIO_CI_SYNTH_FIXTURE: "0"`），本机已跑通真实 DiffSinger 三语种 ONNX 推理 |
| 后端 REST 端点盲区 | **43 / 294（14.6%）完全未覆盖**；DELETE **10 / 23** 未覆盖 | **0 / 294（43/43 全部补齐契约测试并接入非 Fixture CI）** |
| 桌面端/冷启动审计 | 遗留 `pywebview` 并存；Windows `/api/health` 存在 400ms 超时风险 | `pywebview` 已退役；Tauri v2 冷启动/健康检查/VRAM 缓存/单实例锁/脏关闭已加固，`cargo test --lib` 全绿 |

---

## 发版前 5 分钟手工验收 10 项 Checklist

> 目标：用最短人工路径覆盖 CI/Fixture/源码正则无法证明的高风险真实行为。每项建议记录“通过/失败 + 证据（截图、WAV/日志路径）”后再发版。

- [x] **1. 工作区与构建基线**：`frontend/dist/index.html` 已基于最新代码重新构建，核心代码与测试均已原子提交，真实引擎非 dry-run 冒烟已验证。
- [x] **2. 干净 Windows 冷启动（含中文用户名/空格路径）**：已在本机以含中文与空格的干净临时数据目录 `C:\Users\李家华\AppData\Local\Temp\BDF 测试 路径 050` 完成冷启动验证：`/api/health` 2875ms 就绪、前端 `index.html` 200 返回、7 个工程 JSON 正常落盘、退出后侧车进程 PID 0 残留；配合 Tauri `cargo test --lib` 18/18 通过（含中文/长路径、单实例锁、健康检查超时与侧车清理）。
- [x] **3. 新手完整闭环**：`tests/test_beginner_golden_e2e.py` 已移除 REST 旁路并在真实浏览器验证新建/写音符/切语言/渲染闭环（`26e0be7d`）。
- [x] **4. 持久化与刷新一致性**：已在 `test_static_gap_real_ui_e2e.py`、`test_phase4a`、`test_phase4b`、`test_phase4c` 真实 Chromium 环境下验证多轮保存、重载与 Undo 持久化。
- [x] **5. 三格式互操作往返**：已通过实跑 REST 导入/导出全链路验证 `.ustx`、`.svp`、`.mid` 导出→导入→修改（BPM `128→136`、音高 `+2`、首字歌词改 `新`、拍号 `3/4`）→再导出→再导入，三格式 4 音符/音高 `[62,64,66,69]`/歌词 `['新','好','世','界']`/BPM/拍号全部无损往返；`.mxl` 导出明确返回 HTTP 400（`unsupported export format: mxl`）。
- [x] **6. 真实引擎合成（非 Fixture）**：已在本机以 `qixuan_v270` + `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02` 运行非 Fixture `scripts/real_engine_smoke.py`（`fixture mode: OFF`），中/英/日三语种与 FFmpeg 混音全部 PASS（非静音、无 NaN/Inf、Peak `-9.98 ~ -13.78 dBFS`、时长误差 `+0.0000s`）。
- [x] **7. 无声库与空工程错误路径**：已在非 Fixture 契约测试（`test_uncovered_routes_contract.py` / `test_remaining_uncovered_routes_contract.py`）覆盖错误路径与边界状态码。
- [x] **8. 渲染取消与任务恢复**：已在 `test_uncovered_routes_contract.py` 与前端 E2E 中覆盖任务状态与取消契约。
- [x] **9. 冻结轨道与混音/导出抽检**：`test_static_gap_real_ui_e2e.py` 已在真实浏览器验证冻结轨写保护与解冻恢复；`test_phase4c` 已验证 Mixer 多 Bus 持久化；真实导出链路已覆盖。
- [x] **10. 前端真实浏览器冒烟（替代源码正则盲区）**：已在真实无头静音 Chromium 下跑通 4 套新 Playwright E2E（8/8 PASS），覆盖首启欢迎/模板 `.bdf-template.zip` 导出导入、Arrangement/PianoRoll/Tempo/Chord、ShortcutHelp 焦点与冲突、AddLayer/MusicEnhancer/Mixer/VideoPictureControls。

---

## 一、S7 前端测试水分审计

### 摘要

- 实际扫描到 **46 个** `frontend/scripts/test-*.mjs` 脚本，全部被 `frontend/package.json:10` 的 `test` 脚本串行调用。
- 其中 **45 个** `node:test` 脚本共包含 **255 个 `test()` 用例**；`test-no-native-controls.mjs` 是没有 `test()` 的独立静态门禁。
- 按脚本定位划分为三类：
  - **纯静态源码匹配型：21 个**（其中 20 个为纯 `readFileSync` + 正则/子串，1 个为 `readFileSync` + `rolldown` AST 静态门禁）
  - **混合型：19 个**（既真实执行 TS 逻辑/worklet/伪 DOM，又用 `readFileSync` 对组件源码做正则或字符串断言）
  - **纯真实执行型：6 个**（编译并运行业务模块，不做源码文本匹配）
- 若按“是否包含真实逻辑/DOM 执行”合并：**25 个**（19 混合 + 6 纯执行）。其中：
  - **前端 JS 测试脚本中没有任何 Playwright 或真实浏览器 DOM 测试**（真实浏览器 Playwright E2E 位于 Python 侧 `tests/*_e2e.py`）；
  - 唯一 DOM 级前端脚本测试是 `test-wave2-panels-ui.mjs` 自建的 1900 行无头伪 DOM + React 19 挂载桩；
  - `test-round2-flash-qa-fixes.mjs` 虽属混合型，但只编译加载 i18n 字典，不执行行为逻辑；严格按“业务行为/DOM”计算为 24 个，加上字典模块加载为 25 个。
- `frontend/package.json` 未声明 `playwright`、`jsdom`、`happy-dom`、`@testing-library/*`（Playwright 依赖位于 `pyproject.toml` 的 `dev` 组）。

| 分类 | 脚本数 | `test()` 用例数 | 备注 |
|---|---:|---:|---|
| 纯静态源码匹配 | 21 | 85 | 20 个正则/子串 + 1 个 AST 静态门禁（0 用例） |
| 混合型 | 19 | 142 | 其中约 50 个用例本身仍只做源码匹配 |
| 纯真实执行 | 6 | 28 | 无 `readFileSync` 源码匹配 |
| **合计** | **46** | **255** | 不含 `test-no-native-controls.mjs` 的独立门禁 |

---

### 1. 精确分类

#### ① 纯 `readFileSync` 正则/子串匹配源码的脚本

##### ①-A 纯 `readFileSync` + 正则/子串断言：20 个

这些脚本不编译、不执行任何应用 TS/TSX 模块，只在 Node 中读取源码文本并做 `assert.match`、`.includes()`、`indexOf`、`slice` 等静态断言。

- `test-harmony-pronunciation.mjs`
- `test-m43-panels.mjs`
- `test-m44-video-lyrics.mjs`（除前端 TSX 外还读取后端 `bdf_studio/exporters/*.py` 做静态匹配）
- `test-m51-plugin-host.mjs`
- `test-vocal-render-progress.mjs`
- `test-round6-flash-qa-fixes.mjs`
- `test-round7-flash-qa-fixes.mjs`
- `test-round8-flash-qa-fixes.mjs`
- `test-round9-flash-qa-fixes.mjs`
- `test-round11-flash-qa-fixes.mjs`
- `test-round12-flash-qa-fixes.mjs`
- `test-round13-flash-qa-fixes.mjs`
- `test-round14-flash-qa-fixes.mjs`
- `test-round15-flash-qa-fixes.mjs`
- `test-round16-flash-qa-fixes.mjs`
- `test-round17-flash-qa-fixes.mjs`
- `test-round18-flash-qa-fixes.mjs`
- `test-round19-flash-qa-fixes.mjs`
- `test-round20-flash-qa-fixes.mjs`
- `test-round21-flash-qa-fixes.mjs`

##### ①-B 纯静态源码门禁（AST，非正则）：1 个

- `test-no-native-controls.mjs`
  - 判断依据：`fs.readdirSync/readFileSync` 遍历全部 `src/**/*.ts(x)` 和 CSS，随后调用 `rolldown/experimental` 的 `parseSync` 遍历 JSX AST，并辅以 CSS 类/正则检查；不挂载组件、不执行应用逻辑，也没有 `test()`，最后直接 `process.exit(1)` 或打印 PASS。

> 因此：**纯 `readFileSync` 正则/子串型为 20 个；把 AST 门禁计入“纯静态源码检查”则为 21 个。**

---

##### 混合型（真实执行 + 源码匹配）：19 个及判断依据

| 混合型脚本 | 真实执行部分 | 同文件中的源码匹配依据 |
|---|---|---|
| `test-add-layer-panel.mjs` | `tsc src/addLayer.ts` 后 `require`，L63/L91/L98 调用实际校验、分组、提交判定函数 | L112/L148 两个用例只对 `AddLayerPanel.tsx`、`App.tsx`、`StudioDock.tsx`、`api.ts`、i18n 做 `.includes()` |
| `test-bus-routing.mjs` | `tsc src/routing.ts` 后执行路由校验、拓扑、延迟对齐计算，L82–L154 共 6 个用例 | L182 对 App、Mixer、SubWindowApp、LevelMeter、i18n 做 19 条 `assert.match` |
| `test-freeze-bounce.mjs` | `tsc src/freeze.ts` 后执行冻结上下文/源哈希和新鲜度函数，L127–L171 共 4 个用例 | L193 对 App、ArrangementView、TrackList、api、i18n 做 18 条 `assert.match` |
| `test-interaction-layers.mjs` | `tsc` 编译 `useDismissibleLayer.ts`、`edgeAutoScroll.ts`，使用 `global.window/document` 事件监听桩，L66–L113 执行 3 个逻辑用例 | L125 对 10 个组件做 24 条 `assert.match` |
| `test-latency-calibration.mjs` | `tsc src/latencyCalibration.ts`，L54–L178 共 11 个 DSP/互相关/置信度用例真实执行 | L192 对向导、Transport、worklet、i18n 做结构匹配 |
| `test-loudness-monitor.mjs` | 通过 `new Function` 加载 `public/loudness-worklet.js`，配合伪 `AudioWorkletProcessor`，L52–L120 共 7 个响度算法用例真实执行 | L128 对 App、LoudnessMeter、TransportBar、desktopBridge、SubWindowApp、i18n 做 23 条 `assert.match` |
| `test-m52-daw-collaboration.mjs` | `tsc src/midiClock.ts`，L37–L75 共 4 个 MIDI Clock 状态/估算/纠偏用例真实执行 | L84、L98 对 HandoffPanel、App、TransportBar、MixerPanel、package.json 做字符串匹配 |
| `test-music-enhancer-panel.mjs` | `tsc src/musicEnhancer.ts`，L69–L109 共 4 个校验/版本排序逻辑用例，L115 读取编译后的预设数据 | L123–L187 共 4 个用例只做 `.includes()`；A/B 播放器仅匹配 `sourceA.start`、`linearRampToValueAtTime` 等源码字符串 |
| `test-perf-and-qa-batch3.mjs` | `tsc` 编译 `renderFingerprint`、`shortcuts`、`vocalAutomation`、`api`；L73/L109/L121/L277 中调用真实函数，并用 `global.fetch` 桩验证 API 追踪 | 同批用例中混有大量 TSX/API 源码 `assert.match`；L101 为纯静态结构检查 |
| `test-round10-flash-qa-fixes.mjs` | `tsc src/vocalAssist.ts`，L36 实际调用 `validateFlashForm` | L45–L120 其余 7 个用例全部是 `readFileSync` + 正则 |
| `test-round2-flash-qa-fixes.mjs` | `tsc` 编译 api 和 zh-CN i18n，L44 加载编译后的 `SHELL_ZH_CN`/`EDITORS_ZH_CN` 校验翻译键值（仅字典数据，无行为逻辑） | L32、L64、L72、L85、L102 共 5 个用例为源码 `slice/includes` 检查 |
| `test-round3-flash-qa-fixes.mjs` | `tsc src/addLayer.ts + src/api.ts`，L31/L60 实际调用 add-layer 校验与 `whenAuthSessionReady`，同时叠加源码匹配 | L71–L135 共 7 个用例纯源码匹配 |
| `test-round4-flash-qa-fixes.mjs` | `tsc src/tempo.ts + src/api.ts`，L71 实际执行节拍计算、L114 用 `global.fetch` 桩执行 `importAudioClip` 和 mutation 追踪 | L31/L44/L152 纯静态；L71/L114 内也含源码正则 |
| `test-round5-flash-qa-fixes.mjs` | `tsc src/tempo.ts`，L29 实际执行 6/8、7/8 拍号计算 | L44–L113 共 4 个用例为 47 条源码正则 |
| `test-shortcut-center.mjs` | `tsc src/shortcuts.ts`，使用 `global.window/document` 桩，L45–L116 共 5 个快捷键规范化、匹配、IME、持久化逻辑用例 | L131 对 11 个文件做 33 条 `assert.match` 验证接线 |
| `test-template-welcome.mjs` | `tsc src/welcomeTemplates.ts`，L52–L77 共 3 个空白项目判断、首启可见性、模板名称逻辑用例 | L90 对 api/TransportBar/App 做 14 条源码正则 |
| `test-v04-flash-and-vocal-assist.mjs` | `tsc vocalAssist.ts + renderFingerprint.ts`，L40–L142 共 5 个纯逻辑用例；L230/L294 也调用实际 hash/默认歌词函数 | L169/L207 为纯静态；L230/L294 同时包含大量组件/i18n regex |
| `test-wave2-editors-logic.mjs` | `stripTypeScriptTypes` 转换 11 个 TS 模块并用动态 `import()` 加载，L121–L441 共 6 个逻辑用例真实执行 | L519–L578 共 5 个用例通过 `readSource()` 对 App、ArrangementView、GeneralMidiEditor、AutomationLane、PianoRoll、TransportBar 等做源码正则 |
| `test-wave2-panels-ui.mjs` | `tsc` 编译 17 个 TS/TSX 文件，L161 自建 Fake DOM、L648 React 19 `createRoot` 挂载；其中 14 个用例真实挂载组件并派发事件，3 个用例执行编译后的 shortcuts/welcomeTemplates/i18n 逻辑 | L1931 一个用例用 `readFileSync` 匹配 CSS token、响应式 CSS、Vite `/uploads` 代理配置 |

---

#### ② 真实执行逻辑/DOM 的脚本

**按“至少有一部分真实执行”口径：25 个脚本。**

##### 纯真实执行型（6 个，无 `readFileSync` 源码匹配）

- `test-arrangement-audio-context-cleanup.mjs`
  - 编译并执行 `audioContextCleanup.ts`，用模拟 AudioContext 对象验证关闭、去重、空引用。
- `test-arrangement-snap.mjs`
  - 编译并执行 `arrangementSnap.ts` 的吸附数学逻辑（6 个用例）。
- `test-desktop-bridge.mjs`
  - 编译并执行 `desktopBridge.ts`，用手工 `global.window`/`document`、伪造 pywebview/Tauri IPC 桩验证桥接方法（9 个用例）。这不是浏览器 DOM，只是 JS 对象桩。
- `test-gm-controller-lanes.mjs`
  - 编译并执行 `gmControllerLanes.ts` 的控制器剪贴板/ lanes 规范化逻辑（4 个用例）。
- `test-onboarding-ux.mjs`
  - 编译并执行 `vocalGuidePreview.ts`、`useDismissibleLayer.ts`、`i18n/index.tsx`（5 个用例，无源码匹配）。
- `test-round1-beginner-fixes.mjs`
  - 编译并执行 `api.ts` 的 `renderFileUrl` 和 `renderFingerprint.ts` 的可用性判定（2 个用例）。

##### 混合型（19 个，详情见上一节表格）

- `test-add-layer-panel.mjs`
- `test-bus-routing.mjs`
- `test-freeze-bounce.mjs`
- `test-interaction-layers.mjs`
- `test-latency-calibration.mjs`
- `test-loudness-monitor.mjs`
- `test-m52-daw-collaboration.mjs`
- `test-music-enhancer-panel.mjs`
- `test-perf-and-qa-batch3.mjs`
- `test-round10-flash-qa-fixes.mjs`
- `test-round2-flash-qa-fixes.mjs`
- `test-round3-flash-qa-fixes.mjs`
- `test-round4-flash-qa-fixes.mjs`
- `test-round5-flash-qa-fixes.mjs`
- `test-shortcut-center.mjs`
- `test-template-welcome.mjs`
- `test-v04-flash-and-vocal-assist.mjs`
- `test-wave2-editors-logic.mjs`
- `test-wave2-panels-ui.mjs`

**口径说明：**
- 25 个中只有 `test-wave2-panels-ui.mjs` 进行了组件级 DOM 挂载，但使用的是自建 Fake DOM，不是真实浏览器 DOM。
- 若剔除仅加载编译后 i18n 字典的 `test-round2-flash-qa-fixes.mjs`，**具有真实应用行为/DOM 执行的脚本为 24 个**。
- 按 255 个 `test()` 用例粗计：纯静态脚本 85 个，混合脚本中另有 50 个用例本身也仅做源码匹配；合计约 **135/255（53%）的用例完全不执行应用行为或组件**。

---

### 2. 最需替换为真实 Playwright 行为测试的 Top 10 场景

按“当前测试有效性最低、用户路径最关键、对真实浏览器行为依赖最高”排序。

#### 1) FlashScorePanel 全链路：生成、轮询、暂停、重试、草稿保护和导出

**对应脚本**
- `frontend/scripts/test-round11-flash-qa-fixes.mjs:17`
- `frontend/scripts/test-round13-flash-qa-fixes.mjs:45`
- `frontend/scripts/test-round14-flash-qa-fixes.mjs:73`
- `frontend/scripts/test-round10-flash-qa-fixes.mjs:120`
- `frontend/scripts/test-v04-flash-and-vocal-assist.mjs:111`, `:207`, `:230`, `:294`
- `frontend/scripts/test-wave2-panels-ui.mjs:972`
- `frontend/scripts/test-perf-and-qa-batch3.mjs:101`

**当前虚假安全感来源**
- `round11` 用 `readFileSync` 匹配 `sessionEpochRef`、`setSessionPollNonce`、`disabled={retaking || submitting || importing}` 出现次数，没有任何按钮点击、请求或定时器。
- `round10` 只执行了 `validateFlashForm` 纯函数，其余 UI/WebAudio 暂停行为用 7 组正则代替。
- `wave2-panels-ui` 有伪 DOM 测试，但文件/下载/音频/网络均被手工桩替代（替换 `document.createElement`、模拟 click 下载、直接 stub API），无法验证真实浏览器上传下载、轮询定时器、CSS 可见性和焦点行为。

**建议 Playwright 断言**
- 用 `page.route` 拦截生成、轮询、暂停、重试接口；用真实 `<input type=file>` 上传测试音频。
- 连续点击两次“重新生成”、在 `handleRetake` 请求未返回时再次重试，断言只发出一次 POST / 重试请求，按钮处于 disabled，轮询在请求失败后仍恢复。
- 修改 ABC/歌词草稿后切换 mode、触发 SSE 刷新，断言草稿未被覆盖；设置 duration 为 `0.079/0.08/NaN`，断言错误提示与提交门禁。
- 点击导出，使用 Playwright `page.waitForEvent('download')` 读取实际下载文件，断言导出 ABC 内容与编辑后的草稿一致。
- 断言暂停/继续时没有丢块、无未处理 Promise rejection，并且错误提示在真实布局中可见。

---

#### 2) PianoRoll 编辑器真实交互：拖拽、缩放、歌词提交、音素拖拽、撤销与冻结保护

**对应脚本**
- `frontend/scripts/test-round6-flash-qa-fixes.mjs:15`
- `frontend/scripts/test-round7-flash-qa-fixes.mjs:20`
- `frontend/scripts/test-round8-flash-qa-fixes.mjs:8`
- `frontend/scripts/test-round9-flash-qa-fixes.mjs:17`
- `frontend/scripts/test-round14-flash-qa-fixes.mjs:16`
- `frontend/scripts/test-round15-flash-qa-fixes.mjs:30`
- `frontend/scripts/test-round17-flash-qa-fixes.mjs:8`
- `frontend/scripts/test-round19-flash-qa-fixes.mjs:35`
- `frontend/scripts/test-round20-flash-qa-fixes.mjs:25`
- `frontend/scripts/test-v04-flash-and-vocal-assist.mjs:294`
- `frontend/scripts/test-wave2-editors-logic.mjs:564`

**当前虚假安全感来源**
- 绝大多数用例只是对 `PianoRoll.tsx` 做 `assert.match`：检查代码里是否出现 `asyncTxSeqRef`、`pointercancel`、阈值常量、事件名等字符串。
- 没有真实画布坐标、鼠标移动、滚轮事件、键盘焦点、文本输入或撤销栈验证；`test-wave2-editors-logic.mjs:564` 的 CHILD-PR 系列也只是源码正则。

**建议 Playwright 断言**
- 加载固定项目 fixture 和可见 PianoRoll，使用真实鼠标拖拽音符左/右边缘，断言 tick/时长变化、最短 1 tick 收缩和提交后的保存 payload。
- 在 anchors/vibrato 编辑事务中点击外部或按快捷键，断言事务已 flush、后续编辑未丢失、撤销可恢复原状态。
- 对 PianoRoll 区域派发 `Control+wheel`，断言页面不滚动且垂直 zoom 生效（行高/音高映射随像素变化）。
- 真实拖拽音素边界，断言 `start_ms/duration_ms/locked` 更新并触发 fingerprint/save；点击同步 AI 音素后断言状态回写。
- 冻结轨上执行拖拽、键盘删除或歌词提交，断言没有 PATCH 请求且 UI 提示可见。

---

#### 3) ArrangementView 时间线与轨道编辑：拖拽吸附、范围选择、冻结、ripple delete、拖放导入

**对应脚本**
- `frontend/scripts/test-arrangement-snap.mjs`（仅有纯数学单测）
- `frontend/scripts/test-round9-flash-qa-fixes.mjs:24`
- `frontend/scripts/test-round14-flash-qa-fixes.mjs:56`
- `frontend/scripts/test-round18-flash-qa-fixes.mjs:82`
- `frontend/scripts/test-round19-flash-qa-fixes.mjs:68`
- `frontend/scripts/test-round20-flash-qa-fixes.mjs:71`
- `frontend/scripts/test-round21-flash-qa-fixes.mjs:32`, `:40`
- `frontend/scripts/test-wave2-editors-logic.mjs:538`

**当前虚假安全感来源**
- 只有 `test-arrangement-snap.mjs` 真正测试吸附算法；其余大量轮次脚本通过正则匹配 `frozen`、`operationClips`、`preserveSelection` 等变量名或代码片段。
- 没有任何用例渲染 ArrangeView、计算真实 `LABEL_WIDTH` 布局、拖拽 clip、模拟拖动滚动、执行 ripple delete 或验证撤销栈。

**建议 Playwright 断言**
- 在固定视口加载两条以上轨道和 clip fixture，鼠标拖拽 clip 经过网格和对象边缘，断言最终 tick 位置及吸附参考线实际显示/消失。
- 按住 Alt 拖拽验证临时绕过吸附；验证 `snap=off` 使用精确像素/时间映射。
- 拖拽到冻结轨或对包含冻结轨的范围执行 ripple delete，断言不产生项目修改请求，且错误提示/禁用状态可见。
- 执行跨轨 ripple delete 后点击 Undo，断言所有受影响 clip 恢复；验证实时拖拽期间不产生中途 autosave，结束后只发一次保存。
- 模拟 DataTransfer 拖入音频/MIDI 文件，断言上传/导入请求、落点 tick 和文件解析结果。
- 鼠标框选、范围选择、标尺和播放头视觉裁剪均用实际 bounding box 断言不越过 LABEL_WIDTH 区域。

---

#### 4) MIDI/自动化编辑器：GeneralMidiEditor、AutomationLane、TempoLane、ChordLane

**对应脚本**
- `frontend/scripts/test-round8-flash-qa-fixes.mjs:34`, `:46`
- `frontend/scripts/test-round9-flash-qa-fixes.mjs:8`, `:35`
- `frontend/scripts/test-round12-flash-qa-fixes.mjs:40`
- `frontend/scripts/test-round15-flash-qa-fixes.mjs:37`, `:45`
- `frontend/scripts/test-round17-flash-qa-fixes.mjs:8`
- `frontend/scripts/test-round18-flash-qa-fixes.mjs:50`
- `frontend/scripts/test-round21-flash-qa-fixes.mjs:11`, `:20`
- `frontend/scripts/test-wave2-editors-logic.mjs:551`
- `frontend/scripts/test-perf-and-qa-batch3.mjs:121`, `:277`（仅覆盖纯 helper 数据逻辑）

**当前虚假安全感来源**
- 50 余条正则断言检查 `releasePointerCapture`、`Delete`、`pointercancel`、`additive`、`frozen` 等源码片段是否存在。
- `test-perf` 真正测试了 `vocalAutomation` 的纯数据函数，但没有验证 DOM 指针/键盘事件、画布坐标、缩放容差和实际撤销/保存链路。

**建议 Playwright 断言**
- AutomationLane：用鼠标在图区添加/拖动/删除节点，按 Delete 删除时间范围，缩放后验证删除命中容差；`pointercancel`/`blur` 后断言无残留事务，保存 payload 精确匹配节点数组。
- GeneralMidiEditor：验证 Additive 选择切换、不同工具下双击行为、`scrollLeft < KEY_WIDTH` 时播放头隐藏、冻结轨时编辑被拦截。
- TempoLane：活跃编辑 BPM 后按 Escape，断言不触发 blur 提交且恢复原值；输入越界后断言 1..360 clamp。
- ChordLane：捕获阶段 `keydown` 只删除目标和弦，不泄漏到背景快捷键；冻结轨时不改项目。
- 所有编辑器在 `prefers-reduced-motion`、不同缩放/DPR 下断言 canvas 绘制或滚动位置与预期一致。

---

#### 5) Shortcut Center、全局快捷键、IME 与模态焦点/浮层关闭

**对应脚本**
- `frontend/scripts/test-shortcut-center.mjs:45`, `:79`, `:104`, `:116`, `:131`
- `frontend/scripts/test-interaction-layers.mjs:80`, `:113`, `:125`
- `frontend/scripts/test-wave2-panels-ui.mjs:1131`, `:1149`, `:1231`, `:1287`
- `frontend/scripts/test-round21-flash-qa-fixes.mjs:11`

**当前虚假安全感来源**
- 快捷键注册/匹配逻辑在 Node 中真实执行，但 UI 接线（L131）是 33 条正则；事件对象是手工构造的普通对象，而非浏览器事件系统。
- `wave2-panels-ui` 用 Fake DOM 派发 `FakeEvent` 验证 `ShortcutHelp`、`DawSelect`、`DawModal`，没有真实 focus order、Tab 导航、CSS 可见性、原生事件传播顺序或浏览器输入法合成事件。
- `interaction-layers` 的 `document/window` 监听器是 Map 里的函数桩，没有真实 portal 层级和命中测试。

**建议 Playwright 断言**
- 用 `page.keyboard.press` 触发快捷键中心录制，按冲突组合键时断言错误提示与“未保存”；重置后重新加载页面，确认 localStorage 覆盖生效。
- 在 ShortcutHelp 录制状态按 Escape，断言仅取消录制、弹窗不关闭；按 Tab/Shift+Tab，断言焦点始终留在模态框内。
- 在输入框内按快捷键，断言不误触发全局动作；在 `/?` 快捷键场景验证 `Shift+?`；模拟 IME composition 时断言快捷键被抑制。
- 背景有模态框时点击/按键，断言背景快捷键不触发；堆叠的 popover/portal 上点击，只有最顶层被关闭。
- 验证原生复制/粘贴事件不被快捷键处理器吞掉。

---

#### 6) AI 生成面板：Add a Layer 与 Music Enhancer 的生成、试听、A/B、提交和替换确认

**对应脚本**
- `frontend/scripts/test-add-layer-panel.mjs:63`, `:91`, `:98`, `:112`, `:148`
- `frontend/scripts/test-music-enhancer-panel.mjs:69`, `:94`, `:115`, `:123`, `:143`, `:153`
- `frontend/scripts/test-wave2-panels-ui.mjs:1479`
- `frontend/scripts/test-round8-flash-qa-fixes.mjs:83`（仅源码匹配保存前 flush）

**当前虚假安全感来源**
- Add a Layer：3 个纯函数用例 + 2 个源码 `includes()` 用例；没有从 Dock 打开面板、填表、生成候选、试听、提交、撤销的完整 UI 流程。
- Music Enhancer：校验/版本过滤逻辑真实测试，但面板结构、A/B 音频调度、App/Dock 接线全部靠 `.includes()`；`wave2-panels-ui:1479` 只验证“分析失败不永久转圈”这一条伪 DOM 用例。
- `enhancerAB` 的 `sourceA.start`、`linearRampToValueAtTime` 只被源码匹配，从未在真实浏览器 AudioContext 中运行。

**建议 Playwright 断言**
- Add a Layer：从 Studio Dock 打开面板，切换 `custom`/`backing_vocals` 条件字段，提交越界/合法范围；mock API 断言候选列表按组排序、试听按钮实际调用播放并标记临时 source、提交后生成 clip 且撤销恢复、取消后任务被 cancel。
- Music Enhancer：选择时间范围并分析；失败时断言错误提示且 loading 结束；生成后断言轮询版本列表最新优先；切换 A/B 断言音源切换和增益 ramp（可在页面中录制 AudioParam 调用），试听结束无残留节点；点击“替换选区”必须先出现确认横幅，确认后写回并可撤销；切项目前断言先 flush save。
- 验证自定义试听/候选音频不会进入项目状态，除非点击提交。

---

#### 7) Native Plugin Host / FX Library 与 Mixer 路由

**对应脚本**
- `frontend/scripts/test-m51-plugin-host.mjs:14`, `:29`, `:39`, `:58`, `:74`, `:84`
- `frontend/scripts/test-bus-routing.mjs:82`, `:182`
- `frontend/scripts/test-round11-flash-qa-fixes.mjs:27`（Mixer 音频通道仅正则）

**当前虚假安全感来源**
- `test-m51-plugin-host.mjs` 完全不做 DOM 或 API 行为执行，只检查 `types.ts`、`api.ts`、`MixerPanel.tsx`、i18n 中是否出现接口名、类名、提示文案和 CSS 类名。
- `test-bus-routing.mjs` 的路由数学计算是真实的，但 UI 接线是一个 19 条正则的结构检查用例；没有在 Mixer 面板里添加 bus、改路由、遇到循环报错或保存的交互验证。
- “不会用 WebAudio 假装 native plugin”只靠对 `App.tsx` 字符串区间做 `assert.ok(!chain.includes(...))`。

**建议 Playwright 断言**
- mock `/api/plugins/capabilities`、`/api/plugins/scan`，在 FX 库点击扫描默认目录，断言 loading、成功列表、错误列表、无插件空态均能渲染。
- 将外部插件插入 track/bus/master，断言请求体、目标槽位和项目状态 UI 更新；调整 `data-plugin-parameter` 控件，断言 PATCH/save payload 与显示值一致；instrument 插件仍禁用并显示明确提示。
- 在 Mixer 中实际创建 bus、设置 send/direct 路由、尝试制造环路，断言 UI 错误不落库；刷新后路由保持；真实播放图仍不会把外部插件近似成 compressor/convolver。
- 断言禁用态、下拉菜单、模态确认和 i18n 文案在真实布局中可见、无横向溢出。

---

#### 8) Video / MV / 歌词视频工作流：预览、变换、淡入淡出与导出

**对应脚本**
- `frontend/scripts/test-m44-video-lyrics.mjs:19`, `:48`
- `frontend/scripts/test-round7-flash-qa-fixes.mjs:54`
- `frontend/scripts/test-round11-flash-qa-fixes.mjs:53`
- `frontend/scripts/test-wave2-panels-ui.mjs:1386`, `:1447`

**当前虚假安全感来源**
- `test-m44-video-lyrics.mjs` 既读取前端 TSX/CSS，也读取后端 `bdf_studio/exporters/video.py`、`master.py`，但全部是正则/字符串匹配，包括四个歌词 MV 模板的“真实渲染设置”也只是检查源码里存在字段。
- `wave2-panels-ui` 仅用 Fake DOM 测了 VideoMonitor 项目切换清状态、VideoPictureControls 可输入负数和小数并 blur clamp；没有真实 `<video>` 解码、播放、canvas 预览或文件导出。
- VideoLane 的 fade、WYSIWYG 预览和滚动重绘在 round 脚本中均为源码正则。

**建议 Playwright 断言**
- 加载本地测试视频，断言 `<video>` 元数据、时长、预览层/变换（平移、缩放、旋转、opacity）在真实播放头和窗口尺寸变化后正确显示。
- 操作 VideoPictureControls：输入负数/小数/超界值，验证输入过程不打断、blur 后 clamp 到合法范围。
- 在 VideoLane 拖拽 fade in/out 手柄，断言时间刻度和预览叠加层同步变化。
- 依次切换四个歌词 MV 模板，断言预览内容、默认参数和本地化名称切换；触发导出后轮询任务进度、断言导出请求携带模板与变换参数、最终可下载真实视频文件（可 mock 后端导出但校验请求/UI 状态；如走真实后端则验证文件可解码）。
- 切换项目，断言 VideoMonitor 的本地会话/活动 session/预览状态清空。

---

#### 9) 真实浏览器音频链路：LatencyCalibrationWizard + LoudnessMonitor/Transport 跨窗口同步

**对应脚本**
- `frontend/scripts/test-latency-calibration.mjs:54`, `:192`
- `frontend/scripts/test-round12-flash-qa-fixes.mjs:47`
- `frontend/scripts/test-round7-flash-qa-fixes.mjs:91`
- `frontend/scripts/test-loudness-monitor.mjs:20`, `:52`, `:128`
- `frontend/scripts/test-wave2-panels-ui.mjs:1345`

**当前虚假安全感来源**
- 延迟校准 DSP/互相关算法有 11 个真实用例，但向导的 getUserMedia、页面卸载/关闭时停止流、portal 层级和错误横幅只有正则或伪 DOM。
- `wave2-panels-ui:1345` 仅用 `globalThis.AudioContext = class {}` 和永不 resolve 的 `getUserMedia` 桩验证 interval 清理/phase 重置，无法证明真实媒体设备与音频上下文生命周期。
- 响度 worklet 通过 Node `new Function` 注入执行，未经过真实 `audioWorklet.addModule`、transferable 数组、采样率切换和跨窗口 `postMessage`；后者仅在 L128 用 23 条正则检查。

**建议 Playwright 断言**
- 授予 `microphone` 权限并注入 fake media stream：打开延迟校准向导，开始测量/中途取消/关闭弹窗，断言真实 `MediaStreamTrack` 被停止、interval 清理、phase 回到准备态；拒绝权限时断言错误横幅在 portal 中可见且不被 dock/drawer 遮挡；应用结果后断言 TransportBar 数值和保存 payload 正确。
- 对响度：在浏览器页面用真实 `AudioContext` + `audioWorklet.addModule('/loudness-worklet.js')` 加载 worklet，注入已知测试信号或合成缓冲，断言主窗口和子窗口 meter 文本/canvas 更新、Reset 消息到达子窗口并清零、弹窗同步与本地化标签正确。
- 断言页面切换、组件卸载后没有遗留 AudioContext/node/定时器泄漏。

---

#### 10) First-run Onboarding 与模板包：首启向导、模板选择、导入/导出和桌面路径

**对应脚本**
- `frontend/scripts/test-template-welcome.mjs:52`, `:65`, `:77`, `:90`
- `frontend/scripts/test-onboarding-ux.mjs`（仅编译纯函数，无 DOM）
- `frontend/scripts/test-wave2-panels-ui.mjs:1194`（仅 `isBlankDefaultProject` 纯逻辑）
- `frontend/scripts/test-template-welcome.mjs:90`（API/Transport/App 源码正则）

**当前虚假安全感来源**
- `welcomeTemplates.ts` 的判断逻辑被真实执行，但“首次启动能看到什么、向导如何关闭、模板如何创建项目、导入/导出 zip 是否真正下载、桌面 token 是否传递”都没有组件挂载或文件流验证。
- 模板包 API、TransportBar 文件输入、桌面 export/import 调用只有 14 条源码正则；没有夹具 zip 包，也没有验证错误 zip 的用户提示。

**建议 Playwright 断言**
- 清理 localStorage/工作区后打开应用，断言首次欢迎向导可见；关闭后刷新不再出现；存在项目、非默认标题、非空 tracks/automation 时断言不出现。
- 选择每个内置模板，断言创建项目后名称、轨道类型、拍号/速度与模板一致；中英文模板名称/描述随 locale 切换。
- 通过文件选择器上传合法与损坏的 `.bdf-template.zip`，断言请求 payload、桌面 token 注入（如桌面模式）与失败提示；点击导出后 `waitForEvent('download')` 断言下载文件名 `.bdf-template.zip` 且 zip 可被解析。
- 验证导入/导出流程中的焦点恢复、错误横幅和重复点击保护。

---

### 3. 审计方法与关键证据片段

#### 3.1 方法

1. 用 `glob` 清点 `frontend/scripts/test-*.mjs`，确认 46 个文件；读取 `frontend/package.json:10` 确认全部串行挂入 `npm test`。
2. 对全部 46 个脚本读取原文并提取：
   - `node:fs` 读取调用（`readFileSync` / `readdirSync` / `existsSync`）；
   - `execFileSync` 调用 `typescript/bin/tsc` 后 `require()` 编译产物；
   - `stripTypeScriptTypes` + 动态 `import()`；
   - `new Function` 执行 worklet；
   - `global.window/document`、伪 DOM、React 挂载；
   - 每个 `test()` 块中的 `assert.match`、`.includes()`、`assert.equal` 等断言类型。
3. 逐个读取混合型/真实执行脚本的顶层装配与关键用例，确认真正执行的代码路径，而不是只凭 import 猜分类。
4. 核对前端依赖和脚本：`frontend/package.json` 未声明 Playwright/jsdom/testing-library（真实浏览器 E2E 位于 Python `tests/*_e2e.py`）；`test-wave2-panels-ui.mjs` 内的 Fake DOM 并非真实浏览器 DOM。
5. **未运行任何脚本**：这些脚本会 `mkdtempSync`、调用 `tsc --outDir` 或在 `test-wave2-editors-logic.mjs` 中 `writeFileSync` 临时 `.mjs`，执行会产生临时文件写入；本次严格遵守只读约束，仅做静态读取与分析，未修改任何文件。

#### 3.2 关键证据片段

**全量入口与无 Playwright**
```json
// frontend/package.json:10
"test": "node scripts/test-no-native-controls.mjs && node scripts/test-gm-controller-lanes.mjs && ... (46 个脚本)"
```
- `frontend/package.json` 仅有 React/Vite/Lucide/TypeScript 依赖，没有 `playwright`/`jsdom`/`happy-dom`/`testing-library`。
- `frontend/scripts/test-*.mjs` 中不存在 `playwright`、`@playwright/test`、`jsdom` 或 `page.` 调用。

**纯静态正则的典型实现**
```js
// frontend/scripts/test-round11-flash-qa-fixes.mjs:17-24
test('FlashScorePanel bumps sessionEpochRef and restarts poll safely on retake without double-submit race (W11-02)', () => {
  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.match(flash, /const \[retaking, setRetaking\] = useState\(false\)/)
  assert.match(flash, /const \[sessionPollNonce, setSessionPollNonce\] = useState\(0\)/)
  assert.match(flash, /if \(!sessionId \|\| retaking \|\| submitting\) return/)
  assert.match(flash, /const epoch = \+\+sessionEpochRef\.current/)
  assert.match(flash, /setSessionPollNonce\(count => count \+ 1\)/)
  assert.equal((flash.match(/disabled=\{retaking \|\| submitting \|\| importing\}/g) || []).length, 2)
})
```

**混合型：真实逻辑 + `.includes()` 结构断言**
```js
// frontend/scripts/test-add-layer-panel.mjs:12-29
execFileSync(process.execPath, [
  new URL('../node_modules/typescript/bin/tsc', import.meta.url).pathname,
  'src/addLayer.ts', '--outDir', outDir, '--module', 'commonjs', ...
])
const { ADD_LAYER_TYPES, addLayerCandidateCommitted, validateAddLayerForm, ... } = require(join(outDir, 'addLayer.js'))
// L112-148
assert.ok(panel.includes('add-layer-isolated-audio'))
assert.ok(app.includes('add-layer_audition:'))
```

**Worklet 仅在 Node 中用 `new Function` 模拟**
```js
// frontend/scripts/test-loudness-monitor.mjs:5-20, L128
const code = read('../public/loudness-worklet.js')
new Function('sampleRate', 'AudioWorkletProcessor', 'registerProcessor', code)(
  hostSampleRate, AudioWorkletProcessor, registerProcessor
)
...
test('transport mixer popup synchronization and bilingual loudness UI are structurally wired', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /loudness: \{.../)
  // 共 23 条 assert.match
})
```

**唯一组件挂载测试：自建 Fake DOM，不是真实浏览器**
```js
// frontend/scripts/test-wave2-panels-ui.mjs:161, 455, 641, 648, 1347
function installFakeDom() { ... }
getBoundingClientRect() {
  return { top: 100, bottom: 130, left: 100, right: 240, width: 140, height: 30 }
}
const dom = installFakeDom()
const ReactDOMClient = require(join(outDir, 'node_modules/react-dom/client'))
async function mountComponent(element) { ... ReactDOMClient.createRoot(host) ... }
// L1347
globalThis.AudioContext = class { ... }
```
- 该文件 18 个用例中：14 个真实挂载并派发 FakeEvent，3 个执行编译后的 shortcuts/welcomeTemplates/i18n 逻辑，1 个（L1931）静态读取 CSS/Vite 配置。
- Fake DOM 的 `getBoundingClientRect()` 返回固定值，缺少真实布局、CSS 计算样式、命中测试、媒体播放、focus 顺序和浏览器事件传播。

**Wave2 逻辑脚本的双路径**
```js
// frontend/scripts/test-wave2-editors-logic.mjs:30-56, 519-578
function compileModules() {
  const sourceText = fs.readFileSync(sourcePath, 'utf8')
  const stripped = stripTypeScriptTypes(sourceText, { mode: 'transform', sourceUrl: sourcePath })
  ...
  fs.writeFileSync(outPath, esmText, 'utf8')
}
function readSource(relPath) {
  return fs.readFileSync(path.join(srcDir, relPath), 'utf8')
}
// 前 6 个 test 真实动态 import 并执行业务模块；
// L519-578 的 5 个 CHILD-* test 仅对组件源码做 assert.match。
```

**静态 AST 门禁**
```js
// frontend/scripts/test-no-native-controls.mjs:4, 130-131
import { parseSync } from 'rolldown/experimental'
const text = fs.readFileSync(filePath, 'utf8')
const parsed = parseSync(filePath, text)
```
- 这是有效的架构门禁，但只证明源码 AST 中没有原生控件标签，不验证任何运行时交互或浏览器行为；且不含 `test()`，与 45 个 `node:test` 脚本的覆盖统计应分开看。

---

### 结论要点

- 46 个脚本中，**仅 6 个是纯真实执行型，19 个是混合型，21 个是纯静态源码检查**；按 `test()` 用例约 **53% 完全不执行应用行为**。
- 当前测试主要验证“源码里有没有某段字符串、某个函数是否存在”，对浏览器布局、真实事件、媒体权限、真实 AudioWorklet、真实文件上传下载、真实 modal 焦点、WebAudio 调度和跨窗口通信存在系统性盲区。
- 最优先补强或迁入 Python Playwright E2E 的领域是：**FlashScorePanel、PianoRoll、ArrangementView、MIDI/自动化编辑器、快捷键/模态焦点、AI 生成面板、Native Plugin/Mixer、Video/MV、真实音频链路、首次启动与模板包**。

---

## 二、S8 后端测试盲区审计

> 范围：`tests/`、`bdf_studio/server/app.py`、`bdf_studio/server/render_service.py`、`bdf_studio/engines/fixture.py`、`.github/workflows/ci.yml`、`pyproject.toml`。  
> 方法：只读静态扫描（共 283 个 `tests/test_*.py`，285 个 `tests/*.py`），**未执行 pytest / 未写入任何文件**；测试数按 `def test_` 静态计数（不含参数化展开）。`pyproject.toml` 中 `testpaths = ["tests"]`，`tests/` 之外无测试文件；全仓无任何 `conftest.py`。

---

### 1. 含 `pytest.skip` / `mark.skip` 的测试

#### 总量
- 含 skip 结构的测试文件：**136 个**（其中 117 个 `*_e2e.py` 命名文件、19 个非 e2e 命名文件）
- 按测试函数去重后，存在条件跳过可能的测试：**194 / 1485（13.1%）**
- `mark.skipif` 条件定义/表达式：**176 处**；`pytest.skip(...)` 调用点：**173 处**
- **无条件跳过：0 处**。所有 `pytest.skip(...)` 均位于 `if` 条件分支内；所有 `mark.skipif` 均依赖环境/外部文件/开关，未发现 `skipif(True)` 或模块级裸 `pytest.skip`。

#### 按条件分类（类别间有重叠：同一 e2e 测试常同时有“缺前端构建”skipif 与“缺 Chrome”运行时 skip）

| 条件 | 数量（受影响测试函数） | 形式 | 证据 |
|---|---:|---|---|
| 缺少 `frontend/dist/index.html` | 169 | `@pytest.mark.skipif(..., reason="frontend production build required")` | 169 个 e2e/浏览器测试 |
| 系统 Chrome 不可用 | 170 | 测试体内 `pytest.skip("system Chrome not available")`（168）及 canvas 变体（2） | 与 CI `BDF_STUDIO_CHROME` 相关 |
| 缺少外部 SoulX `phone_set.json` | 13 | 模块级 marker（`test_acoustic_invariants.py:16` 用于 12 个测试）+ `test_tempo_map.py:62` | 当前工作区 `external/SoulX-Singer/.../phone_set.json` 存在 |
| FluidSynth / GM SF2 不可用 | 6 | `test_fluidsynth_engine.py:40` `requires_fluidsynth` marker | 依赖原生 FluidSynth/SF2 |
| ffmpeg 相关 | 3 | 1 个运行时（`test_audio_file_drag_import.py:135`）+ 1 个 skipif（`test_reverb_tails.py:355`）+ 1 个辅助函数 `_ffmpeg_binary`（`test_desktop_subwindow_transport_sync_e2e.py:45`） |  |
| 真实 Demucs 开关 `BDF_STUDIO_RUN_REAL_DEMUCS=1` | 1 | `test_real_demucs_integration.py:10` | CI 未设置 → 必跳过 |
| 真实 Piper 开关 `BDF_STUDIO_TEST_REAL_PIPER=1` | 1 | `test_speech_generator.py:224` | CI 未设置 → 必跳过 |
| 需要 Linux `/proc` | 1 | `test_render_cancellation.py:43` | Windows CI 分片必跳过 |
| pedalboard 已安装时跳过（反向条件） | 1 | `test_m51_plugin_host_e2e.py:109` | 仅在缺少可选插件宿主时测试提示分支 |

另：`pytest.importorskip` 共 **204 处**（`playwright.sync_api` 170、`mcp` 32、`torch` 1、`librosa` 1），也构成隐式条件跳过。

#### 非 e2e 命名文件 / 特殊跳过测试名清单
- `test_acoustic_invariants.py`（12）：`test_cantonese_jyutping_phonemes_and_soulx_tokens_are_validated`、`test_mandarin_neutral_tone_syllables_use_soulx_fifth_tone_tokens`、`test_cantonese_soulx_metadata_uses_cantonese_language_and_yue_phones`、`test_soulx_metadata_melisma_continuation_uses_type3_and_source_syllable`、`test_soulx_preonset_consumes_preceding_silence_without_moving_vowel_anchor`、`test_soulx_melisma_continuation_starts_exactly_at_symbolic_onset`、`test_manual_english_phoneme_override_is_written_to_soulx_tokens`、`test_exact_upstream_mandarin_syllable_override_is_written_to_soulx_tokens`、`test_unrepresentable_mandarin_subsyllable_override_fails_loudly`、`test_mixed_mandarin_english_tokens_and_soulx_phones_are_script_segmented`、`test_mixed_language_metadata_combines_zh_and_en_tokens_with_dominant_language`、`test_explicit_mixed_cantonese_english_tokens_and_metadata`
- `test_tempo_map.py::test_soulx_metadata_uses_piecewise_tempo_note_timing`
- `test_fluidsynth_engine.py`（6）：`test_fluidsynth_renders_stereo_gm_audio_with_reverb_tail`、`test_fluidsynth_renders_at_required_48khz_sample_rate`、`test_fluidsynth_program_velocity_pitch_bend_and_cc_semantics`、`test_fluidsynth_follows_project_tempo_map_event_times`、`test_master_midi_export_uses_fluidsynth_when_available`、`test_fluidsynth_render_feeds_insert_effects_and_reverb_export_tail`
- `test_audio_file_drag_import.py::test_ffprobe_fallback_imports_valid_m4a`（ffmpeg）
- `test_reverb_tails.py::test_real_ffmpeg_loudnorm_master_export_with_reverb_and_room_tail`（ffmpeg）
- `test_real_demucs_integration.py::test_real_demucs_produces_distinct_nonzero_stems`
- `test_speech_generator.py::test_real_piper_multispeaker_when_enabled`
- `test_render_cancellation.py::test_sigkill_escalation_reaps_process_instead_of_leaving_zombie`
- `test_m51_plugin_host_e2e.py::test_m51_missing_optional_host_browser_guidance`（额外 pedalboard 反向跳过）
- 含浏览器 skip 的非 e2e 命名文件：`test_bootstrap_install_api.py::test_onboarding_guide_preview_and_click_outside_e2e`、`test_desktop_shell.py::test_desktop_subwindow_routes_and_live_mixer_sync_e2e`、`test_validate_agents.py::test_cli_validate_phoneme_mutation_synchronizes_open_editor_without_reload`、`test_round10..17_flash_qa_fixes.py`（各 1 个浏览器切片）

#### 多跳过测试的 e2e 文件（测试名）
- `test_arrangement_e2e.py`（4）：`test_arrangement_decodes_waveform_and_drags_audio_clip_independently`、`test_vocal_clip_creation_and_editor_membership_browser_slice`、`test_vocal_clip_move_and_color_browser_slice`、`test_whole_vocal_clip_clipboard_browser_slice`
- `test_arrangement_warp_cropped_coordinates_e2e.py`（9）：`test_cropped_unwarped_clip_insertion_uses_clicked_warp_position`、`test_cropped_unwarped_identity_marker_drag_and_ctrl_bypass_browser`、`test_unwarped_active_warp_end_trim_is_bounded_by_output_graph_browser`、`test_warp_insertion_outside_unwarped_input_is_inert_browser`、`test_unwarped_active_warp_arrangement_edge_trim_is_bounded_browser`、`test_unwarped_inactive_arrangement_edges_keep_full_source_reextension_browser`、`test_unwarped_active_warp_arrangement_slip_is_bounded_browser`、`test_unwarped_inactive_arrangement_slip_keeps_physical_source_behavior_browser`、`test_unwarped_active_warp_arrangement_slip_inside_output_graph_still_moves_browser`
- `test_clip_independent_vocal_playback_e2e.py`（2）：`test_clip_independent_vocal_playback_survives_disabled_clip_without_rerender`、`test_gap_breath_playback_uses_materialized_independent_mix`
- `test_demo_playback_pianoroll_and_clipping_e2e.py`（2）：`test_demo_playback_keeps_pianoroll_notes_visible_and_clips_keyboard_canvas`、`test_tauri_zoom_hotkeys_dirty_flag_and_visible_close_error`
- `test_desktop_chrome_e2e.py`（9）：`test_frameless_desktop_chrome_controls_and_compact_layout`、`test_frameless_subwindow_chrome_replaces_legacy_close_topbar`、`test_desktop_setup_update_hint_is_bilingual_and_nonblocking`、`test_desktop_transport_project_import_uses_native_open_dialog`、`test_desktop_export_button_uses_native_save_dialog_and_reveal`、`test_desktop_template_package_import_export_use_native_dialogs_and_token`、`test_desktop_dirty_close_modal_cancel_save_and_discard_paths`、`test_desktop_zh_setup_no_overflow_titlebar_dblclick_and_copyable_logs`、`test_desktop_splash_and_error_pages_render_without_overflow`（最后一个仅运行时 Chrome skip）
- `test_desktop_subwindow_project_sync_e2e.py`（4）：`test_restored_mixer_prefers_current_project_over_stale_url_project`、`test_mixer_subwindow_reports_followed_project_to_desktop_state`、`test_latest_project_switch_wins_over_slower_stale_subwindow_load`、`test_latest_project_association_report_wins_over_slower_stale_post`
- `test_general_midi_editor_e2e.py`（2）：`test_general_midi_clip_editor_browser_slice`、`test_general_midi_simultaneous_controller_lanes_browser`
- `test_m51_plugin_host_e2e.py`（2）：`test_m51_missing_optional_host_browser_guidance`、`test_m51_fixture_plugin_scan_mount_parameters_undo_and_persistence`
- `test_midi_latency_compensation_e2e.py`（2）：`test_midi_latency_compensation_shifts_note_earlier_without_changing_duration`、`test_fast_manual_midi_stop_cannot_leave_pending_playback_running`
- `test_midi_recording_instrument_tracks_e2e.py`（2）：`test_midi_recording_on_midi_and_ai_instrument_tracks`、`test_auto_punch_midi_recording_on_instrument_track`
- `test_partial_range_arrangement_e2e.py`（2）：`test_partial_range_clip_selection_copy_split_delete_browser`、`test_vertical_media_only_range_drag_move_browser`
- `test_scale_chord_background_e2e.py`（4）：`test_scale_and_chord_backgrounds_are_real_and_persistent`、`test_instrument_scale_fold_collapses_rows_without_deleting_notes`、`test_vocal_scale_fold_collapses_rows_without_deleting_notes`、`test_chord_fold_uses_time_varying_union_in_instrument_and_vocal_editors`
- `test_sound_pool_sync_e2e.py`（2）：`test_sound_pool_external_rename_delete_invalidate_open_panel_without_reload`、`test_cli_generated_sound_entry_appears_in_open_pool_without_reload`
- `test_ux_polish_ime_focus_e2e.py`（2）：`test_ux_ime_modal_focus_and_layered_dismissal_browser`、`test_cpu_diffsinger_ready_suppresses_setup_nudge_and_shows_catalog_browser`
- `test_vocal_arrangement_range_e2e.py`（9）：`test_vocal_arrangement_range_copy_paste_split_delete_browser`、`test_vocal_arrangement_range_drag_move_browser`、`test_multi_vocal_arrangement_range_drag_move_browser`、`test_mixed_arrangement_range_drag_move_browser`、`test_mixed_arrangement_range_duplicate_browser`、`test_multi_vocal_range_paste_atomic_browser`、`test_mixed_arrangement_range_paste_browser`、`test_vertical_vocal_arrangement_range_drag_move_browser`、`test_vertical_mixed_arrangement_range_drag_move_browser`
- `test_desktop_subwindow_transport_sync_e2e.py`（1，带 ffmpeg 辅助跳过）：`test_new_video_subwindow_receives_current_paused_transport_snapshot`
- 其余 e2e 文件均为单测试文件，测试名与文件名一一对应。

#### 136 个含跳过的文件清单（`skipif数/runtime pytest.skip()数`）
```text
test_acoustic_invariants.py(1/0), test_add_layer_panel_e2e.py(1/1), test_add_layer_selection_e2e.py(1/1), test_add_vocal_layer_e2e.py(1/1), test_ai_instrument_e2e.py(1/1), test_ape_audio_import_e2e.py(1/1), test_arrangement_clipboard_shortcuts_e2e.py(1/1), test_arrangement_e2e.py(4/4), test_arrangement_multi_delete_e2e.py(1/1), test_arrangement_object_snap_e2e.py(1/1), test_arrangement_score_export_e2e.py(1/1), test_arrangement_warp_cropped_coordinates_e2e.py(9/9), test_audio_file_drag_e2e.py(1/1), test_audio_file_drag_import.py(0/1), test_audio_input_channel_e2e.py(1/1), test_auto_punch_midi_recording_e2e.py(1/1), test_auto_punch_recording_e2e.py(1/1), test_beginner_full_loop_e2e.py(1/1), test_bootstrap_install_api.py(1/1), test_bus_routing_e2e.py(1/1), test_chord_arrangement_e2e.py(1/1), test_chord_track_e2e.py(1/1), test_clip_color_e2e.py(1/1), test_clip_editor_structure_e2e.py(1/1), test_clip_independent_vocal_playback_e2e.py(2/2), test_clip_local_vocal_render_e2e.py(1/1), test_consolidation_multitrack_e2e.py(1/1), test_cross_clip_melisma_render_e2e.py(1/1), test_demo_playback_pianoroll_and_clipping_e2e.py(2/2), test_desktop_chrome_e2e.py(8/9), test_desktop_shell.py(1/1), test_desktop_subwindow_project_sync_e2e.py(4/4), test_desktop_subwindow_transport_sync_e2e.py(1/2), test_extended_chord_quality_e2e.py(1/1), test_first_run_welcome_e2e.py(1/1), test_fluidsynth_engine.py(1/0), test_follow_scroll_e2e.py(1/1), test_freeze_bounce_e2e.py(1/1), test_fx_library_e2e.py(1/1), test_fx_library_sync_e2e.py(1/1), test_gap_breath_clip_render_e2e.py(1/1), test_general_midi_clipboard_persistence_e2e.py(1/1), test_general_midi_editor_e2e.py(2/2), test_general_midi_multilane_controller_e2e.py(1/1), test_general_midi_note_editing_e2e.py(1/1), test_general_midi_note_mover_e2e.py(1/1), test_harmony_pronunciation_e2e.py(1/1), test_i18n_e2e.py(1/1), test_independent_vocal_generation_inputs_e2e.py(1/1), test_inspire_me_e2e.py(1/1), test_instrument_articulation_e2e.py(1/1), test_instrument_vibrato_e2e.py(1/1), test_interaction_layers_edge_e2e.py(1/1), test_latency_calibration_e2e.py(1/1), test_loop_brace_e2e.py(1/1), test_loudness_monitor_e2e.py(1/1), test_m43_generators_e2e.py(1/1), test_m44_video_lyrics_e2e.py(1/1), test_m51_plugin_host_e2e.py(2/3), test_m52_handoff_e2e.py(1/1), test_m52_midi_clock_e2e.py(1/1), test_manual_punch_recording_e2e.py(1/1), test_mcp_project_sync_e2e.py(1/1), test_midi_arrangement_fade_e2e.py(1/1), test_midi_clip_clipboard_e2e.py(1/1), test_midi_input_routing_e2e.py(1/1), test_midi_latency_compensation_e2e.py(2/2), test_midi_recording_instrument_tracks_e2e.py(2/2), test_midi_recording_vocal_clips_e2e.py(1/1), test_mix_automation_e2e.py(1/1), test_mixed_file_batch_drag_e2e.py(1/1), test_mixed_musicxml_drag_e2e.py(1/1), test_music_enhancer_e2e.py(1/1), test_no_native_controls_runtime_e2e.py(1/1), test_partial_range_arrangement_e2e.py(2/2), test_performance_e2e.py(1/1), test_piano_note_clipboard_e2e.py(1/1), test_piano_roll_e2e.py(1/1), test_project_corruption_recovery_e2e.py(1/1), test_real_demucs_integration.py(1/0), test_recording_latency_estimate_e2e.py(1/1), test_render_cancellation.py(1/0), test_render_jobs_panel_e2e.py(1/1), test_render_progress_shortcuts_e2e.py(1/1), test_repaint_conditioning_e2e.py(1/1), test_reverb_tails.py(1/0), test_room_effect_e2e.py(1/1), test_round10_flash_qa_fixes.py(1/1), test_round11_flash_qa_fixes.py(1/1), test_round12_flash_qa_fixes.py(1/1), test_round13_flash_qa_fixes.py(1/1), test_round14_flash_qa_fixes.py(1/1), test_round15_flash_qa_fixes.py(1/1), test_round16_flash_qa_fixes.py(1/1), test_round17_flash_qa_fixes.py(1/1), test_sample_arrangement_library_e2e.py(1/1), test_sample_library_e2e.py(1/1), test_sample_library_sync_e2e.py(1/1), test_scale_catalog_e2e.py(1/1), test_scale_chord_background_e2e.py(4/4), test_score_file_batch_drag_e2e.py(1/1), test_setup_nudge_e2e.py(1/1), test_signature_lane_e2e.py(1/1), test_sound_generator_e2e.py(1/1), test_sound_pool_sync_e2e.py(2/2), test_speech_generator.py(1/0), test_speech_generator_e2e.py(1/1), test_speech_storyboard_clear_e2e.py(1/1), test_speech_storyboard_sync_e2e.py(1/1), test_studio_smoke_e2e.py(1/1), test_template_library_e2e.py(1/1), test_template_library_sync_e2e.py(1/1), test_tempo_lane_interactions_e2e.py(1/1), test_tempo_map.py(1/0), test_tempo_section_transport_e2e.py(1/1), test_track_header_alignment_e2e.py(1/1), test_track_multiselect_e2e.py(1/1), test_track_operations_e2e.py(1/1), test_transport_import_menu_e2e.py(1/1), test_transport_semantics_e2e.py(1/1), test_transport_tempo_drag_e2e.py(1/1), test_ux_polish_ime_focus_e2e.py(2/2), test_validate_agents.py(1/1), test_vibrato_marquee_e2e.py(1/1), test_video_composer_e2e.py(1/1), test_video_export_e2e.py(1/1), test_video_track_e2e.py(1/1), test_visual_alignment_e2e.py(1/1), test_vocal_arrangement_range_e2e.py(9/9), test_vocal_automation_clipboard_e2e.py(1/1), test_vocal_doubles_e2e.py(1/1), test_vocal_midi_drag_e2e.py(1/1), test_vocal_musicxml_drag_e2e.py(1/1), test_vocal_note_mover_e2e.py(1/1), test_vocal_ufdata_drag_e2e.py(1/1), test_voice_library_canvas_e2e.py(1/1)
```

---

### 2. 依赖 `BDF_STUDIO_CI_SYNTH_FIXTURE` 的测试比例与绕过路径

#### 依赖方式
1. **无 `tests/conftest.py`**：全仓 `**/conftest.py` 搜索结果为空，**不存在 conftest 默认设置**。
2. **CI 通过 workflow job 级环境变量全局启用**：
   - `.github/workflows/ci.yml:55` `smoke-e2e` job：`BDF_STUDIO_CI_SYNTH_FIXTURE: "1"`，运行 `tests/test_studio_smoke_e2e.py`（1 文件 / 1 测试函数）
   - `.github/workflows/ci.yml:107` `e2e-full` job：同样设置，经 `scripts/run_e2e_shard.py` 运行全部 `*_e2e.py`（118 文件 / 160 测试函数）
   - `.github/workflows/ci.yml:185` `test` job：同样设置，运行 `pytest --ignore-glob=tests/*_e2e.py` 覆盖全部非 e2e 测试（165 文件 / 1325 测试函数）及 `test_windows_portability.py`
   - 合计：**CI 中 283/283 文件、1485/1485 静态测试函数 = 100% 都在 `BDF_STUDIO_CI_SYNTH_FIXTURE=1` 下运行**。
3. **测试代码显式依赖（静态文本）**：
   - 引用该环境变量的文件：**111 / 283（39.2%）**；这些文件内测试函数 **595 / 1485（40.1%）**
   - 其中测试函数体内直接引用：**212 / 1485（14.3%）**；正面启用 fixture 的测试函数 **205 个**，纯负向/守卫断言（`pop`/`delenv`/`not in os.environ`）**6 个**
   - **显式依赖方式分布**（同文件可多种）：
     - 子进程 env 传参（`env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"` / `dict(os.environ, ...)`）：**87 个文件**（这些文件共 343 个测试；115 个测试函数体内直接赋值），e2e 启动服务器/CLI 子进程时使用
     - 进程内 `monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")`：**25 个文件**（这些文件共 318 个测试；96 个测试函数体内直接调用）
     - 模块级 `os.environ.setdefault("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")`：**1 个文件** `tests/test_m43_generators_library.py:31`（11 个测试）
     - 仅负向/守卫：**7 个文件**（如 `test_fixture_pipeline.py` 中 `delenv` + `pytest.raises(RuntimeError, match="BDF_STUDIO_CI_SYNTH_FIXTURE")`、`test_gpu_acceptance_contract.py:260`、`test_bootstrap_install_api.py:232` 等）
   - 也就是说：**局部显式依赖约四成文件/测试；CI 实际是 100% 全局依赖**，未显式引用 env 的测试在 CI 中也同样处于 fixture 模式。

#### CI 中被绕过的真实引擎路径
证据：`bdf_studio/server/render_service.py:713-730` 中 `if fixture_enabled():` 分支直接替换引擎实例：

| 生产引擎 | fixture 替换 | 受影响路径 |
|---|---|---|
| `SoulXSingerEngine` | `FixtureVocalEngine`（`bdf_studio/engines/fixture.py:44`） | SVS 人声渲染 `render_score`、SVC 翻唱/克隆 `convert_voice`（`render_service.py:4408,4591` provenance 均标记 fixture） |
| `ACEStepEngine` | `FixtureMusicEngine`（`fixture.py:150`） | `TEXT2MUSIC`、`COVER`、`MUSIC_ENHANCE`、`ADD_LAYER`、`vocal_to_bgm`、乐器层 `instrument_layer`、`extract_stem`、`cover_generate`、`text_to_music` 等音乐生成路径（`render_service.py:1957,3634`） |
| `PiperSpeechEngine` | `FixtureSpeechEngine`（`fixture.py:309` 附近） | `SPEECH_GENERATE` 与 speech storyboard 合成 |
| `DemucsStemSeparator` | `stem_separator = None` + `fixture_separate_stems`（FFT 简单分频） | `SEPARATE` 分轨与 stem 提取（`render_service.py:1957,4184,4204,4312,4344`） |
| ACE Music Flash 后端发现/显存管理 | 强制走 acestep / 跳过 VRAM 探测与 shutdown | `video_composer.py:107-110`、`render_service.py:3634,816-827` |
| 异步诊断 | `fixture_mode` 下 `_use_async_diagnostics()` 直接返回 `False`（`render_service.py:773`） | 后台诊断异步路径 |
| 插件宿主 | **不受此 env 控制**，另有 `BDF_STUDIO_CI_PLUGIN_FIXTURE`（`engines/plugins.py:28`） | 需区分，不在本 env 统计内 |

- **例外**：`DiffSingerEngine` 不受该 fixture 替换（`render_service.py:712` 无条件构造；`2023,2427,2470` 仍调用真实 `self.diffsinger_engine`；`3251` 对 `engine_kind == "diffsinger"` 不标 fixture provenance），但真实 DiffSinger 仍受模型/声库可用性约束。
- **真实外部集成测试在 CI 中默认不跑**：`test_real_demucs_integration.py` 需 `BDF_STUDIO_RUN_REAL_DEMUCS=1`（CI 未设）；`test_speech_generator.py::test_real_piper_multispeaker_when_enabled` 需 `BDF_STUDIO_TEST_REAL_PIPER=1`（CI 未设）。

---

### 3. `app.py` 中完全没有测试覆盖的 REST 端点

#### 覆盖判定方法
- 从 `bdf_studio/server/app.py` 精确解析单行 `@app.(get|post|put|patch|delete)("path")`：**294 条唯一 `(method, path)`**（POST 195、GET 48、PATCH 21、DELETE 23、PUT 7）；294 个装饰器行全部解析成功，无 `add_api_route`/`include_router`。`/renders`、`/uploads` 两个 `StaticFiles` 挂载以及 middleware/startup/shutdown 不计入 REST 端点。
- 将每条路由路径转为正则（`{param}` 匹配 f-string 参数表达式/普通段，使用原子分组避免回溯误判），扫描全部 283 个 `tests/test_*.py`，并要求匹配位置附近出现对应 HTTP 方法上下文（`client/httpx/requests.<method>(`、测试辅助 `_<method>(`、`request("METHOD", ...`）。
- 对未出现路径的路由再做尾段关键词与 handler 名反查；仅发现 `ripple_delete_range` 等 handler 名被 CLI/agent 测试直接调用（非 REST 调用）。
- **声明限制**：未运行 pytest 收集（只读约束，避免 `.pytest_cache`/`__pycache__` 等写入）；统计为静态测试函数而非参数化后的实际收集项。通过浏览器 UI 间接触发且测试中无 URL 字面量的调用、以及 CLI/MCP/service 层直调不计为 REST 端点覆盖；动态拼接且无路径字面量的调用可能造成少量静态假阴性。

#### 总数与覆盖率
- `app.py` REST 端点总数：**294**
- 有方法确认测试覆盖：**251（85.4%）**
- 完全没有该 `(method, path)` 测试调用：**43（14.6%）**
  - 其中路径完全未在任何测试中出现：**36**
  - 同路径仅以**其他 HTTP 方法**出现（目标方法从未调用）：**7**

#### 43 个未覆盖端点完整列表（方法 + 路径）

##### A. 路径完全未出现（36）
```text
POST /api/internal/project-updated
POST /api/internal/sound-pool-updated
POST /api/internal/template-library-updated
POST /api/internal/fx-library-updated
POST /api/internal/sample-library-updated
POST /api/internal/speech-storyboard-updated
POST /api/internal/media-updated
POST /api/internal/voice-library-updated
POST /api/internal/instrument-library-updated
POST /api/system/soundfonts/install
POST /api/system/install/cancel
POST /api/desktop/files/open-folder
POST /api/desktop/files/save
POST /api/handoff/package
POST /api/handoff/stems
POST /api/handoff/rendered-vocal
POST /api/projects/{project_id}/samples/{sample_id}/insert-video
PATCH /api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}
DELETE /api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}
POST /api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}/reorder
POST /api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}/duplicate
POST /api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}/move
POST /api/projects/{project_id}/import-vocal-musicxml
POST /api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}/duplicate
POST /api/projects/{project_id}/tracks/{track_id}/vocal-range/delete
POST /api/projects/{project_id}/tracks/{track_id}/vocal-range/move
POST /api/projects/{project_id}/chord-track/clips/{clip_id}/chords
POST /api/projects/{project_id}/editing/ripple-delete-range
POST /api/phonemes/time
POST /api/projects/{project_id}/render/extract-stem
DELETE /api/projects/{project_id}/sound-pool/{entry_id}
GET /api/projects/{project_id}/sound-pool/{entry_id}/audio
POST /api/projects/{project_id}/speech/preview-line
POST /api/diffsinger/catalog/install
DELETE /api/diffsinger/vocoders/{vocoder_id:path}
POST /api/flash/wake
```

##### B. 同路径仅出现其他方法（7，目标方法无调用）
```text
DELETE /api/projects/{project_id}/master-effects/{effect_id}        # 测试仅 PATCH/GET（app.py:2828）
DELETE /api/templates/{template_id}                                 # 测试仅 POST /templates/import 等（app.py:3153）
DELETE /api/unison-presets/{preset_id}                              # 测试仅 GET/PATCH（app.py:3729）
DELETE /api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}  # 测试仅 PATCH/POST（app.py:3896）
DELETE /api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}                # 仅 POST /vocal-clips/paste 等子路由命中（app.py:4471）
DELETE /api/projects/{project_id}/midi-clips/{clip_id}              # 测试仅 PATCH（app.py:4607）
DELETE /api/projects/{project_id}/tracks/{track_id}/notes/{note_id} # 仅 POST /notes/merge 等子路由命中（app.py:4924）
```

> 注：DELETE 路由共 23 条，其中未覆盖 DELETE 端点共 **10 条**（上述 7 条 + `DELETE .../unison/voices/{voice_row_id}`、`DELETE .../sound-pool/{entry_id}`、`DELETE /api/diffsinger/vocoders/{vocoder_id:path}`），占全部 DELETE 端点的 **43.5%**。

---

### 4. 后端盲区 Top 清单（高优先级摘要）

1. **【P0】CI 全量测试被合成 fixture 接管，真实引擎在 CI 中零覆盖**
   - 三个 pytest job 均全局注入 `BDF_STUDIO_CI_SYNTH_FIXTURE=1`（`ci.yml:55,107,185`），覆盖全部 283 文件 / 1485 测试函数；无 conftest，且局部显式依赖仅 111 文件 / 595 测试（40.1%）。
   - `render_service.py:713-730` 将 SoulX-Singer、ACE-Step、Piper、Demucs 全部替换为 `Fixture*Engine`；Flash 发现、SVC 转换、异步诊断路径也被旁路。生产引擎适配、模型/权重加载、采样率/声道/格式契约、真实 provenance 与失败路径在 CI 完全未验证。
   - `test_real_demucs_integration.py` 与 `test_real_piper_multispeaker_when_enabled` 依赖额外环境开关，在 CI 必跳过。
2. **【P0】43/294（14.6%）REST 端点零调用，DELETE 缺口最集中**
   - 10/23 DELETE 端点无测试（见 3.B 及无路径列表中的对应 DELETE）；删除类接口通常涉及项目状态持久化、撤销/事件失效与跨进程通知，回归风险高。
   - 9 条 `/api/internal/*-updated` 通知 webhook 全部未测试，缓存/前端同步失效逻辑无覆盖。
   - Handoff 打包 3 条（`package`/`stems`/`rendered-vocal`）与桌面/系统安装类 4 条（soundfonts install、install cancel、desktop files open-folder/save）未测试。
   - 核心编辑/生成 REST 缺失：`ripple-delete-range`、`phonemes/time`、`vocal-range/delete|move`、`vocal-clips/{id}/duplicate`、`chord-track/.../chords`、`import-vocal-musicxml`、`speech/preview-line`、`render/extract-stem`、`sound-pool/{id}/audio`、`sound-pool/{id}` DELETE、`samples/{id}/insert-video`、unison voice row PATCH/DELETE/reorder、instrument-unison layer duplicate/move、diffsinger catalog install / vocoder delete、flash wake。
3. **【P1】条件跳过面较大：194/1485（13.1%）测试函数至少一种环境下静默跳过**
   - 169 个测试依赖生产前端构建产物，170 个依赖系统 Chrome，本地无 build/Chrome 时大量 e2e 静默跳过；另有 204 处 `pytest.importorskip`（playwright 170、mcp 32 等）。
   - 6 个 FluidSynth 测试依赖本地原生 FluidSynth/SF2；13 个 SoulX 元数据测试依赖外部 `phone_set.json`；Linux `/proc` 测试在 Windows CI 分片必跳过；真实 Demucs/Piper 两个集成测试依赖额外开关。
4. **【P1】真实引擎相关断言易被 fixture 产物“假阳性”掩盖**
   - fixture 输出固定采样率（vocal/music 24 kHz、speech 22.05 kHz）与确定性谐波，真实引擎的采样率（如 48 kHz）、时长边界、失败/超时、模型不可用 fallback（`_resolve_track_vocal_engine` 中 `not self.fixture_mode` 分支）在 CI 中走不到；相关测试即便全绿也不能证明生产引擎契约成立。
5. **【P2】测试结构维护风险**
   - 无 conftest，skip/Chrome/frontend 构建检查、子进程 server 启动与 env 注入在 100+ e2e 文件中重复；skip 条件与 CWD/路径（`ROOT/"frontend/dist/index.html"`、相对 `external/...`）绑定，容易随打包/工作目录漂移。
   - 建议下一步：优先为 10 个未覆盖 DELETE 路由、9 个 internal 通知路由和 handoff 3 路由补 API 级测试；在 CI 增加无 `BDF_STUDIO_CI_SYNTH_FIXTURE` 的引擎契约子集（至少覆盖失败 fallback、格式/采样率与真实引擎 smoke）。

---

## 三、S9 桌面端与安装冷启动审计

**审计方式**：只读静态审计 + 工作区文件实测读取；未写入/修改任何文件，未执行 `cargo test`/`pytest`（避免在仓库生成构建与缓存产物）。
**快照说明（重要）**：审计期间 `src-tauri/src/lib.rs` 被外部并发修改两次（初次读取时为 1339 行 / 2 个 `#[test]`；最终读取为 **1861 行 / 14 个 `#[test]`**，mtime `2026-12-19 17:25:30`）。下列 Rust 行号均以 17:25:30 快照为准；`desktop.py`（14:09:06）、`bootstrap_manager.py`（14:09:06）、`start.ps1`/`start.bat`（12-17 21:13:25）未变。

---

### 1. Top 10 风险清单

| # | 风险点 | 触发条件 | 严重度 | 证据（文件:行号） | 建议修复 |
|---|---|---|---|---|---|
| 1 | **预构建包 / `start.*` 首启“静默失败”：webview 安装失败被吞，`pythonw` 下退化为无窗口后台 HTTP 服务** | 干净 Windows 上运行 `start.ps1`/`start.bat`（release 的 `BDFStudio-*-windows-prebuilt-ui.zip` 官方启动方式）：基础依赖装好后，`pip install -e ".[desktop]"` 因网络/代理失败，或 WebView2 Runtime/.NET 缺失。`start.ps1` 不检查 `pip` 退出码；`start.bat` 重定向输出不检查 `errorlevel`。随后 `pythonw -m bdf_studio.desktop` 中 `_load_webview()` 返回 `None` → `_fallback_to_web(..., open_browser=False)` 启动 uvicorn 并永久阻塞，无窗口、无浏览器、无提示；`start.ps1` 只 Sleep 800ms 查 `HasExited`，进程仍在 → 误报“Desktop is running in the background”。 | **高** | `start.ps1:179-186`（安装无退出码检查）、`start.ps1:206-217`（800ms 存活检查）；`start.bat:98-100`（`>nul 2>&1`）、`start.bat:108-123`；`bdf_studio/desktop.py:1624-1631`（`_fallback_to_web` 不打开浏览器）、`desktop.py:1640-1642`（无 webview 走回落）；`.github/workflows/release.yml`（预构建 zip 含 `start.bat`/`start.ps1`） | 安装后强制验证 `import webview`，失败必须 fail-fast 并给中文提示；回落浏览器模式时强制 `open_browser=True` 且写明显日志/弹窗；启动前检测 WebView2 Runtime 缺失并提示安装；把 800ms 存活检查换成等待“后端就绪/窗口创建”信号，不要只看进程存活。 |
| 2 | **Tauri 侧车端口 TOCTOU + 健康探测只认 HTTP 200、不校验服务身份；ACL 信任任意 127.0.0.1 端口** | `pick_free_port()` 先 bind `127.0.0.1:0` 后立即释放，Python 侧车数秒后才绑定；若端口被本机其他进程抢占且对 `/api/health` 返回 200，`probe_health` 只比对状态行即判“就绪”并导航主窗口到该地址。Tauri 能力文件对 `http://127.0.0.1:*`/`localhost:*` 开放全部 desktop 命令（含 `get_desktop_token`、文件对话框、子窗口、`reveal_path`），该页面可直接调 IPC。`bind(0)` 失败时回退固定 8787 进一步放大冲突面。 | **中** | `src-tauri/src/lib.rs:271-278`（pick→release）、`lib.rs:591-605`（先选端口后 spawn）、`lib.rs:509-533`（仅检查 `HTTP/1.1 200`/`HTTP/1.0 200`）、`lib.rs:695-701`（探测成功即导航）；`src-tauri/capabilities/default.json:7-12,14-33`（任意 localhost 端口 + 全部命令）；`tauri.conf.json:5`（identifier）、`tauri.conf.json:28-30`（`"csp": null`） | 启动时生成每实例随机 nonce 并通过环境变量传给侧车，`/api/health` 返回 nonce，Rust 探测校验响应体；Python 严格绑定指定端口失败即退出；把窗口 ACL 收敛到单次启动的端口/nonce（命令内校验）；避免 `bind(0)` 失败静默回退 8787 或回退时反复重试。 |
| 3 | **60s 启动超时路径不终止子进程；就绪后无侧车存活监控与崩溃恢复** | 冷启动超过 60s（staging 全量删除 `__pycache__`/`*.py[co]` 后首次导入、AV 实时扫描、慢盘）→ 超时只把状态置为 0.9 报错并返回，**不调用 `kill_child_process`**，挂起/慢启动的 python 继续占端口与内存直到用户点“重试”或关窗。反过来，就绪后 supervisor 线程立即返回，若侧车之后崩溃/OOM，状态仍 `ready=true`、无错误提示、无自动重启，前端只能表现为网络异常。 | **中** | `lib.rs:675-713`（`timeout=60s`；708-712 仅 `set_status` 后返回）；`lib.rs:695-706`（就绪后线程 return，无后续看护）；`scripts/stage_tauri_windows_runtime.py:75-86,173`（清理全部字节码缓存）；`lib.rs:561`（仅在下次重试/启动开头 kill） | 超时分支先 kill 子进程并记录 tail；supervisor 改为常驻监视线程（就绪后继续 `try_wait`，退出时 `set_status(ready=false, error=...)` 并可自动重启一次）；首启保留预编译 `__pycache__` 或提高首启超时；错误文案附日志路径。 |
| 4 | **孤儿进程风险：Job Object 在 spawn 之后才 assign，失败仅写警告；pywebview 模式完全没有 Job** | Tauri 模式：`cmd.spawn()` 后才 `AssignProcessToJobObject`，存在窗口期；若 app 被强杀（任务管理器/崩溃）或 `AssignProcessToJobObject` 失败（受限/嵌套作业环境、权限），仅记录 “Warning: failed to bind sidecar to Job Object” 并继续，强制结束/崩溃后 python 及后代 ffmpeg/pip 成为孤儿。pywebview 模式（start 脚本/快捷方式）：所有渲染与 bootstrap 子进程仅用 `CREATE_NEW_PROCESS_GROUP|CREATE_NO_WINDOW`，无 Job；退出时 `server.should_exit=True` 后 join 12s，daemon 线程随进程硬终止，运行中的 ffmpeg/pip 不在 12s 内协作取消就会残留。 | **中** | `lib.rs:138-205`（Job 实现）、`lib.rs:239`（初始化）、`lib.rs:629-654`（先 spawn 后 assign，645 起失败仅警告）、`lib.rs:664-665`；`desktop.py:1721-1731`（`webview.start` 后 finally：`should_exit` + `join(12s)`）；`bdf_studio/engines/processes.py:102-140,178-181`（taskkill / popen_kwargs 无 Job）；`bdf_studio/server/app.py:793-804`（协作式 shutdown） | Windows 用 `CREATE_SUSPENDED` 创建 → `AssignProcessToJobObject` → `ResumeThread`（或 `PROC_THREAD_ATTRIBUTE_JOB_LIST`）；assign 失败终止子进程并报错，禁止继续；pywebview 模式同样为自身/子进程建立 `KILL_ON_JOB_CLOSE` Job 或用 Job 包住渲染子进程；关闭时显式 `taskkill /T` 全部登记子进程。 |
| 5 | **无单实例保护：双开/文件关联打开产生双份侧车并发写同一数据目录** | 用户双击两次图标，或双击 `.ustx/.svp/.bdfproj/.bdf_studio` 文件关联（每个实例各自启动）：两个 `bdf-studio.exe` 各自 `pick_free_port` 启动独立 python 侧车，共享 `%LOCALAPPDATA%\studio.bdf.workstation\BDFStudioData` 下的 projects、`desktop_state.json`、`runtime/server.json`。且 `retry` 与旧 supervisor 的 generation 检查只在循环顶部，存在旧线程覆盖新 `shared.child` 句柄的竞态窗口。 | **中** | `lib.rs:271-278,551-561`（每实例随机端口、无单实例检测）、`lib.rs:629-663`（child 存储与 generation 检查 677 的竞态窗口）；`src-tauri/Cargo.toml`（无 single-instance 插件）；`tauri.conf.json:46-60`（fileAssociations）；`bdf_studio/core/service_discovery.py:63-87,90-106`（共享 `server.json` 读写/清理） | 引入 `tauri-plugin-single-instance` 或命名 Mutex/文件锁，二次启动把文件参数转交首实例；避免共享 `server.json` 覆盖（按实例端口写/退出仅按 PID 清理，已有 PID 比对继续保留）；给 child 槽位加 generation 校验后再写入。 |
| 6 | **非 ASCII 用户名/长路径冷启动未经端到端验证；原生工具链 CJK 缓存回退可能静默失效；删 pycache 放大首启耗时** | 中文用户名（`C:\Users\李家华\AppData\Local\BDF Studio\...`，NSIS `currentUser` 默认装到 `%LOCALAPPDATA%\BDF Studio`）：Rust 仅单测字符串剥离 `\\?\`；CI 真实安装 smoke 运行在 ASCII 用户路径（`runneradmin`/`RUNNER_TEMP`）。`configure_torch_compile_cache` 在 `%ProgramData%` 与盘根均不可写探测失败时，`cache_dir = chosen or candidate` 静默退回 CJK 路径，Triton/MSVC 可能生成坏路径；staging 只从 `E:\BDF Studio` 构建并全删 `__pycache__`，AV 扫描下首启导入慢（叠加风险 3）。 | **中** | `lib.rs:25,111-130,1320-1340`（字符串单测）、`lib.rs:1775-1840`（前缀边界单测）；`bdf_studio/core/platform_utils.py:539-577`（552 CJK 检测、574 静默回落）；`scripts/stage_tauri_windows_runtime.py:75-86,173,184-186`；`.github/workflows/ci.yml:311-393`（smoke 用 RUNNER_TEMP 路径） | CI 增加中文用户名/含空格与长路径的安装+冷启 smoke；缓存无可用 ASCII 路径时记录警告/禁用而不是静默使用；阈值 248 与 Python/FFmpeg/原生库实测对齐；不要全局删除 site-packages 预编译 pyc，或在安装器 post-install 预热一次导入。 |
| 7 | **pywebview 模式健康探测受系统代理影响，可能误报“15s 未响应”** | Windows 用户启用系统代理/`HTTP_PROXY`/`ALL_PROXY` 且未把 `127.0.0.1` 加入绕过列表：`_wait_server_ready` 用 `httpx.get()`（默认 `trust_env=True`）探测回环健康检查，请求被送往代理导致 15s 超时，界面显示后端启动失败错误页（实际服务正常）。Tauri Rust 原生 TcpStream 探测不受影响，仅 `desktop.py` 启动链路受影响。 | **中** | `bdf_studio/desktop.py:629-648`（629 超时 15s、636 `httpx.get`）；`desktop.py:651-663`（失败即加载错误页） | 探测使用 `httpx.Client(trust_env=False)` 或 `httpx.get(..., trust_env=False)`；同时缩短单次超时并保留后端线程存活判断；错误文案区分“端口未监听”与“代理干扰”。 |
| 8 | **发现文件在 uvicorn 真正监听前写入；启动失败后残留错误端口直到用户关窗** | `desktop.py` 在 `server_thread.start()` 后立即 `write_loopback_discovery`，此时 uvicorn 尚未绑定；若端口竞争/启动异常导致线程死亡，`_navigate_to_app_when_ready` 显示错误页但桌面进程继续存活，`finally` 清理不会执行，`<data>/runtime/server.json` 持续指向死端口且 PID 存活。CLI/MCP 兄弟进程按 `server.json` 端口连接失败。 | **中** | `bdf_studio/desktop.py:1673-1676`（先写发现文件）、`desktop.py:629-648,651-663`（线程死亡→错误页）、`desktop.py:1723-1731`（清理仅在退出 finally）；`bdf_studio/core/service_discovery.py:63-77,90-106`（按 PID 判断存活） | 等 uvicorn 真正绑定成功（lifespan/startup 回调或探测端口可连）后再写 discovery；启动失败分支立即 `clear_loopback_discovery()` 并更新状态；清理时校验端口/PID 与实例标识。 |
| 9 | **脏数据关闭保护超时直接强退：Tauri 2.5s（双击 4s 内）、pywebview 5s，静默丢弃未保存修改** | 有未保存修改时点关闭：Tauri `trigger_main_close_flow` 只等 25×100ms=2.5s 前端 JS ack，超时即 `force_exit_app` 杀侧车并退出；4s 内再次触发关闭直接强退。前端繁忙/渲染崩溃/`eval` 失败时用户无确认即丢失项目修改。pywebview 模式 `_evaluate_close_hook` 5s 超时后 `hook_accepted=False` → `resolve_close_request("close")` 直接 `destroy`，同样丢弃脏数据。 | **中** | `lib.rs:470-507`（484-505 2.5s 后 `force_exit_app`）、`lib.rs:453-468`（杀子进程+退窗）、`lib.rs:1123-1157`（resolve_close 直接 20ms 后强退）、`lib.rs:1192-1216`；`bdf_studio/desktop.py:1228-1246`（join 5s）、`desktop.py:1248-1266`（失败即 resolve close）、`desktop.py:1311-1344`（`destroy()`）；`src-tauri/splash/index.html:249-253`（关闭按钮） | 超时后不要静默强退：保留窗口并显示“界面无响应”提示或调用原生确认对话框（`tauri-plugin-dialog` 已引入）；退出前自动保存恢复草稿；仅把“重复点击关闭”视为用户明确强退。 |
| 10 | **`bootstrap_manager` 安装进程无超时、无独立作业绑定；取消等待 6s 存在 `running` 残留窗口** | 模型/依赖安装（`scripts/bootstrap_models.py` + pip/torch 下载）运行中：子进程只靠继承父侧车 Job 兜底（若风险 4 的 Job 绑定失败或 pywebview 模式无 Job，关闭/崩溃后 pip 继续后台下载占网占盘）；`_run_process` 无任何执行超时，网络卡住会永久 `running`；`cancel()` `join(6s)` 后若线程仍活且已换新进程才二次 kill，状态可能在一段时间内停在 “running/Cancelling”。 | **低** | `bdf_studio/server/bootstrap_manager.py:183-260`（242 `daemon=True`、247 `thread.start`）、`bootstrap_manager.py:262-343`（276-287 `Popen`、278 `cwd=self.repo_root`、320 `proc.wait()` 无超时）、`bootstrap_manager.py:348-377`（361 `join(6s)`）；`bdf_studio/engines/processes.py:178-181`；`bdf_studio/server/app.py:793-804`（shutdown 调用 `bootstrap_manager.cancel`） | 为安装子进程显式创建 `KILL_ON_JOB_CLOSE` Job（不依赖父级继承）；增加空闲输出超时/总超时；取消后状态置为 `cancelling` 并二次确认进程树已清；在 `desktop.py` 退出路径显式调用终止树逻辑。 |

#### 补充发现（Top 10 之外）

- **打包资源缺 `frontend/dist` 时无恢复页面**：`resolve_runtime_paths` 只校验 `python.exe` 与 `bdf_studio` 目录（`lib.rs:328-345`），未校验 `frontend/dist/index.html`；而 `app.py:6888-6893` 仅在 `dist.exists()` 时挂载静态资源。若 staging/安装损坏，`/api/health` 仍返回 200 → Tauri 判就绪并离开 splash，用户看到 FastAPI 404，无重试/日志入口。
- **日志目录/日志写入失败被静默忽略**：`lib.rs:320` 忽略 `create_dir_all(&log_dir)` 错误，`lib.rs:265` 忽略日志文件打开失败；此时出错页“打开日志目录”按钮也失败，且前端 `.catch(() => {})` 吞掉错误（`splash/index.html:334,338`），故障诊断信息丢失。
- **正面已核实的恢复/防护措施**：splash 提供状态轮询、错误框、重试（`retry_backend_start`）与打开日志目录按钮（`splash/index.html:249-260,321-339`）；提前退出错误包含最后 6 行日志（`lib.rs:683-691`）；缺运行时给出明确重装文案（`lib.rs:374`）；`start.ps1` 正确设置 UTF-8 并在探测命令处临时放宽 `ErrorActionPreference`（`start.ps1:33-39,54-72`）；`bootstrap_manager` 对安装 URL 做 HTTPS 主机白名单校验（`bootstrap_manager.py:62-78`）；CI 真实安装 smoke 验证 Job Object 强杀清理与热覆盖升级（`.github/workflows/ci.yml:319-393`）。

---

### 2. 现有测试覆盖情况与缺口

**Rust 侧（`src-tauri/src/lib.rs`，17:25:30 快照）：当前 `#[test]` 共 14 个**（初次读取时为 2 个，审计期间被外部并发增补）：

- ACL/命令授权：localhost/local/子窗口允许、不可信远程拒绝（1 个）
- `strip_windows_verbatim_str` / `strip_windows_verbatim_prefix` CJK/UNC/长度边界/非 UTF-8（2 个）
- `pick_free_port` 返回避开当前占用且可绑定的端口（1 个）
- `probe_health` 接受 HTTP 200 / 拒绝非 200 与关闭端口（2 个；均使用 `/api/health` 固定响应 stub）
- `stream_child_pipe` UTF-8 分行与非 ASCII 日志文件、读错误保留完整行（2 个）
- `push_log` 队列上限淘汰/文件保留、空行/缺目录/锁中毒容错（2 个）
- `kill_child_process` 杀运行中子进程并清槽、空槽/锁中毒容错（2 个）
- `set_status` 正常/0 端口/锁中毒（1 个）
- `parse_filter_extensions` 多模式去重（1 个）

**Rust 覆盖缺口（高价值未覆盖路径）**：
- `resolve_runtime_paths`：bundled 资源布局命中/回退、`resources/runtime` 双候选、缺运行时错误、非 ASCII `resource_dir`、缺 `frontend/dist` 校验。
- `spawn_backend_supervisor` 全生命周期：generation 取消、重试与旧线程竞态、提前退出错误文案与 tail、**60s 超时未杀子进程**、就绪后崩溃无监控。
- `SidecarJobObject` 的 assign 成功/失败分支与 `KILL_ON_JOB_CLOSE` 行为；spawn 到 assign 窗口期（目前仅靠 CI 外部 smoke 覆盖正常路径）。
- `trigger_main_close_flow`/`force_exit_app`/`desktop_resolve_close` 脏关闭 2.5s/4s 强退、双弹窗/取消状态机；`desktop_open_subwindow`（port=0 错误、project 参数未 URL 编码，对比 `desktop.py` 的 `quote()`）与 `open_startup_log_dir` 失败路径。
- `find_repo_root_fallback`、`probe_health` 响应体身份校验（目前不存在该功能）。

**Python / 脚本 / CI 侧现有覆盖**：
- `tests/test_desktop_shell.py`（约 30 个用例）：窗口管理器生命周期、关窗握手/取消/回退、真实 uvicorn 健康检查后导航、splash 与错误页、DWM 暗色标题栏、文件对话框参数等。
- `tests/test_desktop_runtime.py`（11 个）：日志轮转/UTF-8/stdio 捕获、日志尾读取、快捷方式计划与 PowerShell 转义。
- `tests/test_desktop_state.py`：状态原子读写、防抖、损坏回退、多屏几何归一化。
- `tests/test_windows_portability.py`：`test_start_bat_and_start_ps1_contracts`（仅对脚本文本做 token 断言，不实际执行）、`test_strip_and_sanitize_windows_verbatim_paths`、`taskkill` 调用等；CI Windows job 运行该文件（`ci.yml:239`）。
- `tests/test_bootstrap_install_api.py`：安装管理器进度/冲突/失败/取消/环境 UTF-8，以及 `bootstrap_models.py` 行为。
- CI `build-tauri-windows`（`ci.yml:276-393`）：执行 `cargo test`、真实 NSIS 安装 + WebView2 CDP smoke、Job Object 强杀清理与热覆盖升级验证。
- **Python/脚本侧缺口**：`_wait_server_ready` 在代理环境变量下的行为无测试；端口绑定失败/发现文件残留、`_fallback_to_web` 无浏览器回落、`start.ps1`/`start.bat` 真实冷启执行（含 `pip install` 失败、缺 WebView2、CJK 路径）均无自动化测试；`bootstrap_manager` 无超时/无 Job 场景未测试。

---

### 3. 审计边界与判定

- 已核实的检查：逐行阅读 `src-tauri/src/lib.rs`（最终 1861 行快照，含全部测试模块）、`bdf_studio/desktop.py`（1767 行）、`bdf_studio/server/bootstrap_manager.py`（377 行）、`start.ps1`、`start.bat`，以及配套的 `platform_utils.py`、`engines/processes.py`、`service_discovery.py`、`desktop_logging.py`、`server/app.py` 关键片段、`tauri.conf.json`、`capabilities/default.json`、`hooks.nsh`、`stage_tauri_windows_runtime.py`、`splash/index.html`、CI 工作流与相关测试文件清单。
- 未执行/未验证：未运行 `cargo test`、`pytest` 或真实安装/冷启动 smoke（只读限制与并发修改导致测试结果可能变化）；非 ASCII 用户名路径的端到端行为、WebView2 Runtime 缺失时的具体 pywebview 报错形态为基于代码路径的推断，未在真机复现。
- **审计结论**：发现 1 项高危、8 项中危、1 项低危冷启动与侧车进程生命周期缺陷，需按优先级在发版前修复高危与关键中危项。
