# Local VEGAS connector protocol

The Python MCP server and the VEGAS extension share `work/bridge` under the
CutBridge project directory. The installer writes that absolute path to
`Documents\Vegas Application Extensions\CutBridge.home` for the extension.
An optional `CUTBRIDGE_HOME` overrides this path in both processes. The mailbox
must be outside AppData: packaged clients can redirect AppData writes to private
storage that an unpackaged VEGAS process cannot see.
There is no network listener. All VEGAS API calls run on its UI thread.

Trust boundary: requests are not authenticated. Anyone who can write a file into
`requests/` drives VEGAS with the user's rights (open, save, render, write
files). Keep the mailbox on a local disk, private to the Windows account, and
not synced or shared. `Install-Vegas.ps1` warns when `Users` or
`Authenticated Users` can write to it. See `SECURITY.md`.

Python also holds `submit.lock` (an exclusive lock on one byte) while it queues a
request, so two agent processes never queue at the same moment.

Directories: `requests`, `processing`, `responses`. JSON uses UTF-8 without BOM.
Write files to a temporary sibling, then atomically rename them.
Requests use UUID hex names (`32` lowercase hex characters): `<id>.json`.

```json
{"id":"0123456789abcdef0123456789abcdef","created_utc":"2026-10-03T10:00:00Z","expires_utc":"2026-10-03T10:02:00Z","action":"get_project","params":{}}
```

The extension holds `connector.lock` exclusively for its lifetime. It claims
requests by moving them into `processing` before executing. An expired request
never executes. `expires_utc` bounds the wait in the queue only: once claimed, a
job has an execution budget of the later of `expires_utc` and 600 s after the
claim. A request created before the connector's latest start is refused ("connector
restarted before this request was claimed; it was not executed"). A request left in processing after a crash is reported failed
with unknown effects on restart and never replayed automatically.

Responses: `{ "id": "...", "state": "running|completed|failed", "result": {},
"error": "..." }`. The Python server adds `pending` (queued, not yet claimed) and
`cancel_requested` for a render whose cancel signal was written, and
`cutbridge_job_status` adds liveness to every non-terminal reply:
`connector_state`, `heartbeat_age_seconds` and `detail`. `connector_state:
interrupted` means stop polling: the job has unknown effects. A terminal state
never changes. Python also writes `kind: asset_download` replies for
`cutbridge_download_asset`. Terminal replies persist for seven days: the
connector removes older terminal replies when it starts, never running ones.
A reply that would exceed 1 MiB becomes a small `failed` reply with `oversize`
(for an edit it says the edit was applied). A terminal reply that cannot be
written is kept and retried on the next tick, and no new request is claimed
meanwhile (`reply_pending` in the heartbeat). Temporary files older than an hour
are pruned. They contain local file paths: do not attach them to a public issue. No
automatic retry of mutations. Agents submit a job, poll its result, and finish one job before
submitting the next.

`cancel/<job_id>` (empty file) is the only signal outside the queue: the
connector cannot read requests while a synchronous render runs, so
`vegas_cancel_render` writes it for a running render job, and the connector
checks it on each `RenderProgress` event. `RenderArgs.CancelRender` has no
effect once `Project.Render` runs (a 38 s render completed after it was set),
so the connector presses the Cancel button of the VEGAS main window, which
shows the render progress (`BM_CLICK` on a visible button named Cancel, only in the
window whose class starts with `Vegas.Class` and whose title starts with
`<N>% - `; never a dialog such as Preferences, Render As or the CutBridge
window) and logs whether it found one. The render progress handler runs on a
VEGAS worker thread: it only records the percent; the connector's UI-thread
timer writes the heartbeat and presses Cancel (a fallback does it from the
handler thread if the timer is silent for 1.5 s, and the log says which path ran). Signals are removed
when the job finishes and on start.

`heartbeat.json`: `{ "connector": "VEGAS", "version": "0.5.0", "updated_utc":
"...", "busy": false, "state": "ready|busy|rendering", "job_id", "action",
"job_started_utc", "render_percent", "project_token", "interrupted_jobs",
"process_id": 123 }`, plus diagnostic fields (`home`, `last_scan_utc`,
`request_count`, `last_request_id`, `last_claim_error`, `all_files`,
`all_entries`, `requests_directory_exists`, `request_probe_exists`, `home_source`,
`sidecar_home`, `build_sha256`, `reply_pending`, `interrupted_detail`). The
connector refreshes it during renders from VEGAS
`RenderProgress`. It publishes idle before writing a terminal reply. A heartbeat
write that fails never stops the connector. All atomic writes retry briefly:
Python's `open()` on Windows does not share delete access, so `File.Replace`
can fail transiently while a reader is open.

