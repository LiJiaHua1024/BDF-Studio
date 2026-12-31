# BDF Studio 真实 GPU 长篇歌曲验收报告

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

- GPU：`Tesla T4`，总显存 `15360 MiB`，驱动 `580.196.07`
- 工程时长/主混音时长：`64.302` s
- 结论：`PASS`
- 本验收全程未设置 `BDF_STUDIO_CI_SYNTH_FIXTURE`；所有神经渲染均通过真实 HTTP Server + 队列 Worker 执行。

## 核心客观门禁

| 项目 | 实测 | 门禁 | 结果 |
|---|---:|---:|---|
| Integrated loudness | -13.98 LUFS | -14.0 ± 0.3 | PASS |
| True peak | -1.10 dBTP | < -1.0 | PASS |
| DC offset | 0.002017 | <= 0.05 | PASS |
| DC energy ratio | 0.000119 | <= 0.05 | PASS |
| Sub-20Hz energy | 0.001008 | <= 0.15 | PASS |
| AC RMS | 0.158431 | >= 0.01 | PASS |
| F0 median error | 4.9 cents | <= 45 | PASS |
| ASR intelligibility | 0.84 | >= 0.50 | PASS |
| Vocal/MIDI/repaint seam clicks | 0.068317 | < 0.22 | PASS |
| MP4 duration delta | 0.0 s | <= 0.08 | PASS |

## 混响/空间尾音

```json
{
  "ok": true,
  "duration_after_dry_end_s": 2.423,
  "half_second_rms": [
    0.00622,
    0.000561,
    9.1e-05,
    7e-06
  ],
  "final_80ms_rms": 1e-06,
  "failures": []
}
```

## 显存泄漏审计（3 轮 SVS + ACE-Step + Demucs）

| 轮次 | 开始前 nvidia-smi MiB | 峰值 MiB | 清理后 MiB | torch allocated peak bytes |
|---:|---:|---:|---:|---:|
| skipped | n/a | n/a | n/a | n/a |

本轮按要求使用 `--skip-memory-audit` 重渲染长歌音频/视频产物，未重新执行显存泄漏审计。

## 证据文件索引

- `report.json`：机器可读完整指标、job id、显存采样和失败项。
- `master_longform_192k.mp3`：最终长歌主混音（192 kbps）。
- `vocal2bgm_192k.mp3`：ACE-Step vocal2bgm 关键伴奏试听（192 kbps）。
- `demucs_vocal_192k.mp3`：Demucs 分离人声试听（192 kbps）。
- `master_spectrogram.png`：主混音频谱。
- `longform_vocal_xray.png`：长人声 X-ray/F0 对齐诊断。
- `karaoke_keyframe_*.png`：1080p 中文硬字幕卡拉 OK MP4 关键帧截图。

## 剩余边界

- 本次硬性门禁未发现未通过项；MP4 原始大文件和 WAV 中间文件按要求未提交，仅保留 ffprobe 元数据、关键帧与小体积 MP3。
