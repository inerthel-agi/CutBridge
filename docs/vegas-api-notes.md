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
