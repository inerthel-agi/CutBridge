# Agent connections and model labels

The VEGAS window separates two observations:

- `VEGAS / Ready for commands`: the editor's mailbox is running.
- `Session open`: an initialized MCP client has a fresh server heartbeat.

An open session does not prove that a model is generating, subscribed, or
available from its provider. No account, credentials, chat history, or global
model configuration is inspected.

## Client identity

CutBridge records the `clientInfo` name, title and version received during the
MCP handshake. Recognized names display as Claude, Claude Code, Claude Desktop,
Codex, Gemini CLI or Google Antigravity. Unknown clients retain their reported
name. If a client does not identify its desktop/CLI variant, the window does
not infer that variant. Equivalent client/model sessions share a row with a
count; different models or connection states remain separate. Hover for details.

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
the declaration time. Update the label after switching models, or clear it
with an empty string if the actual model is unknown.

Example MCP tool call (replace the example label with an identity you know):

```json
{"name":"cutbridge_report_session","arguments":{"model":"Known model name"}}
```

Optional `client_label` supplies an explicitly declared display label while
retaining the original handshake name in the hover text. This tool only updates
the calling MCP session. It does not select a model or modify VEGAS.

## Additional desktop and IDE clients

Existing `Connect-Agents.ps1` registration covers Codex, Claude Code and Gemini
CLI. Claude Desktop or Antigravity must also register the local stdio server
in their own MCP settings. This change does not install those applications or
edit their authentication settings. Merge the `cutbridge` entry into the
client's existing `mcpServers` object rather than replacing other servers:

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
MCP settings support the same stdio `command` and `args` fields. Its installed
version determines which configuration UI and file location to use.

Sources:
- [MCP initialization](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
- [Antigravity MCP configuration](https://antigravity.google/docs/mcp)
