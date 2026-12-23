# Done-Checks

Apply all four gates before reporting a full edit as finished. For an
inspection or a targeted change, check the requested scope. If a required
check is blocked, report what passed and what remains unverified. Stopping
work does not make an incomplete review pass.

## Gate 1 — Technical conformity (zero tolerance)

Record failures as `evaluation` findings with `register: "technical"`.

- **Pre-render**: run `vegas_preflight` with the chosen `renderer` and
  `template`. Fix all reported problems (black gaps, `Multiply` track gaps,
  offline media, events past source end, Track Motion mismatched to template
  size). Review every warning (possible frame blending, unreadable velocity
  ramps, transitions over black, stale pan/crop boxes).
  For `blended_frames`, check the inherited project setting or inspect a
  short render at the delivery cadence. Record ghosting as confirmed only
  when observed. Leave the event unchanged on the warning alone.
- **Render verification**: run `cutbridge_check_render` (`background: true` for
  long renders) with explicit `expect`:
  - `lufs_min` / `lufs_max` around target (typically -14 LUFS for web),
  - `true_peak_max` (typically -1 dBTP),
  - planned hard `cuts`,
  - `frames` checks (`min_luma` where a shot must not be dark),
  - `allowed_black` covering only planned fades or cards (use `[]` for none).
  Call a render clean only when `ok` is `true` and `unexpected_black` is empty.
- **Audit**: run `cutbridge_quality_check` with the same `expect`, the `workspace`, the
  `preflight_job_id` and the `render_job_id`. Declare what is meant in `intent`
  rather than explaining a warning away. Fix every blocker, look at every
  warning, and name each check of `coverage` that was not made. `fail` and
  `incomplete` do not pass this gate. `pass` covers this gate only: gates 2 to
  4 and the `human_required` checks stay open.
