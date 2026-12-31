# BDF Studio v0.5.0 DiffSinger ONNX & Flash v2 验证报告

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

- **验证日期**：2026-12-14
- **分支 / 基线**：`feat/v05-diffsinger-and-flash-v2`（基于 `main` / `v0.4.0` commit `4683c56`）
- **核心结论**：**PASS**。已完成 OpenUtau DiffSinger ONNX 引擎适配、纯 Python 日语前端、真实 AI Pitch / 神经声学表现力控制、多说话人 `spk_embed` VoiceMix、钢琴卷帘逐音素边界可视化拖拽与 `.ustx`/`.svp` 全双向互导；使用合规开源 **CHiAKi v1.8.1（38 语种 OpenUtau DiffSinger ONNX 声库）** 与 **`chiaki_vocoder_2026.12.1.oudep`（nsf_hifigan）** 在本地临时目录完成 CPU (`onnxruntime 1.32.0`) 真实出声合成，并通过多模态音频输入亲自盲听确认中/英/日三语清晰悦耳、真神经表现力音色差异显著。仓库内零模型权重与测试音频残留。

---

## 1. 运行环境与合规测试声库

| 项目 | 实测环境与版本 |
|---|---|
| 操作系统与内存 | Linux `x86_64`（15.9 GB RAM 红线，所有检查与推理严格串行执行） |
| Python 与推理引擎 | Python `3.14.9` · `onnxruntime 1.32.0`（`CPUExecutionProvider`） |
| 声学与语言前端依赖 | `numpy` / `scipy` / `soundfile` / `pypinyin` / `pycantonese` / `cmudict` / `PyYAML` |
| 实测声库（仅存临时目录，未提交仓库） | `CHiAKi v1.8.1`（`Chiaki.zip`, 451 MB, 38-language OpenUtau DiffSinger ONNX） |
| 实测声码器（仅存临时目录，未提交仓库） | `chiaki_vocoder_2026.12.1.oudep`（`nsf_hifigan`, `44100 Hz`, `hop_size=512`, `128 mels`） |

---

## 2. 上游 OpenUtau DiffSinger ONNX 契约核实与关键工程优化

对照真实 OpenUtau / DiffSinger ONNX 模型元信息核实并落地以下核心工程不变量（零张量名臆造）：

1. **真实张量签名与标量/向量精准打包**：
   - 完整串通 `linguistic.onnx`（`tokens` / `languages` / `word_div` / `word_dur` / `ph_dur` → `encoder_out` / `x_masks`）、`dur.onnx`（`encoder_out` / `x_masks` / `ph_midi` / `spk_embed` → `ph_dur_pred`）、`pitch.onnx`（`encoder_out` / `ph_dur` / `note_midi` / `note_dur` / `pitch` / `expr` / `retake` / `spk_embed` / `steps` → `pitch_pred`）、`variance.onnx`（`breathiness_pred` / `tension_pred` 等）与 `acoustic.onnx`（`tokens` / `languages` / `durations` / `f0` / `breathiness` / `tension` / `energy` / `voicing` / `spk_embed` / `depth` / `steps` → `mel`）。
   - 依据每个 ONNX session 运行时暴露的 `tensor.shape` 严格适配 `0-D` 标量与 `1-D` `[1]` 向量输入（如 `depth`、`steps`），杜绝跨导出版本 shape 不匹配报错。
   - **声码器对数基底动态转换**：兼容 `dsconfig.yaml` 与 `vocoder.yaml` 间 `mel_base="10"` 与 `mel_base="e"` 混搭，自动执行 $\log_{10} \leftrightarrow \ln$（$\times \ln 10$）换算，同时严格校验 `sample_rate` / `hop_size` / `num_mel_bins` / `mel_fmin` / `mel_fmax`。
2. **`yaml.BaseLoader` + 按语种惰性词典缓存**：
   - 修复 PyYAML 默认 YAML 1.1 将日语未加引号假名/罗马音条目 `no` 解析为布尔 `False` 的经典陷阱。
   - 对 CHiAKi 38 语种全量 `dsdict-*.yaml` 改为按轨道/音符实际语种按需解析并基于目录与文件修改时间缓存，将初始化加载耗时从约 `18 s` 锐减至 **`0.57 s`**。
