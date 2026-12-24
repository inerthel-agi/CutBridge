# Playbook: Short / Reel / TikTok (9:16 Vertical)

Load alongside [ROUTER.md](../ROUTER.md), [DONE-CHECKS.md](../DONE-CHECKS.md),
and [AUDIO-AND-FX.md](../AUDIO-AND-FX.md).

## 1. Hook and retention curve

- **1.5-second hook**: open immediately on visual motion, a clear visual hook,
  or the highest-stakes phrase — never a fade from black or empty setup.
- **Single premise**: one clear idea, emotion, or payoff per short. Cut every
  tangent ruthlessly (**Murder Your Darlings**).
- **Pattern interrupts every 3–5 s**: alternate framing, B-roll, text emphasis,
  or sound shifts only when each change delivers new information or escalates
  the tension.
- **Strong ending / loop**: end cleanly on the payoff or design an audio/visual
  loop back into frame 0.

## 2. Vertical framing and safe zones

- Set project dimensions to `1080x1920` via `vegas_set_project` matching the
  source frame rate.
- **Active reframing**. For square-pixel 16:9 footage, use the source height
  and a width of `height * 9 / 16` in `vegas_set_event_motion`. That gives
  607.5 × 1080 (about 608 × 1080) for 1920 × 1080 and 1215 × 2160 for
  3840 × 2160. Keyframe the crop's left edge in source pixels to track the
  subject (**Eye-Trace**). Check framing with `vegas_snapshot`.
- **Computed reframing**. `cutbridge_reframe` `propose` finds one steady crop
  path per shot around the regions you declare (subject, face camera, HUD) and
  `compile` writes its keyframes into a plan. When two required regions do not
  fit, it names both and the alternatives (bars, a wider frame, a split at a
  cut). Show them to the user. It never drops a required region by itself.
- **Platform UI safe zones**: keep subtitles, faces, and key action out of:
  - top ~12% (status bar / tabs),
  - bottom ~20–25% (caption, username, audio ticker),
  - right ~15% (like, comment, share buttons).
  Draw them on a `vegas_snapshot` with `cutbridge_frame_sheet` (`time: 0`,
  `tile_width: 640`, `guides: {"top": 0.12, "right": 0.15, "bottom": 0.25}`).
  The values are estimates: platforms move their buttons.
- Keep burned-in captions short (`words_per_cue`: 2–4 words, `bold` or `clean`
  style) and verify with `vegas_snapshot` that `refitted` / `moved` warnings in
  the `vegas_add_subtitles` receipt leave the text inside the safe zone and
  readable over both bright and dark footage.

## 3. Sound and micro-dynamics

- Keep speech crisp and forward; drop music for a 0.25–0.4 s **Beat of Silence**
  before the punchline or reveal.
- Use subtle SFX (ticks, soft whooshes, hits) to anchor text pops and reframes
  without overwhelming the voice.
- Master the final file with `cutbridge_master_audio` (-14 LUFS, -1 dBTP).

## 4. CutBridge 9:16 60 fps export pipeline

Use a matching portrait template from `vegas_list_renderers` when available
and skip the UHD conversion. The [UHD workaround](../../agent-usage.md)
below requires no custom Track Motion on visible tracks. Plan new reframing
with Event Motion. Run `vegas_preflight` with the exact renderer and template.
If it reports `track_motion_template_size`, preserve existing Track Motion
and stop the workaround. Use a matching-size template or report the
delivery constraint if none meets the brief.

1. If preflight has no problems, render the 1080x1920 project with
   `Internet UHD 2160p 59.94 fps (NVENC)`
   (VEGAS fits the 9:16 frame to 2160 height, 1215 px wide, centered).
2. Crop and scale to 1080x1920 with FFmpeg:
   `ffmpeg -i in.mp4 -vf crop=1214:2160:1313:0,scale=1080:1920:flags=lanczos,fps=60 -c:v h264_nvenc -cq 17 -b:v 0 -c:a copy out.mp4`
3. Master audio with `cutbridge_master_audio` and run `cutbridge_check_render`
   on the final vertical file.

## 5. Playbook-specific done-check

- Watch the entire rendered short via `cutbridge_evidence` (`kind: "clip"`,
  `audio: true`) to verify the first 1.5 s grabs attention, subject tracking
  never clips faces/action, and zero captions collide with mobile UI safe zones.
