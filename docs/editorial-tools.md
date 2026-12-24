# Editorial tools

Since 1.5.0. Fifteen tools help an agent decide what an edit should be, keep a record of why, and turn it into guarded edits. They
sit on top of the 1.4 tools and change nothing in them: VEGAS is still edited only through a validated batch, one job at a time.

This page says what each tool is for, what it refuses and what it does not know. The exact fields come from the program:

```bash
python -m cutbridge --describe cutbridge_brief          # every action of a tool, in one sentence each
python -m cutbridge --describe cutbridge_brief.draft    # the full fields of one action
```

## One envelope

Every tool takes the same arguments:

| Field | Meaning |
|---|---|
| `action` | What to do. `help` lists the actions; `{"action": "help", "request": {"action": "draft"}}` gives the fields of one |
| `workspace` | Absolute path of a direction workspace (`cutbridge_direction` with `action: init` creates one). Eight actions work without one: `cutbridge_brief` `draft`; `cutbridge_search` `parse`; `cutbridge_music_map` `align`, `ramp`, `mix` and `measure`; `cutbridge_protect` `status` and `impact` |
| `request` | The fields of the action. A field that is unknown is refused with its name before anything runs |
| `cursor`, `limit` | The next page of a long list. A cursor belongs to one query and one state of the data: after a change it is refused, and you read again |

Each action has one access class, shown by `--describe`:

| Access | What it can do |
|---|---|
| `read` | Reads documents and derived data. Changes nothing |
| `store` | Writes an immutable document or a journal entry in the workspace |
| `index` | Reads media with FFmpeg and writes the local index or the media cache. Often a background job: poll it with `cutbridge_job_status` |
| `file` | Writes a local file you named (a sketch, a review page) |
| `vegas_read` | One read or dry run in VEGAS. No edit |
| `vegas_guard` | Tells the connector which ranges are protected. No edit |
| `vegas_edit` | Sends one batch, once, after a matching preview and an authorization |

Only two actions edit the timeline: `cutbridge_edit_plan` `apply` and `cutbridge_repair` `apply`. None of them exports, saves a
project, overwrites a file or sends media to a model.

## Words that mean something exact

- **Measured** came from the file with FFmpeg. **Inferred** was computed from measures. **Agent** is what a model said. A person's words
  given through an agent are the agent's report, and the record says so (`reported_by: agent`, or a `claim`): the program cannot check them.
- **Unknown** is never zero, never silence and never "no". A span that was not measured is counted as unknown in every reply.
- **Recorded** state is what the workspace says. **Live** state was read from VEGAS now. A plan that was applied yesterday is recorded, not live.
- **Forecast** is the connector's calculation. It says which facts it could not check. It is not a picture of the result.
- A pass of a technical check is not a judgement of taste. No tool certifies that an edit is good, that a rhythm works or that a
  title is pretty: those stay `human_review`.

## The shortest complete path

The same order works for a trailer, a vertical short or a vlog. Skip a step that the request does not need: for one small change on an
existing timeline, use `vegas_batch` directly.

1. **Read the request.** `cutbridge_brief` `draft`, then `store`, then `questions`. Ask only the questions it returns; `seal` when the
   person agreed. A clause it could not read is listed in `not_read`: read those yourself.
2. **Know the footage.** `cutbridge_index` `scan`, then `analyze`. Then `coverage`: an uncovered span is not an empty span.
3. **Find the moments.** `cutbridge_highlights` `rank` and `shortlist`, or `cutbridge_search` `query` for something named. Look at what
   `cutbridge_index` `review_plan` proposes before you describe a picture you have not seen.
4. **Order them.** `cutbridge_story` `arrange`, then `critique`, then `store`. For music, `cutbridge_music_map` `analyze` first.
5. **Write the plan.** `cutbridge_edit_plan` `store` (from the story, or your own plan), then `compile`.
6. **Forecast and apply, unit by unit.** `preview`, show the person what it says, then `apply` with their authorization. If the reply
   says `submitted`, use `reconcile`. Never send a unit twice.
