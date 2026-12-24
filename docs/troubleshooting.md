# Troubleshooting, data on disk, upgrade and removal

## Symptoms

| Symptom | Likely cause | What to do |
|---|---|---|
| `disconnected` | The CutBridge window is not open in VEGAS. | In VEGAS: Tools > Extensions > CutBridge, or run `scripts/Start-Vegas.ps1` (exits non-zero if VEGAS does not start or publish a fresh heartbeat within `-WaitSeconds`). If the entry is missing, run `scripts/Install-Vegas.ps1`. |
| `uncertain` | Stale heartbeat while VEGAS still holds the lock: modal dialog, freeze or a long operation. `cutbridge_status` lists visible dialogs in `modal_dialogs` and `detail` when detectable. | Look for the named dialog in VEGAS (Missing Media, codec error, low on memory) and close it. Do not resubmit the job. |
| "This VEGAS connector build does not have preview_batch", "event_ids needs VEGAS connector 1.4.0" | The installed connector is older than the server. Nothing was queued; the edits themselves still work. | Close VEGAS, run `scripts/Install-Vegas.ps1`, reopen VEGAS. |
| "preview_id does not match" | The steps, a file, the project or its revision differ from the dry run. Nothing was queued. | Read `vegas_get_project`, run the dry run again, look at its result. |
| `cutbridge_quality_check` says `incomplete` | A required check could not be made: `coverage` names it. Often a render receipt that is `stale` (the file was replaced) or `unproven` (connector older than 1.4.0). | Pass the job of the render that made this file, or leave the job out and accept an audit of the file alone. |
| `busy` with `modal_dialogs`, submissions refused with "has an open dialog" | VEGAS waits for the user's answer to a dialog (Missing Media while a project opens); the connector keeps running and claims nothing. | Answer the dialog in VEGAS, then submit again. |
| `interrupted` | The connector stopped with a job queued or running. | Stop polling. Reopen the CutBridge window, read the project, compare `revision` with the failed job's `revision_before`. Nothing is replayed. |
| `cutbridge_interpolate` says it needs RIFE | RIFE (`rife-ncnn-vulkan`) is not installed where CutBridge looks. | Unpack the Windows release of nihui/rife-ncnn-vulkan, then set `CUTBRIDGE_RIFE` to its `.exe` or unpack it under `work/tools/rife` (docs/agent-usage.md, Setup). |
| Interpolation report warns "Encoded on the processor" | No NVENC encoder worked in FFmpeg (old driver, no NVIDIA card, or the frame rate exceeds the encoder's level). | Update the NVIDIA driver, or set `CUTBRIDGE_INTERPOLATION_ENCODER` to `h264_nvenc`; the result is valid but slower to make and heavier to play. |
| `add_clips` says a clip "extends beyond source duration" by a fraction of a millisecond | Older connector: it refused rounding of whole-millisecond times. | Install connector 0.7.0 or later (half a millisecond is accepted), or end the clip a millisecond early. |
| `set_audio` says `track_index must designate an audio track` | `track_index` is the absolute project index and video tracks count first (a project with 10 video tracks has its first audio track at 10). | Use an index from the message (newer connector) or from `get_project`. |
| A render fails with "Complete with an unreadable file", or reports Complete but the file has no picture | The "Default Template" of several renderers (AVC wrote an mp4 without its `moov` atom; Sony AVC/MVC and Video for Windows wrote audio only), a broken/truncated `.mp4`/`.m4v`/`.mov`/`.avi`/`.mkv`/`.webm`/`.mxf` container. | Pick a template that names a size and rate; run `cutbridge_check_render`. There is no 1080x1920 60 fps template: render `Internet UHD 2160p 59.94 fps (NVENC)` (VEGAS centres a 9:16 project at 1215x2160) and crop with FFmpeg. |
| `version_mismatch` | The installed connector is older than the server expects. | Close VEGAS, run `scripts/Install-Vegas.ps1`, reopen VEGAS, restart the agent session. Until then what the older connector knows keeps working; the rest is refused with its reason. |
| "This project has protected ranges: an edit must name the state it was made for" | An older or hand-written client sent an edit without `project_token` and `expected_revision`. | Read `vegas_get_project` and send both. |
| Protection `unverified` after opening a project | The ranges were bound in an earlier session: nothing proves yet that they are intact. | `cutbridge_protect` `status`, then `bind` with the digests it gives. |
| Protection `violated` | A protected range was changed by hand in VEGAS. | Undo the change in VEGAS, or accept it: `bind` again with the new digests and your words. |
| A batch ended but the plan says `submitted` | VEGAS is busy with its own work after the edit, for example the audio peaks of a long file (minutes for hours of sound, once per file). | `cutbridge_edit_plan` `reconcile` later. Never apply the unit again. |
| `cutbridge_index` says a source `changed` | The file's content is not what was measured. | `scan`, then `analyze`: only that file is measured again. |
| `cutbridge_index` says the index is damaged | The database could not be read; it was set aside. | `rebuild`. Labels and transcripts come back from the workspace's documents, measures are taken again. |
| `restart_needed` | The package changed on disk after this MCP process started. | Restart the MCP connection in your agent client. |
| `home_mismatch` | `CutBridge.home` points to another mailbox or is unreadable, or a stale `heartbeat.json` in this folder came from a moved/copied home (`heartbeat_home`). While running, the CutBridge panel footer also highlights a sidecar mismatch in orange; a sidecar pointing to a leftover `work\bridge` with no sibling `cutbridge` folder is refused on start. | Compare `python -m cutbridge --status` (`home` and `home_mismatch`) with the window footer. Run `scripts/Install-Vegas.ps1` from the current folder (pass `-Force` if another clone still exists on disk). |
| "VEGAS cannot read media" for a file that exists | VEGAS's preference "Close media files when not the active application" is on: media goes offline while another window is active. `cutbridge_status` shows `media_warning`. | Turn on **Keep media open** in the CutBridge panel: it stays on across VEGAS restarts (or untick the preference in Options > Preferences > General each time), click into VEGAS once, then retry. |
| Render fails at once with a VEGAS dialog "The system is low on memory" | Seen with the XAVC S Long and MAGIX HEVC 1920x1080-23.976p templates, also right after a VEGAS restart: an encoder failure, not memory. | Click OK in VEGAS (the job then fails with nothing written), pick another template: `Internet HD 1080p 59.94 fps (NVENC)` and the FFmpeg recipe in agent-usage.md for 23.976. |
| "mailbox is not configured" | `CUTBRIDGE_HOME` or `CutBridge.home` is missing. | Run `scripts/Install-Vegas.ps1`. |
| `ffprobe` or `ffmpeg` not found | FFmpeg is not on PATH. | Install FFmpeg, put both programs on PATH, restart your agent client. Only the media tools need it. |
| Registration refused: "different server named cutbridge" | An older entry points to another folder. | Remove it first: `codex mcp remove cutbridge`, `claude mcp remove cutbridge -s project`, `gemini mcp remove cutbridge -s project`, `agy mcp remove cutbridge`, then run `Connect-Agents.ps1 -Apply` again. |

Run `python -m cutbridge --diagnose` for a report with paths replaced by
placeholders. Paste that into an issue, not `--status` output or mailbox files.

## Data kept on disk

- `work/bridge/requests`, `processing`, `responses`, `cancel`, `sessions`: the
  mailbox. Replies contain local file paths and are removed after seven days when
  the connector starts. Stop the connector before deleting them. Do not attach
  them to an issue.
- The media cache, whose path `cutbridge_status` gives as `cache_dir`:
  `CutBridge\cache` in your profile, `cutbridge-media-cache` inside
  `CUTBRIDGE_OUTPUT_ROOT` when it is set, or `CUTBRIDGE_CACHE_DIR`. Frames,
  sheets, snapshots and measurements, 512 MiB at most, deleted after 30 days
  without use (`CUTBRIDGE_CACHE_DAYS`). CutBridge deletes only its own cache
  files.
- `work/media-cache`: the cache of 1.1.0 and earlier. CutBridge no longer
  reads or cleans it. A project may still use one of its snapshots as media:
  open your projects before deleting it.
- `Documents\Vegas Application Extensions`: `CutBridge.Vegas.dll`,
  `CutBridge.home` and the build digest.
- `work/memory` (next to the mailbox folder), or `CUTBRIDGE_MEMORY` when set:
  user feedback cases recorded by `cutbridge_memory`. Set `CUTBRIDGE_MEMORY` to
  keep one folder across moves or clones.
- `work/connector-backup-<UTC time>.dll`: the five latest previous connectors.
- `work/bridge/protection.json`: the protected ranges of each saved project. Deleting it removes every protection.
- `work/bridge/panel`: the digest the window's review sheet shows, and the answers given there.
- `index` in an art-direction workspace: what `cutbridge_index` measured (a SQLite file and one compressed file per ten minutes of picture).
  `purge` removes what belongs to sources that are gone; the folder can be deleted and rebuilt.

`python -m cutbridge --storage` prints the size of each, the largest entries of
`work/` and the free space, and changes nothing. A killed interpolation can
leave a hidden folder of many gigabytes next to its output. To find what
crashes left in an output folder, then delete it:

```powershell
python -m cutbridge --storage --folder "D:\Edits\my-short\exports"
python -m cutbridge --storage --folder "D:\Edits\my-short\exports" --clean
```

Only entries marked `removable` go: CutBridge's own temporary names, not
written for a day. A leftover that could not be removed is listed with its
`error` and the bytes still on disk.

The same command, with `--folder` only, also reads each workspace in the folder
(itself or a direct child with a `journal`), its reports, the sketches of
discarded proposals and whether `verify` is ok (a workspace that cannot be
opened is listed with its `error`). It lists VEGAS side files by name
(`.sfk`, `.sfvp0`, `.sfap0`, `.veg.bak`), and the media paths that direction
documents and bake receipts name outside the folder, with whether each exists.
Network and device paths are listed, never opened. `.veg` projects are not read.
Unreadable folders are listed under `unreadable`, never counted as empty.

To free the space of old reports or discarded sketches, archive them. A dry run
comes first, and nothing moves without `--apply`:

```powershell
python -m cutbridge --storage --folder "D:\Edits\my-short" --archive "E:\old-cuts" --sketches
python -m cutbridge --storage --folder "D:\Edits\my-short" --archive "E:\old-cuts" --sketches --apply
```

An archive on the same drive frees nothing. Archive to another drive, or delete
the archive folder by hand when you no longer need it. The archive has one
manifest per run, listing each source, its destination and its status.

After an interrupted archive, run `python -m cutbridge --storage --folder
"E:\old-cuts"` on the archive root. The `leftovers` list includes
`*.cutbridge-partial` files and directories under each workspace's `reports`
and `sketches`. They may contain recoverable data. Even `--clean` leaves
these entries in place.

`cutbridge_check_render` decodes the whole file and blocks the MCP session until
FFmpeg returns, so a long render can pass a short tool timeout in your client.

## Upgrade

1. Close VEGAS.
2. Get the new code and run `scripts/Install-Vegas.ps1`. It prints "Already
   installed" only when the build-input digest, the installed DLL's SHA-256 and
   `CutBridge.home` all match (creating `work/bridge` if missing), so a
   corrupted or replaced DLL is reinstalled. If `CutBridge.home` points to another clone
   that still exists on disk, it refuses unless `-Force` is passed; if the
   previous folder no longer exists (moved or renamed), it updates
   `CutBridge.home` with a note.
3. Reopen VEGAS and the CutBridge window.
   From 1.5.0, `scripts/Start-Vegas.ps1` opens both without a Steam confirmation. With an older connector installed, add `-ViaScript`.
4. Restart your agent sessions, then run `python -m cutbridge --status`.

Jobs queued before an update are not migrated.

Going back to 1.4.0: its server and connector open the same projects, memory and workspaces, and leave the documents of 1.5.0 alone. The
protection record stays in the mailbox, but neither the 1.4.0 server nor its connector reads it: nothing protects those ranges until 1.5.0 is
installed again. With the 1.5.0 server and a 1.4.0 connector, every edit is refused while a protection is recorded: release it with
`cutbridge_protect` `release`, or install the 1.5.0 connector.

## Uninstall

1. Close VEGAS.
2. `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-Vegas.ps1 -Uninstall`
   (add `-WhatIf` to preview). It removes this clone's connector, its digest and
   `CutBridge.home`. If `CutBridge.home` points to a folder that no longer
   exists, it removes the extension with a note; if another clone still exists
   there, it refuses unless `-Force` is passed.
3. Remove the client entries with the `... mcp remove cutbridge` commands above.
4. Delete the project folder (`work/` and `bin/` included).
