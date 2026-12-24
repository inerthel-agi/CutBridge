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

A poll that finds a request still queued after its `expires_utc` does not trust
that snapshot: the connector may have claimed it meanwhile. Python renames
`requests/<id>.json` to `requests/<id>.expired`. The connector claims by
renaming the same file and refuses an expired request when it claims it, so
the rename succeeds only for a request that never ran and now never can.
Python then writes a failed reply ("no VEGAS action was started") without
replacing an existing reply, and deletes the marker. A marker left by a crash
is settled by the next poll. When the rename fails because the connector moved
the file, the poll follows it to `processing` or `responses`. When another
reader holds the file, the reply stays `pending`, never a terminal guess.

Responses: `{ "id": "...", "state": "running|completed|failed", "result": {},
"error": "..." }`. The Python server adds `pending` (queued, not yet claimed) and
`cancel_requested` for a render whose cancel signal was written, and
`cutbridge_job_status` adds liveness to every non-terminal reply:
`connector_state`, `heartbeat_age_seconds` and `detail`. `connector_state:
interrupted` means stop polling: the job has unknown effects. A terminal state
never changes. Python also writes `kind: asset_download` replies for
`cutbridge_download_asset`. Their terminal reply is compared and published
under `responses/download.lock` (one locked byte), so the downloading thread
and a poller in any process cannot store opposite outcomes, and a poll returns
the outcome actually stored. When a poller cannot store its failure, it serves
the job still `running`, with `settlement` saying why: a terminal state is
served only once it is stored. `cutbridge_interpolate`
runs the same way as `kind: frame_interpolation` (one at a time, a longer
deadline of 15 minutes plus 40 s per source second at 4x, the same lock and
settlement), and a running reply carries `progress` `{stage, fraction}` from
the server process that owns the job (a poll through another process sees
`running` without it). A lost job is reported `failed` and never replayed; the
output file exists only when the job completed: the owner publishes it and
stores `completed` under the same lock, and publishes nothing once a failure is stored.
`cutbridge_fx_bake` runs as `kind: fx_bake` with the same lock and settlement
(deadline: 5 minutes, plus 150 s per clip and 1 s per frame). It writes several
clips: each is published complete, with its receipt, under the lock, and none
once a failure is stored. A `failed` reply lists under `result.bakes` the clips
written before the failure; they stay. Interpolation and bakes share the
graphics card: one such job at a time in a server process. Terminal replies persist for seven days: the
connector removes older terminal replies when it starts, never running ones.
A reply that would exceed 1 MiB or fail serialization becomes a small `failed` reply
(for an edit it says the edit was applied and keeps `revision_before` and `revision`; oversized replies carry `oversize`). A terminal reply that cannot be
written is kept and retried on the next tick, spooled under `processing/<id>.reply` so a restart delivers
it instead of reporting the finished job interrupted, and no new request is claimed
meanwhile (`reply_pending` in the heartbeat). Temporary files older than an hour
are pruned. They contain local file paths: do not attach them to a public issue. No
automatic retry of mutations. Agents submit a job, poll its result, and finish one job before
submitting the next. The server can do that poll inside the submitting call: see "Inline wait".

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
handler thread if the timer is silent for 1.5 s, and the log says which path ran).
The connector no longer sets `RenderArgs.CancelRender`. The fallback touches no
VEGAS object: it uses the main window handle the UI thread cached, and every
window message it sends is bounded (250 ms per text read, 2 s for the click,
1.5 s for the whole button search; the next attempt follows 2 s later). Signals are removed
when the job finishes and on start.

### Inline wait

Python only: the mailbox, the request files and the connector are unchanged.
After the MCP server queues a VEGAS job (any `vegas_*` tool except
`vegas_cancel_render`), it polls the job every 0.1 s for up to `--wait-default`
seconds (20 by default, 0 to 50; 0 returns the receipt at once) and answers with
the same reply as `cutbridge_job_status`, plus `job_id` (and the receipt's
`warnings`, `cues` and `version_mismatch` when present). The wait ends on
`completed` or `failed`, on `connector_state: interrupted`, when a render is
held (`awaiting_approval: true`, so the agent can tell the user), or at the
limit, where the reply is still `pending` or `running`: poll `job_id`.
Nothing is resubmitted, and a reply that cannot be read during the wait returns
the receipt with `wait_error`, never an error without the `job_id`.
`cutbridge_fx_bake` is waited for the same way (a clip takes seconds);
`cutbridge_interpolate` and `cutbridge_download_asset` are not.

The same budget first covers VEGAS's own work: while the connector is online and
the heartbeat says `busy` and no CutBridge job is active (building peaks after a large import, VEGAS's
render dialog, or an older connector that publishes idle just after its terminal
reply), the server waits before writing any request, outside the submit locks,
then submits once. There is one deadline, counted from the call: nothing is
waited for under the submit locks, and no request is written after it (status
reads and lock acquisition count against it). An offline or stale connector and a CutBridge job still active are
never waited for here. If VEGAS is still busy when the budget runs out, or
becomes free only then, the call is refused with nothing queued; the job wait
gets what is left of the budget. Scripts and `--call` (no budget) submit at once
to a ready VEGAS and are refused at once by a busy one.

`cutbridge_job_status` takes `wait_seconds` (0 to 50) and waits the same way,
except that it keeps waiting on a held render. The VEGAS tools take no such
argument: the wait is a server setting, so the tool list does not grow. The
command line (`--call`) and `Bridge.call` in scripts do not wait unless asked
(`--wait`, or the `default_wait` argument). The limit is 50 s because the MCP
server handles one request at a time: during a wait the session answers nothing
else, including `vegas_cancel_render`.

### Render approval and encoder preference

The panel's EXPORT bar holds two settings that only the person at VEGAS can
change (they are not in the mailbox, which agents can write) and that return to
their defaults each time VEGAS starts: **Auto export** (off) and the encoder
preference (**GPU**). The heartbeat publishes them as `export_mode`
(`approval` or `auto`) and `encoder_preference` (`gpu` or `cpu`), and
`cutbridge_status` copies both.

The FRAME RATE bar holds a third setting of the same kind: **Off** (the default),
2x, 3x, 4x or 6x. It tells agents whether to run `cutbridge_interpolate` on a
finished render and by how much. The heartbeat publishes it as `interpolation`
(`off`, or the multiplier as a number) and `cutbridge_status` copies it while online. It
changes nothing in VEGAS by itself: the interpolation is a Python job that reads
the live setting when `cutbridge_interpolate` is called without `factor` (and
refuses when the connector is offline or its heartbeat is stale).

With Auto export off, a claimed `render` is validated and described first
(`RenderSummary`: the same renderer, template, path and region checks as the
render), then held. A request that would be refused fails at once instead of
asking anyone. A held render keeps the job claimed, so nothing else runs. Its
running reply carries `awaiting_approval: true` and `render`, the card shown in
the panel: `file_name`, `template`, `width`, `height`, `fps`, `resolution`
("4K UHD", "2K QHD 1440p", "Full HD 1080p"...), `encoder` (`gpu` when the
template name carries NVENC, QSV, AMF, VCE or Quick Sync), `matches_preference`,
`bitrate_bps` (the template's `TotalBitrate`), `bitrate_level` (bits per pixel
and frame: under 0.06 low, under 0.12 medium, else high), `duration`,
`estimated_bytes` (bitrate x duration, an average: VBR files differ),
`free_bytes` on the output drive and `replaces_existing`. The heartbeat state
is `awaiting_approval`, with the same card in `approval`. When the card appears,
the panel flashes both the CutBridge panel and the VEGAS main window on the
taskbar and plays the Windows system exclamation sound without stealing focus
(stopping the flash once answered or cleared).

The wait ends when the user presses Export (the render runs, with a running
reply that has `approved_utc`; its execution budget starts then), Refuse (failed,
`approval: refused`), when the agent drops `cancel/<job_id>` (failed,
`approval: cancelled`), when the user stops the connector or closes the panel
(`stopped`; nothing is rendered), or after 30 minutes (`timed_out`). The region
shown on the card is the one rendered: Hold writes the validated region
(`requested_start`, `requested_duration`; the card shows them snapped to frames
as `start` and `duration`) into the request, so a timeline made longer while the
card waits does not render more. The card is checked like the render itself
(`project_token`, `expected_revision`, template, region, output extension). Nothing is rendered in the failed cases. The project
checks still apply after the approval: a render whose project was closed or
replaced while it waited is refused. The encoder preference is advice: a
template that does not match it adds a receipt warning and is marked on the
card, never refused. `estimated_bytes` is the template's average bitrate times
the duration, multiplied by 1.2 for GPU templates (measured: a 2 s UHD NVENC
render was 24.1 MB for a 20.1 MB average estimate); CPU templates are not
calibrated yet.