7. **Protect what must not move.** `cutbridge_protect` `declare` and `bind` before the changes that follow.
8. **Export and check** with the 1.4 tools: `vegas_preflight`, `vegas_render`, `cutbridge_quality_check`.
9. **Correct.** `cutbridge_repair` `classify`, `propose`, `preview`, `apply`, `verify`. It stops by itself when it no longer improves anything.
10. **Hand over.** `cutbridge_project_context` `handoff`, for another model or another day.

A first call, in PowerShell:

```powershell
Set-Content -Encoding UTF8 init.json '{"action": "init", "workspace": "D:\\Edits\\trailer\\direction"}'
python -m cutbridge --call cutbridge_direction --arguments-file init.json
Set-Content -Encoding UTF8 draft.json '{"action": "draft", "workspace": "D:\\Edits\\trailer\\direction", "request": {"text": "A 45-second cinematic trailer in 16:9. Keep the opening shot untouched.", "genre": "trailer"}}'
python -m cutbridge --call cutbridge_brief --arguments-file draft.json
```

`init` creates the last folder; the one above it must exist.

## `cutbridge_project_context`

Resume an edit without the conversation that made it.

| Action | Access | What it does |
|---|---|---|
| `summary` | read | Digest of the workspace: brief, intention, budget, counts, sources, plans, protections, audit, urgent issues and the next eligible step. Recorded state only. |
| `editorial` | read | The creative state: brief with its open questions, intention, gates, story, selection, music map, variants, references, reframe and memory applied to it. |
| `technical` | read | The edit state: journal health, sources and index, plans with units and staleness, executions, protection, last audit, repairs and revision. |
| `pending` | read | Pending human decisions, unresolved jobs and urgent issues, with the next eligible step. |
| `full` | read | Every document and journal entry, one row each, paged: id, type, label and state, for offline reading by id. |
| `live` | vegas_read | Compare the recorded state with one guarded read of the open project: session, revision, track order, or verified continuation. |
| `jobs` | read | Every execution the workspace knows, and the held or interrupted jobs the connector reports: recorded state, or the live state with poll true. |
| `handoff` | read | A portable, redacted digest for another model: ids, decisions, next step. No paths, credentials, conversations, media or permissions. |
| `next` | read | The next eligible step, computed from unmet prerequisites, unresolved jobs, stale inputs, budget, protections and human decisions. Sends nothing. |
| `answers` | store | Record the review panel's accepted answers once and route each to its owner; refuse the others with the reason. |

Start here in a new session. `summary` needs no VEGAS and writes nothing; `live` adds one guarded read of the open project and answers
`verified_continuation`, `changed_revision`, `changed_tracks`, `changed_session`, `unrecorded` or `disconnected`. A project that was closed and opened again has new event ids: the
recorded ones are never used on it, even when the path is the same.

`next` gives one step, computed from facts: a damaged journal first, then a held export, an unresolved job, a stale input, an open
decision, and only then new work. It is advice. It sends nothing.

`handoff` is made for another model. It holds ids, decisions, requirements and the next step. It leaves out paths, credentials,
conversations, media and permissions; the receiver has its own media transfer setting.

## `cutbridge_brief`

Turn a request into requirements, and know what is still open.

| Action | Access | What it does |
|---|---|---|
| `draft` | read | Turn text into a brief draft: durations, formats, genre, must and avoid statements with spans; unknowns for the rest. Stores nothing. |
| `store` | store | Validate a brief version 2 against its rules and the workspace, then store it as an immutable document. |
| `ledger` | read | Merge the brief, answers, resolved memory and media permission into entries by tier; conflicts between mandatory statements stay open. |
| `questions` | read | List the open questions that change selection, timing, rights or irreversible work, with consequences and non-authorizing defaults. |
| `gates` | read | Whether the agent may proceed on a decision under the brief's mode; export, overwrite, transfer and protected changes always need the person. |
| `budget` | read | Used and remaining directions, sketches, iterations, alternatives and unsolicited work, counted by stable id. |
| `spend` | store | Count one actual use of a budget kind once per ref; refused when the declared limit is reached. |
| `seal` | store | Seal the newest brief after its ledger has no conflicts: a summary, open questions and the ledger digest are recorded. |
| `amend` | store | Write a new brief version that supersedes a sealed one; lists the changed topics and the documents that became stale. |

