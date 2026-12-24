# Changelog

## 1.5.0 (2026-12-24)

To update the VEGAS connector, close VEGAS, run `scripts/Install-Vegas.ps1`
and restart the CutBridge MCP connection. The server expects connector 1.5.0.
With connector 1.4.0 the 1.4.0 tools keep working, but nothing in VEGAS checks a
protected range: as long as one is recorded, CutBridge refuses every edit, because
that connector does not say which project is open. Release the ranges or update.
Workspaces, memory and caches of 1.4.0 open unchanged. A 1.4.0 client reads the
new documents as unknown types and does not change them.

- Fifteen editorial tools take an `action` and a `request`: brief, project
  context, media index, search, highlights, story, edit plan, music map, reframe,
  variants, revision comparison, protection, repair, references and assets. `help`
  and `--describe TOOL.action` give the exact fields of each action. See
  `docs/editorial-tools.md`.
- The media index keeps what was measured of each source in a local SQLite file
  (shots, motion, sound, transcripts) and measures only what changed. Search
  results name their evidence and what was not looked at. Audio-only files
  receive sound suggestions. Viewed labels require an original cached frame,
  sheet or clip covering the requested interval.
- An edit plan is a stored document on exact project frames. It compiles to
  batches of at most 64 steps, each one forecast, authorized, run once and read
  back. An interrupted caller finds its job again; a finished batch is never sent
  twice. After a manual change, inspect the timeline and use `after_change`
  for a fresh preview. Reopening a project requires a new plan for the
  remaining edits.
- Preview and apply verify recorded source digests up to a combined 1 GiB,
  smallest files first. The remaining files use size and modification time.
  A changed protection binding invalidates the preview.
- Ranges of a project can be protected: whole, or their timing, picture, sound or
  content. The connector checks every edit against them before and after it runs,
  whichever client sends it, and undoes one that reached a range the forecast had
  missed. An exception names the exact steps and serves once.
- An edit of a project with protected ranges must carry `project_token` and
  `expected_revision`, also from an older client.
- Corrections start from the findings of an audit: holes, missing transition
  overlaps, sound clicks, levels, music over speech, titles outside the safe zone.
  Preview a proposed fix before applying it. Check the result on a new export.
- Two versions of a project are compared by what changed: moves, trims, fades,
  levels, effects, titles, transitions. The comparison names what it could not
  compare.
- The CutBridge window opens on the edit: Home, Media, Brief, Timeline, Checks and
  History, with the pending questions below. Answers given there reach the agent as
  the person's own. **Technical details** shows the original records. Export
  preferences and connected assistants moved to **Settings**. See
  [the editing window guide](docs/editing-window.md). The animated sky pauses
  in the background. Windows animation preferences control motion.
- `vegas_get_project` with `detail` also reports locks, groups, fade curves,
  resampling, event gain, generator and effect fingerprints, and the table file of
  a LUT effect.
- Export and Refuse answer only after the request has been on screen for two quiet
  seconds. A click meant for a button that the request had just moved could approve
  an export.
- `Start-Vegas.ps1` opens the window without a VEGAS command line, so Steam no
  longer asks for a confirmation at each start.
- A render that replaces its side files (subtitles, peaks) keeps the old ones when
  the replacement fails.

## 1.4.0 (2026-12-23)

To update the VEGAS connector, close VEGAS, run `scripts/Install-Vegas.ps1`
and restart the CutBridge MCP connection. The server expects connector 1.4.0.
With connector 1.3.1, a dry run and `event_ids` are refused before anything
is queued. A summary request falls back to a full project read.

- `vegas_batch` accepts `dry_run: true` for all 20 step types. The forecast
  runs on a copy of the timeline and preserves undo history. It reports
  moves, gaps, overlaps, blocked steps and anything it cannot verify.
  Pass the returned `preview_id` when applying the batch to check the
  project, revision, steps and media metadata again.
- `cutbridge_quality_check` audits a finished render in one call: delivery,
  picture, sound, sync and cuts, with a verdict, the checks that were not made and
  findings placed by frame. With the preflight and render jobs, findings also
  give the project time. A direction workspace keeps the audits; reading one
  back decodes nothing.
- The local HTML report groups findings by domain, lists checks still due
  and includes frames on request. It flags changed content even when the
  file size and modification time match an earlier audit.