`cutbridge_status` reports `state`:

| State | Meaning |
|---|---|
| `ready` | Fresh heartbeat, no job. |
| `busy` | Fresh heartbeat, a job is queued or running, or VEGAS is loading a project or running its own operation (heartbeat `action: vegas_operation`). While VEGAS is busy outside CutBridge the connector claims nothing: queued requests wait, and new submissions are refused with "VEGAS is busy with its own render or operation". |
| `rendering` | A render runs: a CutBridge job, or one started from the VEGAS UI (heartbeat `action: vegas_ui`, `render_percent` read from the VEGAS title bar, no `job_id`). A stale heartbeat here is not evidence of failure. |
| `uncertain` | Stale heartbeat while VEGAS still holds `connector.lock` (modal dialog, freeze, long operation), or an unreadable heartbeat or undeterminable lock. Do not resubmit. |
| `interrupted` | The connector stopped (lock free or heartbeat removed) with a job queued or running. |
| `disconnected` | No connector. |

The lock is probed only for a stale heartbeat. An existing running response
remains authoritative.

`cutbridge_status` also reports `server`: its `version`, the connector version
it expects, `root` (the project folder) and `restart_needed` when the package
files on disk changed after this MCP process started (its tool list is then
outdated). `home_mismatch` appears when the extension's `CutBridge.home` points
elsewhere than the server's mailbox (skipped when `CUTBRIDGE_HOME` is set).
`version_mismatch` appears when the heartbeat version differs from the expected
one. Mutations, `save_project` and `render` are refused when the connector is
older than 0.5.0, missing or unreadable; read actions still run and carry
`version_mismatch` in their receipt. Python's `EXPECTED_CONNECTOR` and
`Protocol.Version` must match; a test enforces it.

## Targets, guards and recovery

- `event_id`: VEGAS `TrackEvent.EventID` (an `Int64`, undocumented in the XML
  reference, found by reflection). It is sent as a decimal string because live
  values are near 3e18, beyond JavaScript's exact integer range. It survives
  insertions, deletions and `Project.Undo()`; a split keeps the left ID and
  gives the right part a new one.
- `project_token`: random per connector start (so Stop then Start issues a new
  one), renewed on VEGAS `ProjectOpened` and `ProjectClosed`. Nothing is written into the project.
- `revision`: 16 hex characters of SHA-256 over video settings, tracks and each
  event's ID, timing, source, offset, mute, fades and playback rate. Computed
  read-only.
- Actions that read or change the timeline accept optional `project_token` and
  `expected_revision` (`list_renderers`, `probe_media`, `list_effects` and
  `undo_last` take `project_token` at most; `cancel_render` takes neither). A
  mismatch is refused before any change. Saves, renders and timeline mutations
  created before the last project open/close are refused too.
- `edit_event`, `split_event` and `delete_event` accept `event_id`, indices, or
  both (both must designate the same event). Index-only targeting, and a bare `track_index`
  for `set_audio`, `add_effect` and `remove_effect`, require `expected_revision`;
  the server refuses them without it.
- Mutation, save and render receipts add `project_token`, `revision` and, for
  mutations, `revision_before`. Running replies record `action`,
  `project_token` and `revision_before`. A failed mutation reports
  `revision_after` and `timeline_changed`. An interrupted job is failed on the
  next connector start with `interrupted: true` and its recorded
  `revision_before`; it is never replayed.
- `undo_last {job_id}` calls `Project.Undo()` for the most recent completed
  CutBridge timeline mutation only if the current revision equals that job's
  resulting revision. It reports `restored: true`, or `restored: null` with
  `expected_revision` when the undo is not yet visible; then compare with
  `get_project`. A `null` result leaves the job undoable, so the call can be
  repeated. A failed mutation that changed nothing cancels its undo block, so it
  leaves no empty entry that a later `undo_last` could consume (to re-measure
  live: see `docs/live-checks.md`).

## MCP session presence

Each initialized Python MCP process writes `sessions/<uuid>.json`, atomically,
every five seconds. Fields: `id`, `client_name`, `client_title`, `client_version`,
`client_label`, `transport`, `process_id`, `state`, `started_utc`, `updated_utc`,
`last_activity_utc`, `last_tool`, `model`, `model_source`, `model_reported_utc`.
States are `initializing`, `connected`, `disconnected`. A fifteen-second timeout
removes live status; inactive rows older than two minutes leave the display.
Session files are limited to 16 KiB in the UI reader. Malformed neighbors are
ignored. Names are untrusted declarations, not authentication information.

