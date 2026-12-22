# Audio Mixing and Effects Routing

Practical rules for mixing sound in layers and choosing the right rendering
engine (VEGAS native vs. CutBridge GLSL shaders vs. PNG graphics).

## 1. Four-layer audio mix

Build audio on separate tracks with clear priority:

1. **Voice / Dialogue (top priority)**: keep words intelligible and natural.
   Leave 80–120 ms of air before and after phrases so attacks and breath tails
   are not clipped. Remember `gain_db` in VEGAS only attenuates: raise a quiet
   clip with `normalize: true`, then attenuate to target.
2. **Diegetic / Game / Ambience**: never mute the world completely under music.
   Keep room tone continuous across dialogue cuts and let key physical impacts
   (gunshots, claps, footsteps) poke through.
3. **Punctuation SFX**: subtle risers, whooshes, ticks, and hits to underline
   scene shifts, whip transitions, and graphic entries. Keep them seated in the
   mix rather than louder than the voice or main action.
4. **Music**: structure around real `music_section` boundaries (intro, build,
   drop, break, outro). Cut music on the beat with short crossfades — never
   abruptly mid-bar. Duck under speech with `vegas_set_audio` `duck` and the
   transcript's cues (`depth_db` around -18 for a dense track) and let it swell
   back up in pauses and endings.

### Map the music in any genre

Run `cutbridge_beat_grid(energy: true)` on at least 10 seconds of the music
track. Compare `full_db` and `low_db` across complete four-beat groups in
`bars`. Each `shifts` entry marks a change of at least 6 dB in either band.
Listen on both sides. A bass entrance may mark a new section or a single
accent. The grid assumes steady tempo and starts on a detected beat, which
may fall mid-bar. Confirm phrasing and downbeats by ear, including quieter
changes the threshold missed. Record confirmed `music_section` boundaries
in `material` and translate file times to timeline markers.

Without a steady tempo, use `cutbridge_detect` `kind: "transients"`: hits per
band to place cuts and effects on, and level changes to listen around.

Compare sketches or a before/after with `cutbridge_evidence` (`kind: "clip"`,
`beside: {path, start_frame}`). Match the same musical cue on each side.
With `audio: true` only the left mix plays. Audition the other mix separately.
For a flash or hit, omit `fps` and inspect the picture at `speed: 0.25` or
`0.5` with audio off. Return to normal speed with sound for the timing decision.

### High-leverage sound habits

- **J-cuts and L-cuts**: edit audio and video events independently
  (`vegas_edit_event`) so incoming audio starts 0.15–0.5 s before the cut
  (J-cut) or outgoing audio carries 0.15–0.5 s over the next shot (L-cut).
- **Audio-only micro-fades**: `fade_in` / `fade_out` in `vegas_add_clips` also
  fade the picture (a 0.04 s de-click fade darkens one frame at 24 fps). Reset
  only unintended video fades to `0` with `vegas_edit_event`. Preserve planned
  picture fades, transitions and audio de-click fades.
- **Beat of silence**: drop music and ambient beds for 0.3–0.5 s immediately
  before a punchline, reveal, or drop.
- **Dynamic check before mastering**: inspect `momentary_lufs` in
  `cutbridge_profile` / `cutbridge_evidence` (`kind: "score"`). A healthy mix
  breathes; a flat brick has no contrast. Run `cutbridge_master_audio` (default
  -14 LUFS, -1 dBTP) as the final audio step on the finished render.

### Audio endpoint recovery

