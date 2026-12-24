# Agent connections and model labels

The VEGAS window separates two observations:

- `VEGAS / Ready for commands`: the editor's mailbox is running.
- `Session open`: an initialized MCP client has a fresh server heartbeat.

An open session does not prove that a model is generating, subscribed, or
available from its provider. No account, credentials, chat history, or global
model configuration is inspected.

An agent that can run commands does not need this connection:
[the command line](command-line.md) reaches the same tools and sends no tool
catalog to the model. A client that stays connected still loads its catalog.

## Client identity

CutBridge records the `clientInfo` name, title and version received during the
MCP handshake. Recognized names display as Claude, Claude Code, Claude Desktop,
Codex, Gemini CLI or Google Antigravity. Unknown clients retain their reported
name. If a client does not identify its desktop/CLI variant, the window does
not infer that variant. Each client application has one row: its open session
with the latest call stands for older connections of the same application,
which stay hidden (the hover text counts them). Hover for details.

The server publishes presence every five seconds. After fifteen seconds
without an update, the row reports `No heartbeat`. Clean shutdown reports
`Disconnected`; inactive rows disappear after two minutes. Activity time
changes on client calls, independently of the heartbeat.

Restart existing MCP clients after upgrading CutBridge. Old server processes
cannot advertise the new session information.

## Model identity

The standard MCP initialization exchange identifies the client application,
not its selected model. Model labels are therefore explicit declarations:

- `Not reported`: no usable model identity was provided.
- `[declared]`: the agent called `cutbridge_report_session` with a model name.
- `[config]`: the MCP process was launched with `--model`.

Neither declaration is independently verified. Automatic routing or an
unreported model switch can make a label outdated. The hover text includes
the declaration time. MCP never tells the server about a model switch, so the
agent declares its model at the start of the session and again after every
switch (such as `/model`); clear it with an empty string if the actual model is
unknown.

Example MCP tool call (replace the example label with an identity you know):

```json
{"name":"cutbridge_report_session","arguments":{"model":"Known model name"}}
```

Optional `client_label` supplies an explicitly declared display label while
retaining the original handshake name in the hover text. This tool only updates
the calling MCP session. It does not select a model or modify VEGAS.

## Handing an edit to another model

`cutbridge_project_context` with `action: handoff` (1.5.0) prints a digest that another model, or the same one tomorrow, can start from: ids,
requirements, decisions, the state of the plans and the next step. It holds no path, no credential, no conversation, no media, no model label and no
permission. The new session has its own `media_transfer` setting, `none` by default: what the first model was allowed to see does not follow.
The walk is in [the command line](command-line.md#continue-in-another-session).

## Additional desktop and IDE clients

`Connect-Agents.ps1` registers Codex, Claude Code, Gemini CLI and Google
Antigravity. Antigravity goes through its own `agy mcp add` command, which
writes the user's global `~/.gemini/config/mcp_config.json` (read by the
Antigravity app, IDE and CLI, so every workspace and worktree sees CutBridge).
The script reads only the `cutbridge` entry of that file and refuses to replace
a different one. Restart Antigravity after registering. The CutBridge window in
VEGAS then shows a row under the client name Antigravity sends in the MCP
handshake, with the Gemini model its agent declares.

Claude Desktop must register the local stdio server in its own MCP settings.
This script does not install those applications or edit their authentication
settings. Merge the `cutbridge` entry into the client's existing `mcpServers`
object rather than replacing other servers:

```json
{
  "mcpServers": {
    "cutbridge": {
      "command": "<full path to python.exe, version 3.10 or later>",
      "args": ["<full path to this project>\\cutbridge\\__main__.py"]
    }
  }
}
```

Replace both placeholders with real absolute paths (JSON needs doubled backslashes). Antigravity's
`mcp_config.json` uses the same stdio `command` and `args` fields.

Sources:
- [MCP initialization](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
- [Antigravity MCP configuration](https://antigravity.google/docs/mcp)
