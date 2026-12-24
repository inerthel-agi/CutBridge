# Playbook: YouTube / Vlog / Talking Head

Load alongside [ROUTER.md](../ROUTER.md), [DONE-CHECKS.md](../DONE-CHECKS.md),
and [AUDIO-AND-FX.md](../AUDIO-AND-FX.md).

## 1. Narrative spine first

- **Kill the throat-clearing**: cut channel greetings, slow intros, and throat
  clearing. Confirm the video's promise within the first 15 s and plant an
  **Open Loop** (a question or payoff teased early and answered later).
- **Human owns the story**. Plan a **story cut** with kept takes, dropped
  retakes and sequence order. In collaborative or guided mode, let the user
  adjust it before adding music, B-roll or subtitles. In autonomous mode,
  journal the choice. Never invent a story the rushes do not contain.

## 2. Discovery and speech cleanup

1. Run `cutbridge_contact_sheet`, `cutbridge_detect` (`kind: "silence"`,
   `threshold: -40`, `min_duration: 0.4`), and `cutbridge_loudness` per rush.
2. When a user-supplied whisper model is available, run `cutbridge_transcribe`
   (or use a user-supplied `.srt`). Always proofread or show the transcript to
   the user: names, numbers, and slang are routinely wrong.
3. Watch candidate takes via `cutbridge_evidence` (`kind: "clip"`,
   `audio: true`) to pick the take with the best delivery, eye contact, and
   comic or emotional timing — not just the cleanest waveform.
4. Cut dead air and retakes while keeping **80–120 ms** before and after each
   phrase so consonant attacks and natural breaths stay intact.

5. Store the transcript with `cutbridge_index` `transcript`: cuts in a plan
   can then be checked against phrases. Mark phrases that must stay as
   `mandatory` items. A pause you mean to keep belongs in the plan's `gaps` or
   in a `breathing` sequence.

## 3. Pacing and visual variety

- **Rollercoaster pacing**: cut tightly through setup and explanations, but let
  genuine reactions, jokes, and awkward pauses breathe for an extra half-second
  (apply the **Insecure Cut Test**).
- **Motivated reframing**: use subtle `vegas_set_event_motion` punch-ins
  (105–115%) on key punchlines or jump-cut bridges — only when energy or
  emphasis escalates, never randomly on every cut.
- **Pattern interrupts every 20–30 s** (or 5–10 s in fast essays): shift visual
  stimulus with relevant B-roll, graphic callouts, or framing changes that add
  new information.
- **J-cuts and L-cuts**: bridge topic transitions and B-roll overlays with
  0.15–0.5 s audio overlaps.

## 4. Sound and subtitles

- Keep dialogue on Layer 1 (`normalize: true`, then attenuate as needed), room
  tone continuous, and music on its own track ducked to about -18 dB under
  speech with `vegas_set_audio` envelopes that rise naturally in pauses and
  outros. Use a **Beat of Silence** (0.3–0.5 s) before major punchlines.
- In a plan, `ducks` lower the music under the phrases and bring it back in
  pauses. To know whether the voice is clear, export the voice and the music
  as two stems and pass them to `cutbridge_quality_check`.
- After `vegas_add_clips`, reset only video fades introduced by audio
  de-clicking. Keep intentional picture fades and transitions.
- Add burned-in subtitles with `vegas_add_subtitles` (`shift` = event start -
  event source offset, `within` = event span; re-read `vegas_get_project`
  afterward because the new top track shifts track indices).
- Inspect at least 2–3 subtitle frames with `vegas_snapshot` across both bright
  and dark shots to verify size, position, outline contrast, and reading speed.

## 5. Playbook-specific done-check

- Watch the full edit (or key 10 s `evidence clip` slices) with sound to verify
  no clipped words, no abrupt music cuts, no distracting jump-cut whiplash, and
  consistent reading comfort on every title and subtitle.
