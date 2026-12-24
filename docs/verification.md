# Verification record

## 1.5.0 release checks, 2026-12-23 and 2026-12-24 (VEGAS Pro 23 build 302, Steam)

### Editing window and final build

The installed connector has SHA-256 `3315648dfec672c00c4dbb1ef720320b4b3ee11ce26706f09103d9dc40300d09`; the compiled file and the VEGAS heartbeat match it.
Every project was disposable and Export approval stayed on.

| Checks on this build | Result |
|---|---|
| Python unittest discovery | 1,980 passed in the full run. The skipped startup test passed separately with VEGAS closed. The test harness still reports unclosed streams. |
| Simulated connector | 2,028 numbered checks and the panel state suite, which covers chapter timing, blocked steps, technical details, a project mismatch and what could not be read. |
| Window outside VEGAS | 162 pictures (320, 420 and 900 px; 100, 150 and 200 %; light, dark, high contrast), keyboard order, accessible names, 50 openings, early presses on Export and Refuse. |
| VEGAS protection, plans | 53/53, 30/30 |
| VEGAS previews | 66/66, 2,031 values compared |
| VEGAS editorial scenarios | 41/41, no scenario export on this build |

A review of the redesigned window corrected two things. The animated sky is drawn on the interface thread of VEGAS: 5 to 10 ms a frame, 9 to 20 % of that thread at
20 frames a second, also while the person edited or played. It now moves only while the CutBridge window is in front. The simple Home view left out an unreadable
record, an unavailable audit and changes without a known result; they are listed under Needs attention.

A person then used this build in VEGAS. Asked to look at the six sections, they reported no text that was cut or unclear. They answered four questions, two of them
while an export waited; the heartbeat confirmed the four answers and all were recorded. They refused one export, which left no file, and approved the next one nine
seconds after its request: it completed under its own job id and its audit holds no blocker. The timeline was unchanged and the locked opening intact. Outside VEGAS,
the minimised window answered a request in 0.2 s, and opening or closing the sheet left the waiting request in place.

### Plan and evidence checks before the window redesign

The connector with the plan protection guard has SHA-256 `85192f0864523404ca7f435e5e1ea8676bfa6b82dae08341efa82afc156f94f0`.
The installed build and live heartbeat matched. Each scenario used a disposable project. Export approval stayed on.

| Checks after the plan and evidence fixes | Result |
|---|---|
| Python unittest discovery | 1,981 run, none failed. The one skipped startup test needs VEGAS closed; it passed so. Unclosed stream warnings remain in the test harness. |
| Simulated connector | 2,028 numbered checks and panel state passed, including mailbox checks. The catalogue holds 78 tools in 78,707 bytes. |
| VEGAS preview and protection | 66/66 previews, 2,031 values compared and 3 left open. 53/53 protection checks. |
| VEGAS plans | 30/30. Reopening the same layout blocks the next unit; saving under a name does not. An edit made in between blocks it until that revision was looked at. A stale protection generation stops both preview and execution. |
| VEGAS editorial scenarios | 41/41, plus 5/5 for three hours of synthetic gameplay, 12/12 picks on known events, 36 events in the 90-second cut. No scenario export on this build. |

On this build, with Auto export off, a person refused one export and approved the next. The refused job failed with that reason and left no file. The approved one
completed under its own job id; its audit is linked to that job and holds no blocker. The timeline was unchanged and the locked opening intact.

An independent review of these fixes measured their cost and tried ordinary work on them. Four faults were corrected: a picture taken from a recording read the
whole file twice (0.66 s against 0.17 s on 0.34 GB, minutes on a long recording), and so did each search once a label named evidence; saving the project between
two units, or one edit by hand, ended a plan for good; a one-use exception or a new file name hid a protection that was still bound.

One run of the preview checks had one failure, not seen again in the next full run: VEGAS reported a change after a new solid on its own track, so the undo was refused and
nothing was changed.

### Earlier candidate runs

The earlier connector loaded in VEGAS had SHA-256 `dd9ab6cef76531f3c8234d452ff17ecb8d884ff7138245e7dbe5e4a553534657`, read from the installed file and from the heartbeat. The exports below ran on the build
before it, `c46e3d53`. The change between those builds concerned the approval buttons and their delay. Every project was disposable and
every media file generated (`scripts/make-editorial-fixtures.py`). Windows 11, 16 logical processors, Python 3.14, FFmpeg 8.1.

Offline, on those sources: 1,969 Python tests, none failed, one skipped because VEGAS was open (it passed in the run before, with VEGAS closed); connector checks: protocol 139, sessions 44, rules 494, projections 706, protection 419,
mailbox 226, window state. The MCP catalogue holds 78 tools in 78,579 bytes (limit 81,920).

In VEGAS, through the mailbox:

| Script | Result | What it shows |
|---|---|---|
| `verify-preview.py` | 66 of 66, 2,031 values | Forecasts equal the real edits; a blocked batch is refused by VEGAS too and rolled back; one undo per batch |
| The same script of 1.4.0, client 1.4.0, connector 1.5.0 | 66 of 66 | An old client works unchanged |
| `verify-protection.py` | 53 of 53 | Direct, batch and guardless requests that reach a range are refused, also through ripple, gain, envelope, effect, adjustment track, speed, crossfade, replaced media, crop, title, project size; an exception serves once; save, reopen, hand edit, undo; another project is not saved over a protected one |
| `verify-plans.py` | 22 of 22 | Eight frame rates to one tick, the cut drawn on its frame; the 484-frame reference case at -6.67 ms; every kind of item; save, reopen, no change found; a LUT rewritten under one name is found; 65 steps in two batches; a caller that leaves finds its job; a project changed by hand stops the plan; 1,537 events |
| `verify-editorial.py` | 41 of 41, no export | The timelines and pictures of a 45 s trailer, a 30 s portrait with captions, a vlog with voice and stems, two 90 s gaming treatments and a 30 s portrait, a correction pass, a finishing pass |
| The same with `--render` | 82 of 82, 13 exports, 283 s | Each export was audited and holds no blocker but the faults two of them were built with; a second export confirms the corrections an audit can measure, and the timeline's picture shows where the moved title sits; flashes and clicks are measured at 29.97 and 59.94 fps. The user had turned Auto export on |

With Auto export off, a 10 s cut was submitted once (build `c46e3d53`). The heartbeat gave `export_mode: approval`, the job `awaiting_approval: true`, and no file existed. The user pressed
Export in the window 21 s later: the same job completed, in the same mode. The audit is linked to that job and holds no blocker; the report is written. On that
project an edit and a ripple of the locked opening were refused by name and changed nothing, and a permitted edit and a permitted ripple were each undone once.

Three hours of synthetic gameplay were indexed in 415 s and ranked in 0.7 s; 475 s and 1.1 s when measured again. The twelve picks of the shortlist fell on known
events. The 90 s cut, 18 moments taken as far as 2 h 36 into the recording, was exported in 12 s and audited: no blocker, and a true peak of 2.8 dBFS to bring down.

Found on exports, not on forecasts:

- H.264 exports with the NVENC templates start their AAC sound 21 to 24 ms before the picture asks for it, at 29.97 and 59.94 fps, with no drift. The flashes of
  the picture are on their frame. `cutbridge_music_map` `measure` reports it as a constant delay.
- In the first portrait export, the crop followed the motion and left the crosshair at the edge of the frame. A required region is now kept out of the outer
  5 %, a crosshair near the middle. The new crop is confirmed on the timeline, at seven instants, and on its export: every declared region is where its proposal
  puts it, both captions are whole inside their zone, and the subject that was not kept is cut at the edge within one column of the geometry.
- A duck written over several phrases took its depth from one masked passage, and a second export showed another passage still masked. The most masked passage
  under the envelope now sets the depth, and the check after the export reads every passage that touches a phrase.

Found by a person using the review sheet, not by its tests:

- An export was approved one or two seconds after its request appeared. The request makes the top of the window taller and moves what is below, so a click meant
  for the review sheet can land on Export; whether this one did is not established. Export and Refuse now answer only after two quiet seconds. Checked on the real
  buttons outside VEGAS, then used in VEGAS on the installed build.
- The sheet took answers only after a direction document had been sealed, so its buttons stayed off in ordinary work. The project now comes from the last batch,
  forecast or snapshot as well. Seven answers given in VEGAS were then read and confirmed by the heartbeat.
- Later was kept as a final answer; it now leaves the decision open. An accepted decision was asked again; it is not any more, until its proposal changes. A question
  about rights offered an Accept that could not count; it is now shown for the chat.
- Folder names of a path inside JSON text could reach the sheet and the handoff. The whole path is now replaced.

Storage decision for the index: SQLite of the standard library, one folder per workspace, in place of bounded JSON manifests. On the same 120,000 rows of 500
sources, a query over everything takes 41 ms against 165 ms, four readers at once 55 ms against 197 ms, one span 0.3 against 0.4 ms; writing takes 1.3 s against
0.4 s and both hold 19 MB. The index rebuilds from a scan and the annotation documents. A damaged file, a read-only folder and a full disk are named, and nothing
else in CutBridge depends on it.

A run stopped in the middle of 500 files, resumed while two processes read the index, gave the same content as a run from zero (equal digests): 5.4 s to
finish against 36.8 s. A cancel inside a decode was answered in 0.06 s. Peak memory stayed under 75 MB.

Measured on a quiet machine, medians, 1.4.0 against 1.5.0:

| Operation | 1.4.0 | 1.5.0 |
|---|---|---|
| `--list-tools` | 119 ms, 1,391 bytes | 119 ms, 1,709 bytes |
| `--describe vegas_batch` | 119 ms | 124 ms |
| `--status` | 140 ms | 134 ms |
| Quality audit of a 14 s 1080p export, empty cache | 513 ms | 501 ms |
| Project summary, 1,537 events | 253 ms | 274 ms |
| Project detail, one page of 500 events | 571 ms | 591 ms |
| Forecast of 64 steps, 1,537 events | 563 ms | 564 ms |

| 1.5.0 only | Time |
|---|---|
| Scan of 500 short sources, first and second time | 1.83 s, 0.42 s |
| Analysis of the same, first and second time | 47.2 s, 2.38 s |
| Three files added: scan and analysis | 0.44 s, 2.64 s (three units measured, 500 reused) |
| Search, handoff | 0.02 s, 0.01 s |
| Plan of 1,537 events: built, read back | 24 s, 2.5 s |

Tempo reading, 600 generated click tracks (60 to 180 BPM, four accent patterns, three offsets, with and without noise): 97 % are read as one pulse within
0.5 % of the tempo, its half or its double; none is wrong with high confidence. No real music was measured.

Compact and full replies hold the same counts: 1,537 timeline events (2,131 bytes against 1,291,013 in four pages), 500 indexed sources with accented paths
(1,185 against 39,288 bytes, continued by cursor without a gap).

HTML pages in a browser, 375 to 1,920 px, light and dark, up to 2,000 findings or changes: no overflow, no script, no external resource. The two excerpts of a
blind review page play from its folder and nothing on the page names a variant.

Not verified, and why:

- The window with a keyboard only or a screen reader inside VEGAS, and VEGAS closed during a job. A program is not allowed to control that window.
- The scenario exports on the final build: 13 were made on an earlier one. The export code did not change since.
- The 1.4.0 connector under the 1.5.0 server: simulated only. It needs a start that the person confirms in Steam.
- Taste: rhythm, emotion, the choice between two treatments, readability on a phone, intelligibility by ear. No person has rated the highlight recipes.
- Real footage and real music: every measure above is on generated media.

## 1.4.0 release checks, 2026-12-23 (VEGAS Pro 23 build 302)

The installed connector and the heartbeat both reported SHA-256
`9146b209964febf36850b8e8100ef6c896d6bf66e5980d241da8e9250d8b6367`.
All media and projects were disposable. The initial empty project state was restored and VEGAS closed.

- After Python checked a previewed import, the test changed the source's timestamp just before
  publishing the request. VEGAS refused it before editing. The revision and empty track list
  stayed unchanged. A separate import with a matching file succeeded. A simulated busy wait
  tested the earlier refusal in Python, before queueing.
- A ten-step volume batch returned a compact CLI receipt. Reading its job ID returned all ten
  steps. One undo restored the original revision. The full `scripts/verify-preview.py` run on
  fresh fixtures passed 66 cases with 2,031 values compared and three left unverified.
- The preflight was clean. The approved 4.004 s AVC NVENC export at 30000/1001 fps had zero
  black intervals and decode errors. The audio ended 78.667 ms early, a warning. Two concurrent
  CLI processes auditing the same export with the same preflight and render receipts returned
  one shared audit ID. The workspace verified and the local report was generated.
- The connector reported `export_mode: approval` before submission. The session
  observed `awaiting_approval: true` and then `completed` for the same render job.
  In `vegas/Bridge.cs`, `ServiceApproval` starts a held render only after the
  panel approves it. Enabling Auto export affects subsequent jobs. The later
  `auto` heartbeat therefore does not change this result. The terminal receipt
  alone does not retain the intermediate approval state.
- On a video-only copy, supplied speech and music tracks led to `incomplete`. Replacing the
  copy with a black version of the same size and timestamp produced `fail` with 3.971 s of black.
  The earlier audit returned `current: false`. An independent test used a moving test pattern
  that passed before replacement. The connector's file guards use size and time. The audit
  and render check also read the content digest.
- A fresh MCP 1.4.0 process read the saved audit and reproduced its measurements from an
  empty cache. The full Python rerun after the last source change passed all 779 tests
  (322.975 s). The connector built. Offline checks passed for protocol (135), sessions (44),
  rules (492), projections (706) and simulated mailbox behavior (130).

## 1.4.0 earlier builds, 2026-12-23 (VEGAS Pro 23 build 302, Steam)

Connector SHA-256 `f77f8684ab6bea90c8411fdb49c364a4150bc5279ad6bc4aedb05536dcecd3cb`, loaded by VEGAS (same digest in the heartbeat). Disposable projects, generated media, NVENC templates.
Windows 11, Python 3.14.10, FFmpeg 8.1. The export, the timings and the compatibility checks below ran on the build before it, SHA-256
`5332cd0f3b0cdd0434df72ae9590d17625a93cb59f00b28e2c1a38e46f122ce9`, with Auto export turned on by the user. The final build changes the forecast's reading of track visibility
and one argument check; its export code is the same. No export was repeated on it, at the user's request; the follow-up build above made one.

**Inside VEGAS**

- `scripts/verify-preview.py`: 66 cases, 2,031 values compared, no difference. Each forecast left the project read unchanged; the steps
  were then applied with their `preview_id`, read back, compared and undone once. A blocked forecast was applied too: VEGAS refused the same
  step and the revision came back. The reference edit ran at 23.976, 24, 25, 29.97, 30, 50, 59.94 and 60 fps. After three forecasts,
  the edit made before them was still the one `undo_last` reverted. A stale revision, a stale `preview_id` and other steps under one were refused.
- The first comparisons found two wrong forecasts: the 10 ms quick fade of a sound whose source offset changes. Fixed, then checked again.
- VEGAS hung once while undoing a batch that had just made a title: the 1.4.0 build no longer redrew between steps. It now redraws before the
  undo. The same batch was then refused and undone 20 times in two sessions without a hang, 8 of them on the final build.
- The final build gave a preflight receipt with its action, renderer, template and rate, and found the hole at project frames 150 to 156.
- A locked video track and an open Video Event FX window, set by the user, on the final build: 19 checks passed. Four forecasts (cuts, titles and a
  new file; a ripple; a move and an effect removal on locked clips) left the project read unchanged and the window open, and the edit made
  before them was still the one undone. VEGAS refused a batch at the locked step that the forecast had named, and undid the step before it.
  A second batch matched its forecast on 56 values and was undone once. The user saw the cursor and the selection where they were, and no new
  file in Project Media. The locked clips were also those of the window, so no edit of a clip shown in that window was tried.
- A real export (`cutbridge_quality_check`): a hole of 6 frames at project frame 150, a region render from frame 60. 13 checks passed: the
  preflight's `gap` and the measured black both give file frame 90 and project frame 150; the receipt names the file on disk; the
  audit is kept once and read back with an empty cache; another file at the same path makes the receipt `stale` and the kept audit
  `current: false`. The export's sound ended 72 ms before the picture, which warns. Copies with the sound cut by 40, 75 and 200 ms gave
  nothing, a warning and a blocker; explicit limits of 50 and 250 ms replaced both.
- Compatibility: the 1.4.0 server with connector 1.3.1 refuses a dry run and `event_ids` before queueing, and answers `summary` with the full read. The
  1.3.1 server with connector 1.4.0 added clips, ran a batch, undid it and ran a preflight. MCP and the command line gave the same project,
  forecast and audit.

**Timings** on 1,536 events and 500 envelope points, 1.3.1 then 1.4.0. A read also waits for VEGAS to be idle (0 to 0.3 s), so reads vary between runs.

| Operation | 1.3.1 | 1.4.0 |
|---|---|---|
| Batch of 64 steps | 5.47 s | 0.44 s |
| Dry run of the same batch | | 0.33 s, 23,231 bytes (56 ms of forecast) |
| Ripple of 1,534 events | 0.56 s | 0.43 s |
| First page, 500 events | 0.33 s, 125,038 bytes | 0.33 to 0.44 s, 124,814 bytes |
| Every page (4 calls) | 1.33 s | 1.37 to 2.09 s (6 runs) |
| `summary: true` | | 0.12 s, 887 bytes |

