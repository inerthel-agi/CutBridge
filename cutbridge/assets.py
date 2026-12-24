"""Direct public HTTPS downloads with supplied, explicitly unverified rights metadata."""

import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import ssl
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from . import __version__, schemas
from .bridge import file_lock, parse_time, read_json, timestamp, utc_now, write_json
from .schemas import ToolError, output_path

DOWNLOAD_TIMEOUT = 60  # total seconds for one download, redirects included
MAX_REDIRECTS = 5
JOB_GRACE = 300  # seconds a live download thread may outlive the job's expiry before it is called lost
BACKGROUND_KINDS = ("asset_download", "frame_interpolation", "fx_bake", "render_check", "profile", "quality_check", "analysis")   # jobs a thread of this process runs and records in responses/
LOST = {"asset_download": "The downloader stopped or exceeded its deadline. The job was not replayed; inspect destination before starting a new download.",
        "frame_interpolation": "The interpolation job stopped or exceeded its deadline. It was not replayed. The output file appears only when complete: "
                               "check that it does not exist before starting again.",
        "fx_bake": "The bake job stopped or exceeded its deadline. It was not replayed. Clips appear only when complete, each with its receipt: "
                   "the same request reuses those already written.",
        "render_check": "The render check stopped or exceeded its deadline. It was not replayed. It only reads the render (its "
                        "measurements go to the media cache) and changes neither source media nor the timeline: run "
                        "cutbridge_check_render again if the check is still wanted.",
        "profile": "The profile job stopped or exceeded its deadline. It was not replayed. It only reads the file (measurements go to the "
                   "media cache); a profile document appears in the workspace only when complete: list the workspace, then run "
                   "cutbridge_profile again if the profile is still wanted.",
        "quality_check": "The quality check stopped or exceeded its deadline. It was not replayed. It only reads the render and receipts "
                         "(measurements go to the media cache); an audit appears in the workspace only when complete: list its audits "
                         "(cutbridge_direction list, type audit), then run cutbridge_quality_check again if none is there.",
        "analysis": "The analysis stopped or exceeded its deadline. It was not replayed. It only reads media; the units it completed are kept: "
                    "the same request continues from them."}
STALE_PARTIAL = 3600  # an abandoned partial file this old may be replaced
MIN_FREE_MARGIN = 16 * 1024 * 1024
URL_SAFE = "/%:@!$&'()*+,;=-._~"
SECRET_PARAMETER = re.compile(r"sig|token|key|cred|auth|expires|x-amz-|x-goog-", re.I)
REFUSED_TYPES = frozenset(("application/json", "application/zip", "application/x-zip-compressed", "application/xhtml+xml"))
TEXT_SUFFIXES = frozenset((".srt", ".vtt", ".cube"))  # the text formats this tool is allowed to save
SNIFF_BYTES = 16
# First bytes of formats that are never media: web page, JSON, ZIP, gzip, Windows/Unix executable, script.
NOT_MEDIA_PREFIXES = (b"<", b"{", b"[", b"PK\x03\x04", b"\x1f\x8b", b"MZ", b"\x7fELF", b"#!")
NON_PUBLIC_V6 = tuple(ipaddress.ip_network(network) for network in (
    "fec0::/10", "::/96", "64:ff9b:1::/48", "100::/64", "2001::/32", "2002::/16"))


def non_public(address):
    """True for any address a download must not reach, including IPv6 forms that embed a private IPv4."""
    if address.version == 6:
        embedded = address.ipv4_mapped
        if embedded is None and address in ipaddress.ip_network("64:ff9b::/96"):
            embedded = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)  # NAT64 carries an IPv4 destination
        if embedded is not None:
            return non_public(embedded)
        if any(address in network for network in NON_PUBLIC_V6):
            return True
    return not address.is_global or address.is_multicast