Model sources are `not_reported`, `agent_reported`, or `configured`.
`cutbridge_report_session` updates only the calling MCP session and never enters
the editor command queue. `--model` supplies a configured label. Neither changes
the client model. EOF closes the session; process crashes expire by heartbeat.

## Actions and parameters

- `get_project`: `{offset?:0, limit?:500, track_indices?, start?, end?}`.
  Return project path, video width/height/fps, `project_token`, `revision`,
  tracks and events with `track_index`, `event_index`, `event_id`, name,
  start/duration seconds, active source path, source offset, mute, fades and
  playback rate. Filters select tracks and events overlapping `[start, end)`.
  A page holds at most 500 events and 256 tracks. Follow `next_offset` until
  null, passing `expected_revision` so a timeline change between pages is
  refused. `event_count` (all events), `matched_events`, `returned_events`,
  `truncated` and `tracks_truncated` report coverage. Without parameters the
  reply keeps its earlier shape plus these fields.
  Mutation replies contain compact receipts, not a full project snapshot.
- `list_renderers`: `{}`. Return renderer names, extensions, and valid template
  names for exact selection in `render`.
- `probe_media`: `{paths:[absolute local media paths]}`. Up to 100 files. Return
  duration and stream types for planning; do not add events to the timeline.
  VEGAS may add references to its media pool while probing. A file VEGAS cannot
  open gets an entry `{path, error}` instead of aborting the batch; the other
  entries stay valid.
- `set_project`: `{width?, height?, fps?}`. Change only supplied video properties.
- `add_clips`: `{clips:[{path,start,duration,offset?,video_track?,audio_track?,
  include_audio?,name?,fade_in?,fade_out?}]}`. All times are seconds. Start and
  offset >= 0, duration > 0. Video/audio tracks default to zero; these are
  indices among tracks of that type, not absolute project indices. Create missing
  tracks up to index 31. Images may have an explicitly supplied duration. Preflight
  ALL clips before any timeline mutation. Add events; do not clear existing ones.
- `edit_event`: `{event_id?,track_index?,event_index?,start?,duration?,offset?,
  mute?,fade_in?,fade_out?}`. Apply only supplied fields to that event. Fade
  lengths must not exceed duration. Preflight before mutating.
- `split_event`: `{event_id?,track_index?,event_index?,position}`. Position is
  absolute timeline seconds strictly inside the event. Split only the selected
  event. The reply gives `right_event_id`.
- `delete_event`: `{event_id?,track_index?,event_index?}`. Remove only that
  event, undoable.
- `undo_last`: `{job_id}`. See "Targets, guards and recovery".
- `set_audio`: `{track_index, volume_db?, envelope?:[{time, volume_db}],
  replace_envelope?}`. Track gain (-60..+12 dB, written as linear
  `AudioTrack.Volume`) and/or the track volume envelope (points written as
  linear gain after checking `Envelope.Neutral == 1` and each point against
  `Envelope.Min/Max`; VEGAS 23 reports max 2, +6.02 dB). An existing envelope
  with points is kept unless `replace_envelope` is true. A point at 0 s that
  VEGAS keeps after `Clear` is overwritten; when the first requested point is
  later, the 0 s point takes its level. A failed call removes an envelope it
  created. The reply is read back from VEGAS.
- `set_event_speed`: `{event_id|indices, rate}`, 0.1..4. Keeps the event's
  start, length and first source frame. `Take.Offset` is stored in event time:
  the source position is `Take.Offset x PlaybackRate` (measured), so the tool
  rewrites the offset as `source / rate`. `get_project` `offset` and
  `edit_event` `offset` are source seconds for any rate.
- `set_event_motion`: `{event_id|indices, keyframes:[{time, x, y, width,
  height, interpolation?}], replace?}`. Source-pixel rectangles, origin top-left,
  times from the event start, first at 0, up to 16. Refuses to replace a
  non-default pan/crop unless `replace` is true. Values are written through the
  keyframes VEGAS stored (matched by position) and read back.
- `add_clips` clip field `alpha?: none|straight|premultiplied` sets the media's
  `VideoStream.AlphaChannel` (shared by every event of that file). The receipt
  reports the resulting mode; `probe_media` reports the detected one.
- `get_project` `detail?: true` adds audio track volume and envelope, video
  track composite mode and level, and per-event motion keyframes. The revision
  covers track volume, envelope points and motion keyframes.
- `list_effects`: `{kind?: video|transition, name?}`. Read-only. Without
  `name`: installed plug-ins (deduplicated by unique ID; VEGAS lists some under
  several folders) with `ofx` and a preset count. With `name`: its exact preset
  names; `parameters` stays null. Parameters exist only on an attached effect
  (an unattached `Effect` has no OFX object), so `add_effect` replies with them
  (`added_index` is the chain length before the add).