`draft` reads French and English. It separates what was asked (with the words it came from), what is assumed, what is unknown and what it
could not read. It never fills an unknown with a value of its own.

A sealed brief is never rewritten. `amend` stores a new version that names what became stale, and the old one stays readable.

The brief carries the working mode of 1.4 (`guided`, `collaborative`, `autonomous`). `gates` says what each mode lets the agent do. Export,
overwrite, media transfer and protected ranges always need the person, in every mode. Silence is never a yes.

Budgets count directions, sketches, iterations, alternatives and unsolicited work by a stable id, so a resumed session cannot count one
twice or start again from zero. An amended brief that names no budget keeps the one it replaces. When a limit is used up, new optional work is
refused and reviewing stays open. When a journal entry is missing, the limit is unknown: spending is refused until `cutbridge_direction` `verify`.

## `cutbridge_index`

Measure the footage once, and remember it.

| Action | Access | What it does |
|---|---|---|
| `scan` | index | Index the media under folders: content identity per file, aliases, missing and changed files. Reads sources only. |
| `analyze` | index | Measure stream clocks, then picture and sound units, resuming only the units that are missing. Hashes each file before reuse. |
| `status` | read | Index state: sources by status, units, observations, bytes by kind. With job_id: that scan or analysis job's stage, units and cancelled or finished. |
| `cancel` | index | Ask a running scan or analysis to stop after its current unit. |
| `sources` | read | Indexed sources with status (unverified: a stat match not hashed since the scan), path, aliases and clock. |
| `coverage` | read | Coverage per source and level: covered, missing and failed spans. |
| `recheck` | index | Measure again only the units near changed spans of a current source; labels its coverage and lists what is not recomputed. Empty changes means the whole file. Stored units they touch are dropped. |
| `review_plan` | read | Spans that deserve a contact sheet, clip or frame, with the budget spent and the spans left unseen. Proposes only. |
| `observe` | store | Store what an observer saw in time-bounded spans as annotations. A span is viewed only when named evidence covers it. |
| `evidence` | store | Record a sheet, clip or frame file made by an evidence tool as a document, and return the id observe accepts as viewed evidence. |
| `transcript` | store | Import timed cues (an SRT file or cues) or transcribe with a model file you supply. No model is downloaded. |
| `costs` | read | Durations per phase, decoded seconds, bytes hashed, cache hits and FFmpeg commands of recent runs. |
| `purge` | index | Delete derived unit measures and observations of missing or changed sources. Needs confirm true. |
| `rebuild` | index | Quarantine the index file and restore annotations from their documents. Sources need a new scan. |

The index is one SQLite file in the workspace. It is derived data: `rebuild` makes it again, and your notes are kept as documents. Sources
are opened for reading only. Network paths, links and junctions are refused.

A file is known by its SHA-256. `scan` does not read again a file whose size, date and file id did not change: it lists it as `unverified`
until `analyze` reads its bytes. A file replaced under the same name, size and date is therefore found, and measured, by the next `analyze`.

`analyze` works in units and stores each one when it is complete. Stop it, close the terminal or lose power: the next run measures only the
units that are missing. A picture that cannot be decoded is an `unreadable` span, never an empty shot.

What it measures: stream clocks, shots, motion, light, contrast, saturation, palette, sound level in 5-second blocks, silences and impulses.
What it does not know: who or what is in the picture, what an object is, whether a moment is funny. Those come from an observation
(`observe`) that names the evidence it was seen on, or from a transcript.

For audio-only sources, `review_plan` leaves the visual budget untouched. Set `budget.audio` to request local
`cutbridge_audio_levels` calls. At most 50 proposals are returned and charged per request.

Register the original cached path returned by `cutbridge_extract_frame`, `cutbridge_contact_sheet` or
`cutbridge_evidence` (clip). The requested interval must lie inside the generated interval. A frame covers one frame
at the observed timestamp, a sampled sheet describes its sampling interval. A sheet cannot establish what happened
between samples. Copied files cannot establish a view, nor a file that was still growing during the extraction.
A sheet written to a named output also returns `cache_path`: register that one. Registering reads the bytes of the source once.
When viewed labels are read, the artifact's digest is checked again and the source is told apart by its size and time, so a long
recording is not read at each search. Stale observations remain as labels and lose viewed coverage.