The reference edit from the command line alone (status, two schemas, read, dry run, batch, read) printed 12,230 bytes in 7 calls. The MCP
tool list in the release contains 63 tools and occupies 67,822 bytes as compact JSON (64,723 in 1.3.1), excluding the JSON-RPC envelope.
Before the content checks, an audit took 0.7 s for 8 s of 1080p and 39 s for ten minutes of 1080p60.

**Offline**

- 774 Python tests in 161 s, none skipped. 132 protocol, 44 session, 492 rule, 706 forecast and 130 mailbox checks (simulated, not in VEGAS).
- Detectors on 52 labelled videos and 400 sound effects: thresholds and false positives in `quality-check.md`.
- The report in Chrome: the real audit at 1440 pixels (light), 240 findings at 375 (light) and 836 (dark), 2,000 findings at 375 (dark), two
  versions of a file at 836 (light). No horizontal overflow, no text under 4.5:1, focus visible, no request outside its folder. Printed to PDF. Without audits, the page is the one 1.3.1 wrote.
- Two rounds of independent review reported 41 findings: 3 refuted, the others confirmed and fixed but one, kept on purpose: `pass` stays a
  technical verdict while human checks are pending, and the reply counts them. A change of behaviour has a test, except
  the type check of `replace_envelope` on a call without an envelope, which the server makes anyway.
- The 1.3.1 server lists, verifies, extends and reports a workspace that holds an audit. It cannot read the audit itself, and wrongly calls it
  modified. The 1.4.0 server verified the workspace after it.
- `Install-Vegas.ps1` deleted the backup it had just made when five backups with older names were present. Found by its effect here: the
  backup of the 1.3.1 connector was lost and rebuilt from its commit. Fixed, with a test.

**Not verified** on either build: an edit of the very clip an open Video FX window shows;
other MCP clients; a screen reader on the report; an hour-long file.

## 1.3.1, 2026-12-22 (VEGAS Pro 23 build 302)

Live connector SHA-256 `e90c5672bd950df44678f35dea12a6b0dbb5b15be52b6dc74c993a91162aee1b`.
The tests used the local Python 1.3.1 bridge, a disposable project and generated
1080p30 media. VEGAS returned to its original empty timeline before closing.

- Closing a gap from 3 to 5 s with -3 and -12 dB at its edges failed without a
  revision change. Matching -3 dB points merged. Picture and audio moved together
  to 3 s. Different curves at equal levels were tested in the offline planner.
- Speech starting at the project end failed without replacing the existing
  envelope. A batch that changed gain before a future-only duck failed and the
  next inspection confirmed the original revision. A valid batch counted one
  passage and omitted the attack of a future one. A single call counted two of
  three passages, keeping the last in-project passage at -12 dB through 6 s.
- The approved AVC NVENC export used 29.97 fps on the 30 fps project, as warned
  in the receipt. Video ended at 6.006 s and audio at 5.930667 s. Both inline
  and background render checks reported the 75.333 ms shortfall and failed the
  40 ms limit. No black intervals or decode errors. This detects a short stream
  without identifying its cause or repairing the export.
- That default was then made a warning. Stream times of 20 earlier VEGAS exports
  showed the sound ending 65 to 85 ms early in every one, so the check would have
  failed each. The final default warns above 40 ms and fails above 100 ms.
- Rechecked on a second disposable project with the source, project and AVC
  NVENC template all at 30000/1001 fps. The approved 180-frame export had
  no black intervals or decode errors. Its audio ended 75.333 ms early. The
  default check warned, an explicit 40 ms limit failed and an explicit 100 ms
  limit passed without warning. A fresh MCP 1.3.1 process returned the same
  results. Background checks on FFmpeg copies retaining that video passed with
  aligned audio and failed with audio shortened by 200 ms. The two copies were
  test fixtures, not additional VEGAS exports.
- A CLI archive between two Windows volumes preserved nested content, an empty
  directory, the newest report and a previous partial copy. The automated tests
  simulated a transient directory read failure and a file added during copying.
- Interrupted a cross-volume copy after its first file in a temporary project.
  The CLI audit from the archive root listed the partial report, an older
  partial directory and a staged sketch file. All three survived `--clean`.
  The audit skipped junctions at the workspace and report folder levels.
- After closing VEGAS, `python -m unittest discover -s tests -v` passed all
  636 tests, including both directions at 40, 41, 100 and 101 ms. The build passed, as did
  132 protocol, 44 session, 492 rule and 129 simulated mailbox checks.
- On 2026-12-23 the audit was limited to 16-digit hex workspace names. Any
  lowercase project folder had counted as an archive, so `--clean` no longer
  removed an old interrupted download from its `sketches`. All 637 tests passed.

## Connector 1.3.0, live check 2026-12-22 (VEGAS Pro 23 build 302)

Installed with VEGAS closed, on disposable projects with generated media. First
DLL SHA-256 `0334ecfa4a9af88a5bd05e4fcfe4a64b256065db2006b02e82ab567a3f5c05db`,
then `ed92221df16c...` with the group fix below, then
`e8dc3bb0f7d44962fb15a23adcda933134a89c2f74113bb265e32f1d80698f3f` after a review
of the pull request.

The build installed from `main` for the release is
`1354d732c04635d43257fc5c1c16965d3f3b4829c2ce6a123729761c6fc7e6ef`, from the same
connector sources as the last one above. VEGAS loaded it (heartbeat 1.3.0, same
SHA-256) and answered one `get_project`; the edits below were not repeated on it.

- **Revision after the review.** It now covers keyframe interpolation and
  smoothness and every track envelope with its curves. Before, a failed batch
  whose only change was one of these was reported `not_needed` and stayed
  applied. In VEGAS, changing only the interpolation of a pan/crop, then of an
  effect's keyframes, gave a new revision, and undo the first one; a batch that
  made only that change and then failed was rolled back. A batch whose one
  completed step changed nothing answered `unknown`, the timeline intact.
- **Long timeline.** 1536 events and 500 envelope points: `get_project` and one
  edit 0.2 s each, a ripple that moved 1534 events and every point 0.5 s, 41
  steps in a batch 3.7 s, a batch that failed after such a ripple 0.6 s. Undo and
  rollback exact each time.

- **Batch rollback.** A batch that failed at its fourth step, after a new track,
  a clip, a transition and an effect: `rollback: requested`, and the next
  `get_project` had the first revision, tracks and events. The same with 19
  steps, one of each kind but `ripple` (which was undone in its own batch), then
  with the Video FX window open: no freeze, revision exact each time.
- **Batch undo.** The 19 steps then succeeded, and one `undo_last` restored the
  first revision. 64 steps took 1.1 s (10.7 kB reply) and one undo; five single
  edits took 1.8 s.
- **After a failure.** With nothing changed (`not_needed`) the edit before the
  batch was still undoable. After `requested` it was kept in the timeline and
  its `undo_last` was refused.
- **Ripple.** `delta: 1` moved events by 1.000 s. Gaps closed with no gap and no
  overlap at 30 and 59.94 fps from times rounded to 3 decimals. Markers, a
  caption and region edges moved as documented. A ducking envelope moved with
  its track and kept its curves, at 4 s and at 0 s. Picture alone, and track
  motion after the point, were refused.
- **Failed, then fixed: ripple after a split.** VEGAS keeps both halves of a
  split in one group, so inserting time after splitting a grouped clip was
  refused. Partners that end before the point may now stay. Re-run: split,
  insert 30 frames, close again, undo: picture and sound in step.
- **Ducking.** From cues with a shift, up to the last frame of the project. The
  render, approved by the user in the panel: -18.9 LUFS outside speech, -31.0
  under it (12.1 LU for 12 dB), back to -18.9 between passages.
- **Looks.** Bakes of `identity`, `color_grade`, a LUT, and a grade with grain
  against VEGAS snapshots: the same frame, a mean shift of at most 1.0 level per
  channel (0.6 for the source itself). Numbers only, not looked at.
- **Looks, the user's verdict.** The user accepted `film_halation`, `film_grain`,
  `color_grade` and the two shake levels from a local before/after page: 15
  settings on three passages of their own game footage, in motion.
- **Older connector.** Connector 1.2.0 with this server: `batch` and `ripple`
  refused with nothing queued; `duck` worked, and was refused past the end of
  the project, as 1.2.0 does.

Not verified: a LUT judged by the user; the looks judged inside VEGAS; ripple on
a project with many tracks or nested groups.

## Batch, ripple, looks, kits and audit, 2026-12-22 (CutBridge and connector 1.3.0)

Simulated and offline only; the live check of the same evening is above.

- **Python tests.** 628 tests pass on Python 3.14 with FFmpeg 8.1 (none
  skipped), started in parallel processes by module; the set is the one `python
  -m unittest discover -s tests` finds. Other Python versions: not run.
- **Connector.** `Build-Vegas.ps1` builds. `Test-Vegas.ps1`: 132 protocol, 44
  session, 473 rule and 129 mailbox checks (simulated).
- **Found by review, not by the tests.** `Timecode.Nanos` counts 100 ns units
  (`ScriptPortal.Vegas.xml`); the first ripple took them for nanoseconds and
  would have moved events 100 times too far, with every simulated check green.
  A simulated connector test proves the rule it was given, not the unit.
- **One decoding pass for `picture: true`**, cold cache, three alternating runs
  on generated clips: 1080p60, 20 s: 2.7 to 2.8 s before, 1.6 to 1.7 s now;
  4K60, 15 s: 5.2 to 5.8 s before, 3.5 s now. Cuts, shots, motion and palette
  are the same on a 60000/1001 clip.
- **Transients** on a synthetic drum mix (20 s, 128 BPM, with and without 20 ms
  of jitter): 40 of 40 kicks in the low band, no other hit there; 20 of 20
  snares in the mid band, where each kick's click also reads 13 %; in the high
  band 20 of 20 snares and 20 of 40 hi-hats, those in the tail of a snare
  missed. White noise, rumble, a held bass note and a chord: no hit. Real music
  has not been tried.
- **SSIM and PSNR** (`diff`) at 60000/1001, in a folder with an accent, an
  apostrophe, a comma and brackets: the same picture in limited and full range
  0.998, in BT.709 and BT.601 0.991, in a file that starts 0.5 s late 1.0; the
  frame before or after 0.960.
- **Report.** Seen in Chromium at 836 and 375 pixels wide, dark and light, with
  a synthetic workspace: one time axis, no console message, no horizontal
  scroll. Not seen printed or with a screen reader.
- **Looks** seen on a generated night scene only (stills); the user's verdict is
  above.
- Tool list: 64687 bytes of 64800.

Not verified: the archive on a real second drive (the copy
path runs with the drive test replaced); Python 3.10 to 3.13.

## Storage and review tools, live check 2026-12-22 (CutBridge 1.2.0, VEGAS Pro 23 build 302)

Reinstalled the connector with VEGAS closed (`-Uninstall`, then install) and
started VEGAS with `Start-Vegas.ps1`. The heartbeat and the installed DLL match
SHA-256 `046eed4f2d1bddf8d0b85b4aae1bd605e2b5da8cb7c04b4a31b14b3e8cc1a3a9`.
Every call went through `python` on the current sources, on generated media in
a disposable project; pictures were measured, not opened (`media_transfer:
none`).

- **Cache.** VEGAS wrote two snapshots and an `Invert` preview in
  `CutBridge\cache` of the profile; the server read them back (luma spread over
  20, SSIM 0.015 against the reference). The preview left the revision
  unchanged. `add_clips` and `replace_media` refused a cached snapshot.
- **Outputs.** `save_project` and `render` into `work/` of this checkout were
  refused and wrote nothing. A save to a missing `exports` folder created it.
  The user approved the render in the panel: 7.9 s, 1080x1920,
  `check_render` `ok: true`.
- **Review tools on that render.** One cut at frame 120, as built; `step.rgb`
  111.4 across it; `diff` against the source frame gave SSIM 0.9854 and
  38.7 dB; `scopes`, `score` with motion and the HTML report were written.
- **Guides on a VEGAS snapshot** changed only the reserved top, right and
  bottom of the 9:16 picture, not its centre nor the grey bars.
- **Old cache.** A saved project whose media is a snapshot of
  `work/media-cache` reopened without a dialog and drew it. The folder kept its
  581 files. A copy of an older edit was refused before opening: one of its
  recordings had been moved. The open project stayed as it was.

Not verified: snapshots through a packaged client (Codex, Claude) after its
server restarts; a render over the size of the cache; keyboard or screen
reader use of the report; the live scripts themselves since their files moved
out of `work/` (simulated only).

## Review and measurement tools, 2026-12-22 (CutBridge 1.2.0, connector unchanged)

Simulated and offline only: **nothing was run in VEGAS**.

- **Python tests.** 547 tests pass on Python 3.14 with FFmpeg 8.1 (18 new);
  the direction, evidence, profile, media and schema files also pass on 3.11
  and 3.13. `Build-Vegas.ps1` builds and `Test-Vegas.ps1` passes (simulated).
  Tool list 64732 bytes (limit raised to 64800).
- **Report.** A synthetic workspace opened from disk in Chrome, headless, at
  1280 and 500 pixels wide: pictures and clip load under the page's policy, a
  `<script>` in a stance shows as text, no console message. Not tried in
  another browser, nor with a screen reader.
- **Scopes and difference map.** Looked at on test patterns. An untagged HD
  green reads (0, 255, 0) with the assumed BT.709 matrix. In the map, a YUV
  step before FFmpeg's `pseudocolor` bent the colours: the chain stays in RGB.
- **Picture track.** On a 25 s 1080x1920 render at 59.94 fps the profile takes
  1.6 s and `picture: true` adds 1.8 s (51 steps, 1.6 kB). Numbers only: the
  footage was not opened.
- **Hardware encoding was not added to evidence clips.** 600 frames of the
  same render at 480 pixels: libx264 0.98 s, NVENC 0.93 s, no encoder 0.80 s;
  `-hwaccel auto` was slower than decoding on the processor. AMF and QSV
  cannot run on this machine.

Not verified: `guides` on a real `vegas_snapshot`, and whether these measures
help an editor decide.

## Storage outside the CutBridge folder, 2026-12-22 (CutBridge 1.2.0, connector unchanged)

Simulated and offline only: **nothing was run in VEGAS**. VEGAS was closed.

- **Python tests.** 529 tests pass on Python 3.14 with FFmpeg 8.1 (16 new).
  The storage, schema, server, direction and command-line files also pass on
  3.11 and 3.13. `Build-Vegas.ps1` builds; `Test-Vegas.ps1` passes its 132
  protocol, 44 session, 437 rule and 128 mailbox checks (simulated). Tool list
  63562 bytes, unchanged.
- **Command line on generated media.** A contact sheet to a folder of this
  checkout is refused and writes nothing; the same call to a missing
  `exports` folder of an edit creates it. `--storage --clean` on
  that folder finds nothing to remove and deletes nothing.
- **Real transcription** with a user-supplied `ggml-small.bin` and a cache path
  holding a quote (`O'Brien`): cues returned, no staging file left. Such a path
  removed frame sheet labels before, and would have ended the filter option.
- **Existing data.** On a checkout with 18.4 GB under `work/`, `--storage`
  answers in 0.3 s and changes nothing. Eleven saved projects there name two
  snapshots of the old cache as media, one of them the next file the size
  limit would have deleted. Hence the refusal of cache files as timeline
  media, and the old cache left in place.

Not verified: a VEGAS snapshot and an effect preview written to the new cache,
then read from each packaged client; saves and renders refused and accepted
through VEGAS; opening an older project. See `docs/live-checks.md`, "Checks for
the storage changes".

## Video review, live check 2026-12-20 (CutBridge 1.2.0, VEGAS Pro 23 build 302)

Installed the local connector with VEGAS closed and started it with
`Start-Vegas.ps1`. The heartbeat and local DLL matched SHA-256
`15af80aa294d5aa9058f2b6828e953b2859a28265918e780cc87bbb86162d186`.
`python scripts/smoke-vegas.py` passed the connection check. The attached
MCP client still advertised the previous evidence schema. A fresh stdio
server reported `restart_needed: false` and exposed both new fields.

- **Live VEGAS.** Added a generated 360-frame motion and audio fixture to
  an empty project. Preflight found no problems or warnings. The approved
  AVC 1080p 29.97 NVENC render completed without warnings. Undo of the
  fixture insertion restored the starting revision, zero tracks and zero
  events. No project was saved.
- **Render measurements.** `cutbridge_check_render` returned `ok: true`
  with 360 frames at 30000/1001 fps, zero decode errors and no black
  intervals. The flash landed at frame 90 and the cut at 180 (6.006 s).
  The export measured −27.4 LUFS and −11.1 dBFS true peak. Its AAC stream
  ended at 11.947 s, about 65 ms before the 12.012 s picture ended. The
  10 fps review retained that audio endpoint. See the controlled exports below.
- **Evidence through fresh MCP and FFmpeg.** Compared render frame 75
  onward with a 4:3 reference starting at frame 60 at 24000/1001 fps.
  At 1× and 0.25× the 960×270 pairs showed the flash at tick 15 on the
  left and ticks 15–16 on the right. The 1× audio matched the render
  (0.9999 correlation at zero lag over 0.98 s). The silent 30-frame clips
  lasted 4.004 s at 0.25× and 2.002 s at 0.5×. The latter crossed the cut
  at tick 15. All 150 labels matched independently numbered FFmpeg
  references by decoded luma. Repeating the quarter-speed request hit
  the cache. Slow audio, slow sampling and a short right range were refused.
- **Music energy.** The rendered test pulses produced 120.05 BPM, five
  complete groups and a shift at 6.275 s (+8.4 dB full, +12.6 dB low).