`close_media_on_focus_loss` is VEGAS's preference "Close media files when not
the active application", read on the UI thread every 5 s (null without VEGAS or
when it cannot be read). On, VEGAS puts pooled media offline while another
window is active, and edits fail with "VEGAS cannot read media" (measured
2026-10-18); the refusal then names the preference. `cutbridge_status` adds a
`media_warning`. The panel's **Keep media open** toggle (off by default, only the
user can switch it, saved in the mailbox as `settings.json`) calls
`SetPreference(TPT_fCloseMediaOnLossOfFocus, false)` and reads it back, now, when
the connector starts and whenever the preference comes back on (VEGAS turns it on
again at every start). Its caption is orange while the preference is on. The
heartbeat reports the toggle as `keep_media_open`.

For the agent these endings are ordinary `failed` replies (the `approval` field
says which); the panel's job tape counts them apart, as **declined** (a hollow
orange tick), and keeps **failed** (a full-height red tick) for real errors.

`heartbeat.json`: `{ "connector": "VEGAS", "version": "1.5.0", "updated_utc":
"...", "busy": false, "state": "ready|busy|rendering|awaiting_approval", "job_id", "action",
"external_title", "modal_dialogs": [], "job_started_utc", "render_percent", "project_token", "interrupted_jobs",
"export_mode": "approval|auto", "encoder_preference": "gpu|cpu", "interpolation": "off|2|3|4|6", "approval",
"close_media_on_focus_loss": true|false|null, "process_id": 123 }`, plus diagnostic fields (`home`, `last_scan_utc`,
`request_count`, `last_request_id`, `last_claim_error`, `home_source`,
`sidecar_home`, `build_sha256`, `reply_pending`, `interrupted_detail`). Since 1.5.0
it also holds `capabilities` (`["protection", "detail2"]`: what a caller may rely on, whatever the version number says) and
`protection` `{state: none|enforced|unverified|violated, generation, rules, detail, project}`, `project` being the saved project
the protection belongs to, and `panel_answers`, the SHA-256 of the answer files the review sheet wrote in this VEGAS session. The connector refreshes it during renders from VEGAS `RenderProgress` (serialized with
UI-thread writes) and removes it on clean stop or process exit. It publishes idle before writing a terminal reply. A heartbeat
write that fails never stops the connector. All atomic writes retry briefly:
Python's `open()` on Windows does not share delete access, so `File.Replace`
can fail transiently while a reader is open.

`cutbridge_status` reports `state`:

| State | Meaning |
|---|---|
| `ready` | Fresh heartbeat, no job. |
| `busy` | Fresh heartbeat, a job is queued or running, or VEGAS is loading a project, building audio peaks, or running its own operation (heartbeat `action: vegas_operation`, `external_title` holds the main window title). While VEGAS is busy outside CutBridge the connector claims nothing: queued requests wait, and new submissions are refused with "VEGAS is busy with its own render or operation". A title bar that keeps a percent while a dialog blocks VEGAS (`100% - Untitled` under Missing Media) is this state, not `rendering`: `modal_dialogs` names the dialog and the refusal asks for the user to answer it. |
| `rendering` | A render runs: a CutBridge job, or one started from the VEGAS UI (heartbeat `action: vegas_ui`, `render_percent` and `external_title` read from the VEGAS title bar, no `job_id`). A stale heartbeat here is not evidence of failure; if VEGAS still holds `connector.lock`, `modal_dialogs` reports any visible dialogs on `process_id`. |
| `awaiting_approval` | A render job waits for the user to press Export or Refuse in the CutBridge panel; `approval` holds its card. Nothing has been rendered. |
| `uncertain` | Stale heartbeat while VEGAS still holds `connector.lock` (modal dialog, freeze, long operation), or an unreadable heartbeat or undeterminable lock. When `connector.lock` is held, Python probes visible dialogs on `process_id` and reports them in `modal_dialogs` and `detail`. Do not resubmit. |
| `interrupted` | The connector stopped (lock free or heartbeat removed) with a job queued or running. |
| `disconnected` | No connector. |

The lock is probed only for a stale heartbeat. An existing running response
remains authoritative. Live heartbeat fields (`connector`, `busy`, `project_token`,
`render_percent`, `interrupted_jobs`, `export_mode`, `encoder_preference`,
`interpolation`, `close_media_on_focus_loss`, `external_title`, `media_warning` and
`version_mismatch`) are reported only when the heartbeat is fresh (`online: true`);
when it is stale, `connector` is `null`, `busy` is `false`, those fields are omitted
and `heartbeat_age_seconds` reports its age (`modal_dialogs` comes from the fresh
heartbeat when online, or from a live Win32 window probe of `process_id` when stale
while `connector.lock` is held). A dialog is a visible top-level window of VEGAS
that is a Win32 `#32770` dialog (Open, Preferences, Low on Memory), or a WPF
window (`HwndWrapper[...]`: Missing Media in VEGAS 23) that is enabled and titled
while the VEGAS main window is disabled; the WPF render progress window
("Writing MP4 File: 36%") is not one.

`cutbridge_status` also reports `server`: its `version`, the connector version
it expects, `root` (the project folder) and `restart_needed` when the package
files on disk changed after this MCP process started (its tool list is then
outdated). `home_mismatch` appears when the extension's `CutBridge.home` points elsewhere
than the server's mailbox (`extension_home`) or cannot be read (`sidecar_error`)
— skipped when `CUTBRIDGE_HOME` is set — or when `heartbeat.json` in the
server's mailbox carries a `home` that differs from it (`heartbeat_home`,
distinguishing a stale heartbeat moved or copied with the folder from a live
connector mismatch).
`version_mismatch` appears when the heartbeat version differs from the expected
one. Mutations, `save_project` and `render` are refused when the connector is
older than 0.5.0, missing or unreadable; read actions still run and carry
`version_mismatch` in their receipt. Python's `EXPECTED_CONNECTOR` and
`Protocol.Version` must match; a test enforces it. The heartbeat's `actions`
lists every action the connector build accepts; the server refuses any other
before queueing it ("does not have ... Nothing was queued"). A build without the
list answers an unknown action with "Unsupported action" after queueing.

## Targets, guards and recovery

- `event_id`: VEGAS `TrackEvent.EventID` (an `Int64`, undocumented in the XML
  reference, found by reflection). It is sent as a decimal string because live
  values are near 3e18, beyond JavaScript's exact integer range. It survives
  insertions, deletions and `Project.Undo()`; a split keeps the left ID and
  gives the right part a new one.
- `project_token`: random per connector start (so Disconnect then Start issues a new
  one), renewed on VEGAS `ProjectOpened` and `ProjectClosed`. Nothing is written into the project.
- `revision`: 16 hex characters of SHA-256 over video settings, tracks (name,
  mute, solo, video composite mode and level) and each event's ID, name, timing, source,
  offset, mute, fades and playback rate, plus every track, event and transition
  effect's plug-in, bypass and OFX parameter values (keyframes of animated
  Double parameters included; secret plug-in state excluded). Computed
  read-only. A plug-in that recomputes its own parameters changes it too:
  opening the Video FX window of a Brightness and Contrast event did (its
  automatic contrast analysis), so re-read `get_project` after such a refusal.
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
  resulting revision and VEGAS reported no project change since that job.
  `Project.Undo()` reverts whatever entry is on top of the VEGAS undo stack,
  and VEGAS 23 exposes no undo history to check it. The connector therefore
  listens to the VEGAS change events (track and event count, state, time and
  data; project properties; markers; media pool). An event raised while a
  CutBridge mutation runs, or delivered after it ends but before the
  connector's next tick (350 ms timer), is that job's own. Any later event
  refuses a later `undo_last` of the job, so a manual change that VEGAS
  reports is not undone in its place. Measured on 2026-10-17: a failed
  `add_effect` delivered its own event 8 ms after it ended (kept as its own);
  `add_clips` of a 600 s clip delivered one 1.9 s later, and selecting a clip
  in VEGAS raised one too, so `undo_last` is refused after those. Neither the
  scripting API, the Win32 menu nor UI Automation exposes the VEGAS undo
  history. A parameter changed in the Video FX window raised no event
  (measured), but it changes the revision, so `undo_last` is refused before
  `Project.Undo()` runs. A manual change that raises no event and that the
  revision does not cover stays undetected. The reply always has
  `restored: null`, `revision: null` and the `expected_revision` to check:
  VEGAS applies the undo after the job returns to its message loop, and
  nothing is read or awaited before that. Measured on 2026-10-17 with a Video
  FX window open: `Project.Undo()` returned in 29 ms, then both
  `WaitForIdle()` and reading the revision (effect parameters) never returned
  and VEGAS hung. Call `get_project` next and compare its revision with
  `expected_revision`. The job stays undoable, so the call can be repeated
  when nothing was undone (an empty entry was consumed); once the undo lands
  the revision differs and a repeat is refused. A failed mutation that changed nothing cancels its undo block, so it
  leaves no empty entry that a later `undo_last` could consume (to re-measure
  live: see `docs/live-checks.md`).

