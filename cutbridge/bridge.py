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
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from . import __version__
from .schemas import AUTHORED_TOOLS, EDITORIAL, MEDIA_EXTENSIONS, MEDIA_TOOLS, SERVER_ROOT, ToolError, absolute_path, create_project_folder, inside_dir, validate_tool

# Must equal Protocol.Version in vegas/Protocol.cs (a test enforces it).
EXPECTED_CONNECTOR = "1.5.0"
# Oldest connector allowed to run mutations, saves and renders. Not an equality check: a documentation
# bump of EXPECTED_CONNECTOR must not lock everyone out. One place for every action (cancel_render too).
MIN_CONNECTOR = (0, 5, 0)
READ_ACTIONS = frozenset(("get_project", "list_renderers", "list_effects", "probe_media", "snapshot", "preflight", "preview_batch"))
FILTERED_READS = (1, 4, 0)  # first connector that knows get_project summary and event_ids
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
def file_lock(path, timeout=0.0):
    """Exclusive lock on the first byte of `path`, across processes; TimeoutError while another holder keeps it."""
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            handle.seek(0)
            try:
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{path.name} is held by another process") from error
                time.sleep(0.01)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def queue_lock(home):
    """Prevent two independently registered agents from queuing simultaneous jobs."""
    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(home / "submit.lock"))
        except TimeoutError as error:
            raise ToolError("Another agent is submitting a VEGAS job. Inspect status before retrying.") from error
        yield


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
        raise ToolError(f"Bridge JSON exceeds the size limit ({len(payload)} bytes, at most {max_bytes}). Nothing was written.")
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


MEDIA_TRANSFER = ("none", "session_model", "external_allowed")


def media_transfer():
    """(setting, note): what CutBridge may send to a model, the user's choice at server start (--media-transfer or
    CUTBRIDGE_MEDIA_TRANSFER), none by default. Read from this process's environment only: no tool changes it. An unknown
    value counts as none. It governs what CutBridge returns inline, never what an agent does with its own tools."""
    value = os.environ.get("CUTBRIDGE_MEDIA_TRANSFER", "").strip().lower() or "none"
    if value in MEDIA_TRANSFER:
        return value, None
    return "none", f"CUTBRIDGE_MEDIA_TRANSFER {value!r} is not one of {', '.join(MEDIA_TRANSFER)}; none applies."


def default_home():
    override = os.environ.get("CUTBRIDGE_HOME")
    if override:
        return absolute_path(override, trusted=True, label="CUTBRIDGE_HOME")
    # The packaged Codex app virtualizes AppData writes, while VEGAS reads the
    # physical directory. A project-local default is visible to both processes.
    return Path(__file__).resolve().parent.parent / "work" / "bridge"


def user_folder():
    """CutBridge's own folder in the user's profile: the default media cache and the live scripts' files. Not in AppData:
    packaged clients redirect writes there, and VEGAS, which writes the snapshots, would see another directory."""
    return Path.home() / "CutBridge"


