# Editing with CutBridge

These instructions apply to Codex, Claude Code, and Gemini CLI. CutBridge
provides editor tools; the agent remains responsible for interpreting the brief
and planning the montage. It does not import models or store API keys.
If you actually know your current model identity, call `cutbridge_report_session`
at the start of the session and again after every model switch (such as
`/model`), so the VEGAS window shows the model in use; clear with `model: ""`
when unknown. Never guess a model from an application name or subscription.

## Workflow

1. Interpret the user's brief. Use the supplied files first. Ask for a source
   folder, output location, format, duration, or style only when those decisions
   cannot be inferred from the brief and inputs.
2. Call `cutbridge_status`. If offline, ask the user to open VEGAS and
   `Tools > Extensions > CutBridge`. Do not queue edits into an offline editor.
   If `server.restart_needed` is true, your tool list is outdated: ask the user
   to restart the CutBridge MCP connection. Report a `version_mismatch` or
   `home_mismatch`.
3. Call `cutbridge_list_media`, then `vegas_probe_media` to obtain actual source
   durations. The listing is paged (`limit`, default 100, at most 500): follow
   `next_offset` and pass the `token` of the same reply with it, with the same
   other arguments. A listing that changed between pages (a file added, removed
   or renamed) is refused rather than skipped: start again from `offset` 0.
   `sort: newest` puts recent recordings first and each file has
   its `modified` time (UTC). `match` keeps names that contain it (any case),
   such as a recording date. `total` counts every match; `truncated` means the
   scan itself stopped at a cap (2,000 media or 10,000 entries), so a newest-first
   order then covers only what was scanned. Call `vegas_get_project` before editing an existing timeline.
   Inspection is paged (500 events per call): while `next_offset` is not null,
   call again with that `offset` and the `revision` you received as
   `expected_revision`. Filter with `track_indices` and `start`/`end` for large
   projects. On a large project start with `summary: true` (tracks, counts and
   spans, no events), then read the window or the `event_ids` you need.
   Never infer missing events. Media probes may add references to the
   media pool, but no events.
4. Plan cuts, audio tracks, fades, and the output format. Use `vegas_set_project`
   if the brief specifies resolution or frame rate. Do not erase existing work.
5. Call `vegas_add_clips` with absolute source paths and explicit timeline start,
   duration, and source offset for each clip. Audio-only clips use the audio
   track index. Pass `insert_video_track` (with `expected_revision`, and no per-clip
   `video_track`) to insert a new video track at an explicit absolute index (for
   example, between a mask track and the footage). Values are kept as given; read
   the receipt's `warnings` for any video clip placed off the project frame grid
   (VEGAS may skip frame 0 and show frame 1 first). Each tool submits a job and waits for it (20 s unless the server
   was started with another `--wait-default`): the reply is the job's state with
   its `job_id`. When it is still `pending` or `running`, poll
   `cutbridge_job_status` (with `wait_seconds`, up to 50) until `completed` or
   `failed` before submitting the next editor operation. A waiting call blocks
   this MCP session, `vegas_cancel_render` included.
6. Use `vegas_edit_event`, `vegas_split_event`, or `vegas_delete_event` for changes.
   Target events by `event_id` and pass the `project_token` and
   `expected_revision` from your latest read: a command prepared on an older
   state is refused without any change. Targeting by indices alone (or a bare
   `track_index` for audio and effects) needs `expected_revision`: the server
   refuses it without. `fade_in` and `fade_out` apply to the video event and to
   its audio. Audio
   and video are separate events; edit both when required. To revert your last
   change, call `vegas_undo_last` with its `job_id`, then read the project and
   compare `revision` with `expected_revision`.
   Send edits that belong together as one `vegas_batch`: one job and one undo
   entry instead of thirty. Each step is `{action, ...}`, a tool's name without
   `vegas_` and its arguments without guards; an event made by an earlier step
   is `"$0.1"` (step 0, event 1, both from 0). When a step fails, the reply's
   `rollback` says what happened: `requested` (VEGAS was asked to undo the whole
   batch), `not_needed` (nothing had changed), `failed` or `unknown` (one Ctrl+Z
   in VEGAS reverts it). In every case read the project, check that `revision`
   is the reply's `expected_revision`, then decide; never resend it unread.
   Send a long, destructive or uncertain batch with `dry_run: true` first (it
   needs `project_token` and `expected_revision`). Nothing changes. Read `verdict`:
   `blocked` names the step that would fail and why; `partial` lists under
   `unverified` what VEGAS alone will decide; `ready` is a full forecast. Look at
   `issues.introduced` (a new gap or overlap), then send the same steps with
   the `preview_id`: it is refused if the steps, the files, the project or its
   revision changed since. A forecast is not the user's approval.
   `vegas_ripple` moves everything after a point by `delta` seconds or closes
   an empty gap (`close_gap: true`), on all tracks with their markers or only
   on `track_indices`. It refuses to part grouped picture and sound or merge incompatible envelope points.
7. Save to a new absolute `.veg` path with `vegas_save_project`. Set `overwrite`
   only when the user requested replacement. Keep original media files.