`transcript` imports cues (an SRT, or timed cues) or runs Whisper with a model file that you give. No model is downloaded.

## `cutbridge_search`

Find spans by facts, with the reason for each hit.

| Action | Access | What it does |
|---|---|---|
| `query` | read | Find spans in the indexed sources by predicates or one sentence: scored hits with reasons, status and context; unknown spans counted. |
| `parse` | read | Turn one French or English sentence into inspectable predicates and list the words not understood. |
| `inspect` | read | Facts, coverage, observations and proposed evidence calls for one span (a hit id or source with start and end). |

A query is a list of predicates, or one sentence that `parse` turns into predicates. Words it did not understand are listed, never guessed.

A hit is `confirmed` when the measures or viewed evidence answer yes, `proxy` when only a label or a file name says so, and `unknown` when an optional
predicate was not measured there. A sentence such as "a visible crowbar" stays a proxy until an observation shows it. Spans that were not measured
are counted apart, so an empty answer over an unmeasured folder does not read as "there is none".

## `cutbridge_highlights`

Rank moments, and keep the person's choices.

| Action | Access | What it does |
|---|---|---|
| `rank` | store | Score candidate moments of the indexed sources for a recipe and store the ranking as a new selection version. |
| `shortlist` | read | Choose a duration-aware, varied set of picks: pinned moments first, misses before picks, alternates kept. |
| `inspect` | read | Show one candidate with its dimensions, reasons, flags, decisions, duplicate group and the observations behind it. |
| `decide` | store | Pin, reject, trim or note one candidate: stores a new selection version and keeps the old one. |
| `duplicates` | store | Compare candidates by sampled frames and audio envelope; group duplicates, keep replays and uncertain matches. |
| `evaluate` | read | Score the ranking against labels: precision at k, mandatory recall, duplicates, truncation and baselines. |
| `rating_sheet` | store | Blinded sheet of the picks of three systems for a person to rate; the key is stored apart. |

Four recipes weigh the same measures differently: `gaming@1`, `cinematic@1`, `vertical@1` and `vlog@1`. A score compares candidates of one
ranking. It is not a probability of success and says nothing about views.

A camera that only shakes is never ranked for its motion. The setup and the payoff of a moment are kept, and a candidate whose payoff is cut
says so. A missing measure is null with its reason, and candidates known on less than half of the weights rank after the others.

Pinned moments are never dropped and rejected ones never come back, whatever the score. Replays and slow motions are alternates only when you
state it: the tool finds duplicates, it does not infer intent. Composition changes inside a shot are not measured.

`evaluate` measures a ranking against labels that you made before ranking. `rating_sheet` prepares a blind sheet for a person; no person has
rated the shipped recipes yet.

## `cutbridge_story`

Give the moments an order, a duration and a reason.

| Action | Access | What it does |
|---|---|---|
| `outline` | read | Ordered sequences with windows, dependencies, anchors and the dangling, cyclic and contradictory items. |
| `allocate` | read | Integer frame budget per sequence: min, preferred and max, with overlaps counted once. |
| `curve` | read | Target intensity points with tolerance, measured proxies over them and the planned pauses. |
| `arrange` | read | Bounded search for the moments of each sequence, with discarded alternatives and their reasons. |
| `critique` | read | Structural findings on a stored story: slow opening, flat curve, repetition, source overuse, abrupt change, payoff and ending. |
| `store` | store | Stores the arrangement as a story document (the brief must be sealed). |

`arrange` searches a bounded number of orders. It says which moments it left out and why, and whether the search was complete. When the
wanted length cannot be filled without breaking a rule, it names the smallest set of rules that conflict; it never repeats a clip to fill time
(`fill: true` lets it add more moments, not the same one twice).

`critique` reads a stored story: slow opening, flat intensity, repetition, one source used too much, abrupt change, payoff cut, weak ending.
Each finding has a range and a reason. A pause that the brief asks for is not a defect.

## `cutbridge_music_map`

Know where the music can carry a cut.

