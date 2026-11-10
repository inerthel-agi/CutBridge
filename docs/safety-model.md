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
- **Output goes to any writable absolute path.** Render, project save and
  downloads are not confined to a folder unless you set `CUTBRIDGE_OUTPUT_ROOT`
  (it then applies even with `overwrite=true`). Frames and contact sheets are
  generated in a cache: next to the mailbox by default, in
  `CUTBRIDGE_OUTPUT_ROOT\cutbridge-media-cache` when the root is set (refused if
  that folder is a link leading outside the root). The mailbox itself
  (requests, replies, session files) is operational data and stays where
  `CUTBRIDGE_HOME` puts it.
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
  until you press Export or Refuse. Check the timeline in VEGAS before you
  export. The setting lives in the panel only (an agent cannot change it through
  the mailbox) and returns to off each time VEGAS starts.

If you let an agent run without per-call approval, still approve by hand:
`vegas_save_project`, `vegas_render` and `cutbridge_download_asset`.

Report a vulnerability as described in [SECURITY.md](../SECURITY.md).