8. Call `vegas_list_renderers` and use its exact renderer and template strings
   with `vegas_render`. Match the template to the project size and frame rate,
   and set the project frame rate to the sources first (a new VEGAS project is
   29.97 fps; a 60 fps capture needs 59.94). Templates ending in `(NVENC)`
   encode on an NVIDIA GPU and are much faster than the CPU ones. Follow the
   user's `encoder_preference` from `cutbridge_status` (`gpu`: a template marked
   NVENC, QSV or AMF; `cpu`: one without). Read the receipt's `warnings`. To stop
   a render, call `vegas_cancel_render` with its job ID, then poll the job. Poll
   the job to completion.
   Start a montage with `vegas_new_project` (it refuses unsaved changes: save first, or ask the user before
   `discard_changes`), then `vegas_set_project` with the sources' size and frame rate and `render_quality: best`
   for finals. Put the beat grid and the planned sequences on the timeline with `vegas_set_markers` so the user can
   follow the plan in VEGAS. Make titles and counters with `vegas_add_generated` (native text, no PNG needed).
   Title `size` is relative to the frame, not pixels: 24 is about 9% of the frame height, 120 about 45%.
   Check framing, grade and titles with `vegas_snapshot` (a PNG of the timeline frame, no render) and measure it
   with `cutbridge_frame_stats` at time 0. A snapshot shows the project frame
   that holds its time, so on a 59.94 fps project a 60 fps clip can show the
   frame before the one you planned (1.900 s showed the frame of 1.885 s); judge
   a one-frame effect on a render, or snapshot one frame later. `vegas_snapshot`, `vegas_preview_effect` and `vegas_add_generated` are
   refused while `close_media_on_focus_loss` is true in `cutbridge_status` (with it, VEGAS once froze on a title): ask
   the user to turn on Keep media open in the panel; it then stays on across VEGAS restarts. On slowed clips, `vegas_edit_event resample_mode: disable` avoids
   blended ghost frames.
   Audio effects go on audio events or audio tracks with `vegas_add_effect`
   (names from `vegas_list_effects kind=audio`), presets only. To swap footage
   for another version of it (an upscaled or re-encoded file), use
   `vegas_replace_media`: the pan/crop framing follows the new size; pass
   `offset` when the new file starts at another source time (a cut segment).
   `vegas_open_project` opens a saved `.veg` (save or ask before discarding).
   For a speed ramp (slow on the kill, fast after), use `vegas_set_event_velocity`
   on a clip at speed 1; its sound does not follow, so mute it or cover it with
   music. Picture in picture and blend modes are `vegas_set_track_motion` on a
   whole track. A grade over several tracks goes on an adjustment track
   (`vegas_add_adjustment_track`, optional `index` with `expected_revision` to place
   it below titles, then `vegas_add_effect` with its index).
   Burned-in subtitles are `vegas_add_subtitles` (all cues in one job; see
   "Vlog montage"); `vegas_set_captions` only adds closed captions.
   Use `vegas_set_effect` to change a preset or parameters of an effect already
   placed (index and plug-in name from `get_project` `detail=true`) instead of
   removing and re-adding it. Read a chain first, with its parameters and
   keyframes and a title's text and style, with `vegas_list_effects` and
   `event_id` (or `track_index`): it changes nothing. To fix a title's text,
   style or a solid colour in place, pass `generator: true` and the generator's
   name to `vegas_set_effect` (with `text`, a preset or parameters) instead of
   deleting and re-adding the event; a title several events show is refused
   until the user accepts `include_shared: true`. Above 1080p, Denoise, AI Dehaze and Motion Blur
   are refused unless the user accepts `allow_heavy=true`: they stalled renders.
   For slow motion, pass `include_group: true` to `vegas_set_event_speed` so the
   clip's sound follows in the same undo entry.
   Clip `fade_in`/`fade_out` in `vegas_add_clips` apply to the picture too: a
   0.04 s de-click fade darkens one frame per cut at 24 fps. Use
   `vegas_edit_event` to reset only unintended video fades to 0. Keep
   planned picture fades, transitions and audio de-click fades.
   `gain_db` only attenuates (VEGAS refuses a positive event gain): raise a quiet
   clip with `normalize: true`, then attenuate it to the level you want.
   For a 23.976 fps film look on the GPU (no 1080p 23.976 NVENC template is
   installed; the XAVC S and MAGIX HEVC 23.976 templates failed here with a
   misleading "low memory" dialog): render the 23.976 project with
   `Internet HD 1080p 59.94 fps (NVENC)` (each frame repeated in 2:3), then
   `ffmpeg -i in.mp4 -vf fps=24000/1001 -c:v h264_nvenc -cq 18 -b:v 0 -c:a copy out.mp4`
   and level the sound with `cutbridge_master_audio`. Measured 2026-10-22: 1090
   frames for 45.46 s, every planned cut found.
   For a vertical 1080x1920 clip at 60 fps, prefer a matching template.
   The UHD workaround below requires no custom Track Motion on visible
   tracks. Check the exact template with `vegas_preflight` first.
   On the tested system there was no matching template (the
   portrait ones are 29.97 and 23.976 fps, and the "Default Template" of AVC,
   Sony AVC/MVC, Video for Windows and XAVCS render audio only, an unreadable
   file or fail). Render `Internet UHD 2160p 59.94 fps (NVENC)`. VEGAS fits the 9:16
   frame to the 2160 height, 1215 px wide, centred; crop it back with
   `ffmpeg -i in.mp4 -vf crop=1214:2160:1313:0,scale=1080:1920:flags=lanczos,fps=60 -c:v h264_nvenc -cq 17 -b:v 0 -c:a copy out.mp4`
   (measured 2026-10-23: 31 s in 23 s). A 1080p template would shrink the picture to 608x1080.
   With `export_mode: approval` (the default each time VEGAS starts) the job
   first reports `awaiting_approval: true` and the card the user sees
   (resolution, encoder, bitrate level, estimated size). Tell the user a render
   is waiting in the CutBridge panel and poll slowly; it may wait up to 30
   minutes. A refused render fails with nothing written: ask the user what to
   change, never resubmit it unchanged.
   Before every render, run `vegas_preflight` (passing `renderer` and `template` so
   it checks template size against Track Motion) and fix its problems (black gaps,
   gaps on `Multiply` tracks, offline media, events past their source, Track Motion
   on a mismatched template size); read its warnings (unreadable velocity ramps,
   possible frame blending, transitions over black, pan/crop boxes sized for another source).
   Treat `blended_frames` as a risk. If the event inherits its mode, check
   **Project Properties > Video > Resample mode**. Inspect fast motion in a
   short render before changing settings. Never disable resampling solely
   because preflight flagged an event.
