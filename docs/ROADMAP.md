# BDF Studio → BDF Studio 战略路线图与架构演进决策（v0.3–v0.5 落地 → v0.6 真机与内核打磨 → Tauri v2 与品牌正式版）

- **文档日期**：2026-12-16
- **当前基线**：
  - `feat/gpu-runtime-4070s-tuning`（基于 `0aab5c3`，保持 `v0.5.0` 版本号）：在真实 Windows RTX 4070 Super 12 GB（Ada Lovelace `SM 8.9`）上完成四大引擎实测剖析、多模态静默盲听定版、第二层内核级提速与 12 GB 紧显存跨服务切换闭环验证，以及无界面 Windows 中文空格路径 / DirectML / QA 回归（`P1-04`、`P1-09`、`P1-11`、`P1-12`、`P2-07`）：DiffSinger CUDA 热 HQ-20 降至 **`573.3 ms`**（`RTF 0.071`，较 CPU 快 `8.9x`）、Draft-8 降至 **`350.1 ms`**（DirectML 逐模型兜底实现 `2072.9 ms` HQ-20 / `889.9 ms` Draft-8）；SoulX-Singer 通过非因果 SDPA 与原生 BF16 + FP32 声码器/Whisper 隔离实现 SVS 热推理 **`1893.1 ms`**（`-31.7%`，显存低于 FP32）、SVC 热推理 **`1757.4 ms`**（`-33.6%`，修复 BF16 Whisper 崩溃），晋升为 `SM >= 8.0` 默认配置；ACE-Step 1.5 通过自适应 offload 与动态显存门禁解除 12 GB Windows 桌面误拦截，自动驻留显存下热生成提速 `3.6x–5.9x`（端到端 `t2m` `2.49 s` / HTTP `1.82–1.90 s`、`repaint` `3.03 s`、`vocal2bgm` `3.99 s`）；详见 [docs/gpu_4070s_perf_validation/REPORT.md](gpu_4070s_perf_validation/REPORT.md)。
  - `feat/runtime-perf-and-qa-batch3`（合入 `main`，暂保留 `v0.5.0` 标签供对照）：完成四大引擎推理 Runtime 确定性加速与异步诊断解耦（ACE-Step 1.5 常驻热 Worker 与精度/NaN 回退、DiffSinger ORT CUDA `HEURISTIC`/IO Binding/CPU 线程与 `Draft (8)`/`Balanced (12)`/`HQ (20)` 预设/句级增量缓存、SoulX 无损加速与保守精度保险丝、跨服务 Flash 显存释放协同），并清零 QA Batch 3 尾项（`P1-04`、`P1-09`、`P1-11`、`P2-01` 日语汉字前端、`P2-02`、`P2-05`/`P2-06`、`P2-07`），经 CHiAKi v1.8.1 CPU 实测（`threads=4` 无损提速 `10.6%`，`Draft 8` 步实现 CPU `RTF 0.921x`，句级缓存编辑提速 `49.8%`）及多模态盲听确认（[docs/perf_and_qa_batch3_validation/REPORT.md](perf_and_qa_batch3_validation/REPORT.md)）。
  - `feat/phase3-phase4-bdf-studio-tauri`（合入 `main`，暂保留 `v0.5.0` 标签给 Devin Cloud Windows QA 对照，待 QA 回流后统一切换正式版本 tag）：已完成 **Phase 3 核心内核/开箱（Track 3A & Track 3C SoundFont）** 与 **Phase 4 独立品牌重塑 & `Tauri v2` 零黑框桌面端（Track 4A & Track 4B）** 全量开发、CHiAKi v1.8.1 CPU 实听盲测与 CI 自动化安装包构建（[docs/bdf_studio_phase3_phase4_validation/REPORT.md](bdf_studio_phase3_phase4_validation/REPORT.md)）。
  - `v0.5.0`（commit `261b15c`，PR #18 已合入 `main` 并打标发布 GitHub Release 三件套，5/5 GitHub Actions CI 全绿）：完成 OpenUtau DiffSinger ONNX 精准 SVS / 日语前端 / AI Pitch / 真神经表现力 / VoiceMix / 钢琴卷帘音素拖拽 / `.ustx` & `.svp` 互通 + `ACE Music v1 Flash` v2 全场景扩展，并通过真实 CHiAKi v1.8.1 CPU 多语种盲听验证（[docs/diffsinger_v05_validation/REPORT.md](diffsinger_v05_validation/REPORT.md)）。
  - `v0.4.0`（Track A `ACE Music v1 Flash` 本地 ABC 曲谱成曲工作流 + Track B `SoulX-Singer` 常驻 GPU 热引擎与默认歌唱体验重构）已通过物理 NVIDIA Tesla T4 实机验证与多模态盲听确认（[docs/gpu_v04_validation/REPORT.md](gpu_v04_validation/REPORT.md)）。
  - `v0.3.0`（`M1–M6` 全量里程碑：原生桌面化、发音/和声/快捷键、Bus/Freeze/响度/对象吸附、Video 变换与 MV 模板、VST3/AU 托管、外部 DAW 交接与 MIDI Clock、以及 60+ 项可靠性与严格 Schema 加固）已完成收尾并合入 `main`。
  - 前置基线 `v0.2.1`（commit `acab38c`）已覆盖 Windows DWM 深色标题栏及 Windows 一键安装器环境/NumPy ABI 修复。
- **规范状态**：本文档 `docs/ROADMAP.md` 为仓内唯一权威战略路线图与决策持久化文档（防止长会话上下文压缩丢失架构决议，并在 `BDF Studio → BDF Studio` 品牌过渡期间持续作为单一事实来源）。

---

## 1. 核心复盘：用户实测反馈与主流商业 AI 歌声工作站 真实差距诊断

