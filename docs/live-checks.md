# Live checks: one VEGAS session

Everything the offline tests cannot prove, in the order to run it. Record each
result (passed, failed, not run) in `docs/verification.md` with the VEGAS build,
the connector DLL SHA-256 and the CutBridge version. Simulated test results are
never reported as tested in VEGAS.

## Before opening VEGAS

1. VEGAS closed. `python -m unittest discover -s tests -v` and
   `scripts/Test-Vegas.ps1` are green.
2. `python scripts/make-live-fixtures.py` writes the test media to
   `CutBridge\checks\live-fixtures` in your profile (about 60 MiB; `fixtures.json`
   lists sizes and SHA-256). Use a short output folder outside the CutBridge
   folder, such as `CutBridge\checks\live-out` in your profile (`live-out` below).
3. `scripts/Install-Vegas.ps1` (check 1 below). If it warns that other accounts
   can write to the mailbox, note it; fix with a private folder (`CUTBRIDGE_HOME`).
4. Open VEGAS, File > New (empty project), open Tools > Extensions > CutBridge.
   Keep the CutBridge window visible: its activity log carries the probe lines
   (`DPI probe`, `RenderProgress thread`, cancel-button probe).
5. `python -m cutbridge --status` reports `ready` and the same `home` as the
   window footer. Ask the agent to follow `docs/agent-usage.md`: one job at a time,
   poll to a terminal state, never replay a failed job.

Fixtures (in `live-fixtures`): `clip_a.mp4`, `clip_b.mp4` (5 s, 30 fps),
`clip_1080p60.mp4`, `dual_audio.mp4` (silent first stream, tone second),
`vfr.mp4`, `long_clip.mp4` (600 s), `black_flash.mp4`, `truncated.mp4`,
`png_in_mov.mov` (a format that opens a modal dialog), `still.png`,
`existing_render.mp4` and `readonly_render.mp4` (files to overwrite), `probe100/`.

## Checks