- **Cut & sync audit**:
  - `cutbridge_detect` (`kind: "scenes"`): every planned cut lands within a
    frame; zero unintended `short_shots` (1–2 frame flash frames).
  - `cutbridge_evidence` (`kind: "cuts"`, with `music`): read `luma`, `step` and
    `beat_offset_ms` at the cuts that matter.
  - `cutbridge_evidence` (`kind: "scopes"`): for shots meant to match, compare
    the frames on each side of the cut.
  - `cutbridge_detect` (`kind: "silence"`): zero unplanned audio holes.
  - If sound should reach the last frame, pass `expect.max_av_end_delta_seconds`
    with the allowed difference in seconds to require measurable endpoints.
    A negative `av_end_delta_seconds` means audio ends early. Check a known
    sync cue too, since matching endpoints alone cannot prove sync.
    See [audio endpoint recovery](AUDIO-AND-FX.md#audio-endpoint-recovery).
  - `cutbridge_compare`: verify key moments (first frame of major shots, kills,
    titles) match their planned source frame (`offset` within 1 frame, `weak`
    false where applicable).
- **Shader checks** (for any baked GLSL effect): `exposure` warning addressed,
  `checks.edges` flags reviewed against the source (intentional vignette
  shading can trigger them), no unintended black borders, `checks.outside_window`
  clean, and `roi` SSIM acceptable on protected regions (faces, crosshairs,
  titles, HUD).

## Gate 2 — Art-direction coherence

Record gaps as `evaluation` findings with `register: "coherence"`.

- Run `cutbridge_direction` with `action: "verify"`. Check `ok` for journal
  integrity, then reconcile `coherence.bindings` with the proposals and
  changes actually applied. An empty list covers no changes. Check for
  missing proposals, missing `applied` entries, `binding_unreadable` and
  `unknown_tokens`. In `coherence.cases`, a `missing` or `not_named` case means
  a value is presented as the user's without their words: ask, or declare it
  as yours.
- Require `status: "verified"` for each recorded change and check
  `chain_differs` even on verified bakes. Investigate `key_mismatch` and
  `mismatch`. For `receipt_missing`, `receipt_unreadable`, `unverifiable`,
  `unreadable` or `not_checked`, recover independent evidence or report the gap. Never
  replay a mutation to recreate a missing reply.
- Check the assembled edit against the sealed `intention`:
  - Does it hold the declared `stance`?
  - Are Tier 1 effects confined to Tier 1 moments (`hierarchy`, 80/20 economy)?
  - Were all `renunciations` respected?
  - If the direction changed during editing, record it honestly via `amend`
    rather than hiding the drift.

## Gate 3 — Native video critique and blind review

Follow the [media permissions](ROUTER.md#media-permissions) for every viewing
and handoff. If consent or playback is unavailable, complete the permitted
checks, list which sequences or audio remain unreviewed and provide the
local clips for human review: `cutbridge_direction` `report` puts them on one
page with the documents. Mark this gate incomplete.

- Generate `cutbridge_profile` (`background: true` for long edits) and
  `cutbridge_evidence` (`kind: "score"`). If you can watch video, review whole
  sequences for pacing and energy in 30–60 s segments. For a 40 s review,
  call `cutbridge_evidence` with the source `path`, `kind: "clip"`,
  `start_frame: 0`, `frames: 600`, `fps: 15` and `audio: true`. Stay within the
  source rate and 600 output frames (60 s at 10 fps, 40 s at 15 fps).
- **Watch each key sequence of the render twice** at normal speed. Watch
  muted first. Follow the story and eye-trace across each cut. Check where
  attention lands and whether subjects, titles and subtitles stay readable
  in motion, including after interpolation. Then replay with sound. Check
  impact timing, whether J-cuts anticipate the right action, where L-cuts
  trail off and whether music or effects mask a word. Flag any pass you
  could not perform.
- **Before approving the edit, write a chronological watch log** that another
  viewer can check against the render. Identify the version and pass. Use
  `[frames A–B]` from the burned-in numbers for each observation. Describe
  what changed on screen or in sound, its effect on the viewer and the exact
  defect or doubt to test. Generic praise cannot pass this gate. If a concern
  does not hold up, record what you checked and what ruled it out. Never
  invent a defect. Consider where a passage could lose 20% without losing
  meaning, an effect distracts or a cut feels 1–3 frames late despite landing
  on the beat. A watch log might include these two entries.
  - `[frames 410–425] Muted` — My eye follows the hand right. The name
    appears left at 420 and disappears at 425 before I finish reading it.
  - `[frames 420–438] Sound on` — The incoming voice starts at 420. The
    outgoing applause covers the first syllable. Try ending the L-cut earlier.
- **Recheck the doubt.** Use `beside: {path, start_frame}` on a clip to
  compare A/B sketches or a before/after render from matching actions. Cite
  each side's numbers. Only the left plays sound, so audition each mix separately.
  For a cut, flash or 1–2 frame hit, put the suspect version on the left,
  **omit `fps`** and use `speed: 0.25` or `0.5` with audio off. Sampled clips
  can skip the hit entirely. Replay at normal speed with sound to judge sync
  and record whether the fix worked.
- **Blind review**. Use `evaluator.blind: true` only for an independent
  evaluator isolated from the editor's chat and reasoning. Share only the
  brief, sealed intention and permitted evidence files. Another model needs
  `external_allowed` or explicit consent for that transfer. If no such review
  is available, record the editor's own review with `evaluator.blind: false`
  and disclose that no blind pass took place.
- Store critiques in `evaluation.appraisals` as words with attribution.
  Journal remaining concerns as `entry` objects with `kind: "doubt"` and
  `text`. Rank up to three in the delivery summary. The `doubts` field belongs
  to the intention.

## Gate 4 — Safety, stop rules, and memory

- **Stop** when:
  - zero technical integrity errors remain and intent gaps are resolved or
    declared,
  - two consecutive iterations produce no visible gain in A/B comparison,
  - the `brief.budget` is spent, or
  - a blocking failure or `interrupted` connector occurs (never replay).
- **Always leave human gates intact**: export approval in the CutBridge panel
  (`export_mode: approval`), file overwrite (`overwrite: true`), discarding
  unsaved VEGAS changes, and any media transfer beyond `media_transfer`.
- **Gardener close-out**. Use `cutbridge_memory` only for actual feedback.
  Replace the placeholder with the user's exact words. Keep `this_video`
  unless the user explicitly extends the feedback to `similar_context`
  or `always`. Never invent approvals.

```json
{"action":"add","case":{"cutbridge_doc":{"type":"case","version":1},"user_words":"<verbatim feedback>","applies_to":"this_video"}}
```