Scope was the release's video review workflow. No subjective playback,
personal footage or full historical connector regression matrix was tested.

### Audio endpoint follow-up (same build and fixture)

CutBridge passed the same 360-frame range to `Project.Render` for each
template and moved the completed file without transcoding it. Both events
started at zero and lasted 12.012 s (576,576 samples at 48 kHz). Repeating
the AVC NVENC export reproduced all 560 AAC packets. A 6.006 s region
starting at 3.003 s produced 5.930667 s of AAC, a different gap.

To separate input and output timing, decoded the source AAC to a 48 kHz
PCM WAV limited to 576,576 samples. Replaced only the test audio with
that WAV in a second test project state. Both inputs gave the same output
lengths. Offsets below compare the PCM-input exports with the source
waveform at three pulse onsets. Positive values mean later sound.

| VEGAS template | Audio samples | Duration | Waveform offset |
|---|---:|---:|---:|
| Wave 48 kHz 24-bit stereo PCM | 576,575 | 12.011979 s | 0 |
| AVC Internet HD 1080p 29.97 fps | 576,512 | 12.010667 s | +44.000 ms |
| Same AVC preset with NVENC | 573,440 | 11.946667 s | −21.333 ms |

The 65.333 ms stream shortfall follows the VEGAS NVENC export path. The
test does not isolate a particular encoder or muxer component. Importing
the original AAC also delayed the WAV output by 2,048 samples relative to
the PCM input. The original MP4 therefore played the pulses 21.333 ms late.
The CPU template improved the endpoint but did not restore sync.

With the aligned WAV mix and copied NVENC video, FFmpeg reported 12.012 s
for both streams. The H.264 bitstream was byte-identical. Pulse offsets
were zero and correlation with the source over the final 3,136 samples
was 0.9998. The 10 fps, 120-frame review held 12.000 s of each stream.
All render checks passed, including the original short audio. The check
does not guarantee matching stream endpoints. Both test insertions were
undone and the initial empty timeline revision was verified each time.

## Tally panel, connector 1.0.0, design-preview build 2026-12-06 (not in VEGAS)

The CutBridge window was redrawn (state band, agent-to-project rail, two-column body). Not installed and not seen in
VEGAS: every observation below comes from the same `BridgeWindow` class hosted outside VEGAS in its design-preview mode
(`new BridgeWindow(null, mailbox, true)`, sample data, no `Bridge`), captured with `DrawToBitmap` at 100 % scale.

- Seven captures read: rendering 62 %, ready, awaiting approval, VEGAS dialog open, stopped, could not start, and ready
  in high contrast. Band colour, state word, rail, approval facts, jobs tape, log, settings and agent list matched the
  HTML mock the user approved, with these differences: the setting reads "Auto export: Off, ask me | On", the jobs line
  says "declined", and during a render the part still to do is the darker one (contrast of the white text).
- Simulated tests: `scripts/Test-Vegas.ps1` passed (the theme's contrast pairs are part of the rules tests),
  `python -m unittest discover -s tests` 490 OK.

Installed afterwards (`scripts/Install-Vegas.ps1`, VEGAS closed, exit 0; installed SHA-256 equals the build,
`292fd310…e430`). VEGAS then opened by the user with the panel open: the heartbeat reports version 1.0.0, that
`build_sha256`, `ready`, export mode approval; `python -m cutbridge --status` reports online. No job was sent. The
window itself was not looked at by the agent. Asked whether the panel displays correctly in VEGAS, the user answered
that it conforms; which of the suggested points they tried (Stop and Start, Tab order, clipped text) was not said.

Not checked: in VEGAS, the rendering, approval, dialog and failed states; the real title bar, Tab order and focus rings with a keyboard, tooltips, 125 % and
150 % scaling, a screen reader. `docs/live-checks.md` has the checks to run after an install.

## Connector hardening and passage sheets, live check 2026-12-06 (connector 069dab81, VEGAS Pro 23)

Sources at `4d6cbcb`, CutBridge 0.8.0. `scripts/Install-Vegas.ps1` with VEGAS closed: exit 0, the installed
`CutBridge.Vegas.dll` has the same SHA-256 as the fresh build (`069dab81…855ea`), the previous one saved under `work/`.
A second run: "Already installed", no new backup (live check 1, first two parts; the third, a DLL held open, not run).
VEGAS 23.0.0.302 then opened by the user on an empty unsaved project (1920x1080, 29.97 fps), CutBridge panel open. The
running MCP server was older than the sources (`restart_needed: true`), so every call below went through the current
code on disk (`cutbridge.bridge.Bridge`). No image was opened; `media_transfer` is `none`.

Passed in VEGAS:

- Heartbeat: `build_sha256` equals the build; `all_files`, `all_entries`, `requests_directory_exists` and
  `request_probe_exists` are gone. `python -m cutbridge --status` exit 0, `ready`.
- `scripts/smoke-vegas.py --edit-empty-project`: `connection`, `edit_split` and `delete` passed (no `--save`, so no
  save or render).
- Track mute and solo: each `get_project` track carries `mute` and `solo`. The user clicked Mute on an adjustment track
  and on an audio track, and Solo on two video tracks: `get_project` showed exactly those states, and the revision
  changed (`615efaca…` to `b116d0c7…`) with no CutBridge job in between. Mute on a plain video track not clicked.
- Panel closed and reopened by the user: the connector came back `ready` in the same VEGAS process with a new
  `project_token` (live check 3, token part).
- Failed mutation and undo (live check 6, REL-11): `add_effect` Brightness and Contrast (J1), then `add_effect` with an
  unknown parameter failed with the list of real parameters, `revision_before == revision_after`, `timeline_changed:
  false`, still one effect; `undo_last(J1)` completed (`restored: null`), the effect gone and the revision back to the
  one before J1; a repeated `undo_last(J1)` refused.
- Pan/crop `replace: true` with a keyframe at 99 s on a 5 s event: refused before any change (revision and keyframes
  unchanged). The rollback path behind it was therefore not reached.
- Track insertion: `add_generated insert_at: 1`, `add_clips insert_video_track: 2` and `add_adjustment_track index: 0`
  put the new track at exactly that index; `insert_at` without `expected_revision` is refused by the server.
- `vegas_preflight`: gaps 0-10 s and 15-20 s reported as problems; a 1920x1080 pan/crop box on a 1280x720 source as
  `foreign_size_box`; a 1080p template adds nothing, a portrait or 720p template adds `template_size_mismatch` as a
  warning (the project had no Track Motion, so the problem case was not exercised). 0.2 to 0.4 s per call.
- `scripts/verify-render.py`, export mode approval: 6/6. The script printed its approval notice at start,
  `WAITING FOR APPROVAL: <file> (<template>) - click Export in the CutBridge panel (job …)` once per render, and
  "Approved; waiting for vegas_render to finish..." after each click. A render cancelled at 5 % failed and left no file.
- `scripts/verify-targets.py`: 16/16. Stable event ids across insertion; stale index, stale `expected_revision`, foreign
  `project_token` and deleted id refused without change; 771 events over 2 pages with unique ids (no oversize reply at
  that size); a 2 s WAV region render; a 40 s render whose status stayed `rendering` (20 samples, heartbeat age at most
  2.1 s, never `uncertain`). The user had switched Auto export on before this script, so its renders did not wait.

Passed with the real FFmpeg on `work/live-fixtures` (Python only, not a VEGAS check):

- `cutbridge_contact_sheet fps`: `clip_a.mp4` at 30 shows its 150 frames once each over 5 chained sheets;
  `clip_1080p60.mp4` at 30 shows 300 real frames in order; `vfr.mp4` at 12 shows 65 real frames in order;
  `dual_audio.mp4` gives null `levels_db` (silent first stream) and `notes` names the 2 streams; `long_clip.mp4` (10 fps)
  refuses 12 with the value to use.
- Live check 12, `cutbridge_check_render`: the one-frame black interval at 2.0 s in `black_flash.mp4`; `truncated.mp4`
  `ok: false` (6 decode errors, 3.947 of 9.993 s); `dual_audio.mp4` warns about its second stream.

Not run: `scripts/verify-creative.py` (needs a 1080p60 rush), live checks 2, 4, 5, 8, 10, 11, 13 to 17 and 19, and an
edit receipt over 1 MiB. Cleanup: the test projects were replaced by new empty ones with `vegas_new_project
discard_changes: true` on the user's instruction; the project left by `verify-targets.py` is open and unsaved.

## A black outline on subtitles, 2026-11-13 (connector 9587f3bc, VEGAS Pro 23)

White subtitles over a white Solid Color, ink measured through FFmpeg (dark pixels, luma under 64, and the median length of
dark runs along rows), no image opened. `OutlineWidth` with a black `OutlineColor`, Arial 16 at 1920x1080: 1 drew a grey
trace (darkest pixel 62), 2 a 1 px edge (615 dark pixels), 4 about 1 px (2301), 8 about 3 px (5723), 16 about 8 px (12146,
starting to fill the letters' inside). 8 was kept for every style. With it, as the server now sends it (passed as
`parameters` here: the running MCP server was older than the sources): `clean` about 3 px, `bold` 5 px, `minimal` 3 px in
landscape; `clean` 3 px and `bold` 5 px in 1080x1920, the text still inside the frame (x 104 to 975 and 116 to 964).
Over black the outline cannot be seen and changes nothing. Not looked at by eye. Cleanup: test events deleted (revision
e12757ec32eed2f8), project back to 1920x1080, not saved.

## Tall subtitle blocks moved inside the frame, 2026-11-13 (connector 9587f3bc, VEGAS Pro 23)

The connector built from the current sources (`build_sha256` 9587f3bc…, the same as `bin/CutBridge.Vegas.dll`), installed
by the user; VEGAS started with `scripts/Start-Vegas.ps1`. New empty unsaved project, black Solid Color; ink boxes
measured through FFmpeg, no image opened.

- Portrait 1080x1920, style `bold`, the 70-character cue: `size_drawn` 13.5, `refitted` 1, `moved` 1, 7 lines. At
  `bottom` its `Location` y went from 0.15 to 0.342 and the ink ran from y 768 to 1780 (140 px above the bottom edge);
  at `top`, 0.85 to 0.658, ink from y 162 to 1175. Both inside the frame. Passed. The estimate is generous: 1238 px
  estimated, 1013 px of ink.
- Portrait, style `clean`: no `moved`; the short cue (x 359 to 721, y 1599 to 1663) and the 4-line cue (x 108 to 971,
  y 1452 to 1828) drew exactly as in the previous check. Unchanged, as intended.
- Landscape 1920x1080, style `bold` (Arial Black 24): the same cue was `refitted` (4 lines) and `moved` (y 0.347): with
  42 characters per line it would have been wider than the frame. Not measured on a snapshot (the project was switched
  to portrait before the snapshot).

Cleanup: the 6 test events deleted (revision e12757ec32eed2f8, 0 events), project set back to 1920x1080, not saved.

## Portrait subtitles and chip state after the fixes, 2026-11-13 (connector 186d092c, VEGAS Pro 23)

The connector built from the sources of 2026-11-12 (`build_sha256` 186d092c…, the same as `bin/CutBridge.Vegas.dll`),
installed by the user. Empty unsaved project, black Solid Color background; ink boxes measured through FFmpeg, no image
opened (`media_transfer` none).

- Landscape 1920x1080, style `clean`: no `refitted` or `size_drawn` in the receipt; ink boxes identical to the day before
  (short cue x 779 to 1141, y 885 to 949; long cue x 264 to 1656, y 837 to 1016). Unchanged, as intended.
- Portrait 1080x1920, style `clean`: `size_drawn` 9, `refitted` 1. Short cue x 359 to 721 (the landscape width in pixels);
  the 70-character cue on 4 lines, x 108 to 971, y 1452 to 1828 at `bottom` and 108 to 484 at `top`: inside the frame.
  Passed.
- Portrait, style `bold` (Arial Black, `size_drawn` 13.5): 7 lines inside the width (x 123 to 957) but from y 1137 to the
  frame's last line (1919): the bottom line ran past the edge. **Failed**; fixed afterwards in the sources (the block's
  Location y moves just enough to stay 2 % inside the frame, receipt `moved`), built, simulated suites pass (301 rule
  checks); not installed nor checked in VEGAS yet.
- Checked state, read through MSAA: `Keep media open`, `GPU` and `Off` now report `checked` (0x10) and the others do not,
  matching `cutbridge_status` (`keep_media_open` true, `encoder_preference` gpu, `interpolation` off). Passed. Narrator's
  announcement was not listened to.

Cleanup: the 7 test events deleted (revision e12757ec32eed2f8, 0 events), project set back to 1920x1080, not saved.

## Subtitles, generators and the panel's accessibility in VEGAS, 2026-11-12 (connector f1eae2e0, VEGAS Pro 23)

Run in VEGAS itself through the MCP server, on the empty unsaved project left by the lots F and G check (1920x1080,
29.97 fps), with Solid Color backgrounds made for the purpose. Snapshots were measured as numbers (pixel bounding
boxes through FFmpeg), none opened (`media_transfer` none). The MCP server process ran the code before the R1 to R5
fixes (`restart_needed` true); none of those fixes touches subtitles or generators.

Passed:

- Subtitle positions: `Location` y counts from the bottom. Short cue (style `clean`, Arial 16) over black, centre of its
  ink box at 0.849, 0.499 and 0.149 of the height from the top for `bottom`, `center` and `top` in 1920x1080, the same
  in 1080x1920. The 70-character cue wrapped to two centred lines (box x 264 to 1656 in 1920x1080).
- Contrast over black: text luma 255 on 0.
- `vegas_set_effect generator:true preset: "Red"` on a Solid Color: `Color` read back `[1,0,0,1]`. An unknown preset on
  a title was refused ("Generator 'Titles & Text' has no preset …"), revision unchanged.
- Shared media: after splitting a Solid Color, a change without `include_shared` was refused with both event IDs,
  revision unchanged; with it, `shared_events: 2` and both read `[0,0,1,1]`.
- `set_effect generator:true text` on a subtitle title: RTF kept Arial and `\fs32`, the new text written.

Failed or found:

- **Unreadable over a light picture**: style `clean` (and the other styles) set white text with no outline and no shadow
  (`OutlineWidth 0`, `ShadowEnable false` read back), so over a white background every snapshot was uniform white.
  `OutlineWidth 1` with a black `OutlineColor` drew only a thin grey edge (darkest pixel 62, one pixel under 64 in the
  text box). Not changed then: the styles' look is the user's choice. The user then asked for a black outline: added
  2026-11-13 (section above).
- **Portrait overflow**: in 1080x1920 the same 70-character cue at the default `max_line_chars` 42 has ink from x 0 to
  1079, so both lines are cut at the frame's edges (size follows the frame height). Fixed in the sources afterwards
  (`Actions.AddSubtitles`, `OutputRules.FitLines`): the size counts against the frame's short side and lines wider than
  90 % of the frame are broken further; GDI predicts 4 lines within 972 px for that cue at 1080x1920 and no change at
  1920x1080. Built, simulated suites pass (297 rule checks); not installed nor checked in VEGAS yet.
- **Checked state not exposed** (`vegas/BridgeWindow.cs`, `Chip`): read through MSAA (`oleacc`
  `AccessibleObjectFromWindow` on each control window), every chip has its name and role 44 (check button), but its
  state is only `focusable` (0x100000), never `checked` (0x10), including `GPU` and `Off`, which were selected
  (`encoder_preference` gpu, `interpolation` off). Read only, nothing clicked. Fixed in the sources: `Chip.Checked`
  notifies a state change and its accessible object adds `Checked`; built, simulated suites pass; **not installed nor
  checked in VEGAS yet** (needs VEGAS closed, `Install-Vegas.ps1`, a restart). The .NET managed UI Automation client
  showed every control as an unnamed pane: it does not show what screen readers read here.
- The preset name VEGAS reports does not describe the generator (seen again): after preset "Red" it reported "Green".
- A snapshot whose title had a thin outline over white was reported `uniform: true` though it held a drawn title.

Not run: a title typed in VEGAS by the user, keyframed generator parameters, Narrator, Windows high contrast, a baked
clip opened in VEGAS, and the render of an edited title: the 2 s render (1080x1920, NVENC template) waited in the panel
and was not approved; its job failed with `approval: timed_out` after 30 minutes, nothing rendered, not resubmitted.
Cleanup: the 22 test events were deleted with `vegas_delete_event` (revision e12757ec32eed2f8, 0 events), the project
set back to 1920x1080; the two tracks CutBridge created stay, empty, and the project was not saved.

## Review defects R1 to R5, 2026-11-12 (Python with the real FFmpeg 8.1 on synthetic files; not in VEGAS)

Each defect was first reproduced by a failing test, then fixed. 445 Python tests pass (433 before, none skipped on this
machine); `scripts/check-publication.py`: 0 findings; `git diff --check` clean; tool list unchanged at 60 tools,
63596 bytes. No connector code changed, so `Test-Vegas.ps1` and `Build-Vegas.ps1` were not run.

- R1, frame count: a VP8 WebM with hidden alt-ref frames (libvpx, two passes) has 126 packets for 120 decoded frames;
  profiles said 126, evidence accepted frames past 119, interpolation failed ("Extracted 120 frames for a block of 126").
  Now `ffprobe -threads 0 -count_frames` when the container holds no count: 120, `frames_source: decoded`, and the
  interpolation doubles it to 240. Cost on a minute of 1080p60 H.264 in Matroska: 0.46 s for the packet count, 67 s for
  `-count_frames` alone, 5.8 s with `-threads 0` (a scene-detection pass: 5.7 s). A packet count cached before is
  not read (new key); its file stays until pruning. A 2 s picture with 6 s of sound: still 60. An MP4 runs no count.
