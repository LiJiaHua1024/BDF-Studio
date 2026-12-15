# Contributing to BDF Studio

Thank you for contributing to **BDF Studio**! Before making changes, please read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [KNOWN_ISSUES.md](KNOWN_ISSUES.md) to understand the system design, acoustic invariants, and runtime boundaries.

## Engineering & Truth Rules

1. **No Fake Production Audio**: Production render paths must never substitute sine waves, noise generators, or placeholder audio when an engine or GPU is unavailable. Deterministic test fixtures belong strictly behind explicit `BDF_STUDIO_CI_SYNTH_FIXTURE=1` for CI/UI orchestration.
2. **Clean-Room IP Discipline**: Never commit proprietary singer voicebanks, copyrighted artwork, or large third-party model weights into the repository. Keep upstream code and downloaded weights separated in gitignored `external/`, `models/`, or runtime `BDF_STUDIO_DATA_DIR`.
3. **Fail Loudly on Unsupported Input**: Unsupported scripts/languages, invalid phoneme timing, unrepresentable conversions, or missing external binaries (`ffmpeg`, GPU adapters) must raise explicit actionable errors rather than silently substituting placeholders.
4. **Acoustic & Musical Invariants**: Preserve beat-anchored vowel timing, adjacent semitone intervals, monophonic vocal integrity, and `<= -1.0 dBTP` mastering true-peak limits; never silently fold octaves, mutate pitches, or drift phoneme onsets.
5. **VRAM Budget Awareness**: Never hold multiple heavyweight neural models resident simultaneously within target workstation VRAM budgets; serialize engine transitions through `VRAMManager`.
6. **Cross-Platform Portability (Linux, macOS, Windows 10/11)**:
   - Never import POSIX-only modules (`fcntl`, `termios`, `pwd`, etc.) or Windows-only modules (`msvcrt`, `winreg`) at module top level; use [bdf_studio/core/platform_utils.py](bdf_studio/core/platform_utils.py).
   - Always pass explicit `encoding="utf-8"` to `Path.read_text` / `Path.write_text` and subprocess text calls.
   - Use `atomic_replace`, `atomic_write_text`, `read_text_shared`, and `exclusive_file_lock` for persistent state files so concurrent Windows readers never block writes.
   - Ensure changes pass the AST and portability guardrails in [tests/test_windows_portability.py](tests/test_windows_portability.py).

## Local Development & Verification

```bash
# Python setup
python -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Lint & compile checks
.venv/bin/ruff check bdf_studio scripts tests
.venv/bin/python -m compileall -q bdf_studio scripts

# Non-E2E core checks
BDF_STUDIO_CI_SYNTH_FIXTURE=1 .venv/bin/pytest tests/test_windows_portability.py tests/test_acoustic_invariants.py -q

# Frontend type-check, unit tests & production build
cd frontend && npm install && npx tsc --noEmit && npm test && npm run build
```

All pull requests and pushes to `main` are automatically verified across `ubuntu-latest` and `windows-latest` via [.github/workflows/ci.yml](.github/workflows/ci.yml).