| Action | Access | What it does |
|---|---|---|
| `analyze` | index | Measure beats, tempo changes, gaps, accents and provisional sections of one audio stream; store a music map. |
| `get` | read | Summary of a map: counts, confidence, uncovered time; its sections, segments or pins as pages. |
| `beats` | read | Beat times of a map between two file seconds, with bar positions where a downbeat is known. |
| `pin` | store | Pin a beat, downbeat, phrase, tempo region or section; stores a new map version with only the touched spans changed. |
| `label` | store | Give a section a label from the user or the agent; it outranks the provisional guess. |
| `assign` | read | Place cues on the map's grid: sections on section edges, key cuts on bars, peaks on strong accents, effects on transients, fine edits on subdivisions. |
| `align` | read | Start of a clip that puts a source moment on a target second, snapped to the frame, with the residual and alternatives. |
| `ramp` | read | Velocity points for a speed ramp that keeps the action's source moment on its time; source use and sound treatment. |
| `mix` | read | Map speech through the kept ranges to a ducking request of the music track, its plan frames, and every span it touches. |
| `measure` | index | After an export: offset of audio impulses from planned anchors, constant delay against drift; never certifies lip sync. |

A map holds segments of constant tempo, gaps where there is no stable pulse, accents and provisional sections. Half and double tempo are kept as
alternatives. When nothing marks the bar, the segment says so in `bars_unknown` and gives no downbeat: `beats_per_bar` is then a default, not a
measure. Pin a downbeat to fix it. A pin moves only the region it belongs to.

`align` returns the frame where a clip must start so that its action falls on a time, with the rest in milliseconds.
The source in point is included. The source end and the end consumed by the given frame count and speed are excluded.
`ramp` returns velocity
points for `vegas_set_event_velocity`; VEGAS changes the picture only, so the reply says what must happen to the sound.

`measure` reads an exported file and gives the offset of each impulse from its planned time, and separates a constant delay from a drift. It
measures impulses. It does not certify lip sync.

## `cutbridge_edit_plan`

The edit as a document, applied in guarded pieces.

| Action | Access | What it does |
|---|---|---|
| `store` | store | Stores a valid plan (or drafts one from a story with title, width and height). Refuses problems; never guesses a size. |
| `validate` | read | Checks a stored plan: problems, unknown facts, source identity on disk and stale inputs. Changes nothing. |
| `compile` | read | Compiles a stored plan into guarded vegas_batch units, with the steps of one unit on request. Sends nothing to VEGAS. |
| `preview` | vegas_read | Forecasts one unit with a dry run of vegas_batch (no edit) and stores the preview. Its result names a preview_id for apply. |
| `apply` | vegas_edit | Submits one unit once, after its preview and an explicit authorization, then reads it back. The only action that edits VEGAS. |
| `reconcile` | vegas_read | Polls the job of an unfinished execution and records its end and readback. Never resubmits. |
| `status` | read | Lists the units of a stored plan with their states and the next safe step. Reads only the workspace. |

A plan is written in frames of the project rate, with exact fractions for source times. It holds sources, tracks, items, transitions, fades,
titles, ducking, markers and declared gaps. `store` refuses a plan with an unexplained hole, a clip that reads past its source, two clips that
overlap without fades, or a source that changed on disk.

Named inputs must resolve to current documents of the expected type in the same workspace. A named index generation
must still match. Preview and apply read the bytes of the sources with a recorded SHA-256, the smallest first and up to 1 GiB in
all. Larger ones, and sources without a digest, are checked by size and time. Every declared protection must name an intact active rule or a fully enforced
policy of this workspace. Changing the binding invalidates its preview even when the timeline stays identical.

`compile` cuts the plan into units of at most 64 steps and 256 KiB. Each unit is one VEGAS job and one undo entry. `preview` is a dry run
inside VEGAS: it names what the unit touches, what it could not check and what blocks it. `apply` takes the plan `id`, the `unit`, the
`preview_id`, the project token and revision that the preview returned, and an `authorization`:

```json
{"by": "user", "text": "Yes, apply the first part.", "partial_ok": true}
```

`partial_ok` says the person accepts that a plan of several units is applied one unit after the other. An agent never writes this for a
person who did not say it. A unit is sent once. When VEGAS cannot answer (it is building the peaks of a long file), the unit stays
`submitted`: `reconcile` reads the end of the job, and never sends it again.