- From the command line: `--list-tools` and `--describe` read the tool
  catalog offline, `--summary` prints a compact reply, and `--return-on-approval`
  stops waiting when a render needs the user.
- `vegas_get_project` accepts `summary: true` (tracks without events) and
  `event_ids`. Receipts of `vegas_preflight` and `vegas_render` name their
  renderer and project rate, and a render names the size and date of its file.
- `vegas_batch` redraws VEGAS once instead of after each step: 64 steps on
  1,536 events took 0.4 s instead of 5.5 s.
- With `--wait`, a job's reply keeps its `job_id` and the warnings of its receipt.
  Queue and summary messages direct callers to the original job for details.
- Quality and render checks distinguish files with identical sizes and timestamps by SHA-256.
  Concurrent saves of an identical audit share one record. Requested stem checks on silent video
  without an audio stream report missing coverage.
- Previewed batches recheck the size and modification time of imported media after waiting
  for VEGAS and again in the connector before editing.
- `Install-Vegas.ps1` preserves the newest connector backup even when
  `work` already contains five backups with legacy names.

## 1.3.1 (2026-12-23)

Close VEGAS, run `scripts/Install-Vegas.ps1` and restart the CutBridge MCP
connection to use the updated connector and render checks.

- Cross-drive archiving uses unique staging names and checks the entire
  report tree before removing the source. Unreadable subfolders abort the move.
  Running `--storage --folder` on the archive root lists partial reports and
  sketches under each workspace. They stay on disk even with `--clean`.
- Ripple refuses to merge points with different levels or curves in one envelope.
- Render checks warn when audio and video end more than 40 ms apart and
  fail above 100 ms. Set `expect.max_av_end_delta_seconds` to replace both
  defaults with one limit and require both endpoints.
- Ducking refuses speech entirely outside the project. The result reports
  `duck_intervals_applied` after trimming, including in batch steps.

## 1.3.0 (2026-12-22)

To update the VEGAS connector, close VEGAS, run `scripts/Install-Vegas.ps1`
and restart the CutBridge MCP connection. The server expects connector 1.3.0.
An older connector keeps working for every existing tool; `vegas_batch` and
`vegas_ripple` are refused before anything is queued.

- `vegas_batch` runs up to 64 edits as one job and one undo entry. A step can
  name an event that an earlier step made (`"$0.1"`). When a step fails, VEGAS
  undoes the whole batch.
- `vegas_ripple` moves everything after a point or closes an empty gap, with
  markers, regions and track envelopes. It refuses to part grouped events.
- `vegas_set_audio` accepts `duck`: speech cues become a volume envelope with
  attack, hold and release, cut at the end of the project.
- The project `revision` now also changes with keyframe interpolation and
  smoothness and with every track envelope.
- Three built-in effects: `film_halation`, `film_grain` and `color_grade`, each
  with a level `0` that leaves the picture unchanged. `transform_blur` gains the
  levels `shake_light` and `shake_strong`.
- An effect chain can hold a 3D LUT: `{effect: "lut", params: {path}}` with a
  `.cube` file. Its content is part of the bake's key, so an edited LUT bakes a
  new clip.
- `cutbridge_fx_preview` accepts `variants`: 2 to 4 settings of an effect in one
  labelled image, with the checks of each.
- `cutbridge_profile` with `picture: true` decodes the video once instead of
  twice when nothing is cached, and reports `integrated_lufs`.
- `cutbridge_detect` `kind: transients` lists low, mid and high hits at any
  tempo, level changes and the spans between them.
- `cutbridge_frame_stats` accepts `grid`: detail, contrast and motion per cell,
  and the 9:16 window that holds most of them.
- `cutbridge_direction` has look kits (`kit`): target palette, rhythm, loudness,
  subtitles, safe zones and effect chains. An intention adopts a kit, and
  `verify` reports the differences with its profiles and bakes.
- An intention can say which `always` feedback cases it follows or sets aside.
  `verify` lists the ones it does not name. `cutbridge_memory` `list` filters by
  `applies_to` and `keywords`.
- The HTML report shows shots, loudness and motion on one time axis, compared
  pairs side by side, and links each finding to its evidence. Each profile names
  the file it measured.
