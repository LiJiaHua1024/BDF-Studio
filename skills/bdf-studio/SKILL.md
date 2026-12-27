---
name: bdf-studio
description: Compose, tune, render, revise, and export local-first virtual singer songs through BDF Studio's atomic CLI or MCP tools without API keys.
---

# BDF Studio Agent Skill

Use BDF Studio when the user asks to write, tune, synthesize, convert, repaint, or export a vocal song locally. BDF Studio is agent-native: prefer the MCP tools when available, otherwise use the atomic `bdf-tool` CLI. It has no hosted-vendor API key dependency.

## Operating rules

1. Never fabricate vocals or claim audio is real model output when it came from the CI fixture. Fixture output exists only when `BDF_STUDIO_CI_SYNTH_FIXTURE=1` is explicitly set.
2. Never silently replace unknown lyrics with `啦`/`la`. If validation returns a lyric/phoneme error, ask the user for corrected lyrics or choose supported replacement words explicitly.
3. Preserve melodic intervals exactly when transposing. Use BDF Studio's transpose tool rather than editing pitches one note at a time.
4. Treat vowel onset as the beat anchor. Do not manually stretch phoneme timings unless the BDF Studio API exposes a validated operation.
5. On 12GB GPUs, run one heavy engine stage at a time: finish vocal rendering before Vocal2BGM/repaint/SVC.
6. Inspect `diagnostic.png` after every render. Report pitch/beat issues plainly instead of claiming perfection.

## Standard creative workflow

1. Create or open a project.
2. Add a vocal track with the intended language (`zh`, `en`, `ja`, `yue`, `mixed`, or `mixed-yue`; unsupported languages must fail loudly).
3. Add notes with exact tick positions, duration, MIDI pitch, and lyrics.
4. Run project validation before rendering.
5. Render vocals. Check `diagnostic.png` for target-vs-rendered pitch and beat offset.
6. If the performance is wrong, revise notes/lyrics/pitch and render again; do not mask errors by editing audio externally.
7. Generate accompaniment with Vocal2BGM only after vocals are stable.
8. Use repaint for a bounded time interval when only a section needs regeneration.
9. Export project/audio formats requested by the user.
10. Return local paths/URLs and mention any validation limitation honestly.

## CLI reference