On [VEGAS Pro 23 build 302](../verification.md#audio-endpoint-follow-up-same-build-and-fixture),
the AVC NVENC template cut sound short by a variable amount. If the mix
should continue through the last frame, render the same region to a new
48 kHz stereo PCM WAV with the same export approval rules. Check the WAV
against known cues and the intended ending. If AAC import already shifted
the mix, resolve that first using a PCM decode of the affected source in
a separate project copy. Preserve the edit and its mix.

For a verified stereo mix, copy the video and encode the WAV into a new MP4.
Use the actual paths and leave the original intact.

```powershell
ffmpeg -n -i render.mp4 -i mix.wav -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -b:a 192k -movflags +faststart repaired.mp4
```

Recheck the output with `cutbridge_check_render`, compare stream endpoints
and verify the sync cues and tail. Padding a truncated track with silence
cannot recover the lost sound. Avoid applying a fixed 65 ms shift.

## 2. Engine routing: VEGAS vs. GLSL shaders vs. PNG graphics

| Need | Use | Key CutBridge rules |
|---|---|---|
| Cuts, J/L-cuts, timing, fades | `vegas_add_clips`, `vegas_edit_event`, `vegas_split_event` | Frame-aligned starts; reset unintended video fades to `0` |
| Reframing, zoom, pan | `vegas_set_event_motion` | Source-pixel rectangles from the top left, Y down. Time is relative to the event start. |
| Track placement, PiP, blend modes | `vegas_set_track_motion` | Project pixels from the centre, Y up. Use timeline seconds. Match template and project sizes in `vegas_preflight`. |
| Speed change & speed ramps | `vegas_set_event_speed`, `vegas_set_event_velocity` | Pass `include_group: true` on speed; set `resample_mode: "disable"` on slow-mo; mute or re-score audio under velocity ramps |
| Global color grade | `vegas_add_adjustment_track` + `vegas_add_effect`; or bake `color_grade` or a `.cube` LUT | Place the adjustment track **below** title and subtitle tracks (`index` + `expected_revision`) |
| Native video event FX | `vegas_preview_effect` then `vegas_add_effect` / `vegas_set_effect` | Preview presets on a video event at 1–3 times inside it. |
| Track FX and transitions | `vegas_add_effect` / `vegas_set_effect` on a track, `vegas_set_transition` on an event fade | Inspect a snapshot or short approved render. For a transition between shots, overlap the events by its duration. |
| Kinetic / optical FX (whips, motion blur, punch/shake, chroma, linear bloom, film halation/grain, glitch) | Custom or built-in GLSL shaders (`cutbridge_fx_preview` -> `cutbridge_fx_bake`) | Author custom shaders in `work/effects/<name>/` ([effects.md](../effects.md)); place baked clips on a video track above the source (`include_audio: false`) |
| Titles & burned-in subtitles | `vegas_add_generated`, `vegas_add_subtitles` | Verify framing and contrast on bright and dark shots with `vegas_snapshot` |
| Custom graphic overlays | Full-frame transparent RGBA PNG stills via `vegas_add_clips` | Animate with `vegas_set_event_motion` + fades; **never** use multiple ProRes 4444 alpha clips, PNG-in-MOV, QuickTime Animation, or VP9 alpha |

`vegas_preview_effect` supports video events only. Above 1080p it refuses
Denoise, AI Dehaze and Motion Blur even with user approval. Only
`vegas_add_effect` accepts `allow_heavy: true`, and only use it with the
user's agreement. These effects can stall renders.

## 3. Shader iteration discipline

1. Define the target in numbers first (frame span, curve shape, accent color,
   protected `roi`).
2. Preview **in motion with sound and `beside`** (untouched source or reference)
   using `cutbridge_fx_preview` (`output: "clip"`, `audio: true`, `beside`,
   `roi`).
3. Follow the [media permissions](ROUTER.md#media-permissions) for playback.
   Check `exposure`, `checks.edges`, `checks.outside_window`,
   `observations.flicker` and `observations.roi` SSIM.
   - Use `exposure_bump` for a 1–2 frame rhythmic flash. Inspect the
     `exposure` peak against the source for clipped whites, especially on
     bright shots. Reduce `stops` if detail washes out.
   - Use `vignette_soft` for smooth corner shading. It can trigger
     `checks.edges` by design. Inspect each flagged side against the source
     for unintended black borders or lost detail.
4. Change one parameter per pass; stop at **6 previews** and show the best
   variants to the user. Only the user can accept a look.
5. Bake with `cutbridge_fx_bake` into a dedicated folder beside the project
   (never inside the media cache).
