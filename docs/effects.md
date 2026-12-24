# Effects engine

Looks that paid plug-ins provide (chromatic zoom, transform blur, impact bloom)
can be written as GLSL shaders and run on the graphics card by FFmpeg's
`libplacebo` filter. CutBridge installs nothing: it needs an FFmpeg build with
`libplacebo` and a Vulkan device.

Built so far: the effect format, `cutbridge_fx_preview`, which renders a strip of
frames to look at, `cutbridge_fx_bake`, which writes a clip, nine effects (below)
and the `lut` step, which applies a 3D LUT (`.cube`) at its place in the chain.
Nothing here runs in VEGAS. Baked clips were placed in VEGAS on 2026-11-10
(`docs/verification.md`), and with a LUT, a grade and grain on 2026-12-22: VEGAS
draws them as it draws their source.

## Built-in effects

| Effect | What it does | Levels | Stands in for |
|---|---|---|---|
| `identity` | Nothing: the picture is unchanged. Proves colour and frame positions. | - | - |
| `chroma_zoom` | Red, green and blue are scaled apart around a centre and smeared into a rainbow streak that fades after the anchor frame. | `light`, `medium`, `strong` | S_WarpChroma, Uni.RGB Separation |
| `transform_blur` | Zoom, rotation, shift and shake with the motion blur of that movement; edges are mirrored. | `punch`, `shake`, `shake_light`, `shake_strong` (camera shake: a damped wobble on the anchor), `whip_out`, `whip_in`, `whip_out_v`, `whip_in_v` (whip pan) | S_BlurMoCurves, S_Shake |
| `impact_bloom` | On the anchor frame the bright parts glow in an accent colour and a soft flash opens around a centre, fading within a few frames. | `light`, `medium`, `strong` | impact flash, a one-frame glow |
| `exposure_bump` | Raises exposure across the picture for one or two frames from the anchor. | `light`, `medium`, `strong` | exposure flash |
| `vignette_soft` | Keeps the centre unchanged and shades the corners with a smooth falloff. | `light`, `medium`, `strong` | soft vignette |
| `film_halation` | Warm glow bled from the highlights, constant over the range. | `0`, `light`, `medium`, `strong` | film halation |
| `film_grain` | Organic grain weighted by luma; a new pattern on each frame, from an integer hash of cell and frame. | `0`, `light`, `strong` | film grain |
| `color_grade` | Three-way grade (lift, gamma, gain, a colour per zone), S-curve contrast, vibrance, temperature and tint that keep the luma. | `0`, `light`, `medium`, `strong` (teal and orange), `warm`, `cool`, `faded` | colour grade |
| `lut` | Not a folder: a 3D LUT (`.cube`) as one chain item, `{"effect": "lut", "params": {"path": ...}}`. See the LUT step. | - | 3D LUT, look file |

Call `cutbridge_fx_preview` without arguments for every parameter with its
bounds; each `shader.hook` starts with what its parameters mean.

- The **anchor frame** is the moment the effect is timed from: the frame of the
  hit for `chroma_zoom`, `impact_bloom`, `punch` and `shake`. They do nothing
  before it and are over a few frames later (`decay_frames`, or the level's
  curve); frames outside that span are the source's own.
- A whip is two bakes. `whip_out` goes on the last frames of the outgoing shot
  with the anchor on the frame **after** its last (`anchor_frame` = `frames`),
  `whip_in` on the first frames of the incoming shot with the anchor on its
  first (`anchor_frame` 0). Both move the same way: left, or up for the `_v`
  pair.
- `chroma_zoom` and `impact_bloom` with `decay_frames: 0` follow their curves
  only (`amount`; `intensity` and `flash`).
- `exposure_bump` adds 0.5 or 1 stop for one frame at `light` or `medium`.
  `strong` adds 2 stops, then 0.75 on the next frame. One stop doubles
  linear light using a gamma of 2.2. Whites can clip. Set `duration_frames`
  to 1 or 2 and use a `stops` curve for a custom hit.
