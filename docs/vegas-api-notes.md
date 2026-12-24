# VEGAS 23 API notes

Behaviour measured while building and verifying the connector (VEGAS Pro 23.0
build 302, Steam edition, Windows 11). "Live" means executed in VEGAS and
checked on a rendered file or on values read back; "API only" means the member
exists but was not executed. Re-check after a VEGAS update.

## Audio

- Track volume is linear (`AudioTrack.Volume`). A gain of -6 dB read back as
  0.5011872 and rendered -6.0 dB lower. Live (`vegas_set_audio`).
- Volume envelope: neutral is 1, the stored maximum is 2 (+6.02 dB). A point
  above that is refused by CutBridge before it reaches VEGAS. The object passed
  to `Envelopes.Add` is not the stored one, so the connector re-reads the stored
  envelope. A point at 0 s already exists and cannot be added again; it is
  overwritten. Live.

## Motion, crop and zoom

- `VideoEvent.VideoMotion.Keyframes` use source pixels, origin top-left, so a
  rectangle smaller than the source crops it and a larger one shrinks it inside
  the frame. Linear keyframes interpolate linearly (the render best matched the
  mid-way frame at f=0.5). Live (`vegas_set_event_motion`).
- A 16:9 clip in a 1080x1920 project is fitted with bars by default, not
  stretched or filled. A 9:16 crop rectangle matched an FFmpeg reference
  (SSIM 0.978). Live.
- `VideoTrack.TrackMotion` works only while an undo block is open. VEGAS runs
  every script inside one (`ScriptHost.RunScript` opens an `UndoBlock` after
  `OnEnterScript`), so scripts never see the problem; an extension's panel
  timer is outside one, and `ITrackCOM.TrackMotionInitialize` throws
  E_UNEXPECTED ("Catastrophic failure"). The same read 1.5 s after a script
  ended failed plainly and succeeded inside a cancelled `UndoBlock`. The
  connector reads track motion inside its write guard, or inside a cancelled
  block. Probe (`work/Probe-Phase5c.cs`).

- Between two pan/crop keys, `t` of the way (0 to 1), each edge of the rectangle follows the curve that leaves the first key: linear `t`,
  slow `t^2`, fast `1-(1-t)^2`, smooth `3t^2-2t^3`, sharp `4(t-1/2)^3+1/2`, hold keeps the first key. Measured on snapshots of a picture whose
  colour encodes its position, within one 8-bit level (7.5 px of 1920) at a quarter, half and three quarters (2026-12-23). Speed ramps follow
  the same curves: the source frame shown is the integral of the speed, to one frame, for the five curves. `cutbridge/clocks.py` holds them.

## Speed

- `TrackEvent.PlaybackRate` plus `AdjustPlaybackRate`. `Take.Offset` is stored
  in event time: the source position is the offset multiplied by the rate.
  Keeping the offset unchanged at rate 0.5 rendered the wrong source second;
  CutBridge rewrites the offset as source / rate and reports source seconds.
  Live (`vegas_set_event_speed`). Audio pitch when the rate changes: kept
  (live check 11 in verification.md: a 660 Hz tone stayed 660 Hz at rate 0.5).

## Overlays with alpha

- Of five FFmpeg alpha formats tried, only ProRes 4444 opened
  (`prores_ks -profile:v 4 -pix_fmt yuva444p10le`). PNG-in-MOV, QuickTime
  Animation and VP9 alpha failed with `E_FAIL` and opened a modal VEGAS dialog
  ("error opening the media file") that waits for a click. A raw BGRA AVI
  opened with a negative height and about 1 GB for 4 seconds.
- ProRes 4444 is read with alpha `None` until `add_clips` is given
  `alpha: "straight"`. Colours are not exact (a pure red box rendered
  (255, 67, 38) with straight alpha), so check title colours on a render.
- Prefer H.264 MP4, WAV and PNG stills; they opened without a dialog.

## Rendering

- A region render is addressed in project seconds. Check each render with
  `cutbridge_check_render` (black frames, duration, loudness, decode errors).
- A render can report Complete with an empty file: MAGIX HEVC 1920x1080-23.976p
  wrote 0 bytes in 1 s (2026-10-22). The connector treats an empty output as a
  failure. Templates may also write side files named after the output
  (XAVC S: `<name>M01.xml`); the connector renames or removes them with it.
- Generated media (Titles & Text, Solid Color) report a 1000 fps video stream;
  the render frame-rate warning ignores them.
- Composite mode multiply on a track: where that track has no event, everything
  below goes black. Fill the gaps with white solids (multiply by white changes
  nothing). Footage inside giant text: a Titles event with a black opaque
  Background on a multiply track above the footage.
- Two Titles events overlapping on one track crossfade, so one can vanish:
  give simultaneous texts their own tracks. Titles `Location` is the text
  centre; Cascadia Mono is about 3.17 px wide per size unit and glyph at 1920.
- `vegas_snapshot` returned once, on a fresh project with 60 fps HEVC and
  2560x1440 sources at 23.976, the frames of the previous batch and one Failed
  shot; the retry was right. Re-take a snapshot that does not match the plan.