- R2, sound delay: a MOV whose tone starts 0.8 s after the picture gave clips whose sound started at 0.0003 s. Now
  0.80 s from frame 0 and 0.30 s from frame 15 (evidence) and from 0.5 s (effects preview); a sound in step is
  unchanged (a kick 0.25 s into a clip from 1 s). The measuring helper now writes the silence before a late sound
  (`aresample=first_pts=0`); measured within 1 ms, tests allow 20 ms (an AAC frame).
- R3 and R3b, loudness: a tone starting at 2 s gave an empty series; ebur128 logs from 2.1 s, and its first windows
  of a late sound read -120.7 LUFS until 400 ms of sound are in (they were stored as -70, a silence). The series now
  starts at the first full window: `first_end_seconds` 2.5, 20 values, no score bar before 2 s. A sound 0.2 s late now
  starts at 1.0 s instead of 0.5 s (changed on purpose). Synchronous sound, a late picture, a gap and NaN unchanged.
- R4, background profile: with the measurement held, a poll past the deadline (this process after its grace, another
  process at the deadline; clocks moved, no waiting) served `failed`, then the owner wrote a profile document. Now the
  document and the completed reply are written under the reply's lock: after a served failure, no document, no journal
  entry, `verify` ok. The deadline is the sum of the passes run: 4260 s for a file with sound and a frame count,
  6060 s when the frames must be decoded.
- R5, bake warnings: a receipt without its HDR warning (simulating one from before that warning) was reused without it.
  The reply now adds the current source warnings (PQ, HLG, alpha, pixel format), keeps the earlier ones (processor
  encoder), and neither the receipt nor the clip is rewritten. Stubbed tests, and one with the real FFmpeg on a source
  whose PQ tags were checked by ffprobe first.
- M1: `verify` reports `coherence` (unknown token names, bake and VEGAS entries confirmed or not by their receipt or
  job reply, compared sketches' region and shape, budget counts). Simulated workspace only.
- M2: an identity bake of a 320x180 `testsrc2` (8-bit, PQ-tagged and untagged) measured PSNR y 54.0, u 34.5, v 32.0 dB
  and SSIM 0.989 with NVENC; the test keeps 3 dB and 0.01 below. This is not HDR fidelity.
- Not checked: VEGAS (the new section of `docs/live-checks.md` lists subtitles, generators, accessibility and a baked
  clip), the real RIFE, HDR pictures by eye.

## Lots F and G in VEGAS, live check 2026-11-12 (connector 0f9f3daa, VEGAS Pro 23)

Run in VEGAS itself through the MCP server, on an empty unsaved project (1920x1080, 29.97 fps), with test events made
for the purpose: a Titles & Text event (Arial 48, "CB test F", 0-5 s), a Solid Color event (6-10 s), a PNG still with
Brightness and Contrast (11-14 s) and a WAV tone on an audio track. `cutbridge_status`: online, `restart_needed` false,
`build_sha256` 0f9f3daa…bd1f. Images were measured as numbers (`cutbridge_frame_stats`, pixel bounding boxes through
FFmpeg); none was opened, `media_transfer` being `none`.

Passed, inspection (lot F):

- `vegas_list_effects event_id=<title>`: `target {track_index, event_index, event_id}`, `kind: video`, `effects: []`,
  `generator {plugin: "Titles & Text", preset: "(Default)", ofx: true, parameters (17, Text first), shared_by: [itself]}`,
  `project_token`, `revision`.
- VEGAS kept the RTF byte for byte: the `Text` read back is exactly `TitleRtf`'s output
  (`{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0\fnil\fcharset0 Arial;}}\viewkind4\uc1\pard\qc\lang1033\f0\fs96 CB test F\par}`),
  so `OutputRules.TitleStyle` read the font and size back in every lot G call below.
- `vegas_list_effects event_id=<still>`: Brightness and Contrast with `ofx: true`, 7 parameters, and `Brightness` with
  `animated: true`, `keyframes` 0 s 0 linear, 1.5 s 0.3 smooth, 3 s -0.2 hold, `keyframes_total: 3`, as written by
  `vegas_add_effect`; `generator: null` on this media event.
- `track_index=0` (video, no track effect): `{target, kind, effects: []}` with no `generator` key. `track_index=1` (audio):
  Track Noise Gate, Track EQ, Track Compressor, each `ofx: false`, `parameters: []`, `preset: null`. The audio event:
  `kind: audio`, `effects: []`, `generator: null`.
- `vegas_get_project detail=true`: the title has `generator {plugin: "Titles & Text", preset: "(Default)"}`, the solid
  `{plugin: "Solid Color", preset: "Black"}`; the still has no `generator` key.
- Revision 47dc0b547841a54d before and after all these reads and a `vegas_snapshot`.

Passed, edit in place (lot G):

- `text` alone: the RTF kept `Arial` and `\fs96`; revision 47dc0b54… to 32d8ce7c. The snapshot's text box kept its top
  edge (y 442) and cap height; the longer line ran to both frame edges (1054 to 1918 px wide), on one line.
- `text`, `font: Times New Roman`, `size: 24`: RTF `Times New Roman`, `\fs48`; text box 86 px high against 190 at 48.
- `parameters [TextColor red]` alone: `TextColor [1,0,0,1]`, the text and its RTF unchanged; snapshot text red (255,0,0).
- After `fade_in` 0.5 s, `fade_out` 0.75 s and a Gaussian Blur on the title, a `text` change left `start` 0,
  `duration` 5, the fades and the effect as they were (`get_project detail`).
- `plugin: "Solid Color"`, `parameters [Color blue]`: read back `[0,0,1,1]`; the snapshot's centre pixel is (0,0,255).
- Refused with `revision_before` = `revision_after` and `timeline_changed: false`: a raw `Text` parameter ("The Text
  parameter is RTF; pass text (with font and size) instead. Nothing was changed."); `generator: true` on the PNG event
  ("Selected event's media is not generated…"); `plugin: "Titles and Text"` and `plugin: "Solid Color"` on the title
  ("The event's generator is Titles & Text, not …"); `text` with `font` and `size` on the solid ("Plug-in 'Solid Color'
  has no parameter 'Text'…").
- Shared media: after `vegas_split_event` of the title at 2.5 s, `list_effects` on the right half gave `shared_by` with
  both event IDs. Without `include_shared` the change was refused ("This generated media is shown by 2 events …"),
  revision unchanged; with it, it completed (`shared_events: 2`) and snapshots at 1.5 s and 3.5 s are identical files.

Observed, not a failure of these lots:

- `text` alone on a Solid Color event is refused with "The title's font and size could not be read (its text was not
  written by CutBridge); pass font and size." Nothing changes, but the message points at font and size rather than at
  `text` not applying to a solid colour. Changed after this check: a generator without a `Text` parameter now refuses
  `text` with "text, font and size apply to a title (Titles & Text); '<plugin>' has no Text parameter." Installed and
  checked in VEGAS the same evening (connector f1eae2e0, same sources): `text` alone, and `text` with `font` and `size`,
  on a new Solid Color event both returned that message with the revision unchanged; `text` alone on a new title
  still kept Arial `\fs60`. Test events deleted, project not saved.
- A new Solid Color event reports `preset: "Black"` while its `Color` is `[1,1,1,1]` and its snapshot is white
  (luma 255 everywhere). The preset name VEGAS reports does not describe the colour drawn.

Not tested: a title written by hand in VEGAS (foreign RTF) read by `list_effects`, `include_shared` on a solid colour,
`vegas_set_effect` with a `preset` on a generator, Titles & Text `parameters` with keyframes, and a render of the edited
title. Cleanup: the five test events were deleted with `vegas_delete_event` (revision 12bbcc3c529fe0a4, 0 events); the two
tracks CutBridge created stay, empty, and the project was not saved.

## Audit fixes D1 to D6, inspection and title editing, 2026-11-12 (Python with the real FFmpeg 8.1 on synthetic files; C# simulated; not in VEGAS)

Each defect was first reproduced by a failing test, then fixed. 433 Python tests pass (412 before, 21 new);
`scripts/Test-Vegas.ps1`: Protocol, Session, Rules (293 checks) and Mailbox pass, simulated connector tests;
`scripts/Build-Vegas.ps1` builds. Tool list 63596 bytes (60 tools).

- D1, seek: a 30 fps Matroska file whose streams both start at 0.5 s showed frame 75 (luma 211 against 168 for frame 60)
  in an effects preview asked for frame 60; `beside` and bakes likewise, and interpolation blocks extracted 66 frames for
  80 (the seek added the absolute start time). All seeks now use `profiles.seek`; the preview, `beside` and a 3-frame bake
  show frames 60 to 62. Preview keys gain `seek=2`; a bake key changes only for a file whose start is not 0.
- Three suspicions of the audit, each confirmed by a failing test before it was fixed: interpolation counted cuts from the
  file's start (a picture starting 0.5 s after the sound got a generated frame where the cut at frame 60 should hold), and
  copied the sound with the picture moved 0.5 s against it (start gap 0.0 instead of 0.5 s); the sound of an evidence clip
  and of an effects preview clip from frame 0 started 0.2 s early (first kick at 0.2515 s instead of 0.45 s). Fixed: cuts
  minus the picture's lead, the joined picture muxed with `-itsoffset`, frame 0 reached by a seek with the sound trimmed.
- D2, frame count: a 2 s picture with 6 s of sound in Matroska (no `nb_frames`) counted 180 frames in profiles and evidence
  and 181 in interpolation; now 60 (`ffprobe -count_packets`, cached), with `frames_source`. An MP4 runs no count.
- D3 and D6, music: a 5 s music made the profile fail (`beat_grid needs at least 10 s`); now the profile is returned with
  `absent`. A 20 s picture with 10 s of sound and 10 s of music: beat ticks and loudness bars stay in the left half of the
  score, under a lighter band; `covered` is `[0.0, 10.0]`.
- D4, display shape: a 160x90 source with 2:1 pixels filled a 320x180 frame-sheet cell (now 320x90, centred), extracted
  frames and contact sheets were 320x180 (now 320x90), evidence rows 108 high (now 54), effects strips 90 high (now 46;
  44 with `beside`). Score thumbnails used the frame sheet's filter; they are now 22 high in their 80x45 cell. 16:9, portrait and 4:3 sources keep their sizes.
- D5, contrast: the new filled-pairs check failed on white on #0A84FF before the fix; it passes with the base colour.
  Not looked at on screen, nor in Windows high contrast, where the button draws `WindowText` on `Highlight`.
- Inspection (`vegas_list_effects` with a target), `get_project detail` generators, `vegas_set_effect generator`: schema
  and validation tests, and `OutputRules.TitleStyle` reading back the font and size `TitleRtf` wrote (a foreign RTF is
  refused). The connector code builds; none of it ran in VEGAS. Whether VEGAS keeps the RTF it is given byte for byte, so
  that `TitleStyle` reads it back, is not measured.
- Not checked: real VEGAS, the real RIFE, HDR sources, Windows high contrast and Narrator.

## Review of the art-direction tools, 2026-11-10 (Python with the real FFmpeg on synthetic files; not in VEGAS)

An independent read of the change found nine points; each was checked, eight fixed, one covered by new tests. 412 Python
tests pass (9 new), and 412 on Python 3.11 with FFmpeg off `PATH` (99 skipped); 0 publication findings;
`scripts/Build-Vegas.ps1` builds. Tool list 63590 bytes (`cutbridge_profile` gained `background`).

- Defect found and fixed: evidence packs sought `(first - 0.5) / rate + start_time`, but FFmpeg counts an input `-ss` from
  the file's earliest stream, so on a file starting at 0.5 s every pack showed frames 15 later (rows around cut 60 all
  light). Seeks now add only the picture's lead over that start. New tests: a stream starting at 0.5 s, and a picture
  starting 0.3 s after the sound, show the dark frames before the cut and the light one on it. The effects engine's
  `fx.py` (`_range`, `_beside`) and `interpolate.py` use the same formula; reported to that workstream, not changed here.
- Measured and handled: scene-change and loudness times count from the file's start, the PCM `beat_grid` reads from the first
  audio sample, and `beat_grid`'s `-ss 0` drops 0.28 s of a sound that starts 0.3 s before the picture. Profiles now count
  cuts from the first video frame, shift the file's beats by the sound's lead (a 0.2 s late sound: offsets within 12 ms),
  and offer no file beats when the picture starts after the sound. `media.beat_grid` itself is unchanged.
- Defect found and fixed: appending to a journal whose last entry had been edited chained onto the edit and moved the head,
  so `verify` then reported nothing. The new entry now records `head_mismatch`, and `verify` reports it.
- Fixed: a memory case had no size cap (a 600 KB case was stored but could not be read, listed or deleted); a failed head
  copy failed a put whose document and entry were written (a retry would duplicate it); a missing loudness step moved every
  later value; the advice for more than 1000 cuts named an argument the tool lacks; a profile too large to store lost its
  measurement; a journal entry with a non-text type made later puts fail; an init stopped before its first entry left a
  folder nothing could use.
- Covered: the profile arithmetic (cuts, offsets, a loudness gap, a nan value) now runs with FFmpeg stubbed, so CI tests it.

## Profiles, evidence packs, memory, media transfer, 2026-11-10 (Python with the real FFmpeg on synthetic files; not in VEGAS)

403 Python tests pass (21 more than the documents step), 0 publication findings, `scripts/Build-Vegas.ps1` builds
(connector unchanged). On Python 3.11 with FFmpeg off `PATH`, 403 pass with 96 skipped, as in CI. Tool list 63532 bytes
(limit raised to 63600); the 56 tool schemas of the previous commit are byte-identical. Sources generated by FFmpeg 8.1:
shots alternating dark and light with cuts at known frames, 120 BPM kicks, a per-frame luma ramp.

- Profile: cuts found on the exact frame at 24000/1001, 30, 60000/1001 and 60 fps; shot durations add up to the frame count;
  cut-to-beat offsets within 12 ms of each cut frame's own distance to the beat (at 30 fps, a cut frame 83 ms after a
  beat read 79 ms); beats from a separate music file shifted by its start; momentary loudness every
  0.5 s; the same profile from a fresh cache; no verdict word in the output. Mixed rate: a 60 fps file profiled against a
  59.94 timeline's sequences (frame 300 of the timeline is frame 300 of the file after one snap).
- Evidence: frame k of a 40-frame clip from frame 100 matches source frame 100 + k (each frame's level is nearest to its own
  source frame among the 40), with sound and a burned number box; rows around cuts change on the cut frame; the score image
  draws the cuts, beat ticks, loudness bars and the shots' middle frames. Sample images looked at: numbers readable.
- Memory: a case without the user's words refused; `this_video` by default; narrowing only; delete removes the file; C5
  export of effect-item cases (an accept from the user's words is kept).
- Media transfer: the three image tools attach their picture only with `session_model` or `external_allowed`; `none`, an
  empty or an unknown value attach none and say why; `cutbridge_status` reports it; `--media-transfer` sets it at start and
  refuses an unknown value; a brief records it; no tool argument sets it.
- A simulated MCP session through the documented method (status, brief, material, intention, seal, proposal, evaluation,
  decision, C1 export, a memory case, verify): no error, no picture, no request to VEGAS, the declared model recorded.

Not checked: a profile or evidence pack of a real recording, long files (a 30 min profile decodes the whole file several
times), the score image with many shots, a real MCP client listing the new tools (restart needed), and anything in VEGAS.

## Art-direction documents, 2026-11-10 (Python tests only; not in VEGAS, no recording)

382 Python tests pass (33 new: 32 in `tests/test_direction.py`, one in `tests/test_server.py`), 0 publication findings,
`scripts/Build-Vegas.ps1` builds (connector unchanged). Tool list 59262 bytes (limit raised to 59300); the 56 existing
tool schemas are byte-identical to the previous commit. Covered by simulated tests on temporary folders and
generated bytes:

- Validation: unknown fields refused at every level except inside `experimental` and `intention.fx` (stored unchanged);
  server-written envelope fields, server-only types, a newer version and an outdated write refused; a version still read
  after the current one moves on; text, document and journal-entry caps; NaN and unpaired surrogates; findings without range
  or evidence, an `integrity` finding on a declared choice, an appraisal with a score; references of the wrong type.
- Material: file identity compared with the disk (`modified_ns` as a string); times, ranges and frames against a stubbed
  duration and rate (variable rate: frame refused, time warned; 30000/1001 rate), and against a 2 s clip generated by
  FFmpeg; a failing ffprobe refuses the item. Every refusal leaves the workspace's files unchanged.
- Storage and seal: no document overwritten (an existing file under a new id is kept); supersession once; outside edits
  reported by `get`, `verify` and `export`; seal with VEGAS disconnected and connected (declared token compared with the
  heartbeat), timeline required with sequences and normalised; amend marked late after an evaluation; no request ever
  written to the mailbox.
- Journal: chain and head copy; `verify` reports an edited middle or last entry, a removed middle or last entry, an inserted
  entry, reordered entries, a missing head copy, an edited or unjournaled document, a stray file and a removed documents
  folder; two threads appending 16 entries get distinct, contiguous numbers.
- The canonical hash of a fixed document is the same on Python 3.14 and 3.11 (3.10, in CI, not run here); the suite passes
  on Python 3.11 without FFmpeg on PATH (the FFmpeg test is skipped).

Not checked: a call through a real MCP client (the server must be restarted to list the tool), a workspace on a network
share, and anything in VEGAS (nothing in this step uses it).

## Effects preview on a real recording, 2026-11-10 (Python with the real FFmpeg; not in VEGAS)

Source: a 2560x1440 60 fps OBS game recording (H.264, time base 1/90000, stamps in whole milliseconds), 150 frames from
59.0 s, the five built-in impact chains and a whip, each as a clip with sound, two regions and the source beside.

- Defect found and fixed: `beside` stamped frames with `setpts=N*1/(60*TB)`, which truncates on a 1/90000 time base (1499
  ticks instead of 1500), so the two sides of `hstack` drifted apart: frames 1 to 4 doubled, the effect 2 frames (33 ms) behind
  its sound, the beside side one frame more, the last 2 frames lost; strips with `beside` were affected the same way. Synthetic
  sources on a 1/15360 time base hid it. Frames are now stamped in integer ticks (`settb=1/60,setpts=N`). New test: both
  sides of a clip and of a strip of a 1/90000 source show frame 30 + k (it failed before the fix with the same doubling).
- After the fix, every frame of both sides of the five 150-frame clips matched to the source by timestamp (decoded from the
  start, without seeking): 0 mismatch; the same check finds 278 on a clip made before the fix. Sound within 0.25 ms of the
  source. Without `beside`, clips were already exact before the fix.
- 349 Python tests pass, 0 publication findings; the 17 reference strips are still identical to 0.8.0 (pixels, bytes,
  `exposure`).
- Observed on that recording: the `impact_bloom` flash lands on the kill frame; the edge check reports `whip_out` (+19.4 points
  on the left) because the move carries dark scenery into the band, with no black border on the frame; region SSIM of the
  kill feed falls to 0.11 to 0.13 with `punch`, `shake` and the three-effect chain (unreadable for about 5 frames), 0.40 with
  `chroma_zoom` `strong`, 0.89 with `impact_bloom` `strong`.

Pending, not covered by the checks above:

- Artistic verdict, the user's: six clips in motion with sound and the source beside (`chroma_zoom` `strong`,
  `impact_bloom` `strong`, `punch`, `shake`, the three-effect chain, a `whip_out` then `whip_in`). The technical checks do not
  stand for it.