9. Run `cutbridge_check_render` on the output: black intervals, loudness and
   true peak, decoded duration, decode errors, size and frame rate. Compare
   the ends of the first audio and video streams. Up to 40 ms apart passes,
   over 40 through 100 ms warns, and over 100 ms fails. Review the ending
   on a warning, especially when sound should reach the final frame.
   `av_end_delta_seconds` is audio end minus video end, including stream starts.
   Set `expect.max_av_end_delta_seconds` to replace both thresholds with one
   limit. Exceeding it or missing either endpoint fails the check.
   Pass `expect` with the plan's values: `lufs_min`/`lufs_max` around the target, `true_peak_max`,
   the planned hard `cuts`, and `frames` checks at key moments (`min_luma` where
   a frame must not be dark), and `allowed_black` with the planned black spans
   (a fade to black, a black card): black inside them is kept in the measurements
   but not reported as a problem, and black outside them is listed under
   `unexpected_black` (the first 200; `unexpected_black_total` counts all, and
   the problem covers all). Each span needs `end` greater than `start`. Call a
   render clean only when `ok` is true and no black
   interval lies outside `allowed_black`. Report those
   measurements, not a viewing you did not do. It decodes the whole file, so a
   long render can take minutes: pass `background: true` to get a job and poll
   `cutbridge_job_status` (one check at a time) instead of holding the session.
   For a delivery, `cutbridge_quality_check` makes these checks and more in one
   call: stills, flashes, repeated frames, bars, silences, clicks, and the
   timeline when you pass `preflight_job_id` and `render_job_id`. Give it the
   same `expect`, declare what is meant in `intent`, and pass `workspace` to keep
   the audit. Report the verdict together with `coverage`, the checks it did
   not make. `pass` is technical: it is not the user's approval, and a warning
   is a place to look, not a proven fault. See [quality check](quality-check.md).
10. Audit the render against the plan before calling it done:
   - Cuts: `cutbridge_detect kind=scenes` on the render. Every planned cut should
     appear within a frame; `short_shots` are flash frames to fix.
   - Content: for each key moment (a kill, a title, the first frame of each
     shot), `cutbridge_compare` the render at that time with the source at the
     planned source time. For an event, source time = offset + (T - event start)
     x rate, where T = render time + the render region's start and offset is
     the event's source offset from `get_project` (measured: render 0.5 s of a
     region from 5.005 s, offset 600, rate 0.5 gave source 602.75 s). A
     match has `offset` within a frame and `weak` false; a reframed (pan/crop)
     or graded shot scores lower SSIM but still peaks at the right frame. A weak
     margin (under 0.03, static or repetitive shots) is no proof either way.
   - Board: one `cutbridge_frame_sheet` with, per key moment, the render frame
     next to its source frame, labelled; look at it before reporting.
   - Sound: `cutbridge_detect kind=silence` for unplanned holes, and the
     loudness expectations of step 9.
   Report each check with its numbers, and the ones you could not make.

Never describe an enqueued operation as a completed montage. Read the `state`
of `cutbridge_status`: `rendering` and `uncertain` are not failures, so poll the
job rather than re-submitting it; `interrupted` (also `connector_state:
interrupted` in a non-terminal job reply) means stop polling: the job has unknown
effects.
After failure or interruption, read the project and compare its `revision` with
the failed job's `revision_before` and `revision_after`. Partial changes may
remain. Do not retry a mutation automatically.

## Merging two projects into one montage

To join project B after project A as one timeline of separate clips:

1. Find the projects with `cutbridge_list_media` and `projects: true`.
2. Ask the user to open an empty project in VEGAS (File > New). CutBridge
   cannot create or replace the open project. If A is already open and the user
   wants it as the base, skip this and step 3.
3. `vegas_get_project`, then `vegas_merge_project` with A's path; poll the job.
4. `vegas_get_project` again, then `vegas_merge_project` with B's path; poll.
   B's events start where A's last event ends, on the same video and audio
   track numbers.
5. Read the receipt's `warnings`: track effects, envelopes, markers and
   regions are not copied, and a different frame size or rate is reported.
6. Save with `vegas_save_project` to a new path. The merged source files and the
   project file that was open are refused as save targets: never overwrite them.

A source with missing media is refused; ask the user to relink it in VEGAS and
save it first. A source over 32 tracks of one type or 2000 events is refused;
the user merges it in VEGAS.