| # | Check | How | Expected |
|---|---|---|---|
| 1 | Install and reinstall (VEGAS closed) | Run `Install-Vegas.ps1`, then again. Open the DLL in an exclusive handle (a second VEGAS, or `Install` while VEGAS runs) and run it a third time. | Second run: "Already installed", no new backup. Third: "CutBridge.Vegas.dll is in use", no backup, hash unchanged. |
| 2 | Start paths | Menu entry, then `Start-Vegas.ps1`; rename `CutBridge.home` and open the window; start a second window/VEGAS. | One window. A renamed sidecar shows its cause in the hero text. A second start names the other process id. |
| 3 | Status and token | `python -m cutbridge --status` (exit code), Disconnect then Start, read `project_token` before/after; submit a request written before the start. | Exit 0 when ready; token changes; the old request is refused as stale. |
| 4 | Render over an existing file (REL-01) | Copy `existing_render.mp4` to `live-out`, note its SHA-256 (`Get-FileHash`). Render onto it with `overwrite=true` and `vegas_cancel_render` at about 50 %; list the folder. Repeat with a complete render. Repeat onto `readonly_render.mp4`. | Cancelled: hash unchanged, no `.partial` file. Complete: file replaced, `replaced_existing: true`. Read-only: failed reply, no `.partial`. |
| 5 | Cancel probe (REL-15) | Start a long render, cancel. Repeat with another window that has a Cancel button open (File > Open). Read the probe lines. | Render stops. The log lists window class, title and control ID of each Cancel button found: copy them into the record. The other window is not pressed. |
| 6 | Rollback (REL-09/10/11) | Measure `UndoBlock.Cancel` on an empty project (revision and Undo entry before/after). `add_effect` with an unknown parameter; `undo_last` of the previous job after a failure; `set_event_motion replace=true` with a rejected keyframe. | `revision_after == revision_before` after the failed effect and the chain count is unchanged. Record whether `Cancel` really rolls back. |
| 7 | Dense timeline (REL-05) | Add 500+ events with keyframes (several `add_clips` calls), then `get_project detail=true`, default page and paged. | Reply under 1 MiB or a clean `oversize` failure; `next_offset` works; the connector keeps running. |
| 8 | Missing Media dialog (REL-13) | Save a project using a temporary copy of `clip_a.mp4`, close it, delete the copy, reopen the project in VEGAS and leave the dialog open. Submit a request, read `cutbridge_status`. | Record: does the timer claim the job, what does the heartbeat and `status` say (`uncertain` expected). Close the dialog and confirm recovery. |
| 9 | Tracks and audio (PROTO-01/03) | `add_clips` with `audio_track: 2` on 1 video + 2 audio tracks (and one adjustment track); omit `include_audio`; `fade_in` on a clip. | Track indices behave as documented in the schema; audio included by default; the fade appears on the video and the audio event. |
| 10 | Network paths (SEC-03) | `probe_media` and `render` with `\\host\share\a.mp4`, `\\?\C:\...`, `\\.\pipe\x`, `//host/share/a.mp4`. | All refused before any disk access. A local `C:\...` path still works. |
| 11 | Time and frame rate (REL-21) | Render a 29.2 s region at 29.97 and count frames against the receipt; `set_project fps` on a populated timeline; speed 0.5 on a clip with a tone and measure pitch; add `vfr.mp4`. | Frame count matches; record any drift, pitch change and VFR behaviour. |
| 12 | Render checks (BUG-05/06/07) | `cutbridge_check_render` on a render containing `black_flash.mp4`, on `truncated.mp4`, on `dual_audio.mp4`. | One-frame black interval found; truncated gives `ok: false`; second audio stream reported with a warning. |
| 13 | Probe 100 files (PERF-03) | `vegas_probe_media` on `probe100/`; watch the window; time `Revision()` at 1k and 5k events. | Window stays responsive, status `busy` not `uncertain`; record durations. |
| 14 | Save and media pool (BUG-12/REL-12) | `save_project` with `FilePath` before/after; a looped or generated event with `ValidateSource`; `MediaPool.Find` with another casing and an 8.3 name; render to a path that equals a source in another casing. | Save does not retarget the project; the source-overwrite guard refuses the casing variants. |
| 15 | Render started from the VEGAS UI (REL-16) | Render from File > Render As while the connector is idle; read `cutbridge_status`. | Record the state: it must not claim `ready` during the render. |
| 16 | Window at 100/125/150 % (UX-08/09, REL-19) | Change Windows scaling, reopen the window, read the DPI probe line; Tab, Space, Enter on the buttons and chips; note the thread id logged for `RenderProgress`. | Record awareness, clipping, keyboard behaviour and the thread id. |
| 17 | Modal-dialog format (PROTO-05) | Do this last. Ask for `add_clips` with `png_in_mov.mov`. | The server refuses it before import. If you force it through, VEGAS opens a modal dialog: click it away and note what happened. |
| 18 | Live scripts | `python scripts/smoke-vegas.py --edit-empty-project`, then `verify-render.py`, `verify-targets.py`, `verify-creative.py --rush <a clip> --sections audio` | `connection: passed`; no section skipped without a `SKIPPED:` line. With `export_mode: approval` (default), each script prints a notice at startup and prompts when a render waits for Export in the CutBridge panel. |
| 19 | GPU encoder (REL-22) | Render the same project with an NVENC template and a CPU one. | NVENC is clearly faster; record both durations and the real-time factor. |
| 20 | Forecast (1.4.0) | `python scripts/verify-preview.py --edit-empty-project` on an empty project (about 4 minutes). | Every case passes: the forecast changes nothing, and VEGAS holds the values it gave. The JSON record names the connector build. |
| 21 | Audit (1.4.0) | Preflight, render a region that holds a planned hole, then `cutbridge_quality_check` with both job ids and `expect.allowed_black: []`. | `scope: linked`; the black and the `gap` finding give the same frame and the same project time. Replace the file and audit again: the receipt is `stale`. |

## Checks for connector 1.5.0

The scripts use generated footage: `python scripts/make-editorial-fixtures.py "%USERPROFILE%\CutBridge\checks\v150-fixtures"` once (add
`--hours 3` for the long recording, about 345 MB). Each needs an empty, unsaved project and replaces it.

