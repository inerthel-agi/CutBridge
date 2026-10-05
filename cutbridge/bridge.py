"""File queue shared with the VEGAS UI-thread extension."""

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid
import math
import stat
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import __version__
from .schemas import MEDIA_EXTENSIONS, MEDIA_TOOLS, ToolError, absolute_path, validate_tool

# Must equal Protocol.Version in vegas/Protocol.cs (a test enforces it).
EXPECTED_CONNECTOR = "0.5.0"
# Oldest connector allowed to run mutations, saves and renders. Not an equality check: a documentation
# bump of EXPECTED_CONNECTOR must not lock everyone out. One place for every action (cancel_render too).
MIN_CONNECTOR = (0, 5, 0)
READ_ACTIONS = frozenset(("get_project", "list_renderers", "list_effects", "probe_media"))
MAX_JSON_BYTES = 262144  # one request file in the mailbox
MAX_LINE_BYTES = 1048576  # one JSON-RPC line on stdin (the connector reads up to 1 MiB too)
MAX_FILE_JSON_BYTES = 16777216


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value):
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def normalize_utc_text(value):
    """Python 3.10 fromisoformat accepts 3 or 6 fractional digits only; .NET writes 7. Always give 6."""
    return re.sub(r"\.(\d+)", lambda match: "." + match.group(1)[:6].ljust(6, "0"), value, count=1).replace("Z", "+00:00")


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError("Invalid UTC timestamp")
    parsed = datetime.fromisoformat(normalize_utc_text(value))
    if parsed.tzinfo is None:
        raise ValueError("UTC timestamp needs a timezone")
    return parsed.astimezone(timezone.utc)


def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError("Non-finite JSON number")

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("Non-finite JSON number")
        return result

    return json.loads(text, object_pairs_hook=pairs, parse_constant=reject_constant,
                      parse_float=finite_float)


@contextmanager
def queue_lock(home):
    """Prevent two independently registered agents from queuing simultaneous jobs."""
    with (home / "submit.lock").open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ToolError("Another agent is submitting a VEGAS job. Inspect status before retrying.") from error
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def read_json(path, max_bytes=MAX_FILE_JSON_BYTES):
    # On Windows, opening a file while the connector's File.Replace swaps it fails with access denied
    # for a few milliseconds. Retry briefly; a lasting permission problem still raises.
    for attempt in range(40):
        try:
            with path.open("rb") as handle:
                data = handle.read(max_bytes + 1)
            break
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.025)
    if len(data) > max_bytes:
        raise ToolError("Bridge JSON exceeds the size limit")
    return strict_json(data.decode("utf-8"))