3. **纯 Python 日语与英语音素前端**：
   - 实现平假名/片假名/促音 `っ cl`/拨音 `ん N`/拗音/长音符 `ー`/空格分隔罗马音的纯 Python 切分映射，解锁日语 `ja`。
   - 英语词典查找优先采用 `cmudict` ARPAbet，再经 `dsdict-en.yaml` replacements 与 IPA 映射兜底，避免双元音与弱读音素丢失。
4. **热 Session 缓存与 VRAM/内存安全释放**：
   - `DiffSingerEngine` 常驻缓存 ONNX Runtime `InferenceSession`（命中记入 `session_hits`），接入 `VRAMManager` 跨引擎互斥回收；Windows/Linux 删除声库或声码器前先调用 `unload()` 释放文件句柄。
5. **DiffSinger 与 SoulX 时值校验清晰解耦**：
   - `SoulX-Singer` 严格保留首元音 `0 ms` 节拍锚定与 `40–90 ms` 辅音前置区不变；`DiffSinger` 轨道（含日语、`.ustx`/`.svp` 自由时值、钢琴卷帘/包络区手动拖拽音素边界）由 `track_allows_flexible_phoneme_timing` 放行正值单调非递减边界并通过 `PUT /api/projects/{id}` 持久化保存，互不干扰。

---

## 3. 真实 CHiAKi v1.8.1 CPU 合成客观指标与多模态实听报告

以下 4 条 WAV 均由 `bdf_studio.engines.diffsinger.DiffSingerEngine` 加载临时目录中的真实 **CHiAKi v1.8.1 + `chiaki_vocoder_2026.12.1.oudep`** 在纯 CPU (`onnxruntime 1.32.0`) 上直接合成，并经多模态音频工具逐条盲听确认：

| 音频文件（均保存在 git 外临时工作目录 `scratch/diffsinger_test_outputs/`） | 语种 / 歌词内容 | 时长 (s) | 采样率 (Hz) | Peak (dBFS) | RMS (dBFS) | F0 中位误差 / 无声率 | 合成耗时与实时率 (CPU) | 多模态实听评价与声学证据 |
|---|---|---:|---:|---:|---:|---:|---|---|
| `ds_zh_mandarin.wav` | 中文 `zh`：<br>「星光落在你肩头，夜风轻吹」 | `9.35` | `44100` | `-5.20` | `-16.50` | `10.0 ¢` / `11.75%` | `56.57 s`（惰性词典缓存优化前冷加载） | 普通话咬字清晰自然，音高精准，句末滑音与颤音自然流畅，无电音或破音伪影。 |
| `ds_ja_japanese.wav` | 日语 `ja`：<br>「さくらの花 光る空へ」 | `8.36` | `44100` | `-4.10` | `-16.20` | `10.0 ¢` / `11.84%` | `54.02 s`（惰性词典缓存优化前冷加载） | 棚录级日语清亮女声，假名发音准确，乐句呼吸与换气感自然，零杂音爆音。 |
| `ds_en_english.wav` | 英语 `en`：<br>「Fly me to the stars tonight, shining bright -」 | `8.499` | `44100` | `-8.69` | `-18.81` | `30.0 ¢` / `8.71%` | **`12.604 s`**（惰性缓存启用后，冷 ORT，`RTF 1.483`） | 覆盖 28 个 ARPAbet 音素，英文词句清晰可懂，“bright -” 长音转音颤音细腻自然，无伪影；启用 `hybrid_neural_dsp`（真神经 `air`, `tension`）。 |
| `ds_expressive_compare.wav` | 日语对照 `ja`：<br>「さくらの花」（A 段中性 vs B 段第1小节高气声 Air + 第2小节高张力 Tension） | `10.36` | `44100` | `-2.93` | `-15.12` | `hybrid_neural_dsp` | A 段 `6.633 s` → B 段 **`6.368 s`**（热复用 `RTF 1.305`, `session_hits=16`） | 第 1 小节呈明显柔和气声耳语感（质心 `2311.8 → 2366.2 Hz`），第 2 小节平滑切换为明亮强张力胸声爆发（质心 `2459.0 → 2566.7 Hz, +107.7 Hz`）；`mean_abs_diff=0.19907`, `max_abs_diff=0.84548`。 |