| Check | How | Expected |
|---|---|---|
| Protected ranges | `python scripts/verify-protection.py --edit-empty-project` (80 s) | Every edit that reaches a protected range is refused from any path; exceptions serve once; save, reopen, manual change, save over another protected project. |
| Edit plans | `python scripts/verify-plans.py --edit-empty-project` (130 s) | Eight frame rates to one tick; every kind of item; save and reopen; two batches; a caller that leaves; a project changed by hand; 1 537 events. |
| Editorial scenarios | `python scripts/verify-editorial.py --edit-empty-project` (about 140 s); with `--render` and Auto export on, every cut is exported and audited (about 280 s) | Trailer, portrait, vlog, gaming, corrections: the timeline, its pictures and the exports match the known facts. |
| The same with exports | Turn on Auto export in the window, or stay there: `--render` (4 min) | Each export passes its audit. A corrected export confirms each correction. Flashes on their frame; the sound of NVENC exports 21 ms early (see `vegas-api-notes.md`). |
| Three hours | `--only gaming_long` (8 min, then VEGAS builds peaks for 4 to 5 min) | The shortlist holds known events; the 90 s cut is on the timeline. |
| An old client | From a 1.4.0 checkout, `scripts/verify-preview.py` with `CUTBRIDGE_HOME` set to this mailbox | 66 of 66. |
| Editing window | Open CutBridge with a shared edit. Visit Home, Media, Brief, Timeline, Checks and History. Toggle Technical details. Try the arrow keys, answer a question and page the shortlist. | The original details remain available. A project mismatch disables answers. The report opens from its own row. |
| Stopped while a job runs (a person) | Start a long export of a throwaway project, close VEGAS from the task bar, start it again. | The job is reported `interrupted`, never replayed; the plan's unit is `interrupted` and `reconcile` says what to read. |
| Screen reader (a person) | Narrator on the window and the review sheet. | Each control has a name and a state; rows are read in order. |

## Re-check session (after the Lot 3b fixes)

Re-run these five first; each failed or was not verified on 2026-10-05.

| Check | How | Expected |
|---|---|---|
| Cancel only in the right window | Open Options > Preferences, start a CutBridge render, call `vegas_cancel_render`. | The render stops; Preferences stays open. The log says which window got the press and "Render service path: Tick (UI thread)" or the handler-thread fallback line. |
| Status during a UI render | Start File > Render As, poll `python -m cutbridge --status` and submit a job. | `state: rendering`, `action: vegas_ui`, a percent; the job is refused ("VEGAS is busy with its own render or operation") or waits. Also check a project load (`vegas_operation`). |
| Undo after a failed mutation | `add_clips`; `add_effect` (J1); a failing `add_effect` (J2, unknown parameter); `undo_last(J1)`. | `restored: true`, effect gone, revision back. Then `add_effect` and an immediate `undo_last` still work. |
| RenderProgress thread | Read the log after a CutBridge render. | The probe line and the path line (Tick or handler thread). |
| Render receipt | Render a region of a project that has a 60 fps clip outside it, with an NVENC and with a CPU template. | No 60 fps warning; `elapsed_seconds` and `realtime_factor` present; the CPU template carries the "probably encodes on the CPU" note. |
| Keyboard | Tab, Shift+Tab, Space, Enter in the CutBridge window. | Focus moves hero, agent list, Raw, Warnings and errors, Open folder. The log shows "Keyboard: the window receives key presses". |

## Re-check session (after the 2026-10-12 corrections)

These corrections passed offline tests only. Run them on a disposable empty
project with the rebuilt connector.

| Check | How | Expected |
|---|---|---|
| Output created during a render (CB-01) | Start a long render with `overwrite=false` to a new name; while it runs, create a small file at that output path. | The job fails; the small file is unchanged; the finished render is kept at the `.partial` path named in the error. With `overwrite=true`, `replaced_existing` is `true` only when a file was replaced. |
| Normal undo (CB-03) | `add_clips`, then `edit_event` (J1), `get_project`, `undo_last(J1)`. | `restored: null` with `expected_revision`; the next `get_project` shows that revision. A repeated `undo_last(J1)` is refused. Repeat with the Video FX window of the event open: no freeze. |
| Manual edit after a job (CB-03) | J1 = `add_effect`; in VEGAS, change a parameter of that effect, then the preset, then an event name; after each change call `undo_last(J1)`. | Refused each time; the manual change survives. Record which edits produced the "VEGAS reported a project change" log line. |
| Deferred undo (CB-03) | Repeat the REL-11 sequence (failed mutation, then `undo_last`). | `undo_last(J1)` accepted (`restored: null`), the next `get_project` shows the revision before J1; a repeat is refused, never a second entry undone. |
| Cancel with the timer active and starved (CB-04) | Cancel a long render twice: once with the CutBridge window visible, once while VEGAS keeps its UI busy (for example a heavy preview). | The render stops both times. The log shows the path (Tick or handler thread), the press or a bounded "nothing confirmed" line, and no VEGAS freeze. Heartbeats continue during the render. |

## Checks for connector 0.6.0 (project merge, glass window)

Offline tests only so far. Use a disposable empty project and two saved test
projects A and B (each with a clip, a fade, an event effect and pan/crop).

