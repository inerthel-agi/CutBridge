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

from .bridge import Bridge, strict_json
from .diagnose import diagnose
from .schemas import ToolError
from .server import MCPServer

# Exit codes: 0 success, 1 failed, 2 not ready (--status) or not finished (--wait), 3 unsupported Python.
READY_STATES = ("ready", "busy", "rendering")


def parse_arguments(options):
    """JSON object for --call, from --arguments or --arguments-file, with a useful message on failure."""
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
    except ValueError as error:
        raise ToolError(f"--arguments is not acceptable JSON: {error}") from error


def main():
    parser = argparse.ArgumentParser(description="Local MCP bridge for VEGAS Pro 23")
    parser.add_argument("--home", help="Absolute queue directory; must match the VEGAS connector")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="Print connector status; exit 0 if ready, busy or rendering, else 2")
    mode.add_argument("--diagnose", action="store_true", help="Print a redacted Markdown report to paste into a bug report")
    mode.add_argument("--storage", action="store_true", help="Print what CutBridge keeps on disk: media cache, mailbox, largest entries of work/, "
                      "and with --folder the workspaces, side files and media outside each folder")
    mode.add_argument("--call", metavar="TOOL", help="Call a tool for local diagnostics")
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
    parser.add_argument("--wait", action="store_true", help="With --call: poll the queued job; exit 0 completed, 1 failed, 2 unresolved")
    parser.add_argument("--timeout", type=float, default=120.0, metavar="SECONDS", help="Longest --wait (default 120)")
    parser.add_argument("--model", help="Optional declared model label for this MCP process; not auto-detected")
    parser.add_argument("--wait-default", type=float, default=20.0, metavar="SECONDS",
                        help="MCP server: how long a VEGAS tool waits for its job before answering (0 to 50, default 20; 0 returns the receipt at once)")
    parser.add_argument("--media-transfer", choices=("none", "session_model", "external_allowed"),
                        help="What CutBridge may send to a model: none (default; images stay files), session_model or external_allowed. "
                             "Overrides CUTBRIDGE_MEDIA_TRANSFER for this process; no tool can change it")
    options = parser.parse_args()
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
    if options.media_transfer:
        os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = options.media_transfer
    # Error text can contain any character; never let a legacy console code page raise while reporting.
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    try:
        code = 0
        if options.status or options.diagnose:
            bridge = Bridge(options.home, create=False)  # a mistyped --home must not create a mailbox
            if options.diagnose:
                sys.stdout.write(diagnose(bridge))
                return 0
            result = bridge.status()
            code = 0 if result["state"] in READY_STATES else 2
        elif options.storage:
            from .storage import storage
            result = storage(Bridge(options.home, create=False), options.folder, options.clean, options.archive,
                             30 if options.older_than is None else options.older_than, options.sketches, options.apply)
            if any(item["status"].startswith(("failed", "copied_source_kept")) for item in result.get("archive", {}).get("items", [])):
                code = 1
        elif options.call:
            bridge = Bridge(options.home)
            result = bridge.call(options.call, parse_arguments(options))
            if options.call == "cutbridge_download_asset":
                # A one-shot CLI remains alive for its own download, then prints the terminal result.
                while result["state"] == "running":
                    time.sleep(0.1)
                    result = bridge.job_status(result.get("job_id", result.get("id")))
            elif options.wait and result.get("job_id") and result.get("state") == "pending":
                result = bridge.wait(result["job_id"], options.timeout)
            if result.get("state") == "failed":
                code = 1
            elif options.wait and result.get("state") in ("pending", "running"):
                code = 2
            elif result.get("state") == "pending" and result.get("job_id"):
                print(f"Job {result['job_id']} is queued, not finished. Poll it: --call cutbridge_job_status "
                      "--arguments-file FILE (with {\"job_id\": ...}), or rerun with --wait.", file=sys.stderr)
        else:
            MCPServer(Bridge(options.home), model=options.model, wait_default=options.wait_default).serve()
            return 0
        # ASCII escapes keep the output intact whatever the console code page or PowerShell decoding.
        sys.stdout.write(json.dumps(result, ensure_ascii=True, allow_nan=False, indent=2) + "\n")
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
