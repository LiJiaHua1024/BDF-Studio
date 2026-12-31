# BDF Studio v0.4 物理 GPU 验证报告

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

生成时间：2026-12-14 07:55 UTC  
仓库/分支：`BDF Studio` / `devin/1797218215-v04-gpu-validation`（基线 `edbfb246e4495ca120ab241b8b205d4961847da5`）  
结论：**PASS**。Track B（SoulX-Singer 热 Worker/规范化/新手体验）与 Track A（ACE Music v1 Flash 本地服务）均在物理 NVIDIA T4 上跑通；真机验证阶段未设置 `BDF_STUDIO_CI_SYNTH_FIXTURE`，`/api/health.fixture_mode=false`，未用 mock 冒充真机结果。

## 1. 环境与版本

| 项 | 实际值 |
| --- | --- |
| GPU | Tesla T4，SM75，15360 MiB；driver 580.196.07；driver CUDA 13.0 |
| BDF Studio Python | Python 3.12.16 |
| BDF Studio torch stack | `{'torch': '2.15.0+cu132', 'torchaudio': '2.11.1+cu132', 'torchcodec': '1.0.0+cu132', 'numpy': '2.3.5', 'cuda_available': True, 'capability': (7, 5), 'torch_cuda': '13.2'}` |
| ffmpeg | `ffmpeg version 4.4.2-0ubuntu0.22.04.1 Copyright (c) 2000-2021 the FFmpeg developers`；已确认 filter 中存在 `rubberband`、`ass`、`subtitles` |
| SoulX-Singer checkout | `81aeb3ae772c70093c3de74dc23c92d983801ae4` |
| acemusic CLI | `acemusic 0.1.2 (ACE Music V1 Flash)` |
| ACE-Music-V1-Flash checkout | `f2a5da7254dd8721c67af88935448150e75cb853` |
| acemusic runtime | `{'python': '3.13.18', 'torch': '2.14.0+cu130', 'vllm': '0.34.0', 'torch_cuda': '13.0'}` |

## 2. Track B — SoulX-Singer 真机验证

### 2.1 上游契约与热 Worker

- 上游 `external/SoulX-Singer/cli/inference.py` **确实包含** `--auto_shift`（并在 `process(... auto_shift=args.auto_shift, pitch_shift=args.pitch_shift)` 中传递）；`cli/inference_svc.py` 同样支持。因此无需把 SVS auto-shift 改写成手工整数 `--pitch_shift`；手工 `-12..12` clamp 只适用于该 fallback/手动路径，native auto-shift 不被额外 clamp。
- 真实服务日志与验证 JSON 中未出现 `protocol_fallback`；以下三次 SVS 均复用同一热 Worker pid。
- 为避免 clip 输出缓存绕过神经推理，第 2/3 次重复渲染只改首个歌词字，参考声源和音高保持不变；`reference_preprocess_cache_hit_on_repeats=true`。

| 调用 | Worker pid | mode | renders_completed | warm_hits | alive |
| --- | --- | --- | ---: | ---: | --- |
| SVS 第 1 次 | 246285 | svs | 1 | 0 | yes |
| SVS 第 2 次 | 246285 | svs | 2 | 1 | yes |
| SVS 第 3 次 | 246285 | svs | 3 | 2 | yes |
| SVC 切换后 | 246285 → 247466 | svs → svc | 4 | 2 | yes |

### 2.2 冷/热耗时

| 场景 | 端到端秒 | 纯推理秒 | 证据 |
| --- | ---: | ---: | --- |
| 冷启动对照（`BDF_STUDIO_SOULX_WARM_WORKER=0`） | 59.11 | 30.84 | score；裸参考、无规范化/移调 |
| 热 Worker 第 1 次（模型冷加载） | 63.57 | 30.20 | pid 246285；renders=1 warm_hits=0 |
| 热 Worker 第 2 次（热命中） | 13.37 | 10.18 | 同 pid 246285；renders=2 warm_hits=1 |
| 热 Worker 第 3 次（热命中） | 13.35 | 10.18 | 同 pid 246285；renders=3 warm_hits=2 |

说明：第 1 次热 Worker 渲染前已清空 `cache_warm`，reference preprocessing executed=true；第 2/3 次确认命中缓存。热命中纯推理为 10.18/10.18 s（10 s 级）；端到端另有约 2–3 s 的 F0 提取、acoustic metrics 与诊断图写出，不是 `preprocess_reference` 未命中（repeat hit=true）或子进程重载（pid 未变）。

