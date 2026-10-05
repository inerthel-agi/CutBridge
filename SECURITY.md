# Security

## Supported versions

Security fixes go to the latest 0.5.x release.

## Reporting a problem

Report privately through GitHub: **Security > Report a vulnerability** on the
repository page. Do not open a public issue for a security problem.
Repository: https://github.com/inerthel-agi/CutBridge
TODO: enable Settings > Code security > Private vulnerability reporting on the repository.

## Trust model

CutBridge has no network listener. Agents reach it through a local MCP server
(`python -m cutbridge`, standard input/output). That server and the VEGAS
connector exchange JSON files in one local folder, the mailbox (`work/bridge`
by default, or `CUTBRIDGE_HOME`).

- Whoever can write a file into `requests/` can drive VEGAS with your rights:
  open and save projects, render, and write files. Requests are not
  authenticated.
- Keep the mailbox on a local disk, private to your Windows account. Do not
  put it in a synced or shared folder.
- Agents choose output paths and the `overwrite` flag. Approve by hand the
  calls `vegas_save_project`, `vegas_render` and `cutbridge_download_asset` if
  you let an agent run unattended.
- `cutbridge_download_asset` fetches public HTTPS media only, up to a size
  limit, and refuses private network addresses.
- The mailbox keeps job replies, which contain local file paths. Do not attach
  them to a public issue.
- The compiled connector is not signed. Build it yourself from this source.