- VEGAS: nothing in this step runs in VEGAS (a preview only reads files and writes the media cache), so none was run and none
  is required to close it.
- Not checked: a call through a real MCP client (the server must be restarted to load the new arguments; the clip-as-path
  reply is covered by a unit test), a reference with another aspect ratio beside, and the `libx264` fallback's determinism.

## Effects preview in motion, 2026-11-10 (Python with the real FFmpeg on synthetic files only; not in VEGAS, no recording)

348 Python tests pass (13 new), 0 publication findings. Tool list 57565 bytes (limit raised to 57600). On an NVIDIA GeForce RTX
5070 Ti with FFmpeg 8.1, sources generated with `testsrc2`:

- Same picture as 0.8.0: 17 strips (every level of every built-in effect, and a chain with `step` 2 and another layout) rendered
  by the 0.8.0 code before the change and by the new code: identical decoded pixels, identical files, identical `exposure`.
- Strip of 15 frames at 2560x1440 60 fps, median of five runs after a first: identity 1.47 s before, 1.43 s after; three
  effects chained 1.41 s before, 1.45 s after (+3 %). With `beside` and two regions: 1.59 s.
- Clip at 2560x1440 60 fps, three effects chained, `h264_nvenc`: 84 frames in 2.0 s (0.96 MB, 960x540); with `beside` and two
  regions 2.3 s (1.9 MB, 1920x540); 600 frames in 4.2 s (6.6 MB); with `beside` and two regions 5.5 s (13.2 MB).
- Twenty consecutive previews (strips and clips of 15 to 84 frames, four chains, fresh caches): no error, 35.3 s in all, at
  most 2.2 s each.
- Rendering tests: a clip holds every frame from `start` at the source's rate (frame 89 then 90 of a luma-step file); its sound
  lasts as long as the picture within a frame; a source without sound gives a silent clip and a warning; `beside` with the
  source itself and with a 15 fps copy shows the picture at the same elapsed time; the edge check reports a black band from
  its anchor frame and stays silent on identity and on every built-in level tried on white; the window check reports a frame
  changed after the window and stays silent inside it and on identity; a box blur lowers region SSIM under 0.9 (identity over
  0.98); an alternating gain gives four luma reversals (identity none); the same request in two empty caches gives the same
  decoded frames and measurements, strip and clip; a clip is cached, and a shader that does not compile leaves nothing.
- Simulated only: a run that passes its deadline (a shader that never ends was not run: it could reset the graphics driver)
  leaves nothing in the cache, for a strip and for a clip with sound and regions.

Not checked: a preview clip of a real recording, its playback by the user, the three built-in effects judged in motion, OBS
recordings' millisecond timestamps in a clip, a reference with another aspect ratio beside, and anything in VEGAS.

## Review fixes, 2026-11-10 (Python tests only; not in VEGAS)

335 Python tests pass (14 new). Tool list 56484 bytes. Covered by simulated tests: a lost `render_check` job is stored as
failed; `sort` and `token` validation; a `list_media` page refused after a file was removed between pages; inverted or empty
`allowed_black` spans refused before decoding and before a background job exists; the single submit deadline on a controlled
clock (no wait under the submit lock, no request written after the deadline, a ready VEGAS submitted at once without a budget).
With the real FFmpeg on generated clips: about 300 black intervals give 200 listed `unexpected_black` fragments, the full total,
`truncated`, and a problem naming the last one. Not checked in VEGAS: the submit deadline against a real busy VEGAS.

## Background render check, preview exposure, name filter, 2026-11-10 (Python with the real FFmpeg on real files; not in VEGAS)

321 Python tests pass. Tool list 56469 bytes. On the user's files, through `Bridge.call` with the current code:

- `cutbridge_fx_preview` at the drone shot of the first test (73.4 s, anchor frame 6): impact_bloom `medium` + chroma_zoom gave
  `exposure.peak` frame 6, 56.4 % near-white against 0.7 % without the chain, and a washed-out warning (the frame looked almost
  white on the strip); impact_bloom `light` with threshold 0.85 and flash 0.12 gave 4.6 % against 0.7 % and no warning. 2.1 to
  2.4 s per strip, as before the extra grey outputs.
- `cutbridge_list_media` with `match: 2026-11-07`: the eight files of that day (four `.mkv` and their `.mp4`).
- `cutbridge_check_render` with `background: true` on the 4K test render: receipt `running` at once, `completed` (ok, 887 frames)
  2.9 s later through `cutbridge_job_status`.

## Smaller replies and busy wait, 2026-11-10 (Python with the real FFmpeg on real files; busy wait simulated only)

318 Python tests pass (5 new). Tool list 56484 bytes, under the 56500 budget after shorter interpolate, contact_sheet and render
descriptions. Through `Bridge.call` with the current code, on the user's files:

- `cutbridge_list_media` of the 1293-file video folder, recursive, `sort: newest`, `limit: 5`: 913 characters (147,389 before for
  the whole list), `total` 1293, `next_offset` 5, the newest recordings first with their `modified` time.
- `cutbridge_audio_levels` of a 397 s recording at 1 s windows: 672 characters compact, 13,962 with `series: true`.
- `cutbridge_check_render` of the mastered test render with `allowed_black` 14.3-14.8 s: ok, `unexpected_black` empty, the raw
  black interval still listed; with 14.75-14.8 s allowed: not ok, one interval 14.698-14.75 s outside.

Not checked in VEGAS: the wait for VEGAS's own operation (`vegas_operation`) before submitting; simulated tests cover a busy
heartbeat that clears (one request, none written while busy) and one that outlasts the budget (refused, nothing queued). It needs a
new MCP session to be seen by an agent client.

## Agent client end to end on 0.8.0, live check 2026-11-10 (connector 0.8.0, build 7835841d; Claude Code through the MCP server)

A 14.8 s 2560x1440 59.94 fps test edit from two new 2560x1440 60 fps game recordings: four shots on one video track, four baked
clips on the track above (`impact_bloom` light + `chroma_zoom` medium on a shot, `whip_out` and `whip_in` across a cut, `punch` on a
cut), game sound kept. Every VEGAS tool and `cutbridge_fx_bake` (four clips, about 2 s each) returned `completed` in the submitting
call; no `cutbridge_job_status` poll was needed except for the render while it waited for approval.

- Right after `add_clips` of two 4.4 GB sources, `vegas_snapshot` was refused for about 10 s ("VEGAS is busy with its own render or
  operation", nothing queued), then succeeded.
- A first render waited for approval and failed after 30 min with `approval: timed_out`, nothing written. With Auto export on, the
  same request (`Internet UHD 2160p 59.94 fps (NVENC)`) completed in the call: 15.4 s, 0.96x real time.
- `cutbridge_check_render`: ok, no decode error, 887 frames; the three planned cuts found within one frame (3.303, 7.307, 11.311);
  one black interval 14.698-14.781 s, the end of the planned 0.5 s fade-out; -28.1 LUFS, -11.4 dBTP (raw game sound, not mastered).
  `cutbridge_detect scenes`: the three cuts only, no short shots.
- `cutbridge_compare` of the render with the baked clips: impact anchor frame at 1.902 s (SSIM 0.992, margin 0.24), punch at 7.341 s
  (0.989, margin 0.20); an untouched shot against its source at 9.009 s (0.986, margin 0.039). A frame sheet shows the chromatic
  split, both whips and the punch in the render.
- `impact_bloom` `medium` (threshold 0.45) turned a bright snowy sky almost fully white in the preview; `light` with threshold 0.85
  and flash 0.12 stayed readable.

- `cutbridge_master_audio` (target -14 LUFS, -1 dBTP): two passes (+14.1 then +14.8 dB, ceiling -4 dB), -14.2 LUFS, -2.6 dBTP,
  ok; `cutbridge_check_render` on the copy: ok, same 887 frames and cuts, same fade-out black interval.

Not checked: the edit viewed in motion by the user, the `Clip default 1440p` template.

## Connector 0.8.0 installed, live check 2026-11-10 (build 7835841d, VEGAS Pro 23.0 build 302)

The connector's code is unchanged since 0.7.0; only `Protocol.Version` moved to 0.8.0. Offline: `scripts/Test-Vegas.ps1` passed
106 protocol, 33 session, 287 rule and 101 mailbox checks (simulated); 313 Python tests. Installed with
`scripts/Install-Vegas.ps1 -SkipBuild` with VEGAS closed: DLL SHA-256
`7835841db42deefb7aa91077efe1a791e25b84e105c758ffbc85db6966f88a34`, sources digest `80c2a985...`. After a VEGAS restart the
heartbeat reported 0.8.0 with that build, the server (0.8.0) reported no version mismatch, `get_project` answered in 0.26 s, and a
baked clip added with `add_clips` was removed by `undo_last`, the project returning to its first revision (`eced5b2bb47f395e`).

## Baked clips in VEGAS, live check 2026-11-10 (connector 0.7.0, build 2b7746e9, VEGAS Pro 23; driven by Python `Bridge`, not by an agent client)

The installed connector's source digest equalled the checkout's (`789a6a7b...`), so no reinstall was needed for this session. In a
new untitled 2560x1440 60 fps project, seven clips baked with `cutbridge_fx_bake` (two `identity`, four effects, one second version)
were added with `vegas_add_clips` next to their source events: 2560x1440 60 fps and 3840x2160 59.94 fps H.264 clips opened with no
dialog (0.3 to 1.4 s per `add_clips`).

- Frames and colour: VEGAS snapshots of the source event (offset 59.0 s) and of the `identity` clip of the same range, at frames 0,
  1, 59, 118 and 119: SSIM 0.996 to 0.997 against the same frame, 0.78 to 0.81 against a neighbour; mean luma equal within 0.1 level,
  saturation 0.2 to 0.3 points lower on the clip. The 4K clip: SSIM 0.997 at its first and last frame.
- Effects over their source: each effect clip on the track above the source event (with the game sound below), snapshots one frame
  before the kill, on it, two after, on its last frame and on the frame after it: the effect shows on the kill frame and the
  hand-over to the source event is clean.
- Render: the 13.6 s region with the four effects, `Internet HD 1080p 59.94 fps (NVENC)`, approved by the user with Export: 4.6 s,
  `cutbridge_check_render` ok with no decode error, one black frame at 0 s (the first frame of the region, under a source event
  and before any baked clip: the known region-start behaviour, not the baked clips).
- Swap: a second version added over the first (`add_clips`), then the first deleted: only the second remained; `undo_last` of the
  delete brought the first back, the second staying.

Not checked: a baked clip at 120 fps, many baked clips in a long project, scrubbing feel, saving and reopening the project, and
anything through an agent client (this MCP session ran older server code).

## First three effects, 2026-11-10 (Python with the real FFmpeg; not a VEGAS check; accepted by the user from still strips)

`chroma_zoom`, `transform_blur` and `impact_bloom` previewed on a 2560x1440 60 fps game recording around a kill (15 frames, about
1.45 s per strip). Seen on the strips: frames before the anchor frame are the source's; the chromatic streak is strongest on the
anchor frame and gone eight frames later; the shake, the punch with rotation and the whips show mirrored picture at the edges and
no black; the bloom lights the anchor frame and is gone three frames later. Offline, with the real FFmpeg on small test files:
every level of every built-in effect compiles and renders; an effect that is over or not started leaves the frame as the source's
(above 40 dB against the plain strip, under 30 dB on its own frame); a flat white source stays white under a strong chromatic zoom,
a half-size rotated shifted shaking picture and both whips; a shift of a quarter picture moves a black-and-white picture by a
quarter; a blurred move smears its edge; the bloom raises a grey frame by more than 20 levels on its frame only and takes the accent
colour. 313 tests in all, 47 in `tests/test_fx.py`.

The user accepted the three effects at version 1 on 2026-11-10, from sheets that set each strip under its reference (kept outside
the repository).

Not checked: the effects in motion (strips are still frames), cost at 4K, and anything in VEGAS.

## Effects bake, 2026-11-09 (Python with the real FFmpeg; not a VEGAS check)

`cutbridge_fx_bake` on an NVIDIA GeForce RTX 5070 Ti, FFmpeg 8.1, `h264_nvenc`, with the `identity` effect and ranges of 84 frames.
A 2560x1440 60 fps H.264 game recording (B-frames, timestamps in whole milliseconds): one clip in 3.1 s, ten in one job in 29 s,
74 Mb/s, the four colour tags of the source on the clip, 60/1 fps, 84 frames. Its first eight and last six frames were compared with
source frames taken by absolute frame number, without seeking: each matches the requested frame (49 to 52 dB at 640 pixels wide)
and no neighbour (17 to 24 dB). A 3840x2160 59.94 fps render: one clip in 4.6 s, ten in 49 s, 133 Mb/s, luma 54.1 dB against the
source over the 84 frames (lowest frame 51.5 dB), 24.8 dB when compared one frame early or late. A repeated request answered in
0.1 to 0.2 s with `cache_hit`. The sources' size and date were unchanged and no hidden file was left in the output folder.
Measured on the way: a 60 fps recording stamped in milliseconds averages 60.0006 fps, whose nearest fraction is 60061/1001, so the
nominal rate is used and frames are stamped by rank; `h264_nvenc` writes no range tag for a lone `tv` (treated as equal to none);
a full-range source keeps `pc` on the clip; FFmpeg refuses `-r` with `-fps_mode passthrough`. Offline: 41 tests in
`tests/test_fx.py`, 13 of them with the real FFmpeg; 307 tests in all.

Not checked: a baked clip opened or placed in VEGAS, its colour in VEGAS against the source event, scrubbing, many baked clips on
one timeline, the `libx264` fallback on real footage, 10-bit or HDR sources (baked to 8-bit with a warning, by rule), a source
whose first frame is not at 0, and frame accuracy in the middle of a clip (first and last frames only).

## Effects preview, 2026-11-09 (Python with the real FFmpeg; not a VEGAS check)

`cutbridge_fx_preview` on an NVIDIA GeForce RTX 5070 Ti, FFmpeg 8.1 (`libplacebo` on Vulkan). On a 2560x1440 60 fps H.264 game
recording a 15-frame strip of the `identity` effect took 1.35 s; on a 3840x2160 59.94 fps render, 1.48 s. Identity against the source
over 30 frames at full size (PSNR): luma 60.7 dB and colour 52.9 / 51.7 dB on the recording, 64.5 and 55.7 / 54.8 dB on the render.
300 frames through the shader took 1.75 s and 2.20 s, and 2.71 s and 4.41 s with `h264_nvenc`. Measured on the way: a shader that does
not compile leaves FFmpeg's exit code at 0 (the call fails on the log); libplacebo's `frame` counter starts at 1 and counts passes, not
pictures (the second of two passes saw 2, 4, 6, 8); passes are compiled separately; `#line` makes compile errors name the effect
file's own lines. Offline: 22 tests in `tests/test_fx.py`, 9 of them rendering with the real FFmpeg (a curve read by frame, the anchor
frame, a chain in three orders, levels, colours, the frame at `start`, identity, a broken shader, the cache); 288 tests in all.

Not checked: a clip written for the timeline (not built), anything in VEGAS, a 10-bit or HDR source, a variable frame rate source
(refused by rule, offline), a graphics card other than the one above, an FFmpeg other than 8.1, where the nine rendering tests are
skipped (no Vulkan device).

## Inline wait, live check 2026-11-09 (connector 2b7746e9, VEGAS Pro 23; server driven over stdio, not by an agent client)