### 2.3 显存与进程生命周期

| 阶段 | used MiB | free MiB |
| --- | ---: | ---: |
| 空闲基线（BDF Studio server 已启动、未加载模型） | 275 | 14637 |
| SVS 热 Worker 常驻 | 3337 | 11576 |
| SVC 热 Worker 常驻/跨模式切换后 | 3627 | 11286 |
| 显式 `POST /api/system/soulx-worker/unload` 后 | 275 | 14638 |

补充的短 idle timeout 实机验证（`BDF_STUDIO_SOULX_IDLE_TIMEOUT_S=8`）：

| 检查 | 结果 |
| --- | --- |
| render 完成后 Worker | alive=true, pid=72996, memory=3272/11641 MiB |
| idle 自动卸载 | 连续观察到 alive=true 后转 false；卸载后 memory=342/14571 MiB |
| orphan process | idle 后 `[]`；cancel 后 `[]` |
| cancellation | inference 已开始后取消，final_status=`canceled`，memory=217/14695 MiB |

显式 unload 后 `worker_pid_exists_after_unload=false`，`worker_processes_after_unload=[]`。最终代码完整验证中 unload 后 275 MiB，相对同轮 baseline 275 MiB 的差值为 +0 MiB。调试初期的 323 MiB vs 212 MiB 曾暴露 API 进程内 CUDA ASR primary-context 常驻问题，已作为真机 bug 修复。最终代码的 SVC+ASR 专项复核：baseline 272/14641 MiB；SVC 常驻后 3627/11286 MiB；显式 unload 后 275/14638 MiB（相对 baseline +3 MiB），`python -m bdf_studio.engines.soulx_worker` orphan=[]。CUDA faster-whisper 已在短生命周期子进程中运行，API 进程不再 captive CUDA primary context。

### 2.4 参考规范化、音域适配与音频指标

参考声源 `soulx_demo_zh_prompt.mp3`：RMS -27.44 dBFS → normalized RMS -18.00 dBFS；归一化缓存命中=true。峰值保护生效（normalized true peak -4.30 dBFS，低于 -1 dBFS 上限）。内置 premade voice 与上游 `example/audio/zh_prompt.mp3` sha256 相同（9eee516cb8637629…），最终复核脚本使用内置路径。  
auto-shift（SVS）：实际 prompt metadata `note_pitch` 的上游式 `torch.median` 为 66、目标音符中位数 64，按上游 score-control 公式 `round(prompt_median - target_median)` 复核内部 `f0_shift=+2`；B2 相对 B1 的实测中位音高差 **+2.3 semitone**（B1 63.6 → B2 65.9）。  
auto-shift（SVC）：按上游公式 `round(log2(prompt_f0_median / target_f0_median) * 12)` 使用实际缓存 F0 复核内部 pitch shift **+13 semitone**（174.6 Hz → 367.5 Hz）；声学实测 target→B4 中位音高 53.1 → 66.0 MIDI，差 **+12.9 semitone**。

| 样本 | 实际 control mode | reference normalization | CLI `--pitch_shift` / `--auto_shift` | 移调证据 |
| --- | --- | --- | --- | --- |
| B1 | `score` | bypass（冷启动裸参考） | `0` / false | 0 |
| B2 | `score` | hit（-18 dB RMS cache） | `0` / true | 上游内部 `f0_shift=+2`；声学实测 +2.3 |
| B3 | 继承 B2 渲染输入；混音导出不再走 SVS | hit | `0` / true | 同 B2，叠加 polish FX |
| B4 | SVC（无 score/melody 控制模式） | hit | `0` / true | 上游内部 `pitch_shift=+13`；声学实测 +12.9 |

| 文件 | 时长 s | 采样率 Hz / ch | RMS dBFS | 样本峰值 dBFS | True Peak dBFS | 说明 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `sample_b1_baseline_raw.wav` | 5.75 | 24000 / 1 | -27.77 | -13.53 | -13.50 | control=`score`；norm bypass；shift=0 |
| `sample_b2_norm_shift_dry.wav` | 5.75 | 24000 / 1 | -19.00 | -4.37 | -4.20 | control=`score`；norm hit；内部 shift +2 |
| `sample_b3_norm_shift_polish.wav` | 6.19 | 48000 / 2 | -16.95 | -3.14 | -3.10 | B2 + `bdf_vocal_polish` 导出混音 |
| `sample_b4_svc.wav` | 6.71 | 24000 / 1 | -17.77 | -4.36 | -4.20 | SVC 热 Worker；auto_shift=true |
| `sample_a1_flash_score_to_song.wav` | 8.00 | 48000 / 2 | -19.62 | -4.71 | -4.70 | Flash score-to-song 48 kHz stereo |
| `sample_a1_flash_vocal_stem.wav` | 8.00 | 44100 / 2 | -21.21 | -7.11 | -7.10 | Demucs vocals |
| `sample_a1_flash_instrumental_stem.wav` | 8.00 | 44100 / 2 | -25.26 | -8.77 | -8.80 | Demucs accompaniment |