- `python -m cutbridge --storage --folder` audits a project folder. `--archive`
  plans the move of old reports and discarded sketches; it moves them only with
  `--apply` and deletes nothing.
- A refused call no longer leaves an empty project folder behind, and a cropped
  difference map keeps its shape.

## 1.2.0 (2026-12-22)

To update the VEGAS connector, close VEGAS, run `scripts/Install-Vegas.ps1`
and restart the CutBridge MCP connection. The server expects connector 1.2.0.

- Tools refuse to write inside the CutBridge folder: saves, renders,
  downloads, interpolated or mastered copies, saved sheets, bakes and VEGAS
  proxies. To keep working on projects saved there, set
  `CUTBRIDGE_OUTPUT_ROOT` to the subfolder that holds them.
- With the default mailbox, the media cache moves out of the CutBridge
  folder to `CutBridge\cache` in your profile. Set `CUTBRIDGE_CACHE_DIR` to
  choose another folder. `cutbridge_status` reports it as `cache_dir`. The
  old `work/media-cache` stays in place, unused: a project may still show one
  of its snapshots.
- `vegas_add_clips` and `vegas_replace_media` refuse files of the media cache.
  CutBridge deletes them over time, which would leave the project with
  missing media.
- Set `energy: true` on `cutbridge_beat_grid` to measure low-band and
  full-band RMS levels for each complete four-beat group. `bars` starts
  at the first detected beat. `shifts` flags changes of at least 6 dB in
  either band before rounding. Both use the same audio decode. Omit
  `energy` to keep the existing response fields.
- Beat times now account for delayed audio. Grid coverage ends with the
  decoded sound even when the video continues. A range with less than
  10 seconds of audio returns a clear error. Profiles still report cuts
  and loudness when the audio is too short for a beat grid.
- CutBridge recomputes cached profiles and evidence scores on first use
  to avoid reusing incorrect beat coverage.
- `cutbridge_evidence` clips accept `beside: {path, start_frame}` for
  side-by-side review. Each side shows its own frame number at the same
  elapsed time. Only the left file supplies audio.
- Set `speed` to `0.25` or `0.5` to slow every primary frame for cut and
  flash inspection. Omit `fps` and leave audio off. Existing clip cache
  keys still work without the new options.
- The [editing guides](docs/editing/ROUTER.md) cover music sections across
  genres, exposure flashes and vignette shading. Gate 3 requires a
  chronological watch log with frame-specific observations and separate
  muted and sound passes on key sequences.
- Tools create a missing `sources`, `fx`, `sketches` or `exports` folder in
  an existing project folder.
- The live check scripts write to `CutBridge\checks` in your profile instead
  of `work/`.
- CutBridge deletes media cache files unused for 30 days. Set
  `CUTBRIDGE_CACHE_DAYS` to change that, or `0` to keep them until the size
  limit. The cache is now also cleaned before each snapshot, along with every
  temporary file a crash left in it.
- `python -m cutbridge --storage` prints what CutBridge keeps on disk. Add
  `--folder` to list temporary files left next to your outputs, and `--clean`
  to delete those older than a day.
- `cutbridge_direction` `verify` lists the sketches of discarded proposals in
  `coherence.discarded_sketches`.
- `cutbridge_evidence` `cuts` rows give the mean luma of each frame and the
  luma and picture difference across the cut. Add `music` for the offset to
  the nearest beat.
- `cutbridge_direction` `verify` reports in `coherence.cases` whether each
  value declared as the user's names a case that the memory still holds.
- `cutbridge_profile` accepts `picture: true` to measure motion, light and
  saturation every 0.5 s, the average shot length and the palette of a
  reference or a render. `cutbridge_evidence` `score` draws the motion line
  with the same option.
- `cutbridge_evidence` `scopes` draws the waveform, vectorscope and RGB parade
  of up to four frames. `diff` puts two frames beside a map of their
  differences with SSIM and PSNR.
- `cutbridge_direction` `report` writes a local HTML page of a workspace with
  copies of the pictures and clips you pass, for a person to review. It runs
  no script and loads nothing from a network.
- `cutbridge_frame_sheet` accepts `guides`: lines at the thirds and the share
  of each side you reserve for a platform's buttons and captions.

## 1.1.0 (2026-12-20)

To update the VEGAS connector, close VEGAS, run `scripts/Install-Vegas.ps1`
and restart the CutBridge MCP connection. The server expects connector 1.1.0.

