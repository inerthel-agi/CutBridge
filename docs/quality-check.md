# Quality check

`cutbridge_quality_check` audits one finished file: delivery, picture, sound, sync and cuts, and the timeline when you name the
preflight and render jobs. It measures with FFmpeg, says what it could not check, and changes nothing. VEGAS can be closed.

A `pass` is technical. Watching, listening and the decision to deliver stay with the user.

## Use

```json
{"path": "<absolute path of the render>", "workspace": "<direction workspace>",
 "preflight_job_id": "<job>", "render_job_id": "<job>",
 "expect": {"width": 1920, "height": 1080, "fps": 29.97, "allowed_black": []},
 "intent": {"still": [{"start": 0, "end": 1.5}], "flashes": [6.2]}}
```

Only `path` is required.

- `expect` is the same as in `cutbridge_check_render`: what the file must be. A miss is a blocker.
- `intent` says what is meant, in seconds of the file: `silence`, `still`, `dark`, `bright` (spans), `flashes` (times), `borders`
  and `off_beat` (true). What you declare is left out of the findings and counted once under `declared`.
- `workspace` (made with `cutbridge_direction` `init`) keeps the audit. The same audit is kept once.
- `music` (`path`, and `start`: when it begins in the file) compares the cuts with its beats.
- `stems` (one file per role: `speech`, `music`, `effects`, over the same region as the file) compares the music with the speech.
  If the render has no audio stream, a requested comparison is unavailable and the audit is incomplete unless a blocker takes precedence.
- `background: true` returns a job. One audit runs at a time.

Read a kept audit with `{"workspace": "...", "audit": "<id>"}`: nothing is decoded. `offset`, `limit`, `domain` and `audit_key` page it.

## Reply

| Field | Meaning |
|---|---|
| `verdict` | `fail`: a blocker was measured. Else `incomplete`: a check it cannot do without is missing. Else `review`: a warning exists. Else `pass`. |
| `scope` | `render`: the file only. `linked`: the preflight of that very render was joined too. |
| `measured` | Names of the checks that were made. |
| `coverage` | Every other check, with its status and the reason: `not_applicable`, `unavailable`, `truncated`, `stale`, `incomplete` or `human_required`. `required` marks what makes the verdict `incomplete`. |
| `findings` | One page, blockers first, then by certainty (`measured`, `likely`, `possible`) and time. `n` is the rank and never changes for one audit. |
| `total`, `next_offset`, `blockers_after_page` | What the page leaves out. |
| `target`, `current` | The file measured (path, size, modification time, SHA-256). `current` is false when another file is at that path now, null when none can be read. |
| `audit_key` | Names this audit. Pass it with `offset`: a page of another audit is refused. |

A finding gives the time and frame in the file, and in the project when the render receipt places it. Frames count from the first
picture at the file's nominal rate; an end is the first frame after the span.

## Checks

| Check | Finds | Severity |
|---|---|---|
| `streams`, `decode`, `expected_format` | missing streams, decoding errors, short files, wrong size, rate or duration | blocker |
| | variable rate, a frame count that does not fit the length | warning |
| `av_ends` | sound that ends more than 40 ms from the picture, or more than 100 ms | warning, blocker |
| | sound that starts more than 40 ms from the picture | warning |
| `black` | black, by interval | warning; blocker outside a given `allowed_black` |
| | one or two black frames between pictures (`black_flash`) | warning, likely |
| `still_picture` | no change for 0.5 s or more | warning |
| `light_flashes` | the light of the whole picture jumps and comes back within 3 frames | warning, likely |
| `repeated_frames` | a frame shown twice while the picture moves | warning, likely |
| | material with a lower rate than the file (`lower_source_rate`) | info |
| `borders` | black bars for the whole file: 1 % of the width, or 1.7 % of the height in 16:9 | warning |
| `exposure` | a second or more nearly all black or all white | info, possible |
| `short_shots` | shots of one or two frames | warning, likely |
| `unexpected_cuts` | cuts that `expect.cuts` does not name | warning, likely |
| `beats` | cuts more than 60 ms from the beats of a steady `music` | info |
| `loudness` | limits of `expect`; a true peak above 0 dBTP | blocker; warning |
| `silence` | 0.5 s or more under -50 dBFS | warning |
| `sound_cuts` | clicks | warning, likely |
| | a file that ends while the sound still plays | info, likely |
| `level_jumps` | 12 dB or more between one second and the next, half of it within 0.1 s, with sound through both | info, possible |
| `music_under_speech` | music less than 6 dB under the speech, from `stems` only | warning |
| `timeline` | the findings of `vegas_preflight`, at their time in the file | blocker or warning; info outside the exported region |
| `export_receipt` | a file whose length or rate is not the exported region's | warning |
| `direction` | palette, average shot and loudness against the kit of the intention in force; `always` cases it does not name | warning; info |

