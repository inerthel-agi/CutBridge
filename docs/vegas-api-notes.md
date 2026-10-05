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

## Speed

- `TrackEvent.PlaybackRate` plus `AdjustPlaybackRate`. `Take.Offset` is stored
  in event time: the source position is the offset multiplied by the rate.
  Keeping the offset unchanged at rate 0.5 rendered the wrong source second;
  CutBridge rewrites the offset as source / rate and reports source seconds.
  Live (`vegas_set_event_speed`). Audio pitch when the rate changes: not
  measured.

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
- Text generators (Titles & Text OFX) and subtitles are not exposed.
  Composite modes are read only. Effect presets and chroma keying were not
  exercised.

## Not verified

- Killing VEGAS mid-job: the recovery path is covered by the offline mailbox
  test only.
- `Project.Undo()` after edits other than delete.
- Behaviour with a modal VEGAS dialog open (the connector reports `uncertain`).