### Protected ranges (connector 1.5.0)

A rule keeps a range of the timeline as it was when it was bound. `mode` says what is kept:

| Mode | Kept inside the range |
|---|---|
| `locked` | timing, content, picture and sound |
| `timing_locked` | when events start and end, and their sync |
| `visual_locked` | what is seen: source frames, crop, speed, fades, effects, layers above and below, track motion |
| `audio_locked` | what is heard: source, gain, fades, envelopes, track volume, effects, mute, sync with its picture |
| `content_locked` | the source frames shown and their order; the block may move as it is, and stays protected where it went |
| `review_required` | all of it, unless an exception allows one exact edit |

- Before an edit, the connector forecasts it on a copy of the timeline (the forecast of `preview_batch`) and compares every rule before and
  after each step. A step that reaches a protected axis fails the whole request with nothing changed. So does a step it cannot describe.
- After the edit, and before a batch closes its undo entry, the live timeline is compared again. A change that the forecast had not shown is
  undone (`rollback: requested`): confirm with `get_project`.
- Every client is held to it, whatever its version: edits must carry `project_token` and `expected_revision` while rules exist.
  `set_project` and `merge_project` are refused. Reads, renders, undo, new, open and save stay possible. A save over the file of another
  protected project is refused.
- An exception names its rules and the SHA-256 of the exact steps (`json.dumps` of `[{action, params}]` with sorted keys, compact separators
  and ASCII). It goes with `batch` as `protection_exception`, is spent when the batch starts, whatever becomes of it, and covers only what
  the forecast showed.
- Digests hold no VEGAS event ids, so they survive a save and a reopen. The last eight accepted digests of a rule are kept.
- After a reopen, a restart of the connector on an unsaved project, or an unreadable record, the state is `unverified`: edits are refused until
  `bind_protection` confirms the ranges. When a range was changed by hand the state is `violated`: undo the change, or bind again with the new digest.
- The record is `<mailbox>/protection.json`, one entry per saved project. An unsaved project's protection lives in the session only; it is
  written as soon as the project is saved, by CutBridge or from the VEGAS menu.
- A dry run carries `policy`: `{state, eligible, count, rules, violations: [{rule, mode, axis, step, event_id?, track_index?,
  message}], exception?}`. At most 100 violations are listed; `count` is exact.

### Opening the panel at start (connector 1.5.0)

`scripts/Start-Vegas.ps1` leaves an empty `open-panel.request` in the mailbox. The extension opens its panel once for it when VEGAS has started,
then deletes it. A file older than five minutes is ignored and deleted. A start from the menu or the Steam library opens nothing.

### The review sheet (connector 1.5.0)

`panel/state.json` supplies the [editing window](editing-window.md). **Technical details** shows the original review rows.
The Python side writes the file atomically after an editorial tool changed a
workspace, and again every minute while an MCP session works on it. It is a copy for reading: nothing in it starts a job. At most 256 KiB:

- `v` (1), `workspace` `{id, name}`, `project` `{token, revision}` as last recorded, `published_utc`, `owner` `{pid, kind}`;
- `generation`: the last journal number of the workspace. It only grows for one workspace and one writer; the window ignores a lower one from the
  same writer and says so once in its log. Another writer starts its own sequence;
- `views`: the rows of the six views (at most 200 each, with the exact count left out), already as text;
- `decisions_wanted`: what a person is asked, `{id: dec_<12 hex>, kind: question|pick|plan_unit|repair, target, question, proposal, default}`, with
  `left_out` per kind and `refused` for answers that did not apply;
- `state_digest`: SHA-256 of what a person answers to (workspace, project, direction, next step, questions, decisions).

The window reads it at most every two seconds, off the VEGAS thread. It shows the state as stale after two minutes and takes answers only when the
writer still runs, the open project has the same token and the timeline has the same revision. A change made by hand makes the revision unknown until
VEGAS has been quiet for a second and the timeline is read again.

An answer is `panel/decisions/<id>.json`: `{id, workspace, proposal, revision, state, answer: accept|refuse|defer, utc}`, written once and never replaced; an
answer given again after a refusal is `<id>.2.json` to `<id>.9.json`. `cutbridge_project_context` `answers` accepts it only when all four bindings still
match and the heartbeat of the running connector lists the file's SHA-256: a file alone is not a click. An answer given before VEGAS was closed is asked again.
Of two valid answers to one decision the later counts. Once read, Accept and Refuse settle it for that proposal, and it is not asked again; Later leaves it open.
An accepted question takes its proposed default, and a pick is pinned or rejected. A question about rights or irreversible work, or without a default, is only
shown, under Direction: it is answered in chat. An accepted plan unit or repair is an approval the agent cites: it starts nothing. Export approval stays in the window's own buttons and never passes through these files.

## MCP session presence

Each initialized Python MCP process writes `sessions/<uuid>.json`, atomically,
every five seconds. Fields: `id`, `client_name`, `client_title`, `client_version`,
`client_label`, `transport`, `process_id`, `state`, `started_utc`, `updated_utc`,
`last_activity_utc`, `last_tool`, `model`, `model_source`, `model_reported_utc`.
States are `initializing`, `connected`, `disconnected`. A fifteen-second timeout
removes live status; inactive rows older than two minutes leave the display.
Session files are limited to 16 KiB in the UI reader. Malformed neighbors are
ignored. Client names, brand marks (driven by `client_name` only, never
`client_label`) and model labels are untrusted self-declarations, not
authentication information.

Model sources are `not_reported`, `agent_reported`, or `configured`.
`cutbridge_report_session` updates only the calling MCP session and never enters
the editor command queue. `--model` supplies a configured label. Neither changes
the client model. EOF closes the session; process crashes expire by heartbeat.

## Actions and parameters

- `batch` (connector 1.3.0): `{steps:[{action, params}], expected_revision, project_token?}`, 1 to 64 steps. `action` is one
  of the twenty edit actions in `BatchRules.StepActions` (`vegas/OutputRules.cs`; `schemas.BATCH_ACTIONS` on the server),
  `params` is that action's parameters without guards. All steps run in order inside ONE VEGAS undo block: success is one
  undo entry (`undo_last` of the batch job reverts all of it). A step that fails: the timeline is read while the block is
  open; unchanged, the block is cancelled; changed, the block is closed with its entry on top and `Project.Undo()` is the
  last VEGAS call of the job. The failed reply has `failed_step`, `failed_action`, `applied_steps`, `expected_revision`
  (= `revision_before`), `rollback`: `requested`, `not_needed`, `failed` (the undo could not be requested) or `unknown` (the
  timeline could not be read, or steps had completed without a change the revision shows, so nothing was undone; the batch's
  entry stays in Edit > Undo). Only `not_needed` has a `revision_after`: the connector does not read the timeline after an undo. The agent confirms with `get_project` that the
  revision is `expected_revision`; the batch is never replayed. After `not_needed` the previous job stays undoable; after any
  other failure `undo_last` is refused until the next mutation. A success always keeps its undo entry. Step fields: `event_index` and `project_token` are
  refused; events are targeted by `event_id`, or `$i.n`: event n of step i's result (`add_clips`: reply order; `split_event`:
  n=0 is the right part; `add_subtitles` and `add_generated`: the events made). `track_index` alone is read when the step runs:
  a step that inserts a track shifts the later indices.
