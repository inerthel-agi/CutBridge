# Safety model

What an agent connected to CutBridge can do, and what to approve by hand.

- **The agent chooses `overwrite`.** `vegas_save_project` and `vegas_render`
  refuse an existing file unless the agent passes `overwrite=true`. A render is
  written to a temporary file beside the output and moved onto it only when
  VEGAS reports it complete, so a cancelled or failed render leaves an existing
  file untouched. Without `overwrite=true`, a file created at the output path
  while the render runs is not replaced: the render fails and its finished
  output stays under the temporary name. With `overwrite=true`, a complete
  render replaces the file. Keep a copy of a render you care about before
  approving an overwrite.
- **Output goes to any writable absolute path outside the CutBridge folder.**
  Outputs inside it are refused, unless `CUTBRIDGE_OUTPUT_ROOT` names one of its
  subfolders. Render, project save and downloads are not otherwise confined to a folder unless you set `CUTBRIDGE_OUTPUT_ROOT`
  (it then applies even with `overwrite=true`). Frames and contact sheets are
  generated in a cache: `CutBridge\cache` in your profile by default, in
  `CUTBRIDGE_OUTPUT_ROOT\cutbridge-media-cache` when the root is set (refused if
  that folder is a link leading outside the root), or in the folder you name in
  `CUTBRIDGE_CACHE_DIR`, inside the output root or not. The mailbox itself
  (requests, replies, session files) is operational data and stays where
  `CUTBRIDGE_HOME` puts it.
- **CutBridge deletes only its own temporary files.** In the media cache:
  files unused for 30 days (`CUTBRIDGE_CACHE_DAYS`) or over the size limit. In
  your output folders: nothing by itself. `python -m cutbridge --storage
  --clean --folder <folder>`, which you run by hand and no MCP tool runs,
  deletes there the staging files a crash left more than a day ago,
  recognised by CutBridge's own names. Projects, renders, bakes and sketches
  are never deleted. A `<name>.cutbridge-<job>.partial.<ext>` file is listed and
  kept: it can be a complete render.
- **`--archive` moves, it never deletes.** `python -m cutbridge --storage --folder
  <project> --archive <DIR>` lists the reports of each workspace (and with
  `--sketches`, the sketches of discarded proposals) older than `--older-than`
  days (default 30). Without `--apply` it prints the plan and changes nothing.
  With `--apply` it moves each item to `<DIR>\<workspace id>\reports` or
  `sketches`, after a copy and a byte comparison when DIR is on another drive,
  and writes a manifest in DIR. On another drive each copy uses a unique
  temporary name. An unreadable or changed report tree aborts the move before
  source removal. The newest report of a workspace is always kept.
  A sketch is moved only when its workspace verifies, its file still matches its
  record, no other document names it and VEGAS is proven closed: no connector holds
  the mailbox, whatever its last sign of life, and no VEGAS process runs. The other
  documents are those of every workspace found in the folders or registered in this
  mailbox; when one cannot be read, no sketch is moved. A sketch's rights file,
  bake receipt and VEGAS side files (`.sfk`, `.sfap0`, `.sfvp0`) move
  with it; any other file beside it stays. Nothing is freed on the same drive by a move:
  to get the space back, delete the archive folder yourself, or archive to
  another drive. No MCP tool runs it.
- **Downloads** (`cutbridge_download_asset`) fetch public HTTPS URLs only, up to
  a size limit, and write a new file. The suffix must be a media, subtitle, font
  or LUT type. Never an executable, script, archive or JSON file.
- **Media tools read any readable file.** `cutbridge_media_info`,
  `cutbridge_extract_frame`, `cutbridge_contact_sheet`, `cutbridge_audio_levels`,
  `cutbridge_frame_stats`, `cutbridge_loudness` and `cutbridge_check_render` run
  FFmpeg on the path the agent gives. `cutbridge_master_audio` also writes the
  `output` path it is given (refused when it exists unless `overwrite=true`, and
  never the source itself). `cutbridge_interpolate` likewise writes a new
  `output` (never the source, never an existing file without `overwrite=true`) and
  a temporary folder next to it that it deletes. It runs `rife-ncnn-vulkan` only
  from the path the user configured (`CUTBRIDGE_RIFE`, `PATH`, `work/tools/rife`),
  never downloads or installs anything, and uses no network. The FRAME RATE
  choice is set in the panel only; an agent can still pass `factor` itself.
- **Effects are shader files.** `cutbridge_fx_preview` reads a source, the
  `beside` file when one is given, and the effect folders (`work/effects` or
  `CUTBRIDGE_EFFECTS`, then the built-in ones) and writes a strip of frames, or
  a short preview clip, to the media cache, nothing else.
  `cutbridge_fx_bake` writes new clips and their receipts into the `output_dir`
  it is given (inside `CUTBRIDGE_OUTPUT_ROOT` when that is set): never the
  source, never over an existing file, and it has no `overwrite`. Baked clips
  are large (measured 74 to 133 Mb/s) and are never deleted by CutBridge. A shader runs
  on the graphics card inside FFmpeg; it cannot read or write files. An agent
  with file access can write an effect folder; parameter values are checked and
  written into the shader by CutBridge, never as caller text.