Every following unit goes on from the project session and the revision the preceding unit left. Saving, also under another name,
changes neither. After an edit made in between, look at the timeline: when the rest of the plan still fits, `preview` takes the
present revision as `after_change`. A project opened again gives its events new ids: store a new plan for what remains.
If the receipt and readback disagree about the project or revision, the outcome is `unknown`. Never replay it.

What the plan does not check: native effects, and the effect on timing of a change it hands to VEGAS as a raw step. Those are listed under
`unknown`.

## `cutbridge_reframe`

Moving crops for another format.

| Action | Access | What it does |
|---|---|---|
| `inspect` | read | Read a proposal: each shot's status, reason, coverage loss, movement and key count; one shot in full with shot. |
| `propose` | index | Crop path per shot for one output format, with keys inside VEGAS limits; stores a reframe proposal. |
| `alternatives` | store | Choose one offered alternative for one unsolved shot; supersedes the proposal. |
| `compile` | store | Write crop keys into a forked edit plan for its clip items; the plan is never overwritten. |
| `formats` | store | Fork an edit plan per delivery format with its own size; the parent is untouched. |
| `verify` | index | Project the proposal's windows onto a render: size, safe area and subject bounds; with plan, the declared subjects' pixels at cuts and sampled frames. Readability stays for a person. |

`propose` looks for a crop path that keeps the regions you declared, in 9:16, 1:1, 4:5, 16:9 or 2.39:1. A shot that cannot keep a required
region is `unsolved`, with what conflicts and what can be done (a wider fit with bars, another shot). It never cuts a required region to
make a shot fit. You give the regions, or a tracking file: the tool does not recognise subjects.
A required region is also kept out of the outer 5 % of the picture when the shot allows it, and a region of kind `crosshair` near the middle.

`formats` makes one plan per delivery, each with its own size; the original plan and its project are not touched. Save each one as its own
project. `verify` compares declared bounds with the exported pixels at the cuts and at sampled frames. Whether a text is readable on a phone
stays for a person.

## `cutbridge_variants`

Two or more honest versions, one decision.

| Action | Access | What it does |
|---|---|---|
| `directions` | read | The four creative directions: how each differs, what may vary, what must be kept, and which the budget leaves room for. |
| `fork` | store | A child version of a plan under one direction's fade pattern, with its parent named; the parent is unchanged. |
| `generate` | store | Structural alternatives from a plan's story: the story search re-run with each direction's windows, constraints and fades. count caps how many are made; the directions not made are listed with the reason. |
| `trim` | store | A changed copy of one branch: items shortened or dropped by id, later items moved up. It replaces that branch; parent and siblings are unchanged. |
| `sketch` | file | A local rhythm mockup of a variant: picture clips at low resolution, no audio, no effects. Never a render. |
| `review` | file | A local page with two sketches as Excerpt A and Excerpt B, in a balanced hidden order, with neutral labels. |
| `reveal` | store | Records which variant was A and which was B, after the review, with the reviewer's answer in their words. |
| `compare` | read | Footage, pace, peaks, sync, effect density, delivery faults and budget of variants, with hard compliance apart from preference. |
| `adopt` | store | Records the user's one decision on a variant (adopt with its sequences, or abandon) in the user's words; changes no plan. |
| `combine` | store | A new child plan from sequences of several variants, contiguous, with music phase checked; it needs a preview and an audit. |
| `excerpt` | store | The exact vegas_render request for the first seconds of a variant: described and stored, never submitted. |
| `refuse` | store | Records the user's refusal of an excerpt, in the user's words. Starts nothing. |
| `list` | read | Shortlist of variants by id: lineage, sketch status, compliance, decision, reviews, excerpts, unresolved choices, and the budget. Reads only; pages resume by cursor. |

Four directions: `cinematic`, `dynamic`, `narrative` and `experimental`. A variant must differ in its structure or its rhythm. A copy, a new name
or a colour change alone is refused, before anything is spent when it can be seen from the request, otherwise after the story search.

A `sketch` is a small silent video that shows the cuts. It is not a render. `review` writes a local page with Excerpt A and Excerpt B in a
hidden, balanced order; `reveal` says which was which and stores the answer. Without an answer from a person there is no winner.

