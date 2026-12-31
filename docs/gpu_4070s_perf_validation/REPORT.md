# BDF Studio RTX 4070 Super (12 GB) GPU Runtime Profiling, Tuning & QA Validation Report

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

- **Date**: 2026-12-16
- **Baseline Commit**: `main` at `0aab5c3` (`v0.5.0`)
- **Branch**: `feat/gpu-runtime-4070s-tuning`
- **Target Hardware**: Windows 11 x64, AMD Ryzen 5 5600X (6C / 12T), 32 GB RAM, NVIDIA GeForce RTX 4070 Super 12 GB (Ada Lovelace, `SM 8.9`, 12282 MiB VRAM)
- **Software Stack**: Python 3.12, PyTorch `2.7.1+cu128`, `onnxruntime-gpu 1.24.4` (plus isolated `onnxruntime-directml 1.24.4` verification environment), `acemusic 0.2.2` (`vllm 0.33.0`, `lm-int8` + DiT + Decoder), CHiAKi `v1.8.1` DiffSinger voicebank + Apache-2.0 NSF-HiFiGAN vocoder, SoulX-Singer SVS/SVC weights, ACE-Step 1.5 Turbo & Base weights.
- **Methodology**: Strictly serial single-engine GPU execution (zero co-resident models unless explicitly testing cross-service VRAM contention), full unload between runs, reproducible inputs/seeds stored in an isolated temporary evaluation directory outside the repository, and silent multimodal audio inspection via `read_file` on rendered WAV outputs.

---

## 1. Executive Summary

