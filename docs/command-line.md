# Command line for an agent with a shell

An agent that can run commands can work with CutBridge without an MCP connection. Run every command from the CutBridge
folder with `python -m cutbridge`. Commands that only read the catalogue need no VEGAS, no mailbox and no server.

The order below is the order an agent needs the steps in: discover, status, read, forecast, apply once, check, report.

## 1. Discover

List the tool names, optionally filtered by a word in the name or the description:

```bash
python -m cutbridge --list-tools split
```

Output: `{"tools":["vegas_batch","vegas_split_event"],"count":2}` (compact JSON, names only).

Describe one or more tools before a call. Each entry gives `runs`, `read_only`, `destructive`, `input_schema`, `units`,
`conditions` (what the validator refuses beyond the schema), `effects`, `recovery` and one `example` of the right shape (its paths under `D:\Media` are placeholders: a real call needs files that exist):

```bash
python -m cutbridge --describe vegas_split_event
```

`runs` is one of:

- `vegas_job`: queued to VEGAS. Any later process can poll it with `cutbridge_job_status`.
- `local`: the answer comes in the call.
- `local_job`: a thread of this process. It ends with the process (see section 6). Three tools with a `background` argument
  (`cutbridge_check_render`, `cutbridge_profile`, `cutbridge_quality_check`) are `local` in the call and `local_job` with `background: true`.
- `session`: only through the MCP connection (`cutbridge_report_session`). The command line refuses it.

A batch step has a `batch_step` field: the same arguments as a step of `vegas_batch`, without guards. `vegas_batch` describes the
references (`$S.N`), the producers, the dry run and apply sequence, and the limits: 1 to 64 steps, and a request file of at most 262144 bytes.

An unknown name exits 1, prints the closest names on stderr and prints nothing on stdout.

## 2. Status

```bash
python -m cutbridge --status
```

Exit 0 when VEGAS is `ready`, `busy` or `rendering`. Exit 2 otherwise (`disconnected`, `uncertain`, `interrupted`,
`awaiting_approval`). If the state is `disconnected`, ask the user to open Tools > Extensions > CutBridge in VEGAS.

## 3. Read the project

Sections 3 to 6 need a connected VEGAS and the media they name; the quality check (section 7) works with VEGAS closed. The file names are examples. Put the arguments in a file when the shell would change the quotes. PowerShell 5.1 removes inner double quotes from
`--arguments`; write the JSON to a UTF-8 file instead (a byte order mark is accepted):

```powershell
Set-Content -Encoding UTF8 read.json '{"offset": 0, "limit": 100}'
python -m cutbridge --call vegas_get_project --arguments-file read.json --summary
```

In bash the same call works with `--arguments '{"offset": 0, "limit": 100}'`.

`--summary` prints a compact reply (section 7). Without events, a page, a track filter or a time window, `vegas_get_project`
asks VEGAS for the track summary only. Keep the `project_token` and `revision` of this read: every edit needs them.

## 4. Forecast an edit

Write the steps and the guards to `batch.json`. A dry run changes nothing and returns a `preview_id`:

```json
{"steps": [{"action": "split_event", "event_id": "5", "position": 2.5}, {"action": "delete_event", "event_id": "$0.0"}],
 "dry_run": true, "project_token": "<project_token from the read>", "expected_revision": "<revision from the read>"}
```

```powershell
python -m cutbridge --call vegas_batch --arguments-file batch.json --summary
```

Read `verdict` (`ready`, `partial` or `blocked`), every step that is not `ready` (its `reason` and `unverified` list),
`issues`, and `blocked_step`. A `ready` verdict is a forecast, not an approval.

## 5. Apply once

Apply the same steps with the dry run's `preview_id`, and without `dry_run`. Send it once and wait:

```json
{"steps": [...same steps...], "project_token": "<same>", "expected_revision": "<same>", "preview_id": "<from the dry run>"}
```