A fresh `python -m cutbridge` process, driven with JSON-RPC lines on its standard input, against the running extension and an empty
untitled project: 21 calls (15 `vegas_set_markers`, 6 `vegas_get_project`) each returned `completed` with `job_id` in the call that
submitted it, 7.99 s in total. Median 0.327 s per call for both tools (0.325 to 0.746 s), about one 350 ms connector tick. The last
`set_markers replace` removed the 14 test markers and the final revision equalled the first. With `--wait-default 0` the same tool
returned the `pending` receipt in 0.017 s, and `cutbridge_job_status` with `wait_seconds: 10` then returned `completed` in 0.465 s.
The heartbeat showed no claim error afterwards; the extension does not count deferred claims, so their frequency stays unmeasured
(one call took 0.746 s, two ticks). Not checked: a held render, an interrupted connector, and a real agent client's time limit.

## Inline wait, 2026-11-09 (offline)

`tests/test_wait.py`, with a thread that claims and answers requests like the extension: a waited call returns the terminal reply
and its `job_id`; the request file is unchanged; a failed job is returned once and nothing is queued again; at the limit the job is
still queued and named; a held render returns at once from the submitting call and an explicit poll waits to its own limit; a stale
heartbeat without `connector.lock` ends the wait as `interrupted`; an unreadable reply keeps the `job_id`; the server waits by its
`--wait-default` and 0 turns it off; only `cutbridge_job_status` takes `wait_seconds`. Not measured: the latency through a real MCP client, each client's
tool-call time limit, and how often a 0.1 s poll makes the extension defer a claim to its next tick (the simulated connector met
that sharing violation and retried, as `Bridge.cs` does).

## Interpolation blocks inside a long shot, 2026-10-23 (Python live with the real RIFE; not a VEGAS check)

`rife-ncnn-vulkan` 20221029 (`rife-v4.6`) on an NVIDIA GeForce RTX 5070 Ti, FFmpeg 8.1 with `hevc_nvenc`: an 8 s, 1280x720, 30 fps
continuous zoom (no cut) at 2x, once as one block and once split every 40 frames. Both gave 480 frames. Before the overlap, every split
showed one held frame then a double step (mean frame difference 0.01 then 1.56 to 2.75, against 0.67 to 1.33 in one block); with the
next block's first frame taken into each split block, the steps across the four splits match the single block within about 10 %.
Offline: an output folder with an apostrophe (failed with the old concat list), splits interpolated across while a hard cut still holds,
a failure stored by another process keeps the output unpublished, an unstorable failure is served `running` with `settlement`.

## Rounding tolerance, audio track message, unreadable mp4 refused, live check 2026-10-23 (connector 2b7746e9)

Checked in VEGAS Pro 23.0 build 302 on a new 1080x1920 60 fps project. `add_clips` with 2.567 s on a 2.566667 s stream and 18 s on a
17.999917 s wav completed (before: refused by 0.33 ms and 0.08 ms); 2.568 s (1.3 ms over) is still refused. `set_audio` on a video
track index answered "the audio tracks are 1". A 2 s render with the `AVC (H.264)` "Default Template" failed with "Complete with an
unreadable file (no 'moov' atom ...). The partial output was removed." and left no file next to the output (before: Complete and an mp4
that ffprobe cannot open); the `Internet HD 1080p 29.97 fps 9:16 (portrait-NVENC)` template still completed a readable 1080x1920 mp4.
Offline: 287 rule checks (rounding bounds, audio track list, mp4 atoms: no moov, moov first or last, malformed atom, other containers).

Not checked: the "Default Template" of Sony AVC/MVC and Video for Windows (they wrote audio only: the check does not judge them), mov and m4v
files, an mp4 with a 64-bit atom size.

## Frame interpolation and the FRAME RATE setting, 2026-10-22 (Python live; panel built and previewed, not run in VEGAS)

`cutbridge_interpolate` with the real RIFE (`rife-ncnn-vulkan` 20221029, model `rife-v4.6`) on an NVIDIA GeForce RTX 5070 Ti,
FFmpeg 8.1 with `hevc_nvenc`. A 90 s, 1920x1080, 59.94 fps edit at 3x: 16185 frames out for 5395 in (exactly 3x), 179.82 fps, HEVC,
the AAC audio copied, in 226 s (cut detection 3 s, extraction 10 s, RIFE 172 s, encoding 36 s; 6 blocks, 48 cut candidates); no temporary folder
was left next to the output. The same call at 6x on an 8 s clip: 2880 frames, 359.64 fps, 41 s. For comparison, FFmpeg's `minterpolate` on
the processor needed 5 min 33 s for those 8 s at 2x, RIFE 22.6 s. Offline: 6 new Python tests with a stand-in RIFE (factor, frame count,
hold across a cut, blocks, refusals, panel choice, failing RIFE leaves nothing), 249 tests in all; 3 new mailbox checks for the
setting (default Off, accepted values, heartbeat `interpolation`), 101 mailbox checks in all. The FRAME RATE bar (Off, 2x, 3x, 4x, 6x) was
captured on the design preview under the EXPORT bar.

Not checked: the new connector in VEGAS (the setting in the live heartbeat and in `cutbridge_status`), cancelling a running job (there is
none: it runs to completion), a source with a variable frame rate (refused by rule, offline), 4K sources, a card other than the one above, and
how the result looks on platforms that cap playback at 60 fps.

## Subtitles and transcription, 0.7.0, 2026-10-22 (offline only, not run in VEGAS yet)

New: `vegas_add_subtitles` (connector action `add_subtitles`) and `cutbridge_transcribe`. Passed: the Python suite
(`tests/test_subtitles.py`: SRT parsing with tags and empty blocks, word groups, wrapping, shift/within, overlap
trimming, styles, schema refusals, and the FFmpeg command with a simulated `whisper` run) and the offline connector
suites (Rules: `SubtitleConflict` on touching, overlapping and occupied cues; Protocol; Session; Mailbox). The
connector builds. FFmpeg 8.1 here lists the `whisper` filter with `format=srt` and `max_len`. Not run: a real
transcription (no model file on this machine), the subtitle batch in VEGAS, the new track's position at index 0,
the direction of the Titles & Text `Location` y axis, and the outline/shadow parameter names. See
`docs/live-checks.md`, "Checks for connector 0.7.0".

## Gain cap, empty render, side files, generator fps, live check 2026-10-22 (connector c5f11ff7)

`work/live_defects.py` on a new empty project set to 1920x1080 23.976, one 60 fps gameplay clip and a Titles & Text
event. `edit_event` with `gain_db: 3` was refused before reaching VEGAS ("must be at least -60 and at most 0");
`gain_db: -3` completed and read back -3. An NVENC 1080p 59.94 render of the title over the clip warned only about the
template frame rate, with no "1000 fps" source warning. MAGIX HEVC 1920x1080-23.976p again wrote nothing; the job now
ends `failed` with "VEGAS render finished with status Complete with an empty (0-byte) file. The partial output was
removed.", no output file and no `cutbridge-` side file left in the folder. Not checked live: renaming of side files
after a successful render (no template that writes them rendered in this run; covered by the offline rules tests).

## Track motion, captions, Keep media open On/Off, live check 2026-10-22 (connector 52d3c380)

`work/live_phase5.py` again, new 1920x1080 59.94 project, Keep media open on. Everything completed. The speed ramps
repeated the results below exactly. `set_track_motion` set 640x360 at 500,250 with Screen at 0.8; `get_project` read it
back for every track; the snapshot at 1 s showed the picture in the top right, blended. `undo_last` of that job,
right after the `get_project` read, was accepted and restored the default keyframe (so the cancelled read block does not
count as a later change); the same command again gave the same revision as the first time. Captions: a CEA-608 line at
0.5 s and a Windows Media line at 2 s were added and read back. After `save_project`, a `get_project` read (track
motion in cancelled blocks) left the project unmodified: `new_project` without `discard_changes` was accepted. Preflight
ok; proxy started. Not checked: the On/Off caption of the panel toggle was not looked at in this run.

## Speed ramps, track motion, adjustment tracks, captions, proxies, live check 2026-10-22 (connector b7d8e5dd)

`work/live_phase5.py` through the mailbox, new 1920x1080 59.94 project, Keep media open on. Passed: the speed ramp
(1 / smooth 0.25 / 2 from source 600 s, `source_end` 604.75); snapshots at 0.5, 1.5, 2.5 and 3.5 s matched the source
best at 600.483, 601.383, 601.883 and 603.717 s against 600.5, 601.406, 601.914 and 603.75 expected (17 to 33 ms early,
one to two 60 fps source frames); 10x and reverse ramps that fit were accepted; an adjustment track with
Brightness and Contrast "Brighter" raised the final frame's mean luma to 93.9; a proxy started; preflight ok. Failed, the
timeline unchanged both times: `set_track_motion` (E_UNEXPECTED, and `get_project` returned no track motion for any track)
and `set_captions` ("Invalid marker.": the step label read the time of a marker not yet added, which VEGAS refuses).
Causes, by probe: `work/Probe-Phase5b.cs` read the track motion of the tracks CutBridge made, of an `AddVideoTrack` track
and of a `new VideoTrack` + `Tracks.Add` track, all fine inside a script; `work/Probe-Phase5c.cs` read it in the script
(fine), then 1.5 s after the script ended (E_UNEXPECTED from `ITrackCOM.TrackMotionInitialize`), inside a cancelled
`UndoBlock` (fine) and plainly again (E_UNEXPECTED). VEGAS runs scripts inside an open `UndoBlock`; the panel does not.

## Speed ramps, track motion, adjustment tracks, captions, proxies, 2026-10-22 (probe)

Probe `work/Probe-Phase5.cs` in a new 1920x1080 59.94 project (notes: phase5-probe-2026-10-22): a velocity envelope reads
min -1, max 10, neutral 1 and starts with one point (0 s, 1, smooth); with points 1 s 1.0 linear, 2 s 0.25 smooth and 3 s
2.0, `ValueAt` gave 0.625 at 1.5 s and 1.125 at 2.5 s, the event kept its length and offset, and snapshots at 0.5, 1.5,
2.5 and 3.5 s matched the source at the integral of the speed (600.5, 601.41, 601.91 and 603.75 s) within one source
frame (`cutbridge_compare`, SSIM above 0.995, margins 0.29 to 0.42). Track motion: the default keyframe is 0,0 at
1920x1080; a 640x360 keyframe at 500,250 drew a picture in the top right (y up); composite mode Screen at level 0.5 was set,
read back and changed the picture. An adjustment track went to index 0, and Brightness and Contrast "Very Bright" on it
raised the picture's mean luma from 79.6 to 143.2. CEA-608 CC1 and Windows Media caption markers were added and read back.
`GenerateVideoProxy` returned in 19 ms and the proxy file reached 3.9 MB afterwards. Offline: the connector builds and
the Rules (ramp reach and limits), Mailbox and Python suites pass.

## Audio effects, replace_media, open_project, live check 2026-10-22 (connector f0bf0b4a)

`work/live_phase4.py` and `live_phase4b.py` on a new 3840x2160 59.94 project: the heartbeat published 28 actions;
`replace_media` refused an offset that ran past the 3.43 s file with nothing changed, then put the 3840x2160 file under
the clip at 0.2 s and VEGAS rescaled its 2x box from 640,360-1920,1080 to 960,540-2880,1620, the old take removed.
Track Compressor with OFX parameters was refused; with "[Sys] Soft Limiter" it went on the audio event and on the audio
track (after the default Noise Gate, EQ and Compressor), the event's preset changed to "[Sys] Default all parameters"
and the track effect was removed, each read back. `open_project` refused while the project had unsaved changes; after
`save_project` and `new_project` it reopened the file with both events, the 4K path, the box and the audio preset, the
same revision as at saving and a new project token. `preflight` then warned that the centred 1920x1080 box on the 4K
source was a foreign-size box: a chosen 2x zoom. The rule now requires a box anchored at 0,0 (the full frame of another
source); the centred box planted in the phase 3 check would no longer be reported either. Rechecked live on connector
d5af1efd with the saved project reopened by `open_project`: the centred 2x box raised nothing, a full-frame 2560x1440
box at 0,0 on the 4K source was reported at 1.5x, and `undo_last` put the box and the revision back.

## Audio effects, replace_media, open_project, 2026-10-22 (probe)

Probe `work/Probe-Phase4.cs` in a new empty project (notes: phase4-probe-2026-10-22): 51 audio plug-ins (VST2, VST3,
ExpressFX and the classic DirectX set); a new audio track holds Track Noise Gate, Track EQ and Track Compressor; Track
Compressor added to an audio track and to an audio event (non-OFX) took the preset "[Sys] Default all parameters", read
it back through `CurrentPreset`, bypassed and was removed. A take from a 3840x2160 file added to an event with a
1280x720 box at 640,360 on its 2560x1440 source became active and VEGAS rescaled the box to 960,540-2880,1620; its
offset started at 0; the old take was removed; another event on the old media kept its box and offset. `ReadProject`
read the saved probe project in 267 ms without opening it; `OpenProject` opened it in 315 ms with no dialog from an
unmodified project. Offline: the connector builds, the Rules and Mailbox suites pass (the heartbeat publishes the
supported actions), and the server refuses an unpublished action before queueing (Python test).

## Close-media guard, 2026-10-22

While checking the snapshot hint live, with the preference "Close media files when not the active application" turned
back on by the user and VEGAS in the background, `add_generated` (a title in an empty project) never returned: VEGAS used
one core at 100 % and did not respond, even after a click on its window, until the user ended it in Task Manager after
about 4 minutes. The job was reported interrupted and nothing was replayed; the next request was refused with "Nothing was
queued". The same action had worked with the preference on in a project holding a clip, and in an empty project with the
preference off; the cause inside VEGAS is unknown (one occurrence, no dump). The connector now refuses `add_generated`,
`snapshot` and `preview_effect` while the preference is on. Live check on connector d80a6192, VEGAS restarted with the
preference on and in the background: each of the three requests failed in 0.3 s with the refusal naming the preference
and Keep media open, the empty project kept its revision and no track, and VEGAS kept responding.

## Phase 1 analysis tools, 2026-10-22 (generated media; real files below)

- `frame_sheet`: a 30 fps 16:9 pattern, a 25 fps 4:3 pattern and a cropped tile lined up in 16:9 cells (640x360 for
  three tiles in two columns), observed times equal to the requested ones; a label with an apostrophe, a percent sign, a
  colon and a backslash was drawn as written.
- `detect`: cuts at 2.0 and 4.0 s and the end of a two-frame flash at 4.067 s, reported as one short shot; a silence
  from 1.0 to 2.5 s in a tone.
- `beat_grid`: a 128 BPM kick track (first kick at 0.25 s, noise hi-hats between) read 127.994 BPM with the first beat
  at 0.252 s; noise hits alone gave the same; from 3.1 s it found 127.984 BPM and the beat at 3.531 s within 0.2 ms;
  the double tempo scored lower. A first version used 5 ms energy windows: on a real song it read 97.8 BPM for a
  70 BPM grid (the bass waveform, not its attacks), and its beats were 33 ms early; 40 ms windows and a 35 ms shift
  fixed both. On two real songs it agrees with the old numpy script's grids within 0.03 BPM, in 0.8 s each; its phase
  differs from theirs by -27 ms and +18 ms, which matches no single bias of the new tool, so the synthetic tracks
  remain the phase reference.
- `compare`: on a moving pattern the frame 0.1 s later was found exactly (margin 0.098); on a flat grey clip every frame
  tied and `weak` was true.