### 1.1 客观定位结论
必须严格区分**“DAW 工作站外壳”**与**“核心歌声合成与小白体验”**：
1. **DAW 工作站底座（~70%–80% 结构/功能覆盖）**：**不是 AI Slop**。多轨钢琴卷帘、节拍/拍号/和弦/视频轨道、Audio Warp、总线混音台、`.ustx`/`.svp`/`.ufdata` 互通、真实端到端测试与桌面端壳子具备扎实的开源工程基础。
2. **核心小白创作体验（“画几个音符 → 又快又清晰悦耳地唱出来”）**：当前仅约 **主流商业 AI 歌声工作站 的 30%–40%**，表现为**渲染耗时极长、默认人声听感差、小白顺手度低**，是目前头号产品瓶颈。

### 1.2 战略转向决策
> **核心决策**：`M4.4–M6` 与 `v0.3.0` 收尾后，立即停止无休止卷低 ROI 的 DAW 边角菜单对齐，将主研发优先级全面切换为**“歌声听感上限 + 渲染速度 + 小白开箱即用音乐性”**。

### 1.3 差距拆解账本

#### Ledger A：BDF Studio 自身可修复的工程与默认配置债（占体感落差的一半以上，高 ROI 可修）
1. **每次渲染全量冷启动子进程（核心耗时元凶）**
   - 代码锚点：`bdf_studio/engines/soulx.py`
   - 现状：每次人声渲染都冷启动全新 `python -m cli.inference` 子进程（且参考音频变更/未命中缓存时再冷启 `python -m preprocess.pipeline`），反复重新 `import torch` 并从磁盘向显存灌入多 GB FP32 权重与 Vocoder，跑完即销毁释放。
   - 实测耗时证据（`docs/gpu_studio_demo/report.json` & `docs/gpu_studio_demo/REPORT.md`）：在真实 NVIDIA Tesla T4 GPU 上，渲染 `78.098` 秒人声的 **6 个片段总计耗时 `294.93` 秒（约 5 分钟，平均约 `49 s/clip`）**。
2. **内置默认中文参考声源底子差**
   - 资产锚点：`bdf_studio/resources/premade_voices/soulx_demo_zh_prompt.mp3`
   - 现状：仅为一个约 85 KB 的有损压缩 MP3，实测 `sr=48000`、时长 `10.69 s`、**`-27.4 dB RMS`**（峰值 `0.205`），音色偏高音区、气声很重且偏虚。Zero-shot 模型会把低响度、气声过重、MP3 压缩质感一并克隆进生成结果。
   - 对比证据：调教与编排得当时（`docs/gpu_studio_demo/studio_demo_vocal_dry_192k.mp3`），在真 T4 GPU 上可测得 `ASR intelligibility: 0.973`、`F0 median error: 20.0 cents`（`docs/gpu_studio_demo/REPORT.md`），证明 SoulX-Singer 并非完全不能唱清中文，但对音区与分句极其敏感。
3. **歌手音域错配 + 写死 `--pitch_shift 0`**
   - 代码锚点：`bdf_studio/engines/soulx.py`（早期版本固定为 0）
   - 现状：推理写死 `--pitch_shift 0`，且钢琴卷帘没有任何“当前歌手黄金舒适音域”视觉引导；新手在常见中低音区随手画音符时，强迫高频气声女声压低音唱，必然发飘、失真。
4. **新建轨道 0 润色的 24 kHz 裸干声**
   - 代码锚点：`bdf_studio/core/project_store.py`（早期新建工程默认创建 `Lead Vocal`，无默认温和效果链）
   - 现状：直接播放未经处理（无高通滤波/轻微 vocal EQ/轻压缩/极轻空间感）的 24 kHz 神经声码器上采样干声，对比商业棚录出厂自带润度的 ACE 声库，显得干瘪、刺耳、有机器味。
5. **新手编辑与控制摩擦**
   - **默认空歌词**：钢琴卷帘新建音符默认 `lyric: ''`（`frontend/src/components/PianoRoll.tsx`），而后端明确拒绝空歌词报错（`bdf_studio/core/phonemes.py`），无法做到直接试听（后续通过可选自动填词开关缓解）。
   - **整音节粗粒度抢拍**：SoulX 仅暴露整音节/词时长，我们在 `bdf_studio/engines/soulx.py` 统一向前抢占约 `45 ms` 模拟声母时长；密集/短促音符缺少呼吸间隙时极易吞字、黏连。
   - **误触音高退化为机械音**：`resolve_soulx_control_mode`（`bdf_studio/engines/soulx.py`）在检测到任意用户音高/颤音修改时，会自动从自然的 `--control score` 切换到严格按帧对齐密集 F0 的 `--control melody`，若只有零星手绘编辑反而容易失掉自然拐音与人声质感。

#### Ledger B：Zero-shot SoulX-Singer 的硬模型天花板（工程调参无法突破）
1. **单段 10 秒零样本 vs 商业多小时棚录专用声库**：commercial vocal workstations 为每位商业歌手录制数小时覆盖真假声/气声/怒音/颤音的棚录数据集并经人工 QA；10 秒参考样本的音色稳定度、跨八度一致性与细节厚度天生差 1–2 个代际。
2. **缺少可编辑的 AI Pitch 预测与低容错**：commercial vocal workstations 对小白的核心魔法是自动预测拟人化滑音、气口与颤音并直接绘出可供微调；SoulX `--control score` 内部隐式预测但不暴露可读/可改的 AI 音高曲线，遇到不顺耳的跳跃旋律时很容易唱飘。
3. **表现力参数非神经声学控制**：见 `KNOWN_ISSUES.md` 与 `bdf_studio/server/render_service.py`，除 Pitch/F0 外，SoulX 下的 Dynamic / Air / Energy / Tension / Falsetto / Breath 本质是**渲染后基于音频的 DSP 滤镜近似**（现 DiffSinger ONNX 引擎已补齐真神经通道）。
4. **声码器采样率天花板**：SoulX 上游生成基底为 24 kHz 再多相上采样至 48 kHz，高频空气感与齿音细腻度天然低于原生 48 kHz 商业声码器。

