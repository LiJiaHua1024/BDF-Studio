from bdf_studio.core.models import Note, Project, Track
from bdf_studio.core.render_fingerprint import canonical_json, fnv1a64, vocal_render_input_hash


def test_render_fingerprint_stable_for_ids_and_sensitive_to_musical_input():
    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    note = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    first = vocal_render_input_hash(project, track)
    note.id = "note_completely_different"
    assert vocal_render_input_hash(project, track) == first
    note.pitch = 61
    assert vocal_render_input_hash(project, track) != first


def test_render_fingerprint_sensitive_to_tempo_automation_breath_and_voice():
    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60))
    base = vocal_render_input_hash(project, track)
    project.bpm = 121
    assert vocal_render_input_hash(project, track) != base
    project.bpm = 120
    track.automation.dynamic = []
    assert vocal_render_input_hash(project, track) == base
    track.reference_voice_path = "/tmp/reference.wav"
    assert vocal_render_input_hash(project, track) != base


def test_canonical_fingerprint_vector_is_stable():
    assert canonical_json({"b": 1.0, "a": ["x", 0.5, None]}) == '{"a":["x",0.5,null],"b":1}'
    assert fnv1a64('{"a":1}') == "9c3e82dd6fcae8b1"


def test_mix_automation_does_not_invalidate_vocal_render(tmp_path):
    from bdf_studio.core.models import EnvelopePoint, Project, Track

    project = Project(title="Fingerprint", bpm=120)
    track = project.add_track(Track(name="Lead"))
    before = vocal_render_input_hash(project, track)
    track.automation.volume.append(EnvelopePoint(ticks=0, value=0.2))
    track.automation.pan.append(EnvelopePoint(ticks=480, value=1.0))
    assert vocal_render_input_hash(project, track) == before


def test_voiceless_pitch_metadata_changes_hash_but_null_matches_legacy():
    from bdf_studio.core.models import EnvelopePoint, Note, Project, Track

    project = Project(bpm=120)
    legacy = Track(name="lead")
    legacy.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    legacy.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0)]
    project.tracks = [legacy]
    legacy_hash = vocal_render_input_hash(project, legacy)

    explicit_null = legacy.model_copy(deep=True)
    explicit_null.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0, voiced=None)]
    assert vocal_render_input_hash(project, explicit_null) == legacy_hash

    voiceless = legacy.model_copy(deep=True)
    voiceless.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0, voiced=False)]
    assert vocal_render_input_hash(project, voiceless) != legacy_hash


def test_canonical_number_ties_match_javascript_to_fixed():
    assert canonical_json({"positive": 117.7001953125, "negative": -117.7001953125}) == '{"negative":-117.700195313,"positive":117.700195313}'


def test_vocal_control_mode_auto_preserves_legacy_hash_and_explicit_modes_invalidate():
    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    base_hash = vocal_render_input_hash(project, track)

    explicit_auto = track.model_copy(deep=True)
    explicit_auto.vocal_control_mode = "auto"
    assert vocal_render_input_hash(project, explicit_auto) == base_hash

    forced_score = track.model_copy(deep=True)
    forced_score.vocal_control_mode = "score"
    score_hash = vocal_render_input_hash(project, forced_score)
    assert score_hash != base_hash

    forced_melody = track.model_copy(deep=True)
    forced_melody.vocal_control_mode = "melody"
    melody_hash = vocal_render_input_hash(project, forced_melody)
    assert melody_hash != base_hash
    assert melody_hash != score_hash
