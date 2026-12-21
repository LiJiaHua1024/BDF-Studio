# Bundled studio dry vocal references

`studio_vocal_female_en.wav` and `studio_vocal_male_en.wav` are lossless 44.1 kHz, 16-bit mono PCM studio dry vocal references derived from **VocalSet: A Singing Voice Dataset**.

## Attribution

- **Dataset**: *VocalSet: A Singing Voice Dataset* — Julia Wilkins, Prem Seetharaman, Alison Wahl, and Bryan Pardo (ISMIR 2018)
- **Repository / DOI**: Zenodo record `1442513` (`https://doi.org/10.5281/zenodo.1442513`)
- **License**: **Creative Commons Attribution 4.0 International (`CC BY 4.0`)** (`https://creativecommons.org/licenses/by/4.0/`). The full verbatim legal code is preserved in `LICENSE-CC-BY-4.0.txt`.
- **Musical Composition**: *"Row, Row, Row Your Boat"* (19th-century traditional English song in the public domain).

## File Provenance

| Bundled file | Source path inside VocalSet | Voice profile |
| --- | --- | --- |
| `studio_vocal_female_en.wav` | `FULL/female2/excerpts/straight/f2_row_straight.wav` | Clear, warm female dry vocal |
| `studio_vocal_male_en.wav` | `FULL/male5/excerpts/straight/m5_row_straight.wav` | Clean, natural male dry vocal |

## Modifications (CC BY 4.0 §3(a)(1)(B))

Each excerpt was transparently conditioned from the original 44.1 kHz mono WAV recording for reliable zero-shot vocal reference matching:

1. DC offset removal.
2. Gentle 65 Hz 2nd-order zero-phase Butterworth high-pass filter (sub-bass rumble cleanup).
3. Leading/trailing silence trimming (`< -45 dBFS` 20 ms frame threshold, retaining 150 ms margins) with 15 ms half-cosine fade-in/fade-out.
4. Active-voiced RMS normalization targeting `-18.0 dBFS` with a `-1.0 dBFS` (`0.89`) peak ceiling, saved as lossless 44.1 kHz 16-bit mono PCM WAV.

## Cross-Lingual Engine Note

Because both excerpts contain English lyrics, their bundled identifiers include `_en` / `en` so SoulX-Singer aligns the reference prompt with English ASR while synthesizing Mandarin, English, and Cantonese targets cross-lingually in zero-shot mode.
