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
- **Cut & sync audit**:
  - `cutbridge_detect` (`kind: "scenes"`): every planned cut lands within a
    frame; zero unintended `short_shots` (1–2 frame flash frames).
  - `cutbridge_detect` (`kind: "silence"`): zero unplanned audio holes.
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
  `unknown_tokens`.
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
local clips for human review. Mark this gate incomplete.

- Generate `cutbridge_profile` (`background: true` for long edits) and
  `cutbridge_evidence` (`kind: "score"`). If you can watch video, review whole
  sequences for pacing and energy in 30–60 s segments. For a 40 s review,
  call `cutbridge_evidence` with the source `path`, `kind: "clip"`,
  `start_frame: 0`, `frames: 600`, `fps: 15` and `audio: true`. Stay within the
  source rate and 600 output frames (60 s at 10 fps, 40 s at 15 fps).
  **Omit `fps`** for a second pass around exact cuts, flashes and 1–2 frame
  hits. Sampled clips can skip them entirely.
- **Watch the rendered video** (respecting `media_transfer`) and critique it as
  a devil's advocate, citing exact burned-in frame numbers (`frame N`):
  - Which passage drags or could lose 20% of its length without losing meaning?
  - Where does a cut feel 1–3 frames early or late despite matching a beat?
  - What looks generic or over-edited?
  - Is every title, subtitle, and subject readable in motion (including after
    any RIFE interpolation)?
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