`expect.max_av_end_delta_seconds` replaces both the 40 and the 100 ms limits. The ends do not locate a sync error.

One cause gives one finding: a still that is black for four fifths of its length, or a flash over black, is reported as black only. After 20 incidents of one kind, one more finding
counts the rest and names the next.

## Links to VEGAS jobs

The render receipt joins when the job is a completed render, names this path, and recorded the size and modification time the file
has now. The preflight joins when the project token, revision, renderer and template are the render's. A link that does not hold is
reported in `links` with its reason (`refused`, `unproven`, `stale`, `mismatch`) and makes the verdict `incomplete`. A matching name
proves nothing. Receipts written by a connector older than 1.4.0 have no file identity and stay `unproven`.

A truncated preflight (more than 200 findings) is `truncated`, never complete.

## Kept audits

An audit is a document of the workspace, listed in its journal and shown by `cutbridge_direction` `report`. It is never rewritten.
Concurrent callers share the workspace lock during deduplication and publication of the pages and index. Measurement runs outside this lock.
The audit keys each cached measurement by the input's SHA-256, including separate music and stems. The standalone
render check also fingerprints the render. Reading a saved audit verifies the render digest if size and time still match.
This reads the file without decoding it. A changed file leaves the original verdict in history with `current: false`.
Long ones are split into pages of at most 200,000 bytes, written before the audit that names them. A page that is missing or was
modified outside CutBridge makes the audit `incomplete` and says how many findings are lost. A file that changes while it is measured,
or before the audit is written, keeps nothing.

## From a finding to a correction

Since 1.5.0, `cutbridge_repair` reads a stored audit, says which findings it can repair and proposes one small plan for each. `cutbridge_revision_compare`
then says what changed between the two versions and what else moved. Both are described in [Editorial tools](editorial-tools.md). A repair is `keep` only
when the new export was audited: the timeline alone proves the timeline.

## Detectors

Measured on 2026-12-23 on 52 generated files: x264 and NVENC, at 29.97, 30 and 59.94 fps, with some at 60 fps, and on 400 sound
effects (1,017 s).

| Rule | Value | What decided it |
|---|---|---|
| Still | mean luma difference under 0.012 of 255 at 320 pixels wide | Encoded holds read 0 to 0.011; a static shot with grain 0.02 or more. A lone keyframe redraw inside a hold is bridged. |
| Repeated frame | under 0.03, or 4 % of the motion around it up to 0.1 | Repeats read up to 0.026 (x264), 0.08 (mpeg4); the peak of a fast fade 0.149. |
| Lower source rate | 15 % of the frames of a second repeat | Found 24 and 30 fps in 60, and 25 in 30. |
| Flash | mean luma jumps by 30 of 255 and comes back | One and two white frames found; a fade to white over 10 frames was not. |
| Click | a step of 0.1 of full scale, 6 times its neighbours | Phase breaks and hard stops found through AAC; 7 flags on the sound effects. |

Known limits:

- A zoom slower than about 0.04 of luma per frame can start with a false still (2 of the 52 files).
- In a coarse encode the first frames of a hold still settle: its edges are then a few frames off.
- A click under 0.1 of full scale, or under loud sound, is not seen. Two clips butted at the same level leave none.
- Bars thinner than 3 pixels of a picture reduced to 320 across are not seen.
- With a variable frame rate the picture checks are `unavailable`.
- Only the first audio stream is measured. A file whose first video stream is a cover picture is refused.
- Game footage with fast cuts, muzzle flashes or dropped frames gives warnings that are not faults: look at them.
- Ghosting, lip sync, intelligibility, text in the safe zones and taste are not measured. `coverage` lists them for the reviewer.

## Cost

Up to three FFmpeg passes run together, and each is cached. A cache hit still incurs file reads to check content.
The earlier ten-minute 1080p60 benchmark in `verification.md` predates the content checks.