`adopt` records a decision and changes nothing. `combine` builds a new plan from several variants: it needs a new preview and a new audit
before anything is applied. Nothing is ever deleted.

## `cutbridge_reference`

Learn from a video you like, without copying it.

| Action | Access | What it does |
|---|---|---|
| `add` | store | Record a reference file: its identity (sha256), ranges, allowed use and attribution. Nothing is measured yet. |
| `measure` | index | Measure shots (motion, light, contrast, saturation, palette), cutting, sound and beats of a reference; store the analysis. |
| `compare` | index | Distributions of references (and a candidate) side by side, with sample counts and limits; no similarity grade. |
| `select` | store | Choose which traits of a reference a person or an agent carries over, each with a reason. |
| `kit` | store | Draft a style kit from selections (palette, rhythm, loudness); other traits become notes. Stored only when asked; never adopted. |
| `departures` | store | Compare a candidate with a reference or selection: distributions, meaningful differences and intentional exceptions. |
| `list` | read | Reference descriptions with status (current, changed or missing), analyses and selections, as pages. |

A reference is measured: cutting rhythm, light, contrast, saturation, palette, motion, loudness, beats. You then choose the traits to follow. A
trait without a measured value is a note, never a number. A reference that was replaced on disk gives no more traits until you select them
again.

A kit drafted here is a proposal. A departure from the reference is a difference, not a mistake.

## `cutbridge_revision_compare`

What really changed between two versions.

| Action | Access | What it does |
|---|---|---|
| `capture` | vegas_read | Read the project at one revision (every page, with the detail fields) and store it as a snapshot; a render is hashed. |
| `compare` | store | Compare two snapshots: expected, unexpected, missing and unresolved changes, with the dimensions each proves. |
| `inspect` | read | Show one change of a comparison with its evidence: matched rows, span, and measured frames or sound. |
| `files` | read | Compare two render files without snapshots: picture shifts and regions, sound delay, drift, gain and a missing end. |
| `list` | read | List the snapshot and comparison documents of this workspace. |

Take a snapshot (`capture`) before and after. `compare` pairs the events and lists what moved, was trimmed, split, replaced, or lost its
effect, and sorts it into expected (a plan asked for it), unexpected, missing and unresolved. Inside one open project the pairing uses event
ids. After a reopen it uses the file, the source range and the neighbours, and repeated clips that nothing tells apart stay ambiguous.

`identical_proven` is true only when every dimension could be read on both sides. A title is compared by the fingerprint of its
parameters: a change is reported, not its text. With two exports, `media: true` measures the picture and the sound on the changed spans.

## `cutbridge_protect`

Ranges that must not change.

| Action | Access | What it does |
|---|---|---|
| `declare` | store | Declare a protection policy: rules with a mode, frames or a plan sequence, and what each mode forbids. |
| `bind` | vegas_guard | Bind a declared policy to the open project after a fresh read. Enforced by a 1.5 connector, else advisory. |
| `status` | vegas_read | What is bound to the open project, who enforces it, and whether each range is intact now. |
| `impact` | vegas_read | What steps would reach in protected ranges: the connector's forecast when live, an estimate for a policy or a stored snapshot. |
| `exception` | vegas_guard | One use: allow exactly these steps at this revision for the named rules, with the user's words. |
| `amend` | vegas_guard | Replace the bound policy with its declared successor, or accept a changed range, with the user's words. |
| `release` | vegas_guard | Release some or all rules of the open project, with the user's words. |

Modes: `locked`, `timing_locked`, `visual_locked`, `audio_locked`, `content_locked` and `review_required`. A rule names frames, or a sequence of a plan.

With a 1.5 connector the rule is enforced inside VEGAS, on the edit itself, for every client: a step that reaches the range refuses the whole
batch, and an indirect effect counts (a ripple before it, a track volume over it). With an older connector the rule is **advisory** and
`status` says so: that connector does not say which project is open, so CutBridge refuses every edit of any project while a protection is recorded.
Do not call an advisory range locked: another client could still write to VEGAS.

An `exception` allows exactly the steps you name, on the revision you name, once, with the person's words. `release` ends a rule. An edit made by
hand in VEGAS is not blocked: `status` shows that the range is no longer intact. See [the safety model](safety-model.md).

## `cutbridge_repair`