| Engine / Workflow | Baseline (Stage 1 on `0aab5c3`) | Final Tuned Default (Stage 2 on 4070S) | Measured Delta | Default Promotion Decision |
|---|---|---|---|---|
| **DiffSinger ONNX (CHiAKi, ZH 16-note HQ-20, hot)** | CPU (`t=4`): `5123.5 ms` (`RTF 0.634`); CUDA IO=0: `743.2 ms` (`RTF 0.092`); CUDA IO=1: `717.9 ms` (`RTF 0.089`) | CUDA `auto` (library mtime cache + zero-copy CUDA chaining): **`573.3 ms`** (`RTF 0.071`) | **-22.9%** vs Stage 1 CUDA IO=0 (**8.9x** vs CPU) | Promoted: Windows ORT CUDA DLL auto-preload, `DiffSingerLibrary` mtime cache, refined `auto` IO binding, GPU-preserving FP16 fallback, per-model DirectML fallback. Precision stays `fp32`. |
| **DiffSinger ONNX (ZH 16-note Draft-8, hot)** | CPU (`t=4`): `3688.5 ms`; CUDA IO=0: `468.7 ms`; CUDA IO=1: `497.3 ms` | CUDA `auto`: **`350.1 ms`** (`RTF 0.043`) | **-25.3%** vs IO=0 / **-29.6%** vs IO=1 (**10.5x** vs CPU) | Promoted (`Draft` preset + refined `auto` IO binding eliminates short-phrase sync penalty). |
| **DiffSinger ONNX (2-phrase edit P2, HQ-20)** | CUDA IO=0: `487.5 ms`; CUDA IO=1: `509.9 ms` | CUDA `auto`: **`375.7 ms`** (`RTF 0.044`, 1 phrase cache hit) | **-22.9%** vs IO=0 / **-26.3%** vs IO=1 | Promoted (`>= 250 ms` rest split + phrase/predictor cache). |
| **DiffSinger ONNX (`CUDA + fp16` opt-in)** | Dropped to CPU (`5643.3 ms`) due to CHiAKi `Cast` type mismatch blacklisting CUDA | Stays on CUDA in FP32 fallback: **`567.0 ms`** (`precision_fallback="fp32"`) | **10.0x** faster failure recovery | Fixed fallback path; default precision stays `fp32`. |
| **DiffSinger ONNX (`DirectML` opt-in)** | Crashed on `acoustic.onnx` (`0x80070057` / GBK `UnicodeDecodeError`) | Succeeds via per-model CPU fallback (`acoustic.onnx` only): HQ-20 **`2072.9 ms`**, Draft-8 **`889.9 ms`** | **2.5x–4.1x** vs CPU (`t=4`) | Promoted per-model runtime fallback for DirectML. |
| **SoulX-Singer SVS (16-note / 8.25 s, warm)** | Cold CLI: `24653 ms`; Warm `auto=fp32`: wall `3004.1 ms` / infer `2772.2 ms` (`+3191 MiB`); Warm `bf16`: wall `2877.0 ms` (`+4129 MiB` bloat) | Warm `auto=bf16` (SDPA + native BF16 + FP32 `mel`/`vocoder`): wall **`2101.7 ms`** / infer **`1893.1 ms`** (`RTF 0.255`, **`+2943 MiB`**) | **-30.0%** wall / **-31.7%** infer; **-1186 MiB** vs Stage 1 `bf16`, **-248 MiB** vs Stage 1 `fp32` | **Promoted to `SM >= 8.0` default (`auto -> bf16`)**; `SM < 8.0` and CPU remain `fp32`. Opt-in `compile=1` reaches **`875.6 ms`** infer (`RTF 0.130`), kept opt-in due to `8.1–32.3 s` compile cold start. |
| **SoulX-Singer SVC (8.0 s, warm)** | Cold CLI: `32482 ms`; Warm `auto=fp32`: wall `2945.8 ms` / infer `2645.5 ms` (`+3332 MiB`); Warm `bf16`: **crashed** (`WhisperEncoder` `.numpy()` on BF16) + reload thrash (`27182 ms`, `8411 MiB`) | Warm `auto=bf16` (SDPA + native BF16 + FP32 `whisper_encoder`): wall **`2022.4 ms`** / infer **`1757.4 ms`** (`RTF 0.253`, **`+3175 MiB`**), 0 fallbacks | **-31.3%** wall / **-33.6%** infer; crash & reload thrash eliminated | **Promoted to `SM >= 8.0` default (`auto -> bf16`)**; sticky `fallback_fp32_keys` prevents reload thrashing. |
| **ACE-Step 1.5 (12 s `text2music` / `repaint` / 10 s `vocal2bgm`)** | Hardcoded `10.5 GB` VRAM gate blocked 12 GB Windows desktop (`9.3–10.8 GB` free); with gate bypassed, warm `bf16` full offload took `8030 ms` (`t2m`), `10854 ms` (`repaint`), `10137 ms` (`v2b`) | Adaptive `BDF_STUDIO_ACESTEP_OFFLOAD=auto` + `5.8 GB` floor / `8.8 GB` preferred gate auto-selects **`none`** on 12 GB 4070S: raw warm `1369.9 ms` (`t2m`), `2341.5 ms` (`repaint`), `3679.7 ms` (`v2b`); full `ACEStepEngine` E2E **`2491.5 ms`** (`t2m`), **`3028.2 ms`** (`repaint`), **`3987.4 ms`** (`v2b`); HTTP warm `10 s` **`1819–1905 ms`** (`1473.5 ms` infer) | **3.6x–5.9x** faster `t2m`, **3.6x–4.6x** faster `repaint`, **2.5x–2.8x** faster `v2b`; unblocked 12 GB Windows desktops | **Promoted to `SM >= 8.0` BF16 default (`auto` adaptive offload)**; `SM < 8.0`, CPU, and explicit `fp32` keep `10.5 GB` + `full` offload. `compile=1` kept off (`+9.8%` to `+10.3%` slower than eager SDPA/cuDNN). |

---

## 2. Stage 1 vs Stage 2 Engine Benchmarks

### 2.1 DiffSinger ONNX (`bdf_studio/engines/diffsinger.py`, `bdf_studio/core/diffsinger_library.py`)

