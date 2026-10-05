# Editing with CutBridge

These instructions apply to Codex, Claude Code, and Gemini CLI. CutBridge
provides editor tools; the agent remains responsible for interpreting the brief
and planning the montage. It does not import models or store API keys.
If you actually know your current model identity, call `cutbridge_report_session`
to label the session. Update after a model switch; clear with `model: ""` when
unknown. Never guess a model from an application name or subscription.

## Workflow

1. Interpret the user's brief. Use the supplied files first. Ask for a source
   folder, output location, format, duration, or style only when those decisions
   cannot be inferred from the brief and inputs.
2. Call `cutbridge_status`. If offline, ask the user to open VEGAS and
   `Tools > Extensions > CutBridge`. Do not queue edits into an offline editor.
   If `server.restart_needed` is true, your tool list is outdated: ask the user
   to restart the CutBridge MCP connection. Report a `version_mismatch`.
3. Call `cutbridge_list_media`, then `vegas_probe_media` to obtain actual source
   durations. Call `vegas_get_project` before editing an existing timeline.
   Inspection is paged (500 events per call): while `next_offset` is not null,
   call again with that `offset` and the `revision` you received as
   `expected_revision`. Filter with `track_indices` and `start`/`end` for large
   projects. Never infer missing events. Media probes may add references to the
   media pool, but no events.
4. Plan cuts, audio tracks, fades, and the output format. Use `vegas_set_project`
   if the brief specifies resolution or frame rate. Do not erase existing work.
5. Call `vegas_add_clips` with absolute source paths and explicit timeline start,
   duration, and source offset for each clip. Audio-only clips use the audio
   track index. Each tool submits a job; poll `cutbridge_job_status` until its
   state is `completed` or `failed` before submitting the next editor operation.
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
7. Save to a new absolute `.veg` path with `vegas_save_project`. Set `overwrite`
   only when the user requested replacement. Keep original media files.
8. Call `vegas_list_renderers` and use its exact renderer and template strings
   with `vegas_render`. Match the template to the project size and frame rate,
   and set the project frame rate to the sources first (a new VEGAS project is
   29.97 fps; a 60 fps capture needs 59.94). Templates ending in `(NVENC)`
   encode on an NVIDIA GPU and are much faster than the CPU ones. Read the
   receipt's `warnings`. To stop a render, call `vegas_cancel_render` with its
   job ID, then poll the job. Poll the job to completion.
9. Run `cutbridge_check_render` on the output: black intervals, loudness and
   true peak, decoded duration, decode errors, size and frame rate. Call a render
   clean only when `ok` is true and there are no black intervals. Report those
   measurements, not a viewing you did not do. It decodes the whole file, so a
   long render can take minutes and may exceed a short client tool timeout.

Never describe an enqueued operation as a completed montage. Read the `state`
of `cutbridge_status`: `rendering` and `uncertain` are not failures, so poll the
job rather than re-submitting it; `interrupted` (also `connector_state:
interrupted` in a non-terminal job reply) means stop polling: the job has unknown
effects.
After failure or interruption, read the project and compare its `revision` with
the failed job's `revision_before` and `revision_after`. Partial changes may
remain. Do not retry a mutation automatically.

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

## What the agent can and cannot observe

CutBridge lists files and probes media metadata. It also measures media with
FFmpeg, as plain tools that do not use the VEGAS queue:

- `cutbridge_media_info`: ffprobe metadata (duration, streams, real frame rate,
  `variable_rate`). Use it instead of trusting a filename.
- `cutbridge_extract_frame {path,time,width?,format?}`: one still. Returns its
  path, the observed frame time and, when the image is 1 MiB or smaller, an
  image block. Frames are temporary cache files: copy one before using it as a
  clip. The tool itself looks at nothing.
- `cutbridge_contact_sheet {path,start?,end?,count?,columns?,tile_width?}`: up
  to 36 evenly spaced frames in one JPEG with burned timecodes, plus the
  observed `times` in reading order. Each tile is one seek, so long files are
  fast. Unused cells are grey; across a gap in the file tile times repeat and
  `repeated_tiles` says so. Start with a coarse sheet of the whole file, then a
  finer one on the range that matters.
- `cutbridge_audio_levels {path,start?,end?,window?,audio_stream?}`: RMS dBFS
  per window (`time` is the window start; the window is chosen automatically and
  returned) and the eight loudest windows. `audio_stream` is the audio rank
  (default 0); the reply says how many audio streams exist. It shows where sound
  peaks or drops out; it cannot tell speech from game noise.

Images and levels are cached in the `media-cache` folder next to the mailbox
folder, by file path, size, modification time and parameters (`cached: true` on
a hit; 512 MiB cap, least recently used removed first; only CutBridge's own
files are deleted). Calls run synchronously and block this MCP session until
FFmpeg returns: normally a second or a few, but `cutbridge_check_render` decodes
the whole file and can take minutes. FFmpeg and FFprobe must be on PATH.

These are samples and measurements, not understanding. CutBridge does not
recognize highlights or emotions, transcribe speech, or listen to music. Do not
claim to have seen or understood content you did not open. Frames come from a
decoded-timestamp seek, never from the `fps` filter: on a 60 fps screen
recording that filter labelled frames about one second off.

Transcription is not available. FFmpeg 8.1 here has a `whisper` filter, but no
whisper.cpp model file was found in the usual folders (a full disk search did
not finish) and none was downloaded. Enabling
it needs a user decision to download a model (for example a ggml `base` or
`small` file, from 140 MB to 470 MB) and then
`ffmpeg -i media -vn -af "whisper=model=<file>:language=fr:format=srt:destination=out.srt" -f null -`.
Until then, use a transcript the user supplies.

This version supports clips, audio, timing, fades, video settings, project save,
and render, plus:

- `vegas_set_audio`: track gain and volume envelope (range read from VEGAS,
  +6 dB maximum in VEGAS 23). Use it to duck music under game sound or voice.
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
rendered frames before keeping an effect.

It does not expose VEGAS text generators, subtitles, or a finished-montage
quality assessment. Check each result on a rendered file with
`cutbridge_extract_frame` and `cutbridge_audio_levels`.

## Sources

- [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
- [VEGAS 23 scripting and command-line launch](https://help.magix-hub.com/video/vegas/23/en/content/topics/11-autoscript/scripting_vegas.htm)
- [Creative Commons license conditions](https://creativecommons.org/share-your-work/use-remix/cc-licenses/)
- [Pixabay music and Content ID](https://pixabay.com/service/faq/)