```powershell
python -m cutbridge --call vegas_batch --arguments-file apply.json --wait --timeout 120
```

Exit 0 when completed. The reply keeps `job_id`, `warnings`, `step_notes`, `cues` and `duck` from the receipt, and `revision_before`,
`revision_after`, `failed_step` and `rollback` from VEGAS. A failed batch was undone by VEGAS: read the project again and
never replay the batch. A changed step, file, project or revision is refused before anything is queued.

## 6. Check the render

```powershell
python -m cutbridge --call vegas_render --arguments-file render.json --wait --return-on-approval
python -m cutbridge --call cutbridge_check_render --arguments-file check.json --wait
```

Clean only when `ok` is true and no black interval lies outside `expect.allowed_black`.

`--return-on-approval` returns at once when the render is held for the user (exit 2, with `result.awaiting_approval` true).
Without it, the wait continues and the approval note is printed once on stderr. Tell the user to press Export in the CutBridge
panel. Never submit a refused render again unchanged.

## 7. Report

The quality check gives a verdict (`pass`, `review`, `fail` or `incomplete`), its coverage, and its findings. Page a stored audit
with `offset`; do not run the check again to read the next page:

```powershell
python -m cutbridge --call cutbridge_quality_check --arguments-file quality.json --wait --summary
```

A `pass` is technical only; it is not an approval. The exit code says that the check ran, not what it found: it is 0 for a
`fail` or an `incomplete` too. Read `verdict`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. With `--wait`: the job completed. A quality check or a render check exits 0 whatever it found. |
| 1 | Failed: a refused call, a failed job, or a local error. |
| 2 | Not ready or not finished: `--status` not ready; `--wait` still pending or running, held for approval, interrupted or timed out. Also argparse usage errors. |
| 3 | Python older than 3.10. |

## Job states and who owns a job

| State | Meaning |
|---|---|
| `pending` | Queued, not yet claimed by VEGAS. Not done. |
| `running` | Claimed by VEGAS, or running in a thread of the process that started it. Not done. |
| `awaiting_approval` | In `result`: a render waits for the user's Export or Refuse. Not done. |
| `completed` | Finished and stored. |
| `failed` | Finished with an error, or lost: an owner that stopped is reported failed after the job's expiry. Never replayed. |
| `connector_state: interrupted` | VEGAS or the extension stopped without cleanup. Stop polling and ask the user to restart VEGAS. |

A sent request is never presented as done. A timeout does not cancel a job: poll it again. If the reply cannot be read while
waiting, the command prints the receipt with `wait_error` and exits 2: the job_id is kept, and the job is not done.

VEGAS jobs belong to VEGAS. Any later process can read them.

Local jobs (`cutbridge_download_asset`, `cutbridge_interpolate`, `cutbridge_fx_bake`, and background checks, profiles and
quality audits) are threads of the process that started them. Without `--wait`, the command prints the receipt at once and
stays alive until the job ends; it says so on stderr. Do not stop that process: the job is lost with it.

## Resume from another process

Any process can read a job by its `job_id`:

```powershell
Set-Content -Encoding UTF8 poll.json '{"job_id": "<job_id>", "wait_seconds": 20}'
python -m cutbridge --call cutbridge_job_status --arguments-file poll.json --wait --timeout 120
```

With `--wait` the command polls until the job ends, is held, is interrupted or the timeout passes. It never submits the job again.

## Editorial tools

The [editorial tools](editorial-tools.md) take one envelope: `action`, `workspace`, `request`. Describe one action instead of the whole tool:

```bash
python -m cutbridge --describe cutbridge_edit_plan.apply
```

Everything up to the forecast works with VEGAS closed. The workspace lies beside the edit, never inside the CutBridge folder.

## Continue in another session

Nothing is kept in the memory of a process: another terminal, another client or another model reads the same workspace.

First session, any client. Each reply gives the id that the next call needs:

```powershell
$ws = 'D:\\Edits\\trailer\\direction'
Set-Content -Encoding UTF8 a.json "{`"action`": `"init`", `"workspace`": `"$ws`"}"
python -m cutbridge --call cutbridge_direction --arguments-file a.json
Set-Content -Encoding UTF8 a.json "{`"action`": `"draft`", `"workspace`": `"$ws`", `"request`": {`"text`": `"A 45-second trailer in 16:9.`", `"genre`": `"trailer`"}}"
python -m cutbridge --call cutbridge_brief --arguments-file a.json
```

Send the `draft` of that reply back with `action: store` and `request: {"document": ...}`, then `action: seal` with the id it returns.

Second session, with no transcript of the first:

```powershell
$ws = 'D:\\Edits\\trailer\\direction'
Set-Content -Encoding UTF8 b.json "{`"action`": `"handoff`", `"workspace`": `"$ws`"}"
python -m cutbridge --call cutbridge_project_context --arguments-file b.json
Set-Content -Encoding UTF8 b.json "{`"action`": `"live`", `"workspace`": `"$ws`"}"
python -m cutbridge --call cutbridge_project_context --arguments-file b.json --wait
```

`handoff` and `summary` read the workspace only. `live` sends one read to VEGAS and says whether the recorded edit can continue. After a restart of
VEGAS it answers `changed_session`: read the project again, and never use the old event ids. A job that was running keeps its `job_id`: poll it, or use
`reconcile` for a plan. For a long list, repeat the call with the `cursor` of the reply.

## Compact replies: --summary

`--summary` (with `--call`) prints a compact JSON reply on one line. For the reference sizes it stays under 4 KiB. It is available for:
`vegas_get_project`, `vegas_batch` (dry run and applied), every single edit tool, `vegas_preflight`, `vegas_render`,
`cutbridge_check_render`, `cutbridge_quality_check`, `cutbridge_status`, `cutbridge_job_status`, `cutbridge_profile`, and the editorial tools.

It keeps the ids, `state`, `connector_state`, `error`, `detail`, approval, guards and revisions, rollback and `failed_step`, the
preview verdict, `preview_id`, `blocked_step`, every reason and unverified aspect, issue totals, durations, counts,
pagination and what was not measured. It keeps up to 20 blockers; the rest are counted in `omitted`. Long lists keep their
first entries and an exact total. The field `omitted` says what was left out and which call reads it. A failed job keeps its
error. A job reply of an unknown shape is returned whole with a note. Reasons are never cut, so a dry run in which most steps
need a long reason can exceed 4 KiB. To retrieve a job's full result, call `cutbridge_job_status` with its existing
`job_id` and omit `--summary`. Never submit an edit or render again to obtain missing details.

Any other tool with `--summary` is refused before it runs. Exit codes do not change.

## A client that is still connected

The command line does not change the MCP server. A client that is connected keeps the tool catalogue it loaded at
start-up. After a change to CutBridge, restart the client's CutBridge connection to load it. An agent with a shell does not need
the MCP connection for the commands above.

## Measured sizes and times

1.5.0, on the development machine with Python 3.14: bytes of the final sources; times are medians of repeated cold processes on 2026-12-23. No token
count is claimed.

| Item | Bytes | Time (median) |
|---|---|---|
| `--list-tools` (all 78 names) | 1 710 | 119 ms |
| `--list-tools split` | 57 | not timed apart |
| `--describe vegas_batch` | 3 578 | 124 ms |
| `--describe` of `vegas_get_project`, `vegas_batch`, `vegas_preflight`, `cutbridge_quality_check` and `cutbridge_job_status` | 13 293 | not timed apart |
| `--describe cutbridge_edit_plan`, then `.apply` alone | 2 981, 1 594 | not timed apart |
| `--status` | 1 100 to 3 000 | 134 ms |
| `tools/list` over MCP, 78 tools | 78 624 | not timed apart |

The MCP list gives a few large nested fields in a short form that names where the full one is. `--describe` prints them in full, and both ways of calling
use the same validator.