#### Root Causes Discovered by Real-GPU Profiling
1. **Windows ORT CUDA DLL Discovery**: `onnxruntime-gpu 1.24.4` failed to find `cudnn64_9.dll` / CUDA runtime DLLs under `site-packages/nvidia/*/bin` and `torch/lib` without explicit DLL directory registration, causing silent fallback to CPU unless preloaded. Fixed by `preload_ort_cuda_libraries()` without importing `torch`.
2. **cuDNN 9 Conv1d Algorithm Search**: Empirical comparison on Ada Lovelace (`SM 8.9`) confirmed `cudnn_conv_algo_search=HEURISTIC` (`282.1 ms` acoustic + vocoder) is **14.1x faster** than `DEFAULT` (`3969.6 ms`, which triggers cuDNN 9 Conv1d fallback kernels). `HEURISTIC` is preserved as default.
3. **Per-Render Library Disk Scan Overhead**: `cProfile` revealed `DiffSingerLibrary.list_voicebanks()` / `list_vocoders()` re-walked voicebank directories and re-parsed YAML configs (~75–80 ms) on every `synthesize()` call. Adding thread-safe directory/file mtime-signature caching (`_dir_snapshot`, `_watched_voicebank_files`) removed that overhead completely while auto-invalidating on file edits.
4. **IO Binding Crossover on Short Phrases**: Stage 1 `CUDA IO=1` forced host-to-device binding overhead on every standalone call, making short phrases (`draft8`, `2-phrase`) 5–10% slower than `CUDA IO=0` (`497.3 ms` vs `468.7 ms` on `draft8`; `1137.5 ms` vs `1036.0 ms` on `2-phrase`). Refining `auto` mode to use fast C++ `session.run` for CPU-output calls while enabling true zero-copy GPU-resident `OrtValue` chaining (`linguistic -> dur/pitch/variance` and `acoustic -> vocoder` when mel base matches) beat both Stage 1 IO=0 and IO=1 across all cases.
5. **ONNX FP16 Conversion Incompatibility**: `onnxconverter_common` produces invalid `Cast` output type mismatches on OpenUtau CHiAKi models (and hangs indefinitely when `Loop`/`If` subgraphs are added to `op_block_list`). Stage 1 mistakenly blacklisted `CUDAExecutionProvider` after FP16 load failure, dropping to CPU (`5643.3 ms`). Stage 2 retries the original FP32 `.onnx` on the same GPU provider (`567.0 ms`, `precision_fallback="fp32"`). Default precision remains `fp32`.
6. **TensorRT & DirectML Real-Machine Behavior**:
   - `BDF_STUDIO_DIFFSINGER_TRT=1` on a host without standalone TensorRT runtime DLLs (`nvinfer_10.dll`) gracefully falls back to `CUDAExecutionProvider` (with slightly higher init/fallback overhead: `1005.2 ms` vs `573.3 ms` hot HQ-20); TRT remains opt-in (`0`), with cache relocated to persistent `runtime_cache_dir("ort_trt")`.
   - `onnxruntime-directml 1.24.4` fails at runtime specifically on CHiAKi `acoustic.onnx` (`0x80070057`, raising a localized `UnicodeDecodeError` in Windows Python bindings). Adding per-model runtime CPU fallback (`_cpu_fallback_models`) keeps `linguistic`/`dur`/`pitch`/`variance`/`vocoder` on DirectML GPU while running only `acoustic.onnx` on CPU, achieving `2072.9 ms` HQ-20 (`2.5x` vs CPU) and `889.9 ms` Draft-8 (`4.1x` vs CPU).

#### DiffSinger Full A/B Matrix (CHiAKi v1.8.1, ms, lower is better)

| Test Case (Audio Dur) | CPU (`t=4`) | S1 CUDA IO=0 | S1 CUDA IO=1 | S1 CUDA FP16 (bug) | S1 CUDA TRT (no DLL) | **S2 CUDA `auto` (New Default)** | S2 CUDA FP16 (Fixed Fallback) | S2 DirectML `auto` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `zh16_cold_hq20` (8.08 s) | 6790.6 | 3513.6 | 3362.5 | 9689.4 (CPU) | 3867.1 | **2766.0** | 7125.9 | 6957.0 |
| `zh16_hot_hq20` (8.08 s) | 5123.5 | 743.2 | 717.9 | 5643.3 (CPU) | 1005.2 | **573.3** (`RTF 0.071`) | 567.0 (`fp32`) | 2072.9 (`RTF 0.257`) |
| `zh16_hot_balanced12` (8.08 s) | 4403.2 | 599.9 | 610.5 | 4447.9 (CPU) | 710.8 | **471.3** (`RTF 0.058`) | 478.5 | — |
| `zh16_hot_draft8` (8.08 s) | 3688.5 | 468.7 | 497.3 | 4317.0 (CPU) | 531.0 | **350.1** (`RTF 0.043`) | 350.8 | 889.9 (`RTF 0.110`) |
| `zh4_hot_hq20` (2.08 s) | 1529.5 | 563.6 | 551.6 | 2000.9 (CPU) | 592.3 | **411.2** (`RTF 0.198`) | 394.0 | — |
| `ja_kanji_hot_hq20` (4.20 s) | 2699.6 | 635.8 | 622.0 | 2979.9 (CPU) | 719.8 | **560.5** (steady `476.6`) | 476.6 | — |
| `zh_2phrase_full_hq20` (8.58 s) | 5230.9 | 1036.0 | 1137.5 | 5844.9 (CPU) | 1183.9 | **835.0** (`RTF 0.097`) | 832.2 | — |
| `zh_2phrase_edit_p2_hq20` (8.58 s) | 2681.9 | 487.5 | 509.9 | 2946.1 (CPU) | 550.8 | **375.7** (`RTF 0.044`) | 376.6 | — |