def source_digest():
    """Fingerprint of this package's code, to detect an MCP process older than the files on disk."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


STARTUP_DIGEST = source_digest()


DISCONNECTED_DETAIL = ("In VEGAS open Tools > Extensions > CutBridge (needed after every VEGAS launch); "
                       "if the entry is missing, run scripts/Install-Vegas.ps1.")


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
        self._interpolations = {}
        self._bakes = {}
        self._checks = {}
        self._profiles = {}
        self._audits = {}
        self._analyses = {}
        self._progress = {}      # job id -> latest {stage, fraction} of a running interpolation or bake (in this process only)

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
        from .assets import BACKGROUND_KINDS
        if response.get("state") in ("running", "pending") and response.get("kind") not in BACKGROUND_KINDS:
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
        """States: ready, busy, rendering, awaiting_approval, uncertain, interrupted, disconnected.

        A stale heartbeat alone never proves failure: a synchronous render or a
        modal VEGAS dialog can stop UI timers while the job is still running.
        """
        transfer, note = media_transfer()
        result = {"home": str(self.home), "online": False, "busy": False, "state": "disconnected",
                  "heartbeat_age_seconds": None, "connector": None, "server": self._server_info(), "media_transfer": transfer}
        if note:
            result["media_transfer_note"] = note
        try:
            result["cache_dir"] = str(self.media_cache())
        except (ToolError, RuntimeError) as error:   # a wrong setting is reported here and refused by the tools that need the cache
            result["cache_error"] = str(error)
        active = self._active_vegas_job(details=True)
        if active:
            result["active_job"] = active
        heartbeat = None
        try:
            heartbeat = read_json(self.home / "heartbeat.json")
            age = (utc_now() - parse_time(heartbeat["updated_utc"])).total_seconds()
        except FileNotFoundError:
            mismatch = self._home_mismatch()
            if mismatch:
                result["home_mismatch"] = mismatch
            result["detail"] = DISCONNECTED_DETAIL
            if not self.home.is_dir() or not (self.home / "connector.lock").exists():
                result["detail"] += " This directory has never been used by a connector."
            if active:
                result["state"] = "interrupted"
                result["detail"] = "The connector stopped while a job was queued or running. It is reported failed, never replayed, only if it was already claimed (in processing) when the extension restarts; a request still queued is refused as stale."
            return result
        except (OSError, ValueError, TypeError, KeyError, ToolError) as error:
            mismatch = self._home_mismatch(heartbeat)
            if mismatch:
                result["home_mismatch"] = mismatch
            result["state"] = "uncertain"
            result["detail"] = (f"Heartbeat is unreadable or invalid ({type(error).__name__} reading heartbeat.json). "
                                "Do not resubmit; check VEGAS and the connector.")
            return result
        result["heartbeat_age_seconds"] = round(age, 3)
        result["online"] = heartbeat.get("connector") == "VEGAS" and -2 <= age <= 10
        mismatch = self._home_mismatch(heartbeat, online=result["online"])
        if mismatch:
            result["home_mismatch"] = mismatch
        rendering = (heartbeat.get("connector") == "VEGAS" and heartbeat.get("state") == "rendering") or (active or {}).get("action") == "render"
        if result["online"]:
            result["connector"] = heartbeat
            if heartbeat.get("version") != EXPECTED_CONNECTOR:
                result["version_mismatch"] = self._version_note(heartbeat.get("version"))
            result["busy"] = heartbeat.get("busy") is True
            for key in ("project_token", "render_percent", "interrupted_jobs", "export_mode", "encoder_preference", "interpolation", "close_media_on_focus_loss", "external_title"):
                if heartbeat.get(key) is not None:
                    result[key] = heartbeat[key]
            dialogs = self._normalize_dialogs(heartbeat.get("modal_dialogs"))
            if dialogs:
                result["modal_dialogs"] = dialogs
            if heartbeat.get("close_media_on_focus_loss") is True:
                result["media_warning"] = ("VEGAS closes media files when it is not the active application, so edits can fail with "
                                           "\"VEGAS cannot read media\". Ask the user to turn on Keep media open in the CutBridge panel (it stays on across restarts).")
            if heartbeat.get("state") == "awaiting_approval":
                result["state"] = "awaiting_approval"
                result["approval"] = heartbeat.get("approval")
                result["detail"] = ("A render waits for the user to press Export or Refuse in the CutBridge panel (Auto export is off). "
                                    "Nothing is rendered yet; tell the user and keep polling the job slowly.")
                return result
            result["state"] = "rendering" if rendering else "busy" if result["busy"] or active else "ready"
            if not active and heartbeat.get("action") in ("vegas_ui", "vegas_operation"):
                ext_title = heartbeat.get("external_title")
                suffix = f" Main window: {ext_title.strip()}." if isinstance(ext_title, str) and ext_title.strip() else ""
                result["detail"] = f"VEGAS is busy with its own render or operation; queued requests wait.{suffix}"
            if dialogs:
                dialog_note = f"VEGAS has an open dialog: {', '.join(dialogs)}."
                result["detail"] = f"{result['detail']} {dialog_note}" if "detail" in result else dialog_note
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
            dialogs = self._process_modal_dialogs(heartbeat.get("process_id"))
            if dialogs:
                result["modal_dialogs"] = dialogs
                result["detail"] = f"Heartbeat is stale during a render; open dialog(s): {', '.join(dialogs)}. Check VEGAS; poll the render job."
            else:
                result["detail"] = "Heartbeat is stale during a render. This is not evidence of failure; poll the render job."
        else:
            result["state"] = "uncertain"
            dialogs = self._process_modal_dialogs(heartbeat.get("process_id"))
            if dialogs:
                result["modal_dialogs"] = dialogs
                result["detail"] = f"VEGAS holds the connector and stopped refreshing it; open dialog(s): {', '.join(dialogs)}. Close the dialog in VEGAS; do not resubmit, poll the job or check VEGAS."
            else:
                result["detail"] = "VEGAS holds the connector but stopped refreshing it (modal dialog, long operation or freeze). Do not resubmit; poll the job or check VEGAS."
        return result

    @staticmethod
    def _normalize_dialogs(raw):
        if not isinstance(raw, list):
            return []
        return [item.strip() for item in raw if isinstance(item, str) and item.strip()][:8]

    @staticmethod
    def _modal_dialog_titles(windows):
        """Titles of the dialogs that block VEGAS among its visible top-level windows (class, title, enabled).

        Same rule as the connector's Protocol.IsModalDialogWindow: a Win32 #32770 dialog always counts; a WPF window
        (Missing Media in VEGAS 23) counts while it is enabled, titled, not a progress window ("Writing MP4 File: 36%")
        and the VEGAS main window is disabled.
        """
        main_enabled = all(enabled for cls, _title, enabled in windows if cls.startswith("Vegas.Class"))
        found = []
        for cls, title, enabled in windows:
            if cls == "#32770":
                found.append(title or "(untitled dialog)")
            elif cls.startswith("HwndWrapper[") and enabled and not main_enabled and title and not re.search(r"\d\s?%$", title):
                found.append(title)
        return found[:8]

    @staticmethod
    def _process_modal_dialogs(pid):
        """Return titles of the visible dialogs that block VEGAS (process pid) without sending cross-thread messages."""
        if os.name != "nt" or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return []
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
            user32.EnumWindows.restype = wintypes.BOOL
            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.IsWindowVisible.restype = wintypes.BOOL
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowThreadProcessId.restype = wintypes.DWORD
            user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetClassNameW.restype = ctypes.c_int
            user32.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.InternalGetWindowText.restype = ctypes.c_int
            user32.IsWindowEnabled.argtypes = [wintypes.HWND]
            user32.IsWindowEnabled.restype = wintypes.BOOL
            windows = []

            def callback(hwnd, _lparam):
                if len(windows) >= 64 or not user32.IsWindowVisible(hwnd):
                    return len(windows) < 64
                owner = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value != pid:
                    return True
                cls_buf = ctypes.create_unicode_buffer(32)
                if not user32.GetClassNameW(hwnd, cls_buf, 32):
                    return True
                title_buf = ctypes.create_unicode_buffer(128)
                length = user32.InternalGetWindowText(hwnd, title_buf, 128)
                title = title_buf.value[:length].strip() if length > 0 else ""
                windows.append((cls_buf.value, title, bool(user32.IsWindowEnabled(hwnd))))
                return True

            user32.EnumWindows(WNDENUMPROC(callback), 0)
            return Bridge._modal_dialog_titles(windows)
        except Exception:
            return []

    @staticmethod
    def _same_path(first, second):
        return os.path.normcase(os.path.normpath(first)) == os.path.normcase(os.path.normpath(second))

    def _home_mismatch(self, heartbeat=None, *, online=False):
        """Report when CutBridge.home or heartbeat.json disagrees with this server's mailbox.

        CutBridge.home is skipped when CUTBRIDGE_HOME is set (both processes honour it, and the sidecar is then unused);
        an unreadable sidecar is reported rather than silenced. heartbeat["home"] is always checked when present.
        """
        server_home = str(self.home)
        extension_home = None
        sidecar_error = None
        if not os.environ.get("CUTBRIDGE_HOME"):
            try:
                text = sidecar_path().read_text("utf-8").strip()
            except FileNotFoundError:
                pass
            except (OSError, UnicodeError) as error:
                sidecar_error = f"{type(error).__name__}: {error}"
            else:
                if not text or not self._same_path(text, server_home):
                    extension_home = text
        heartbeat_home = None
        if isinstance(heartbeat, dict):
            raw_home = heartbeat.get("home")
            if isinstance(raw_home, str) and raw_home.strip():
                candidate = raw_home.strip()
                if not self._same_path(candidate, server_home):
                    heartbeat_home = candidate
        if extension_home is None and sidecar_error is None and heartbeat_home is None:
            return None
        mismatch = {"server_home": server_home}
        parts = []
        if heartbeat_home is not None:
            mismatch["heartbeat_home"] = heartbeat_home
            parts.append(f"The running VEGAS connector reports a different mailbox ({heartbeat_home}) than this server ({server_home})."
                         if online else
                         f"The stale heartbeat.json in this folder was written for another mailbox ({heartbeat_home}); "
                         "this folder appears to have been moved or copied.")
        if extension_home is not None:
            mismatch["extension_home"] = extension_home
            parts.append("The VEGAS extension watches a different folder. Run scripts/Install-Vegas.ps1 from this CutBridge folder and restart the extension.")
        if sidecar_error is not None:
            mismatch["sidecar_error"] = sidecar_error
            parts.append(f"CutBridge.home could not be read ({sidecar_error}). Run scripts/Install-Vegas.ps1 from this CutBridge folder or check the file's permissions and encoding.")
        mismatch["detail"] = " ".join(parts)
        return mismatch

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

    def submit(self, action, params, busy_wait=0.0):
        """Queue one VEGAS job, or refuse with nothing queued.

        busy_wait is one deadline, counted from this call: while VEGAS is busy without a CutBridge job (its own render
        or operation, or an older connector that publishes idle just after its terminal reply) the wait happens before
        any request exists and outside the submit locks. Nothing is waited for under the locks, and with a positive
        budget no request is written once the deadline has passed (status reads and lock acquisition included).
        """
        self._ensure_dirs()
        deadline = time.monotonic() + busy_wait
        while time.monotonic() < deadline:
            status = self.status()
            if not status["online"] or not status["busy"] or "active_job" in status:   # a CutBridge job is never waited for here
                break
            if status.get("modal_dialogs"):   # VEGAS waits for the user's answer, which no wait here brings
                break
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
        with self._submit_lock, queue_lock(self.home):
            status = self.status()
            if not status["online"]:
                raise ToolError(f"VEGAS connector is {status['state']}. {status.get('detail', 'Inspect cutbridge_status.')} Nothing was queued.")
            version = (status.get("connector") or {}).get("version")
            if action not in READ_ACTIONS and version_tuple(version) < MIN_CONNECTOR:
                raise ToolError(f"VEGAS connector {version if version else '(unknown version)'} is too old to run {action} "
                                f"(needs {'.'.join(map(str, MIN_CONNECTOR))} or later). Close VEGAS, run {install_command()}, "
                                "and restart the extension. Nothing was queued.")
            # A connector that publishes its actions (0.6.0 since 2026-10-22) is refused here, before queueing, an action it lacks;
            # an older build without the list answers "Unsupported action" only after the request was queued.
            supported = (status.get("connector") or {}).get("actions")
            if isinstance(supported, list) and action not in supported:
                raise ToolError(f"This VEGAS connector build does not have {action}. Close VEGAS, run {install_command()}, "
                                "and restart the extension. Nothing was queued.")
            if action in ("batch", "ripple", "preview_batch") and not isinstance(supported, list):
                raise ToolError(f"This VEGAS connector build does not publish its actions, so {action} cannot be checked. "
                                f"Close VEGAS, run {install_command()}, and restart the extension. Nothing was queued.")
            if "trim_to_project" in params and "batch" not in (supported or ()):   # before 1.3.0 the connector does not know this field
                params = {key: value for key, value in params.items() if key != "trim_to_project"}
            if action == "get_project" and version_tuple(version) < FILTERED_READS:
                if "event_ids" in params:
                    raise ToolError(f"event_ids needs VEGAS connector {'.'.join(map(str, FILTERED_READS))} or later (this one is {version}). "
                                    "Read the event's track and time window instead (track_indices, start, end). Nothing was queued.")
                params = {key: value for key, value in params.items() if key != "summary"}   # the older reply holds more, never less
            if action in ("batch", "preview_batch"):
                missing = sorted({step["action"] for step in params["steps"]} - set(supported))
                if missing:
                    raise ToolError(f"This VEGAS connector build cannot run {', '.join(missing)} in a batch. Close VEGAS, run {install_command()}, "
                                    "and restart the extension. Nothing was queued.")
            if status["busy"]:
                connector = status.get("connector") or {}
                if connector.get("action") in ("vegas_ui", "vegas_operation"):
                    ext_title = connector.get("external_title")
                    extra = (f" ({ext_title.strip()})" if isinstance(ext_title, str) and ext_title.strip()
                             else " (for example, rendering, opening a project, or building audio peaks)")
                    dialogs = status.get("modal_dialogs")
                    if dialogs:   # VEGAS waits for the user: no amount of waiting ends it
                        raise ToolError(f"VEGAS is busy with its own render or operation{extra} (not a CutBridge job) and has an open dialog: "
                                        f"{', '.join(dialogs)}. Ask the user to answer it in VEGAS, then submit again. Nothing was queued.")
                    raise ToolError(f"VEGAS is busy with its own render or operation{extra} (not a CutBridge job). Wait for it to finish, then submit again. Nothing was queued.")
                raise ToolError("VEGAS connector is busy. Nothing was queued. Poll the current job before submitting another.")
            active = self._active_vegas_job()
            if active:
                raise ToolError(f"VEGAS job {active} is still active. Nothing was queued. Poll it before submitting another.")
            if action in ("batch", "preview_batch") and "file_guards" in params:
                files = params["file_guards"]
                if files != self._file_guards([item["path"] for item in files]):
                    raise ToolError("A preview media file changed while waiting for VEGAS. Nothing was queued. Inspect the files and preview again.")
            if busy_wait > 0 and time.monotonic() >= deadline:
                raise ToolError("VEGAS became free only as the wait for it ended. Nothing was queued; submit again.")
            from .protection import guard, unclaim   # lot J: refuses a protected write this connector cannot enforce, before anything is queued
            exception = params.get("protection_exception")   # guard marks a one-use exception used before the request exists
            params = guard(self, action, params, status)
            if action in ("save_project", "render"):
                create_project_folder(f"vegas_{action}", params)
            job_id = uuid.uuid4().hex
            now = utc_now()
            request = {"id": job_id, "created_utc": timestamp(now),
                       "expires_utc": timestamp(now + timedelta(seconds=120)),
                       "action": action, "params": params}
            target = self.home / "requests" / f"{job_id}.json"
            try:
                write_json(target, request, replace=False, max_bytes=MAX_JSON_BYTES)
            except (OSError, ToolError):
                if exception is not None and not target.exists():   # nothing was queued: the person's exception is still unused
                    unclaim(self.home, exception)
                raise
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
            return self._with_liveness(self._compared(response))
        # Follow the file's own path: requests -> processing (atomic rename) -> responses (written
        # before the processing file is deleted). Checking in that order cannot miss a moving job.
        # An expired request takes the other exit, requests -> <id>.expired -> responses (_settle_expired).
        for directory, state in (("requests", "pending"), ("processing", "running")):
            path = self.home / directory / f"{job_id}.json"
            try:
                request = read_json(path)
            except FileNotFoundError:
                if state == "pending" and (self.home / "requests" / f"{job_id}.expired").exists():
                    settled = self._settle_expired(job_id)
                    if settled is not None:
                        return settled  # otherwise another poller just published it: found in responses below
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
                    # The snapshot above may already be stale: only owning the request proves it was never claimed.
                    settled = self._settle_expired(job_id)
                    if settled is not None:
                        return settled
                    if path.exists():  # held by a reader: ownership is unproven, so the answer stays non-terminal
                        return self._with_liveness({"id": job_id, "state": "pending", "action": request.get("action"), "detail": (
                            "The request expired in the queue but whether VEGAS claimed it is not settled yet. Poll again; "
                            "do not submit another job until this one is terminal.")})
                    continue  # claimed by the connector meanwhile: follow it to processing or responses
            return self._with_liveness({"id": job_id, "state": state, "action": request.get("action"),
                                        "detail": "Poll again; never infer completion from heartbeat age."})
        response = self._job_response(job_id)
        if response is not None:
            return self._with_liveness(self._compared(response))
        raise ToolError(f"Unknown job: {job_id}")

    def _compared(self, response):
        """A completed preview_effect reply gains the image comparison; every other reply is returned as it is."""
        result = response.get("result")
        if response.get("state") != "completed" or not isinstance(result, dict) or not {"plugin", "reference", "variants"} <= result.keys():
            return response
        from . import media
        try:
            comparison = media.compare_previews(self.media_cache(), result["reference"], result["variants"])
        except (ToolError, OSError, ValueError, KeyError, TypeError) as error:
            return {**response, "result": {**result, "comparison_error": str(error)}}
        return {**response, "result": {**result, "comparison": comparison}}

    def _settle_expired(self, job_id):
        """Durable failed reply for an expired request proven never claimed, or None when it is not ours to settle.

        The connector claims a request by renaming requests/<id>.json and refuses one already expired when it does.
        Renaming the same file to <id>.expired after the expiry therefore succeeds only if the connector never took
        it, and then it never can. The marker keeps that proof until the reply is published, even across a crash.
        """
        requests = self.home / "requests"
        marker = requests / f"{job_id}.expired"
        try:
            os.rename(requests / f"{job_id}.json", marker)
        except FileNotFoundError:
            if not marker.exists():
                return None  # the connector (or another poller) moved it first
        except OSError:
            return None  # held by a reader: try again on the next poll
        reply = {"id": job_id, "state": "failed", "result": {}, "error": (
            "Request expired before execution; no VEGAS action was started. Check cutbridge_status, re-read the project "
            "with vegas_get_project, then submit a fresh job if it is still wanted. It is never replayed automatically.")}
        try:
            write_json(self.home / "responses" / f"{job_id}.json", reply, replace=False)
        except FileExistsError:
            pass  # another poller published the same reply
        except OSError:
            return reply  # proven but not yet stored: the marker lets a later poll publish it
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        return self._job_response(job_id) or reply

    def wait(self, job_id, timeout=120.0, interval=0.5, stop_on_approval=False):
        """Poll until the job is terminal, the connector is gone, or the timeout passes; returns the last status.

        stop_on_approval also returns a render held for the user's approval, so the agent can tell them at once.
        """
        deadline = time.monotonic() + timeout
        while True:
            status = self.job_status(job_id)
            result = status.get("result")
            held = stop_on_approval and isinstance(result, dict) and result.get("awaiting_approval") is True
            if (status["state"] in ("completed", "failed") or status.get("connector_state") == "interrupted"
                    or held or time.monotonic() >= deadline):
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
        response = download_job_state(response, self._thread(job_id), self.home / "responses" / f"{job_id}.json")
        if response.get("state") == "running" and job_id in self._progress:
            response = {**response, "progress": self._progress[job_id]}
        return response

    def _thread(self, job_id):
        for jobs in (self._downloads, self._interpolations, self._bakes, self._checks, self._profiles, self._audits, self._analyses):
            if job_id in jobs:
                return jobs[job_id]
        return None

    def owns(self, job_id):
        """True while a thread of this process runs the job: it ends with the process, unlike a VEGAS job."""
        thread = self._thread(job_id)
        return thread is not None and thread.is_alive()

    def list_media(self, directory, recursive=False, projects=False, **page):
        from .media import list_media
        return list_media(directory, recursive, projects, **page)

    def download(self, arguments):
        from .assets import DOWNLOAD_TIMEOUT, run_download, validate_url
        validate_url(arguments["url"])
        self._ensure_dirs()
        self._downloads = {key: thread for key, thread in self._downloads.items() if thread.is_alive()}
        if len(self._downloads) >= 2:
            raise ToolError("Two downloads are active. Poll them before submitting another.")
        create_project_folder("cutbridge_download_asset", arguments)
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

    def interpolation_choice(self):
        """The frame-rate multiplier the user chose in the CutBridge panel: 2, 3, 4 or 6; "off"; None when the panel cannot be read."""
        status = self.status()
        if not status.get("online"):
            return None
        value = status.get("interpolation")
        return value if value in (2, 3, 4, 6, "off") else None

    def interpolate(self, arguments):
        """Start a frame-interpolation job (a thread of this process, polled with cutbridge_job_status like a download)."""
        from . import interpolate as engine
        factor = arguments.get("factor")
        if factor is None:
            chosen = self.interpolation_choice()
            if chosen == "off":
                raise ToolError("Frame interpolation is Off in the CutBridge panel. Ask the user to choose 2x, 3x, 4x or 6x there, "
                                "or pass factor to override.")
            if chosen is None:
                raise ToolError("The CutBridge panel's frame interpolation choice cannot be read (VEGAS or the panel is not open). "
                                "Pass factor (2, 3, 4 or 6), or ask the user to open the panel.")
            factor = chosen
        path, output, cache = Path(arguments["path"]), Path(arguments["output"]), self.media_cache()
        facts = engine.check(path, cache, output, factor, self.home)     # refuse before any work: no RIFE, no space, not a plain video
        self._ensure_dirs()
        self._graphics_card_free()
        create_project_folder("cutbridge_interpolate", arguments)
        job_id = uuid.uuid4().hex
        response = self.home / "responses" / f"{job_id}.json"
        started = utc_now()
        duration = facts["meta"]["duration"]
        write_json(response, {"id": job_id, "state": "running", "kind": "frame_interpolation", "factor": factor, "owner_pid": os.getpid(),
                              "started_utc": timestamp(started),
                              "expires_utc": timestamp(started + timedelta(seconds=engine.deadline(duration, factor)))}, replace=False)
        self._progress[job_id] = {"stage": "starting", "fraction": 0.0}

        def progress(stage, fraction):
            self._progress[job_id] = {"stage": stage, "fraction": round(fraction, 3)}

        def run():
            from .assets import finish_download, publishing

            def completed(result):
                return {"id": job_id, "state": "completed", "kind": "frame_interpolation", "result": result}

            try:
                # The file and its completed reply are published under the reply's lock, so neither appears after a served failure.
                result = engine.interpolate(path, cache, output, factor, arguments.get("overwrite", False), progress, self.home,
                                            arguments.get("codec", "auto"), settle=lambda report: publishing(response, completed(report), output))
                reply = completed(result)
            except Exception as error:
                reply = {"id": job_id, "state": "failed", "kind": "frame_interpolation",
                         "error": str(error) if isinstance(error, ToolError) else
                         f"Interpolation failed ({type(error).__name__}). Check that the output does not exist before retrying."}
            finish_download(response, reply)
            self._progress.pop(job_id, None)

        thread = threading.Thread(target=run, name=f"cutbridge-interpolation-{job_id}", daemon=False)
        self._interpolations[job_id] = thread
        thread.start()
        return {"job_id": job_id, "state": "running", "factor": factor, "source_fps": round(float(facts["rate"]), 3),
                "output_fps": round(float(facts["rate"] * factor), 3), "frames_out": facts["frames"] * factor,
                "rough_minutes": round(duration * 0.9 * factor / 60, 1),
                "next": "Poll cutbridge_job_status (slowly: minutes) for the output file and report. Do not start another job meanwhile."}

    def _graphics_card_free(self):
        """One job of this process on the graphics card at a time: interpolation and bakes share its memory."""
        self._interpolations = {key: thread for key, thread in self._interpolations.items() if thread.is_alive()}
        self._bakes = {key: thread for key, thread in self._bakes.items() if thread.is_alive()}
        if self._interpolations:
            raise ToolError("An interpolation job is already running. Poll it before submitting another.")
        if self._bakes:
            raise ToolError("An effects bake is already running. Poll it before submitting another job on the graphics card.")

    def fx_bake(self, arguments):
        """Start a bake job (a thread of this process, like an interpolation): one clip per requested range, in order."""
        from . import fx
        cache, output_dir = self.media_cache(), Path(arguments["output_dir"])
        if inside_dir(output_dir, cache):
            raise ToolError("arguments.output_dir cannot be in or inside the media cache, whose files are treated as temporary cache; choose a folder next to the montage")
        plans = [fx.plan_bake(cache, self.home, item, output_dir) for item in arguments["bakes"]]   # refuse before any work
        self._ensure_dirs()
        self._graphics_card_free()
        create_project_folder("cutbridge_fx_bake", arguments)
        job_id = uuid.uuid4().hex
        response = self.home / "responses" / f"{job_id}.json"
        started, frames = utc_now(), sum(plan["frames"] for plan in plans)
        write_json(response, {"id": job_id, "state": "running", "kind": "fx_bake", "owner_pid": os.getpid(), "started_utc": timestamp(started),
                              "expires_utc": timestamp(started + timedelta(seconds=300 + 150 * len(plans) + frames))}, replace=False)
        self._progress[job_id] = {"stage": "bake", "fraction": 0.0}

        def run():
            from .assets import finish_download, unsettled
            done = []
            try:
                for item, plan in zip(arguments["bakes"], plans):
                    done.append(fx.bake(cache, self.home, item, output_dir, guard=lambda: unsettled(response), plan=plan))
                    self._progress[job_id] = {"stage": "bake", "fraction": round(len(done) / len(plans), 3)}
                reply = {"id": job_id, "state": "completed", "kind": "fx_bake", "result": {"bakes": done}}
            except Exception as error:
                # Clips already written stay: each is complete, has its receipt and is reused by the same request. Nothing is retried.
                reply = {"id": job_id, "state": "failed", "kind": "fx_bake", "result": {"bakes": done, "bakes_requested": len(plans)},
                         "error": str(error) if isinstance(error, ToolError) else f"Bake failed ({type(error).__name__})."}
            finish_download(response, reply)
            self._progress.pop(job_id, None)

        thread = threading.Thread(target=run, name=f"cutbridge-fx-bake-{job_id}", daemon=False)
        self._bakes[job_id] = thread
        thread.start()
        return {"job_id": job_id, "state": "running", "bakes": len(plans), "frames": frames,
                "next": "Poll cutbridge_job_status for the clips and their receipts. Do not start another graphics-card job meanwhile."}

    def profile_job(self, measure, store, seconds):
        """cutbridge_profile background: true, as a job of this process; the arguments were checked before it exists."""
        return self._measured_job("profile", "Profile", "_profiles", measure, store, seconds)

    def quality_job(self, measure, store, seconds):
        """cutbridge_quality_check background: true, likewise."""
        return self._measured_job("quality_check", "Quality check", "_audits", measure, store, seconds)

    def _measured_job(self, kind, label, registry, measure, store, seconds):
        """measure() runs first; store(measured) writes the document and returns the result. It runs under the reply's lock
        and its completed reply is stored before the lock is released: a failure a poller served first refuses it, so no
        document appears after a served failure, and none without its completed reply."""
        running = {key: thread for key, thread in getattr(self, registry).items() if thread.is_alive()}
        setattr(self, registry, running)
        if running:
            raise ToolError(f"A {label.lower()} is already running. Poll it before starting another.")
        self._ensure_dirs()
        job_id = uuid.uuid4().hex
        response = self.home / "responses" / f"{job_id}.json"
        started = utc_now()
        write_json(response, {"id": job_id, "state": "running", "kind": kind, "owner_pid": os.getpid(), "started_utc": timestamp(started),
                              "expires_utc": timestamp(started + timedelta(seconds=seconds))}, replace=False)

        def run():
            from .assets import _store, finish_download, unsettled
            try:
                measured = measure()
                with unsettled(response):
                    reply = {"id": job_id, "state": "completed", "kind": kind, "result": store(measured)}
                    try:
                        _store(response, reply)
                    except OSError:
                        pass   # stored by finish_download below; the LOST text says to list the workspace if that fails too
            except Exception as error:
                reply = {"id": job_id, "state": "failed", "kind": kind,
                         "error": str(error) if isinstance(error, ToolError) else f"{label} failed ({type(error).__name__})."}
            finish_download(response, reply)

        thread = threading.Thread(target=run, name=f"cutbridge-{kind}-{job_id}", daemon=False)
        running[job_id] = thread
        thread.start()
        return {"job_id": job_id, "state": "running", "next": f"Poll cutbridge_job_status (wait_seconds up to 50) for the {label.lower()}."}

    MAX_ANALYSES = 2

    def analysis_job(self, label, work, seconds, key=None):
        """A read-only local analysis as a job of this process: work(progress, cancelled) returns the result.

        progress(stage, done, total=None, **facts) is kept in the running reply, so any process sees it; total stays None while the
        amount of work is not known. cancelled() is true once cancel_analysis was asked: work then stops between two units and what
        it had completed stays where work put it. One job per key at a time, at most MAX_ANALYSES in this process.
        """
        from .assets import _store, _terminal, _current, finish_download
        self._analyses = {job: thread for job, thread in self._analyses.items() if thread.is_alive()}
        for job, thread in self._analyses.items():
            if key is not None and thread.name == f"cutbridge-analysis-{key}":
                raise ToolError(f"This analysis is already running as job {job}. Poll it, or cancel it, before starting it again.")
        if len(self._analyses) >= self.MAX_ANALYSES:
            raise ToolError(f"{self.MAX_ANALYSES} analyses are already running ({', '.join(self._analyses)}). Poll them before starting another.")
        self._ensure_dirs()
        job_id = uuid.uuid4().hex
        response, marker = self.home / "responses" / f"{job_id}.json", self._cancel_marker(job_id)
        started = utc_now()
        running = {"id": job_id, "state": "running", "kind": "analysis", "task": label, "owner_pid": os.getpid(), "started_utc": timestamp(started),
                   "expires_utc": timestamp(started + timedelta(seconds=seconds))}
        write_json(response, running, replace=False)
        written = [0.0]

        def progress(stage, done=None, total=None, **facts):
            state = {"stage": stage, **({} if done is None else {"done": done, "total": total}), **facts}
            self._progress[job_id] = state
            if time.monotonic() - written[0] < 1.0:
                return
            written[0] = time.monotonic()
            try:
                with file_lock(response.parent / "download.lock", timeout=1):
                    if not _terminal(_current(response)):
                        _store(response, {**running, "progress": state})
            except OSError:
                pass   # another process sees the progress a little later

        def run():
            try:
                result = work(progress, marker.exists)
                if marker.exists():
                    reply = {"id": job_id, "state": "failed", "kind": "analysis", "task": label, "cancelled": True, "result": result,
                             "error": "Cancelled on request. The units it had completed are kept; the same request continues from them."}
                else:
                    reply = {"id": job_id, "state": "completed", "kind": "analysis", "task": label, "result": result}
            except Exception as error:
                reply = {"id": job_id, "state": "failed", "kind": "analysis", "task": label,
                         "error": str(error) if isinstance(error, ToolError) else f"{label} failed ({type(error).__name__})."}
            finish_download(response, reply)
            self._progress.pop(job_id, None)
            marker.unlink(missing_ok=True)

        thread = threading.Thread(target=run, name=f"cutbridge-analysis-{key or job_id}", daemon=False)
        self._analyses[job_id] = thread
        thread.start()
        return {"job_id": job_id, "state": "running", "task": label, "next": "Poll cutbridge_job_status (wait_seconds up to 50) for the result."}

    def _cancel_marker(self, job_id):
        return self.home / "responses" / f"{job_id}.cancel"

    def cancel_analysis(self, job_id):
        """Ask a running analysis, of any process, to stop at its next unit."""
        status = self.job_status(job_id)
        if status.get("kind") != "analysis" or status.get("state") != "running":
            raise ToolError("Only a running analysis can be cancelled this way. Nothing was requested.")
        self._cancel_marker(job_id).touch()
        return {"job_id": job_id, "state": "cancel_requested", "next": "Poll cutbridge_job_status: the job ends failed with cancelled true; completed units are kept."}

    def render_check_job(self, arguments):
        """cutbridge_check_render as a job of this process, so a long decode does not hold the MCP session."""
        from . import media
        self._checks = {key: thread for key, thread in self._checks.items() if thread.is_alive()}
        if self._checks:
            raise ToolError("A render check is already running. Poll it before starting another.")
        path, cache = Path(arguments["path"]), self.media_cache()
        options = {key: value for key, value in arguments.items() if key not in ("path", "background")}
        media.info(path, cache)   # a missing or unreadable file is refused before the job exists
        self._ensure_dirs()
        job_id = uuid.uuid4().hex
        response = self.home / "responses" / f"{job_id}.json"
        started = utc_now()
        write_json(response, {"id": job_id, "state": "running", "kind": "render_check", "owner_pid": os.getpid(), "started_utc": timestamp(started),
                              "expires_utc": timestamp(started + timedelta(seconds=1860))}, replace=False)   # render_check's decode limit, plus a minute

        def run():
            from .assets import finish_download
            try:
                reply = {"id": job_id, "state": "completed", "kind": "render_check", "result": media.render_check(path, cache, **options)}
            except Exception as error:
                reply = {"id": job_id, "state": "failed", "kind": "render_check",
                         "error": str(error) if isinstance(error, ToolError) else f"Render check failed ({type(error).__name__})."}
            finish_download(response, reply)

        thread = threading.Thread(target=run, name=f"cutbridge-render-check-{job_id}", daemon=False)
        self._checks[job_id] = thread
        thread.start()
        return {"job_id": job_id, "state": "running", "next": "Poll cutbridge_job_status (wait_seconds up to 50) for the check."}

    def format_problems(self, paths):
        """(refusals, warnings) for formats measured to block VEGAS with a modal dialog (docs/verification.md).

        Silent when ffprobe is missing or fails: the connector's own checks still apply.
        """
        from . import media
        refusals, warnings = [], []
        cache = self.media_cache()  # a misconfigured CUTBRIDGE_OUTPUT_ROOT refuses the call instead of skipping the check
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

    def media_cache(self):
        """Where media tools write generated frames and sheets (and their measurements).

        CUTBRIDGE_CACHE_DIR when the user chose a folder. Else inside CUTBRIDGE_OUTPUT_ROOT when it is set, so the output
        boundary holds for generated images too (CB-07). Else next to a mailbox kept outside the CutBridge folder, or in the
        user's profile for the default mailbox. Operational data (requests, replies, sessions) stays in the mailbox.
        """
        chosen = os.environ.get("CUTBRIDGE_CACHE_DIR")
        if chosen:
            folder = absolute_path(chosen, trusted=True, label="CUTBRIDGE_CACHE_DIR")
            if inside_dir(folder, SERVER_ROOT):
                raise ToolError(f"CUTBRIDGE_CACHE_DIR cannot be inside the CutBridge folder ({SERVER_ROOT}); choose another folder.")
            if not folder.is_dir() and not folder.parent.is_dir():
                raise ToolError(f"CUTBRIDGE_CACHE_DIR: parent directory does not exist: {folder.parent}")
            return folder
        root = os.environ.get("CUTBRIDGE_OUTPUT_ROOT")
        if root:
            return absolute_path(root, directory=True, trusted=True, label="CUTBRIDGE_OUTPUT_ROOT") / "cutbridge-media-cache"
        return user_folder() / "cache" if inside_dir(self.home, SERVER_ROOT) else self.home.parent / "media-cache"

    def _snapshot_folder(self):
        """The media cache, ready for PNG files VEGAS writes. Pruned here: they are most of its bytes, and only the media tools'
        own results prune it after they are stored."""
        from .media import _prune
        folder = self.media_cache()
        folder.mkdir(parents=True, exist_ok=True)
        _prune(folder)
        return folder

    def call(self, name, arguments, default_wait=0.0, author=None):
        """Run one tool. A tool that queued a VEGAS job then waits up to default_wait seconds for its terminal reply.

        default_wait is 0 here (scripts and the CLI get the receipt at once, as before); the MCP server passes its
        own. Nothing is ever resubmitted. author is the MCP session's declared identity, recorded by cutbridge_direction.
        """
        arguments = validate_tool(name, arguments)
        if name == "cutbridge_quality_check":
            from . import quality  # FFmpeg and receipts only: no VEGAS job, no image
            return quality.call(self, arguments, author)
        if name in EDITORIAL:
            from . import editorial
            return editorial.call(self, name, arguments, author, default_wait)
        if name in AUTHORED_TOOLS:
            from . import direction  # documents and measurements only: no VEGAS job, no image
            return direction.call(self, name, arguments, author)
        if name == "cutbridge_evidence":
            from . import evidence  # files in the media cache only, never an inline image
            return evidence.call(self.media_cache(), arguments)
        if name == "cutbridge_job_status" and arguments.get("wait_seconds"):
            return self.wait(arguments["job_id"], arguments["wait_seconds"], 0.1)
        started = time.monotonic()
        receipt = self._route(name, arguments, default_wait)
        # A bake is short (seconds per clip), so it answers in the call like a VEGAS job; an interpolation takes minutes and does not.
        queued = "pending" if name.startswith("vegas_") else "running" if name == "cutbridge_fx_bake" else None
        remaining = default_wait - (time.monotonic() - started)  # one budget for waiting on a busy VEGAS and on the job
        if remaining <= 0 or queued is None or receipt.get("state") != queued:
            return receipt
        try:
            status = self.wait(receipt["job_id"], remaining, 0.1, stop_on_approval=True)
        except (ToolError, OSError, ValueError, TypeError) as error:
            # The job is queued: an unreadable reply must not cost the agent its job_id.
            return {**receipt, "wait_error": str(error) if isinstance(error, ToolError) else type(error).__name__}
        return self.merged(receipt, status)

    @staticmethod
    def merged(receipt, status):
        """A job's reply with what only its receipt said: its job_id, and what the server noticed while preparing the request."""
        extra = {key: receipt[key] for key in ("warnings", "step_notes", "cues", "duck", "version_mismatch") if key in receipt}
        return {"job_id": receipt["job_id"], **extra, **status}

    def _vegas_params(self, name, arguments):
        """(connector action, params, notes) of one validated VEGAS edit. The single tools and every vegas_batch step go through
        here, so a step is refused for exactly what its tool is refused for, before anything is queued. notes are receipt
        fields (warnings, cues, duck) to add to the reply."""
        if name == "vegas_probe_media":
            paths = arguments["paths"]
        elif name == "vegas_add_clips":
            paths = [clip["path"] for clip in arguments["clips"]]
        elif name == "vegas_replace_media":
            paths = [item["path"] for item in arguments["items"]]
        else:
            paths = []
        if name != "vegas_probe_media" and paths:
            cache = self.media_cache()
            for path in paths:
                if inside_dir(path, cache):   # pruned later, the project would open on a Missing Media dialog
                    raise ToolError(f"{path} is a temporary file of the media cache, which CutBridge deletes. Copy it next to the project, "
                                    "then use the copy. Nothing was queued.")
        notes = {}
        if paths:
            refusals, warnings = self.format_problems(paths)
            if refusals:
                raise ToolError("Refused before VEGAS: these formats open a modal dialog and block the connector. " + " | ".join(refusals))
            if warnings:
                notes["warnings"] = warnings
        if name == "vegas_add_subtitles":
            from .subtitles import connector_params  # SRT, word groups and styles become plain cues here
            params, warnings = connector_params(arguments)
            notes["cues"] = len(params["cues"])
            if warnings:
                notes["warnings"] = warnings
            return "add_subtitles", params, notes
        if name == "vegas_set_audio" and "duck" in arguments:
            from .ducking import envelope  # speech passages become the plain envelope the connector takes
            points, info = envelope(arguments["duck"])
            params = {key: value for key, value in arguments.items() if key != "duck"}
            params.update(envelope=points, trim_to_project=True)   # a release after the last word may pass the project's end
            notes["duck"] = info
            return "set_audio", params, notes
        return name.removeprefix("vegas_"), arguments, notes

    def _batch(self, arguments, busy_wait):
        """vegas_batch: every step through _vegas_params, then one job with the wire format {steps: [{action, params}]}.

        dry_run sends the same steps to preview_batch, an action of its own that only reads: a connector without it refuses, and
        no path here turns a forecast into the edit."""
        steps, warnings, noted = [], [], []
        for index, step in enumerate(arguments["steps"]):
            action, params, notes = self._vegas_params(f"vegas_{step['action']}", {key: value for key, value in step.items() if key != "action"})
            steps.append({"action": action, "params": params})
            warnings.extend(notes.get("warnings", []))
            if notes:
                noted.append({"step": index, **notes})
        guards = {key: arguments[key] for key in ("expected_revision", "project_token", "protection_exception", "expected_protection") if key in arguments}
        paths = self._step_paths(steps) if arguments.get("dry_run") or "preview_id" in arguments else []
        files = self._file_guards(paths)
        if files:
            guards["file_guards"] = files
        if arguments.get("dry_run"):
            receipt = self.submit("preview_batch", {"steps": steps, **guards, "media": self._media_facts(paths),
                                                    "preview_id": self._preview_id(steps, guards)}, busy_wait)
            if noted:
                receipt["step_notes"] = noted
            return receipt
        if "preview_id" in arguments and arguments["preview_id"] != self._preview_id(steps, guards):
            raise ToolError("preview_id does not match: the steps, a media file, the project or its revision differ from what the dry run read. "
                            "Nothing was queued. Read vegas_get_project, run the dry run again and look at its result.")
        receipt = self.submit("batch", {"steps": steps, **guards}, busy_wait)
        if warnings:
            receipt["warnings"] = warnings
        return receipt

    @staticmethod
    def _step_paths(steps):
        """The media files the steps bring in, each once, in order."""
        found = {}
        for step in steps:
            for item in step["params"].get("clips", []) + step["params"].get("items", []):
                found.setdefault(item["path"])
        return list(found)

    @staticmethod
    def _file_guards(paths):
        files = []
        for path in paths:
            try:
                metadata = os.stat(path)
            except OSError as error:
                raise ToolError(f"Cannot check preview media {path} ({type(error).__name__}). Nothing was queued.") from error
            files.append({"path": path, "bytes": str(metadata.st_size), "modified_ns": str(metadata.st_mtime_ns)})
        return files

    @staticmethod
    def _preview_id(steps, guards):
        """Bind the normalized steps to the project, revision and file metadata sent to the connector. The exception is left out: a person
        gives it after the forecast that shows why it is needed, for the same steps; the connector checks it on its own."""
        guards = {key: value for key, value in guards.items() if key != "protection_exception"}
        blob = json.dumps([2, guards, steps], sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        return hashlib.sha256(blob.encode("ascii")).hexdigest()[:32]

    def _media_facts(self, paths):
        """ffprobe's stream lengths for the connector's forecast of a file VEGAS has not opened: a dry run must not add it to the
        media pool. A file ffprobe cannot read, or whose length it does not know, is left out: the forecast then says it is unknown."""
        from . import media
        facts, cache = [], self.media_cache()
        for path in paths:
            try:
                meta = media.info(Path(path), cache)
            except (ToolError, OSError, ValueError):
                continue
            entry = {"path": path}
            for kind in ("video", "audio"):
                stream = next((item for item in meta["streams"] if item["type"] == kind), None)
                seconds = stream and (stream.get("duration") or meta["duration"])
                if stream:
                    entry[kind] = {"seconds": seconds or 0, **({key: stream[key] for key in ("width", "height") if stream.get(key)} if kind == "video" else {})}
            if all(entry[kind]["seconds"] for kind in ("video", "audio") if kind in entry) or any(
                    stream.get("codec") in media.STILL_CODECS for stream in meta["streams"]):   # a still has no length to know
                facts.append(entry)
        return facts

    def _route(self, name, arguments, busy_wait=0.0):
        if name == "vegas_batch":
            return self._batch(arguments, busy_wait)
        if name in ("vegas_add_clips", "vegas_probe_media", "vegas_replace_media", "vegas_add_subtitles", "vegas_set_audio"):
            action, params, notes = self._vegas_params(name, arguments)
            receipt = self.submit(action, params, busy_wait)
            receipt.update(notes)
            return receipt
        if name == "vegas_snapshot":
            # The connector writes the PNG files; the server chooses new names in the media cache (pruned like its entries).
            folder = self._snapshot_folder()
            stamp = uuid.uuid4().hex[:12]
            shots = [{"time": at, "path": str(folder / f"snapshot-{stamp}-{index:02d}.png")} for index, at in enumerate(arguments["times"])]
            params = {"shots": shots, **({"project_token": arguments["project_token"]} if "project_token" in arguments else {})}
            return self.submit("snapshot", params, busy_wait)
        if name == "vegas_preview_effect":
            # One new PNG per time for the reference, then per preset (or once for the plug-in defaults), in that order.
            folder = self._snapshot_folder()
            stamp = uuid.uuid4().hex[:12]
            count = len(arguments["times"]) * (max(1, len(arguments.get("presets", []))) + 1)
            return self.submit("preview_effect", {**arguments, "paths": [str(folder / f"preview-{stamp}-{index:02d}.png") for index in range(count)]}, busy_wait)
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
        if name == "cutbridge_interpolate":
            return self.interpolate(arguments)
        if name == "cutbridge_fx_preview":
            from . import fx  # synchronous like the media tools: FFmpeg only, no VEGAS job
            return fx.call(self.media_cache(), self.home, arguments)
        if name == "cutbridge_fx_bake":
            return self.fx_bake(arguments)
        if name == "cutbridge_check_render" and arguments.get("background"):
            return self.render_check_job(arguments)
        if name in MEDIA_TOOLS:
            from . import media  # synchronous: it never touches the VEGAS queue
            return media.call(self.media_cache(), name, arguments)
        return self.submit(name.removeprefix("vegas_"), arguments, busy_wait)
