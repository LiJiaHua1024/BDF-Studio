---
name: bdf-studio
description: Compose, tune, synthesize, mix, and export local-first virtual singer songs with BDF Studio via progressive-disclosure CLI (bdf-tool) or 3-tool MCP gateway (bdf-mcp).
---

# BDF Studio Agent Skill

Use BDF Studio when the user asks to create, edit, tune, synthesize, separate, repaint, mix, or export vocal/multi-track songs locally.

## Choosing the Entrypoint

- **With shell access (preferred for coding agents)**: use the hierarchical `bdf-tool` CLI. It adds zero permanent MCP context and supports pipes, scripts, and JSON files (`--flag @melody.json`).
  - `bdf-tool --help` lists all 12 domains.
  - `bdf-tool <domain> --help` lists actions in one domain.
  - `bdf-tool <domain> <action> --help` prints exact parameters, enums, units, and one minimal example.
  - `bdf-tool help --query <keyword>` searches all registered operations in English or Chinese.
- **In MCP-only clients**: connect `bdf-mcp` (exposes 3 fixed tools: `bdf_help`, `bdf_call`, `musical_convert`).
  - Call `bdf_help()` to view the 12 domains, `bdf_help(topic="<domain>")` for domain actions, or `bdf_help(topic="<tool>")` for full schema before calling unfamiliar tools.
  - Use `bdf_call(steps=[...])` to batch setup and composition into one round trip (`$0.id`, `$prev.tracks[0].id`, `${alias.field}`; escape literal `$` as `$$`).
  - Pass `select=["id", "bpm", "tracks[].id"]` or call `get_project_summary` instead of pulling full raw `get_project` JSON dumps.

## Canonical Musical Unit Convention

Use this single human-readable convention everywhere in `bdf_call` and grouped `bdf-tool` commands (raw ticks, seconds, and MIDI integers are also accepted and translated automatically against the project's PPQ, variable time signatures, and tempo map):

- **Position**: 1-based `bar:beat` (`"1:1"`, `"3:2.5"`, `"3:2:3"`), or physical time `"12.5s"` / `"500ms"`.
- **Duration**: musical note values (`"1/4"`, `"1/8."`, `"1/8t"`, `"1/2+1/8"`), `"2 bars"`, `"1.5 beats"`, or `"2.5s"`.
- **Pitch**: scientific pitch notation with `C4 = 60` (`"C4"`, `"F#4"`, `"Bb3"`).
- **Chord & Meter**: chord symbols (`"C"`, `"Am7"`, `"F#m7/C#"`) via `chord`; meter strings (`"4/4"`, `"3/4"`, `"6/8"`) via `time_signature`.
- **Short aliases**: `start`, `end`, `duration`, `at`, `delta` map automatically to each tool's underlying `*_ticks`, `*_s`, or `duration_*` parameter.
- **Sequential melody writing**: in `batch_add_notes`, omit `start` to place each note immediately after the previous one, and insert rests with `{"rest": "1/8"}`.
- **Zero mental math**: whenever you need exact cross-unit numbers across tempo ramps or meter changes, call `musical_convert` (`bdf-tool convert`) instead of calculating by hand.

## Hard Constraints

1. Never present CI fixture audio (`BDF_STUDIO_CI_SYNTH_FIXTURE=1`) as real neural synthesis output.
2. Never substitute unknown lyrics with `"la"` / `"啦"`. If validation reports a lyric or phoneme error, surface it clearly and revise with valid words or explicit manual phonemes.
3. Use `transpose_track` to shift key rather than editing note pitches one by one; preserve exact intervals.
4. Keep vowel onset beat-anchored. Do not manually stretch phoneme timings unless explicitly requested.
5. On 8–16 GB GPUs, run heavyweight neural stages sequentially (finish vocal synthesis before `vocal2bgm`, `repaint`, `separate_stems`, or `svc_convert`).
6. Confirm before running destructive operations (`delete_project`, `delete_track`, `ripple_delete_range`, `bounce_in_place` with `destination="replace"`, `delete_voice` with `unassign=true`).
7. Inspect `diagnostic.png` after vocal renders and report pitch or timing drift plainly.

## Core Workflow Examples

### MCP (single-turn declarative pipeline)

```json
{
  "steps": [
    {"tool": "create_project", "args": {"title": "Night Breeze"}, "as": "proj", "select": ["id", "tracks[].id"]},
    {"tool": "set_tempo_map", "args": {"project_id": "$proj.id", "bpm": 96}},
    {"tool": "set_signature_map", "args": {"project_id": "$proj.id", "time_signature": "3/4"}},
    {
      "tool": "batch_add_notes",
      "args": {
        "project_id": "$proj.id",
        "track_id": "$proj.tracks[0].id",
        "notes": [
          {"start": "1:1", "duration": "1/4", "pitch": "E4", "lyric": "风"},
          {"duration": "1/8", "pitch": "G4", "lyric": "吹"},
          {"rest": "1/8"},
          {"duration": "1/2", "pitch": "A4", "lyric": "过"}
        ]
      }
    },
    {"tool": "validate_project", "args": {"project_id": "$proj.id"}}
  ]
}
```

### CLI (progressive disclosure + musical units)

```bash
bdf-tool --help
bdf-tool project create --title "Night Breeze" --select id,tracks[].id
bdf-tool project set-tempo --project-id <pid> --bpm 96
bdf-tool vocal_notes notes-batch-add --project-id <pid> --track-id <tid> --notes @melody.json
bdf-tool convert --project-id <pid> --positions 1:1,5:1 --pitches C4,F#4 --ruler
bdf-tool vocal_synth render --project-id <pid> --track-id <tid>
bdf-tool io_handoff export --project-id <pid> --fmt wav --output-path ./mix.wav
```

## Error Recovery

When `bdf_call` or grouped `bdf-tool` returns `ok: false`, read `did_you_mean`, `allowed_values`, `expected_fields`, and `hint.example` directly from the error payload and correct the call in one retry rather than guessing.