def validate_url(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ToolError("Asset URL must use HTTPS with a public hostname")
        if parsed.username is not None or parsed.password is not None:
            raise ToolError("Asset URL cannot contain credentials")
        if parsed.port not in (None, 443):
            raise ToolError("Asset URL must use the standard HTTPS port")
        if any(ord(char) < 33 or ord(char) == 127 for char in url) or "\\" in url:
            raise ToolError("Asset URL contains invalid characters")
        host = parsed.hostname.encode("idna").decode("ascii")
        if "%" in host or host.lower().rstrip(".") in ("localhost", "localhost.localdomain"):
            raise ToolError("Asset URL must use a public host")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and non_public(address):
            raise ToolError("Private or reserved network addresses are not allowed")
        return parsed, host
    except (ValueError, UnicodeError) as error:
        raise ToolError("Invalid HTTPS asset URL") from error


def resolve_public(host, timeout):
    """Bound OS DNS lookup latency; validate every address before connecting."""
    replies = queue.Queue(maxsize=1)

    def lookup():
        try:
            replies.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except Exception as error:
            replies.put(error)

    threading.Thread(target=lookup, name="cutbridge-dns", daemon=True).start()
    try:
        result = replies.get(timeout=timeout)
    except queue.Empty as error:
        raise ToolError("Asset hostname resolution timed out") from error
    if isinstance(result, Exception):
        raise ToolError("Asset hostname could not be resolved") from result
    addresses = []
    for entry in result:
        address = entry[4][0]
        parsed = ipaddress.ip_address(address)
        if non_public(parsed):
            raise ToolError("Asset hostname resolves to a private or reserved address")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise ToolError("Asset hostname has no public address")
    return addresses


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, addresses, timeout):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.addresses = addresses

    def connect(self):
        # Connect to the checked address directly, retaining hostname TLS verification.
        deadline = time.monotonic() + self.timeout
        for address in self.addresses:
            raw = None
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                raw = socket.create_connection((address, 443), timeout=remaining)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                return
            except (OSError, ssl.SSLError):
                if raw is not None:
                    raw.close()
        raise ToolError("Could not establish a verified HTTPS connection to the asset host")


def open_public(url, timeout):
    parsed, host = validate_url(url)
    deadline = time.monotonic() + timeout
    addresses = resolve_public(host, timeout)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ToolError("Download timed out")
    connection = PublicHTTPSConnection(host, addresses, remaining)
    # Browsers hand over IRIs (été.mp3); http.client needs ASCII, so percent-encode as UTF-8 and keep existing escapes.
    target = urlunsplit(("", "", quote(parsed.path or "/", safe=URL_SAFE), quote(parsed.query, safe=URL_SAFE + "?"), ""))
    try:
        connection.request("GET", target, headers={"User-Agent": f"CutBridge/{__version__}","Accept-Encoding": "identity"})
        return connection, connection.getresponse()
    except Exception:
        connection.close()
        raise


def redact_url(url):
    """Hide the values of signature-like query parameters; report whether anything was hidden."""
    parsed = urlsplit(url)
    redacted, parts = False, []
    for part in parsed.query.split("&") if parsed.query else []:
        name, separator, _ = part.partition("=")
        if separator and SECRET_PARAMETER.search(name):
            part, redacted = f"{name}=REDACTED", True
        parts.append(part)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "&".join(parts), "")), redacted