```bash
bdf-tool create-project --title "Song Title"
bdf-tool add-track <project-id> --name "Lead" --language zh
bdf-tool add-note <project-id> <track-id> --start 0 --duration 480 --pitch 60 --lyric 你
bdf-tool batch-add-notes <project-id> <track-id> '[{"start_ticks":0,"duration_ticks":480,"pitch":60,"lyric":"你"}]'
bdf-tool update-note <project-id> <track-id> <note-id> '{"pitch":64}'
bdf-tool delete-note <project-id> <track-id> <note-id>
bdf-tool insert-melisma <project-id> <track-id> <note-id> <start-ticks> <duration-ticks> <pitch>   # strict interior pitched `-` continuation
bdf-tool ripple-delete-range <project-id> <start-ticks> <end-ticks>
bdf-tool validate <project-id>
bdf-tool transpose <project-id> <track-id> 2
bdf-tool set-expression <project-id> <track-id> dynamic '[{"ticks":0,"value":0.5},{"ticks":960,"value":1.0}]'
bdf-tool upsert-breath <project-id> <track-id> '{"start_ticks":960,"duration_ticks":120,"intensity":1.2,"timbre":"natural"}'
bdf-tool upsert-clip <project-id> <track-id> '{"path":"/path/audio.wav","start_ticks":0,"duration_ticks":960}'
# exact visible-segment audio editor operations; pitch_shift uses --pitch-semitones, time_stretch uses --tempo-factor
bdf-tool process-clip <project-id> <track-id> <clip-id> analyze_tempo|normalize|reverse|pitch_shift|formant_shift|time_stretch|align_tempo [--pitch-semitones 2] [--formant-semitones 3] [--tempo-factor 1.25]
bdf-tool clip-vocal-to-midi <project-id> <track-id> <clip-id>   # corrected clip lyric rows are preferred over a second ASR guess
bdf-tool set-clip-bpm <project-id> <track-id> <clip-id> --bpm 123.456   # or --clear
bdf-tool warp-clip <project-id> <track-id> <clip-id> --mode smooth   # crisp/mixed/smooth Rubber Band transient handling
bdf-tool warp-clip <project-id> <track-id> <clip-id> --sync-project   # align analyzed downbeats to project bars
bdf-tool warp-clip <project-id> <track-id> <clip-id> --set-clip-start 1.25   # crop/rebase unwarped warp start, preserving out-of-range markers
bdf-tool warp-clip <project-id> <track-id> <clip-id> --slide 0.35   # single-marker whole-audio slide, fixed bounds/no stretching
bdf-tool warp-clip <project-id> <track-id> <clip-id> --markers-json '[{"source_seconds":0,"target_seconds":0},{"source_seconds":1,"target_seconds":1.5},{"source_seconds":2,"target_seconds":2}]'   # or --enabled/--disabled/--reset
bdf-tool set-tempo <project-id> --bpm 120 --points-json '[{"ticks":960,"bpm":60}]'
bdf-tool import-voice /path/reference.wav --name "Lead reference"
bdf-tool list-voices
bdf-tool trim-voice <voice-id> <start-seconds> <end-seconds>
bdf-tool rename-voice <voice-id> "New display name"
bdf-tool delete-voice <voice-id> --unassign   # only when intentionally clearing project assignments
bdf-tool assign-voice <project-id> <track-id> <voice-id> --reference-voice /path/reference.wav
bdf-tool unison-preset save --project <project-id> --track <track-id> --name "Wide stack" --tags "wide, choir" --language mixed
bdf-tool unison-preset list
bdf-tool unison-preset apply --project <project-id> --track <track-id> --preset-id <preset-id>
bdf-tool unison-preset update --preset-id <preset-id> --name "Renamed stack"
bdf-tool unison-preset delete --preset-id <preset-id>
bdf-tool duplicate-project <project-id> --title "Copy"
bdf-tool organize-project <project-id> --pinned true --tags "lead,draft"
bdf-tool delete-project <project-id>
bdf-tool import-audio vocal.wav --title "Imported Vocal"
bdf-tool import-midi input.mid --title "Imported Song"
bdf-tool render-vocal <project-id> <track-id>
# If a queued server-side render was a mistake:
bdf-tool cancel-render-job <job-id>
bdf-tool vocal2bgm <project-id> --track <vocal-track-id> --caption "professional instrumental accompaniment"
bdf-tool vocal2bgm <project-id> <source.wav> [--clip-id <clip-id>] --caption "professional instrumental accompaniment"
bdf-tool text2music <project-id> --caption "sparse cinematic instrumental" --duration 12 --start-ticks 960
bdf-tool video-compose <project-id> --prompt "brooding piano pulse" [--use-loop] [--session-id <id>]   # real ACE-Step music cue; no fake sound-effect generation
# with --clip-id, the exact visible/trimmed clip segment is the input and output aligns to that clip
bdf-tool repaint <project-id> <source.wav> --start 1.0 --end 5.0 [--clip-id <clip-id>] --caption "warmer rock backing"
# start/end are arrangement seconds; the source must exist as an intersecting arrangement clip
bdf-tool separate <project-id> [source.wav] [--clip-id <clip-id>]
bdf-tool svc <project-id> <source.wav> <reference.wav> [--clip-id <clip-id>] [--pitch-shift -2 | --auto-shift]
bdf-tool video-track <project-id> import --path /path/scoring-video.mp4 --start-ticks 0
bdf-tool video-track <project-id> configure --visible true --volume 0.8
bdf-tool video-track <project-id> update --patch-json '{"fade_in_ticks":120,"fade_out_ticks":240,"gain_db":-3}'
bdf-tool video-track <project-id> replace --path /path/replacement.mp4
bdf-tool video-track <project-id> detach-audio
bdf-tool video-track <project-id> reattach-audio   # only while generated detached audio is unmodified
bdf-tool update-track <project-id> <track-id> '{"name":"Lead","volume":0.8,"pan":0}'
bdf-tool duplicate-track <project-id> <track-id> --name "Harmony"
bdf-tool reorder-track <project-id> <track-id> 0
bdf-tool delete-track <project-id> <track-id>
bdf-tool export <project-id> svp output.svp
bdf-tool export <project-id> ustx output.ustx
bdf-tool export <project-id> vpr output.vpr
bdf-tool export <project-id> mid output.mid
bdf-tool export <project-id> wav output.wav
bdf-tool export <project-id> mp3 output.mp3
bdf-tool export <project-id> flac output.flac
bdf-tool export <project-id> ogg output.ogg
bdf-tool export <project-id> stems output_stems.zip
bdf-tool set-mv-style <project-id> --style-json '{"archetype":"cover_lyrics","aspect":"16:9"}'
bdf-tool mv-still <project-id> --at 5.0 --output-dir ./stills
bdf-tool export <project-id> mp4 output.mp4   # lyric video (MV)
bdf-tool export <project-id> video output.mp4 --video-range-mode video --video-file-type mp4 --video-codec h264 --video-audio-codec aac
```

JSON arguments may be inline JSON or paths to JSON files. Use exact musical ticks. `ripple-delete-range` destructively cuts that musical interval across all tracks, truthfully splitting boundary vocal notes/audio clips and shifting downstream material; confirm the user wants destructive ripple editing before using it. Expression values are normalized 0–1 except `pitch_cents` (±600 cents). Breath intensity is 0–2 and timbre is `soft`, `natural`, or `strong`.

## MCP reference

Start locally:

```bash
bdf-mcp --transport stdio
# or
bdf-mcp --transport streamable-http --host 127.0.0.1 --port 8788
```

Use tools with the same semantics as the CLI. Prefer many small atomic calls over ad-hoc JSON mutation so validation and SSE synchronization remain intact. Available editing tools include `batch_add_notes`, `update_note`, `delete_note`, `insert_melisma`, `ripple_delete_range`, `set_expression_lane`, `upsert_breath`, `delete_breath`, `upsert_audio_clip`, `process_clip`, `clip_vocal_to_midi`, `set_clip_bpm`, `delete_audio_clip`, `set_tempo_map`, `organize_project`, voice-library atoms (`list_voices`, `import_voice`, `trim_voice`, `rename_voice`, `delete_voice`) and local Unison-preset atoms (`list_unison_presets`, `save_unison_preset`, `apply_unison_preset_to_track`, `update_unison_preset`, `delete_unison_preset`), `assign_voice`, `set_mv_style`, `render_mv_still`, `edit_video_track`, `export_video`, `video_compose_music`, and `import_midi_project`, in addition to project/track/note creation, transposition, rendering, text2music instrumental generation, queued/running render cancellation (`cancel_render_job`), separation, conversion (including `pitch_shift`/`auto_shift` key modes), repaint, and export.
Media-library atoms: `bdf-tool list-media`, `bdf-tool place-media-clip <project> <media_name> --start-ticks <ticks> [--track-id <id>]`, and `bdf-tool delete-media <media_name>`. Deletion is safe and fails while arrangement clips reference the media.