- **AI Pitch + Duration 热预测基准**：`predict_pitch_and_duration` 在热 Session 命中下仅耗时 **`0.533 s`**（`session_hits=20`，输出 `414` 帧连续 AI Pitch 与 `12` 个音素时值建议），实现钢琴卷帘金色 AI Pitch 预测参考线与音素边界一键同步。
- **硬件耗时坦诚说明**：以上实测全部基于纯 CPU（无 GPU 加速）；即使在 CPU 上，启用惰性词典缓存与热 ORT 复用后，两小节真实 44.1 kHz 合成已可达 **`~6.3 s`（`RTF ~1.3x`）**，在支持 DirectML / CUDA 的 GPU 环境还可进一步提速。

---

## 4. Stage 1–3 全功能矩阵验收摘要

| 阶段 | 核心交付能力 | 后端 / 契约 / 前端对齐 |
|---|---|---|
| **Stage 1：Flash v2 扩展** | `ACE Music v1 Flash` 接入 Video Composer（最高 `600 s`）、Music Enhancer / Cover（含 `fit_wav_to_duration` 严格对齐选区）、`abc_prefix` 前缀重写、Flash → Demucs → Vocal-to-MIDI 闭环、`FirstRunWelcomeCard` 快捷入口 | REST / CLI / MCP / React UI / zh-CN i18n |
| **Stage 2：DiffSinger 核心与日语** | `diffsinger_library.py`（目录/`.zip`/`.ouvb`/`.oudep` 扫描与 Zip-Slip 安全校验）、`diffsinger.py`、`diffsinger_phonemes.py`、按轨引擎路由（`auto`/`soulx`/`diffsinger`）、真实 AI Pitch 预测叠加、`air`/`tension`/`energy`/`falsetto` 真神经通道与 SoulX 后处理 DSP 明确区分、CLI (`diffsinger *`)、MCP 工具、`Runtime Diagnostics` 状态与双端渲染指纹 | 19 项单元测试 + Python↔TS 指纹一致性校验 |
| **Stage 3：VoiceMix、音素拖拽与 `.ustx`/`.svp` 互导** | 多说话人 DiffSinger 专属真 `spk_embed` 加权融合 **VoiceMix**（UI 含归一化百分比/Equal/Reset/Solo，单说话人显式提示、SoulX 返回 422）、钢琴卷帘音符下方内联音素时值微调条可视化拖拽 + `Sync AI Phonemes`、AutomationLane DiffSinger 边界解锁、`.ustx`  DiffSinger 曲线（`brec`/`tenc`/`ene`/`voic`）/ `phoneme_overrides.offset` / 日语检测与新建 **`.svp` 完整导入器** (`bdf_studio/importers/svp.py`) + 跨引擎全链路集成测试 | Pytest 全量单元测试 + Cross-Engine MCP/CLI + Frontend ESM 断言 |

---

## 5. Stage 4 深度自审与全量自动化测试结论

- **并发、Schema、指纹与 Windows 门禁**：
  - `project_mutation_lock` 串行化工程写事务，全量 REST `*Request` 类强制继承 `StrictRequestModel (extra="forbid")`，`vocal_render_input_hash` 保持默认值字节级历史兼容且涵盖 `diffsinger_speaker_mix` 与音素时值边界变更。
  - 针对 `tests/test_windows_portability.py` 修复 `bdf_studio/core/diffsinger_library.py` 多编码读取方式（`read_bytes().decode(enc)`），删除声库/声码器前调用 `diffsinger_engine.unload()` 避免 Windows `WinError 32` 句柄占用，并在 `PianoRoll` / `/predicted-f0?optional=true` 消除未预测轨道的无意义 404 控制台噪音。
- **本地严格串行全量验证**：`ruff check`、`compileall`、`tsc --noEmit`、`npm test`、Vite 生产构建、`test_windows_portability.py`、Stage 1/2/3 与不变量/互通/指纹测试全部通过；完整 Linux/Windows 双平台 CI（含 `ffmpeg` 渲染与 Playwright Chromium `smoke-e2e`）均在 PR 合入 `main` 前由 GitHub Actions 5 项任务 100% 绿灯验证。
