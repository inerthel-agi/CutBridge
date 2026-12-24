"""The editorial tools (1.5.0): one envelope, one validator and one dispatcher for every lot.

A tool is {action, workspace, request, cursor?, limit?}. schemas.EDITORIAL names each tool's module and its actions; the module's
ACTIONS holds, per action, the function, the closed schema of its request, what it touches and an example. The tool list advertises
the action names only: `help` (or --describe TOOL) gives the rest, so the catalogue stays small and MCP and the shell read the same text.

Text found in documents, media, transcripts and file names is data. Nothing here runs it, and no action edits VEGAS unless its
access is vegas_edit.
"""

import errno
import hashlib
import importlib
import json
import sys
import traceback
from typing import Any, NamedTuple

from .schemas import BOOL, EDITORIAL, PATH, SERVER_ROOT, ToolError, absolute_path, obj, output_path, refuse_server_root, validate, within_output_root

ACCESS = {
    "read": "Reads documents and derived data. Changes nothing.",
    "store": "Writes a document or a journal entry in the workspace. No VEGAS job, no media written.",
    "index": "Writes the workspace's rebuildable media index and the media cache. Sources are only read.",
    "file": "Writes new files (named in the reply) and, with them, a document in the workspace. Never replaces a file.",
    "memory": "Writes the user's memory folder.",
    "vegas_read": "Runs one read-only VEGAS job. The project is unchanged.",
    "vegas_guard": "Changes what the VEGAS connector refuses for the open project. The timeline is unchanged.",
    "vegas_edit": "Runs one VEGAS edit as one job and one undo entry. Never repeated by CutBridge.",
}
CHANGES = ("store", "file", "index", "vegas_edit", "vegas_guard")   # accesses after which the review panel's snapshot is published
BACKGROUND = {**BOOL, "description": "Run as a job of this process; poll cutbridge_job_status."}
# A request field with one of these is checked as a path before the action runs (network and device paths refused first).
IN_FILE = {**PATH, "x-path": "file"}
IN_FOLDER = {**PATH, "x-path": "folder"}
ANY_PATH = {**PATH, "x-path": "text"}        # may name something that is gone; never opened without a check of its own
OUT_FILE = {**PATH, "x-path": "output"}
OUT_FOLDER = {**PATH, "x-path": "output_folder"}
HELP = obj({"action": {"type": "string", "maxLength": 40}})
DEFAULT_LIMIT, MAX_LIMIT = 20, 200


class Action(NamedTuple):
    run: Any                      # run(call, request) -> dict
    request: dict                 # closed schema of the request
    does: str                     # one sentence
    access: str = "read"
    example: dict = {}
    conditions: tuple = ()
    workspace: bool = True        # False: the action works without one
    pages: str = ""               # the reply's list that cursor and limit page through


def module(name):
    return importlib.import_module(f".{EDITORIAL[name][0]}", __package__)