---

## 2. 重大外部变量：ACE 官方开源 `ACE Music v1 Flash` 核实档案

> 以下技术参数、API 契约与协议边界均于 2026-12-13 直接核实自上游官方仓库与文档，后续开发**严禁臆造未核实接口**。

- **官方仓库与权重地址**：
  - GitHub：`https://github.com/ACE-Music/ACE-Music-V1-Flash`
  - Hugging Face：`https://huggingface.co/ACE-Music/ACE-Music-V1-Flash`
  - ModelScope：`https://modelscope.cn/models/acemusic/ACE-Music-V1-Flash`
- **产品定位与成绩**：
  - 云端旗舰 `ACE Music v1`（Artificial Analysis 人声音乐榜第一，Elo 1158）的本地极速推理开源权重版本。
- **架构与推理性能**（来自上游 `README.md` 与 `docs/HOW_IT_WORKS.md`）：
  - **三段式流水线**：
    1. 改造自 `Qwen3.5-2B` 的 **Looped Transformer**（8 prelude 层 + 8 共享循环层 × 1/2/3 passes + 8 coda 层），依次规划 Plan（BPM/调性/拍号/时长）→ 可选 **ABC 乐谱** → 25 tokens/s 音乐 token；
    2. **DSpark 草稿投机采样模型** 加速 token 生成；
    3. **2B Flow-Matching DiT**（每窗 16 步）+ 卷积解码器，输出 **原生 48 kHz 立体声**（最高 **10 分钟**，支持 **30+ 语种含日语**）。
  - **硬件门槛与流式速度**：最低可在 **8 GB 显存**消费级显卡运行，支持 NVIDIA（PyTorch/vLLM）/ AMD（ROCm/Vulkan）/ Apple Silicon（MLX）/ 摩尔线程 / CPU；支持边写边播流式输出（RTX 5090 首音 `4.4 s`，Apple M5 Max 首音 `10.7 s`；第一段 768 帧 / 30.72 s 就绪即开播）。
- **官方常驻本地 HTTP 服务契约**（来自上游 `docs/HOW_IT_WORKS.md` & `docs/API.md`）：
  - 架构：Rust HTTP 主服务管理任务队列，常驻驱动 Python 执行器与两套热 Worker（LM 与 DiT+Decoder）。
  - 监听地址：`http://127.0.0.1:23765`（端口占用时递增尝试至 `23784`）。
  - 核心端点：
    - 服务管理：`GET /api/identity`、`GET /api/info`（含 `readiness`）、`POST /api/model/wake`、`POST /api/shutdown`
    - 发起生成：`POST /api/sessions`，核心字段：`caption`、`lyrics`、`duration`、`seed`、`abc`（是否先生成 ABC 谱）、**`score`（直接传入 ABC 乐谱）**、`bpm`、`keyscale`、`timesignature`、`streaming`
    - 事件追踪：`GET /api/sessions/{id}/events?since=N`（推送 `metadata`、`abc`/`abc_final`、`audio`、`first_pcm`、`status`、`error`）
    - 音频获取：`GET /api/sessions/{id}/pcm?start=S&end=E`（48 kHz stereo little-endian float32 流式拉取）、`/wav`、`/flac`、`/mp3`
    - 控制与局部重写：`POST /api/sessions/{id}/retake`（支持 `seconds` 保留前 N 秒重写后续，或 `abc_prefix`）、`pause`、`resume`、`stop`
- **乐谱遵循度实测证据**（来自上游 `docs/COVER.md`）：
  - 以带主旋律与和弦的 ABC 乐谱喂入生成全曲并反扒谱校验：**31 个声乐小节中有 30 个小节精准保持人声旋律音高，所有小节精准保持和弦**。

### 2.1 合规、许可与架构边界（反幻觉红线）
1. **双重许可合规约束**：
   - 推理与客户端代码：`Apache-2.0`。
   - 模型权重：`ACE Music v1 Flash Community License`——**个人、开源工具集成及年营收低于 `$500,000` 的商业用途免费**；禁止超出 `$500,000` 未授权商用，也禁止包装为对外竞争性的商业托管生成 API 服务。
   - **BDF Studio 架构准则**：Flash 必须作为**用户本地自行安装的独立运行时/本地 HTTP 客户端**接入（`acemusic` HTTP Client），BDF Studio 仓库与发行包**严禁打包捆绑模型权重**，也不提供对外托管 API 转卖。
2. **切勿引入 `SheetSage2` 非商授权负担**：
   - 官方 Cover 文档里用于“音频扒谱转 ABC”的 `SheetSage2` 权重协议为 **CC BY-NC 4.0（非商业）**。
   - **BDF Studio 优势**：BDF Studio 自己已经拥有结构化的人声钢琴卷帘音符、歌词、和弦轨（Chord Track）与节拍/拍号表，可直接**零依赖无损导出为标准 ABC 乐谱**，在核心“编曲成曲（Score-to-Song）”工作流中**完全不需要依赖 `SheetSage2`**。
