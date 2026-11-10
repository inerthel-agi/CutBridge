# Changelog

## Unreleased

- Effects preview in motion (Python server only, no connector change):
  `cutbridge_fx_preview` takes `output: clip` (an H.264 clip of every frame,
  up to 600, returned as a path), `audio` (the source's sound in the clip),
  `beside` (another range next to the result, matched by elapsed time: the
  source itself or a reference) and `roi` (regions whose readability is
  measured). Every reply now has `checks` (black entering at the edges, frames
  changed outside the effects' declared windows) and `observations` (flicker,
  region SSIM); they report and refuse nothing. A strip asked without the new
  arguments is the same picture as in 0.8.0 (17 reference strips compared by
  decoded pixels). The media cache now also keeps `.mp4` clips. Checked with
  the real FFmpeg on synthetic files and on one OBS game recording (every frame
  of clips with `beside` matched to the source); not checked in VEGAS. The
  built-in effects' review in motion awaits the user's verdict.

## 0.8.0 (2026-11-10)

The server and the connector must both be 0.8.0. The connector's code is the
same as in 0.7.0; only its version changes, so install it again
(`scripts/Install-Vegas.ps1`, VEGAS closed) and restart the MCP connection so
the client sees the new tools. 56 tools.

- Inline wait (Python server only): a VEGAS tool
  called through the MCP server waits up to `--wait-default` seconds (20 by
  default, 0 to 50) and returns the job's reply with its `job_id` in the same
  call. `cutbridge_job_status` takes `wait_seconds` (0 to 50). `--call` and
  scripts keep the immediate receipt. Restart the MCP connection to get it.
  Checked in VEGAS on an empty project (21 calls, median 0.33 s each); a held
  render and an interrupted connector are covered by simulated tests only.

- Smaller replies and fewer refusals (Python server only), from a live test on
  new recordings: `cutbridge_list_media` returns pages (`limit` 100 by default,
  `offset`, `next_offset`, `total`) with each file's `modified` time and
  `sort: newest`; `cutbridge_audio_levels` returns the loudest windows and a
  min/max summary unless `series: true`; `cutbridge_check_render` takes
  `expect.allowed_black` for planned black and reports `unexpected_black`; a
  VEGAS tool waits within `--wait-default` for VEGAS's own operation (peaks
  after a large import) instead of being refused at once.
  Then: `cutbridge_check_render` takes `background: true` to run as a job;
  `cutbridge_fx_preview` reports `exposure` (the frame where the chain adds the
  most near-white pixels, with and without it) and warns when an effect washes
  the picture out; `cutbridge_list_media` takes `match` to filter names.
  Then fixes: `cutbridge_list_media` returns a `token` that a later page must
  pass with `next_offset`, so a listing that changed between pages is refused
  instead of silently skipping files, and `sort` refuses values other than
  `path` and `newest`; `expect.allowed_black` refuses a span whose `end` is not
  after its `start` (an inverted span multiplied the fragments);
  `unexpected_black` lists at most 200 fragments with
  `unexpected_black_total` and `unexpected_black_truncated`, while the problem
  counts all of them; a background render check that is lost is reported
  failed instead of raising an internal error; the wait for a busy VEGAS has a
  single deadline, with no wait under the submit locks and no request written
  after it.

