# CutBridge

![CutBridge for VEGAS Pro, with an illustrated editing timeline](assets/cutbridge-banner.jpg)

CutBridge lets editors and agents inspect media, preview edits, control
VEGAS Pro 23 on Windows and audit renders. Use the command line directly
or connect an MCP client such as Codex, Claude Code or Gemini CLI.

## Requirements

- Windows with VEGAS Pro 23 installed, including `ScriptPortal.Vegas.dll`.
- Python 3.10 or later (tested on 3.14 only). The server uses the standard
  library only. A Microsoft Store `python` alias is not accepted.
- The Windows .NET Framework C# compiler at
  `%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`.
- FFmpeg and FFprobe on `PATH` for media analysis and render checks (tested
  with 8.1). Restart any connected agent client after installing FFmpeg.
- An MCP client only if you use the MCP interface.

## Install

Get the code (`git clone https://github.com/inerthel-agi/CutBridge.git`, or download the
ZIP and extract it), then open PowerShell in that folder. No package installation is required.
Windows blocks unsigned scripts by default, so each command passes
`-ExecutionPolicy Bypass` for that one process. After a ZIP download, first run
`Get-ChildItem -Recurse . | Unblock-File`.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-Vegas.ps1
```

For MCP clients, also register the server from the checkout.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Connect-Agents.ps1 -Apply
```

CutBridge is distributed as source. The installer compiles the connector on
your machine and places it in your Windows Documents folder under
`Vegas Application Extensions`. It does not change the VEGAS installation and
never copies `ScriptPortal.Vegas.dll`, which belongs to VEGAS. Close VEGAS
before updating an existing connector. It also writes `CutBridge.home` beside the
extension, pointing to this project's `work/bridge` mailbox, outside AppData.

The installer finds VEGAS through `-VegasAppPath`, then `CUTBRIDGE_VEGAS_APP`,
then the retail folder, then your Steam libraries. For another location:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-Vegas.ps1 -VegasAppPath 'C:\Program Files\VEGAS\VEGAS Pro 23.0'
```

Agent registration uses the clients' own commands. Codex and Antigravity
(through its `agy` CLI) register the server in their user configuration; Claude
and Gemini register it for this project, so run them from this folder. To connect only Claude, use `-Agents claude -Apply`.
Without `-Apply`, the script prints the commands. Re-running it keeps matching
entries and refuses to replace a different server named `cutbridge`.

## Usage

List tools and inspect their arguments offline from the checkout.

```powershell
python -m cutbridge --list-tools
python -m cutbridge --describe vegas_batch cutbridge_quality_check
python -m cutbridge --describe cutbridge_edit_plan.preview
```

Fifteen tools take an `action`: brief, media index, search, highlights, story,
edit plan, music map, reframe, variants, comparison, protection, repair,
references, assets and project context. The third command describes one action.
[Editorial tools](docs/editorial-tools.md) explains when to use each.

Open VEGAS and select **Tools > Extensions > CutBridge**. The window starts
accepting local jobs. Stop it with **Disconnect** or by closing it. To start VEGAS and
the connector together:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-Vegas.ps1
```

Steam may need to be running for the Steam edition. Restart the agent session
after registration or an update. CutBridge opens on **Home**. Describe the edit
in your assistant's chat. Follow the [editing window guide](docs/editing-window.md)
to review footage, check the sequence and answer questions. **Settings** shows
export preferences and [connected assistants](docs/agent-connections.md).

Give the agent a brief with input and output paths. Example, after replacing the
folders with existing ones:

> Use CutBridge to inspect my videos in D:\Media\Input. Assemble a 30-second
> landscape montage with short cuts and half-second fades. Save the project as
> D:\Media\Output\montage.veg and export a compatible MP4 to
> D:\Media\Output\montage.mp4.

Check the connection, or run the server directly:

```powershell
python -m cutbridge --status
python -m cutbridge
```

`--status` exits 0 when the connector is ready, busy or rendering, and 2
otherwise. The second command serves MCP over standard input/output and waits for
its client; the agent normally launches it.

See [agent instructions](docs/agent-usage.md),
[editing playbooks](docs/editing/ROUTER.md),
[the safety model](docs/safety-model.md),
[troubleshooting, upgrade and removal](docs/troubleshooting.md),
[the effects engine](docs/effects.md),
[the command line](docs/command-line.md),
[the quality check](docs/quality-check.md),
[the editorial tools](docs/editorial-tools.md) and
[the local protocol](docs/protocol.md). Contributors: [CONTRIBUTING.md](CONTRIBUTING.md).