3. **能力边界红线（它不是什么）**：
   - **不是逐毫秒精准 SVS 引擎**：Flash 消费小节/音符/和弦级的 ABC 文本谱，**无法**像 commercial vocal workstations 或 DiffSinger 那样精细控制单个声母偏移、手绘音分滑音曲线、指派某音节假声/颤音深度，也无法锁定某一个固定零样本音色每次严丝合缝唱出同一条干声。
   - **不替代波形级精准伴奏对齐**：依据已核实的 `docs/API.md`，Flash 当前暴露的是 `generate`（含 `score`）、`cover`、`retake`（前 N 秒续写），**没有**针对已有任意音频波形逐帧对齐的 `vocal2bgm`、`lego`（在现有混音严格对齐叠单件乐器轨）或中段局部音频 `repaint` 接口。

---

## 3. 目标三引擎架构分工（BDF Studio Core Engine Matrix）

```text
用户创作意图
 ├── [小白快速成曲 / 风格翻唱 / 编曲试听] ──▶ Engine 1: ACE Music v1 Flash (Score-to-Song, 本地 HTTP 常驻)
 ├── [已有音频的波形精确对齐编排]       ──▶ Engine 2: ACE-Step 1.5 (Vocal2BGM / Lego / Interior Repaint)
 └── [固定歌手声库 & 逐音符精细调教]     ──▶ Engine 3: Precision SVS 层
                                               ├── 近期：SoulX-Singer 常驻热 Worker（保留零样本克隆 + SVC）
                                               └── 中期：DiffSinger（开源专用棚录声库主力，1–3s + 音素/AI Pitch）
```

| 引擎层级 | 定位与职责 | 核心输入 / 能力 | 不可替代性 |
|---|---|---|---|
| **Engine 1：`ACE Music v1 Flash`**（新王牌 · 创作成曲） | 乐谱驱动极速生成 48 kHz 完整歌曲 / 风格 Cover / Retake / Video Composer 配乐 | BDF Studio 钢琴卷帘 + 和弦轨 + 节拍表 → **ABC 乐谱** + 歌词 + 风格提示词；流式输出；30+ 语种（含日语）；可选回接内置 Demucs 分轨拆入 BDF Studio 多轨精修 | 解决“小白画完音符等待久、成品不好听”的最大痛点，直接对齐顶级商业成曲听感与编曲上限 |
| **Engine 2：`ACE-Step 1.5`**（留守 · 波形级对齐编排） | 对已有工程混音/人声干声进行逐帧对齐式扩编与修改 | `Vocal-to-BGM`、`Add a Layer (Lego)`、中段区间 `Repaint`、`Sound Generator` | Flash 目前无对应波形严格对齐式分轨叠加与区间重绘 API |
| **Engine 3：Precision SVS**（`SoulX-Singer` 热 Worker + 规划中的 `DiffSinger`） | 专业逐音符/音素调音、固定歌手音色锁定、SVC 歌声转换 | 近期靠 **SoulX-Singer 热驻留 + 体验整改**止血并保住 10s 零样本克隆 & SVC；中期引入 **DiffSinger** 接入 OpenUtau 生态高质量开源专用棚录声库（秒级出声、真 AI Pitch、真神经气声/张力） | Flash 无法做手绘音分曲线、精准声母对齐、指定特定开源虚拟歌手声库 |

---

## 4. 分阶段路线图与验收口径

### Phase 0：`v0.3.0`（已完成并合入 `main`）
- **状态**：`M1–M6` 全部里程碑完成并通过 Review 验收（包含 Windows `C:` 盘交接目录路径策略修复），已合并到 `main` 并随本路线图发布 `v0.3.0`。

---

### Phase 1：`v0.4.0`（已完成物理 GPU 实机核验与发布 — 双轨并行）

#### Track A：`ACE Music v1 Flash` 本地集成（核心爽点优先）
1. **ABC 乐谱无损导出器（`bdf_studio/exporters/abc_score.py`）**
   - 将 BDF Studio 选中人声轨（或片段）的音符音高/时值/连音、和弦轨（Chord Track）、BPM 曲线主速度、拍号（Time Signature）以及歌词逐拍对齐导出为上游规范验证过的 ABC 乐谱格式（支持单旋律与“人声+和弦”双轨布局）。
   - 处理好休止符、跨小节延音、调号推导与非法字符转义；严禁依赖 CC-BY-NC 的 SheetSage2。
2. **Flash 本地 HTTP 客户端与进程探测（`bdf_studio/engines/acemusic_flash.py`）**
   - 对接本地 `127.0.0.1:23765..23784` HTTP 服务，实现 `/api/identity` 与 `/api/info` 探活、`/api/model/wake` 唤醒、`/api/sessions` 发起（支持 `score=abc`、`lyrics`、`caption`、`bpm`、`keyscale`、`timesignature`、`duration`、`seed`、`streaming`）、`/events` 进度订阅与 `/pcm` 流式预览拉取、`/wav` 无损落盘及取消（`stop`）语义。
   - **合规硬约束**：仅作本地服务探测、安装引导（或一键调起官方安装器/命令）与 HTTP 调用，不随包分发 Flash 模型权重。
3. **前端“一键成曲 / AI 编曲试唱（Flash）”工作流**
   - 在工具栏与 Render / Studio 面板增加基于当前钢琴卷帘+和弦轨的 **Score-to-Song（Flash）** 入口：输入简单风格词（如“温柔民谣，女声，木吉他”）即可在数秒～十余秒内流式试听 48 kHz 完整编曲成曲。
   - 提供**“导入回工程”**一键动作：支持直接将成品导入新音轨，或一键串联内置 **Demucs** 拆出人声与伴奏两轨进入混音台。
   - 同步将 `ACE Music v1 Flash` 作为可选增强后端接入 **Cover / Retake（前段保留续写）/ Video Composer**。