- **VRAM (CUDA)**: Baseline `2922 MiB` -> loaded `4737 MiB` (`+1815 MiB` for 8 CHiAKi sessions) -> after `unload()` `3125 MiB` (only ~`200 MiB` in-process ORT CUDA primary context, released completely on process exit).

---

### 2.2 SoulX-Singer (`bdf_studio/engines/soulx_worker.py`, `scripts/patches/soulx_sdpa_and_infer_speedup.patch`)

#### Root Causes Discovered by Real-GPU Profiling
1. **Eager Attention & Per-Step Redundancy in Upstream `DiffLlama`**: Upstream SoulX initialized `LlamaConfig(attn_implementation="eager")`, rebuilt a dense 4D mask even when `x_mask`/`prompt_mask` were `None`, executed 1,024 redundant `.clone()` calls when `return_dict=False`, and recomputed `cond_mlp` 64 times per diffusion call. Switching to non-causal PyTorch `sdpa` (`CUDNN_ATTENTION` `0.043 ms/call` / `EFFICIENT_ATTENTION` `0.052 ms/call` on Windows `SM 8.9`, vs `0.345 ms/call` eager = **8x faster attention**) plus hoisting `cond_mlp` cut pure FP32 inference by **23.2%** (SVS) and **33.2%** (SVC) with zero mathematical change. Managed cleanly via `scripts/patches/soulx_sdpa_and_infer_speedup.patch` and reinforced by `_enable_soulx_sdpa_attention()` at runtime.
2. **Stage 1 Autocast VRAM Bloat & SVC Whisper BF16 Crash**: Stage 1 wrapped inference in `torch.autocast("cuda", bfloat16)` over FP32 weights, which allocated duplicate BF16 weight caches (`+938 MiB` VRAM bloat: `4129 MiB` vs `3191 MiB`) and crashed SVC `WhisperEncoder.encode()` (`.numpy()` does not support `bfloat16`), then triggered a cache-key mismatch loop that reloaded the model on every subsequent call (`24.1 s` load, `8411 MiB` peak). Stage 2 casts diffusion/encoder submodules (`note_*_encoder`, `f0_encoder`, `preflow`, `cfm_decoder`) to **native `bfloat16`** in-place while strictly isolating `mel`, `vocoder`, and `whisper_encoder` in FP32 with autocast-disabled wrappers, and records sticky `fallback_fp32_keys`.
3. **Stage 1 NO-OP `torch.compile` Target**: Compiling the top-level `SoulXSinger` wrapper was a no-op because `infer()` bypasses `forward()`. Targeting `model.cfm_decoder.model.diff_estimator` with `dynamic=True` plus persistent ASCII-safe `TORCHINDUCTOR_CACHE_DIR` (`configure_torch_compile_cache()`) drops warm SVS inference to **`875.6 ms`** (`RTF 0.130`, **3.17x** faster than Stage 1!) and cuts post-restart cold compile **4.0x** (`32.29 s -> 8.08 s`). Because first-time compilation still adds `32.3 s` (`8.1 s` cached restart), `BDF_STUDIO_SOULX_COMPILE` remains opt-in (`0`).

#### SoulX-Singer Full A/B Matrix (SVS 16-note / 8.25 s, SVC 8.0 s)