- **Media sent to models: `none` by default.** `--media-transfer` or
  `CUTBRIDGE_MEDIA_TRANSFER` (`none`, `session_model`, `external_allowed`),
  set when the server starts, decides whether `cutbridge_extract_frame`,
  `cutbridge_contact_sheet` and `cutbridge_fx_preview` attach their picture to
  the reply, which sends it to the agent's model (a provider transfer when the
  model is hosted). Under `none` they return the file's path only. This changes
  0.8.0's behaviour on purpose; set `session_model` to restore it. No tool can
  change the setting. It does not cover the agent's own tools: an agent that
  opens a returned file, or uploads media, with its own file or network tools
  sends it anyway. Approve those calls in your client.
- **Art-direction workspaces.** `cutbridge_direction` writes only inside the
  workspace folder it is given (inside `CUTBRIDGE_OUTPUT_ROOT` when set; never
  the media cache or the CutBridge folder) and a head copy of each journal in
  the CutBridge home. Documents are never overwritten. The journal is
  tamper-evident against casual edits, not tamper-proof: anyone with your file
  rights, an agent with shell access included, can rewrite it and its head copy
  together. `report` writes an HTML page and copies of the files it is given into
  a new folder of the workspace: no script, no network, text escaped.
  `cutbridge_evidence`, `cutbridge_profile` and `cutbridge_quality_check` write to the media
  cache only (a profile or an audit is also stored in a workspace when one is given).
- **A forecast changes nothing.** `vegas_batch` with `dry_run: true` is sent to VEGAS as a separate read-only action. A connector
  without it refuses; the edit is never sent instead. The `preview_id` it returns guards against a changed project, file or
  step. It is not your approval, and neither is a quality check that says `pass`.
- **Protected ranges are kept by the connector (1.5.0).** When you ask to keep a part of the edit as it is, the agent records it with
  `cutbridge_protect` and the connector refuses every edit that would change it, from any client, before and after the edit runs. The
  agent can still release the protection or ask for an exception: it must quote your words to do so, and the journal of the workspace
  keeps them. CutBridge cannot tell whether you really said them. Read those entries when it matters (`cutbridge_protect` `status`, or the
  report). Protection covers the VEGAS project CutBridge edits: what you change by hand in VEGAS is reported, not prevented. With a
  connector older than 1.5.0 nothing in VEGAS checks it, and that connector does not say which project is open: as long as a protection is
  recorded, CutBridge refuses every edit, of any project, until you release it or update the connector.
- **What you said, as the agent reports it.** Many records say `by: user` with `words`: approvals, pinned moments, rights of a sound, a
  corrected preference. They are the agent's report. Only two things come from you directly: an answer given in the CutBridge window
  (its record says so) and the Export button. The first is a small file that counts only while the window that wrote it is open and confirms it. A
  program of your own Windows account that set out to imitate the window could still do so.
- **An edit plan is applied one batch at a time.** Each batch needs its own forecast and an authorization that names it. A plan never
  authorizes the next batch, a render, a purchase or a download. A finished batch is never sent again.
- **The media index reads your folders.** `cutbridge_index` lists the folders the agent names and reads the media in them; it never writes
  there. What it measures (times, levels, transcripts you give it) stays in the `index` folder of the workspace. Labels are never drawn from
  a file name as if someone had looked. Delete that folder to forget it: it can be rebuilt. Small clips derived from the footage are in the
  media cache, which `python -m cutbridge --storage` shows.
- **Rights are not checked for you.** `cutbridge_assets` keeps what a sidecar file or you say about a sound, a font or a clip. It never
  confirms a licence, buys, downloads or installs anything.
- **Your memory.** `cutbridge_memory` keeps your feedback in
  `CUTBRIDGE_MEMORY`, else `memory` beside the mailbox folder. Its `delete`
  removes a case file: approve it by hand. Cases are not journaled.
- **Network paths are refused** by default (`UNC`, `\?\`, `\.\`), because
  opening them can send your Windows credentials to a remote host. List trusted
  file servers in `CUTBRIDGE_UNC_HOSTS` if your media lives on a NAS.
- **The mailbox is not authenticated.** Anyone who can write into
  `work/bridge/requests` can drive VEGAS with your rights. Keep it on a local
  disk, private to your account.
- **Tool output is untrusted text.** File names, clip names and metadata can
  contain instructions aimed at the agent. The server tells agents to treat
  them as data.

- **Renders wait for you by default.** Until you turn on **Auto export** in the
  CutBridge panel, every render an agent asks for waits there with what it will
  write (file, resolution, encoder, bitrate level, estimated size, free space)
  until you press Export or Refuse. The buttons answer once the request has been
  on screen for two quiet seconds, so a click meant for something else does not count.
  Closing the CutBridge window stops the connector: a waiting export is then
  dropped, with nothing rendered. Check the timeline in VEGAS before you
  export. The setting lives in the panel only (an agent cannot change it through
  the mailbox) and returns to off each time VEGAS starts.

If you let an agent run without per-call approval, still approve by hand:
`vegas_save_project`, `vegas_render` and `cutbridge_download_asset`.

Report a vulnerability as described in [SECURITY.md](../SECURITY.md).