- `vignette_soft` runs for up to 3,600 frames from the anchor, covering a
  full bake at anchor 0. `radius` sets the untouched fraction of the distance
  from centre to corner. `amount` reduces RGB at the corners by 15%, 30%
  or 50% across the three levels. Animate it to fade the shading in or out.
- A curve keeps its first value before its first point and its last after its
  last. A move that must start from the untouched picture starts with a point at
  the neutral value (0, or 1 for `zoom`).
- Look levels: `film_halation` `light` 0.15, `medium` 0.3 (default), `strong`
  0.6 of linear glow added with its tint; `0` is 0. `film_grain` `light` 0.02,
  default 0.035, `strong` 0.06 (standard deviation as a share of full scale);
  `0` is 0. `color_grade` defaults are the untouched picture (`0`), `light`,
  `medium` and `strong` are one teal-and-orange look at three strengths, and
  `warm`, `cool`, `faded` are three more looks.
- `transform_blur` `shake_light` and `shake_strong` are the camera shake: a
  wobble of 0.4 % and 1.2 % of the picture, held on the anchor frame and damped
  over nine frames (`shake_speed` 0.8). The whip pans are the `whip_*` levels.
- Chain effects in one request to combine them, for example `transform_blur`
  `punch`, then `chroma_zoom`, then `impact_bloom` on the same anchor frame.

`film_halation`, `film_grain` and `color_grade` at version 1, and the two shake
levels of `transform_blur`, were accepted by the user on 2026-12-22 from bakes
in motion of their own game footage, beside the original: three passages (strong
lights, dark and coloured, very bright), the levels above and one chain of the
three looks at `light`. Not judged: a LUT, HDR, or the looks inside VEGAS. Their
constants are below under Measured; level `0` is the untouched picture of each.

A name the user's folder gives to a folder called `lut` is ignored: the built-in
LUT step always wins.

Whether an effect matches the look it stands in for is a person's judgement,
not a test's. `chroma_zoom`, `transform_blur` and `impact_bloom` at version 1
were accepted on 2026-11-10 from still strips of game footage set beside their
references. Apart from the shake levels, they have not been judged in motion or
inside VEGAS.

## An effect is a folder

```
<name>/effect.json    parameters and levels
<name>/shader.hook    GLSL in mpv's hook format
```

The name is 1 to 40 characters of `a-z`, `0-9` and `_`. CutBridge looks in the
user's folder first (`CUTBRIDGE_EFFECTS`, or `effects` next to the mailbox
folder: `work/effects` in a checkout), then in the built-in `cutbridge/effects`.
An effect of the user's replaces a built-in one of the same name.

```json
{"cutbridge_effect": 1, "name": "dim", "version": 1, "engine": "shader",
 "description": "Multiplies the picture.",
 "replaces": ["S_Flicker"],
 "window": {"pre_frames": 0, "post_frames": 4},
 "params": {"gain":   {"type": "number", "min": 0, "max": 2, "default": 1, "curve": true},
            "tint":   {"type": "color", "default": "#ffffff"},
            "taps":   {"type": "integer", "min": 1, "max": 8, "default": 2},
            "invert": {"type": "boolean", "default": false}},
 "levels": {"dark": {"gain": 0.25}}}
```

- Unknown fields are refused. `engine` is `shader`. `description`, `replaces`
  (the plug-in effects it stands in for) and `window` (its usual length around
  the anchor frame) are information for the agent.
- A value comes from the parameter's `default`, then the chosen level, then the
  caller, and is checked against the parameter's type and bounds each time.
- A `number` with `curve: true` also takes a curve: 2 to 32 points
  `[frame, value, interpolation?]` with rising frames, counted from the anchor
  frame. The interpolation says how a point is reached from the one before:
  `linear` (default), `smooth` or `hold`. Before the first point the curve keeps
  its first value, after the last its last.