| Task & Configuration | Cold Load (`load_ms`) | Steady Warm Wall (`ms`) | Steady Warm Infer (`ms`) | Warm RTF | VRAM Delta (`MiB`) | Fallback / Status |
|---|---:|---:|---:|---:|---:|---|
| **SVS** S1 Cold CLI (`fp32`) | — | 24653.1 (cold) | — | 2.988 | +3187 | OK |
| **SVS** S1 Warm `auto=fp32` | 8127.8 | 3004.1 | 2772.2 | 0.364 | +3191 | OK |
| **SVS** S1 Warm `bf16` (autocast) | 8134.3 | 2877.0 | 2665.4 | 0.349 | +4129 | VRAM bloat (+938 MiB) |
| **SVS** S1 Warm `fp16` | 8415.2 | 3217.1 | 2945.1 | 0.390 | +2923 | Slower than `fp32` |
| **SVS** S1 Warm `bf16 + compile` (NO-OP) | 9656.3 | 2793.7 | 2575.0 | 0.339 | +4135 | NO-OP top-level compile |
| **SVS** S2 Warm `fp32` (SDPA patch) | 8755.7 | 2366.7 | 2128.6 | 0.287 | +3017 | OK (-23.2% infer) |
| **SVS** S2 Warm `auto=bf16` (**New SM>=8 Default**) | 8301.9 | **2101.7** | **1893.1** | **0.255** | **+2943** | OK (-31.7% infer, -248 MiB vs S1 fp32) |
| **SVS** S2 Warm `bf16 + compile` (opt-in, cold) | 8247.2 | 1075.4 (run1: 47409) | **875.6** (run1: 32292) | **0.130** | +2988 | Opt-in (`BDF_STUDIO_SOULX_COMPILE=1`) |
| **SVS** S2 Warm `bf16 + compile` (cached restart) | 9723.4 | 1152.9 (run1: 25528) | **915.6** (run1: 8083) | **0.140** | +2941 | Persistent Inductor cache (-75% cold compile) |
| **SVC** S1 Cold CLI (`fp32`) | — | 32481.6 (cold) | — | 4.060 | +3493 | OK |
| **SVC** S1 Warm `auto=fp32` | 12212.0 | 2945.8 | 2645.5 | 0.368 | +3332 | OK |
| **SVC** S1 Warm `bf16` (autocast) | 24120.7 | 27182.5 | 14717.0 | 3.398 | +6301 | **Broken** (Whisper `.numpy()` crash + reload loop) |
| **SVC** S1 Warm `fp16` | 11693.4 | 3275.0 | 2934.6 | 0.409 | +3177 | Slower than `fp32` |
| **SVC** S2 Warm `fp32` (SDPA patch) | 11193.9 | 2002.5 | 1768.0 | 0.250 | +3261 | OK (-33.2% infer) |
| **SVC** S2 Warm `auto=bf16` (**New SM>=8 Default**) | 12583.7 | **2022.4** | **1757.4** | **0.253** | **+3175** | OK (-33.6% infer, 0 crash, 0 fallback) |

---

### 2.3 ACE-Step 1.5 (`bdf_studio/engines/acestep.py`, `acestep_worker.py`, `_acestep_runner.py`, `vram.py`)

#### Root Causes Discovered by Real-GPU Profiling
1. **12 GB Windows Desktop Gate Rejection**: `ACESTEP_CUDA_ESTIMATED_GB = 10.5` (calibrated for Tesla T4 FP32) caused `VRAMManager` to reject ACE-Step on a 12 GB Windows desktop whenever DWM/apps held `> 1.5 GB` (`9.3–10.4 GB` free), even though Ampere+ BF16 peaks at `+4.9 GiB` delta (full offload) or `+7.74 GiB` delta (no offload).
2. **PCIe Offload Bottleneck**: Confirmed ACE-Step already runs PyTorch `sdpa` on Windows `SM 8.9`. Stage 1's hardcoded `offload_to_cpu=True, offload_dit_to_cpu=True` spent ~`6.6 s` per render shuttling weights across PCIe; even `hybrid` (`offload_dit_to_cpu=False`) still spent ~`3.7 s` offloading `text_encoder` and `vae`. Full GPU residency (`none`: `offload_to_cpu=False, offload_dit_to_cpu=False`) fits comfortably inside 12 GB (`+7.74 GiB` delta, `8.88–9.37 GiB` total peak including desktop) and runs `text2music` **5.86x faster** (`1369.9 ms` vs `8029.8 ms` raw warm).
3. **`torch.compile` Regression on ACE-Step**: Enabling `BDF_STUDIO_ACESTEP_COMPILE=1` made warm `text2music` (`1504.8 ms` vs `1369.9 ms`, **+9.8% slower**) and `vocal2bgm` (`4060.4 ms` vs `3679.7 ms`, **+10.3% slower**) worse than eager cuDNN/SDPA while adding `+4.3 s` load time. `BDF_STUDIO_ACESTEP_COMPILE` remains `0` by default (persistent Inductor cache is configured automatically if opted in).
4. **Adaptive Offload & Reclaimable Turbo/Base Resident Accounting**: Added `BDF_STUDIO_ACESTEP_OFFLOAD=auto|none|hybrid|full`, `resolve_acestep_estimated_vram_gb()` (`5.8 GB` hard floor + `8.8 GB` preferred target on `SM >= 8.0` BF16; `10.5 GB` unchanged on `SM < 8.0`, CPU, and explicit `fp32`), and `resolve_acestep_offload_mode()` (`>= 8.8 GB` -> `none`, `>= 7.2 GB` -> `hybrid`, else `full`, with sticky mode for warm hits and reclaimable resident accounting when switching Turbo <-> Base in-place).