#### Track B：SoulX-Singer 冷启动消除与小白默认体验大改
1. **常驻 GPU 热推理 Worker（`bdf_studio/engines/soulx_worker.py`）**
   - 消灭每次请求冷启 `cli.inference` 进程的架构债，将 SoulX-Singer（及按需 SVS/SVC 与预处理核心）常驻于可控 Worker 进程，保留 `VRAMManager` 互斥协调与闲置自动卸载（如闲置 N 分钟或切换 ACE-Step/Flash 时主动释放显存）。
   - 支持优雅取消与崩溃自愈拉起。
2. **更换优质开源无损默认声源 + 钢琴卷帘黄金音域引导**
   - 基准资产：`bdf_studio/resources/premade_voices/soulx_demo_zh_prompt.mp3`（通过运行时 `-18 dB` RMS 自动规范化改善底噪/响度匹配）。
   - 为每条自带与导入声库自动测算或标注**舒适音域 / 推荐移调范围**，在钢琴卷帘背景高亮安全音域，并增加**“自动移调至歌手舒适音区”**（传给有效 `--pitch_shift` 而非写死 `0`）或明确超音域提示。
3. **默认润色链与新手编辑降摩**
   - 新建人声轨可提供一套极克制、透明可一键绕过/删除的默认 **Vocal Polish** 链（如 gentle HPF + 轻度高频空气感补偿 + 轻比例压缩 + 极淡空间感），消除 24 kHz 裸干声的干瘪刺耳感。
   - 在钢琴卷帘提供**“新建音符默认填入试唱音节（可开关）”**与**“保留短换气间隙 / 过短音符提示”**，减少画完直接静音报错。
   - **明确控制模式状态反馈**：当用户微调音高触发 `resolve_soulx_control_mode` 从 `score` 切换至 `melody` 时，在界面给出清晰提示与一键回退为“自然 AI 旋律模式（`--control score`）”的开关，防止小白误触变机器音却不知原因。

#### Phase 1 验收门禁（v0.4.0 Verification Gates）
- **ABC 导出单测与往返校验**：覆盖 4/4、3/4 拍、变速/调号、跨小节延音、休止符与中英歌词对照的 ABC 语法与节拍总时长严格断言（100% 离线确定性测试）。
- **Flash HTTP 客户端集成测试**：本地 Mock HTTP 服务完整覆盖 `identity → wake → sessions(score=abc) → events → pcm streaming → wav → stop/error` 全状态机；有 Flash GPU/Mac 环境时执行真实实机联调与盲听确认。
- **SoulX 热 Worker 延迟与显存门禁**：对比同硬件同工程冷启渲染基线（T4 参考基线约 `49 s/clip` / `294.93 s`），热 Worker 命中状态（不含首次加载）单句/单片段重渲染耗时应降至 **<= 10 s 级（目标降幅 >= 70%）**，且显存可在互斥任务抢占或闲置超时后清洁回收（Windows/Linux 无残留僵尸进程）。
- **新手开箱盲听门禁**：用空白工程仅画 8–16 个基本平直音符（不做手工曲线微调）分别在 SoulX（新版默认声源+轻润色）与 Flash（ABC Score-to-Song）下实测生成：要求零报错、音准正确、吐字清晰、无明显刺耳或破音伪影。

#### 当前实现与验证状态（`v0.4.0` 已在物理 NVIDIA Tesla T4 验证通过，详见 [docs/gpu_v04_validation/REPORT.md](gpu_v04_validation/REPORT.md)）
- **Track A（已完成代码实现、UI 协议修正与真实 Tesla T4 实机闭环验证）**：
  - `bdf_studio/exporters/abc_score.py`：零 SheetSage2 依赖导出 `L:1/16` ABC 乐谱、Chord Track 和弦符号、跨小节延音、可选 `V: Ins` 轨及分段歌词；
  - `bdf_studio/engines/acemusic_flash.py`、`bdf_studio/server/app.py` / `bdf_studio/cli.py` / `bdf_studio/mcp_server.py`、`frontend/src/components/FlashScorePanel.tsx`：对接本地 `acemusic 0.1.2`（16 GB 显卡实测推荐 `acemusic service start --staged`，空闲显存 `5963 MiB`、生成峰值 `12684 MiB`），实机打通给定 `abc` + `stage_end(reason="given")` 协议、48 kHz 立体声 `f32le` `/pcm` 流式试听、`queued/running/paused/stopped` 控制、派生新会话 Retake 与导入编排 + `Demucs htdemucs` 人声/伴奏干净分轨（已人工试听原曲与分轨）。
- **Track B（已完成代码实现与真实 Tesla T4 实机基准、显存回收及人工试听验证）**：
  - `bdf_studio/engines/soulx_worker.py`、`bdf_studio/engines/soulx.py`、`bdf_studio/engines/vram.py`、`bdf_studio/importers/audio.py`：完成 SVS/SVC 常驻热复用（连续 3 次复用同一 PID，`warm_hits=0→1→2`），同机冷启动基线 `59.11s` 降至常驻命中 **`13.35s`** 端到端（纯推理 **`10.18s`**，降幅 **>77%**）；`VRAMManager` 与 `POST /api/system/soulx-worker/unload` + `faster-whisper` CUDA 子进程隔离实测将显存从 `3337 MiB`（SVS）/ `3627 MiB`（SVC）完整归零回基线 **`275 MiB`（+0 MiB）**，空闲自动卸载与中途取消零僵尸进程；
  - `bdf_studio/core/voice_library.py`、`fx_library.py`、`models.py`/`editing.py`/`render_fingerprint.py`、`frontend/src/renderFingerprint.ts`、`vocalAssist.ts`、`PianoRoll.tsx`、`RenderPanel.tsx`、`SystemDiagnosticsPanel.tsx`：`-18 dB` RMS 参考规范化、自相关舒适音域引导带与自动移调（SVS `+2 st` / SVC `+13 st`）、有效控制模式提示、可选自动填词、`bdf_vocal_polish` 一键润色链均经实机音频与盲听对比确认有效。
