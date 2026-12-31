# BDF Studio NVIDIA T4 真实 GPU 验收包

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

本目录是人工验收用紧凑试听包。所有音频均来自真实本地模型推理；真实 GPU 验收未设置 `BDF_STUDIO_CI_SYNTH_FIXTURE`。

## 一次性试听顺序（约 38 秒）

| 文件 | 内容 | 客观结果 |
|---|---|---|
| `01_svs_zh.mp3` | SoulX 中文 SVS | 4.25s peak 0.24 / -26.0 LUFS / onset 40ms / pitch 0c / ASR 7/8 |
| `02_svs_en.mp3` | SoulX 英文 SVS | 4.25s peak 0.51 / -17.6 LUFS / onset 20ms / pitch 0c / ASR 5/8 |
| `03_svs_yue.mp3` | SoulX 粤语 SVS | 4.25s peak 0.21 / -25.2 LUFS / onset 40ms / pitch 0c |
| `04_svs_mixed.mp3` | 中英混合 SVS | 4.25s peak 0.57 / -17.4 LUFS |
| `05_svc_shift.mp3` | SVC +3 semitones | 4.25s peak 0.65 / -17.6 LUFS / measured shift 295.0c |
| `06_vocal2bgm_mix.mp3` | ACE vocal2bgm 混音 | 4.00s peak 0.89 / -11.7 LUFS / TP -1.0 dBTP |
| `07_repaint_compare.mp3` | repaint 前 4 秒 + 后 4 秒 | outside corr 1.0 / inside corr 0.0079 |
| `08_text2music_or_cover.mp3` | **修复后的** ACE text2music 歌词生成 | 8.04s MP3 peak 0.872 / -17.19 LUFS / TP -1.19 dBTP / DC 0.000826 / sub20Hz 0.000543 |

`spectrogram_text2music_fixed.png` 是修复后 `08` 的频谱图：可见明确节奏切片与谐波结构，不再是不跨零直流或宽带静电噪声。

## 2026-12-06 人工复核发现的门禁漏检与修复

人工听音发现旧 `08` 实际是直流偏置加底噪。旧门禁漏检的原因是 ACE-Step peak normalization 把带直流的峰值拉到 0.891，而 LUFS K-weighting 会滤掉直流。新增硬门禁为：`max_abs_dc_offset <= 0.05`、`dc_energy_ratio <= 0.05`、`sub20hz_energy_ratio <= 0.15`、`ac_rms >= 0.01`。

真实根因不是 turbo/base 选错：`text2music` 上游自动选择 `acestep-v15-turbo`，8 steps/shift=3 对 turbo 是合适默认值。根因是 BDF Studio 把 4s 这类低于 ACE-Step 官方 10–600s 范围的时长直接送入无源音频 `text2music`，过短 silence-conditioned 生成可塌缩成 DC-like 输出。修复是在引擎层以至少 10s 安全时长生成，再裁切/对齐到用户请求时长；因此 4s、8s 和 10–15s 请求都走同一真实用户 API。

另发现并修复：`complete`/`lego`/`extract` 是上游 base-only 任务，但 BDF Studio 实际沿用了 turbo 风格的 8 steps/shift=3 调度。base 任务现按上游文档使用 32 steps/shift=1；turbo 任务仍使用 8 steps/shift=3。`instrument_layer` 修复前后均无 DC 缺陷。

### ACE 修复前后客观对比

列顺序：`LUFS / peak / max_abs_dc_offset / dc_energy_ratio / sub20hz_energy_ratio`。修复前各项为 4s 输出；修复后 `text2music` 为 8s 试听证据，其余仍为 4s。

| ACE 任务 | 修复前 | 修复后 |
|---|---:|---:|
| `vocal2bgm` | -13.63 / 0.81808 / 0.001651 / 0.000099 / 0.000387 | -8.04 / 0.89127 / 0.001874 / 0.000014 / 0.000596 |
| `instrument_layer` | -21.68 / 0.89127 / 0.001295 / 0.000287 / 0.000727 | -19.77 / 0.83353 / 0.001340 / 0.000376 / 0.002947 |
| `extract_stem` | -12.12 / 0.89127 / 0.000350 / 0.000003 / 0.000071 | -19.66 / 0.89127 / 0.000507 / 0.000027 / 0.025749 |
| `cover` | -16.28 / 0.89127 / 0.000675 / 0.000033 / 0.000411 | -13.06 / 0.89127 / 0.000982 / 0.000049 / 0.000534 |
| `repaint` | -13.25 / 0.89127 / 0.000746 / 0.000018 / 0.000201 | -10.21 / 0.89127 / 0.001169 / 0.000015 / 0.000811 |
| `text2music` | -25.59 / 0.89127 / 0.647935 / 0.985370 / 0.997280 | -16.93 / 0.89127 / 0.000826 / 0.000029 / 0.000543 |

## X-ray 自检图

- `xray_svs_zh.png` / `xray_svs_en.png` / `xray_svs_yue.png`：频谱连续、目标/实测 F0 贴合、onset 在门禁内。
- `xray_svs_pitch_envelope.png`：音高包络/颤音自动化在实测 F0 中可见并跟随目标。
- `spectrogram_text2music_fixed.png`：修复后 text2music 有清晰谐波/节奏结构。

## 机器耳朵摘要

- SVS 9/9 场景通过：zh/en/yue coverage 100%，onset 20–40ms，zh/en pitch median error 0c；clip-local gap 输出 7.25s 且主动发声区内最长死寂 0.05s。
- SVC preserve/auto/+3 通过：输入/preserve 相关 -0.0225，+3 实测 295.0c。
- ACE 6/6 任务通过含 DC/sub20Hz 新门禁；repaint outside corr 1.0 / inside corr 0.0079。
- Demucs 真实分离通过：vocal peak 0.234/-23.5 LUFS；accompaniment peak 0.235/-21.6 LUFS。
- Piper 真实 TTS 通过：1.96s、peak 0.891、true peak -1.0 dBTP。
- HTTP 全链通过：clip-local SVS、vocal2bgm、并行 text2music、time-selected layer/enhancer、WAV/MP4、diagnostics、clean shutdown；HTTP text2music DC 0.000552 / sub20Hz 0.000278；导出 -14.11 LUFS / -1.3 dBTP。

完整结构化指标见 `report.json`；仓库级汇总见 `VERIFICATION_REPORT.md`。