#### ACE-Step 1.5 Full A/B Matrix (12 s `text2music`, 12 s `repaint`, 8.2–10 s `vocal2bgm`)

| Configuration | `t2m` Cold Load (`ms`) | `t2m` Warm (`ms`) | `repaint` Warm (`ms`) | `vocal2bgm` Warm (`ms`) | VRAM Delta / Peak (`MiB`) | Notes |
|---|---:|---:|---:|---:|---:|---|
| S1 Cold Subproc (`full` offload) | — | 43718.5 (cold) | 32776.5 (cold) | 36284.3 (cold) | +4948–5163 / 7985 | Baseline cold CLI |
| S1 Warm `fp32` (`full` offload) | 16356.0 | 13363.2 | 21355.5 | 39893.0 (run1) | +8925–9321 / 11547 | Pre-Ampere / FP32 reference |
| S1 Warm `auto` (`full` offload) | 11518.9 | 8257.8 | 11035.3 | 10528.1 | +4268–4757 / 7773 | Legacy `10.5 GB` gate bypassed |
| S1 Warm `bf16` (`full` offload) | 12183.1 | 8029.8 | 10853.9 | 10137.0 | +4275–4876 / 7707 | Legacy `10.5 GB` gate bypassed |
| S1 Warm `bf16 + compile` (`full` offload) | 14304.2 | 8778.1 | 10134.6 | 24123.1 (run1) | +4531–4658 / 6491 | Slower on `t2m` |
| S2 Probe `hybrid` (`offload_dit=False`) | 19215.5 | 5075.7 | 6242.8 | 6895.9 | +6509 / 7671 | Auto fallback tier (`7.2–8.8 GB` free) |
| S2 Probe `none` (`nooffload`, raw worker) | 12328.1 | **1369.9** (`RTF 0.114`) | **2341.5** (`RTF 0.195`) | **3679.7** (`RTF 0.447`) | +7929 / 9091 | `5.86x` faster `t2m` than S1 warm |
| S2 Probe `none + compile=1` | 16629.0 | 1504.8 | — | 4060.4 | +7900 / ~9100 | **-9.8% to -10.3% regression** (kept off) |
| **S2 E2E Default `ACEStepEngine` + Real 12 GB `VRAMManager`** | 19695.7 | **2491.5** (`gen 2237.8`) | **3028.2** (`gen 2754.0`) | **3987.4** (`gen 3778.7`) | Peak 8262–9374 / Unload 1153 | Zero overrides; auto-selects `none`; Turbo->Base switch in-place on same PID |
| **S2 Live HTTP Server (10 s `t2m`, P1-12)** | 38719.5 (total) | **1819.3–1904.6** (`gen 1473.5`) | — | — | Peak 9061 / Unload 1906 | `warm_hits: 0 -> 1 -> 2`, same PID |

---

## 3. Silent Multimodal Blind Listening (`read_file`) Evaluation

All WAV files were inspected silently through Antigravity's multimodal `read_file` audio stream (zero host speaker playback).

| Engine | Audited WAV Group | Pitch & Timing | Articulation & Intelligibility | Artifacts / Noise / Tail Check | Verdict |
|---|---|---|---|---|---|
| **DiffSinger (CHiAKi)** | `diffsinger_s2/cuda_auto/{zh16_hot_hq20, zh_2phrase_edit_p2_hq20}.wav`, `diffsinger_s2/dml_auto/zh16_hot_hq20.wav`, Stage 1 CPU/CUDA/JA Kanji baselines | Accurate 16-note and 2-phrase pitches; clean rest boundary between phrase 1 and phrase 2 | Crisp Mandarin and Japanese (`桜の花が咲く未来`) diction; natural vowel transitions and breath tails | Zero clicks, zero boundary splices, zero sibilant distortion; CUDA `auto` and DirectML `auto` match CPU FP32 reference | **Pass (Lossless)** |
| **SoulX-Singer SVS** | `soulx_s2/{warm_fp32_svs16, warm_bf16_svs16, warm_bf16_compile_cold_svs16}/svs16_run2.wav` | Accurate melody tracking and vibrato stability across all 16 notes | Clear Mandarin syllables with consistent reference timbre across `fp32`, native `bf16`, and `bf16 + compile` | Zero F0 glitches, zero metallic vocoder ringing, zero premature tail truncation | **Pass (Lossless -> `bf16` promoted)** |
| **SoulX-Singer SVC** | `soulx_s2/{warm_fp32_svc8, warm_bf16_svc8}/svc8_run2.wav` | Faithful source pitch contour and expressive phrasing across full 8.0 s clip | Clear English/source articulation; `whisper_encoder` FP32 isolation eliminates Stage 1 crash cleanly | Zero metallic artifacts, zero buzz, zero clipping (`finite=True`) | **Pass (Lossless -> `bf16` promoted)** |
| **ACE-Step 1.5** | `acestep_s2/nooffload_bf16/{t2m_run2_warm, repaint_warm, v2b_run2_warm}` & `acestep_s2/default_auto_e2e/{t2m_run2_warm, repaint_warm, v2b_run2_warm}.wav` | Stable 120 BPM groove; `repaint` punches in smoothly over `[3.0, 7.0] s`; `vocal2bgm` aligns rhythmically and harmonically with vocal input | Clean warm acoustic guitar, soft piano, brushed drums, and strings swell in `repaint` | Zero boundary clicks at repaint crossfades, zero DC offset/NaN, clean stereo decay (`peak -1.0 dBFS`) | **Pass (Lossless -> adaptive `auto` promoted)** |

