# CutBridge

Use Python's standard library and the installed VEGAS scripting API. Do not
install dependencies. Read `docs/protocol.md` before changing either connector.
Keep all VEGAS API calls on its UI thread. Never replay failed or interrupted
editing jobs automatically. Preserve input files and existing timelines.

Code and documentation use English. Run `python -m unittest discover -s tests -v`,
`powershell -NoProfile -File scripts/Build-Vegas.ps1`, and
`powershell -NoProfile -File scripts/Test-Vegas.ps1` (without `-OfflineOnly`, so
the C# mailbox checks run too) after relevant changes.
Distinguish simulated connector tests from tests performed in VEGAS itself.

For editing through CutBridge, follow `docs/agent-usage.md`. Do not report a
queued job as completed. Poll its terminal response before continuing.

When the CutBridge MCP server is connected, call `cutbridge_report_session`
with your model name at the start of each conversation and again after every
model switch, so the VEGAS window shows the model in use. MCP never reports it.
Declare only a name you know (from your instructions or from the user); if you
do not know it, declare nothing rather than guess.

Private session notes (montage reviews, personal paths, names) belong in
`notes/`, which git ignores, never in `docs/`. Run
`python scripts/check-publication.py` before publishing.