独立试听抽测（客观指标之外的出声/可懂度检查；详见 `data/audio_listening_qc.json`）：

| 文件 | 独立试听抽测 |
| --- | --- |
| `sample_b1_baseline_raw.wav` | 唱出“微风轻轻吹过安静的小河”；无明显 artifact 或显著静默。 |
| `sample_b2_norm_shift_dry.wav` | 唱出“微风轻轻吹过安静的小河”；音高旋律清晰，无明显 artifact。 |
| `sample_b3_norm_shift_polish.wav` | 人声清晰；可听见较明显混响与后期抛光处理，无明显 artifact。 |
| `sample_b4_svc.wav` | 连续清晰歌唱人声；可按源词识别“像我这样懦弱的人 / 凡事都要留几分”，无明显 artifact 或长时间静默。 |
| `sample_a1_flash_score_to_song.wav` | 轻柔音乐盒/钢琴质感伴奏，约 1 秒后进入清晰女声；无明显 artifact 或静默。 |

### 2.5 前端真实服务核验

使用真实后端（fixture_mode=false）浏览器验证通过：

- 新建工程/人声轨默认允许空白 lyric；开启 `Auto-fill lyric on new notes` 后中文新音符自动填 `啦`；`Fill lyrics` 可补齐空白 lyric。
- 内置 `Open Demo Voice · Mandarin` 的舒适音域条可见；RenderPanel 显示 `Comfort pitch range: C4–A4 (median F#4)`。上游分析值为 60.1–68.5 MIDI，68.5 位于 G#4/A4 中间，界面按最近半音显示为 A4。
- 平音符 auto 模式显示 `Active control: Score (Natural AI)`。
- `Apply Vocal Polish FX` 成功，实际效果链为 `vocal_eq`, `vocal_deesser`, `vocal_compressor`, `studio_reverb`。
- 额外发现并修复了钢琴卷帘 actions popover 中 DawSlider 命中框被 legacy toolbar CSS 压窄的问题；修复后右侧点击 Row slider 可将 row height 从 8 调到 26，命中框实测与可视轨道同宽。

## 3. Track A — ACE Music v1 Flash 真机联调

### 3.1 T4/SM75 启动结论

Track A **没有**不可绕过的 T4 硬门槛。真实现象是：

- vLLM 日志：`Cannot use FA version 2 ... compute capability >= 8`，随后真实选择 `TRITON_ATTN attention backend`；
- 权重日志显示 bf16 权重载入时 cast 到 `torch.float16`；INT8 compressed-tensors 使用 Marlin kernel；
- `causal_conv1d` 未安装时 transformers 使用 PyTorch reference implementation（更慢但不是错误）；
- 首次非 staged 服务也能 ready，但手动观测就绪后显存为 13602 MiB used / 1311 MiB free，无法安全叠加 Demucs；因此最终使用官方支持的 `--staged`，串行加载/卸载 LM 与音频模型。

最终启动：`acemusic service start --models ~/.local/share/acemusic/models --out ... --port 23765 --staged --json`，BDF Studio 实际连接 `http://127.0.0.1:23765`。`/api/startup` 显示 LM/vLLM、DiT/PyTorch、decoder/PyTorch 均 loaded+warmed；`/api/launch.applied` 为 precision=`int8`, staged=`True`, gpu_memory_utilization=0.5。由于 staged 空闲时 LM 已卸载，空闲 `/api/info` 中 `lm_backend/flash_precision` 为 null 是预期行为。

ACE 显存观测：staged 空闲音频模型 5963/8949 MiB；生成峰值观测 12684/2228 MiB；停止服务后 210/14703 MiB。

Flash wake 跨引擎驱逐专项实测：先完成真实 SVC 并使 SoulX worker 常驻 (pid=250797, memory=3630/11283 MiB)，随后 `POST /api/flash/wake` 返回 HTTP 503（该专项执行时 acemusic 已停止，503 是预期）；关键是即使服务不可用，BDF Studio 也已先执行 `vram_manager.evict_all()`，worker alive=False、orphan=[]、memory=275/14638 MiB。

