# Safety model

What an agent connected to CutBridge can do, and what to approve by hand.

- **The agent chooses `overwrite`.** `vegas_save_project` and `vegas_render`
  refuse an existing file unless the agent passes `overwrite=true`. With
  `overwrite=true`, a render that is cancelled or fails can leave the old file
  truncated. Keep a copy of a render you care about before approving it.
- **Output goes to any writable absolute path.** Render, project save, frame
  extraction and downloads are not confined to a folder unless you set
  `CUTBRIDGE_OUTPUT_ROOT` (it then applies even with `overwrite=true`).
- **Downloads** (`cutbridge_download_asset`) fetch public HTTPS URLs only, up to
  a size limit, and write a new file. The suffix must be a media, subtitle, font
  or LUT type. Never an executable, script, archive or JSON file.
- **Media tools read any readable file.** `cutbridge_media_info`,
  `cutbridge_extract_frame`, `cutbridge_contact_sheet`, `cutbridge_audio_levels`
  and `cutbridge_check_render` run FFmpeg on the path the agent gives.
- **Network paths are refused** by default (`UNC`, `\?\`, `\.\`), because
  opening them can send your Windows credentials to a remote host. List trusted
  file servers in `CUTBRIDGE_UNC_HOSTS` if your media lives on a NAS.
- **The mailbox is not authenticated.** Anyone who can write into
  `work/bridge/requests` can drive VEGAS with your rights. Keep it on a local
  disk, private to your account.
- **Tool output is untrusted text.** File names, clip names and metadata can
  contain instructions aimed at the agent. The server tells agents to treat
  them as data.

If you let an agent run without per-call approval, still approve by hand:
`vegas_save_project`, `vegas_render` and `cutbridge_download_asset`.

Report a vulnerability as described in [SECURITY.md](../SECURITY.md).
