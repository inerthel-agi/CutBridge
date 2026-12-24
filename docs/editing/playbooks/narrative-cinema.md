# Playbook: Narrative / Cinema / Trailer / Commercial

Load alongside [ROUTER.md](../ROUTER.md), [DONE-CHECKS.md](../DONE-CHECKS.md),
and [AUDIO-AND-FX.md](../AUDIO-AND-FX.md).

## 1. Three-act dramatic arc

Structure `intention.sequences` with clear emotional purpose before placing
clips:

1. **Act 1 — World & Hook**: establish mood, stakes, or central question
   immediately without exposition drag.
2. **Act 2 — Escalation**: tighten shot durations progressively, weave visual
   contrasts, and build tension toward the turning point.
3. **Act 3 — Climax & Resolution**: deliver the emotional or visual peak, then
   give the final image space to land instead of cutting away too early.

To put the final hit on a strong beat, map the music with
`cutbridge_music_map` `analyze` and place the shot with `align`: give the hit's
time in the source and the beat. The reply names the frame and what is left in
milliseconds. When the opening must stay as it is, `cutbridge_protect` keeps it
through the rest of the edit. Store a planned pause as a sequence of role
`breathing`: the audit and the critique then take its silence as intended.

## 2. Visual grammar and continuity

- **Rule of Six first**: cut for emotion and story above mechanical beat sync.
- **Eye-Trace and action continuity**: cut *on* movement (a turn, a gesture, a
  door opening) rather than on static pauses, matching screen direction and
  spatial geography (2D plane and 3D space).
- **Restraint over spectacle**: prefer motivated slow push-ins, clean cuts, and
  controlled dissolves over flashy transitions. Every effect must serve the
  story's atmosphere (`stance` + `renunciations`).

## 3. Soundscape and color unity

- **Continuous world**: lay consistent room tone / environmental ambience under
  every scene so cuts feel physically connected. Use J-cuts and L-cuts
  generously across scene transitions.
- **Dynamic silence**: drop music or pull tension down to near-silence right
  before the turning point or title reveal (**Beat of Silence**).
- **Unified grade**: apply the global look on a `vegas_add_adjustment_track`
  placed **below** title tracks (`index` + `expected_revision`), and verify
  highlights and shadows with `cutbridge_frame_stats` (`black_percent`,
  `white_percent`) and `vegas_snapshot` so the grade never crushes detail or
  clips skies.
- If a filmic look needs halation, subtle grain, or selective highlight bloom
  unavailable in VEGAS, prototype it as a light GLSL shader in `work/effects`
  and verify in motion with `cutbridge_fx_preview` (`output: "clip"`, `beside`).

## 4. CutBridge 23.976 fps GPU film pipeline

When delivering a 23.976 fps film cadence on NVIDIA GPU (no native 1080p 23.976
NVENC template is installed), follow the measured pipeline in
[agent-usage.md](../../agent-usage.md):

1. Set the VEGAS project to `23.976` fps (`vegas_set_project`,
   `render_quality: "best"`).
2. Render with `Internet HD 1080p 59.94 fps (NVENC)` (2:3 pulldown).
3. Convert cleanly to 23.976 fps with FFmpeg:
   `ffmpeg -i in.mp4 -vf fps=24000/1001 -c:v h264_nvenc -cq 18 -b:v 0 -c:a copy out.mp4`
4. Level sound with `cutbridge_master_audio` and verify with
   `cutbridge_check_render`.

## 5. Playbook-specific done-check

- Watch the assembled edit in sequence via `cutbridge_evidence` (`kind: "clip"`,
  `audio: true`) to judge emotional rhythm, eye-trace across scene cuts, tonal
  consistency of the grade, and audio continuity at every scene boundary.