| Check | How | Expected |
|---|---|---|
| Merge two projects | File > New; `merge_project` A, poll; `get_project`; `merge_project` B, poll; `get_project`. Note the SHA-256 of A.veg and B.veg before. | B's events start at A's end on the same typed tracks; every clip is a separate event with its effect, fade and pan/crop; video and audio stay grouped; warnings list what was not copied. |
| Merge undo and save | One Ctrl+Z in VEGAS; then merge again and `save_project` to a new path; `save_project` onto A.veg and B.veg with `overwrite=true`. | Ctrl+Z removes the whole merge. The new file is written; A.veg and B.veg are refused and their SHA-256 is unchanged. |
| Merge refusals | `merge_project` on a copy of B whose media file was renamed; on the open project's own file. | Clean refusals, nothing changed, no dialog left open, VEGAS responsive. |
| Window appearance | Switch on high contrast, then disable animation effects. | The display follows the system colours. The sky, hover arrows and section transitions stop. Elapsed time continues to update. |

## Checks for connector 0.7.0 (subtitles, transcription)

Offline tests only so far. Use a disposable 1920x1080 project with one talking
clip on video track 0, Keep media open on, and a ggml whisper model file the
user supplied.

| Check | How | Expected |
|---|---|---|
| Transcribe | `cutbridge_transcribe` on the clip with `language: fr`, then with `start` 10. | Cues in file seconds; the second run's times start near 10 s, not 0. A missing model file is refused before FFmpeg runs. |
| Subtitles on a new top track | `vegas_add_subtitles` with three cues, `style: clean`; `get_project detail`; `vegas_snapshot` at each cue. | One job; a "CutBridge Subtitles" track at index 0, the clip's track moved to 1; white text over the clip in each snapshot. Record whether `position: bottom` (Location y 0.15) drew at the bottom or the top, and the Titles & Text parameter names in the receipt (outline, shadow). |
| Styles, groups, wrap | `style: bold`, `words_per_cue: 3`, a 70-character cue with the default `max_line_chars`. | Yellow Arial Black; groups of three words one after another; the long cue on two centred lines. |
| Refusals and undo | `video_track: 0` (the clip's track) with a cue over the clip; then one Ctrl+Z after a successful batch. | Refused, nothing changed; Ctrl+Z removes every subtitle and the track. |
| Render | Render 10 s and run `cutbridge_check_render`. | Subtitles in the frames, `ok` true, no black interval. |

## Open checks after the 2026-11-12 review (subtitles, generators, accessibility)

Still not run in VEGAS. A disposable empty project, the installed connector of
the current sources, `export_mode` approval (every render waits for the user
in the panel; the agent never turns auto export on) and the user's
`media_transfer`: snapshots are measured as numbers (`cutbridge_frame_stats`,
pixel bounding boxes through FFmpeg), not opened. Read `get_project detail`
before and after each write: events not targeted keep their start, length,
fades, effects and pan/crop. Change nothing in code on a supposition: fix only
what a check shows.

| Check | How | Expected / record |
|---|---|---|
| Subtitle positions | Projects 1920x1080 and 1080x1920; over a white and a black Solid Color; `vegas_add_subtitles` with a short cue and a 70-character cue at `position` `bottom`, `center`, `top`; `vegas_snapshot` at each. | Text box in the lower, middle and upper third; the long cue on two centred lines inside the frame. Record the box and the luma contrast of text against its surroundings. If `top` and `bottom` are swapped, `subtitles.POSITIONS` is the fix. |
| Title typed in VEGAS | The user types a title in Titles & Text. `vegas_list_effects event_id`; `vegas_set_effect generator:true text` alone, then with `font` and `size`. | Read; `text` alone refused ("font and size could not be read"), revision unchanged; with both it is written. |
| Generator preset | `vegas_set_effect generator:true preset` on a title and on a solid colour. | The preset read back in `list_effects`; record what the drawn colour is. |
| Keyframed generator parameter | The user keyframes a title's colour in VEGAS; `list_effects` then `set_effect parameters` on it. | `keyframes` listed; record what the write does to them. |
| Render of an edited title | Render a region holding it (approved in the panel), then `cutbridge_check_render`. | `ok` true; the new text in a frame. |
| Shared solid colour | Split a Solid Color; `set_effect generator:true` without, then with `include_shared`. | Refused, then `shared_events: 2`. |
| Keyboard and focus | Tab, Shift+Tab, Space and Enter through the CutBridge window. | Every control reachable with a visible focus ring. |
| Checked state | With PowerShell UI Automation (`System.Windows.Automation`), read the `TogglePattern` state of the `Raw` and `Warnings and errors` chips before and after clicking each, then click back. Never the auto export, encoder, frame rate or keep-media chips: they are the user's settings. | Record whether the state follows the chip. If not, `Chip` needs an accessible state and a StateChange notification. |
| Narrator | The user listens while focusing and toggling those two chips. | Record what is announced (name, role, on or off). |
| High contrast | The user turns Windows high contrast on, opens the window, then turns it off. | System colours; focus ring visible; record any text that disappears. |
| A baked clip in VEGAS | Import an `identity` bake of an SDR source and of a PQ-tagged source (8-bit test pictures); `vegas_probe_media`, a snapshot of each. | Record what VEGAS reports for each and the snapshot's `frame_stats` against the source's. Tags alone prove no HDR fidelity. |

## Checks for the storage changes (1.2.0, Python side only)

Run on 2026-12-22 from the command line (`docs/verification.md`); the first row
is still open for each packaged client. The connector is unchanged; restart the
MCP server.

| Check | How | Expected |
|---|---|---|
| Cache from each client | From each installed agent client, on any open project: `vegas_snapshot` at one time, then `cutbridge_frame_stats` on the path it returns; `vegas_preview_effect` on one event. | The files lie in `cache_dir` from `cutbridge_status`, and each client reads what VEGAS wrote. |
| Outputs in the CutBridge folder | `vegas_save_project` and `vegas_render` to a path under the CutBridge folder, then to `<project folder>\exports\` when that folder does not exist yet. | Refused with nothing queued; then the folder is created and the file is written. |
| Older projects | Open a project whose media includes a snapshot of `work/media-cache`. | No Missing Media dialog. |

## Checks for connector 1.3.0 (batch, ripple, ducking)

Run on 2026-12-22 (`docs/verification.md`): all passed, one after a fix. Run the
first five again after a VEGAS update: `vegas_batch` relies on what
`Project.Undo()` does, which no simulated test can prove. Use a disposable
project and compare `revision` before and after.

| Check | How | Expected |
|---|---|---|
| Batch rollback | `vegas_batch`: `add_clips` on a new `video_track`, `set_transition` and `add_effect` on `"$0.0"`, then `add_effect` with an unknown parameter. Repeat with the Video FX window of a clip open. | `failed_step: 3`, `rollback: requested`, no `revision_after`; the next `get_project` has `expected_revision`, no new track. No freeze. |
| Batch undo | The same without the last step, then one `vegas_undo_last`. | One undo entry; the first revision returns. |
| Changes the revision must see | On a clip with pan/crop keyframes: read `revision`, change only their `interpolation` with `vegas_set_event_motion`; the same for a keyframed effect parameter. Then a batch that makes only that change and fails at its next step. | A new `revision` each time; `rollback: requested` and the first revision back. |
| Ripple distance | `vegas_ripple` `delta: 1` on a clip at 4 s. | It starts at 5.000 s (`Timecode.Nanos` counts 100 ns units). |
| Ripple after a split | Split a grouped picture and sound at one time, insert 1 s there, close it with `close_gap`. | The left halves stay, the right halves move; in step after both. |
| Looks | The user watches bakes of `film_halation`, `film_grain`, `color_grade` and a LUT in motion, on their own footage. The three looks: accepted 2026-12-22. **A LUT: open.** | The user's verdict, recorded in `docs/effects.md`. |
| Large timelines | A batch and a ripple on a project of 1000 or more events. | Done within the job's time; under a second for a ripple of 1500 events (2026-12-22). |

## Checks for connector 1.0.0 (tally panel)

Seen only in the design-preview build so far (the window drawn outside VEGAS
with sample data). Install the 1.0.0 connector with VEGAS closed and restart
the MCP server first: a 0.8.0 connector and a 1.0.0 server report a version
mismatch.

| Check | How | Expected |
|---|---|---|
| Connection and export | Choose Disconnect, then Start. Request a render with Auto export off and approve it. | The idle illustration gives way to the file and approval controls. Progress and the clock follow the render. |
| VEGAS dialog | Leave a file dialog open. | The window asks for a response in VEGAS and returns to the idle state after the dialog closes. |
| Jobs and log | Open Settings. Compare Summary and Details, then double-click a line. | Details includes diagnostics. Double-click copies the original line. |
| Settings | Change Auto export, Encoder, Frame rate and Keep media open, then restore them. | The heartbeat reflects the choices. Back to edit restores the last section. |
| Keyboard and scaling | Try Ctrl+Tab, Ctrl+Shift+Tab and Tab at 100%, 150% and 200%. | Sections wrap across the top in compact windows. The decision area remains reachable. |

## After the session

- Reset VEGAS to File > New; do not leave the test project saved.
- Delete `live-out`. Keep `live-fixtures` for the next session.
- Fix what failed in code, rerun the offline tests, and note the remaining
  open questions in `docs/verification.md`.