- `cutbridge_evidence` clips accept an optional integer `fps` from 1 to 30,
  up to the source rate. At 10 fps, 600 output frames cover 60 seconds.
  The labels show source frame numbers and audio keeps its timing. Omit
  `fps` for frame-by-frame review and the existing cache keys.
- Two built-in shaders add a one- or two-frame exposure flash
  (`exposure_bump`) and gradual corner shading (`vignette_soft`).
- The [editing guides](docs/editing/ROUTER.md) cover vlogs, vertical shorts,
  gaming highlights and narrative edits. The MCP instructions point agents
  to the relevant review and delivery checks.
- `vegas_preflight` now describes `blended_frames` as a risk. For events
  that inherit the project setting, it recommends checking Project Properties
  or a short render. Muted events and hidden tracks skip this warning.
- The publication check skips the `.git` pointer file in linked worktrees.
  The Windows Antigravity registration test accepts short and long paths
  to the same entry point.

## 1.0.0 (2026-12-06)

The server and the connector must both be 1.0.0: install the connector again
(`scripts/Install-Vegas.ps1`, VEGAS closed) and restart the MCP connection.

- Changed: the CutBridge window is redesigned. A band across the top takes the
  state's colour and says the state in large type: green Ready, blue while a
  command runs (during a render the band fills as the progress bar), amber
  when the next move is yours (a render waiting for approval, or a dialog
  open in VEGAS, named in the band), grey Stopped, red when it could not
  start. Under the state, a rail links the connected agent to the open
  project: solid when work can pass, dashed with no agent, cut when stopped.
  The render approval (file, four facts, Export and Refuse) now sits in the
  band. Below, jobs and the activity log are on the left, the render settings
  and the agents on the right. Auto export, the encoder and the frame rate
  are labelled choices; Keep media open is a switch. A log line too long for
  its column is shown in full in its tooltip. The window also says when VEGAS
  is busy with its own render or operation. The glass (Acrylic) header is
  gone; high contrast still uses the system colours. Checked in the design
  preview build; in VEGAS only the idle window was seen (by the user), not a
  render, an approval or an open dialog.
- Fixed: on a dense timeline every VEGAS command froze VEGAS for seconds
  (about 4 ms per event: 19 s at 5000 events) while the connector computed the
  timeline revision. `Take.Media` and `Take.MediaPath` cost about 1.4 ms per
  call in VEGAS 23 and the revision made three such calls per event. It now
  reads a take's media only for a generated take (its generator settings are
  still read every time) and keeps each event's media path while the take is
  unchanged and VEGAS reports no media pool change. The revision covers the
  same data as before.
- Fixed: `vegas_render` with `overwrite=true` onto a read-only file rendered in
  full, then failed to replace the file and left the finished render beside it
  as a `.partial` file. `vegas_render` and `vegas_save_project` now refuse a
  read-only target before any job is queued; the connector refuses it too,
  for a request that did not come through the Python server.
- Fixed: while VEGAS waited on its Missing Media dialog, `cutbridge_status`
  said `rendering` at 100 % (the title bar keeps "100% - Untitled") and
  `modal_dialogs` was empty, because VEGAS 23 shows that dialog as a WPF
  window, not a Win32 `#32770` one. The connector and the stale-heartbeat
  probe now also list an enabled, titled WPF window while the VEGAS main
  window is disabled (the render progress window is left out); a percent in
  the title with a dialog open is reported as `busy` (`vegas_operation`), and
  a submission is refused at once with the dialog's name instead of waiting.
- Changed: the failed reply of a read over 1 MiB now says that
  `get_project detail=false` leaves out markers, regions and captions, which
  are not paged (a smaller `limit` cannot shrink them).
- Fixed: `cutbridge_profile` and `cutbridge_evidence` read the beats of a sound
  that starts after its file's start (the file's own sound or a supplied
  `music`) from the file's second 0: a late sound was cut short or read before
  it existed, its beats were placed early and `covered` claimed seconds without
  sound. The beat grid is now read where the sound lies, and the 10 s minimum
  counts the sound, not the container. Profiles and evidence scores cached
  before are measured again.