From an audit to a small, checked correction.

| Action | Access | What it does |
|---|---|---|
| `classify` | read | Lists a stored audit's findings with their class (deterministic, contextual, creative, manual) and whether each may run. Changes nothing. |
| `propose` | store | Locates findings on a snapshot of the timeline and stores one proposal each: a typed repair plan, or a review with the reason. Music (map and measure) checks cut alignment; caption boxes with a safe zone check title position. Native titles (titles) move inside the safe zone or their window; declared effect windows (effects) are extended or shortened to a measured moment. |
| `critique` | read | Creative notes from a stored audit, each with evidence, an alternative and a trade-off. A pause or long take that the plan (breathing or build-up sequences) or the sealed brief declares is not a defect. Preferences and a reference's departures that disagree give one question. Never applied. |
| `preview` | vegas_read | Dry-runs a ready proposal in VEGAS against the live project and checks protection. Changes nothing. |
| `apply` | vegas_edit | Sends one ready repair as one VEGAS job after a matching preview and an explicit authorization. Never resent. |
| `verify` | store | Compares two snapshots: the objective, the nearby effects and the collateral changes. Recommends keep, revert or unresolved. An output claim needs render: the audit of a fresh render of the after state. |
| `status` | read | The repair run of an audit or proposal: budget, applies used, verified iterations without gain, and the stop reason. |

`classify` sorts the findings: `deterministic` ones can be repaired, `contextual` ones need a fact, `creative` ones are advice, `manual` ones are
for a person. `propose` turns the first two into typed plans on a snapshot of the timeline. Kinds: a black hole, a clip that is too short, a cut
off the beat, a missing sound cut fade, a level jump, a voice under the music, a missing transition, a title outside the safe area or on
screen too short, an effect window.

`apply` sends one repair, once. `verify` compares the timeline before and after, and recommends `keep`, `revert` or `unresolved`; a claim about
the picture or the sound of the film needs the audit of a new export. After two verified corrections without gain, or at the budget, the run
stops and says why. It never undoes an edit it did not make.

## `cutbridge_assets`

Find a sound or a texture that you may use.

| Action | Access | What it does |
|---|---|---|
| `need` | store | Describe a sound, texture, look, font or graphic need tied to an edit plan or story window, with a no-asset fallback. |
| `scan` | store | Inventory only the named folders: type by extension and content, sha256, duration, size, duplicates, renames; no download. |
| `declare` | store | Record what was supplied about a file's rights (license, contexts, source), bound to its content hash. Not clearance. |
| `match` | read | Rank the scanned files for one need by fit, tags and rights, with the reasons each is excluded. Unverified rights are not eligible. |
| `inspect` | read | Verify a file's identity now and show its rights, declarations, sidecar and decisions. |
| `decide` | store | Record a choice for a need: choose (eligible only), reject, or accept_unverified (user only). Inserts nothing. |
| `list` | read | List the needs, the scanned assets or the decisions, one page at a time. |

`need` says what is missing, where, and what to do without it. `scan` reads only the folders you name. `match` ranks the files by fit, tags and
declared rights, with the reason each other file is out. A file whose rights are not declared for this use is not eligible; only the person can
accept it, in their words.

A declaration is a statement bound to the file's content. It is not a licence check. Nothing is downloaded, bought or installed, and a font that
Windows does not have is reported, not added.

## What they cost

Measured on 1.5.0, on the development PC and on generated media ([verification](verification.md)): 500 short sources are scanned in 1.8 s and analysed in
47 s; a second run takes 2.4 s and three new files 2.6 s. Three hours of generated 720p gameplay took 7 minutes; a heavier recording takes longer. A
search answers in 0.02 s, a handoff in 0.01 s. Each new file is read in full once for its SHA-256: the speed of the disk decides.

## Files they keep

Everything is local. Documents and the journal live in the workspace; the index is `index/` in the workspace, with the sound
measures in `media.sqlite` and the picture measures in `units/`. Small derived clips and proxies are in the media cache. `python -m cutbridge --storage` lists them. `cutbridge_index` `purge` removes the measures of
sources that changed or left. Deleting `index/` loses time, not decisions; to forget the footage entirely, clear the media cache too (`--storage --clean`
removes what expired).
