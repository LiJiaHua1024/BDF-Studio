#!/usr/bin/env python3
"""Verify a local MIDI-DDSP installation with real weights and nonzero synthesis."""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = Path(os.environ.get("BDF_STUDIO_MIDI_DDSP_VENV", os.environ.get("OPENACE_MIDI_DDSP_VENV", ROOT / "engines/midi-ddsp-venv")))
PYTHON = (
    VENV / "Scripts/python.exe"
    if os.name == "nt" and (VENV / "Scripts/python.exe").exists()
    else VENV / "bin/python"
)
SYNTHESIZE = (
    VENV / "Scripts/midi_ddsp_synthesize.exe"
    if os.name == "nt" and (VENV / "Scripts/midi_ddsp_synthesize.exe").exists()
    else VENV / "bin/midi_ddsp_synthesize"
)

if not PYTHON.exists() or not SYNTHESIZE.exists():
    raise SystemExit(f"MIDI-DDSP venv not found at {VENV}; run scripts/setup_midi_ddsp.sh or set OPENACE_MIDI_DDSP_VENV")

probe = r'''
import sys
from pathlib import Path
import numpy as np
import pretty_midi
import soundfile as sf
work = Path(sys.argv[1])
pm = pretty_midi.PrettyMIDI(initial_tempo=120)
inst = pretty_midi.Instrument(program=40)
for index, pitch in enumerate([69, 72, 76]):
    inst.notes.append(pretty_midi.Note(velocity=90, pitch=pitch, start=index * 0.5, end=(index + 1) * 0.5))
pm.instruments.append(inst)
midi = work / "probe.mid"
pm.write(str(midi))
print(midi)
'''

with tempfile.TemporaryDirectory(prefix="openace-midi-ddsp-verify-") as temporary:
    work = Path(temporary)
    midi = subprocess.check_output([str(PYTHON), "-c", probe, str(work)], text=True, encoding="utf-8", errors="replace").strip().splitlines()[-1]
    output = work / "out"
    completed = subprocess.run([str(SYNTHESIZE), "--midi_path", midi, "--output_dir", str(output)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "")[-1600:]
        raise SystemExit(f"MIDI-DDSP synthesis failed ({completed.returncode}): {details}")
    measure = r'''
import sys
import numpy as np
import soundfile as sf
path = sys.argv[1]
audio, sr = sf.read(path)
print(sr, len(audio), float(np.max(np.abs(audio))), float(np.sqrt(np.mean(audio * audio))))
'''
    result = subprocess.check_output([str(PYTHON), "-c", measure, str(output / "probe" / "mix.wav")], text=True, encoding="utf-8", errors="replace").strip().split()
    sr, frames, peak, rms = int(result[0]), int(result[1]), float(result[2]), float(result[3])
    if sr != 16000 or frames < 16000 or peak < 0.005 or rms < 0.001:
        raise SystemExit(f"MIDI-DDSP verification produced invalid audio: sr={sr} frames={frames} peak={peak} rms={rms}")
    print({"status": "ok", "sample_rate": sr, "frames": frames, "peak": round(peak, 6), "rms": round(rms, 6), "backend": str(SYNTHESIZE)})