## Vlog montage

A vlog is a person talking to the camera, with cuts, music and subtitles. The
taste is the user's: ask before planning, unless the brief already says it.

1. **Ask**: tone (calm, energetic, funny), target length and format (16:9 or
   9:16), music (a file the user supplies, or none), subtitle style (`clean`,
   `bold` or `minimal`, whole lines or 2 to 4 words at a time), language, and
   what must stay (a joke, a place, a name). Never invent the story.
2. **Look and listen**: `cutbridge_contact_sheet` per rush, `cutbridge_detect
   kind=silence` (threshold about -40 dBFS, `min_duration` 0.4 s for talk) to
   find pauses, `cutbridge_loudness` per rush.
3. **Transcribe** (optional): `cutbridge_transcribe` with a ggml whisper model
   file the user supplied (CutBridge downloads none). Show the transcript to the
   user or proofread it: names, slang and numbers are often wrong. Without a
   model, use an `.srt` the user supplies.
4. **Cut**: keep the speech, drop long pauses and retakes ("jump cuts"). Leave
   about 0.1 s before and after each phrase so words are not clipped. Build the
   timeline with `vegas_add_clips` (one clip per kept phrase, source `offset`
   from the silence map).
5. **Music**: on its own audio track, under the voice. Duck it with
   `vegas_set_audio` `duck: {speech: <transcribe cues>, shift, within}`:
   `shift` and `within` mean the same as for the subtitles below. Defaults:
   -12 dB, 0.15 s attack, 0.2 s hold, 0.8 s release. It writes the volume
   envelope. Check `duck_intervals_applied` for the merged passages that fit
   the project and listen to the result. Master the render with
   `cutbridge_master_audio` (default -14 LUFS).
6. **Subtitles**: `vegas_add_subtitles` with the transcript cues. For each kept
   clip, `shift` = event start - event source offset and `within` = the event's
   span, so only the words of that clip appear, at the right time. One call per
   clip is fine, or one call for the whole timeline if the cues are already in
   timeline time. Check the result with `vegas_snapshot` at two or three cue
   times: size, position and readability on bright and dark shots.
7. **Check and render**: `vegas_preflight`, then the render (it waits for the
   user's approval in the panel), then `cutbridge_check_render` and
   `cutbridge_detect kind=silence` on the render. Report the numbers.

Subtitle details: styles set the font, the size (Titles & Text points: 24 is
about 9% of the frame height) and `TextColor`; `position` sets `Location`.
`max_line_chars` (default 42) wraps long cues, and the connector breaks a line
further when it would not fit the frame's width (portrait frames draw the size
against their width: `size_drawn`, `refitted` in the receipt; a block too tall for its
place moves inside the frame: `moved`); `words_per_cue` splits each cue
into short groups timed by their length. Cues that overlap the next one are
shortened (the receipt's `warnings` counts them). By default the cues go on a
new video track at the top (or pass `insert_at` with `expected_revision` for an
explicit absolute index), so track indices below it move down by one:
read `vegas_get_project` again before targeting tracks by index. Ctrl+Z in
VEGAS, or `vegas_undo_last`, removes the whole batch. Every style draws a
black outline (`OutlineWidth` 8, `OutlineColor` black: about 3 px around Arial
16 at 1080p, 5 px around the bold style), so text stays readable over light
pictures; pass your own `OutlineWidth` (0 for none), `OutlineColor` or
`ShadowEnable` in `parameters`, which are applied after the style's.

What stays human: choosing the best take, the humour and the story. Propose a
cut list and let the user correct it before building the timeline.

## Missing media and user-selected music

The agent can use its own web search or asset-provider tools to find source
material. CutBridge downloads a direct HTTPS media URL with
`cutbridge_download_asset`; it does not scrape search sites or bypass logins,
paywalls, DRM, or download restrictions. Prefer the provider's official download
URL. Use a dedicated output folder and a new filename.

Downloads are limited: HTTPS only, public hosts only, 60 s in total, 100 MiB by
default (512 MiB at most), no proxy, a media, subtitle, font or LUT suffix, and a
destination that does not exist. Signed URL query values are not stored.
Record the source URL, creator, stated license, and required credits in the
download metadata (`user_selected` is false unless the user chose the file). Metadata records supplied information; it is not proof that
the uploader holds every relevant right. If terms are unclear, tell the user.
Giving credit alone does not grant permission to reuse a commercial recording.

Respect the user's media choices. Do not silently replace a selected song.
If the source requires separate access or authorization, use a file supplied by
the user or an authorized download. The user decides which creative content to
include; CutBridge does not automatically verify or purchase licenses.

The download tool also retains a SHA-256 hash and metadata beside the asset.
Preserve those files and credits alongside the saved project.

## Art direction

To direct an edit rather than only assemble it, start from the modular workflow
in [editing/ROUTER.md](editing/ROUTER.md) (genre playbooks, principles, audio/FX
routing, video-native critique, and done-checks) and follow
[art-direction.md](art-direction.md): `cutbridge_direction` keeps the brief,
material, intention, proposals, sketches and evaluations of one edit and seals
the intention before construction; `cutbridge_profile` measures the result in
time; `cutbridge_evidence` writes labelled frames to look at; `cutbridge_memory`
keeps the user's feedback in their words. They send no VEGAS job.

For a long file, measure once in the background and draw from that: call
`cutbridge_profile` with `background: true`, poll `cutbridge_job_status`
slowly until it is completed, then call `cutbridge_evidence kind=score` with the
same `threshold` and `music`. The score reuses the cached profile (same cache
key) instead of decoding the file again; another `threshold` or `music`
measures again, in the foreground.

`cutbridge_status` `media_transfer` is the user's choice of what may reach a
model. Under `none` (the default), pictures stay files: do not open or send them
without the user's consent, and journal any transfer you make.

## Planning with the editorial tools

Since 1.5.0. [Editorial tools](editorial-tools.md) describes the fifteen tools and the order to use them in. The rules that matter most:

1. In a new session, call `cutbridge_project_context` `summary` before anything else, and follow its `next` step or say why not.
2. Never fill an unknown with a guess. An unmeasured span, an unread clause and an unverified right are said, not hidden.
3. A label from a file name proves nothing. Describe a picture only from evidence you were allowed to look at, and name that evidence.
4. A plan is applied unit by unit, each after its own `preview` and with the person's authorization in their words. Never write an authorization,
   an exception, a release, a review answer or an adoption that the person did not give.
5. A unit or a repair is sent once. When the state is `submitted`, use `reconcile`. A failed edit is read back, never replayed.
6. `advisory` protection is not a lock. Say which one it is.
7. A forecast is not a picture of the result, and a snapshot or a sketch is not the finished film: check the export.
8. No tool here judges taste. Give measures, name the alternative and its cost, and let the person choose.

## What the agent can and cannot observe

CutBridge lists files and probes media metadata. It also measures media with
FFmpeg, as plain tools that do not use the VEGAS queue:

- `cutbridge_media_info`: ffprobe metadata (duration, streams, real frame rate,
  `variable_rate`, stream `tags` such as `title`/`name`/`handler_name`/`language`,
  and active `disposition` flags). Use it instead of trusting a filename.
- `cutbridge_extract_frame {path,time,width?,format?}`: one still. Returns its
  path, the observed frame time and, when the image is 1 MiB or smaller and the
  user's `media_transfer` setting is not `none`, an image block (the same holds
  for `cutbridge_contact_sheet` and `cutbridge_fx_preview`). Frames are temporary cache files: `vegas_add_clips` and
  `vegas_replace_media` refuse them. Copy one next to the project and use the
  copy. The tool itself looks at nothing.
