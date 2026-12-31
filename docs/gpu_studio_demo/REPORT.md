# BDF Studio Studio Demo 真实 GPU 自然演唱验收报告

> [!NOTE]
> **Archived Historical Validation Report（历史阶段验证归档）**: Preserved verbatim for engineering traceability from an earlier milestone commit. Current architecture, runtime boundaries, and release-level verification status are maintained in [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) and [docs/ARCHITECTURE.md](../ARCHITECTURE.md).

- GPU：`Tesla T4`，总显存 `15360 MiB`，驱动 `580.196.07`
- 工程时长/主混音时长：`78.098` s
- 结论：`PASS`
- 本演示全程未设置 `BDF_STUDIO_CI_SYNTH_FIXTURE`；F 大调流行抒情编曲走默认 `--control score` 自然人声路线（关闭 Unison 与房间双混响），搭配 EQ/De-Esser/压缩/Hall 轻混响、24k→48k 多相抗混叠重采样及 clip-local 首字 pre-roll 保护。
- ACE-Step 伴奏 prompt 显式要求柔和圆润刷鼓攻击，并避免在四小节段落边界产生硬重拍军鼓/镲片瞬态，防止把自然伴奏边界误判为 clip 接缝爆音。

## 核心客观门禁

| 项目 | 实测 | 门禁 | 结果 |
|---|---:|---:|---|
| Integrated loudness | -14.05 LUFS | -14.0 ± 0.3 | PASS |
| True peak | -1.10 dBTP | < -1.0 | PASS |
| F0 median error | 20.0 cents | <= 45 | PASS |
| ASR intelligibility | 0.973 | >= 0.50 | PASS |
| Clip boundary seams | 0.071925 | < 0.22 | PASS |
| MP4 duration delta | 0.002 s | <= 0.08 | PASS |
| SVS cache reuses | 0 | 0 | PASS |
| BGM vocal-pocket mix | volume 0.56, 2400Hz -2.0dB | 0.56 / -2.0dB | PASS |
| Master lyric ASR clarity | 69/74 vs previous 46/74 | improved | PASS |
| Karaoke melisma hyphens | 0 | 0 | PASS |

## 音质专项诊断（Score Control + Pre-roll + 抗混叠高频能量）

```json
{
  "soulx_control_modes": {
    "Verse 1A": "score",
    "Verse 1B": "score",
    "Pre-Chorus": "score",
    "Chorus 1": "score",
    "Chorus 2": "score",
    "Outro": "score"
  },
  "clip_preroll_seconds": {
    "Verse 1A": 0.1,
    "Verse 1B": 0.1,
    "Pre-Chorus": 0.1,
    "Chorus 1": 0.1,
    "Chorus 2": 0.1,
    "Outro": 0.1
  },
  "clip_onset_rms_db": {
    "Verse 1A": -29.3,
    "Verse 1B": -25.08,
    "Pre-Chorus": -27.47,
    "Chorus 1": -26.44,
    "Chorus 2": -21.2,
    "Outro": -25.4
  },
  "vocal_12_20khz_ratio": {
    "vocal_upsampled_48k": {
      "sample_rate": 48000.0,
      "ratio_6_12khz": 0.005301,
      "ratio_12_20khz": 5e-06
    },
    "master_48k": {
      "sample_rate": 48000.0,
      "ratio_6_12khz": 0.00047,
      "ratio_12_20khz": 5e-06
    }
  }
}
```

## 证据文件索引

- `report.json`：完整机器可读指标与 job 信息。
- `studio_demo_master_192k.mp3`：纯净独唱版完整主混音（192 kbps）。
- `studio_demo_vocal_dry_192k.mp3`：SoulX 原始人声干声轨直接导出试听（未经伴奏混合与 Demucs 分离）。
- `studio_demo_bgm_192k.mp3`：ACE-Step `vocal2bgm` 纯伴奏轨（192 kbps）。
- `studio_demo_spectrogram.png`：主混音频谱图（用于核查 `12–20 kHz` 镜像抑制）。
- `studio_demo_vocal_xray.png`：人声 F0 与音素对齐诊断。
- `studio_demo_karaoke_*.png`：1080p 卡拉 OK MP4 关键帧截图。
- `studio_demo_karaoke.ass`：实际烧录的卡拉 OK 字幕脚本（验证延音符折叠）。