- **后续版本顺延的资产改善项**：
  - `bdf_studio/resources/premade_voices/` 随仓示例干声仍沿用 Apache-2.0 上游文件，当前通过运行时 `prepare_normalized_reference` 自动 `-18 dB` 规范化补偿响度，后续可按需增补更多本地开源无损人声 WAV 样本。

---

### Phase 2：`v0.5.0`（已完成实机声库验证与发布 — 精准 SVS 与 Flash v2 破局）

> **达成情况**：已于 2026-12-14 完成 Stage 1–4 全部功能落地并通过真实开源 **CHiAKi v1.8.1** DiffSinger ONNX 声库 CPU 合成（中/英/日三语 + 真神经表现力盲听确认，[docs/diffsinger_v05_validation/REPORT.md](diffsinger_v05_validation/REPORT.md)）。

1. **接入 `DiffSinger` 作为专业 SVS 主力引擎（与 `SoulX-Singer` 并列双核心）**
   - 已落地 `DiffSingerLibrary`（目录 / `.zip` / `.ouvb` / `.oudep` 安全导入）、`DiffSingerEngine`（热 ONNX Session 缓存、`VRAMManager` 互斥卸载、`mel_base` 动态转换、0-D/1-D 张量适配）、纯 Python 日语 (`ja`) 前端、按语种惰性 `yaml.BaseLoader` 词典缓存（38 语种首载由 `~18s` 降至 `0.57s`）、`Predict AI Pitch` 预测曲线叠加（热预测 `0.533 s`）、真神经 `Air`/`Tension`/`Energy`/`Falsetto` 控制、多说话人 `spk_embed` VoiceMix、钢琴卷帘逐音素边界可视化拖拽及 `.ustx`/`.svp` 全双向互导。
2. **`ACE Music v1 Flash` v2 全场景打通 & 引擎路由清晰化**
   - `DiffSinger`（ONNX，支持 CPU/GPU）：主打固定虚拟歌手声库、高清晰度中/英/日/粤多语种、逐音素边界拖拽与真神经表现力、VoiceMix；
   - `SoulX-Singer`（热 GPU Worker）：保留 10 秒零样本音色克隆 & SVC 翻唱变声与严格 0 ms 节拍锚定；
   - `ACE Music v1 Flash`（本地 HTTP Daemon）：扩展至 Video Composer（最高 `600 s`）、Music Enhancer / Cover、`abc_prefix` 局部重绘、Flash → Demucs → Vocal-to-MIDI 闭环及新手引导卡快捷入口。

#### Phase 2 验收门禁结果（v0.5.0 Verification Gates — PASSED）
- **CHiAKi v1.8.1 真实声库闭环与多模态试听**：在纯 CPU `onnxruntime 1.32.0` 上实测中文 (`10.0¢`)、日语 (`10.0¢`)、英语 (`RTF 1.483`) 与 Neural Air/Tension 对照组（`RTF 1.305`、`session_hits=16`、`+107.7 Hz` 质心差异）；AI Pitch 热预测耗时 `0.533 s`。

---

### Phase 3：`v0.6.0`（Windows 真机排雷、DiffSinger 开箱提速与核心听感闭环）

> **定位**：承接 `v0.5.0` 全新引擎底座，在发布独立品牌正式版前集中补齐“真实普通用户开箱即用、Windows 真机跟手性、DiffSinger GPU 秒级交互与高级调教闭环”。

#### 协作分工纪律（Devin Cloud 只读 QA vs. 高能力主线集中修复）
1. **Devin Cloud（Low Reasoning Effort，免费 Windows 主机 / 可选 GPU）→ 专职 7×24 只读黑盒真机用户 QA / 体验猎手**：
   - 不让低推理档在主干做大范围架构或 UI 改写，避免引入低质量耦合补丁；
   - 使命：站在零音乐工程背景的小白创作者视角，在真实 Windows 桌面环境下完整点击操作“安装启动 → 导入/下载声库 → 新建工程画音符 → 填词调音 → 混音播放 → 导出/Undo/切换窗口”，产出带**桌面截图、前端 Console / 网络日志、后端日志、实录/导出 WAV 与“相对主流商业 AI 歌声工作站 真实差距/摩擦清单”**的 QA 报告。
2. **本机主 Agent（或本机高档位 Devin SWE-2.1 Max + 主 Agent Review）→ 汇总根因集中根治**：
   - 主 Agent 在 Linux 主机同步推进不依赖 Windows 的核心能力升级；Devin Cloud QA 报告汇总回流后，由高能力模型按根因一次性修复、补回归测试并干净合入。

