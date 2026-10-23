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

## Folder permissions on Windows

Three folders hold code or requests that run with your rights: the CutBridge
folder (the Python server and the mailbox under `work/`), and the VEGAS
extension folder (`Documents\Vegas Application Extensions`, where the connector
DLL is installed). `scripts/Install-Vegas.ps1` warns when another account can
write, delete or change permissions in any of them. A folder outside
`C:\Users` (another drive, a moved Documents folder) often inherits
"Authenticated Users: Modify" from the drive root, and agent sandboxes may add
their own accounts. To keep only you, SYSTEM and Administrators, run in
PowerShell as yourself (the folder owner needs no elevation):

    icacls "<folder>" /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"

`/inheritance:r` drops the inherited entries; the three grants are inherited by
everything inside. Other tools that work in that folder under another account
(an agent sandbox, a backup service) lose access. Undo with
`icacls "<folder>" /reset /T` to return to the inherited permissions.