### 3.2 BDF Studio ABC 输入

`POST /api/projects/{id}/export/abc` 与 Flash session 创建使用完全一致；`endpoint_matches_session_export=true`，note_count=11，chord_count=4，keyscale=C major，duration=8 s。完整 ABC：

```abc
X:1
T:V04 Flash score validation
M:4/4
L:1/16
Q:1/4=120
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
K:C
V: Vocal
"C"C4D4E4G4|"Am"G4E4D4C4|"F"D4E4G4z4|"G"z16|
```

### 3.3 真实契约核对

| 契约点 | 真实结果 |
| --- | --- |
| `POST /api/sessions` 返回 | 上游 keys=['batch', 'id', 'options', 'song', 'status']；`id` present=true，`session_id` present=false |
| `/api/info` / identity | identity={'service': 'acemusic', 'version': '0.1.2'}；readiness=ready；audio_backend=pytorch；audio_device=cuda |
| metadata | required fields present=true；实际 metadata: bpm=120, keyscale=C major, timesignature='4', duration=8, language=zh |
| ABC events | `abc_final` absent；单个 `abc` event chars=166，与 BDF Studio 导出 ABC 内容一致（忽略末尾换行）=True |
| audio events | [{'start': 0, 'end': 215040, 'sample_rate': 48000}, {'start': 215040, 'end': 384000, 'sample_rate': 48000}]；最终 end=384000 frames 与下载 WAV frames=384000 一致 |
| PCM | start=0,end=48000 字节 384000 == end*8 384000；dtype=f32le stereo 48k；finite=True；peak=0.009132；clipped=False |
| pause/resume/stop/retake | paused=paused；resume running=True 且 audio 215040→983040 frames；stopped=stopped；retake fork_seen=True |
| import + split_stems | import response keys=['clip', 'media', 'project', 'separation_job', 'track']；Demucs job=completed；engine=Demucs htdemucs |

score-to-song generation：status=`complete`，elapsed=36.13 s，event_count=38。`POST /api/sessions/{id}/score` 返回 keys=['abc', 'seconds', 'source']，source=`song`，seconds=8.0。

上游差异/BDF Studio 修复：当调用方提供 `score` 让 Flash 跟谱生成时，真实服务发送 `abc` 事件，不发送 `abc_final`；随后以 `stage_end(stage=abc, reason=given)` 明确这是给定完整乐谱。BDF Studio 原来只收集 `abc_final`；已修复为仅在该类完成边界（`given`/`retained`/`transcribed`）存在时把最新 `abc` 作为 supplied/retained-score fallback，且明确不把单个或多个流式部分 `abc` 当作 final，并补了正/反回归测试。

## 4. 真机修复清单