## Start

- `/SCRIPT` on the command line works, but Steam asks the person to confirm launch arguments every time. An extension's
  `ICustomCommandModule.InitializeModule` runs at every start and `Vegas.AppInitialized` fires once the main window is ready: a panel opened from
  that event works like one opened from the menu. `scripts/Start-Vegas.ps1` uses it through a one-use file in the mailbox
  (`open-panel.request`, honoured for five minutes); a start from the Steam library or the menu opens nothing (2026-12-23).

## Undo and units, and what is not verified

- Killing VEGAS mid-job: the recovery path is covered by the offline mailbox
  test only.
- `Project.Undo()` after a successful job that is the last CutBridge mutation: measured and restored the exact revision for
  `edit_event`, `add_clips`, `add_effect`, `set_event_motion`, track motion and `merge_project` (one undo removed a whole merge):
  `docs/verification.md` (records of 2026-10-17 to 2026-10-22). After a job that
  FAILED with partial changes (`vegas_batch`, 19 kinds of edits; also with the Video FX window open) the undo of its closed block was as
  exact (2026-12-22). A split keeps both halves of an event in one group, and setting `TrackEvent.Start` moves that event only. Measured hazard:
  a read, `WaitForIdle()` or a revision read after `Project.Undo()` in the same job hung VEGAS (2026-10-17, Video FX window open),
  so the connector reads nothing after it.
- `Timecode.Nanos` counts hundred-nanosecond units despite its name (`ScriptPortal.Vegas.xml`, `FromNanos`; the IL of
  `ToMilliseconds` multiplies it by 0.0001). One second is 10,000,000.
- `UndoBlock` nesting: never measured. The connector never nests blocks: a batch's steps join the batch's one block (the
  step guards pass through), so the block is the only one VEGAS sees.
- `UndoBlock.Cancel` suppresses the undo entry only: a cancelled block left the tracks it created (2026-10-18). Cancel is never
  used to roll back; the connector cancels only when the timeline fingerprint is unchanged.
- Behaviour with a modal VEGAS dialog open (the connector reports `uncertain`).

## What VEGAS does around an edit (measured 2026-12-23, build 302)

The forecast of `vegas_batch` follows these. `scripts/verify-preview.py` compares it with VEGAS, value by value.

- `Timecode.FromSeconds(s)` is `(long)(s * 1e7 + 0.5)`; reading back divides the ticks by 1e7.
- `Project.Length` is the latest of the event ends, the markers, the region ends and the caption markers.
- Automatic crossfade: an event that starts inside an earlier one shows a fade-in as long as the overlap (the longest, with several).
  Its own fade is hidden and comes back when the two part. An event that lies wholly inside another gets none.
- Split: the left part keeps the fade-in, the right part the fade-out. The new edges get 0 for a picture and 0.01 s for a sound.
  Both keep the group, effects, transitions, mute and name. Pan/crop keyframes and speed ramps are cut in two.
- Quick fade: when the source offset of a sound changes (`edit_event` `offset`, a speed with an offset, `replace_media`), its fades
  shorter than 10 ms grow to 10 ms, unless the same call gives them.
- New typed tracks go at the end; `insert_video_track`, `insert_at`, an adjustment track and subtitles shift the tracks below them.
- A rewritten volume envelope keeps its point at 0 s, with its level.
- `Project.Undo()` of a batch that had just made a title hung VEGAS once: its main thread waited for a thread of its own that never
  ended. The batch had not been redrawn since the title was made. The connector now calls `UpdateUI()` before that undo; the same
  batch then failed and was undone 12 times out of 12. One hang and one fix: the cause inside VEGAS is not proven.

## Measured for 1.5.0 (VEGAS Pro 23.0 build 302, 23 and 24 December 2026)

- A plain crossfade is an overlap with fades: it has no transition plug-in, and `get_project` gives `transition_in: null`. No installed plug-in
  is called Crossfade; Dissolve is the closest one.
- `Titles & Text` centres its text on `Location` (fractions of the frame, y from the bottom), whatever its width: a text past an edge is cut there.
- `LUT Filter` names its file in the OFX string parameter `LUTFilename`. Nothing in VEGAS changes when that file is rewritten under the same name.
- The first event that carries the sound of a long file makes VEGAS build its audio peaks (`.sfk`): about four and a half minutes for three
  hours. The title bar shows a percent, the connector reports `vegas_ui` and answers no job until it ends. It happens once per file.
- The AVC (H.264) NVENC templates write their AAC sound one AAC frame (1 024 samples, 21 ms at 48 kHz) early: eight clicks placed with a flash on
  the same frame came out 21.4 ms early at 29.97 fps and 23.6 ms early at 59.94 fps, without drift, while each flash was on its frame.
  The same templates also end their sound 65 to 79 ms before the picture. A ProRes 422 export ended both together.
- `AV1 1920x1080 23.976p` ends its sound 82 ms early. `HEVC 1920x1080-23.976p 12 Mbps` (MAGIX HEVC) reports Complete with an empty file
  on this machine; the connector fails the job and removes it. `XAVC S Long 1920x1080-23.976p` fails.