def _paths(value, schema, label):
    kind = schema.get("x-path")
    if kind == "output":
        try:
            output_path(value, label=label)
        except ToolError as error:   # these tools have no overwrite field to point at
            raise ToolError(str(error).replace("Pass overwrite=true only if the user asked to replace it; otherwise choose a new name.",
                                               "Choose a new name: this tool never replaces a file.")) from error
    elif kind == "output_folder":
        folder = absolute_path(value, directory=True, label=label)
        refuse_server_root(folder, label)
        if not within_output_root(folder / "file"):
            raise ToolError(f"{label} must be inside CUTBRIDGE_OUTPUT_ROOT.")
    elif kind:
        absolute_path(value, file=kind == "file", directory=kind == "folder", label=label)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in schema.get("properties", {}):
                _paths(item, schema["properties"][key], f"{label}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _paths(item, schema.get("items", {}), f"{label}[{index}]")


def check(name, arguments):
    """The rules validate_tool applies to an editorial tool, once its envelope has passed; returns the normalized arguments."""
    action = arguments["action"]
    if action == "help":
        validate(arguments.get("request", {}), HELP, "arguments.request")
        return arguments
    entry = module(name).ACTIONS[action]
    if entry.workspace and "workspace" not in arguments:
        raise ToolError(f"{name} {action} needs workspace, the direction workspace of the edit (cutbridge_direction init makes one).")
    if "workspace" in arguments:
        absolute_path(arguments["workspace"], directory=True, label="arguments.workspace")
    if not entry.pages and {"cursor", "limit"} & arguments.keys():
        raise ToolError(f"{name} {action} has one page: leave out cursor and limit.")
    request = validate(arguments.get("request", {}), entry.request, "arguments.request")
    _paths(request, entry.request, "arguments.request")
    return {**arguments, "request": request}


class Call:
    """What an action works with: the bridge, the workspace, the author and the page asked for."""

    def __init__(self, bridge, name, arguments, author, wait):
        self.bridge, self.name, self.action, self.author, self.wait = bridge, name, arguments["action"], author, wait
        self.cursor, self.limit = arguments.get("cursor"), arguments.get("limit", DEFAULT_LIMIT)
        self._folder, self._ws = arguments.get("workspace"), None

    @property
    def ws(self):
        """The direction workspace (direction.Workspace); a folder that is not one is refused."""
        if self._ws is None and self._folder is not None:
            from .direction import Workspace, workspace_folder
            self._ws = Workspace(workspace_folder(self._folder, self.bridge), self.bridge.home)
        return self._ws

    @property
    def cache(self):
        return self.bridge.media_cache()

    def put(self, doc_type, fields, supersedes=None):
        """Store a document CutBridge wrote; returns {id, type, hash, seq, assigned?, warnings?}."""
        from .direction import put_server
        return put_server(self.ws, doc_type, {**fields, **({"supersedes": supersedes} if supersedes else {})}, self.author)

    def document(self, doc_id, *types):
        """(document, index entry) of a stored document that is intact and of one of these types."""
        info = self.ws.index().get(doc_id)
        if info is None or (types and info.get("type") not in types):
            raise ToolError(f"No {' or '.join(types) or 'document'} {doc_id} in this workspace.")
        document, modified = self.ws.read(doc_id, info)
        if document is None or modified:
            raise ToolError(f"{doc_id} was modified outside CutBridge or is unreadable; it cannot be used.")
        return document, info

    def latest(self, doc_type):
        """(id, document) of the newest intact document of a type that nothing supersedes, or (None, None)."""
        docs = self.ws.index()
        for doc_id, info in sorted(docs.items(), key=lambda pair: -(pair[1].get("seq") or 0)):
            if info.get("type") == doc_type and "superseded_by" not in info:
                document, modified = self.ws.read(doc_id, info)
                if document is not None and not modified:
                    return doc_id, document
        return None, None

    def page(self, key, rows, generation):
        """One page of rows under `key`, with the exact total. generation names what the rows were made from: a cursor made
        from another one is refused, so pages never mix two states."""
        stamp = hashlib.sha256(json.dumps([self.name, self.action, generation], sort_keys=True, default=str).encode()).hexdigest()[:16]
        offset = 0
        if self.cursor:
            made, _, at = self.cursor.partition(".")
            if made != stamp or not at.isdigit():
                raise ToolError("cursor belongs to another query or to an older state of the data. Ask for the first page again.")
            offset = int(at)
        shown = rows[offset:offset + self.limit]
        after = offset + len(shown)
        return {key: shown, "total": len(rows), "offset": offset, "next_cursor": f"{stamp}.{after}" if after < len(rows) else None}

    def job(self, label, work, seconds, key=None):
        """Run work(progress, cancelled) as a job of this process (Bridge.analysis_job)."""
        return self.bridge.analysis_job(label, work, seconds, key)


def call(bridge, name, arguments, author, wait=0.0):
    """Run one validated editorial call."""
    if arguments["action"] == "help":
        return helped(name, arguments.get("request", {}).get("action"))
    entry = module(name).ACTIONS[arguments["action"]]
    made = Call(bridge, name, arguments, author or {"agent": "cli"}, wait)
    try:
        reply = entry.run(made, arguments["request"])
    except ToolError:
        raise
    except Exception as error:   # a bug, not a refusal: named for the person, its traceback kept on stderr for --diagnose and bug reports
        from .analysis import Cancelled
        if isinstance(error, Cancelled):
            raise
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:   # not a bug: documents and entries already written are whole
            raise ToolError(f"The disk is full: {name} {arguments['action']} stopped. What was stored before is kept. Free space, then read the "
                            "workspace again before repeating the action.") from error
        traceback.print_exc(file=sys.stderr)
        raise ToolError(f"{name} {arguments['action']} failed unexpectedly ({type(error).__name__}); it may have changed part of the workspace. "
                        f"Run cutbridge --diagnose and report it; the traceback is on stderr.") from error
    if "workspace" in arguments:   # the review panel's state.json follows the workspace (best effort); the heartbeat keeps it fresh
        from .panel import publish_quietly, remember
        remember(made)
        if entry.access in CHANGES:
            publish_quietly(made)
    return reply


def _signature(schema):
    """The request's fields on one line: the required ones, then the others with a question mark."""
    required = schema.get("required", [])
    return ", ".join([*required, *(f"{key}?" for key in schema.get("properties", {}) if key not in required)])


def helped(name, action=None):
    """What `help` and --describe say of a tool, or of one action in full."""
    actions = module(name).ACTIONS
    if action is None:
        return {"tool": name, "actions": {key: {"does": item.does, "access": item.access, "request": _signature(item.request)} for key, item in actions.items()},
                "access": {key: ACCESS[key] for key in sorted({item.access for item in actions.values()})},
                "next": f'Full fields of one action: {{"action": "help", "request": {{"action": "{next(iter(actions))}"}}}} (shell: --describe {name}.{next(iter(actions))}).'}
    if action not in actions:
        raise ToolError(f"{name} has no action {action}; it has {', '.join(actions)}.")
    item = actions[action]
    return {"tool": name, "action": action, "does": item.does, "access": item.access, "effects": ACCESS[item.access], "request": item.request,
            **({"conditions": list(item.conditions)} if item.conditions else {}), "needs_workspace": item.workspace,
            **({"pages": item.pages} if item.pages else {}),
            "example": {"action": action, **({"workspace": "D:\\Media\\direction"} if item.workspace else {}), **({"request": item.example} if item.example else {})}}