def publish(temporary, destination):
    """Give a finished file its final name without ever replacing an existing one.

    A hard link is atomic and cannot overwrite a racing writer. FAT/exFAT volumes cannot link; on Windows
    os.rename is the equivalent, since it refuses an existing target.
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
        temporary.unlink()  # the file is already published; a failed cleanup is not a failed download
    except OSError:
        pass


def write_sidecar(path, value):
    descriptor, name = tempfile.mkstemp(prefix=".cutbridge-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        publish(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def check_head(head, suffix):
    """Refuse bytes that identify a web page, JSON, an archive or a program saved under a media name."""
    if suffix in TEXT_SUFFIXES:
        return
    head = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(NOT_MEDIA_PREFIXES):
        raise ToolError("The download is not media (it starts like a web page, JSON, an archive or a program). Supply a direct asset URL.")


def check_content_type(content_type, suffix):
    if content_type in ("text/html", "application/xhtml+xml"):
        raise ToolError("URL returned a web page. Supply a direct asset URL.")
    if content_type in REFUSED_TYPES or (content_type.startswith("text/") and suffix not in TEXT_SUFFIXES):
        raise ToolError(f"URL returned {content_type}, not media. Supply a direct asset URL.")


def download_asset(arguments):
    destination = output_path(arguments["destination"])
    # Resolve the parent so a junction or link cannot turn an allowed folder into another one.
    destination = destination.parent.resolve(strict=True) / destination.name
    error = schemas.download_suffix_error(destination)
    if error:
        raise ToolError(error)
    destination = output_path(str(destination))
    metadata_path = output_path(str(destination) + ".cutbridge.json")
    partial = destination.with_name(f".{destination.name}.cutbridge-partial")
    max_bytes = arguments.get("max_bytes", 104857600)
    url = arguments["url"]
    validate_url(url)
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    temporary = None
    connection = None
    response = None
    asset_published = False
    metadata_published = False
    try:
        for redirect in range(MAX_REDIRECTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError("Download timed out")
            connection, response = open_public(url, remaining)
            if response.status not in (301, 302, 303, 307, 308):
                break
            location = response.getheader("Location")
            response.close()
            connection.close()
            response = connection = None
            if not location or redirect == MAX_REDIRECTS:
                raise ToolError("Asset redirect is missing or exceeds the limit")
            url = urljoin(url, location)
            validate_url(url)
        if response.status != 200:
            raise ToolError(f"Asset server returned HTTP {response.status}")
        length = response.getheader("Content-Length")
        if length:
            try:
                length = int(length)
            except ValueError as error:
                raise ToolError("Asset server returned an invalid content length") from error
            if length < 0 or length > max_bytes:
                raise ToolError("Asset exceeds the maximum download size")
        content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
        check_content_type(content_type, destination.suffix.lower())
        encoding = (response.getheader("Content-Encoding") or "identity").lower()
        if encoding not in ("", "identity"):
            raise ToolError("Encoded download responses are not supported")
        needed = (length if isinstance(length, int) else min(max_bytes, MIN_FREE_MARGIN)) + MIN_FREE_MARGIN
        try:
            free = shutil.disk_usage(destination.parent).free
        except OSError:
            free = None  # unknown: let the write decide
        if free is not None and free < needed:
            raise ToolError(f"Not enough free disk space in the destination folder ({free} bytes free, about {needed} needed)")
        try:
            stale = time.time() - partial.stat().st_mtime > STALE_PARTIAL
        except FileNotFoundError:
            stale = None
        if stale is False:
            raise ToolError("Another download to this destination seems to be in progress")
        if stale:
            partial.unlink()  # a download killed long ago
        digest, received, head = hashlib.sha256(), 0, b""
        with open(partial, "xb") as handle:
            temporary = partial
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ToolError("Download timed out")
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                else:
                    # Connection: close detaches the socket from HTTPSConnection.
                    response_socket = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
                    if response_socket is not None:
                        response_socket.settimeout(remaining)
                # read1 performs at most one buffered network read, permitting an
                # absolute deadline check even when the server trickles bytes.
                chunk = response.read1(min(65536, max_bytes - received + 1))
                if not chunk:
                    break
                received += len(chunk)
                if received > max_bytes:
                    raise ToolError("Asset exceeds the maximum download size")
                if len(head) < SNIFF_BYTES:
                    head += chunk[:SNIFF_BYTES - len(head)]
                    if len(head) >= SNIFF_BYTES:
                        check_head(head, destination.suffix.lower())
                handle.write(chunk)
                digest.update(chunk)
            if received == 0 or (length is not None and received != length):
                raise ToolError("Asset download is empty or incomplete")
            if len(head) < SNIFF_BYTES:
                check_head(head, destination.suffix.lower())
            handle.flush()
            os.fsync(handle.fileno())
        source_url, source_redacted = redact_url(arguments["url"])
        download_url, download_redacted = redact_url(url)
        metadata = {"path": str(destination), "source_url": source_url,
                    "download_url": download_url, "query_redacted": source_redacted or download_redacted,
                    "source": arguments["source"],
                    "author": arguments["author"], "license": arguments["license"],
                    "credits": arguments["credits"],
                    "user_selected": arguments.get("user_selected", False),
                    "license_verified": False, "downloaded_utc": timestamp(utc_now()),
                    "bytes": received, "sha256": digest.hexdigest()}
        publish(partial, destination)
        asset_published = True
        write_sidecar(metadata_path, metadata)
        metadata_published = True
        return {**metadata, "metadata_path": str(metadata_path)}
    except (socket.timeout, TimeoutError) as error:
        raise ToolError("Download timed out") from error
    except (OSError, http.client.HTTPException, ssl.SSLError) as error:
        raise ToolError(f"Download failed ({type(error).__name__}); no existing output was replaced") from error
    finally:
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if asset_published and not metadata_published:
            destination.unlink(missing_ok=True)


# Download job replies. The job file is written by the owning process; any process may poll it.

def _terminal(reply):
    return isinstance(reply, dict) and reply.get("state") in ("completed", "failed")


def _current(path):
    """The stored reply, or None when there is none anyone could have been served. Other OSErrors propagate."""
    try:
        return read_json(path)
    except FileNotFoundError:
        return None
    except (ValueError, ToolError):
        return None  # not a reply anyone could have been served


def _store(path, reply):
    """Under download.lock: keep a stored terminal reply, else write `reply`. Returns the terminal reply now stored, or None."""
    current = _current(path)
    if _terminal(current):
        return current
    for attempt in range(40):  # a poller may hold the file open; Windows then refuses the replace briefly
        try:
            write_json(path, reply)
            return reply
        except PermissionError:
            time.sleep(0.025)
    return None


def finish_download(path, reply):
    """Store a job's final reply unless a terminal one is already there, and return the terminal reply now stored.

    A stored terminal reply may already have been served, so it is never replaced. The owner thread and pollers in any
    process compare and publish under download.lock, so two opposite outcomes cannot both be stored. None means the
    outcome could not be stored: the lock stayed busy, the current reply could not be read, or the write failed.
    """
    try:
        with file_lock(path.parent / "download.lock", timeout=5):
            return _store(path, reply)
    except OSError:
        pass  # includes a busy lock and a current reply that stays unreadable: never overwrite what was not read
    return None


@contextmanager
def publishing(path, reply, output):
    """Around the owner's publication of `output`: hold download.lock, publish, then store `reply` (completed) before releasing it.

    A poller in another process can call the job lost and store a failure; under the same lock the output then never appears
    after that failure was served (ToolError, nothing published), and a stored completion always has its file.
    """
    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(path.parent / "download.lock", timeout=60))
        except TimeoutError as error:
            raise ToolError("The job's reply stayed locked; its output was not published. Start it again.") from error
        if _terminal(_current(path)):
            raise ToolError("This job was already reported failed (it passed its deadline); its output was not published. Start it again if needed.")
        yield
        try:
            stored = _store(path, reply)
        except OSError:
            stored = None
        if stored is not reply:
            output.unlink(missing_ok=True)  # the completion is not on record, so neither is the file
            raise ToolError("The output was written but its completion could not be recorded, so it was removed. Start the job again.")


@contextmanager
def unsettled(path):
    """Around one publication of a job that writes several files: hold download.lock and refuse once the job is terminal.

    A poller can call the job lost and store a failure; under the same lock nothing more is published after that was served.
    """
    try:
        with file_lock(path.parent / "download.lock", timeout=60):
            if _terminal(_current(path)):
                raise ToolError("This job was already reported failed (it passed its deadline); nothing more was published.")
            yield
    except TimeoutError as error:
        raise ToolError("The job's reply stayed locked; nothing more was published.") from error


def run_download(path, job_id, arguments):
    """Thread body of a download job: run it and record the outcome without ever raising."""
    try:
        result = download_asset(arguments)
        reply = {"id": job_id, "state": "completed", "kind": "asset_download", "result": result}
    except Exception as error:
        # Network errors can contain URLs; keep diagnostics free of URL credentials.
        reply = {"id": job_id, "state": "failed", "kind": "asset_download",
                 "error": str(error) if isinstance(error, ToolError) else f"Download failed ({type(error).__name__}). Inspect destination before retrying."}
    finish_download(path, reply)


def download_job_state(response, thread, path=None, now=None):
    """The reply to serve for a stored download job.

    A live download thread in this process keeps the job running past its expiry (slow fsync, clock jump) up to
    JOB_GRACE seconds longer; without an owner here the expiry decides. A lost job is settled through
    finish_download, which returns whatever terminal reply is stored by then: an owner (in any process) that
    completed after the caller's snapshot wins, and a failure that is served is stored, so the owner cannot later
    turn the same job into a completed one. When the failure cannot be stored, the job is still served running,
    with `settlement` saying why.
    """
    kind = response.get("kind")
    if kind not in BACKGROUND_KINDS or response.get("state") != "running":
        return response
    now = now or utc_now()
    try:
        expires = parse_time(response["expires_utc"])
    except (KeyError, ValueError, TypeError):
        expires = None
    alive = thread is not None and thread.is_alive()
    if thread is None:
        lost = expires is None or now >= expires
    elif alive:
        lost = expires is not None and (now - expires).total_seconds() > JOB_GRACE
    else:
        lost = True
    if not lost:
        return response
    failed = {"id": response.get("id"), "state": "failed", "kind": kind, "error": LOST[kind]}
    if path is None:
        return failed
    stored = finish_download(path, failed)
    if stored is not None:
        return stored
    # Never serve a terminal state that is not on record: it could still change. The next poll tries again.
    return {**response, "settlement": "The job passed its deadline but its failure could not be recorded yet (its reply is locked or "
            "unwritable). It is not replayed. Poll again; until a terminal state is served, treat its effects as unknown."}