Run the automated checks and compile against the installed VEGAS API:

```powershell
python -m unittest discover -s tests -v
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-Vegas.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Build-Vegas.ps1
```

## Configuration

| Variable or flag | Type | Default | Effect |
|---|---|---|---|
| `CUTBRIDGE_HOME` | Path | Project `work/bridge` | Shared mailbox. Use the same value for the agent and VEGAS, on a local disk outside AppData. |
| `CUTBRIDGE_OUTPUT_ROOT` | Path | None | Confines every output path (render, save, download), even with `overwrite=true`. Unless `CUTBRIDGE_CACHE_DIR` is set, frames and contact sheets are then generated in its `cutbridge-media-cache` folder. The mailbox (`CUTBRIDGE_HOME`) is not moved. |
| `CUTBRIDGE_CACHE_DIR` | Path | `%USERPROFILE%\CutBridge\cache` | Media cache: frames, sheets, snapshots and measurements, 512 MiB at most. Must be outside the CutBridge folder; keep it outside AppData. |
| `CUTBRIDGE_CACHE_DAYS` | Whole number, 0 to 3650 | 30 | Delete media cache files unused for that many days. 0 keeps them until the size limit. |
| `CUTBRIDGE_UNC_HOSTS` | Names, comma-separated | None | Network file servers allowed in paths. Other UNC and `\\?\` paths are refused. |
| `CUTBRIDGE_VEGAS_APP` | Path | None | VEGAS application folder used by the scripts. |
| `CUTBRIDGE_EFFECTS` | Path | `effects` next to the mailbox folder | Folder of the user's effects, searched before the built-in ones (`docs/effects.md`). |
| `CUTBRIDGE_MEDIA_TRANSFER`, `--media-transfer` | `none`, `session_model`, `external_allowed` | `none` | What CutBridge may send to a model. `none`: frames, sheets and effect previews are returned as paths only, never attached to the reply. The flag overrides the variable. See `docs/safety-model.md`. |
| `CUTBRIDGE_MEMORY` | Path | `memory` next to the mailbox folder | Where `cutbridge_memory` keeps the user's feedback (`docs/art-direction.md`). |
| `--home` | Path | `CUTBRIDGE_HOME` or default | Override the server mailbox. VEGAS must use that same path. |
| `--status` | Boolean | Off | Print connection status and exit. |
| `--diagnose` | Boolean | Off | Print a Markdown report with paths replaced, for an issue. |
| `--storage` | Boolean | Off | Print what CutBridge keeps on disk and exit. |
| `--folder` | Path, repeatable | None | With `--storage`, also audit that project folder: temporary files, reports, discarded sketches, VEGAS side files and media stored elsewhere. |
| `--clean` | Boolean | Off | With `--storage`, delete expired cache files and, in each `--folder`, CutBridge's temporary files older than a day. |
| `--archive` | Path | None | With `--storage --folder`, plan the move of old reports to that folder. Nothing moves without `--apply`, nothing is deleted. |
| `--older-than`, `--sketches`, `--apply` | Days, Boolean, Boolean | 30, Off, Off | With `--archive`: minimum age, also move discarded sketches, and do the moves. |
| `--call` | Tool name | None | Call one tool from the command line. |
| `--arguments`, `--arguments-file` | JSON object, file | `{}` | Arguments for `--call`. |
| `--wait`, `--timeout` | Boolean, seconds | Off | With `--call`, poll the job; exit 0 completed, 1 failed, 2 unresolved. |
| `--return-on-approval` | Boolean | Off | With `--wait`, return as soon as a render waits for the user's approval (exit 2). |
| `--summary` | Boolean | Off | With `--call`, print a compact reply that keeps the state, errors, guards, totals and blockers. |
| `--list-tools` | Text, optional | All | Print the tool names, filtered by the text in the name or description. |
| `--describe` | Tool names | None | Print what the tools need for a correct call. |
| `--model` | String | None | Declare a model label for this MCP process; it does not select the model. |
| `--wait-default` | Seconds, 0 to 50 | 20 | MCP server: how long a VEGAS tool waits for its job before answering. 0 returns the receipt at once. |
| `-VegasAppPath` | Path | Detected | VEGAS application folder for the install, build, test and start scripts. |
| `-Agents` | String array | `codex`, `claude`, `gemini`, `antigravity` | Clients to register. Missing ones only warn unless named. |
| `-PythonPath` | Path | First `python` on `PATH` | Interpreter registered with the clients (3.10 or later). |
| `-Apply` | Boolean | Off | Register instead of printing commands. |
| `-Uninstall`, `-WhatIf` | Switch | Off | Remove this clone's connector (`-WhatIf` previews). |
| `-OfflineOnly` | Switch | Off | `Test-Vegas.ps1`: run the C# tests that need no VEGAS. |

## Limitations

- Timeline operations require VEGAS and the CutBridge window. Confirm the
  connection with `python -m cutbridge --call vegas_get_project --summary --wait`.
  You can audit a finished file with VEGAS closed.
- A partial forecast lists checks that require VEGAS or a plug-in. Preview
  guards compare media size and modification time. Editorial plans also
  verify recorded SHA-256 digests up to 1 GiB total, smallest files first.
  A technical audit cannot
  establish lip sync or replace watching and listening to the export.
- Supports timing, cuts, audio gain and envelopes, fades, speed, pan/crop
  keyframes, video effects with parameters and keyframes, transitions, video
  dimensions/frame rate, save, render, render cancellation and render checks.
  Burned-in subtitles (`vegas_add_subtitles`, from cues or an `.srt`) and
  transcription (`cutbridge_transcribe`, FFmpeg's `whisper` filter) need a
  ggml whisper model file that you supply; transcripts are machine output to
  proofread.
- `cutbridge_highlights` ranks moments by measured picture, sound and speech. It
  does not understand what happens in them. `cutbridge_reframe` follows regions
  you or the agent declare, or motion; it recognises no face and no object.
- Protected ranges are enforced by connector 1.5.0 or later. With an older one,
  CutBridge refuses every edit while a protected range is recorded.
- Render cancellation (`vegas_cancel_render`) presses Cancel in the VEGAS
  render dialog during render progress; see `docs/verification.md`.
- A render is written to a temporary `<name>.cutbridge-<job>.partial.<ext>`
  file beside the output and moved onto the output path only when VEGAS reports
  it complete. A cancelled or failed render deletes only that temporary file,
  so an existing output stays untouched. Without `overwrite=true`, a file that
  appears at the output path during the render is not replaced either: the job
  fails and keeps the finished render under its temporary name. A connector
  crash during a render can leave the temporary file until the next start.
- Template choice decides CPU or GPU encoding: `(NVENC)` templates use an
  NVIDIA GPU.
- A region render that starts inside a shot sometimes comes out black after
  effects are added (cause unknown). Check renders with `cutbridge_check_render`.
- Stock discovery uses the agent's own search tools. CutBridge downloads direct
  public HTTPS media URLs; it does not bypass provider access restrictions.
  Supplied license metadata and credits are retained without legal verification.
- Render formats and presets depend on the installed VEGAS codecs. Rendering
  can make its UI busy. Poll the existing job; do not submit it again.
- Jobs run one at a time. Use one editing agent per project. Failed jobs can
  leave partial changes; inspect before continuing.
- Timeline inspection returns at most 256 tracks and 500 events per page.
- Input files are retained. Output parent folders must already exist, except
  `sources`, `fx`, `sketches` and `exports` in an existing folder: CutBridge
  creates those.
- Outputs inside the CutBridge folder are refused. To keep working on projects
  saved there, set `CUTBRIDGE_OUTPUT_ROOT` to the subfolder that holds them, for
  example `work`. VEGAS still writes its audio peak files next to the media.
- Tested only with VEGAS Pro 23.0 build 302 (Steam) on Windows 11 and Python
  3.14. Python 3.10 and the retail install path were not run.
- Automated tests use simulated responses. Real editor behavior and codec
  rendering need a smoke test in your VEGAS: `python .\scripts\smoke-vegas.py`
  checks the connection; `--edit-empty-project` (empty, unsaved project only)
  also edits and exports audio, and `--save` adds saving and a WAV render into
  `CutBridge\checks` in your profile, leaving that saved project as the one VEGAS
  may reopen.

## License

[MIT](LICENSE). Media and third-party software retain their own licenses.
Third-party material is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

CutBridge is an independent project. It is not affiliated with or endorsed by
VEGAS Creative Software / MAGIX, Anthropic, OpenAI or Google. VEGAS, Claude,
OpenAI, Codex, Gemini and other product names belong to their owners and name
the software CutBridge works with. The connector window shows the Claude and
OpenAI marks beside agents that declare those models.