- Effects engine, first part (Python server only): `cutbridge_fx_preview`
  renders a strip of frames with in-house effects, GLSL shaders that FFmpeg's
  `libplacebo` runs on the graphics card, and lists the effects when called
  without arguments. An effect is a folder (`effect.json`, `shader.hook`) in
  `work/effects` or among the built-in ones: `identity`, `chroma_zoom`
  (radial chromatic zoom), `transform_blur` (zoom, rotation, shift and shake
  with their motion blur and mirrored edges; punch, shake and whip levels) and
  `impact_bloom` (a burst of light on one frame). The three looks were accepted
  from still strips beside their references; they are not yet judged in motion.
  `cutbridge_fx_bake` writes one new clip per source range with the effects
  applied (H.264, video only, the source's size, rate and colour tags) and a
  receipt; the same request reuses its clip, the source is never written and no
  file is replaced. It runs as a background job that usually answers in the
  call. See `docs/effects.md`. Checked with the real FFmpeg on a game recording
  and a 4K render, and checked in VEGAS with connector 0.7.0: baked clips open
  without a dialog, show the source's frames and colours, render, and can be
  swapped and the swap undone (`docs/verification.md`).

## 0.7.0 (2026-10-23)

First published version since 0.5.0. It includes the connector 0.6.0 work,
which was installed and checked locally but never released. The tool list grows
from 29 to 54 tools. The server and the connector must both be 0.7.0: install
the connector again (`scripts/Install-Vegas.ps1`, VEGAS closed) and restart the
MCP connection so the client sees the new tools.

Verification status: everything below passes the Python suite and the offline
connector suites (`scripts/Test-Vegas.ps1`, simulated). Items marked
"checked in VEGAS" were also run in VEGAS Pro 23.0 build 302; details and
connector build hashes are in `docs/verification.md`. Subtitles and
transcription have not been run in VEGAS yet.

### Fixes found while editing a vertical 60 fps clip (connector, checked in VEGAS)

- `add_clips` and the other source-range checks accept a clip that overruns its
  source by up to half a millisecond. Times arrive in whole milliseconds, so
  2.567 s asked of a 2.566667 s stream, or 18 s of a 17.999917 s wav, was refused.
- `set_audio` with a video track index now names the audio tracks of the project
  ("the audio tracks are 10, 11"); track indices are absolute and video tracks
  count first.
- `render` fails when VEGAS reports Complete but the mp4/mov it wrote has no
  `moov` atom, instead of promoting an unreadable file to the output path. The
  "Default Template" of AVC (H.264) did this (measured 2026-10-23); those of
  Sony AVC/MVC and Video for Windows wrote audio only and XAVCS MainConcept's
  failed in a 1080x1920 60 fps project: run `cutbridge_check_render` on every
  render and prefer templates that name a size and a rate.

### Frame interpolation (new in 0.7.0)

- `cutbridge_interpolate {path,output,factor?,overwrite?,codec?}` writes a copy of a
  video at 2, 3, 4 or 6 times its frame rate (60 fps becomes 120, 180, 240 or
  360), generating the missing frames on the graphics card with RIFE
  (`rife-ncnn-vulkan`, Vulkan). It is a background job: poll
  `cutbridge_job_status`, which reports `progress` while it runs.
  - The audio is copied unchanged and the source is never written; the output
    appears only when complete.
  - The video is cut at its detected hard cuts into blocks (extracted,
    interpolated, encoded, deleted, one block on disk at a time). Two shots are
    never blended: frames RIFE invents across a cut inside a block are replaced
    by a hold of the last frame before the cut. A long shot without cuts is
    split too, so no block exceeds twice the planned size and the free-space
    check holds. Such a block also takes the next block's first frame, so the
    motion stays even across the split (measured with the real RIFE: no held
    frame at the seam).
  - The output file and the `completed` reply are published together, under
    the reply's lock: if another session already reported the job failed
    (deadline passed), the output is not published.
  - Output folders with an apostrophe (`O'Brien`) work.
  - Encoding tries `hevc_nvenc`, then `h264_nvenc`, then `libx264`; the report
    names the encoder used and warns when it was the processor. `codec` picks
    `h264` (High profile, opens on more devices and chat apps) or `hevc`; the
    report warns about HEVC above 60 fps and H.264 above 120 fps.
  - Measured on an RTX 5070 Ti: a 90 s, 1080p, 59.94 fps edit at 4x took 5 min
    9 s, about 12 times faster than FFmpeg's `minterpolate` on the processor.
- RIFE is not bundled and never downloaded by CutBridge. Set `CUTBRIDGE_RIFE` to
  `rife-ncnn-vulkan.exe` (or its folder), or unpack it under `work/tools/rife`.
  The tool refuses before any work when it is missing, when the free disk space
  is short, or when the video has a variable frame rate.
- The panel (VEGAS window) has a **FRAME RATE** bar: Off, 2x, 3x, 4x or 6x. It
  is the user's choice, set only in the panel and published in the heartbeat as
  `interpolation` (`off` or the multiplier; `cutbridge_status` copies it). With
  `factor` omitted, `cutbridge_interpolate` uses it and refuses when it is Off;
  an explicit `factor` overrides it. Off at every VEGAS start.
- Generated frames are estimates of motion, not footage: check fast motion,
  text and interface elements. Most players and platforms cap playback at 60
  fps; the result is for screens and players that keep the rate.

### Subtitles and transcription (new in 0.7.0, not yet checked in VEGAS)

- `vegas_add_subtitles` burns subtitles into the picture in one job and one
  undo entry: one Titles & Text event per cue, at most 500 cues per call.
  - Input: `cues` `{start, end, text}` or `srt_path` (an `.srt` file up to
    2 MiB; `<i>`-style tags and `{\an8}` overrides are removed, blocks without
    text are skipped, a bad timing line is refused).
  - `shift` moves cue times onto the timeline; `within` cuts cues to a span and
    drops those outside it (one call per clip of a jump-cut edit).
  - `style`: `clean` (white Arial), `bold` (yellow Arial Black), `minimal`
    (Segoe UI); `font` and `size` override it. `position`: `bottom`, `center`,
    `top`. Extra Titles & Text `parameters` as in `vegas_add_generated`.
  - `words_per_cue` splits each cue into groups of words timed by their length;
    `max_line_chars` (default 42, 0 = off) wraps long cues on centred lines.
  - Overlapping cues are shortened to end where the next one starts; the
    receipt's `warnings` counts them.
  - By default the cues go on a new "CutBridge Subtitles" video track at the
    top, so they draw over the footage. `video_track` uses an existing track
    instead and is refused before any change when one of its events overlaps a
    cue. A failure removes the events and the track the job added.
  - Refused while VEGAS's "Close media files when not the active application"
    preference is on, like `vegas_add_generated`.
- `cutbridge_transcribe` turns speech into cues `{start, end, text}` (file
  seconds) with FFmpeg's `whisper` filter (whisper.cpp). It needs a ggml model
  file supplied by the user: CutBridge downloads none. Options: `language`
  (`auto` or a code such as `fr`), `start`, `end`, `max_len` (characters per
  cue), `use_gpu`. Results are cached; the model's size and date are part of the
  cache key.
- New connector action `add_subtitles`; `Protocol.Version` and
  `EXPECTED_CONNECTOR` are 0.7.0.
- `docs/agent-usage.md` has a "Vlog montage" recipe: questions to ask first
  (tone, length, format, music, subtitle style), silence detection for jump
  cuts, music ducking, subtitles per clip, checks before and after the render.

### New editing tools

- `vegas_new_project` and `vegas_open_project`: replace the open project without
  a dialog. Both refuse unsaved changes unless `discard_changes` is true (only
  when the user asked). `open_project` reads the file first and refuses it when
  media is missing, because VEGAS would stop on its missing-media dialog.
  Checked in VEGAS.
- `vegas_merge_project`: rebuilds another `.veg`'s events after the end of the
  open project, on matching tracks (takes, fades, rate, pan/crop, effects with
  parameters, generated media, groups). The source is only read and is refused
  as a save target. Checked in VEGAS (two projects, one Ctrl+Z removes a merge).
- `vegas_set_markers`: markers, regions, tempo and beats per measure.
- `vegas_add_generated`: VEGAS's own titles (Titles & Text, written as RTF) and
  solid colours, styled with OFX parameters. Checked in VEGAS.
- `vegas_set_effect`: change the preset or parameters of an effect already in a
  chain. Effects, `add_effect` and `remove_effect` also accept audio events and
  audio tracks (presets only).
- `vegas_replace_media`: put another file under events as a new take; VEGAS
  rescales the pan/crop box to the new size. Checked in VEGAS.
- `vegas_set_event_velocity`: speed ramps (-1 to 10), refused and undone when
  the ramp would read past the source. Checked in VEGAS.
- `vegas_set_track_motion`: picture in picture and blend modes on a video track.
  Checked in VEGAS.
- `vegas_add_adjustment_track`: a track whose effects grade every track below.
  Checked in VEGAS.
- `vegas_set_captions`: closed captions as command markers (CEA-608 or Windows
  Media); not drawn in the picture. Checked in VEGAS.
- `vegas_generate_proxies`: preview proxies for files already in the project.
- `vegas_edit_event` gains fade curves, `resample_mode` (for example `disable`
  against ghost frames on slowed footage), audio `gain_db` (attenuation only:
  VEGAS refuses a positive event gain) and `normalize`.
- `vegas_set_project` gains `render_quality`.
- `vegas_set_event_speed` gains `include_group` so the clip's sound follows in
  the same undo entry.

### New inspection and analysis tools

- `vegas_snapshot`: timeline frames as PNG files without a render. Checked in
  VEGAS.
- `vegas_preflight`: read-only checks before a render (black gaps, offline
  media, events past their source, transitions without overlap, blended frames,
  pan/crop boxes sized for another source, heavy effects, the close-media
  preference). Checked in VEGAS.
- `vegas_preview_effect`: try presets of an effect on one event and compare them
  (SSIM, luma, saturation, sharpness) without keeping anything or leaving an
  undo entry. Checked in VEGAS.
- `cutbridge_frame_stats`, `cutbridge_loudness` and `cutbridge_master_audio`
  (loudness target with a true-peak ceiling, measured after AAC encoding).
- `cutbridge_frame_sheet`, `cutbridge_detect` (scene changes, flash frames,
  silences), `cutbridge_beat_grid` (standard-library port of the montage beat
  grid script) and `cutbridge_compare` (which frame matches a reference).
- `cutbridge_check_render` gains `expect`: loudness range, true peak, planned
  cuts and per-frame luma checks.
- `cutbridge_list_media` gains `projects: true` to list `.veg` files.

### Render safety and export approval

- Export approval (default each time VEGAS starts): a render an agent asks for
  waits in the CutBridge panel with what it will write (file, resolution,
  encoder, bitrate level, estimated size, free space, preflight summary) until
  the user presses Export or Refuse. Only the user can switch to Auto export.
  Checked in VEGAS (export, refuse, agent cancel).
- Encoder preference (GPU or CPU) in the panel, published as
  `encoder_preference`; a template that does not match adds a warning.
- Renders are written to a temporary `.partial` file and moved onto the output
  only when VEGAS reports them complete and not empty. A cancelled or failed
  render leaves an existing file untouched; a file created at the output path
  during the render is not replaced without `overwrite`. A 0-byte "Complete"
  render (seen with MAGIX HEVC) now fails the job. Checked in VEGAS.
- `vegas_cancel_render` presses Cancel in the VEGAS main window from the UI
  thread, with a bounded fallback from the render thread. Checked in VEGAS with
  the timer active; not with the timer starved.
- Denoise, AI Dehaze and Motion Blur are refused above 1080p unless
  `allow_heavy` is true (they stalled renders).
- Render receipts warn when the template's frame rate or size differs from the
  project, or when sources are faster than the render.

### Panel (VEGAS window)

- New glass design (opaque header when Windows transparency effects are off),
  EXPORT bar, job track that counts declined renders apart from failures, and
  agent sessions with their declared model.
- **Keep media open** turns off VEGAS's "Close media files when not the active
  application" and keeps it off across restarts. With that preference on, media
  went offline and one title froze VEGAS, so `add_generated`, `add_subtitles`,
  `snapshot` and `preview_effect` are refused while it is on.

### Reliability and protocol

- The heartbeat publishes the actions the connector supports; the server refuses
  an action the installed build lacks before queueing it.
- The timeline revision covers effect parameter values, track motion, captions,
  markers, envelopes and generator settings, so a stale command is refused.
- `vegas_undo_last` reads and awaits nothing after `Project.Undo()` (it froze
  VEGAS with a Video FX window open) and is refused after any later change VEGAS
  reports. Its reply has `restored: null`: compare `get_project` with
  `expected_revision`. A failed mutation that changed nothing leaves no empty
  undo entry. Checked in VEGAS.
- An expired queued request is settled only when it is proven never claimed;
  download replies are stored under a lock across processes.
- Requests are refused while VEGAS runs its own render or operation.
- The media cache is shared safely between processes and stays inside
  `CUTBRIDGE_OUTPUT_ROOT` when that is set; old snapshot and preview images are
  pruned.

### Install, scripts and security

- `scripts/Install-Vegas.ps1` warns when another account can modify the mailbox,
  the VEGAS extension folder or the project folder. `SECURITY.md` explains how
  to make them private with `icacls`.
- `scripts/Start-Vegas.ps1` no longer counts a heartbeat written before the
  launch as fresh.
- `scripts/check-publication.py` skips Python virtual environments.
- The MCP server instructions mention export approval and the encoder
  preference.

### Compatibility

- Connector and server must be 0.7.0. Mutations, saves and renders are refused
  with a connector older than 0.5.0; an action the connector lacks is refused
  before queueing.
- `vegas_undo_last` replies `restored: null` instead of `true`.
- The tool list is about 52 kB (27 kB in 0.5.0).

### Known limits

- Subtitles: the new track's position at index 0, the direction of the
  Titles & Text `Location` y axis (`bottom` assumes y 0.15) and the outline and
  shadow parameter names are not checked in VEGAS yet. No karaoke-style
  highlight of the spoken word.
- Transcription is machine output: proofread names, slang and numbers. It has
  not run with a real model on the test machine.
- Not checked in VEGAS: the Acrylic header with transparency effects on, high
  contrast, 125 and 150 % scaling, render cancel with a starved timer.

## 0.5.0 (2026-10-05)

Initial release.