## What the shader receives

CutBridge writes these lines at the top of every pass, from checked values only.
Text supplied by a caller never reaches the shader.

| Name | Meaning |
|---|---|
| `P_<NAME>` | a `number`, `integer` or `boolean` (0 or 1); a `color` is a `vec3` |
| `P_<NAME>(f)` | a `number` with `curve: true`, at relative frame `f` |
| `CB_FRAME` | frame of the range, from 0 |
| `CB_REL` | frames since the chain item's `anchor_frame` (a float) |
| `CB_FPS` | frame rate of the source |

```glsl
//!HOOK MAIN
//!BIND HOOKED
//!DESC dim
vec4 hook() {
    vec3 c = HOOKED_tex(HOOKED_pos).rgb * P_GAIN(CB_REL) * P_TINT;
    if (P_INVERT == 1) c = 1.0 - c;
    return vec4(c, 1.0);
}
```

Rules, each for a measured reason (FFmpeg 8.1, 2026-11-09):

- Every pass hooks `MAIN` once. `//!WHEN`, `//!PARAM` and `//!TEXTURE` are
  refused. libplacebo's own `frame` counter is 1 on the first pass it runs and
  grows by one per pass, not per picture; `CB_FRAME` is derived from the pass's
  rank, which holds only when every pass runs once per frame. Use `CB_FRAME` and
  `CB_REL`, never `frame`.
- Several passes are allowed (`//!SAVE` and `//!BIND` work); each pass is
  compiled on its own, so each gets the values again.
- `MAIN` holds gamma-encoded RGB from 0 to 1. A shader that adds light (bloom,
  blur of highlights) converts to linear light itself.
- Sample outside the picture on purpose: mirror the coordinate instead of
  leaving a black border.

## Preview

`cutbridge_fx_preview {source, start, chain, frames?=15, step?=1, columns?=5, tile_width?=384, output?=strip, beside?, audio?, roi?}`
renders `frames` frames, every `step`-th from `start`, with the chain applied,
and returns one strip (a JPEG in the media cache) plus the resolved values.
`chain` is 1 to 8 items `{effect, level?, anchor_frame?=0, params?}` applied in
order. `start` snaps to a source frame; the reply gives `start_frame`. Without
arguments the tool lists the effects with their parameters and levels; a folder
whose files are wrong is listed with its error.

- `output: clip` writes an H.264 clip of every frame instead (`kind: video`,
  up to 600 frames, at most 960 pixels wide, the source's nominal rate and
  colour tags, in the media cache), to judge the effect in motion. A strip
  holds at most 36 frames; `step`, `columns` and `tile_width` belong to strips.
  The reply gives the clip's `path`, `frames`, `duration` and `encoder`; it is
  not sent as an image. The clip's frame count is checked after encoding.
- `audio: true` (clip only) carries the source's first audio stream, trimmed
  to the picture and in its place against it: a sound that starts after the
  range's first frame keeps that delay. A source without sound gives a silent
  clip and a warning.
- `beside: {path, start}` shows another range next to the result, in each
  strip tile or in the clip: the source's own path and `start` show the
  untouched picture, a reference shows the look to match. Its frames are
  counted at its own nominal rate and placed at the same elapsed time as the
  source's, so a 30 fps reference beside a 60 fps recording stays in time.
- `variants` (2 to 4 objects `{level?, params?}`, strips only) renders one row
  per setting of the chain's last item: a variant's `level` or `params` replace
  that item's, the other keys stay, and the rest of the chain is shared. Each row
  is a preview of its own, with its `checks`, `observations`, `exposure` and
  `warnings`; the reply's `variants` lists them in row order with their
  `setting`. The stacked image writes each setting in the row's corner. A clip
  with `variants` is refused.
- `roi` lists up to 4 regions (fractions of the frame, at least 0.01 wide and
  high) whose readability is measured: a crosshair, a kill feed, a subject.