| 修复 | 回归覆盖 |
| --- | --- |
| Linux/NumPy 2.x 下不再让上游 SoulX requirements 将中央 CUDA torch/torchaudio 降级到 NumPy-1 ABI 时代版本；`torchcodec` 改为不限定上游旧 pin | `tests/test_bootstrap_hardware_requirements.py` |
| REST 顺序建音符时把相邻/包含音符归入同一 durable vocal clip，避免 11 音符短语被迁移成 11 个独立神经渲染 clip | `tests/test_note_creation_strictness.py` |
| lyric/language PATCH 自动清除旧的派生 phonemes，避免 stale derived phonemes 被误判为手动 override | `tests/test_note_creation_strictness.py` |
| CUDA faster-whisper 转写移入短生命周期子进程，同时显式 SoulX unload 释放 server 进程内缓存；修复 worker 已消失但显存不回落，专项复核 unload 后 +3 MiB、完整验证 +0 MiB | `tests/test_audio_clip_editing.py`, `tests/test_soulx_warm_worker.py` |
| 热 Worker idle 计时改为宿主输出 adoption 完成后才启动，并给异常路径有界 grace timeout；修复短 idle timeout 下后处理期间误卸载/测试顺序依赖 | `tests/test_soulx_warm_worker.py::test_warm_worker_idle_clock_starts_after_host_output_adoption` |
| Flash supplied-score `abc` event fallback | `tests/test_acemusic_flash.py` |
| PianoRoll actions popover DawSlider 命中框 CSS | `frontend/scripts/test-v04-flash-and-vocal-assist.mjs` |
| 补齐 System Diagnostics 中 `Offline`/`Cold` 的中文翻译键，修复基线 frontend-contract 后端门禁失败 | `tests/test_runtime_diagnostics.py::test_system_diagnostics_frontend_contract` |
| 恢复 karaoke visualizer 的独立 FFmpeg 音频输入（含 range/cover `audio_seek` 对齐），避免共享输出音频输入的 EOF/资源耦合 | `tests/test_windows_portability.py::test_karaoke_export_bounds_gradient_duration_and_decouples_visualizer_input` |
| handoff `/var` policy 同时接纳平台 `tempfile.gettempdir()` 与既有 Unix/macOS temp roots，消除 Windows portability 静态扫描失败且不放宽系统目录拦截 | `tests/test_windows_portability.py::test_no_hardcoded_tmp_or_bash_curl_in_python_sources`, `tests/test_m52_daw_handoff.py` |
| backend CI test job 补装 frontend dependencies，修复 fingerprint parity test 在 ubuntu/windows 缺少 `frontend/node_modules/typescript` | GitHub Actions ubuntu/windows test |
| `atomic_write_text` 按精确文本字节写出（`newline=""`），ABC 等文本导出不再在 Windows 被转成 CRLF | `tests/test_abc_score_exporter.py`, GitHub Actions windows test |
| `soulx_phone_set.json` 通过 `.gitattributes` 固定 LF checkout，保持 byte-exact upstream snapshot hash | `tests/test_pronunciation_harmony.py`, GitHub Actions windows test |
| 修正 off-Windows shortcut 与 plugin broad-root 测试的平台假设，不再把 POSIX-only `/` 当跨平台输入 | `tests/test_desktop_runtime.py`, `tests/test_m51_plugin_host.py`, GitHub Actions windows test |
| `frontend/package-lock.json` 版本元数据与 package.json 同步（0.3.0） | npm/tsc/build 门禁 |

## 5. 最终串行门禁回显

真机验证均在 fixture off 下完成。以下后端回归按项目 CI 约定使用 `BDF_STUDIO_CI_SYNTH_FIXTURE=1` 的显式 orchestration fixture；它们只是回归门禁，不作为真机音频证据。

### Ruff

```text
$ .venv/bin/ruff check bdf_studio scripts tests
All checks passed!
```

### Frontend

```text
$ cd frontend && npx tsc --noEmit && npm test && npm run build
110 passed / 0 failed across 21 scripts
# pass 4
# pass 2
# pass 4
# pass 7
# pass 4
# pass 2
# pass 5
# pass 2
# pass 4
# pass 7
# pass 5
# pass 8
# pass 5
# pass 12
# pass 9
# pass 5
# pass 2
# pass 6
# pass 5
# pass 6
# pass 6
✓ built in 583ms
```

### Backend core（非 e2e 全量，含本轮指定文件）

```text
$ BDF_STUDIO_CI_SYNTH_FIXTURE=1 .venv/bin/python -m pytest --ignore-glob='tests/*_e2e.py' -o addopts='' -q --timeout=180 --durations=15
1107 passed, 2 skipped, 11 warnings in 1014.81s (0:16:54)
```

补充 CI smoke e2e（非用户强制门禁，但与 GitHub CI 相同）：

```text
$ BDF_STUDIO_CI_SYNTH_FIXTURE=1 .venv/bin/python -m pytest tests/test_studio_smoke_e2e.py -q -o addopts='' --timeout=90 --tb=short
1 passed in 10.04s
```

GitHub PR CI 最终状态：lint、frontend、smoke-e2e、test(ubuntu-latest)、test(windows-latest) 全部通过。

完整原始输出保存在 `artifacts/v04_gpu_validation/gates/`。

## 6. 交付文件

- `audio/sample_b1_baseline_raw.wav`
- `audio/sample_b2_norm_shift_dry.wav`
- `audio/sample_b3_norm_shift_polish.wav`
- `audio/sample_b4_svc.wav`
- `audio/sample_a1_flash_score_to_song.wav`
- `audio/sample_a1_flash_vocal_stem.wav`
- `audio/sample_a1_flash_instrumental_stem.wav`
- `data/sample_a1_flash_score_to_song.abc`
- `data/server_validation.json`, `data/svc_memory_revalidation.json`, `data/flash_wake_eviction.json`, `data/idle_cancel_validation.json`, `data/flash_validation.json`, `data/flash_score_events.json`
- `frontend_evidence/ui_validation_contact_sheet.png`, `frontend_evidence/slider_hitbox_fix_evidence.png`
- 原始服务日志：`logs/`, `acemusic_out/logs/`