---

## 4. 12 GB Tight-VRAM Closed-Loop Switching & Server QA Regression

Executed against a live headless loopback `uvicorn bdf_studio.server.app:app` instance and real `acemusic 0.2.2` (`vllm 0.33.0`, `lm-int8` + DiT + Decoder) on the 12 GB RTX 4070 Super (`12282 MiB` total).

### 4.1 VRAM Switching Curve (`nvidia-smi`)

| Step | Event | `nvidia-smi` Used (`MiB`) | Free (`MiB`) | Observed Outcome |
|---|---|---:|---:|---|
| 1 | Idle Windows desktop baseline | 2101 | 9897 | Baseline |
| 2 | DiffSinger CUDA HQ-20 HTTP render | 3148 (peak 3149) | 8850 | Auto DLL preload; `stage_timings_ms` recorded |
| 3 | SoulX-Singer warm BF16 HTTP render | 4334 (peak 5103) | 7664 | Evicted DiffSinger; `last_precision="bf16"`, 0 fallback |
| 4 | `POST /api/system/soulx-worker/unload` | 2116 | 9882 | `-2218 MiB` reclaimed back to baseline |
| 5 | `acemusic 0.2.2 serve --staged` ready | 2814 | 9184 | `--staged` unloads weights when idle; real 10 s Flash generation peaked at `7493 MiB` (`4505 MiB` free) |
| 6 | `POST /api/flash/shutdown` (**P1-11a**) | 2045 | 9953 | `method="/api/shutdown"`, `released=True`, process exited cleanly (`-769 MiB`) |
| 7 | `acemusic 0.2.2 serve` (resident streamed) ready | 7611 | 4387 | Resident Flash holds `+5881 MiB` (above 1730 MiB idle), leaving only `4387 MiB` free |
| 8 | Trigger ACE-Step (`music_backend="acestep"`, `BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM=1`) (**P1-11b**) | 9056 (peak 9848) | 2942 | `VRAMManager` auto-released Flash via `/api/shutdown` (`flash_process_exited=True`), ACE-Step took over in `offload_mode="none"` with 0 OOM |
| 9 | ACE-Step Job #2 & #3 warm hits (**P1-12**) | 9061 / 8997 | 2937 / 3001 | Same PID `21060`, `warm_hits: 0 -> 1 -> 2`, `1819–1905 ms` total audio ready |
| 10 | `POST /api/system/acestep-worker/unload` (**P1-12**) | 1906 | 10092 | `-7091 MiB` reclaimed cleanly; `alive=False` |

### 4.2 Merged Headless Windows & Server QA Checklist