- The source is only read. It needs a constant frame rate.
- Frames are counted from the source's first video frame. FFmpeg counts a seek
  from the file's earliest stream, so only the picture's lead over that start
  is added; before 2026-11-12 the whole start time was added, and a file whose
  streams all start after 0 (a Matroska file starting at 0.5 s) showed frames
  later than `start_frame` (15 later at 30 fps). Previews made since are cached
  under a new key.
- A shader that does not compile fails the call with the line in `shader.hook`.
  FFmpeg itself exits 0 in that case and renders the picture without the effect,
  so CutBridge reads its log; no strip is published.
- A preview is cached like other media images; changing the effect's files or a
  value renders again.
- `exposure` measures every frame of the strip with and without the chain (grey
  64x36 copies of the same frames, in the same FFmpeg run): `peak` is the frame
  where the chain adds the most near-white pixels (luma 240 or more), with its
  mean luma both ways. More than 20 points added gives a `warnings` entry: lower
  `intensity` or `flash`, or raise `threshold`. It reports, it changes nothing.
- `checks` are technical criteria, measured on grey 320x180 copies of the same
  frames with and without the chain. Each reports and refuses nothing; a failed
  one also adds a `warnings` sentence.
  - `edges`: a band of 2 % along each edge gaining more than 10 points of
    black pixels (luma 16 or less) over the source, by frame and side. It
    catches a move that lets the border in; an effect meant to darken its
    edges (a vignette, bars) shows there too.
  - `outside_window`: frames outside every effect's declared `window`
    (`anchor_frame - pre_frames` to `anchor_frame + post_frames`) whose PSNR
    against the source is under 40 dB. `window` is information, so an effect
    without one declares no frame (`no_window` names it), and a curve that
    keeps its last value (the whip levels of `transform_blur`) changes frames
    past the window by design when the range runs past the cut.
- `observations` are measures without a verdict: `flicker` (direction reversals
  of the mean luma between frames, counting changes of 2 levels or more, and the
  largest change, with and without the chain) and, with `roi`, each region's
  lowest and mean SSIM against the source at 160x90.
- A strip or a clip is a sample to look at. An effect is accepted by the user,
  against a reference, not by the tool.
- A preview runs in the calling MCP session and does not take the graphics-card
  slot that bakes and interpolations share: a 600-frame 1440p clip during a bake
  uses the card twice. Clips are refused when the cache folder lacks about twice
  their measured size in free space.

## Writing or tuning an effect

1. Write down the target in numbers from the reference: how many frames, which
   frames carry the effect, its direction, its colour.
2. Write `effect.json` and `shader.hook` in the user's folder (`work/effects`).
3. Preview on a matching moment of the user's own footage. Find the frame of
   the event first with a plain `identity` strip.
