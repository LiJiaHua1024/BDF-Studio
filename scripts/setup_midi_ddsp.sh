#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$ROOT/engines/midi-ddsp-venv"
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if command -v python3.10 >/dev/null 2>&1; then
    PYTHON_BIN=python3.10
  else
    PYTHON_BIN=python3
  fi
fi
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "MIDI-DDSP requires Python 3.10 (TensorFlow 2.12); set PYTHON_BIN to a Python 3.10 executable." >&2
  exit 1
fi
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info[:2] != (3, 10):
    raise SystemExit("MIDI-DDSP requires Python 3.10 (TensorFlow 2.12)")
PY
"$PYTHON_BIN" -m venv "$VENV"
"$VENV/bin/pip" install --upgrade pip setuptools wheel
# MIDI-DDSP/DDSP 3.2.0 is a legacy TensorFlow research stack. The stock pip resolver
# cannot reconcile its Python-3.10-incompatible numba<0.50 metadata, so install the
# validated Python-3.10 runtime matrix explicitly, then install the three research
# packages without re-resolving metadata. DDSP does not use the old numba-only path
# for MIDI-DDSP inference; the real synthesis probe in tests/verification must pass
# before this backend is considered available.
"$VENV/bin/pip" install \
  'tensorflow==2.12.0' \
  'tensorflow-probability==0.20.1' \
  'tensorflow-addons==0.20.0' \
  'numpy<1.24' \
  'numba==0.56.4' \
  'protobuf==3.20.3' \
  'gin-config' \
  'librosa' \
  'note-seq==0.0.3' \
  'pretty_midi' \
  'music21' \
  'pandas' \
  'mir-eval' \
  'pydub' \
  'cloudml-hypertune' \
  'google-cloud-storage==2.7.0' \
  'google-api-core==2.11.1' \
  'google-auth==2.16.2' \
  'proto-plus==1.22.3' \
  'packaging==20.9' \
  'tensorflow-hub==0.12.0' \
  'scipy' \
  'tqdm' \
  'tensorflow-datasets==4.8.3' \
  'tensorflow-metadata==1.12.0' \
  'future'
# crepe's legacy sdist requires setuptools inside the non-isolated build environment.
"$VENV/bin/pip" install --no-build-isolation 'crepe<0.0.13'
"$VENV/bin/pip" install --no-deps midi-ddsp 'ddsp==3.2.0' 'tensorflowjs==3.18.0'
"$VENV/bin/midi_ddsp_download_model_weights"
echo "MIDI-DDSP installed at $VENV"
echo "BDF Studio vibrato expression rendering uses bdf_studio/engines/midi_ddsp_render.py through this environment's sibling python; the upstream stock CLI alone cannot consume expression controls."
