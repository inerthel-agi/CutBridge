"""`python -m cutbridge --diagnose`: a Markdown report that is safe to paste into a bug report."""

import os
from pathlib import Path
import platform
import re
import shutil
import sys

from . import __version__
from .bridge import EXPECTED_CONNECTOR, SERVER_ROOT, read_json
from .schemas import ToolError


def redactor(home):
    """Replace the mailbox, the CutBridge checkout and the user's profile folder with placeholders."""
    pairs = [(home, "<mailbox>"), (SERVER_ROOT, "<cutbridge>"), (Path(os.path.expanduser("~")), "%USERPROFILE%")]

    def redact(text):
        for path, name in pairs:
            for variant in {str(path), path.as_posix()}:
                text = re.sub(re.escape(variant), lambda _: name, text, flags=re.IGNORECASE)
        return text
    return redact


def failed_jobs(home, limit=5):
    """Most recent failed replies as (id, action, error); the error texts come from the connector."""
    try:
        files = sorted((home / "responses").glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)[:200]
    except OSError:
        return []
    found = []
    for path in files:
        try:
            reply = read_json(path, 1048576)
        except (OSError, ValueError, ToolError):
            continue
        if isinstance(reply, dict) and reply.get("state") == "failed":
            action = (reply.get("result") or {}).get("action") if isinstance(reply.get("result"), dict) else None
            found.append((str(reply.get("id", path.stem)), action, str(reply.get("error", ""))[:300]))
            if len(found) == limit:
                break
    return found


def diagnose(bridge):
    redact = redactor(bridge.home)
    status = bridge.status()
    connector = status.get("connector") if isinstance(status.get("connector"), dict) else {}
    lines = ["## CutBridge diagnostics", "",
             f"- CutBridge server: {__version__} (expects connector {EXPECTED_CONNECTOR})",
             f"- Python: {sys.version.split()[0]} on {platform.platform()}",
             f"- FFmpeg: {'found' if shutil.which('ffmpeg') else 'not found'}; FFprobe: {'found' if shutil.which('ffprobe') else 'not found'}",
             f"- Connector state: {status['state']}; heartbeat age: {status['heartbeat_age_seconds']} s; connector version: {connector.get('version')}",
             f"- CUTBRIDGE_HOME set: {'yes' if os.environ.get('CUTBRIDGE_HOME') else 'no'}; "
             f"extension and server folders differ: {'yes' if 'home_mismatch' in status else 'no'}"]
    for key in ("detail", "version_mismatch"):
        if status.get(key):
            lines.append(f"- {key}: {redact(str(status[key]))}")
    from .context import clean   # paths of media and anything that looks like a key are replaced too: an error text quotes what the job was given
    plain = lambda text: "".join(char if char.isprintable() else " " for char in clean(redact(text), 300))
    failures = failed_jobs(bridge.home)
    lines += ["", "### Recent failed jobs"]
    lines += [f"- {job_id} ({action or 'unknown action'}): {plain(error)}" for job_id, action, error in failures] or ["- none"]
    return "\n".join(lines) + "\n"