4. Before looking for beauty, check the basics: `checks` (no black at the
   edges, frames outside the effect's window unchanged) and the effect on the
   frames intended. Then look at a clip in motion beside the source or the
   reference.
5. Change one thing, preview again, and note what changed.
6. Stop after six previews of one effect in a session, or as soon as the user
   accepts. At six, show the best strips next to the reference and ask. The
   agent never accepts its own effect.
7. An effect moves to `cutbridge/effects` only when it is generic, holds nothing
   private, and has a test of what it must do and must not do (see
   `tests/test_fx.py`: every level renders, an effect that is over leaves the
   frame alone, no black enters at the edges).

## LUT step

`{"effect": "lut", "params": {"path": "C:\\looks\\look.cube"}}` applies a 3D LUT
at its place in the chain: the shader items before it, then the LUT, then the
items after it (each run of shader items keeps its own pass count).

- The file must be an absolute `.cube`, not a link, at most 4 MiB, with
  `LUT_3D_SIZE` from 2 to 65, the default DOMAIN only, and exactly size^3 lines
  of three finite numbers. Anything else is refused before FFmpeg runs, with the
  reason. Values outside 0 to 1 are kept; the output clips them.
- The bytes are read once: the same bytes are checked, hashed and written to the
  copy FFmpeg reads, so a file edited meanwhile cannot slip past the check.
- The LUT takes no `level` and no `anchor_frame`, and no parameter but `path`.
- The file's SHA-256 is part of the key of a preview and of a bake. A chain
  without a LUT keeps every key and clip name it had.
- The receipt and a preview's `chain` record `path`, `sha256` and `bytes`.
- Colour: the picture is read as 16-bit RGB in the matrix and range the source
  is read with (`evidence._reads_as`), then written back the same way. The
  scalers use `accurate_rnd+full_chroma_int`: without them, 8-bit RGB turned
  super-white (above 235 in limited range) to black at the edge (measured).

- Since 1.5.0, comparing two versions of an edit (`cutbridge_revision_compare`) reads the same identity: a LUT is compared by the SHA-256 of its content.
  This holds for a baked clip (through the receipt beside it) and for a VEGAS effect that names its LUT file. A LUT that cannot be read is
  `unverified`, never "unchanged".

## Bake

`cutbridge_fx_bake {output_dir, bakes: [{source, start, frames, chain}]}` writes
one clip per range (1 to 32 ranges, 1 to 3600 frames each) into `output_dir`:

- `<source name>.fx-<12 hex>.mp4`: H.264, 8-bit 4:2:0, video only, the source's
  size and nominal frame rate, `frames` frames starting at the source frame
  nearest to `start`. Colour tags are the source's own, and none when it has
  none, so an editor reads the clip as it reads its source.
- `<same>.json`: the receipt. It holds `key`, `output`, `bytes`, `frames`,
  `fps`, `duration`, `width`, `height`, `source` (`path`, `bytes`,
  `modified_ns`, `start`, `start_frame`), the resolved `chain`, `encoder`,
  `colour`, `ffmpeg`, `seconds` and `warnings`.

The 12 hex digits come from a key of the source file (path, size, date), the
range, the shader text with its values, and the FFmpeg version. The same request
therefore names the same clip: when it exists with its receipt, nothing is
rendered and the reply says `cache_hit: true`. Its `warnings` are the receipt's,
followed by any warning about the source that this version gives and the receipt
lacks (a receipt written before the HDR and alpha warnings); the receipt and the
clip are not rewritten. Editing the shader, a value, the
range or the source gives another clip; the old one stays until someone deletes
it. CutBridge never deletes a baked clip, so `output_dir` must not be the media
cache (refused), whose files are removed when it grows.

A bake made before 2026-11-12 from a file whose start is not 0 (every stream
starting after 0, as some Matroska and camera files do) shows frames later than
its receipt's `start_frame`: such a request now gets a new key, so it renders a
new clip next to the old one, which is kept. Bake those ranges again. Bakes of
files that start at 0 keep their names.

What a baked clip does not keep from its source:

| Source | Baked clip |
|---|---|
| 10-bit or 12-bit | 8-bit |
| 4:2:2 or 4:4:4 chroma | 4:2:0 |
| An alpha channel | None; the receipt warns |
| Sound | None: video only |
| HDR (PQ `smpte2084`, HLG `arib-std-b67`) | The same colour tags, copied, but the pixels go through an 8-bit path with no tone mapping, so nothing checks that they still mean what the tags say; the receipt warns |

Rules:

- Every range is checked before any work; one wrong range refuses the request.
- A clip appears under its name only when complete and checked (frame count,
  colour tags). A file that already has that name is never replaced.
- A job bakes its ranges in order. A failure stops it, keeps the clips already
  written and reports them; nothing is tried again.
- `h264_nvenc` is tried first, then `libx264`; a warning says when the processor
  encoded. A source that is not 8-bit 4:2:0 is baked to 8-bit, with a warning.
- One job on the graphics card at a time, shared with `cutbridge_interpolate`.

## Measured

Bakes of 84 frames (the length of one impact window at 60 fps) with `identity`:

| Source | One clip | Ten clips in one job | Size | Against the source (PSNR) |
|---|---|---|---|---|
| 2560x1440, 60 fps game recording | 3.1 s | 2.9 s per clip | 74 Mb/s | every checked frame is the requested one, about 50 dB at 640 pixels wide |
| 3840x2160, 59.94 fps render | 4.6 s | 4.9 s per clip | 133 Mb/s | 54.1 dB luma, lowest frame 51.5 dB; one frame off scores 24.8 dB |

Most of a short clip's time is starting FFmpeg, the Vulkan device and the
encoder, not the frames. A request repeated is answered in 0.1 to 0.2 s.

On an RTX 5070 Ti with FFmpeg 8.1 and the `identity` effect (pass-through):

| Source | Strip of 15 frames | Shader only | Shader and H.264 NVENC | Identity against the source (PSNR) |
|---|---|---|---|---|
| 2560x1440, 60 fps game recording | 1.35 s | 0.35 s per video second | 0.54 s | luma 60.7 dB, colour 52.9 and 51.7 dB |
| 3840x2160, 59.94 fps render | 1.48 s | 0.44 s | 0.88 s | luma 64.5 dB, colour 55.7 and 54.8 dB |

The picture goes to RGB and back to 4:2:0, so colour planes are resampled: on a
test pattern with one-pixel colour edges the loss is larger (41 and 37 dB at
1080p; 34.5 and 32.0 dB on a 320x180 `testsrc2`, with luma 54.0 dB and SSIM
0.989, 2026-11-12, kept as a test's floor). These numbers are FFmpeg against
FFmpeg; how a processed clip compares inside VEGAS is not measured. A source
tagged PQ or HLG is measured the same way, which says nothing of HDR fidelity:
no HDR picture has been checked by eye or in VEGAS. No other finishing format
(10-bit, alpha) is offered until a delivery needs one.

Measured 2026-12-22 (FFmpeg 8.1 full build; a 600x270 test picture of 1-pixel
highlights on dark, a skin-tone patch and a grey ramp, BT.709 limited range,
30 fps; the new looks rendered by the shader path, not a bake):

- LUT round trip, identity 9-point table against no LUT, with the scalers'
  `accurate_rnd+full_chroma_int`: exact in every format tried, so the identity
  LUT adds 0.00 dB. Without the flags 8-bit RGB turned super-white to black at
  the right edge. Round trip against the source, average PSNR: `gbrp` 41.45 dB
  (y 39.7, u 69.7, v 62.1), `gbrp16le` 41.71 (y 40.0, u 60.4, v 58.1),
  `gbrpf32le` 41.77 (y 40.0, u 60.3, v 59.7). `gbrp16le` is kept: the LUT error
  ties, and it costs half of float.
- `film_grain` standard deviation of the picture minus the source, skin patch:
  `light` 4.1, default 7.1, `strong` 12.2 levels. Mean change in the skin patch
  -0.2 levels; over the whole frame +0.2 to +0.3 (near-black is clipped at 0).
  Correlation between neighbours at 1 to 3 pixels |r| at most 0.006, between
  consecutive frames at most 0.004: no pattern in the sampled range. `size` 2
  makes neighbours correlate at 0.5, as intended.
- `film_halation` glow above the source at 1 to 12 pixels from a highlight
  (average of 28 highlights): `light` 3.5 to 2.7 levels, default 4.5 to 3.3,
  `strong` 5.7 to 4.1; `0` is 0.0. The glow is faint on one-pixel dots and is
  not measured on large highlights.
- `transform_blur` `shake_light` and `shake_strong`: not measured yet.
- `color_grade` `strong` and the other looks: not measured. The first version
  crushed the teal shadows through the S-curve and turned the whole picture
  black where a negative lift reached pow() (fixed by clamping).
