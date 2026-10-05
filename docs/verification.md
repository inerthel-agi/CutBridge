# Verification record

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