- `add_effect`: `{event_id|indices | track_index alone, plugin, preset?,
  parameters?:[{name, number|boolean|choice|color|point|keyframes}]}`. Appends
  the plug-in to the event's or the video track's chain, applies the exact
  preset, then OFX parameters; `keyframes` `[{time, number, interpolation?}]`
  animate Double parameters, times in seconds from the event start (measured).
  The connector works through the effect VEGAS stored last in the chain: on a
  track, the object `AddEffect` returns took a preset but failed later reads
  with `E_FAIL`. A failure inside the undo block removes the effect it added.
- `remove_effect`: `{event_id|indices | track_index alone, index, plugin}`.
  Removes effect `index` only if it is still the named plug-in.
- `set_transition`: `{event_id|indices, side: in|out, plugin, preset?,
  duration}`. Sets that fade's length and attaches the transition. Between two
  shots the events must overlap by `duration` (lengthen the outgoing one with
  `edit_event`); without overlap it blends with the tracks below.
- `get_project` `detail` also lists event and video-track `effects` (plug-in,
  preset, bypass) and `transition_in`/`transition_out`. The revision covers
  effect plug-ins, bypass and transitions, not parameter values.
- `save_project`: `{path,overwrite?:false}`. Require an absolute `.veg` path,
  refuse an existing file unless overwrite is explicitly true.
- `render`: `{path,renderer,template,start?:0,duration?,overwrite?:false}`.
  Require an absolute output path and exact installed renderer/template.
  Render `[start, start+duration)` or the project. `RenderArgs.UseSelection`
  stays false: when true, VEGAS renders the UI selection and ignores the region.
  Refuse overwriting by default. The receipt adds `template` (name, width,
  height, fps, video codec) and `warnings`: template frame rate or size unlike
  the project, or video sources faster than the render (a 60 fps capture
  rendered at 29.97). The render is written to
  `<name>.cutbridge-<job>.partial.<ext>` beside the output and moved to the
  final path (`File.Replace` when it exists) only when VEGAS reports Complete;
  the receipt keeps `path` as the final path and adds `replaced_existing`,
  `elapsed_seconds` and `realtime_factor` (rendered seconds per wall-clock
  second). The frame-rate warning only counts video that overlaps the rendered
  region, and a template with no hardware-encoder marker (NVENC, QSV, AMF) gets a
  note that it probably encodes on the CPU. A
  cancelled or failed render deletes only that temporary file, so an existing
  output stays untouched. An interrupted job's reply carries `output_path`,
  `output_exists`, `output_bytes` and `partial_removed` (for `render` and
  `save_project`).
- `cancel_render` is not a queued action: see `cancel/<job_id>` above.

Use VEGAS undo blocks for timeline edits. Failure does not guarantee rollback:
report possible partial effects, inspect the timeline before continuing.
Output parents must already exist. No shell commands, project replacement or
input deletion is exposed. `cutbridge_download_asset` writes new files only: its
destination must have an allowed media, subtitle, font or LUT suffix (never
`.exe`, `.dll`, `.cmd`, `.json`, `.zip`, a name with `:` or no suffix), and the
destination and its sidecar must not exist.

## Python-side rules

- Paths: absolute only (the connector applies the same rules, including
  `CUTBRIDGE_UNC_HOSTS`). Device paths (`\\?\` and `\\.\`) and UNC
  paths are refused before any disk access, except UNC hosts listed in
  `CUTBRIDGE_UNC_HOSTS` (comma-separated names; no `host@port`, `@SSL` or
  `DavWWWRoot`). `CUTBRIDGE_OUTPUT_ROOT`, when set, confines every output path
  (render, save, download, frames) even with `overwrite=true`.
- Transport: one JSON-RPC message per line, up to 1 MiB; JSON-RPC batches are
  accepted; output is ASCII-escaped. Request files stay under 256 KiB. Every
  tool carries MCP annotations; media tools are not read-only because they write
  cache files. `cutbridge_extract_frame` and `cutbridge_contact_sheet` also
  return an image content block when the image is 1 MiB or smaller.
- Numbers: integers may be sent as `2.0`; times and durations are capped at
  2,592,000 s; `event_id` must fit an `Int64`.
- Media inspection: `check_render` reports `container_duration`,
  `decoded_seconds`, `decode_errors`, black intervals (default threshold: half a
  frame), loudness, `problems`, `warnings` and `ok`. A render is clean only when
  `ok` is true and there are no black intervals.
- Formats known to open a modal VEGAS dialog (PNG in MOV, QuickTime Animation,
  VP9 with alpha) are refused before import by `add_clips` and `probe_media`
  when ffprobe is available.