- On the phase 3 live render (3 s, 4K, cuts at 1.001 and 2.002 s, sound only in the first second) and its 2560x1440
  source: `detect scenes` found both cuts and no short shot in 0.9 s; `detect silence` found 0.98 to 2.92 s. `compare`
  placed render 0.5 s (clip A at 0.5x from source 600 s) at source 602.750 s for the computed 602.753 s, SSIM 0.995,
  margin 0.448 (a first version reset the compared frames' times before reading them and answered one frame early); clip B, zoomed 1.33x by its 1920x1080 box, matched its computed source time
  exactly but at SSIM 0.30 (margin 0.031), so a reframed shot reads as a poor match. `frame_sheet` set render and
  source frames side by side in one image.

## Phase 3 live check, 2026-10-22 (run in VEGAS 23.0.0.302 through the mailbox, connector d5b1303b)

One run of `work/live_phase3.py` on a new 3840x2160 59.94 project (notes: phase3-live-2026-10-22), with planted
defects: clip A (2560x1440, 60 fps) slowed to 0.5x at 0-6 s, nothing at 6-7 s, clip B at 7-10 s with a 1920x1080 box.
- `preflight`: `ok` false with exactly one problem (`gap` 6-7 s) and two warnings (`blended_frames` on A,
  `foreign_size_box` on B at 1.33x). A kept VEGAS's default box, which is the source size, and was not flagged; the
  60 fps source in the 59.94 project raised nothing.
- `preview_effect` on A with Brightness and Contrast presets (Default), Brighter and Very Bright at 1 s and 4 s: 8
  snapshots in about 9 s; `timeline_unchanged` true, the `get_project` revision equal before and after, A without
  effects, and the user read "Undo CutBridge event motion" in Edit > Undo (the last real edit: no preview entry). The
  snapshots taken in the same job showed the effect: (Default) SSIM 1.0 `identical`, Brighter strength 0.058 and luma
  +24.5, Very Bright strength 0.198 and luma +61.7.
- Approval card: the user saw "Preflight: 1 problem. No visible video from 6 s to 7 s" and approved the 5-8 s render.
  `check_render` with `cuts` [1, 2] found both (1.001 s, score 24.6; 2.002 s, score 25.5) and its only problem was the
  black frame at 1.5 s from the gap.
- Not seen live: the snapshot and preview `hint` with the close-media preference on (it was off during the run), and a
  plug-in name error inside `preview_effect` (the run's one failure was a read-only `list_effects` with a wrong name).

## Phase 3 batch, 2026-10-22 (offline checks)

- `check_render` expectations: on a generated clip (test pattern then flat red, cut at 2 s) the cut was found at 2.0 s
  (scdet score 18), a cut expected at 1 s was reported missing, a frame check flagged the red frame (luma 54) as too
  bright for `max_luma` 30, and `lufs_min` failed on a file without audio; on a 1 kHz tone (-9.03 LUFS) a
  `true_peak_max` of -7 dBFS was the only problem.
- `preview_effect` comparison: on generated stills, an identical image read `identical` and a brightened one gave
  `strength` above 0.05 and a luma change above 30; a path outside the media cache was refused.
- `preflight` rules (OutputRules checks, 260 in total): gaps in any order and under half a frame, source overrun at 2x speed, blended frames
  for slow motion and for a 30 fps source in a 59.94 fps project, and the 2560x1440 box on a 3840x2160 source.
- Media cache pruning now also removes the server's old `snapshot-*.png` and `preview-*.png` files (least recently
  used first); phase 2 left them to accumulate.

## Phase 2 live check, 2026-10-22 (run in VEGAS 23.0.0.302 through the mailbox, connector 45f23644)

One run of `work/live_phase2.py` and two follow-ups on a new project (results in notes: phase2-live-2026-10-22):
- `new_project` on the empty project: created, no dialog, VEGAS defaults (1920x1080 at 29.97, quality good, 120 bpm);
  the receipt's token was still the current one afterwards. With unsaved changes it was refused and nothing changed.
- `set_project` 3840x2160 at 59.94 with `render_quality: best`: read back. `set_markers`: 2 markers, 1 region and
  128 bpm read back in the receipt and in `get_project detail`.
- `add_generated` text "FRAG 03", a middle dot and an e-acute, at size 120 with a yellow TextColor on video track 0, above a clip on track 1:
  stored as RTF (`\u183?`, `\u233?`) and drawn yellow over the clip in the snapshot. At 120 the letters were about
  980 px tall in 4K and the text overflowed the frame; the size note was added to the docs.
- `edit_event`: `resample_mode: disable` and fade curves on the video event, `gain_db: -6` on the audio event, all
  read back. Setting only `fade_out_curve: sharp` left `fade_in_curve: smooth`: the curves are separate (the
  matching values seen first were VEGAS's defaults).
- `snapshot`: with "Close media files when not the active application" on (it re-enables when VEGAS restarts), each
  shot took about 20 s and returned `Failed` without a file: with the clip, with the clip muted, and at quality good.
  After the user clicked Keep media open, two 4K shots took 1.2 s, were not uniform, and `cutbridge_frame_stats` read
  them at time 0 (luma 106 and 66). The connector now stops at the first failed shot and names the preference
  (built and covered by the offline suites; not yet run in VEGAS).

## Phase 2 batch, 2026-10-21 (probed in VEGAS; the CutBridge actions not yet run there)

The VEGAS behaviour each action relies on was probed live with throwaway scripts in empty projects (notes:
phase2-probes-2026-10-21): `NewProject(false, false)` opens no dialog and takes about 0.1 s; `SaveSnapshot` writes a
project-size PNG in about 0.2 s but gave black frames until `UpdateUI()` ran; Titles & Text renders RTF text and not plain
text; markers, regions, BPM, render quality, resample mode, fade curves and the event gain are set and read back;
`AddVideoTrack()` inserts new tracks at the top (CutBridge adds its own below); `Media.ReplaceWith` failed with
E_UNEXPECTED on a second event, so it is not used. Offline: `TitleRtf` rules (Rules 247) and schema validation; the
snapshot paths are new PNG files in the media cache.

## Phase 0 safety batch, 2026-10-21 (offline only, not run in VEGAS yet)

Simulated connector tests and pure rules only (`scripts/Test-Vegas.ps1`: Rules 242, Mailbox 95; Python suite):
the offline-media refusal names the close-media preference only when it is on; Denoise, AI Dehaze and Motion Blur
are flagged above 1080p and pass at 1080p; the transition warning appears without a neighbour covering the whole
fade and not with one; the GPU size estimate is within 5 % of the measured 24,145,793-byte NVENC render; the
heartbeat publishes `close_media_on_focus_loss` (null without VEGAS); `vegas_set_effect` validation. Not yet
checked in VEGAS: `set_effect` on a real chain, `include_group` on a grouped clip, the Keep media open button
(does `SetPreference` apply at once and persist), and the heavy-effect refusal in a UHD project.

## Quality tools (frame_stats, loudness, master_audio), 2026-10-21 (FFmpeg 8.1, no VEGAS involved)

Offline tests on generated clips (`tests/test_media.py`, `QualityToolTests`): luma steps read black, 98 and
white; a test pattern reads sharper and more saturated than a flat frame; a full-frame crop equals no crop; a
lossless 1 kHz tone at half scale reads -9.0 LUFS and -6.0 dBTP; silence reads null; a quiet clip with
near-full-scale bursts is mastered to -14 ±0.5 LUFS with a true peak at or under -1 dBTP, its mpeg4 video copied
and the source unchanged.

On a real VEGAS render (121 s, 3840x2160 H.264 NVENC, game sound): `frame_stats` of 64 frames took 35.2 s
(17 ms of that per frame is the Python measurement; the rest is decoding 64 seeks in 4K). `loudness` read -22.4
LUFS, -3.2 dBTP, LRA 6.4 in 0.4 s. `master_audio` reached -14.4 LUFS and -1.9 dBTP in two passes and 6.4 s
(gain +8.4 then +9.4 dB, ceiling -4 dB); the hand-made master of the same file had reached -14.3 LUFS and -2.3 dBTP.

Also corrected: the `vegas_set_event_speed` description said the audio pitch follows the rate. Live check 11
below measured the opposite (a 660 Hz tone stayed 660 Hz at rate 0.5); the description and vegas-api-notes.md
now say VEGAS keeps the pitch.

## Connector 0.6.0: project merge and glass window, 2026-10-18 (VEGAS Pro 23.0 build 302 Steam)

Connector DLL SHA-256
`0d2a85aff0821e9be1e4b9387ea126c3f48cdb294e8d91ae18c986a7caa9489a`, on an
empty untitled project, one job at a time through the Python server
(`python -m cutbridge --call`). Offline before install: 209 Python tests,
`Test-Vegas.ps1` (199 rule checks including palette contrast, 78 mailbox
checks), simulated only.

| Check | Result |
|---|---|
| API probes (read-only scripts) | `Vegas.ReadProject`: 44-117 ms, the open project unchanged, no dialog even with a missing file (listed offline), no `ProjectOpened`/`Closed`. `TrackEvent.Copy` into the open project, moving an event, and both under `CreateBackgroundProjectActiveState`: `E_UNEXPECTED` every time. `UndoBlock.Cancel` left the tracks created in the block. |
| Merge refused: source media missing | Refused before any edit, the missing path named; revision unchanged. |
| Merge A (7 events, 3 tracks) then B (5 events) into an empty project | Passed: A at 0 s with 3 tracks created; B at 12 s (A's end) on the same typed tracks, gaps kept (overlay at 14 s), no warning. A read-only script compared the merged events with B: names, starts, takes, fades and curves, rate 0.75, pan/crop keyframes, Brightness and Contrast parameter values (Brightness 0.2), Elastique settings and video/audio groups matched. Two runs gave the same revision. |
| Undo of a merge | One Ctrl+Z in VEGAS removed B's 5 events; the revision returned exactly to its value after A. |
| Sources protected | `save_project` onto both source files with `overwrite=true`: refused ("Output would overwrite a project media source."). A new path was written. SHA-256 of both sources unchanged across every run. |
| Failure cleanup | Two builds failed mid-merge on a VEGAS getter (`E_FAIL`); both times the timeline was left unchanged (revision equal). Cause: VEGAS refuses `Fade.Envelopes` and the formant settings of an Elastique "Efficient" audio event; such reads are now skipped. |
| Window | New design installed. Log: "Window: opaque header" (Windows transparency effects are off on this machine), `DPI probe: awareness=SystemAware, DeviceDpi=96`, keyboard events received. |

Not verified in VEGAS: the Acrylic header with transparency effects on (the
glass drawing path was checked in a design preview, where DWM shows its solid
fallback), high contrast, animation effects off, 125 and 150 % scaling (preview
only), generated media (titles) and transitions in a merged source, and a
source over the 2000-event limit.

## Live re-check 2026-10-17 (VEGAS Pro 23.0 build 302 Steam, three connector builds)

Connector DLL SHA-256
`11809f153c02204f8c65833396a3b2dae17a42968d053f34b75315790d67159a` unless a
row names a later build, on an empty untitled project, one job at a time
through the Python server.

| Check | Result |
|---|---|
| Output created during a render, `overwrite=false` (CB-01) | Passed: a 120 s CPU render; a 31-byte file written at the output path while it ran. The job failed ("a file now exists at the output path and overwrite is false"), the file's SHA-256 was unchanged, the finished render stayed at the `.partial` path (120.02 s decoded, no decode error). |
| Render with `overwrite=true` onto that file (CB-01) | Passed: `replaced_existing: true`, file replaced. |
| Normal undo (CB-03) | Passed: `edit_event` then `undo_last`, and `add_effect` then `undo_last`: `restored: true`. |
| Undo after a failed mutation, REL-11 (CB-03) | Refused, nothing changed: the failed `add_effect` delivered its own change event 8 ms after it ended, which revoked the previous job. Fixed (events before the next tick are the mutation's own) in build `6c4342b91d93efb700e30b18b5fa11a3156bf17d477bb9f1015be45e97f294cd`, installed and re-run the same evening: `add_clips`, 4 s pause, `add_effect` (J1), failing `add_effect` (J2), `undo_last(J1)`: `restored: true`, revision back to its value before J1. |
| Late events | `add_clips` of a 600 s clip: an event 1.9 s after the job. Selecting a clip in VEGAS: an event. Both revoke `undo_last` (kept: they are not provably CutBridge's). |
| Cancel with the timer active (CB-04) | Passed: cancelled at about 22 %, "Render service path: Tick (UI thread)", "Pressed Cancel in the VEGAS main window: control id 2"; no output, no `.partial`, the signal cleared; the heartbeat advanced during the render. |
| Cancel with the timer starved (CB-04) | Not run. |
| Manual effect parameter change (CB-03), build `6c4342b9` | Failed: J (`edit_event`), then Brightness changed by hand in the Video FX window: VEGAS raised no change event and the revision did not cover parameters, so `undo_last(J)` called `Project.Undo()`. VEGAS then stopped responding (all windows hung, job left running); it was killed, and the next start reported the job failed, interrupted, not replayed. Which call blocked (`Project.Undo()` or `WaitForIdle()`) is unknown. |
| Same check, build `c11cbd8041c03645788679cae6e081ce70ffc021ff91065c86c09544f882c9a2` (revision covers OFX parameter values) | Passed: revision stable over 6 s with the effect present; opening the Video FX window changed it (the plug-in's automatic analysis), so the first J was refused as stale; J re-run, Brightness set to 0.156 by hand, `undo_last(J)` refused ("The timeline changed after that job"), nothing changed, VEGAS responsive. |
| `undo_last` with the Video FX window open and no manual change, build `c11cbd80` | Failed: J (`edit_event`), then `undo_last(J)` with the window open: VEGAS hung again. Wait Chain Traversal showed the UI thread blocked on no lock, waking about 100 times a second with no CPU use: a polling wait, which fits `WaitForIdle()` (`Project.Undo()` is known to return before the undo lands). The job was recovered as interrupted on restart. Build `6886427c8bf2ab37f54b337fed86b59e1c384acaeadb71a47df6d4fab41f48ee` drops `WaitForIdle()`: VEGAS still hung. A diagnostic build traced each step to a file: `Project.Undo()` returned in 29 ms, `UpdateUI()` in 4 ms, then reading the revision (effect parameters, while the undo was still pending) never returned. |
| Same, build `ed3ebacee3d9b643aa0b7456136c21041f8e5876f956c6579d4011aae08b2920` (nothing read or awaited after `Project.Undo()`) | Passed: normal undo answered in 0.5 s with `restored: null`; the next `get_project` showed `expected_revision` and the fade back to 0; a repeated `undo_last` was refused. With the Video FX window open: same results, VEGAS stayed responsive. REL-11 on this build: `add_effect` (J1, chain of 2), failing `add_effect` (J2, `timeline_changed: false`), `undo_last(J1)` accepted in 0.5 s; the next `get_project` showed the revision before J1 and a chain of 1; a repeat was refused. |
| Undo history exposure (reverse engineering, read-only) | `ScriptPortal.Vegas.dll` wraps `IProjectCOM.PerformUndo/StartUndoBlock/FinishUndoBlock` only; `StartUndoBlock` returns an HRESULT, not an entry ID. The main window has no Win32 menu, and UI Automation exposes no VEGAS control. No undo history is readable. |

## Review corrections 2026-10-12 (offline only, not run in VEGAS)

Python suite, simulated connector harnesses and a connector compilation
against the installed API. No VEGAS job was run for these changes: the live
results below were measured on the earlier build. Live procedure:
`docs/live-checks.md`, "Re-check session (after the 2026-10-12 corrections)".

| Area | Offline evidence | Not verified in VEGAS |
|---|---|---|
| Render promotion keeps `overwrite=false` | `OutputRulesTests`: an output created before promotion or between retries is unchanged; the finished render is kept; `replaced_existing` reflects the actual replacement. | A real render racing another writer. |
| Expired queued request | Python tests interleave a simulated connector claim and completion with each step of the poll; no "no VEGAS action was started" reply for a claimed job; an unclaimed one is settled once, durably. | None beyond the simulated connector. |
| Undo ownership | `OutputRulesTests` for the refusal rule. | Which manual edits raise VEGAS change events; whether a job's own events arrive late. |
| Render cancel threading | `MailboxTests`: a window whose thread does not pump messages is not waited for. | Cancellation with the timer active and starved; heartbeat continuity. |
| Download replies across processes | Python tests: peer poll, finalizers waiting on the lock, simultaneous opposite finalizers, unreadable reply, failed write. | Two real MCP processes. |
| Media cache and output root | Python tests: two builders of one entry, a reader during image production, real FFmpeg frames in parallel, frames and sheets inside `CUTBRIDGE_OUTPUT_ROOT` (cold and cached), a junction leading outside the root refused. | None beyond FFmpeg on this machine. |

## Live session 2026-10-05 (VEGAS Pro 23.0 build 302 Steam, Windows 11)

Connector 0.5.0 built from the pre-publication sources: DLL SHA-256
`58a9523f544c288a555958f34de8830beb835b0a7d059af6e516afcc8a7c48b2`. Jobs were
driven through the Python server one at a time. Procedure: `docs/live-checks.md`.

| # | Check | Result |
|---|---|---|
| 1 | Install, reinstall, install with VEGAS open | Passed: "Already installed" without a new backup; "in use" refusal with nothing changed. |
| 3 | `--status`, Stop/Start, stale request | Passed: exit 0 when ready; `project_token` changes at each start; a request written before the start is refused ("connector restarted before this request was claimed"). |
| 4 | Render over an existing file | Passed: cancelled at 35 % (SHA-256 unchanged, no `.partial` left); complete render with `overwrite=true` replaced the file (`replaced_existing`); read-only target failed, finished render kept as a named `.partial`, old file untouched. |
| 5 | Cancel with another Cancel window open | **Failed**: the log shows "Pressed Cancel ... window 'Preferences' (#32770), control id 2" before the render dialog's Cancel. Matching is by text in any window of the process. |
| 6 | Rollback | `add_effect` with an unknown parameter: revision and chain unchanged (passed). `remove_effect` passed. **`undo_last` after a failed mutation: `restored: null`, nothing undone, a second call refused (failed).** `UndoBlock.Cancel` not measured. |
| 7 | Dense timeline | 1,008 events: a 500-event detail page is 308 KB in about 1.2 s. The 1 MiB limit was not reached live (simulated only). |
| 8 | Missing Media dialog | With the dialog open the timer kept running: heartbeat fresh, `get_project` completed. After OK the token was renewed; editing the offline event fails with "Cannot determine source duration". |
| 9 | Tracks and audio | Passed: `audio_track: 1` created the second audio track; `include_audio` defaults to true; `fade_in` applied to the video and audio events. |
| 10 | Network paths | Passed on the Python side, and on the C# side with raw request files (UNC, `\?\`, `\.\pipe`). |
| 11 | Time and frame rate | A 29.2 s region at 29.97 gave 876 frames (875.12 expected). Speed 0.5 keeps the pitch (660 Hz stayed 660 Hz). Not measured: `set_project fps` on a populated timeline. |
| 12 | `check_render` | Passed on fixtures (one-frame black flash, truncated file, two audio streams) and on a real VEGAS render. |
| 13 | `probe_media` of 100 files | 2.6 s, status `busy` (not `uncertain`), heartbeat age at most 1.8 s. Slow files not tried. |
| 14 | Save and media pool | Passed: project path updated, revision unchanged. A render onto a source file (same and other casing) is refused. 8.3 names not tried. |
| 15 | Render started from the VEGAS UI | **Failed**: during the UI render `status` stayed `ready`, `busy: false`, no progress, and a job ran meanwhile. |
| 16 | Window | **Tab does nothing** (keyboard navigation does not work). The DPI probe line could not be captured; 125 and 150 % not tried. `RenderProgress` fires on thread 50, not the UI thread 1. |
| 17 | Modal-dialog format | Passed: PNG in MOV refused before VEGAS. The dialog was not forced. |
| 18 | Live scripts | `smoke-vegas.py --edit-empty-project` passed (save and render not exercised without `--save`); `verify-render.py` 6/6; `verify-targets.py` 16/16; `verify-creative.py --sections audio` 8/8 (partial by design). `verify-render.py` read the old `duration` field of `check_render`: fixed (`container_duration`). |
| 19 | NVENC | 60 s of project: NVENC 10.4 s, CPU 26.0 s. The receipt has no `elapsed_seconds` or `realtime_factor`. |

Other observations: `clip_a.mp4` failed four times with "VEGAS cannot read media"
right after first use, then opened normally (cause unknown). The 60 fps render
warning also fires for a region that contains no 60 fps source. Reopening the
saved test project showed "The proper stream could not be found in the media
file" (file not identified). A heartbeat write was skipped once ("Unable to move
the replacement file"): tolerated by design.

## Current status (2026-10-05, before the first public release)

Simulated, no VEGAS involved: `python -m unittest discover -s tests` (191 tests,
Python 3.14.4, FFmpeg 8.1), `scripts/Test-Vegas.ps1` (Protocol 87, Session 33,
Rules 76, offline mailbox 60), PowerShell parser over `scripts/*.ps1`,
`scripts/check-publication.py`. Script tests run on a temporary copy with fake
`codex`, `claude` and `gemini` shims. Not run: Python 3.10.

One live VEGAS session was run the same day (section above, procedure in
`docs/live-checks.md`). Defects it found and their state: the five below were fixed in code and
re-verified live the same day on a rebuilt connector (DLL SHA-256 prefix
`b7cd1e5a116c`, simulated tests Protocol 106, Session 33, Rules 84, offline
mailbox 68):

- Cancel in the wrong window (REL-15): with Options > Preferences open, a CutBridge
  render was cancelled at 30 %; the log shows "Pressed Cancel in the VEGAS main
  window: control id 2 in '32% - Untitled * - VEGAS Pro 23.0'" and Preferences
  stayed open. No file left.
- `RenderProgress` on a worker thread: the handler only records the percent; the
  log shows "Render service path: Tick (UI thread)", so the UI timer does run
  during `project.Render`; the heartbeat age stayed at most 2.2 s. The handler-thread
  fallback was not needed.
- Status during a render started from the VEGAS UI (REL-16): `state: rendering`,
  `action: vegas_ui`, percent 7 to 22 %, detail "VEGAS is busy with its own render or
  operation"; a submission was refused with nothing queued; `ready` again after the
  render. A project load (`vegas_operation`) was not tried.
- `undo_last` after a failed mutation (REL-11): `add_effect` (J1), a failing
  `add_effect` (J2), `undo_last(J1)` gave `restored: true`, the effect gone and
  the revision back.
- Keyboard: the first key press is logged ("Keyboard: the window receives key
  presses (Tab)"), the focus frame moved to the Raw chip after Tab, and
  Space/Enter on the Start/Stop button stopped and restarted the connector.
  Shift+Tab and the agent list were not checked.

Fixed afterwards and verified live (connector build `169dba1097d3`, 30 s region
of a project with a 59.94 fps clip at 0-9.9 s and a 10 fps clip at 15-75 s): a region
without the 60 fps clip gives no frame-rate warning (NVENC and CPU renders); the
region 0-5 s that contains it warns ("Video sources run at 59.94 fps ... 29.97"); the
receipt carries `elapsed_seconds` and `realtime_factor` (NVENC 3.78 s, x7.9; CPU
8.83 s, x3.4) and the CPU template alone carries the "probably encodes on the CPU"
note.
Still open: the reload of a saved project with "The proper stream could not be
found" (not reproduced; it appeared after `clip_b.mp4` had been renamed and put
back, so it may come from that offline-media episode). Not
measured: DPI at 125 and 150 %, `UndoBlock.Cancel` semantics beyond the case above,
the 1 MiB reply limit live. The sections below are dated records from earlier connector versions;
their "not yet verified" statements are historical.

## Reliability batch (connector 0.2.0, 2026-10-04)

| Check | Actual result |
|---|---|
| `python -m unittest discover -s tests` | 51 passed, including target validation, legacy request shape, six execution states and a real Windows share-mode lock probe. |
| `scripts/Test-Vegas.ps1` | 54 protocol, 20 offline mailbox (interrupted job keeps its recorded revision) and 19 session checks passed. |
| `scripts/Build-Vegas.ps1`, `scripts/Install-Vegas.ps1` | Built; installed hash equals the build. |
| `python scripts/verify-targets.py` (live, empty unsaved VEGAS project) | 16 of 16 checks passed, listed below. |
| `python scripts/verify-targets.py --stale-token <old>` | Old `project_token` refused after File > New. |

Live checks: receipt carries `event_id` and revision; insertion shifts the index
but not the ID; stale index with ID refused; edit by ID reaches only the target;
stale `expected_revision` and foreign `project_token` refused without change;
deleted ID refused rather than redirected; `undo_last` restores the revision and
the same ID, and cannot run twice; split gives distinct IDs; 771 events (three
256-event batches plus others) fully reachable in 2 pages with 771 unique IDs;
track and time filters exact (25 of 25); region render of 2 s measured 2.0 s and
of 40 s measured 40.007 s; the state stayed `ready` or `rendering` through the
40 s render (27 samples, heartbeat age at most 1.9 s, render reached 97%).

Defects found by the live run and fixed: the connector stopped itself when
`File.Replace` collided with a Python reader; `busy` stayed visible just after a
job; `undo_last` reported `restored: false` for a deferred undo; failure advice
told agents to inspect after a refusal that changed nothing.

Not verified: interruption by killing VEGAS mid-job (the recovery path is
covered by the offline mailbox test only); `Project.Undo()` after edits other
than delete; behaviour with a modal VEGAS dialog open (`uncertain` state).

## Creative tools batch (connectors 0.3.0-0.3.4, 2026-10-04)

`python scripts/verify-creative.py` on an empty unsaved project; proofs are
measured on rendered files (FFmpeg `volumedetect`, `ebur128`, SSIM against
FFmpeg references built from the same source time). Details and failures in
`docs/vegas-api-notes.md`.

| Run | Result |
|---|---|
| 0.3.1 | Gain passed (-6 dB measured). Envelope failed inside VEGAS ("Invalid envelope."), no partial effect. |
| 0.3.2 | 12/16. Envelope guard refused the real +6.02 dB range. Zoom checks used wrong expectations. Speed rendered source 49 s instead of 97 s: offset bug. |
| 0.3.3 | 14/16. Speed and zoom passed. Envelope point at 0 s could not be added; PNG-in-MOV overlay failed to open (modal dialog). Vertical crop and letterbox passed (0.978), default fit-with-bars identified. |
| 0.3.4 | Envelope (5 checks), gain, zoom, speed passed. Alpha overlay composited (outside 0.956) but failed my colour threshold (255, 67, 38); the threshold was relaxed after reading the measurement. Then the connector stopped (heartbeat removed) during the vertical section; cause not identified. |

Python 59 tests and C# 54 + 20 + 19 checks passed after each change.

Connector stop, identified in 0.3.5: during the Short build the connector
stopped twice at the same point of a fast sequence of `set_event_speed` jobs
(14:14 and 14:20). Each time the next request stayed in `requests`, never
claimed, and the heartbeat was removed: the claim `File.Move` threw an
`IOException` (file briefly held, most likely by a scanner) and the generic
mailbox handler stopped the connector. A failed claim renames nothing and runs
nothing, so 0.3.5 logs "Claim deferred" and retries on the next tick. Offline
mailbox test: a request held open without delete sharing is deferred, the
connector keeps running, and the request is claimed on the next tick (22
mailbox checks). Not yet verified live.

Python `job_status` race, found on the next build run: a completed
`set_event_speed` was reported `Unknown job`. The lookup read `responses`, then
`processing`, then `requests`; a claim between the last two reads hid the job.
It now reads `requests`, `processing`, then `responses` again, the order in
which the file moves (the claim is an atomic rename; the terminal reply is
written before the processing file is deleted). A test moves the file during
the lookup: it fails with `Unknown job` on the old order and passes now (60
Python tests).

VEGAS crash with animated ProRes overlays: twice in a row (14:27 and 14:30),
VEGAS 23 stopped ("VEGAS Pro has stopped working") seconds after `add_clips`
completed for seven full-frame 1080x1920 ProRes 4444 clips with
`alpha: "straight"` in a 1080x1920 29.97 project. No Windows event and no
VEGAS log entry; the cause inside VEGAS is unknown (the clip format, the alpha
setting, or decoding them for the preview). A single 1920x1080 ProRes 4444
overlay had worked in the creative batch. Text is now transparent PNG stills
(VEGAS detects their alpha as `Straight` by itself, so no alpha is set),
animated in VEGAS with event fades and pan/crop keyframes; that build added
all overlays without a crash.

Python `read_json` race: opening a response while the connector's
`File.Replace` swaps it raised `PermissionError` (access denied) and stopped a
client on a job that had completed. Reads now retry for up to 1 s; a lasting
permission error still raises. Test: two denied opens, then the read succeeds
(61 Python tests).

## Media examination batch (2026-10-04)

Environment: FFmpeg and FFprobe 8.1 (Gyan full build). Filters present: `select`,
`scale`, `tile`, `drawtext`, `showinfo`, `astats`, `ametadata`, `volumedetect`,
`ebur128`, `silencedetect`, `scdet`, `whisper`.

| Check | Actual result |
|---|---|
| `python -m unittest discover -s tests` | 57 passed; 6 are media tests on generated clips (luma steps each second, 3 s tone then silence). |
| Frame accuracy | A frame at 3.9 s matches 3.5 s and differs from 4.1 s across the 4 s boundary; `observed_time` within one frame of the request. |
| Contact sheet spacing | 8 tiles over 10 s within 0.1 s of k x 1.25 s. A first version selected "at least step after the previous frame" and drifted 0.12 s over 8 tiles; targets are now absolute. |
| Real rush (288 s, 1080p60, 338 MB) | `media_info` 0.09 s; frame at 116.0 s: 0.23 s, observed_time 116.0; 12-tile sheet 96-120 s: 0.58 s, 245 KB; audio levels 24 windows: 0.08 s. Repeats return `cached: true` in under 10 ms. |
| Sheet against the game clock | Tile labelled 1:56 shows the in-game clock at 2:21, the same as the exact frame at 116.0 s; 1:58 shows VICTORY. |
| `fps` filter | Rejected. On this capture the frame it stamped 116 s (checksum 0B28EB14) is not the frame at 116.000 s (A9085086); the content came from about one second later. Cause not isolated. |
| Transcription | Not available: no whisper CLI or Python package; no `ggml-*`/`*whisper*` model file in `%USERPROFILE%\.cache`, `%LOCALAPPDATA%`, `%APPDATA%` or `Downloads` (depth 5). A full profile search was stopped after 30 minutes without finishing, so a model elsewhere is not excluded. FFmpeg's `whisper` filter exists; no model was downloaded. |

Not verified: behaviour on variable-frame-rate sources (`variable_rate` is
reported but no VFR file was tested); very long files for the sheet tool.

## Connector window update

The dark window and generated logo are installed. Native WinForms preview was
checked at default and minimum window sizes. All model values in the preview
image are explicitly marked as examples. The real client records observed from
Codex and Claude Code did not supply a model, so the window reports `Not reported`.
Multiple connections with the same client/model are grouped without treating
the word `client` as proof of a CLI application.

An actual stdio subprocess test confirmed 15 tools, declared model updates,
clearing an unknown model, a five-second idle heartbeat independent of activity,
and disconnection on EOF. Session timeout and invalid-file cases are covered by
the C# reader checks. The previous window loaded in VEGAS during this update.

Final automatic relaunch did not complete: `vegas230.exe` exited with code 53.
The same exit code occurred with the CutBridge extension temporarily absent;
the extension was restored immediately. A manual Steam launch is required to
check the final window in the editor. No timeline changes were submitted.

The installer also now passes a typed null to .NET `File.Replace`, fixing an
update failure caused by Windows PowerShell converting an untyped null to an
invalid empty backup path. Installation and installed/build hash readback pass.

The restored project was preserved. Real import/edit/save/render behavior is
not yet verified. Read-only live checks do not demonstrate those actions.

Windows redirected Codex's AppData writes into its package's private
`LocalCache/Local/CutBridge` directory. VEGAS saw a different physical directory
despite both processes reporting the same logical AppData path. Changing the
enumeration filter alone did not resolve this.

The installed connector and Python server now share this project's
`work/bridge` directory. The installer records its absolute path in
`Documents\Vegas Application Extensions\CutBridge.home`. Live request and
response exchange succeeded after this change. Old queued requests were not
migrated or replayed. Restart existing agent sessions to use the new default.

## Effects and transitions batch (connectors 0.4.0-0.4.2, 2026-10-04)

Live in VEGAS 23 on the Short project, then checked on renders.

| Check | Actual result |
|---|---|
| `list_effects` | 89 video effects and 27 transitions listed; presets read for 25 of them. |
| Effect details without attaching | Unattached `Effect` has no OFX object ("Object reference not set"); no crash. Parameters are read from `add_effect` replies instead. |
| `add_effect` on events, with presets | Gaussian Blur, Radial Blur, Black and White, Glow, Vignette, Color Corrector: preset applied and parameters read back (names, types, animatable). |
| `add_effect` on a track (0.4.0) | Effect and preset stored, then the reply failed with `E_FAIL` reading the object `AddEffect` returned; reported as a failure with `timeline_changed: true`. 0.4.1 works through the stored effect: two track effects added and read back. |
| Keyframed parameter | Black and White `BlendAmount` 0 -> 1 over 1 s: rendered frame at 0.8 s into the event mostly grey; keyframe times are event-relative. |
| Transition | Outgoing event lengthened 0.3 s, Cross Zoom on the incoming fade-in: rendered frames show the zoom blend. |
| Region renders | First region render after adding effects was all black (YAVG 16, overlays included); the same region later rendered normally; one region starting 0.2 s into a slowed shot stayed black on two renders while a render from 0 s was normal. Cause unknown; full renders are checked with `blackdetect`. |
| `edit_event` on a still (0.4.1) | Refused: VEGAS stores a still's offset as -1e-7 s and the check required exactly 0. Worked around with an explicit `offset: 0`; 0.4.2 tolerates 0.5 ms (built, tested offline and installed; not yet exercised live). |
| Short v3 | 9 transitions, 11 event effects, 2 track effects, 2 shakes applied; read back from VEGAS; full render 29.229 s with no black frame. |

Python 62 tests and C# 54 + 22 + 19 checks pass on 0.4.2.

## Connector stop on delete (0.4.3, 2026-10-04)

During a long build (about 300 jobs), the connector stopped after a completed
`set_event_motion`: its terminal reply was written, the processing file was
still there, the heartbeat was gone, VEGAS kept running. `Finish` deleted the
processing file with `File.Delete` while the client's job poll had it open
(Python's `open` on Windows shares no delete access); the `IOException` was
not an `ArgumentException`, so it reached the mailbox handler and stopped the
connector. Same family as the claim (0.3.5) and replace (0.3.x) collisions.
0.4.3: `Protocol.DeleteQuietly` retries 40 x 25 ms and then leaves the file,
with a log line; the next start finds the terminal reply and removes the
leftover without replay. Offline test: delete retried past a reader released
after 150 ms; a lasting hold is reported, not thrown (56 protocol checks).
Live: a second build of about 300 jobs (65 counter overlays, 51 picture events, 16
stems, 101 sound effects, 9 transitions, effects) ran through without a stop,
then saved and rendered; one earlier failure of the same build was a stem 1 ms
shorter than the extended event (a 0.5 s margin fixed it).

## Render control and window batch (connector 0.5.0, 2026-10-04)

Live in VEGAS 23 with `python scripts/verify-render.py` on an empty project (6 of 6 checks).

| Check | Actual result |
|---|---|
| `cutbridge_status` | Connector 0.5.0 and server code match; `restart_needed` false. Offline tests also cover a version mismatch and stale server code (70 Python tests). |
| Value-bearing refusal | `set_event_motion` with a keyframe at 61 s on a 60 s event: "Keyframe time 61 s is beyond the event duration (60 s)." |
| Render warnings | 2 s region render at 29.97 fps of a 60 fps source: receipt lists the template (1920x1080, 29.97 fps) and warns that the sources run at 60 fps. |
| `cutbridge_check_render` | Measured duration 2.005 s, 29.97 fps, no black, -18.8 LUFS, true peak -16.0 dBFS. An earlier run of the same render came out 1.969 s black and the tool reported it; cause of the black region still unknown. |
| `vegas_cancel_render` | First attempt failed: `RenderArgs.CancelRender` is ignored once `Project.Render` runs (a 38 s 4K render completed after it was set). The connector now presses the Cancel button of the VEGAS render dialog on a render progress event: the render, requested at 4 %, ended failed as cancelled and its partial file was removed. The signal file was cleared. |

Not verified live: a render whose output path already existed (the existing
file is never deleted); cancellation during a very short render; the window on
a high-DPI display. The window was checked on design previews (busy, idle,
stopped; two simulated agents) and in VEGAS at 100 % scale.
