# Playbook: Gaming / Fragmovie / Highlight

Load alongside [ROUTER.md](../ROUTER.md), [DONE-CHECKS.md](../DONE-CHECKS.md),
and [AUDIO-AND-FX.md](../AUDIO-AND-FX.md).

## 1. Beat map and exact impact frames

1. Analyze the music track first with `cutbridge_beat_grid` and mark real
   `music_section` boundaries (intro, build, drop, break, outro) in `material`
   and on the timeline via `vegas_set_markers`.
2. Locate candidate plays with `cutbridge_audio_levels` and
   `cutbridge_contact_sheet` (`fps: 12`, reading `levels_db`). At 60 fps
   that sheet samples every fifth frame. Inspect a short `cutbridge_evidence`
   clip with `audio: true` and **omit `fps`** to see every source frame.
   Cite the first visible hitmarker or killfeed frame and check the gunshot
   against it. If playback is unavailable, leave exact timing unconfirmed.
3. Check the capture's nominal rate before setting `vegas_set_project`.
   Distinguish 60 fps from 59.94 fps when choosing the delivery template.

## 2. Flow, sync, and velocity

- **Pre-hit buildup**: never open a clip on the exact kill frame. Start 1–2 s
  before the shot so movement and aim build momentum into the impact.
- **Apex on the beat**: align the **visual impact** (kill/headshot) to the kick
  or bass drop by adjusting the clip's source `offset` — action leads the beat,
  not arbitrary cut length.
- **3-stage velocity curve**: when ramping speed (`vegas_set_event_velocity` or
  `vegas_set_event_speed`), shape flow cleanly: normal approach -> slow-motion
  lock-on -> fast snap out of recoil. Always set `resample_mode: "disable"` on
  slowed clips to prevent ghosted frames. Mute or re-score audio under velocity
  ramps since VEGAS audio does not follow velocity envelopes.
- **Match cuts and hidden stitches**: cut between clips moving in the same
  screen direction and speed (**Eye-Trace**), or mask transitions with
  directional whips (`transform_blur` `whip_out` + `whip_in`), muzzle flashes,
  smoke, or wall wipes.

## 3. Diegetic punch and 80/20 VFX discipline

- **Let the shot punch through**: layer the actual in-game gunshot / hitmarker
  sound on the sync frame and micro-duck the music by 2–3 dB at the impact so
  the kill feels tactile.
- **80/20 effects economy**: reserve chained GLSL shaders (`transform_blur`
  `punch`/`shake`, `chroma_zoom`, `impact_bloom`, or a 1–2 frame `exposure_bump`)
  for **Tier 1** kills and drops. Keep connective clips clean so impacts land.
- **Protect readability**: pass `roi` boxes for the crosshair and killfeed into
  `cutbridge_fx_preview` (`output: "clip"`, `audio: true`, `beside`), watch the
  preview clip, and check `exposure` warnings (bright skies wash out easily
  under `impact_bloom`).
- Place baked clips (`cutbridge_fx_bake`) on a dedicated video track above the
  source clip (`include_audio: false`), keeping the underlying clip and game
  audio intact.

## 4. High-frame-rate interpolation (optional)

- Only run `cutbridge_interpolate` (RIFE) on the **finished, checked, and
  audio-mastered** render, never on raw sources or mid-edit sketches.
- Check `cutbridge_status.interpolation` first; warn the user about 60 fps
  platform caps and potential smearing on HUD/text/fast whips; use `codec:
  "h264"` (120 fps safest) for files meant to be shared.

## 5. Playbook-specific done-check

- Watch every drop and transition in `cutbridge_evidence` (`kind: "clip"`,
  `audio: true`, omit `fps`) and inspect `cutbridge_evidence` (`kind: "score"`,
  with `music`) to verify beat alignment, loudness contrast, no unintended
  flash frames and clean HUD/crosshair readability.