| QA ID | Verification Scope | Real-Machine Result | Status |
|---|---|---|---|
| **P1-04** | Poll `GET /api/jobs` every `0.5 s` across live GPU renders (DiffSinger, SoulX, Flash, ACE-Step x3) | **476 total polls** (`384` in full loop + `92` in 3x ACE-Step run), **`0` disconnects / HTTP errors**, `stage_timings_ms` populated on every job | **PASS** |
| **P1-09** | Real `8.08 s` (`7757` ticks at 120 BPM / 480 PPQ) audio clip -> `[0, 7680]` Music Enhancer `commit(placement="replace")` | `orig_track_clips_after_replace == []`, `sliver_clips_found == []` (zero `duration_ticks: 77` tail sliver; `audio_clips_cut: 1`) | **PASS** |
| **P1-11** | Explicit `POST /api/flash/shutdown` + automatic `BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM=1` handoff from resident Flash (`7611 MiB` used / `4387 MiB` free) to ACE-Step | Explicit shutdown exited Flash cleanly via `/api/shutdown`; auto-release stopped resident Flash automatically and ACE-Step completed in `offload_mode="none"` with 0 OOM | **PASS** |
| **P1-12** | 3 consecutive ACE-Step HTTP tasks verifying `GET /api/system/acestep-worker` + `/unload` VRAM drop | Identical PID `21060` across all 3 jobs, `warm_hits: [0, 1, 2]`, `renders_completed: [1, 2, 3]`, `all_finite=True`, `/unload` reclaimed `7091 MiB` (`8997 -> 1906 MiB`) | **PASS** |
| **P2-07 & Windows CJK/Space Path + Lock-Free Cleanup** | Isolated temp workspace subdir containing CJK + spaces: run DiffSinger CUDA + SoulX BF16 + ACE-Step `none` + export Stems ZIP with unmuted Chord Track + `unload()` + `shutil.rmtree()` | All 3 engines succeeded (`finite=True`); ZIP contains audible `00_Chord_Track.wav` (`peak=0.656`, `rms=-17.53 dBFS`); `shutil.rmtree()` succeeded with **0 `WinError 32`** handles | **PASS** |

### 4.3 Windows Non-ASCII Runtime Finding (`acemusic` / `vllm` / `tvm-ffi`)
During real `acemusic 0.2.2` testing on a Windows account with non-ASCII profile characters, `vllm`'s `xgrammar` / `tvm-ffi` loader (`DSOLibrary::Load`) failed to load `xgrammar_bindings.dll` when `ACEMUSIC_RUNTIME_DIR` resided under a non-ASCII user directory (UTF-8 path passed to ANSI `LoadLibraryA`). Placing `ACEMUSIC_RUNTIME_DIR` in a short ASCII path resolved the issue immediately. `windows_flash_start_hint()` in `bdf_studio/engines/acemusic_flash.py` has been updated to include `$env:ACEMUSIC_RUNTIME_DIR="C:\acemusic_cache\runtime"`, and `configure_torch_compile_cache()` in `bdf_studio/core/platform_utils.py` automatically falls back to an ASCII-safe persistent cache directory on Windows when `LOCALAPPDATA` contains non-ASCII characters.

---

## 5. Final `SM >= 8.0` Default Policy vs Opt-In Switches

| Control / Feature | Default (`SM >= 8.0` CUDA) | Default (`SM < 8.0` / CPU) | Rationale |
|---|---|---|---|
| `BDF_STUDIO_DIFFSINGER_IO_BINDING` | `auto` (C++ `session.run` + CUDA zero-copy GPU chaining) | `auto` (`session.run`) | -22.9% to -29.6% hot latency across all phrase lengths; zero short-phrase penalty |
| `BDF_STUDIO_DIFFSINGER_PRECISION` | `auto` (`fp32`) | `auto` (`fp32`) | CHiAKi FP16 conversion hits `Cast` type mismatch; fixed opt-in `fp16` fallback now stays on CUDA FP32 |
| `BDF_STUDIO_DIFFSINGER_TRT` | `0` (opt-in) | `0` | Requires standalone TensorRT DLLs; falls back cleanly to CUDA if absent |
| `BDF_STUDIO_SOULX_PRECISION` | **`auto -> bf16`** (native BF16 + FP32 `mel`/`vocoder`/`whisper_encoder`) | **`auto -> fp32`** | -31.7% SVS / -33.6% SVC infer, lower VRAM than FP32, blind-listening lossless |
| `BDF_STUDIO_SOULX_COMPILE` | `0` (opt-in; persistent disk cache when enabled) | `0` | Cuts steady SVS infer to `875.6 ms` (`RTF 0.130`), but `32.3 s` cold (`8.1 s` cached restart) hurts first-song wait |
| `BDF_STUDIO_ACESTEP_OFFLOAD` | **`auto`** (`>= 8.8 GB` free -> `none`; `>= 7.2 GB` -> `hybrid`; else `full`) | **`full`** (`10.5 GB` gate) | Unblocks 12 GB Windows desktops, delivers 3.6x–5.9x warm speedup, auto-releases Flash via `preferred_gb=8.8`, preserves T4/FP32 safety |
| `BDF_STUDIO_ACESTEP_COMPILE` | `0` (opt-in; persistent disk cache when enabled) | `0` | Measured +9.8% to +10.3% slower than eager SDPA/cuDNN BF16 on 4070 Super |