- Fixed: effects previews, `beside` ranges, bakes and interpolation blocks of a
  file whose start is not 0 (every stream starting after 0, as in some Matroska
  files) showed frames later than their `start_frame` (15 frames at 30 fps for
  a 0.5 s start): the seek added the file's absolute start time, while FFmpeg
  counts a seek from the file's start. All seeks now use one formula
  (`profiles.seek`). **Bakes made before this fix from such files show the
  wrong frames: bake them again.** They get a new name; the old clips are not
  deleted. Bakes of files that start at 0 keep their names.
- Fixed, for a picture that starts after its sound: interpolation counted cuts
  from the file's start instead of the first frame (a cut at frame 60 was held
  at frame 75) and moved the sound against the picture by the picture's lead
  (0.5 s in the test); the sound
  of an evidence clip or an effects preview clip from frame 0 started before
  the picture.
- Fixed: a file whose container holds no frame count (Matroska, WebM) was
  counted as its duration times the rate, and the duration can be the sound's
  (a 2 s picture with 6 s of sound gave 180 frames instead of 60). Profiles,
  evidence packs and interpolation now read the container's count or let
  ffprobe decode and count the frames, never an estimate and never the packets
  (a VP8 WebM with hidden frames has 126 packets for 120 frames). A profile
  gives `frames_source` (`container` or `decoded`); `measures.shot_durations`
  is version 3. Decoding takes about one scene-detection pass, once per file.
- Fixed: the sound of an evidence clip or an effects preview clip lost its
  delay when it started after the range's first frame (a sound 0.8 s after the
  picture played at 0 s). It now keeps its place against the picture; a sound
  in step with the picture is unchanged.
- Fixed: a profile's loudness series was empty when the sound started after
  0.5 s, and a sound starting late began with -70 LUFS values that were windows
  not yet full of sound, not silences. The series now starts at the first full
  window, wherever the sound starts (`first_end_seconds` says when);
  `measures.loudness` is version 2, with `absent` when no window is full.
  **Changed on purpose:** a sound 0.2 s late now starts its series at 1.0 s,
  not 0.5 s.
- Fixed: a background profile could write its document after its job had been
  reported failed (past its deadline). The document and the completed reply are
  now recorded together, and nothing is written once a failure was served. The
  job's deadline adds up the passes it runs (up to 6060 s when the frames must
  be decoded to be counted).
- `cutbridge_direction action=verify` adds `coherence`: token names a recipe
  uses that no intention declares, whether each applied bake or VEGAS change is
  confirmed by its receipt or job reply, whether two compared sketches share
  their region and picture shape, and the directions and sketches recorded
  against the brief's budget. It reports and refuses nothing.
- Fixed: an effects bake reused from an earlier receipt lacked the HDR, alpha
  and pixel-format warnings its source now gets; the reply adds them without
  rewriting the receipt or the clip.
- Fixed: a music under 10 s made the whole profile fail; it now leaves the rest
  of the profile and says why in `measures.cut_to_beat.absent`, and a music
  over 30 min is analysed over its first 30 min. `measures.cut_to_beat`
  (version 2) gives `covered`, the seconds the beat grid spans. The evidence
  score drew beats past the music and repeated the last loudness value to the
  end; it now has one time axis (the picture's frames) and draws beats and
  loudness only where they were measured, with a lighter band where beats were.
- Fixed: a source with non-square pixels (160x90 shown 32:9) filled the 16:9
  cells of `cutbridge_frame_sheet` and the evidence score's thumbnails, and
  extracted frames, contact sheets, evidence rows and effects strips kept its
  stored shape. They now follow the display shape, with square pixels and even
  sizes; square-pixel sources keep the sizes they had. `cutbridge_media_info`
  gives each video stream's `sar` and `dar`.
- Fixed: subtitles vanished over a light picture (white text, no outline or
  shadow, measured in VEGAS 23). Every style now draws a black outline
  (`OutlineWidth` 8: about 3 px around Arial 16 at 1080p); a caller's own
  `parameters` still win. Server only.
- Fixed (connector): long subtitles on a portrait frame ran past both edges
  (measured in VEGAS 23 at 1080x1920): a title's size follows the frame's
  height. Subtitle sizes now count against the frame's short side, so a
  portrait frame draws them at the pixel size of a landscape frame that wide
  (receipt `size_drawn`; landscape unchanged), and a line wider than 90 % of
  the frame is broken further at spaces (receipt `refitted`); a block that
  would still run past the top or bottom edge moves just enough to stay
  inside (receipt `moved`). **Rebuild, reinstall the connector and restart
  VEGAS.** Checked in VEGAS on 2026-11-13.
- Fixed (connector): the panel's chips (export mode, encoder, frame rate, log
  filters) told screen readers their name and role but never that they were
  selected (measured through MSAA in VEGAS). They now expose `Checked` and
  announce a change. **Rebuild, reinstall the connector and restart VEGAS**.
  Checked through MSAA in VEGAS on 2026-11-13; not listened to with Narrator.
