"""Run as a module or by absolute script path from any working directory."""

import sys

# Must stay first and parse on old interpreters: the package itself needs Python 3.10.
if sys.version_info < (3, 10):
    sys.stderr.write("CutBridge needs Python 3.10 or later; this is Python %d.%d. Install a newer Python "
                     "and point your MCP client at it.\n" % sys.version_info[:2])
    raise SystemExit(3)

if __package__ in (None, ""):
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "cutbridge"

import argparse
import json
import os
import time

# Exit codes: 0 success, 1 failed, 2 not ready (--status) or not finished (--wait), 3 unsupported Python.
READY_STATES = ("ready", "busy", "rendering")
APPROVAL_NOTE = ("This render waits for the user's approval in the CutBridge panel (Export or Refuse). Nothing is rendered yet. "
                 "Waiting continues; --return-on-approval returns now with exit code 2 and the held reply.")
OWNER_NOTE = ("This process runs job {job}. Keep it running until the job ends: stopping this process loses the job. "
              "Read the result later from any process with cutbridge_job_status and job_id {job} (docs/command-line.md).")


def parse_arguments(options):
    """JSON object for --call, from --arguments or --arguments-file, with a useful message on failure."""
    from .bridge import strict_json
    from .schemas import ToolError
    if options.arguments_file:
        with open(options.arguments_file, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    else:
        text = options.arguments
    try:
        return strict_json(text)
    except json.JSONDecodeError as error:
        raise ToolError(f"--arguments is not valid JSON ({error.msg} at position {error.pos}). Windows PowerShell 5.1 removes "
                        'inner double quotes: write \\" for each one, or use --arguments-file FILE.') from error
    except (ValueError, RecursionError) as error:
        raise ToolError(f"--arguments is not acceptable JSON: {error}") from error


def emit(value, compact=False):
    """One JSON value on stdout, flushed as soon as it is written. ASCII escapes keep it intact on any console code page.
    compact: on one line, for a reader that pays by the byte."""
    sys.stdout.write(json.dumps(value, ensure_ascii=True, allow_nan=False, **({"separators": (",", ":")} if compact else {"indent": 2})) + "\n")
    sys.stdout.flush()


def note(text):
    print(text, file=sys.stderr, flush=True)


def follow(bridge, job_id, timeout, return_on_approval):
    """Poll one job until it ends, is interrupted, is held for approval (with return_on_approval) or the timeout passes.

    Returns (status, why), why being "ended", "held" or "timeout". It only polls: nothing is submitted again.
    """
    deadline = time.monotonic() + timeout
    announced = False
    while True:
        status = bridge.job_status(job_id)
        result = status.get("result")
        held = isinstance(result, dict) and result.get("awaiting_approval") is True
        if held and not announced:
            announced = True
            note(APPROVAL_NOTE)
        if status["state"] in ("completed", "failed") or status.get("connector_state") == "interrupted":
            return status, "ended"
        if held and return_on_approval:
            return status, "held"
        if time.monotonic() >= deadline:
            return status, "timeout"
        time.sleep(0.25)


def finish_owned(bridge, job_id):
    """Keep this process alive while it runs a job of its own (a thread that ends with it), then return the job's state."""
    while bridge.owns(job_id):
        time.sleep(0.2)
    return bridge.job_status(job_id)


def unresolved_code(status):
    """Exit code of a waited job: 0 completed, 1 failed, 2 not resolved (held, timed out, interrupted or still queued)."""
    if status.get("state") == "failed":
        return 1
    if status.get("state") == "completed":
        return 0
    return 2


def run_offline(options):
    """--list-tools and --describe: the catalogue alone, with no mailbox, VEGAS, server or media."""
    from . import discovery
    from .schemas import ToolError
    try:
        value = discovery.list_tools(options.list_tools or None) if options.list_tools is not None else discovery.describe(options.describe)
    except ToolError as error:
        note(str(error))
        return 1
    emit(value, compact=True)
    return 0


def call_tool(options, bridge, arguments):
    """Run --call. Returns (value to print or None when it was printed already, exit code)."""
    from . import summary
    from .schemas import ToolError
    name = options.call
    if options.summary and isinstance(arguments, dict):
        arguments = summary.prepare(name, arguments)

    def shaped(value):
        return summary.compact(name, value, arguments) if options.summary else value

    result = bridge.call(name, arguments)
    if name == "cutbridge_download_asset":
        # A one-shot CLI stays alive for its own download, then prints the terminal result (unchanged behaviour).
        while result["state"] == "running":
            time.sleep(0.1)
            result = bridge.job_status(result.get("job_id", result.get("id")))
        return shaped(result), (1 if result["state"] == "failed" else 0)
    if name == "cutbridge_job_status":
        job_id = arguments.get("job_id") if isinstance(arguments, dict) else None
        if not (options.wait and result.get("state") in ("pending", "running") and job_id):
            return shaped(result), (2 if options.wait and result.get("state") in ("pending", "running") else
                                    1 if result.get("state") == "failed" else 0)
        receipt = {"job_id": job_id}
    else:
        job_id = result.get("job_id")
        if not (job_id and result.get("state") in ("pending", "running")):
            return shaped(result), (1 if result.get("state") == "failed" else 0)
        receipt = result
    owned = bridge.owns(job_id)
    if not options.wait:
        if owned:
            # A thread of this process runs the job: print the receipt now, then stay alive until the job ends.
            emit(shaped(result), options.summary)
            note(OWNER_NOTE.format(job=job_id))
            final = finish_owned(bridge, job_id)
            note(f"Job {job_id} ended: {final['state']}.")
            return None, unresolved_code(final)
        if result.get("state") == "pending":
            note(f"Job {job_id} is queued, not finished. Poll it: --call cutbridge_job_status "
                 "--arguments-file FILE (with {\"job_id\": ...}) --wait. Do not resubmit the job.")
        return shaped(result), 0
    try:
        status, why = follow(bridge, job_id, options.timeout, options.return_on_approval)
    except (ToolError, OSError, ValueError, TypeError) as error:
        # The request was sent: an unreadable reply keeps its job_id, and the job is not done (exit 2).
        reason = str(error) if isinstance(error, ToolError) else type(error).__name__
        return shaped({**receipt, "wait_error": reason}), 2
    code = unresolved_code(status)
    value = shaped(bridge.merged(receipt, status))
    if why == "timeout" and owned:
        # The receipt-state is printed now; the job's own thread keeps this process alive until it ends.
        emit(value, options.summary)
        note(OWNER_NOTE.format(job=job_id))
        finish_owned(bridge, job_id)
        return None, code
    return value, code


def main():
    parser = argparse.ArgumentParser(description="Local MCP bridge for VEGAS Pro 23")
    parser.add_argument("--home", help="Absolute queue directory; must match the VEGAS connector")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="Print connector status; exit 0 if ready, busy or rendering, else 2")
    mode.add_argument("--diagnose", action="store_true", help="Print a redacted Markdown report to paste into a bug report")
    mode.add_argument("--storage", action="store_true", help="Print what CutBridge keeps on disk: media cache, mailbox, largest entries of work/, "
                      "and with --folder the workspaces, side files and media outside each folder")
    mode.add_argument("--call", metavar="TOOL", help="Call a tool for local diagnostics")
    mode.add_argument("--list-tools", nargs="?", const="", metavar="TEXT",
                      help="Print the tool names as compact JSON, filtered by TEXT in the name or description; offline, no mailbox")
    mode.add_argument("--describe", nargs="+", metavar="TOOL",
                      help="Print what one or more tools need for a correct call, as compact JSON; offline, no mailbox")
    parser.add_argument("--folder", action="append", default=[], metavar="DIR",
                        help="With --storage: a project folder to audit (repeatable). Its workspaces (the folder itself or a direct child with "
                             "a journal) are read; VEGAS side files and media paths are searched recursively; temporary files are listed "
                             "only directly inside it")
    parser.add_argument("--clean", action="store_true",
                        help="With --storage: delete expired cache files, and in each --folder CutBridge's temporary files older than a day")
    parser.add_argument("--archive", metavar="DIR", help="With --storage and --folder: move old reports (and with --sketches, discarded "
                        "sketches) into DIR. Dry run unless --apply; deletes nothing")
    parser.add_argument("--older-than", type=int, metavar="DAYS", help="With --archive: only items older than DAYS (1 to 3650, default 30)")
    parser.add_argument("--sketches", action="store_true", help="With --archive: also archive sketches of discarded proposals")
    parser.add_argument("--apply", action="store_true", help="With --archive: perform the moves (without it, only the plan is printed)")
    parser.add_argument("--arguments", default="{}", metavar="JSON", help="JSON object for --call")
    parser.add_argument("--arguments-file", metavar="FILE", help="Read the --call arguments from a UTF-8 JSON file")
    parser.add_argument("--wait", action="store_true", help="With --call (or --call cutbridge_job_status): poll the job until it ends; "
                        "exit 0 completed, 1 failed, 2 unresolved. Nothing is submitted twice")
    parser.add_argument("--timeout", type=float, default=120.0, metavar="SECONDS", help="Longest --wait (default 120)")
    parser.add_argument("--return-on-approval", action="store_true",
                        help="With --wait: return at once when a render is held for the user's approval (exit 2, with the held reply)")
    parser.add_argument("--summary", action="store_true",
                        help="With --call: print a compact JSON reply (ids, state, errors, approval, blockers, totals, what was left out)")
    parser.add_argument("--model", help="Optional declared model label for this MCP process; not auto-detected")
    parser.add_argument("--wait-default", type=float, default=20.0, metavar="SECONDS",
                        help="MCP server: how long a VEGAS tool waits for its job before answering (0 to 50, default 20; 0 returns the receipt at once)")
    parser.add_argument("--media-transfer", choices=("none", "session_model", "external_allowed"),
                        help="What CutBridge may send to a model: none (default; images stay files), session_model or external_allowed. "
                             "Overrides CUTBRIDGE_MEDIA_TRANSFER for this process; no tool can change it")
    options = parser.parse_args()
    if options.list_tools is not None or options.describe:
        if options.summary or options.wait or options.return_on_approval or options.call:
            parser.error("--list-tools and --describe take no other mode or wait option")
        return run_offline(options)
    if not 0 <= options.wait_default <= 50:
        parser.error("--wait-default must be between 0 and 50")
    if (options.folder or options.clean) and not options.storage:
        parser.error("--folder and --clean need --storage")
    if options.archive is not None and not (options.storage and options.folder):
        parser.error("--archive needs --storage and --folder")
    if options.clean and options.archive is not None:
        parser.error("--clean and --archive cannot be used together")
    if (options.older_than is not None or options.sketches or options.apply) and options.archive is None:
        parser.error("--older-than, --sketches and --apply need --archive")
    if options.older_than is not None and not 1 <= options.older_than <= 3650:
        parser.error("--older-than must be between 1 and 3650 days")
    if options.summary and not options.call:
        parser.error("--summary needs --call")
    if options.wait and not options.call:
        parser.error("--wait needs --call")
    if options.return_on_approval and not options.wait:
        parser.error("--return-on-approval needs --wait")
    if options.media_transfer:
        os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = options.media_transfer
    from .schemas import ToolError
    # Error text can contain any character; never let a legacy console code page raise while reporting.
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    try:
        code = 0
        if options.status or options.diagnose:
            from .bridge import Bridge
            bridge = Bridge(options.home, create=False)  # a mistyped --home must not create a mailbox
            if options.diagnose:
                from .diagnose import diagnose
                sys.stdout.write(diagnose(bridge))
                return 0
            result = bridge.status()
            code = 0 if result["state"] in READY_STATES else 2
        elif options.storage:
            from .bridge import Bridge
            from .storage import storage
            result = storage(Bridge(options.home, create=False), options.folder, options.clean, options.archive,
                             30 if options.older_than is None else options.older_than, options.sketches, options.apply)
            if any(item["status"].startswith(("failed", "copied_source_kept")) for item in result.get("archive", {}).get("items", [])):
                code = 1
        elif options.call:
            from .bridge import Bridge
            if options.summary:
                from .summary import refusal
                refusal(options.call)  # before the mailbox is touched or anything runs
            bridge = Bridge(options.home)
            result, code = call_tool(options, bridge, parse_arguments(options))
            if result is None:  # printed while the job ran
                return code
        else:
            from .bridge import Bridge
            from .server import MCPServer
            MCPServer(Bridge(options.home), model=options.model, wait_default=options.wait_default).serve()
            return 0
        emit(result, options.summary)
        return code
    except (ToolError, OSError, ValueError, TypeError) as error:
        if isinstance(error, ToolError):
            safe_error = str(error)
        else:  # str(OSError) would include a path; the class and the system's reason are enough.
            reason = getattr(error, "strerror", None)
            safe_error = f"Local operation failed ({type(error).__name__}{': ' + reason if reason else ''})"
        print(safe_error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