#### Track 3A：DiffSinger 开箱体验、GPU 提速与高阶调教补全（已合入 `main`，待真机 GPU A/B 实测验收）
1. **[DONE] 软件内合规开源 DiffSinger 声库 & 声码器一键目录/拉取器**（`bdf_studio/core/open_catalog.py`、`Studio Setup UI`、REST/CLI/MCP，仅存用户数据目录、严格校验 HTTPS / SHA-256，绝不随 git 打包）。
2. **[DONE / 已完成 4070 Super 真机 CUDA·DirectML A/B 实测与默认档定版] 四引擎推理 Runtime 加速与显存协同**：在真实 RTX 4070 Super 12 GB 上完成全量 A/B 剖析、第二层内核优化与静默多模态盲听定版（[docs/gpu_4070s_perf_validation/REPORT.md](gpu_4070s_perf_validation/REPORT.md)）：DiffSinger 落地 Windows ORT CUDA DLL 自动预载、声库 mtime 缓存、零拷贝 CUDA 链式 `OrtValue`、不拉黑 CUDA 的 FP16 回退与 DirectML 逐模型 CPU 兜底（热 HQ-20 `573.3 ms`，Draft-8 `350.1 ms`）；SoulX 落地非因果 SDPA 补丁与原生 BF16（`mel`/`vocoder`/`whisper_encoder` 严格 FP32 隔离）并晋升为 `SM >= 8.0` 默认档（SVS 热推理 `1893.1 ms` / SVC `1757.4 ms`，可选 `compile=1` 达 `875.6 ms`）；ACE-Step 1.5 落地自适应 offload（`none`/`hybrid`/`full`）与动态显存门禁（`5.8 GB` 下限 / `8.8 GB` 优选自动释放 Flash），解除 12 GB Windows 桌面误拦截并提速 `3.6x–5.9x`；同时实机通过 12 GB 跨服务切换闭环、`acemusic 0.2.2` 显式与自动显存回收、Windows 中文空格路径无锁清理及 `P1-04`/`P1-09`/`P1-11`/`P1-12`/`P2-07` 回归。
3. **[DONE] AI Pitch 升级为可编辑/可落盘工作流 + `Modulation (5)` 联动**：已实现一键落盘 `Bake` 到轨道/Clip 音高包络、选区局部重算，以及 `pitch_modulation`（快捷键 `5`）按比例缩放 DiffSinger AI Pitch 起伏，并经真实 CHiAKi CPU 多模态实听验收。
4. **[DONE] `Gender`（声道/共振峰偏移，`GENC`）神经通道全链路接通**：已接入 DiffSinger 推理、前端表现力轨、双端渲染指纹、`.ustx` `genc` 互导、REST/CLI/MCP，并经真实 CHiAKi CPU 实听验收。
5. **[DONE] 多说话人 VoiceMix 真实声库盲听验收与目录扩充**：已完成真开源多说话人 DiffSinger ONNX 声库（`Keiro Revenant v170` 10 音色 + `tgm_hifigan_v110`、`Nishiren DS v2.1` 7 音色 + `gda_pc-hifigan`）及 `Qixuan v2.7.0` + `pc_nsf_hifigan_2025.02` 的真实 SHA-256 核验、OpenVPI 声码器 `CC BY-NC-SA 4.0` / CHiAKi `Apache-2.0` 许可校准、`CPUExecutionProvider` 全量合成与多模态逐段盲听，证实 `spk_embed` 混声频谱与音色过渡真实可听；同步落地 LUNAI `configs/` 与 `dsvocoder/` 多布局扫描、独立声码器优先匹配、`dsdict` 流式解析与大字典延迟加载（Qixuan 冷启动由 `>5m` 降至 `18.72s`），详见 [docs/bdf_studio_ux_catalog_validation/REPORT.md](bdf_studio_ux_catalog_validation/REPORT.md)。

#### Track 3B：`ACE Music v1 Flash` v2 物理 GPU 实机闭环校验（待有 GPU 环境完成）
- 在真实 GPU 环境基于 `acemusic service start --staged` 实测 `v0.5.0` Stage 1 新增的四大工作流：**Video Composer 配乐（`≤ 600 s`）**、**Music Enhancer / Cover 风格重编**、**`abc_prefix` 局部重绘**、以及 **`Flash → Demucs → Vocal-to-MIDI` 闭环**，排查真实守护进程协议细节与长音频边界问题。

#### Track 3C：Windows 真机跟手性排雷与默认听感底线补齐（QA Batch 3 尾项已清零；待 Devin GPU 最终回归）
1. **[DONE / 待真机终验回归] QA Batch 1–3 与跟手性排雷清零**：
   - 此前已完成 IME 输入法隔离、弹窗 `[role="dialog"]` 焦点隔离、`batch-lyric-editor` / `chord-editor-panel` 外部点击与分层 `Escape` 跟手性、`auto` 轨自动回落已就绪 DiffSinger 及 Setup 声库浏览器；
   - 本轮已彻底清零 QA Batch 3 尾项：**`P1-04`**（异步诊断与路由线程池防断连）、**`P1-09`**（Music Enhancer `< 150 ms` 残尾碎片清理与准确音频 `duration_ticks` 计算）、**`P1-11`**（跨服务 Flash 显存释放协同）、**`P2-01`**（纯 Python 日语汉字转假名前端）、**`P2-02`**（`?` 快捷键与歌词输入冲突隔离）、**`P2-05`/`P2-06`**（`PUT`/`PATCH` 多点神经表情持久化与轨道视图联动）、以及 **`P2-07`**（Stems ZIP 导出可听和弦轨 stem）。后续交由 Devin GPU 真机执行终极全链路回归与混合精度 A/B 实测。
2. **开箱默认听感底线补齐**：
   - **[DONE] SoulX 默认人声底库升级**：已将自 `v0.4.0` 顺延的 `soulx_demo_*.mp3` 替换为许可清晰（**VocalSet `CC BY 4.0`**，公有领域曲目 *"Row, Row, Row Your Boat"*）的 1 女 1 男无损棚录干声 WAV（`studio_vocal_female_en.wav` / `studio_vocal_male_en.wav`，44.1 kHz 16-bit mono PCM，`-18 dBFS` active RMS / `-1 dBFS` 峰值保护、0 质量告警），已补齐 `LICENSE-CC-BY-4.0.txt` 与 `NOTICE.md` 修改说明并完成多模态逐段盲听验收；旧 `premade-soulx-demo-*` ID 保留只读别名映射以自愈历史本地工程。
   - **[DONE] 伴奏/和弦试听底线升级**：已在 `open_catalog.py` 集成轻量开源 GM SoundFont（`GeneralUser GS`、`FluidR3 GM`）HTTPS/`sfbk` 一键拉取器与 UI 引导，并修复 `bdf_studio/engines/fluidsynth.py` 目录搜索优先级（自定义数据目录优先于 `C:/soundfonts/`）。