- Fixed (connector): the primary button's white text on blue was 3.65:1; it is
  now the panel's base colour (4.67:1, 6.02:1 hovered), and the contrast test
  covers every text drawn on a filled background.
- `vegas_list_effects` with `event_id` or `track_index` reads one chain:
  effects with their parameters, keyframes of animated parameters, and an
  event's generator (a title's text and style) with the events that share it.
  `get_project detail` marks events on generated media with `generator`.
  Read-only. `cutbridge_direction` gains `action: schema` (a type's schema,
  version and server fields, without opening the workspace).
- `vegas_set_effect` with `generator: true` changes an event's title or solid
  colour in place: `text` (keeping the font and size CutBridge wrote unless
  given), a preset or parameters. A media shown by several events is refused
  unless `include_shared: true`. **Connector change: rebuild, reinstall the
  connector and restart VEGAS** for this and the chain reading above. Checked
  in VEGAS 23 on 2026-11-12 (`docs/verification.md`); not checked there: a
  title typed in VEGAS, a preset on a generator, keyframed title parameters and
  a render of an edited title.
- Effects bake receipts warn when the source is HDR (PQ or HLG: the tags are
  copied, the pixels are 8-bit without tone mapping) or has an alpha channel;
  `docs/effects.md` lists what a bake does not keep.
- Documentation: `intention.fx` is stored and read by nothing yet; the
  background profile then score path for long files; conventions for recipes
  (`intention.fx.tokens`, `proposal.experimental.binding`) and for comparing
  variants (`docs/art-direction.md`).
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
- **Changed on purpose: pictures are no longer attached to replies by default.**
  `cutbridge_extract_frame`, `cutbridge_contact_sheet` and
  `cutbridge_fx_preview` still write their file and return its path, with
  `inline_image` saying why. Start the server with `--media-transfer
  session_model` (or `CUTBRIDGE_MEDIA_TRANSFER=session_model`) to attach them
  as in 0.8.0. `none` is the default so that no image reaches a model without
  the user's choice; `cutbridge_status` reports the setting. It does not cover
  what an agent does with its own file or network tools
  (`docs/safety-model.md`).
- Art-direction tools (Python server only, no connector change; 60 tools), see
  `docs/art-direction.md`:
  - `cutbridge_profile` measures an edit in time: cuts by scene change in
    frames at the file's nominal rate, shot durations, signed cut-to-beat
    offsets in milliseconds and frames (beats of a music file or of the file's
    sound), momentary loudness every 0.5 s, whole and per-sequence summaries.
    Measurements, no verdict. `background: true` runs it as a job to poll.
  - `cutbridge_evidence` writes files to the media cache, every frame
    labelled with its source frame number: a low-resolution clip (sound
    optional), rows of frames around cuts, and a score image of the profile
    above shot thumbnails. Never returned inline.
  - `cutbridge_memory` keeps the user's feedback in their own words, per user
    (`CUTBRIDGE_MEMORY`): add, list, get, narrow, delete, and export of
    effect-item cases as the effects engine's C5 review form. Not used to
    decide yet.
- Art-direction documents: new tool `cutbridge_direction`. In a workspace folder next to the edit it
  validates and stores briefs, material, intentions, proposals, sketches and
  evaluations, never overwritten (a change supersedes); seals an intention
  with the project token and revision the agent declares (no VEGAS job); keeps
  a SHA-256 chained journal with a head copy in the CutBridge home; `verify`
  reports edited, missing, inserted or reordered entries and documents changed
  outside CutBridge (tamper-evident, not tamper-proof); exports material
  moments as the effects engine's C1 form. See `docs/art-direction.md`.
  Simulated tests only; nothing runs in VEGAS.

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