- `bind_protection` (connector 1.5.0): `{project_token, expected_revision, generation, workspace, rules | exceptions | release, digests?,
  replace?}`, the ranges the connector must keep. `rules`: the whole list, at most 64, each `{id, mode, start, end, track_indices?,
  event_ids?, label?}` in timeline seconds. `replace: true` is needed when a list exists. `digests` `{rule id: digest}` confirms a range that
  changed since it was bound: without it a changed range is refused, never bound again in silence. Without `rules`, `exceptions`
  (`{id, rules, steps_sha256}`) adds one-use exceptions and `release` removes rules by id. See "Protected ranges".
- `protection_status` (connector 1.5.0): `{}`. State, rules with their bound and current digests and `intact`, exceptions with `used`,
  `project_path`, `project_token`, `revision`. Reads only.
- `preview_batch` (connector 1.4.0): the forecast behind `vegas_batch` `dry_run: true`. `{steps, project_token, expected_revision,
  media: [{path, video?: {seconds, width?, height?}, audio?: {seconds}}], preview_id}`. An action of its own, neither an edit nor
  a write: the server never sends `batch` for a dry run, and refuses one before queueing when the connector does not publish this
  action. The connector copies the timeline into plain objects, runs the steps on the copy with the parsers the edits use
  (`vegas/StepRules.cs`, `vegas/Preview.cs`) and reads the revision again (`timeline_unchanged`). It opens no media, adds nothing
  to the media pool, redraws nothing and leaves no undo entry; `media` holds what FFprobe read of files VEGAS has not opened.
  Result: `preview: true`, `applied: false`, `verdict` (`ready`; `partial`: something is named in a step's `unverified`; `blocked`:
  `blocked_step` has the reason, later steps are `not_evaluated`), `steps`, `duration`, `event_count`, `track_count`, `events`
  (`listed` with `before` and `after`, at most 100), `moves` (a ripple by its shift), `tracks`, `markers`, `regions`, `captions`,
  `envelopes`, `issues` (gaps, overlaps, events inside another, transitions without overlap, groups out of step: `introduced` with
  the step, `resolved_total`, `preexisting`), `timing_ms` and `limits`. Event names `$i.n` are the batch's own.
  Both `preview_batch` and `batch` accept `expected_protection` (16 lowercase hex digits). When present, the connector
  requires the active enforced generation to match before either action. A missing or changed binding stops the job.
  `preview_id` names the steps as sent, the project, its revision, any required generation and the size and modification time of the files. Passed with the
  real batch, it is recomputed by the server, which refuses a difference. It is neither a secret nor an approval, and optional.
  For previews and matching applications with imported or replacement media, both actions carry
  `file_guards: [{path, bytes, modified_ns}]` with decimal strings for size and modification time. The server checks them
  again after any busy wait. The connector checks them before forecasting or opening the edit's undo block. A missing
  or changed file stops the job. These wire guards compare metadata. Editorial plans separately verify declared
  SHA-256 digests in Python before preview and apply, up to 1 GiB of sources. Neither mechanism freezes a file while VEGAS reads it.
  Use a new preview after updating both components. Older builds reject the additional field.