- `cutbridge_contact_sheet {path,start?,end?,count?,fps?,columns?,tile_width?,output?}`: up
  to 36 frames in one JPEG with burned timecodes, plus the observed `times` in
  reading order. Without `fps`, `count` frames are spread evenly over `[start, end)`
  (one seek per tile, fast on long files; across a gap tile times repeat and
  `repeated_tiles` says so). With `fps` (1 to 30, not with `count`, at most the
  file's own frame rate), consecutive frames are sampled from `start` at that
  rate (up to `36 / fps` s per sheet) with `next_start` for the next sheet (or
  `null` at the end), per-tile audio `levels_db` (dBFS RMS for `[time, time + 1/fps)`
  on stream 0, or omitted with a `notes` line when there is no audio stream),
  and `fps` in the cache key; ranges with no video frame are refused. Unused
  cells are grey. Pass `output` (a new `.jpg`/`.jpeg` path whose parent exists)
  to save a copy outside the pruned cache. Start with a coarse sheet of the
  whole file, then a finer one on the range that matters.
- `cutbridge_audio_levels {path,start?,end?,window?,audio_stream?,series?}`: the
  eight loudest windows, `rms_db_min`/`rms_db_max` and `silent_windows` (the
  window is chosen automatically and returned); `series: true` adds every window
  as `levels` (`time` is the window start), about 35 characters each. `audio_stream` is the audio rank
  (default 0); the reply says how many audio streams exist. It shows where sound
  peaks or drops out; it cannot tell speech from game noise.
- `cutbridge_frame_stats {path,times[≤64],crop?,grid?}`: numbers per frame, in one
  FFmpeg call: `luma_mean` and `luma_spread` (0-255), `black_percent` (luma ≤ 16),
  `white_percent` (≥ 240), `saturation_percent` and `sharpness` (mean absolute
  Laplacian at 320x180: compare it only between frames measured the same way).
  `crop` is a fraction of the frame (`{x,y,width,height}` in 0..1), so it stays
  right when a source is replaced by a larger copy. Use it to compare a render
  with its source, to check that a grade does not crush shadows or clip
  highlights, and to reject dark (death or menu) frames. About 0.5 s per frame on
  4K H.264, mostly decoding.
  `grid: [columns, rows]` (such as `[5, 3]`) adds, for each cell, sharpness,
  contrast and motion to the next frame, averaged over `times`, and each cell's
  `shares` of the picture. `rows_total` shows where captions would cover detail.
  `densest_9x16_window` `{x, width, share}` is the vertical slice of a wide
  picture that holds most of it, ready to pass as `crop` with `y: 0` and
  `height: 1`. It measures detail, not subjects: a busy background can win over
  a calm face, so look at the crop before using it.
- `cutbridge_loudness {path,ranges?[≤50]}`: EBU R128 integrated loudness,
  loudness range and true peak of the first audio stream, for the file or per
  `[start, end)` range. `null` means silence (FFmpeg's -70 LUFS gate) or a range
  too short to measure. Use it to level game sound per clip before mixing.
- `cutbridge_master_audio {path,output,target_lufs?=-14,true_peak_max?=-1,overwrite?}`:
  writes a new file whose first audio stream meets the target, with the video
  copied (not re-encoded). Each pass applies gain and a limiter, encodes AAC and
  measures the encoded file, because AAC overshoots the limiter (measured on game
  sound: a -1 dB ceiling still read 0 dBTP after encoding). It starts with a
  ceiling 3 dB under `true_peak_max` and corrects gain and ceiling for up to four
  passes. Read `ok`, `problems`, `result` and `passes`. The source is never
  written; only the first audio stream is kept.
- `cutbridge_interpolate {path,output,factor?,overwrite?,codec?}`: frame generation. Writes a
  new file at `factor` x the frame rate (2, 3, 4 or 6: 60 fps becomes 120, 180, 240
  or 360) with RIFE on the graphics card; the audio is copied, the source is never
  written. A background job: poll `cutbridge_job_status` slowly (`progress` while it
  runs; about a second per source second at 2x, 3.4 s at 4x on an RTX 5070 Ti).
  Leave `factor` out to use the user's FRAME RATE choice from the panel
  (`cutbridge_status interpolation`: `off`, 2, 3, 4 or 6; Off or an offline/stale panel refuses). Run it on a
  finished and checked render, after `cutbridge_master_audio`, never on the project.
  It needs RIFE (see Setup below) and refuses before any work when it is missing,
  when disk space is short or when the frame rate is variable. The report names the
  `encoder` (a warning means the processor encoded) and the cuts it held across.
  Tell the user that most players and platforms cap playback at 60 fps, and that
  generated frames can smear fast motion, text and interface elements. `codec`
  is `auto` (HEVC first, smallest and best for the user's own screen), `h264`
  (a file more devices and chat apps can open; use it for anything to be shared;
  120 fps is the safest high rate) or `hevc`. The report warns when the result
  is HEVC above 60 fps or H.264 above 120 fps. Platform behaviour above 60 fps
  is not verified.
- `cutbridge_fx_preview {source,start,chain[≤8]{effect,level?,anchor_frame?,params?},frames?=15,step?,columns?,tile_width?,output?,beside?{path,start},audio?,roi?[≤4],variants?[2..4]}`:
  one strip of frames with in-house effects applied (GLSL shaders that FFmpeg runs
  on the graphics card), to judge an effect before anything touches the timeline.
  `output: clip` writes an H.264 clip of every frame instead (up to 600 frames,
  960 pixels wide at most, returned as a path), so the user can judge it in
  motion; `audio: true` adds the source's sound to the clip. `beside` puts
  another range next to the result: the source's own path and `start` for the
  untouched picture, or a reference the user allowed, matched by elapsed time.
  Without arguments it lists the effects with their parameters and levels. The
  source is only read; a shader that does not compile fails with its line. To
  write an effect, and for what the strip proves, read `docs/effects.md`. The
  reply's `exposure` compares each frame with the same frame without the effect
  and names the frame where it adds the most near-white pixels; a `warnings`
  entry means it washes the picture out (impact_bloom `medium` on a bright snowy
  sky: 56 % near-white against 0.7 %; `light` with threshold 0.85: 4.6 %).
  `checks.edges` reports black entering at an edge and `checks.outside_window`
  frames changed outside the effects' declared windows; `observations` gives
  flicker and, for each `roi` region (a crosshair, a kill feed), its SSIM
  against the source. Show the strip or clip to the user for acceptance.
  `variants` compares 2 to 4 settings `{level?, params?}` of the chain's last
  item in one image, one labelled row each, with the checks of each. Level `0`
  of `color_grade`, `film_grain` and `film_halation` leaves the picture as it
  is. A 3D LUT is a chain item: `{effect: "lut", params: {path: "...cube"}}`.
  Built-ins include `identity` for a baseline, `exposure_bump` for one- or
  two-frame hits and `vignette_soft` for corner shading. The user accepted
  `chroma_zoom`, `transform_blur` and `impact_bloom` from still strips.
  Their review in motion awaits the user's verdict. `film_halation`,
  `film_grain`, `color_grade` and the shake levels were accepted in motion. Use a
  baked effect when the picture must move, split its colours or change speed;
  keep VEGAS's own effects for what they do live (a flicker, a plain flash, a
  focus pull, a grade).
- `cutbridge_fx_bake {output_dir,bakes[≤32]{source,start,frames[≤3600],chain}}`:
  writes one new clip per range with the chain applied: video only, the source's
  size and frame rate, plus a receipt. `start` is in **source** seconds and snaps
  to a frame; for an event, source time = `offset` + (timeline time - event
  `start`) x `rate`. The reply lists each clip with `output`, `frames`,
  `duration`, `source.start` and `cache_hit`; it usually arrives in the call,
  otherwise poll `cutbridge_job_status`. The same request reuses its clip. A
  failure keeps the clips already written (`result.bakes`) and is not retried.
  Use a folder next to the montage for `output_dir` (its `fx` folder is created
  when missing), never the media cache, the CutBridge folder or a folder inside them. The source is never written. Place a baked clip (checked in
  VEGAS 2026-11-10) with
  `vegas_add_clips` on the video track above the source
  event (or use `insert_video_track` with `expected_revision` to insert a dedicated
  track at an exact index between a mask and the footage), at a frame-aligned timeline
  start and `duration`, with `include_audio: false`,
  leaving the source event and its sound in place.
- `cutbridge_frame_sheet {items[≤36]{path,time,crop?,label?},columns?,tile_width?,guides?,output?}`:
  one JPEG of chosen frames, from one or several files, each in a 16:9 cell
  (grey bars keep its shape) with its label (default: number, file, time). Use it
  for an audit board: the planned moment of each shot next to the render's, or a
  kill banner crop across clips. Labels are drawn as written, nothing interpreted.
  For 2 x 2 variants, pass four frames with `columns: 2`. `guides` draws lines at
  the thirds of each picture and a red veil over the share of each side you
  reserve (`top`, `right`, `bottom`, `left`, 0 to 0.5; `{}` for the thirds only),
  after its `crop`. Pass the PNG of a `vegas_snapshot` at time 0 to check
  framing and captions.
  Pass `output` (a new `.jpg`/`.jpeg` path whose parent exists) to save a copy
  outside the pruned cache.
- `cutbridge_detect {path,kind: scenes|silence|transients,start?,end?,threshold?,min_duration?}`:
  `scenes` lists scene changes (FFmpeg `scdet`; `threshold` 0-100, default 10;
  fast motion and flashes score too) and `short_shots`, shots of one or two
  frames between two changes, which in a render are usually cut mistakes.
  `silence` lists silences below `threshold` dBFS (default -50) lasting at least
  `min_duration` s (default 0.5). Times are absolute even with `start`.
  `transients` needs no constant tempo: `hits` in a low, a mid and a high band
  (kick, snare body, hi-hat) with a `strength` in percent of the band's
  strongest, kept from `threshold` (default 10). `strongest_db` gives that hit's
  level: a band 20 dB or more below the others mostly holds what leaks into it.
  A snare or a click is broadband, so it can be a hit in several bands. A quiet hit
  in the tail of a loud one can be missed. `changes` lists level steps of 3 dB
  or more and `sections` the spans between them, with the level of each band and
  a trend in dB per second: a rising trend then a jump in the low band reads
  like a build-up and a drop, but the names are yours, after listening. Up to 10
  minutes per call.
- `cutbridge_beat_grid {path,start?,end?,bpm_min?=70,bpm_max?=200,snap?[≤200],energy?=false}`:
  constant-tempo grid of music: `bpm`, `first_beat`, `beats`, `score` (mean onset
  strength on the beats, 0-1) against `baseline`, one score per third (a low
  third suggests a tempo change) and `alternatives` (half and double tempo). When
  every beat is equally strong, `half` scores about as high as `chosen`; a
  `double` close to `chosen` suggests the double tempo. `snap` puts times on the
  nearest beat (`offset` = time - beat). Request at most 30 minutes. The
  selected interval must contain at least 10 seconds of decoded audio.
  `start` and `end` report the part covered by the first audio stream in
  file seconds. A delayed soundtrack keeps its delay.
  Set `energy: true` to add two arrays from the same audio decode.
  - `bars` contains `{start, full_db, low_db}` for each complete four-beat
    group from `first_beat`. Times are file seconds. Levels are RMS dBFS
    (40–4000 Hz full, 40–160 Hz low), rounded to 0.1 dB and floored at
    −96 dBFS, including silence.
  - `shifts` contains `{start, full_delta_db, low_delta_db}` when either
    level changes by at least 6 dB from the previous bar. The threshold
    uses unrounded levels. Deltas are rounded separately to 0.1 dB. Positive values
    indicate a rise, negative a fall. `start` marks the new bar. The grid
    estimates beat phase only. Listen around each candidate before naming
    a section, since the first beat may fall mid-bar.
- `cutbridge_compare {path,time,reference,reference_time,search?=0.5}`: which
  frame of `path` within `search` s of `time` matches the decoded frame of
  `reference` closest to `reference_time` (SSIM at 480x270 in luma, every
  frame): `best_time`, `reference_observed_time`, `offset` (best_time - time),
  `best_ssim` and `margin` over the best frame two or more frames away. `weak`
  is true under 0.03: static or repetitive shots do not prove a match. Use it to
  check that a render shows the planned source moment, or to measure a
  slow-motion offset.
- `cutbridge_transcribe {path,model,language?=auto,start?,end?,max_len?=42,use_gpu?=true}`:
  speech to cues `{start, end, text}` in file seconds, with FFmpeg's `whisper`
  filter (whisper.cpp) and a ggml model file (`ggml-base.bin`, `ggml-small.bin`...)
  the user supplies. `max_len` limits the characters per cue (0 = whole
  segments). Cached like the other tools; a long file can take minutes.

Images and levels are cached in the folder `cutbridge_status` reports as
`cache_dir`, by file path, size, modification time and parameters (`cached: true` on
a hit; 512 MiB cap, least recently used removed first; only CutBridge's own
files are deleted). Calls run synchronously and block this MCP session until
FFmpeg returns: normally a second or a few, but `cutbridge_check_render` decodes
the whole file and can take minutes (pass `background: true` for long renders
and poll `cutbridge_job_status`). FFmpeg and FFprobe must be on PATH.

These are samples and measurements, not understanding. CutBridge does not
recognize highlights or emotions, or listen to music; its transcripts are
machine output to proofread. Do not
claim to have seen or understood content you did not open. Frames come from a
decoded-timestamp seek, never from the `fps` filter: on a 60 fps screen
recording that filter labelled frames about one second off.

Transcription needs a whisper.cpp model file that the user downloads and
chooses (CutBridge downloads none; ggml `base` is about 140 MB, `small` about
470 MB). Without one, use a transcript or an `.srt` the user supplies.

### Watching a passage

To follow a short movement, cut, or transition closely with its sound lined up:

1. Call `cutbridge_contact_sheet` on `[start, end)` with `fps` (for example `12`
   for 3 s per 36-tile sheet, or `6` for 6 s; omit `count`, keep `fps` at or
   below the file's frame rate).
2. While `next_start` is not `null`, call `cutbridge_contact_sheet` again with
   `start` set to `next_start` and the same `end` and `fps` to continue with no
   repeated or skipped frame.
3. Read `levels_db` alongside `times` and the tiles to locate audio hits or
   dropouts on the exact tile without a second tool call (when the file has no
   audio stream, `levels_db` is omitted and `notes` says so).
4. Pair with `cutbridge_transcribe` for spoken words and `cutbridge_detect`
   (`kind: scenes` for exact cut times and flash frames, `kind: silence` for
   pauses).

Limit: these sheets are samples at a chosen rate, not a viewing.

This version supports clips, audio, timing, fades, video settings, project save,
and render, plus:

- `vegas_set_audio`: track gain and volume envelope (range read from VEGAS,
  +6 dB maximum in VEGAS 23). `duck` lowers music under speech from cues.
- `vegas_batch`: up to 64 edits as one job and one undo entry; `dry_run` forecasts them.
- `vegas_ripple`: move everything after a point, or close a gap.
- `vegas_set_event_motion`: crop, zoom, pan and placement as source-pixel
  rectangles with keyframes. For a 1080x1920 project, a 16:9 clip is fitted with
  bars by default; a 608x1080 rectangle fills the frame; a rectangle larger
  than the source shrinks it (picture-in-picture).
- `vegas_set_event_speed`: slow motion or speed-up; edit the audio event too.
- Text and graphics: draw them with FFmpeg as full-frame transparent PNG
  stills (`color=c=black@0.0:s=WxH,format=rgba`, `-frames:v 1`) and add them
  with `vegas_add_clips` without `alpha`: VEGAS detects PNG alpha as
  `Straight` itself. Animate them in VEGAS: `fade_in`/`fade_out` on the event,
  and `vegas_set_event_motion` keyframes for a punch-in or slide. Overlapping
  lines need separate tracks. Avoid animated ProRes 4444 overlays: one worked,
  but seven full-frame clips with `alpha: "straight"` crashed VEGAS 23 twice
  right after import. PNG-in-MOV, QuickTime Animation and VP9 alpha do not open
  and leave a modal dialog; CutBridge refuses them before import when FFmpeg is
  available. Check colours on a render: straight alpha shifted a
  pure red towards orange in the ProRes test.

- `vegas_list_effects`, `vegas_add_effect`, `vegas_remove_effect`,
  `vegas_set_transition`: VEGAS video effects and transitions by exact name
  and preset. Start from presets; read parameter names from the `add_effect`
  reply, then animate them with keyframes (seconds from the event start). A
  transition between two shots needs them to overlap by its duration: lengthen
  the outgoing picture event, then put the transition on the incoming event's
  fade-in. Effects on a whole video track grade every shot at once.

Measured cautions: a region render that starts inside a shot sometimes came out
all black after effects were added, and a render from 0 did not; check every
render for black frames with `cutbridge_check_render`. Presets can be far stronger
than their names suggest (Vignette "Edges" darkened most of the frame). Look at
rendered frames before keeping an effect. For a video event effect, run
`vegas_preview_effect` with the candidates at one to three representative times
of the clip, then read `comparison.rows` in the completed `cutbridge_job_status`:
`strength` near 0 changes little, `identical` changed nothing visible. Open the
strongest and the chosen preview images before deciding; it keeps nothing in the
project. For track effects and transitions, use snapshots or a short render
under the current export approval setting. Heavy effects above 1080p cannot
be previewed with `vegas_preview_effect`.

No tool judges a finished montage. `cutbridge_quality_check` measures technical faults; look at frames with
`cutbridge_extract_frame` and leave the taste to the user.

## Sources

- [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
- [VEGAS 23 scripting and command-line launch](https://help.magix-hub.com/video/vegas/23/en/content/topics/11-autoscript/scripting_vegas.htm)
- [Creative Commons license conditions](https://creativecommons.org/share-your-work/use-remix/cc-licenses/)
- [Pixabay music and Content ID](https://pixabay.com/service/faq/)

## Setup: frame generation (RIFE)

`cutbridge_interpolate` runs RIFE, a separate program CutBridge does not install or
download. The user installs it once: unpack the Windows release of
`nihui/rife-ncnn-vulkan` (a folder with `rife-ncnn-vulkan.exe` and the model folders,
about 430 MB) and either set `CUTBRIDGE_RIFE` to the `.exe` (or its folder) or unpack
it under `<CutBridge>/work/tools/rife`. The tool looks there, then on `PATH`. It
uses the `rife-v4.6` model (`CUTBRIDGE_RIFE_MODEL` to change it) on GPU 0
(`CUTBRIDGE_RIFE_GPU`). `CUTBRIDGE_INTERPOLATION_ENCODER` forces one FFmpeg encoder
(`hevc_nvenc`, `h264_nvenc` or `libx264`); by default the first that works wins.
Ask the user before suggesting a download: it is their decision and their disk.
