# Live checks: one VEGAS session

Everything the offline tests cannot prove, in the order to run it. Record each
result (passed, failed, not run) in `docs/verification.md` with the VEGAS build,
the connector DLL SHA-256 and the CutBridge version. Simulated test results are
never reported as tested in VEGAS.

## Before opening VEGAS

1. VEGAS closed. `python -m unittest discover -s tests -v` and
   `scripts/Test-Vegas.ps1` are green.
2. `python scripts/make-live-fixtures.py` writes the test media to
   `work/live-fixtures` (about 60 MiB, git-ignored; `fixtures.json` lists sizes
   and SHA-256). Use a short output folder such as `work/live-out/`.
3. `scripts/Install-Vegas.ps1` (check 1 below). If it warns that other accounts
   can write to the mailbox, note it; fix with a private folder (`CUTBRIDGE_HOME`).
4. Open VEGAS, File > New (empty project), open Tools > Extensions > CutBridge.
   Keep the CutBridge window visible: its activity log carries the probe lines
   (`DPI probe`, `RenderProgress thread`, cancel-button probe).
5. `python -m cutbridge --status` reports `ready` and the same `home` as the
   window footer. Ask the agent to follow `docs/agent-usage.md`: one job at a time,
   poll to a terminal state, never replay a failed job.

Fixtures (in `work/live-fixtures`): `clip_a.mp4`, `clip_b.mp4` (5 s, 30 fps),
`clip_1080p60.mp4`, `dual_audio.mp4` (silent first stream, tone second),
`vfr.mp4`, `long_clip.mp4` (600 s), `black_flash.mp4`, `truncated.mp4`,
`png_in_mov.mov` (a format that opens a modal dialog), `still.png`,
`existing_render.mp4` and `readonly_render.mp4` (files to overwrite), `probe100/`.

## Checks

| # | Check | How | Expected |
|---|---|---|---|
| 1 | Install and reinstall (VEGAS closed) | Run `Install-Vegas.ps1`, then again. Open the DLL in an exclusive handle (a second VEGAS, or `Install` while VEGAS runs) and run it a third time. | Second run: "Already installed", no new backup. Third: "CutBridge.Vegas.dll is in use", no backup, hash unchanged. |
| 2 | Start paths | Menu entry, then `Start-Vegas.ps1`; rename `CutBridge.home` and open the window; start a second window/VEGAS. | One window. A renamed sidecar shows its cause in the hero text. A second start names the other process id. |
| 3 | Status and token | `python -m cutbridge --status` (exit code), Stop then Start, read `project_token` before/after; submit a request written before the start. | Exit 0 when ready; token changes; the old request is refused as stale. |
| 4 | Render over an existing file (REL-01) | Copy `existing_render.mp4` to `work/live-out/`, note its SHA-256 (`Get-FileHash`). Render onto it with `overwrite=true` and `vegas_cancel_render` at about 50 %; list the folder. Repeat with a complete render. Repeat onto `readonly_render.mp4`. | Cancelled: hash unchanged, no `.partial` file. Complete: file replaced, `replaced_existing: true`. Read-only: failed reply, no `.partial`. |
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
| 18 | Live scripts | `python scripts/smoke-vegas.py --edit-empty-project`, then `verify-render.py`, `verify-targets.py`, `verify-creative.py --rush <a clip> --sections audio` | `connection: passed`; no section skipped without a `SKIPPED:` line. |
| 19 | GPU encoder (REL-22) | Render the same project with an NVENC template and a CPU one. | NVENC is clearly faster; record both durations and the real-time factor. |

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

## After the session

- Reset VEGAS to File > New; do not leave the test project saved.
- Delete `work/live-out/`. Keep `work/live-fixtures` for the next session.
- Fix what failed in code, rerun the offline tests, and note the remaining
  open questions in `docs/verification.md`.