- `ripple` (also a batch step): `{start, delta | close_gap: true, track_indices?, expected_revision}`. Events starting at or
  after `start` move by `delta` seconds on the chosen tracks (all tracks when omitted; then markers, regions and caption
  markers move too). `close_gap` closes the empty span around `start` exactly (from the events' own times, in ticks of 100 ns). A
  `start` less than half a frame from an event's edge means that edge. Refused, nothing changed: an event crossing `start`; a
  span to close that is not empty on the chosen tracks; a grouped event that would stay behind at or after the point (both named;
  one that ends before it stays, as the left half of a split does: VEGAS keeps both halves in one group); a locked event; a
  marker, region edge or envelope point strictly inside a removed span; track motion keyframes after `start` on a chosen
  track. A marker or region end exactly at the start of a removed span stays. The envelope points of a moved track move with
  it; its point at 0 s stays, as every track has one. Since 1.3.1, points at both ends of a removed span in the same
  envelope must have identical values and curves to merge. Otherwise the move is refused before editing.
  An off-grid `delta` is reported in `warnings`, not refused.
- `set_audio` with `duck` (expanded by the server): `{speech:[{start,end}] (file seconds), shift?, within?,
  depth_db -12, attack 0.15, hold 0.2, release 0.8}` becomes an `envelope` in `cutbridge/ducking.py` before submission:
  envelope times are timeline seconds, `shift` is the timeline time of file 0 s (as in `vegas_add_subtitles`), `within`
  cuts the speech, not the release after it. Over 500 points is refused. The server adds `trim_to_project: true` (connector
  1.3.0; left out for an older one): points past the project's end are dropped and the level reached there is kept.
  The submission receipt has `duck: {intervals, points}` before trimming. Since 1.3.1, the result (also in a batch step)
  reports `duck_intervals_applied`, the number of merged passages starting before the project ends. Later passages
  contribute no attack. If none qualify, the step fails before writing.

- `get_project`: `{offset?:0, limit?:500, track_indices?, start?, end?, detail?, event_ids?, summary?}`.
  `event_ids` (connector 1.4.0, at most 100) returns those events only; `events_not_found` counts the missing ones. `summary: true`
  (1.4.0) returns every track with its counts, start and end and no event. An older connector: `event_ids` is refused before
  queueing, `summary` is left out and the full reply comes back.
  Return project path, video width/height/fps, `project_token`, `revision`,
  tracks (each with `mute` and `solo`, which the revision covers) and events
  with `track_index`, `event_index`, `event_id`, name,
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
  include_audio?,name?,fade_in?,fade_out?}], insert_video_track?}`. All times are seconds. Start and
  offset >= 0, duration > 0. Video/audio tracks default to zero; these are
  indices among tracks of that type, not absolute project indices. Create missing
  tracks up to index 31. `insert_video_track` (optional, `0..track_count`, mutually exclusive
  with per-clip `video_track`, requires `expected_revision` and at least one clip with video)
  inserts one new video track at that absolute index and places the clips' video events on it
  (receipt adds `created_track`, `inserted_track_index` and `note`). Images may have an explicitly supplied duration. Preflight
  ALL clips before any timeline mutation. Add events; do not clear existing ones.
  Start/duration are kept as given; if a clip with video starts more than 0.01 frames off
  the project frame grid, the receipt adds `warnings` naming the nearest frame and the risk
  that VEGAS skips frame 0 and shows frame 1 first (the first 5 such clips, then one line counting the rest).
  When a failure occurs mid-loop after events were already added, those events
  stay on the timeline and the `failed` reply lists them under
  `result.added_events` (same item shape as the completed receipt).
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
  created, or restores the previous volume and cleared envelope points, and
  reports any rollback failure in `error`. The reply is read back from VEGAS.
- `set_event_speed`: `{event_id|indices, rate, include_group?}`, 0.1..4. Keeps
  the event's exact start, exact length (restored on any timecode drift) and
  first source frame. `Take.Offset` is stored in
  event time: the source position is `Take.Offset x PlaybackRate` (measured), so
  the tool rewrites the offset as `source / rate`. `get_project` `offset` and
  `edit_event` `offset` are source seconds for any rate. `include_group: true`
  also sets every event grouped with it (the sound added with a clip) in the same
  undo entry; every target is checked before any change, and a mid-group failure
  restores earlier targets to their exact previous rate, offset, length and
  start (reporting any rollback error in `error`). The receipt's `events`
  lists each changed event with its rate and source offset, and for audio events
  the `stretch_method` and `pitch_lock` read back from VEGAS (VEGAS keeps the
  pitch: live check 11).
- `set_event_motion`: `{event_id|indices, keyframes:[{time, x, y, width,
  height, interpolation?}], replace?}`. Source-pixel rectangles, origin top-left,
  times from the event start, first at 0, up to 16. Refuses to replace a
  non-default pan/crop unless `replace` is true. Every requested keyframe is
  matched against the keyframes VEGAS stored (distinct match within 0.0005 s)
  before any bounds are written; a failure restores the previous keyframes (and
  reports any rollback error in `error`), and successful values are read back.
- `add_clips` clip field `alpha?: none|straight|premultiplied` sets the media's
  `VideoStream.AlphaChannel` (shared by every event of that file). The receipt
  reports the resulting mode; `probe_media` reports the detected one.
- `get_project` `detail?: true` adds audio track volume and envelope, video
  track composite mode and level, and per-event motion keyframes. The revision
  covers track volume, envelope points and motion keyframes.
  Since 1.5.0 (capability `detail2`) each event also has `locked`, `group` (0: none; numbers are per reply), `fade_in_curve`,
  `fade_out_curve`, `resample_mode`, and `gain_db` and `normalize` for sound. Effects and generators have a `fingerprint`: two of them are
  equal when plug-in, bypass, settings and keyframes are, as far as VEGAS lets them be read. An effect that reads a colour table names its
  file in `lut_path`: the content can change under the same name, which no fingerprint shows.
- `list_effects`: `{kind?: video|transition, name?}`. Read-only. Without
  `name`: installed plug-ins (deduplicated by unique ID; VEGAS lists some under
  several folders) with `ofx` and a preset count. With `name`: its exact preset
  names; `parameters` stays null. Parameters exist only on an attached effect
  (an unattached `Effect` has no OFX object), so `add_effect` replies with them
  (`added_index` is the chain length before the add).
  With `event_id` or `track_index` instead of `kind` and `name` (`project_token`
  optional), it reads one chain: `{target, kind, effects: [{index, plugin, preset,
  bypass, ofx, parameters}], generator, project_token, revision}`. Parameters are
  read as in `add_effect` receipts, and an animated Double parameter adds
  `keyframes` `[{time, number, interpolation}]` (seconds from the event start, 64
  at most) and `keyframes_total`. `generator`, for an event only, is null unless
  its media is generated: `{plugin, preset, ofx, parameters, shared_by}`, where
  `shared_by` lists the `event_id` of every event with a take on that media.
  Audio plug-ins give `ofx: false` and `parameters: []`. A locked event can be
  read. No undo block, nothing written. Checked in VEGAS 23 on 2026-11-12
  (connector 0f9f3daa, [verification.md](verification.md)): a title, a solid
  colour, a still with keyframes and audio tracks. Not checked: a title typed
  in VEGAS (RTF not written by CutBridge).
- Audio effects: `add_effect`, `set_effect`, `remove_effect` and `list_effects kind=audio` accept audio events and audio
  tracks (`track_index` alone). Audio plug-ins are DirectX/VST, not OFX (probe 2026-10-22: 51 installed; Track
  Compressor on a track and on an event took a preset, read it back as the current preset, bypassed and was removed), so
  `parameters` are refused for them: presets only. A new audio track already holds Track Noise Gate, Track EQ and Track
  Compressor. The revision covers audio event chains and, for effects whose parameters cannot be read, the current
  preset name. `get_project detail` lists the chains of audio events and audio tracks.
- `add_effect`: `{event_id|indices | track_index alone, plugin, preset?,
  parameters?:[{name, number|boolean|choice|color|point|keyframes}]}`. Appends
  the plug-in to the event's or the track's chain, applies the exact
  preset, then OFX parameters; `keyframes` `[{time, number, interpolation?}]`
  animate Double parameters, times in seconds from the event start (measured).
  The connector works through the effect VEGAS stored last in the chain: on a
  track, the object `AddEffect` returns took a preset but failed later reads
  with `E_FAIL`. A failure inside the undo block removes the effect it added.
  Parameters also take `text` (string parameters, such as a file path).
  `allow_heavy?: false`: above 1080p, Denoise, AI Dehaze and Motion Blur are
  refused unless it is true (measured in UHD: 1 % of 4 s in 5 min 40 s; 57 % of
  2 s after 90 s; Motion Blur gave no frame and no progress for 6 minutes, so
  `cancel_render` could not stop it). The approval card lists such effects
  (`heavy_effects`).
- `remove_effect`: `{event_id|indices | track_index alone, index, plugin}`.
  Removes effect `index` only if it is still the named plug-in.
- `edit_event` also takes `fade_in_curve`/`fade_out_curve` (`linear|fast|slow|smooth|sharp`),
  `resample_mode` for video events (`project|smart|force|disable|optical_flow`; `disable` shows each source frame as is,
  without blended ghost frames on slowed or rate-mismatched footage) and, for audio events, `gain_db` (-60..0: VEGAS refuses a positive event gain, measured 2026-10-22; raise a quiet clip with `normalize`; the
  event's own gain: VEGAS stores one value for `FadeIn.Gain` and `FadeOut.Gain`, measured) and `normalize`. The receipt
  reads every one of them back. The revision covers curves, gain, resample mode and normalize.
- `set_project` also takes `render_quality: draft|preview|good|best` (VEGAS's scaling quality for footage resized to
  the project; read back and covered by the revision). `get_project` reports it under `video`, with `markers`
  (counts, bpm, beats per measure; with `detail`, up to 500 markers and regions).
- `set_markers`: `{markers?:[{time, label?}], regions?:[{start, duration, label?}], replace?, bpm?, beats_per_measure?}`.
  `replace` clears every marker and region first. Markers, regions and the ruler tempo are covered by the revision.
- `add_generated`: `{kind: text|solid, start, duration, video_track?, insert_at?, name?, text?, font?, size?, preset?,
  parameters?}`. Creates VEGAS's own Titles & Text or Solid Color media and an event on the typed video track (counted
  like `add_clips`, new tracks below the existing ones), or on a new video track inserted at absolute `insert_at`
  (`0..track_count`, mutually exclusive with `video_track`, requires `expected_revision`; receipt adds `created_track` and `note`). Titles & Text stores its text as RTF: plain text was accepted but
  rendered nothing (probe 2026-10-21), so `text` is written as RTF with `font` (default Verdana) and `size` in points
  (default 48), braces and backslashes escaped and non-ASCII characters as `\uN?`. The size is not in pixels: at
  3840x2160, 120 gave letters about 980 px tall (45% of the frame), so 24 is about 9% (measured 2026-10-22, one
  resolution only). `parameters` (same kinds as
  `add_effect`, validated before writing) style the generator: TextColor, Location, Alignment, Scale, Outline*, Shadow* for titles. A failure removes the event, the generated media from the media pool and any track created. The
  generator's settings are covered by the revision.
- `add_generated`, `snapshot` and `preview_effect` are refused, with nothing changed, while VEGAS's preference "Close media
  files when not the active application" is on (read at the call). Measured 2026-10-22 with VEGAS in the background:
  snapshots failed after about 20 s each, and `add_generated` in an empty project left VEGAS spinning one core and
  unresponsive until it was killed. The panel's Keep media open turns the preference off.
- `snapshot`: `{shots:[{time, path}]}` (at most 16; the server chooses new `.png` paths in the media cache). Each is
  `Vegas.SaveSnapshot` at the project size, without a render. Read-only for the timeline; the play cursor is put
  back. Measured: frames came out entirely black unless `vegas.UpdateUI()` ran after the timeline changed, so it runs
  first and a uniform image (luma spread under 1 on a 32x18 grid) or a frame whose 32x18 RGB grid repeats the
  previous snapshot batch after a timeline revision change or at another timestamp is retaken once (seeking the
  play cursor and calling `UpdateUI()`); `uniform` reports what is left.
  Measured 2026-10-22: with VEGAS's preference "Close media files when not the active application" on and VEGAS in
  the background, every shot blocked the UI for about 20 s and returned `Failed` without a file, even with only a
  title on screen; with the preference off, two 4K shots took 1.2 s. The first shot without a file ends the job: the
  reply gives `skipped` (times not tried) and a `hint` naming the preference when it is on.
- `open_project`: `{path, discard_changes?}`, a `.veg` other than the open one. `ReadProject` reads it first without
  opening it (267 ms in the probe) and the job is refused when any of its media is missing or unreadable, because VEGAS
  would stop on its modal missing-media dialog. Unsaved changes are refused unless `discard_changes` (only the user can
  ask; they are dropped with `NewProject(false, false)`). `Vegas.OpenProject` then opened the probe project in 315 ms
  without a dialog. The project token is renewed; the reply gives the path, video settings, duration, counts and the new
  revision. Not recorded: `undo_last` cannot revert it.
- `replace_media`: `{items:[{event_id, path, offset?}]}` (at most 256; `offset` in source seconds, default the event's
  current one). Each event gets the file as a new take, which VEGAS makes active; the source offset is set (a new take
  starts at 0) and the old take is removed. Probe 2026-10-22: VEGAS rescaled the pan/crop box to the new source size
  (640,360-1920,1080 on 2560x1440 became 960,540-2880,1620 on 3840x2160), so the framing is kept, and another event on
  the old media was left alone. `Media.ReplaceWith` is not used (E_UNEXPECTED on a shared media). Every item is checked
  first (media readable, the event's stream type present, source long enough); a failure while adding takes puts every
  event back on its old take (including removing any take partly added by a throwing `AddTake`, and reporting any rollback error in `error`); an old take that cannot be removed stays inactive and is listed in `old_takes_kept`. The
  receipt gives each event's old and new path, offset and pan/crop box before and after.
- `set_event_velocity`: `{event_id|indices, points:[{time, speed, curve?}], replace?}`, a speed ramp (VEGAS's velocity
  envelope) on a video event whose playback rate is 1. `speed` is -1..10 (1 normal, 0.25 slow, -1 reverse), `time` from the
  event start, the first point at 0. Probe 2026-10-22: a new envelope holds one point (0 s, 1, smooth); the source position
  follows the integral of the speed (four snapshots of a 1 / linear 0.25 / smooth 2 ramp matched it within one source
  frame). After setting, the connector samples VEGAS's curve every 1/120 s and refuses (and undoes) a ramp that would read
  before the file's start or past its end. The receipt gives the points, `source_end` and `source_seconds_used`, and warns
  that grouped audio keeps its speed. `preflight` checks ramped events the same way; the revision covers the points.
- `set_track_motion`: `{track_index, keyframes?:[{time, x, y, width, height, interpolation?}], replace?, composite_mode?,
  composite_level?}` on a video track. Keyframe times are timeline seconds, the first at 0; x and y are project pixels from
  the centre with y up, width and height project pixels (the full frame is the project size): measured, 640x360 at x 500,
  y 250 drew a picture in the top right of a 1920x1080 project. `composite_mode`: normal, add, subtract, multiply, screen,
  overlay, hard_light, dodge, burn, darken, lighten, difference, cut. The revision covers the track motion keyframes.
  VEGAS gives track motion only inside an open undo block, so the connector reads it inside the action's guard, and
  `get_project` and the revision read it inside a cancelled block that leaves no undo entry (probe 2026-10-22).
- `add_adjustment_track`: `{name?, index?}`. By default VEGAS puts it at index 0 (measured), so every other track index moves down by one;
  optional `index` (`0..track_count`, requires `expected_revision`) inserts it at that absolute track index.
  Effects added to it with `add_effect` (`track_index`) apply to every track below (measured: Brightness and Contrast
  "Very Bright" raised the picture's mean luma from 80 to 143). `get_project detail` marks it `adjustment`.
- `set_captions`: `{captions?:[{time, text, kind?}], replace?}`, closed captions as command markers: `cea608` (CEA-608
  CC1, default), `windows_media` (both measured: added and read back) or `text` (VEGAS's Text command marker, not probed). They are carried by formats that support
  them and are not drawn in the picture. `replace` clears every command marker first. `get_project` reports
  `caption_count`, and with `detail` the captions; the revision covers them.
- `add_subtitles`: `{cues:[{start, duration, text}], video_track?, insert_at?, font?, size?, parameters?, name?}` (at most 500 cues;
  the server builds them from `vegas_add_subtitles`: SRT, shift, within, word groups, wrapping, style). One Titles & Text
  event per cue, made like `add_generated` (RTF text, then `parameters` on each generator), in one undo block. Without
  `video_track` or `insert_at`, a new video track named "CutBridge Subtitles" is created at index 0 so the titles draw over the footage
  (typed tracks are otherwise added below the others) and every other track index moves down by one; `insert_at` (`0..track_count`,
  mutually exclusive with `video_track`, requires `expected_revision`) inserts that new subtitle track at an explicit absolute index. `video_track`
  names an existing non-adjustment video track instead; it is refused before any change when one of its events
  overlaps a cue. Cues must be in chronological order (out-of-order cues are refused as out of order, not as an overlap) and must not overlap (two titles overlapping on one track crossfade); the
  server shortens overlaps first. A failure removes the events added, their generated media from the media pool and the track created. Refused while "Close
  media files when not the active application" is on, like `add_generated`. The receipt gives `track_index`,
  `created_track`, `added`, each event's `event_id`, `start` and `duration`, and the first title's parameters read
  back. The size counts against the frame's short side (unchanged in landscape; on a portrait frame the title is drawn
  at `size` x width / height, the pixel size of a landscape frame that wide, given as `size_drawn`), and a line wider
  than 90 % of the frame (measured with GDI, calibrated on VEGAS 23) is broken further at spaces (`refitted` counts
  those cues); the server's breaks are kept. A block whose estimated height would take it past the frame's top or
  bottom edge has its `Location` y moved just enough to stay 2 % inside (`moved` counts those cues). Checked in VEGAS 23 on 2026-11-12: index 0, and `Location` y counts
  from the bottom (`bottom` at y 0.15 drew at 0.85 of the height from the top). The size and refitting rules were
  checked in VEGAS on 2026-11-13 (connectors 186d092c, then 9587f3bc for the move of tall blocks).
- `generate_proxies`: `{paths}`, video files already in the project. `Media.GenerateVideoProxy` returned in 19 ms and
  VEGAS wrote `<file>.sfvp0` next to the source in the background (3.9 MB for a 0.5 s 4K clip). Renders use the originals.
  It is a write (the files appear next to the sources) but not a timeline change. When a later file fails after earlier
  proxies were already started, the `failed` reply lists them under `result.started` (same `{path, proxy, exists}` item shape as the completed reply).
- `new_project`: `{discard_changes?}`. `Vegas.NewProject(false, false)`: no dialog (measured, about 0.1 s). Refused
  when the open project has unsaved changes unless `discard_changes` is true, which only the user can ask for. The
  project token is renewed; the new project has VEGAS's defaults (1920x1080 at 29.97 in the probe), so call
  `set_project` next. It is not recorded: `undo_last` cannot revert it.
- `preflight`: `{renderer?, template?}`, read-only (`renderer` and `template` must be supplied together, or neither). Findings `{severity: problem|warning, code, message, track_index?, event_id?, start?, end?}`
  (at most 200; `problems` and `warnings` count all of them), with `ok` false on any problem. Problems: `gap` (no visible
  normal-composited (`SrcAlpha`/`SrcAlpha3D`) video event, on unmuted non-adjustment tracks, covers a stretch longer than half a frame:
  the render is black there; `Multiply` and other blend/mask tracks do not cover a gap beneath them), `multiply_gap` (a visible `Multiply`
  track has no event over covered footage below: VEGAS renders black there),
  `media_offline`, `source_overrun` (the event needs more source than the file holds, including sampled speed ramps),
  `track_motion_template_size` (when `renderer`+`template` are given, or on the approval card: the render template size differs from the
  project size and a visible video track has custom Track Motion, which VEGAS evaluates in output units).
  Warnings: `unreadable_velocity` (VEGAS failed to read or sample an event's velocity envelope, so `source_overrun` was not checked for it),
  `template_size_mismatch` (render template size differs from project size without custom Track Motion),
  `unreadable_track_motion` (Track Motion could not be read while checking a mismatched template size),
  `transition_without_overlap` (the phase 0 rule, for every fade with a transition), `blended_frames`
  (possible blending on an unmuted video event on an unmuted, non-adjustment track with positive composite level),
  `foreign_size_box`
  (a pan/crop keyframe box anchored at 0,0 of exactly 1280x720, 1920x1080, 2560x1440, 3840x2160 or 7680x4320 on a source
  of another size: the full frame of another source, the signature of keyframes written for another file; a centred box
  of a standard size is a chosen zoom and is not reported), `heavy_effect`, `close_media_preference`. The approval
  card runs preflight with the render template's dimensions and shows the problem count and first problem (or an orange
  error warning when preflight fails, with `render.preflight` carrying `problems: null, warnings: null, first_problem: null, error`);
  the waiting `render` reply carries the same summary under `render.preflight`. Audio is not checked.
  The `blended_frames` warning applies to `project`, `smart` and `force` when playback rate differs from 1 by more than
  0.0005 or the source frame rate differs from the project rate by more than 0.2 % (60 vs 59.94 fps is within tolerance).
  The rule uses the project rate even when a render template is supplied. For `project`, the effective inherited setting
  is unknown. The warning does not measure rendered frames or make `ok` false.
  Since 1.4.0 the result names its `action`, `renderer`, `template` and `project_fps`: `cutbridge_quality_check` joins it to a render
  only when the project token, revision, renderer and template agree.
- `preview_effect`: `{event_id|indices, plugin, presets?, parameters?, times, paths}` (server side: 1 to 3 times inside
  the event, at most 6 presets, one new `.png` path per time for the reference and then for each preset, or once for the
  plug-in's defaults without presets). Reference snapshots first; then, for each preset, the plug-in is added at the end
  of the event's chain, configured, snapshotted at the same times and removed. Nothing is committed: the undo block is
  cancelled once the timeline is back to its revision (`timeline_unchanged` reads it again). A failed snapshot stops the
  job with the snapshot `hint`; heavy plug-ins are refused above 1080p (a frame may never come while VEGAS is held).
  It is a write (refused after a project open or close, and an interruption is reported as an unknown effect) but not a
  recorded mutation: `undo_last` ignores it, and the change events it raises make `undo_last` of the previous job refused.
  When the job is completed, `cutbridge_job_status` adds `comparison.rows`: per preset the mean SSIM against the reference
  at 960x540, `strength` (1 - SSIM), `identical` (SSIM at least 0.9995) and the mean change of luma, saturation and
  sharpness (frame_stats). The server reads only its own `preview-*.png` files from the media cache.
- `set_effect`: `{event_id|indices | track_index alone, index, plugin, preset?,
  parameters?}`. Changes an effect already in the chain, guarded like
  `remove_effect` (index plus the plug-in name read from `get_project`
  `detail=true`). Parameter names, types, choices, colour channels and keyframe
  times/interpolations are validated up front before applying the preset or any
  parameter (same kinds as `add_effect`). A runtime VEGAS failure while setting
  a later parameter leaves the earlier ones applied; the failure reports
  `revision_after`. The receipt lists the chain and the effect's parameters read
  back.
  With `generator: true` instead of `index` (an event only, by `event_id` or
  indices; `include_shared?`, `text?`, `font?`, `size?` with the bounds of
  `add_generated`), it changes the event's generated media in place: a title's
  text and style or a solid colour. `plugin` must be the generator's name (read
  with `list_effects event_id`). Order: preset, then `text`, then `parameters`.
  `text` is written as RTF like `add_generated`, keeping the current font and
  size unless `font` or `size` is given; they are read back only from a text
  CutBridge wrote (`OutputRules.TitleStyle`), otherwise the call is refused and
  asks for both. A raw `Text` parameter that is not RTF (`{\rtf`) is refused. A
  media shown by several events (all takes counted) is refused with their
  `event_id`s unless `include_shared: true`. The event's length, fades, effects,
  pan/crop and the parameters not named are not touched. The receipt is the
  event's, plus `generator`, `parameters`, `shared_by` and `shared_events`.
  Parameters are validated up front before applying the preset, `text` or any
  parameter; a runtime VEGAS failure keeps what was already set, as above. Checked in VEGAS 23 on
  2026-11-12 (connector 0f9f3daa, then f1eae2e0 for the solid-colour refusal;
  [verification.md](verification.md)): text, font and size, parameters, a solid
  colour, refusals and shared media. Not checked: a `preset` on a generator, a
  title typed in VEGAS, keyframed generator parameters, a render of an edited
  title.
- `set_transition`: `{event_id|indices, side: in|out, plugin, preset?,
  duration}`. Sets that fade's length and attaches the transition. Between two
  shots the events must overlap by `duration` (lengthen the outgoing one with
  `edit_event`); without overlap it blends with the tracks below. The receipt's
  `warnings` says so when no other event on the track covers the whole fade.
- `get_project` `detail` also lists event and video-track `effects` (plug-in,
  preset, bypass), `transition_in`/`transition_out` and, for an event on
  generated media (a title, a solid colour), `generator {plugin, preset}`. The revision covers
  effect plug-ins, bypass, parameter values and transitions, not preset names.
- `save_project`: `{path,overwrite?:false}`. Require an absolute `.veg` path,
  refuse an existing file unless overwrite is explicitly true. A project file
  read by `merge_project`, and the file the open project had when it was merged
  into, are refused even with `overwrite=true` until another project is opened.
- `merge_project`: `{path}`, an existing absolute `.veg` other than the open
  project. VEGAS reads it in the background (`Vegas.ReadProject`, about 0.1 s,
  no dialog even when media is missing); it is never saved and is closed at the
  end of the job. Measured on 2026-10-18: `TrackEvent.Copy` and moving an event
  between projects fail with `E_UNEXPECTED`, with or without
  `CreateBackgroundProjectActiveState`, and with the source active the open
  project cannot be edited. So each event is rebuilt after the end of the open
  project, video track n of the source onto video track n here and audio
  likewise (missing tracks are created), keeping the source's gaps, in one undo
  block: takes (same file and stream, offset, name, active take), start,
  length, name, mute, loop, rate, fades (length, curves, gain, transition with
  its parameters), pan/crop keyframes, video event options, audio event options
  (normalize, phase, channels, stretch and pitch), event effects (plug-in,
  bypass, preset, every OFX parameter value and keyframe), generated media
  (titles, solid colours) recreated from their generator, and video/audio
  groups. A file new to the open project also gets the source's alpha mode and
  media effects. Refused before any edit: missing or unreadable source media
  (relink and save the source in VEGAS first), more than 32 video or audio
  tracks, or more than 2000 events. A failure removes every event, group and
  track the job added. What is not rebuilt is counted in `warnings`: track
  envelopes, compositing and effect chains that differ, adjustment tracks,
  track groups, markers, regions, command markers, event envelopes, settings
  of non-OFX effects without a named preset, and any parameter or option that
  differs and VEGAS refused (a setting is written only when it differs: VEGAS
  23 refuses some setters even for the current value). A source setting VEGAS
  refuses to read has no value to carry and is skipped silently (measured:
  `FormantLock` and `FormantShift` of an Elastique "Efficient" audio event,
  `ClassicAttribute` of an Elastique event). A different frame size
  or frame rate is also a warning. Fade envelopes are not carried over and not
  reported: VEGAS 23 refuses to read `Fade.Envelopes` (`E_FAIL`).
  Measured in VEGAS on 2026-10-18 with two saved projects (7 then 5 events):
  names, times, gaps, source offsets, rate, fades and curves, pan/crop
  keyframes, effect parameter values and groups matched the source; one
  Ctrl+Z removed the second merge entirely; both source files were refused as
  save targets and kept their SHA-256.
  The receipt has `source`, `offset` (seconds), `created_tracks`,
  `added_events` (`event_id`, indices, type) and `source_video`. Like
  `add_clips`, it opens media in the pool before editing, so VEGAS reports a
  change after the job and `undo_last` is then usually refused; Ctrl+Z in VEGAS
  removes the whole merge.
- `render`: `{path,renderer,template,start?:0,duration?,overwrite?:false}`.
  Require an absolute output path and exact installed renderer/template.
  Render `[start, start+duration)` or the project. `RenderArgs.UseSelection`
  stays false: when true, VEGAS renders the UI selection and ignores the region.
  Refuse overwriting by default. Since 1.4.0 the receipt names its `action`, `renderer`, `project_fps` and
  `file: {bytes, modified_ns}`, read once the file has its final name. The receipt adds `template` (name, width,
  height, fps, video codec) and `warnings`: template frame rate or size unlike
  the project, or video sources faster than the render (a 60 fps capture
  rendered at 29.97). The render is written to
  `<name>.cutbridge-<job>.partial.<ext>` beside the output and moved to the
  final path only when VEGAS reports Complete, the file is not empty (a 0-byte
  Complete fails the job: MAGIX HEVC did that, measured 2026-10-22), and its
  container header/structure is readable (checked for `.mp4`/`.m4v`/`.mov`,
  `.avi`, `.mkv`/`.webm`, and `.mxf`, retrying briefly if held by a scanner; a file
  still held is accepted, a lock not being a broken file). Side files
  the template wrote under the temporary name (XAVC S `...partialM01.xml`) are
  renamed after the output on success and removed on failure. Without `overwrite`, the move
  refuses an existing file on every attempt: a file created at the final path
  during the render or between retries is not replaced, the job fails, and the
  finished render stays at the `.partial` path. With `overwrite=true`, an
  existing file is replaced with `File.Replace`. `replaced_existing` reports
  whether a file was actually replaced. The receipt keeps `path` as the final path and adds `replaced_existing`,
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
input deletion is exposed (`merge_project` reads another project and adds to
the open one). `cutbridge_download_asset` writes new files only: its
destination must have an allowed media, subtitle, font or LUT suffix (never
`.exe`, `.dll`, `.cmd`, `.json`, `.zip`, a name with `:` or no suffix), and the
destination and its sidecar must not exist.

## Python-side rules

- Paths: absolute only (the connector applies the same rules, including
  `CUTBRIDGE_UNC_HOSTS`). Device paths (`\\?\` and `\\.\`) and UNC
  paths are refused before any disk access, except UNC hosts listed in
  `CUTBRIDGE_UNC_HOSTS` (comma-separated names; no `host@port`, `@SSL` or
  `DavWWWRoot`). `CUTBRIDGE_OUTPUT_ROOT`, when set, confines every output path
  (render, save, download) even with `overwrite=true`. Mailbox and session
  files are operational data and stay in `CUTBRIDGE_HOME`.
- Outputs in the CutBridge folder are refused before queueing, links resolved:
  save, render, download, interpolation, mastered audio, saved sheets, bakes
  and VEGAS proxies (written next to their file). Exception: a
  `CUTBRIDGE_OUTPUT_ROOT` that names a subfolder of it, for that subfolder
  only. An output's parent folder must exist, or be a `sources`, `fx`,
  `sketches` or `exports` folder to create in an existing one.
- Media cache folder, first match: `CUTBRIDGE_CACHE_DIR` (created when its
  parent exists, refused inside the CutBridge folder; the user's own choice, so
  it may lie outside `CUTBRIDGE_OUTPUT_ROOT`); `<root>\cutbridge-media-cache`
  when `CUTBRIDGE_OUTPUT_ROOT` is set (the root must exist, and a cache folder
  that resolves outside it, a link, is refused, on cache hits too);
  `media-cache` next to a mailbox kept outside the CutBridge folder;
  `CutBridge\cache` in the user's profile for the default mailbox. Never
  AppData by default: VEGAS writes the snapshots there, and packaged clients
  redirect AppData. `cutbridge_status` reports it as `cache_dir`, or says why
  the setting is refused in `cache_error`. `add_clips` and `replace_media`
  refuse a file of the cache before queueing: it would be deleted later.
- Media cache lifetime: files unused for `CUTBRIDGE_CACHE_DAYS` days (30 by
  default, 0 for no age limit, any other value counts as the default) go
  first, then the least recently used until the folder fits 512 MiB. It runs
  after a new result is stored and before `snapshot` and `preview_effect`,
  whose pictures VEGAS writes. Staging files a crash left go after an hour.
  Only names the server chose are ever deleted.
- Media cache: each build writes under its own staging name. An image gets its
  cache name only when complete (a hard link that never replaces a concurrent
  builder's image), then its metadata by an atomic replace. Two processes
  building the same entry both succeed; a reader never sees a partial image.
- Transport: one JSON-RPC message per line, up to 1 MiB; JSON-RPC batches are
  accepted; output is ASCII-escaped. Request files stay under 256 KiB. Every
  tool carries MCP annotations; media tools are not read-only because they write
  cache files. `cutbridge_extract_frame` and `cutbridge_contact_sheet` also
  return an image content block when the image is 1 MiB or smaller.
- Numbers: integers may be sent as `2.0`; times and durations are capped at
  2,592,000 s; `event_id` must fit an `Int64`.
- Media inspection: `check_render` reports `container_duration`,
  `decoded_seconds`, `decode_errors`, black intervals (default threshold: half a
  frame), loudness, `problems`, `warnings` and `ok`. `av_end_delta_seconds` is the
  first audio stream's end minus the first video stream's end (start time plus
  duration), or null when unavailable. By default an absolute difference up to
  0.04 s passes, over 0.04 through 0.1 s warns, and over 0.1 s fails. Missing
  timing on an A/V file warns. Single-stream files need no comparison.
  `expect.max_av_end_delta_seconds` replaces both thresholds with one limit
  and requires both endpoints. An excess or missing endpoint fails the check.
  `thresholds.warn_av_end_delta_seconds` is null with this override.
  A render is clean only when
  `ok` is true and no black interval lies outside `expect.allowed_black`
  (`[{start, end}]`, planned black such as a fade-out, each with `end` greater
  than `start` or the call is refused before decoding; the parts outside make a
  problem counted over all of them, and the first 200 are listed under
  `unexpected_black` with `unexpected_black_total` and
  `unexpected_black_truncated`). `background: true` runs
  the same check as a job of the server process (kind `render_check`, one at a
  time, polled with `job_status`; its reply's `result` is the check; a check
  whose thread stopped or passed its deadline is reported failed, never
  replayed). `expect` adds problems for
  `lufs_min`/`lufs_max`/`true_peak_max`, for `cuts` (hard cuts expected at those
  times: FFmpeg `scdet` at threshold 6, one frame either way; each appears under
  `cuts` with the change found or null) and for `frames` (`{time, min_luma?,
  max_luma?, max_white_percent?}` measured like `frame_stats`, listed under
  `frames`). Thresholds come from the caller.
- Analysis tools (Python only, no VEGAS job): `frame_sheet` (chosen frames from
  several files, 16:9 cells, labels drawn from a text file with expansion off;
  `guides` drawn on each picture after its crop, from the caller's shares only;
  optional `output` `.jpg`/`.jpeg` writes a new copy outside the cache using the
  usual output-path rules, as `contact_sheet` also accepts), `contact_sheet`
  (with optional `fps` 1 to 30, mutually exclusive with `count` and at most the
  file's frame rate: up to 36 consecutive frames from `start` selected by
  decoded timestamp rather than the `fps` filter, refusing ranges with no video
  frame; adds `fps`, `next_start` or null for lossless chaining, `levels_db`
  per-tile dBFS RMS over `[time, time + 1/fps)` on audio stream 0 when sound is
  present, and a single-string `notes` line explaining `levels_db` or the lack
  of an audio stream; `fps` is part of the cache key, and replies without `fps`
  are unchanged),
  `detect` (`scdet` scene changes and one- or two-frame shots, or `silencedetect`
  silences), `beat_grid` (standard-library port of the montage scripts'
  `beat_grid.py`: 8 kHz mono, 40-160 Hz and 40-4000 Hz onsets from 40 ms windows
  every 5 ms mixed 0.6/0.4, autocorrelation for the period, folding for tempo and
  phase, beat times shifted 35 ms for the window: 2 ms off on synthetic kicks) and
  `compare` (per-frame SSIM against the decoded frame of `reference` closest to
  `reference_time`, reporting `reference_observed_time` and a margin, and
  refusing any `showinfo`/SSIM frame-count or index mismatch) and
  `transcribe` (FFmpeg `whisper` filter on 16 kHz mono, `format=srt` written
  under the cache's staging name, parsed, `start` added back; the model path
  must exist and contain no quote, and its size and date are part of the cache
  key). Their results are cached like the other media tools.
- Effects preview (Python only, no VEGAS job): `cutbridge_fx_preview` loads
  effect folders (`effect.json`, `shader.hook`), checks every value against the
  effect's own schema, writes the shader under the cache's staging name and runs
  FFmpeg's `libplacebo` in the cache folder, so the filter names the shader
  without a path. FFmpeg exits 0 when a shader does not compile: the call fails
  on libplacebo's log instead and publishes nothing. `cutbridge_fx_preview`
  also returns an image block when the strip is 1 MiB or smaller. With `output:
  clip` it writes an H.264 clip (`kind: video`, at most 600 frames) under the
  cache's staging name, checks its frame count and publishes it like an image;
  a clip is never sent as an image block. `beside.path` is checked like
  `source` and only read. The checks and observations come from grey copies
  and FFmpeg `psnr`/`ssim` statistics written under the same staging name and
  deleted with it. Format and rules: `docs/effects.md`.
- Effects bake: `cutbridge_fx_bake` checks every requested range before any
  work (effect, values, range inside the source, constant frame rate, free
  space, `output_dir` not the media cache or inside it), then writes one clip per range:
  H.264 (`h264_nvenc`, else `libx264`), 8-bit 4:2:0, video only, the source's
  size and nominal frame rate, frames stamped by rank, the source's own colour
  tags and none when it has none. A clip is staged under a hidden name in
  `output_dir`, checked (frame count, colour tags), then given its name
  `<source name>.fx-<12 hex>.mp4` by a hard link that never replaces a file, and
  its receipt `<same>.json` after it. The 12 hex digits come from a key of the
  source (path, size, date), the range, the shader text with its values and the
  FFmpeg version, so the same request finds its clip and renders nothing. The
  source is never written.
- Formats known to open a modal VEGAS dialog (PNG in MOV, QuickTime Animation,
  VP9 with alpha) are refused before import by `add_clips` and `probe_media`
  when ffprobe is available.