---

### Phase 4：`BDF Studio` 独立品牌重塑、版权合规清洗与 `Tauri v2` 零黑框桌面正式版（架构/资产/CI 已合入 `main`，待 `v0.6` Devin QA 合流后统一定版发 Release）
- **历史 Release 合规清理计划**：当前 `BDF Studio v0.1.0–v0.5.0` Git Tag 与 GitHub Release 暂保留供 Devin Cloud `v0.5.0` 对照测试与完整研发提交历史证明；待 QA 闭环并正式发布首个 **`BDF Studio`** Release 后，将统一下线/删除带有旧 `BDF Studio` 品牌字样的历史 GitHub Release 页面与旧包产物（**保留 Git Tag 与全部 Commit 历史**）。

#### Track 4A：桌面壳正式由过渡期 `pywebview` 升级至 `Tauri v2` + 彻底消灭 `start.bat` 黑框刷屏（[DONE]）
1. **[DONE] `Tauri v2` + 静默 Python Sidecar + 保留 `--web` 模式**：已在 `src-tauri/` 构建 Rust 壳 + WebView2 + `CREATE_NO_WINDOW` 静默管理本地 FastAPI Sidecar，`frontend/src/desktopBridge.ts` 兼容 Tauri `invoke` 与 pywebview/Web 回退，完整保留 `--web` / `bdf-server`（包结构已全面迁移至 `bdf_studio/`）。
2. **[DONE] 零黑框原生启动页与图形化初始化向导**：新增深海暗色 `#070b12` 原生 Splash 页（`src-tauri/splash/index.html`）与可展开折叠技术日志。
3. **[DONE] 标准 Windows NSIS 安装包 CI 流水线**：新增 `scripts/stage_tauri_windows_runtime.py` 与 GitHub Actions `build-tauri-windows` 任务，自动产出内嵌独立 Python 3.12 + CPU 核心依赖 + 便携完整版 FFmpeg + 专属图标与文件关联（`.ustx`/`.svp`/`.bdfproj`/`.bdf_studio`）的 **`BDFStudio-Setup-x64.exe`**。

#### Track 4B：品牌更名 `BDF Studio` → `BDF Studio` 与全面版权/商标合规清洗（[DONE]）
1. **[DONE] 品牌与资产全面切换**：已基于 `bdf_studio/resources/icons/`、`frontend/public/` 与 `src-tauri/icons/` 落地全套 21 个多尺寸品牌图标，全量对外产品名、Python 包名（`bdf_studio` / `bdf-tool` / `bdf-server` / `bdf-desktop` / `bdf-mcp`）、窗口标题、中文/英文 i18n、欢迎页与文档切换为 **BDF Studio**，严格保持历史 BDF Studio 工程 JSON、`localStorage` 与剪贴板兼容。
2. **[DONE] 独立配色重塑**：基于深海午夜蓝（`#070B12`–`#1E2D44`）、冰白（`#E8F3FF`）与青蓝渐变（`#00F5FF`/`#00C8FF`/`#268BFF`）重塑 `tokens.css`、样式表与 Canvas 硬编码配色，保持 DAW 布局不变。
3. **[DONE] 相似命名、内部免责文案清洗与开源署名**：内置效果器显示名已重命名为 `Vocal Comp` / `Studio Reverb` / `De-Esser` / `Master Limiter`（保留底层 JSON `little_*` type 键），全面清洗 UI 内部对比免责体文案为自然创作者引导语，并在系统诊断面板补齐 **Open-Source Engines & Licenses** 署名界面。

---

## 5. 推进顺序与当前并行分工
- **演进主线**：
  `v0.3.0`（已完成）→ `v0.4.0`（已完成 Flash + SoulX 热引擎）→ `v0.5.0`（已完成 DiffSinger ONNX + 日语 + VoiceMix + 音素拖拽 + Flash v2）→ **Phase 3（`v0.6.0`：Windows 真机 QA 并行内核/DiffSinger 开箱补齐与集中排雷）** → **Phase 4（`BDF Studio` 品牌合规重塑 + `Tauri v2` 零黑框标准安装版发布）**。
- **当前无冲突并行工作矩阵（无需等新 Icon 即可立即开工）**：

| 并行执行方 | 当前职责 | 产出物 / 改动边界 | 与其他轨道关系 |
|---|---|---|---|
| **Devin Cloud**（Windows 主机 / Low Effort） | 只读黑盒真机用户 QA & commercial vocal workstations 体验差距排查 | QA 报告（截图 / Console & 后端日志 / 实录音频 / 问题分级清单），**不直接大改主干代码** | 零代码写冲突，报告汇总后交高能力模型统一修 |
| **主 Agent — Track A**（本机 Linux / 独立分支） | Phase 3 DiffSinger 开箱目录下载器、AI Pitch 落盘与 `Modulation (5)` 联动、`Gender` 神经通道、ONNX CUDA/DirectML 适配、真实开源多说话人 VoiceMix 盲听验收 | `bdf_studio/`、`frontend/src/`（音高/表情/声库目录）、后端与单测 | 与 Devin 只读 QA 完全并行、与 Icon 解耦 |
| **主 Agent — Track B**（本机 Linux / 独立分支，可接续或并行） | Phase 4 前置底座：`Tauri v2` 桌面壳骨架与 Sidecar 管理、`frontend/src/desktopBridge.ts` 抽象切换、GitHub Actions NSIS 安装流水线，以及 UI“内部免责体”与 `Little *` 文案预清洗 | `src-tauri/`、`desktopBridge.ts`、CI 打包脚本、UI 文案/i18n | 先用临时占位图标跑通安装包，待 `BDF Studio` Icon 与配色定稿一键换装 |
