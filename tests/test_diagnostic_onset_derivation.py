import numpy as np

from bdf_studio.core import diagnostics
from bdf_studio.core.models import Note, Project


def test_diagnostic_derives_onsets_when_rendered_f0_is_available(tmp_path):
    project = Project(title="diag", bpm=120.0)
    note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la")
    times = np.linspace(0.0, 1.0, 100)
    f0 = np.full_like(times, 261.63)
    rows = [{"note_id": note.id, "measured_s": 0.02}]

    with (
        __import__("unittest.mock").mock.patch.object(diagnostics, "measure_note_onsets_from_f0", return_value=rows) as measure,
        __import__("unittest.mock").mock.patch.object(diagnostics, "beat_offsets_ms", wraps=diagnostics.beat_offsets_ms) as offsets,
    ):
        output = diagnostics.write_diagnostic(
            tmp_path / "diag.png",
            project,
            [note],
            rendered_audio=np.zeros(4800, dtype=np.float32),
            sample_rate=48000,
            actual_f0_hz=(times, f0),
        )

    assert output.exists()
    measure.assert_called_once()
    assert np.isfinite(offsets.call_args.args[2][0])