def write_json(path, value, *, replace=True, max_bytes=MAX_FILE_JSON_BYTES):
    """Write UTF-8 then publish atomically in the same directory."""
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > max_bytes:
        raise ToolError("Bridge JSON exceeds the size limit")
    descriptor, name = tempfile.mkstemp(prefix=".cutbridge-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if replace:
            # A reader holding the file open without delete sharing makes replace fail for a moment.
            for attempt in range(40):
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    if attempt == 39:
                        raise
                    time.sleep(0.025)
        else:
            publish_new(temporary, path)
    finally:
        # After a successful publish a failing cleanup must not turn success into an error.
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def publish_new(temporary, destination):
    """A hard link publishes a complete file without replacing a racing writer.

    Once the link exists the destination is published: removing the temporary name is best effort.
    File systems without hard links (FAT/exFAT) fall back, on Windows only, to os.rename, which
    never replaces an existing file there.
    """
    try:
        os.link(temporary, destination)
    except (FileExistsError, PermissionError):
        raise
    except OSError:
        if os.name != "nt":
            raise
        os.rename(temporary, destination)
        return
    try:
        temporary.unlink()
    except OSError:
        pass


def default_home():
    override = os.environ.get("CUTBRIDGE_HOME")
    if override:
        return absolute_path(override, trusted=True, label="CUTBRIDGE_HOME")
    # The packaged Codex app virtualizes AppData writes, while VEGAS reads the
    # physical directory. A project-local default is visible to both processes.
    return Path(__file__).resolve().parent.parent / "work" / "bridge"


def source_digest():
    """Fingerprint of this package's code, to detect an MCP process older than the files on disk."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


STARTUP_DIGEST = source_digest()


DISCONNECTED_DETAIL = ("In VEGAS open Tools > Extensions > CutBridge (needed after every VEGAS launch); "
                       "if the entry is missing, run scripts/Install-Vegas.ps1.")
SERVER_ROOT = Path(__file__).resolve().parent.parent


def install_command():
    return f'powershell -NoProfile -File "{SERVER_ROOT / "scripts" / "Install-Vegas.ps1"}"'


def documents_dir():
    """The Documents folder .NET calls MyDocuments (it may be redirected, for example to OneDrive)."""
    if os.name == "nt":
        try:
            import ctypes
            buffer = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0:
                return Path(buffer.value)
        except (OSError, AttributeError):
            pass
    return Path.home() / "Documents"


def sidecar_path():
    return documents_dir() / "Vegas Application Extensions" / "CutBridge.home"


# Measured to block VEGAS 23 (docs/agent-usage.md "PNG-in-MOV, QuickTime Animation and VP9 alpha do not open
# and leave a modal dialog"; docs/verification.md). (suffix or None, codec, pix_fmt prefix or None, reason)
KNOWN_BAD_FORMATS = (
    (".mov", "png", None, "PNG video in a MOV does not open in VEGAS 23"),
    (None, "qtrle", None, "QuickTime Animation does not open in VEGAS 23"),
    (None, "vp9", "yuva", "VP9 with alpha does not open in VEGAS 23"),
)


def known_bad_format(suffix, stream):
    for bad_suffix, codec, pix_fmt, reason in KNOWN_BAD_FORMATS:
        if (bad_suffix in (None, suffix) and stream.get("codec") == codec
                and (pix_fmt is None or str(stream.get("pix_fmt", "")).startswith(pix_fmt))):
            return reason
    return None


def version_tuple(value):
    try:
        return tuple(int(part) for part in str(value).split("."))
    except ValueError:
        return ()


def is_reparse(path, metadata=None):
    """Windows junctions and other reparse points are links even on Python 3.10."""
    metadata = metadata or os.lstat(path)
    return stat.S_ISLNK(metadata.st_mode) or bool(getattr(metadata, "st_file_attributes", 0) & 0x400)


class Bridge:
    def __init__(self, home=None, *, create=True):
        self.home = absolute_path(str(home), trusted=True, label="home") if home is not None else default_home()
        self._lock_error = None
        if create:
            self._ensure_dirs()
        self._submit_lock = threading.Lock()
        self._downloads = {}

    def _ensure_dirs(self):
        # Read-only commands (--status, --diagnose) build Bridge(create=False) so a mistyped --home
        # does not create a fake mailbox; anything that writes calls this first.
        for name in ("requests", "processing", "responses"):
            (self.home / name).mkdir(parents=True, exist_ok=True)

    def _connector_holds_lock(self):
        """True while a VEGAS connector holds connector.lock; probed only for a stale heartbeat.

        None means undetermined (self._lock_error says why): only a sharing violation proves a holder.
        """
        self._lock_error = None
        try:
            with (self.home / "connector.lock").open("rb"):
                return False
        except FileNotFoundError:
            return False
        except PermissionError as error:
            if getattr(error, "winerror", None) in (None, 32):
                return True
            self._lock_error = error
            return None
        except OSError as error:
            self._lock_error = error
            return None

    def _unknown_lock_detail(self):
        cause = type(self._lock_error).__name__ if self._lock_error is not None else "unknown error"
        return f"Cannot determine whether VEGAS is running ({cause}). Do not resubmit; check VEGAS and connector.lock."

    def _liveness(self):
        """Connector liveness for a non-terminal job, or None when the heartbeat is fresh.

        It never calls status(): status -> _active_vegas_job -> job_status would recurse.
        """
        try:
            heartbeat = read_json(self.home / "heartbeat.json")
            age = (utc_now() - parse_time(heartbeat["updated_utc"])).total_seconds()
        except (OSError, ValueError, TypeError, KeyError, ToolError):
            age = None
        if age is not None and -2 <= age <= 10:
            return None
        extra = {"heartbeat_age_seconds": None if age is None else round(age, 3)}
        holds = self._connector_holds_lock()
        if holds is False:
            extra.update(connector_state="interrupted", detail=(
                "No fresh heartbeat and the connector is not running. Stop polling and ask the user to restart VEGAS; "
                "the job will be reported failed, not replayed."))
        elif holds is None:
            extra.update(connector_state="uncertain", detail=self._unknown_lock_detail())
        else:
            extra.update(connector_state="uncertain", detail=(
                "No fresh heartbeat but VEGAS still holds the connector (render, modal dialog or freeze). "
                "Keep polling slowly or check VEGAS; this is not proof of progress."))
        return extra

    def _with_liveness(self, response):
        """A non-terminal reply is never proof of progress without a fresh heartbeat; state is unchanged."""
        if response.get("state") in ("running", "pending") and response.get("kind") != "asset_download":
            extra = self._liveness()
            if extra:
                return {**response, **extra}
        return response

    def _version_note(self, version):
        connector, expected = version_tuple(version), version_tuple(EXPECTED_CONNECTOR)
        if connector and connector < expected:
            return f"VEGAS connector {version} is older than this server's {EXPECTED_CONNECTOR}: close VEGAS, then run {install_command()}"
        if connector and connector > expected:
            return (f"VEGAS connector {version} is newer than this server's {EXPECTED_CONNECTOR}: update this CutBridge checkout "
                    "and restart the client's CutBridge MCP connection.")
        return f"VEGAS connector version {version!r} is not recognised; this server expects {EXPECTED_CONNECTOR}."

    def status(self):
        """States: ready, busy, rendering, uncertain, interrupted, disconnected.

        A stale heartbeat alone never proves failure: a synchronous render or a
        modal VEGAS dialog can stop UI timers while the job is still running.
        """
        result = {"home": str(self.home), "online": False, "busy": False, "state": "disconnected",
                  "heartbeat_age_seconds": None, "connector": None, "server": self._server_info()}
        mismatch = self._home_mismatch()
        if mismatch:
            result["home_mismatch"] = mismatch
        active = self._active_vegas_job(details=True)
        if active:
            result["active_job"] = active
        try:
            heartbeat = read_json(self.home / "heartbeat.json")
            age = (utc_now() - parse_time(heartbeat["updated_utc"])).total_seconds()
        except FileNotFoundError:
            result["detail"] = DISCONNECTED_DETAIL
            if not self.home.is_dir() or not (self.home / "connector.lock").exists():
                result["detail"] += " This directory has never been used by a connector."
            if active:
                result["state"] = "interrupted"
                result["detail"] = "The connector stopped while a job was queued or running. It is reported failed, never replayed, only if it was already claimed (in processing) when the extension restarts; a request still queued is refused as stale."
            return result
        except (OSError, ValueError, TypeError, KeyError, ToolError) as error:
            result["state"] = "uncertain"
            result["detail"] = (f"Heartbeat is unreadable or invalid ({type(error).__name__} reading heartbeat.json). "
                                "Do not resubmit; check VEGAS and the connector.")
            return result
        result["heartbeat_age_seconds"] = round(age, 3)
        result["connector"] = heartbeat
        if isinstance(heartbeat, dict) and heartbeat.get("version") != EXPECTED_CONNECTOR:
            result["version_mismatch"] = self._version_note(heartbeat.get("version"))
        result["busy"] = heartbeat.get("busy") is True
        result["online"] = heartbeat.get("connector") == "VEGAS" and -2 <= age <= 10
        for key in ("project_token", "render_percent", "interrupted_jobs"):
            if heartbeat.get(key) is not None:
                result[key] = heartbeat[key]
        rendering = heartbeat.get("state") == "rendering" or (active or {}).get("action") == "render"
        if result["online"]:
            result["state"] = "rendering" if rendering else "busy" if result["busy"] or active else "ready"
            if not active and heartbeat.get("action") in ("vegas_ui", "vegas_operation"):
                result["detail"] = "VEGAS is busy with its own render or operation; queued requests wait."
            return result
        holds = self._connector_holds_lock()
        if holds is False:
            result["state"] = "interrupted" if active else "disconnected"
            result["detail"] = ("VEGAS or the extension stopped without cleanup. A running job has unknown effects and is never replayed; restart the extension, then inspect."
                                if active else "The connector is not running. " + DISCONNECTED_DETAIL)
        elif holds is None:
            result["state"] = "uncertain"
            result["detail"] = self._unknown_lock_detail()
        elif rendering:
            result["state"] = "rendering"
            result["detail"] = "Heartbeat is stale during a render. This is not evidence of failure; poll the render job."
        else:
            result["state"] = "uncertain"
            result["detail"] = "VEGAS holds the connector but stopped refreshing it (modal dialog, long operation or freeze). Do not resubmit; poll the job or check VEGAS."
        return result

    def _home_mismatch(self):
        """The extension reads its mailbox from CutBridge.home; report when it differs from ours.

        Skipped when CUTBRIDGE_HOME is set (both processes honour it, and the sidecar is then unused).
        """
        if os.environ.get("CUTBRIDGE_HOME"):
            return None
        try:
            text = sidecar_path().read_text("utf-8").strip()
        except (OSError, UnicodeError):
            return None
        same = os.path.normcase(os.path.normpath(text)) == os.path.normcase(os.path.normpath(str(self.home)))
        return None if same else {"server_home": str(self.home), "extension_home": text,
                                  "detail": "The VEGAS extension watches a different folder. Run scripts/Install-Vegas.ps1 from this CutBridge folder and restart the extension."}

    @staticmethod
    def _server_info():
        info = {"version": __version__, "expected_connector": EXPECTED_CONNECTOR, "root": str(SERVER_ROOT)}
        try:
            info["restart_needed"] = source_digest() != STARTUP_DIGEST
        except OSError:
            info["restart_needed"] = None
        if info["restart_needed"]:
            info["detail"] = ("This MCP server process runs older CutBridge code than the files on disk, so its tool list is outdated. "
                              "Restart the client's CutBridge MCP connection.")
        return info

    def cancel_render(self, job_id):
        """Drop cancel/<job_id> for the connector, which checks it on each render progress event."""
        status = self.job_status(job_id)
        action = status.get("action") or (status.get("result") or {}).get("action")
        if status["state"] != "running" or action != "render":
            raise ToolError("Only a running render job can be cancelled. Nothing was requested.")
        try:
            version = read_json(self.home / "heartbeat.json").get("version")
        except (OSError, ValueError, ToolError, AttributeError):
            version = None
        if version_tuple(version) < MIN_CONNECTOR:
            raise ToolError(f"The running VEGAS connector ({version}) cannot cancel renders. Cancel it in the VEGAS render dialog.")
        self._ensure_dirs()
        directory = self.home / "cancel"
        directory.mkdir(exist_ok=True)
        (directory / job_id).touch()
        return {"job_id": job_id, "state": "cancel_requested",
                "next": "Poll cutbridge_job_status: the render job ends failed and reports whether its partial file was removed."}

    def _active_vegas_job(self, details=False):
        for directory in ("requests", "processing"):
            for path in (self.home / directory).glob("*.json"):
                if len(path.stem) != 32:
                    continue
                try:
                    status = self.job_status(path.stem)
                except ToolError:
                    continue
                if status["state"] in ("pending", "running"):
                    if not details:
                        return path.stem
                    # A running reply carries the action in its result; a pending request at top level.
                    action = status.get("action") or (status.get("result") or {}).get("action")
                    return {"job_id": path.stem, "state": status["state"], "action": action}
        return None

    def submit(self, action, params):
        self._ensure_dirs()
        with self._submit_lock, queue_lock(self.home):
            status = self.status()
            # Older connectors publish idle just after the terminal reply; allow that short window.
            deadline = time.monotonic() + 2
            while status["busy"] and "active_job" not in status and time.monotonic() < deadline:
                time.sleep(0.1)
                status = self.status()
            if not status["online"]:
                raise ToolError(f"VEGAS connector is {status['state']}. {status.get('detail', 'Inspect cutbridge_status.')} Nothing was queued.")
            version = (status.get("connector") or {}).get("version")
            if action not in READ_ACTIONS and version_tuple(version) < MIN_CONNECTOR:
                raise ToolError(f"VEGAS connector {version if version else '(unknown version)'} is too old to run {action} "
                                f"(needs {'.'.join(map(str, MIN_CONNECTOR))} or later). Close VEGAS, run {install_command()}, "
                                "and restart the extension. Nothing was queued.")
            if status["busy"]:
                if (status.get("connector") or {}).get("action") in ("vegas_ui", "vegas_operation"):
                    raise ToolError("VEGAS is busy with its own render or operation (not a CutBridge job). Wait for it to finish, then submit again. Nothing was queued.")
                raise ToolError("VEGAS connector is busy. Poll the current job before submitting another.")
            active = self._active_vegas_job()
            if active:
                raise ToolError(f"VEGAS job {active} is still active. Poll it before submitting another.")
            job_id = uuid.uuid4().hex
            now = utc_now()
            request = {"id": job_id, "created_utc": timestamp(now),
                       "expires_utc": timestamp(now + timedelta(seconds=120)),
                       "action": action, "params": params}
            write_json(self.home / "requests" / f"{job_id}.json", request, replace=False,
                       max_bytes=MAX_JSON_BYTES)
            receipt = {"job_id": job_id, "state": "pending", "action": action,
                       "expires_utc": request["expires_utc"],
                       "next": "Poll cutbridge_job_status. Do not submit another VEGAS job until this one finishes."}
            if "version_mismatch" in status:
                receipt["version_mismatch"] = status["version_mismatch"]
            return receipt

    def job_status(self, job_id):
        validate_tool("cutbridge_job_status", {"job_id": job_id})
        response = self._job_response(job_id)
        if response is not None:
            return self._with_liveness(response)
        # Follow the file's own path: requests -> processing (atomic rename) -> responses (written
        # before the processing file is deleted). Checking in that order cannot miss a moving job.
        for directory, state in (("requests", "pending"), ("processing", "running")):
            path = self.home / directory / f"{job_id}.json"
            try:
                request = read_json(path)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError) as error:
                raise ToolError(f"Cannot read job request ({type(error).__name__})") from error
            if not isinstance(request, dict) or request.get("id") != job_id:
                raise ToolError("Invalid job request")
            if state == "pending":
                try:
                    expired = utc_now() >= parse_time(request["expires_utc"])
                except (KeyError, ValueError, TypeError) as error:
                    raise ToolError("Invalid job expiry") from error
                if expired:
                    return {"id": job_id, "state": "failed", "error": (
                        "Request expired before execution; no VEGAS action was started. Check cutbridge_status, re-read the project "
                        "with vegas_get_project, then submit a fresh job if it is still wanted. It is never replayed automatically.")}
            return self._with_liveness({"id": job_id, "state": state, "action": request.get("action"),
                                        "detail": "Poll again; never infer completion from heartbeat age."})
        response = self._job_response(job_id)
        if response is not None:
            return self._with_liveness(response)
        raise ToolError(f"Unknown job: {job_id}")

    def wait(self, job_id, timeout=120.0, interval=0.5):
        """Poll until the job is terminal, the connector is gone, or the timeout passes; returns the last status."""
        deadline = time.monotonic() + timeout
        while True:
            status = self.job_status(job_id)
            if (status["state"] in ("completed", "failed") or status.get("connector_state") == "interrupted"
                    or time.monotonic() >= deadline):
                return status
            time.sleep(interval)

    def _job_response(self, job_id):
        try:
            response = read_json(self.home / "responses" / f"{job_id}.json")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as error:
            raise ToolError(f"Cannot read connector response ({type(error).__name__})") from error
        if not isinstance(response, dict) or response.get("id") != job_id or response.get("state") not in ("running", "completed", "failed"):
            raise ToolError("Invalid connector response")
        from .assets import download_job_state
        return download_job_state(response, self._downloads.get(job_id), self.home / "responses" / f"{job_id}.json")

    def list_media(self, directory, recursive=False):
        from .media import list_media
        return list_media(directory, recursive)

    def download(self, arguments):
        from .assets import DOWNLOAD_TIMEOUT, run_download, validate_url
        validate_url(arguments["url"])
        self._ensure_dirs()
        self._downloads = {key: thread for key, thread in self._downloads.items() if thread.is_alive()}
        if len(self._downloads) >= 2:
            raise ToolError("Two downloads are active. Poll them before submitting another.")
        job_id = uuid.uuid4().hex
        response = self.home / "responses" / f"{job_id}.json"
        started = utc_now()
        write_json(response, {"id": job_id, "state": "running", "kind": "asset_download",
                             "owner_pid": os.getpid(), "started_utc": timestamp(started),
                             "expires_utc": timestamp(started + timedelta(seconds=DOWNLOAD_TIMEOUT + 15))},
                   replace=False)

        def run():
            run_download(response, job_id, arguments)

        thread = threading.Thread(target=run, name=f"cutbridge-download-{job_id}", daemon=False)
        self._downloads[job_id] = thread
        thread.start()
        return {"job_id": job_id, "state": "running", "next": "Poll cutbridge_job_status for downloaded file and metadata."}

    def format_problems(self, paths):
        """(refusals, warnings) for formats measured to block VEGAS with a modal dialog (docs/verification.md).

        Silent when ffprobe is missing or fails: the connector's own checks still apply.
        """
        from . import media
        refusals, warnings = [], []
        cache = self.home.parent / "media-cache"
        for path in paths:
            try:
                meta = media.info(Path(path), cache)
            except Exception:
                continue
            for stream in meta.get("streams", []):
                if stream.get("type") != "video":
                    continue
                reason = known_bad_format(Path(path).suffix.lower(), stream)
                if reason:
                    refusals.append(f"{path}: {reason}")
                elif stream.get("codec") == "prores" and str(stream.get("pix_fmt", "")).startswith("yuva"):
                    warnings.append(f"{path}: ProRes 4444 with alpha worked for a few overlays but seven full-frame clips crashed VEGAS 23; prefer transparent PNG stills.")
        return refusals, warnings

    def call(self, name, arguments):
        arguments = validate_tool(name, arguments)
        if name in ("vegas_add_clips", "vegas_probe_media"):
            paths = [clip["path"] for clip in arguments["clips"]] if name == "vegas_add_clips" else arguments["paths"]
            refusals, warnings = self.format_problems(paths)
            if refusals:
                raise ToolError("Refused before VEGAS: these formats open a modal dialog and block the connector. " + " | ".join(refusals))
            receipt = self.submit(name.removeprefix("vegas_"), arguments)
            if warnings:
                receipt["warnings"] = warnings
            return receipt
        if name == "cutbridge_report_session":
            raise ToolError("Session identity requires an initialized MCP connection, not a one-shot CLI call")
        if name == "cutbridge_status":
            return self.status()
        if name == "cutbridge_job_status":
            return self.job_status(arguments["job_id"])
        if name == "cutbridge_list_media":
            return self.list_media(**arguments)
        if name == "cutbridge_download_asset":
            return self.download(arguments)
        if name == "vegas_cancel_render":
            return self.cancel_render(arguments["job_id"])
        if name in MEDIA_TOOLS:
            from . import media  # synchronous: it never touches the VEGAS queue
            return media.call(self.home.parent / "media-cache", name, arguments)
        return self.submit(name.removeprefix("vegas_"), arguments)
