"""Local media index (1.5.0, lots C and M): sources by content identity, resumable analysis units, observations, transcripts and
annotations. The index is <workspace>/index/media.sqlite (stdlib sqlite3, rollback journal, one writer at a time, busy timeout).
It is derived data: deleting it loses nothing a person or an agent decided, because those are annotation documents in the workspace.

Identity is sha256 of the content. A listing reuses a stored identity when path, size, modification time and file id match; such a
source is unverified (not current) until analyze or verify hashes its bytes, so a same-size, same-time rewrite is never served as
confirmed. Hashing costs one full read of each source: SHA-256 runs near 1.5 GB/s on the reference machine, so the disk read sets the time. Units are keyed by source, kind, recipe, stream and core:
a unit is stored only after its measures are published, so a killed worker leaves no complete unit. A recipe change of one kind
recomputes that kind's units and what is assembled from them (shots from picture units, sound from sound units) and nothing else;
analysis.DEPENDS states which parameter reaches which key.

Shared decodes (lot M6): the index does not reuse the media cache's scene, transient or palette results. Their parameters differ by
design: a picture unit runs one decode with its own filter graph (320 pixels, edge map, cropdetect) and a sound unit normalises its
transients over its own window, while media.transients normalises over the range asked for. Reusing a cached result would therefore
change the measures. Inside the index nothing is decoded twice: a search or an inspection reads stored units only (test_index).

Cancellation (M4) is checked before each unit's decode and, for a picture unit, while its FFmpeg runs (analysis._run_cancellable kills it).
A sound unit's decode (media.band_channels) is not interruptible yet: a cancel waits for it to end. Before a unit is published its
stat is compared and its bytes are hashed again (C3): a same-size, same-time rewrite during the decode is then refused. That costs one
full read of the source per unit; the decode itself reads only the unit's span.
"""

import contextlib
import errno
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import unicodedata
import uuid
import zlib
from collections import Counter
from fractions import Fraction
from pathlib import Path

from . import analysis, clocks, media, subtitles
from .bridge import file_lock, media_transfer, timestamp, utc_now
from .editorial import BACKGROUND, IN_FILE, IN_FOLDER, Action
from .records.common import CONFIDENCE, SECONDS, strings
from .schemas import TEXT, ToolError, absolute_path, inside_dir, obj

try:
    import sqlite3
except ImportError:  # the bridge runs without it; every index action then refuses with a reason
    sqlite3 = None
DB_ERRORS = (sqlite3.Error, OSError) if sqlite3 else (OSError,)

DB_NAME = "media.sqlite"
SCHEMA_VERSION = "2"         # 2: paths.verified (a stat-cache hit is unverified until its bytes are hashed) and dev/ino as signed 64-bit
BUSY_SECONDS = 10
SLOTS = 2                    # FFmpeg analyses at once across processes (one file lock each)
SLOT_WAIT = 900
LIST_PAGE = 500              # paths per list_media call; each later page carries the token of the first and is refused if the listing changed; list_media's own cap is reported as truncated
COMMIT_EVERY = 50
CHUNK = 40                   # transcript cues per annotation document
WINDOW = (analysis.CORE, analysis.OVERLAP)   # (core seconds, overlap seconds); tests patch it to make small units
COST_KEYS = ("list_seconds", "hash_seconds", "probe_seconds", "decode_seconds", "store_seconds", "transcribe_seconds", "decoded_seconds",
             "bytes_hashed", "files_hashed", "cache_hits", "units_reused", "units_completed", "commands")
PEAK = "peak_rss_bytes"      # a process reading, not a sum: the ledger keeps the largest
RESULT_FACTS = ("complete", "stopped", "listed", "sources", "units_completed", "units_reused", "not_analysed", "refused", "failed", "missing",
                "unreadable_files", "no_stream")
TRANSIENT_DB = -20.0         # dBFS an attack adds (its RMS over 40 ms) to rank as a strong attack: a fixed line, not calibrated to a material
# Label words that name the same thing in French and English; a label is compared in this form (search.py reads it through label_key).
LABEL_SYNONYMS = {"nuit": "night", "nocturne": "night", "conduite": "driving", "conduire": "driving", "voiture": "car", "boum": "explosion",
                  "combat": "fight", "rire": "laugh", "rires": "laugh", "lol": "laugh", "mdr": "laugh", "ptdr": "laugh", "haha": "laugh"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, bytes INTEGER NOT NULL, duration TEXT, clock TEXT,
    replaced_by TEXT, hashed_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paths(path TEXT PRIMARY KEY, source_id TEXT NOT NULL, bytes INTEGER NOT NULL, mtime_ns TEXT NOT NULL,
    dev INTEGER NOT NULL, ino INTEGER NOT NULL, listed INTEGER NOT NULL, origin TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS paths_source ON paths(source_id);
CREATE TABLE IF NOT EXISTS units(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, kind TEXT NOT NULL, recipe TEXT NOT NULL, stream INTEGER NOT NULL,
    core_start TEXT NOT NULL, core_end TEXT NOT NULL, read_start TEXT NOT NULL, read_end TEXT NOT NULL, cuts TEXT NOT NULL, box TEXT,
    commands INTEGER NOT NULL, decoded_seconds REAL NOT NULL, notes TEXT NOT NULL, measures_bytes INTEGER NOT NULL, completed_utc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS units_source ON units(source_id, kind, recipe, stream);
CREATE TABLE IF NOT EXISTS observations(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, kind TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
    stream INTEGER, value TEXT NOT NULL, origin TEXT NOT NULL, confidence TEXT, recipe TEXT NOT NULL, layer TEXT NOT NULL,
    unit_id TEXT, doc_id TEXT, evidence TEXT);
CREATE INDEX IF NOT EXISTS obs_source ON observations(source_id, kind, start);
CREATE INDEX IF NOT EXISTS obs_unit ON observations(unit_id);
CREATE TABLE IF NOT EXISTS ledger(seq INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, utc TEXT NOT NULL, costs TEXT NOT NULL);
"""

SOURCE_ID = {"type": "string", "pattern": "^src_[0-9a-f]{12}$"}
ROOTS = {"type": "array", "minItems": 1, "maxItems": 16, "items": IN_FOLDER}
EXCLUDE = {"type": "array", "maxItems": 32, "items": IN_FOLDER}
VIEWED = obj({"evidence": TEXT, "start": SECONDS, "end": SECONDS}, ("evidence", "start", "end"))
OBSERVATION = obj({"start": SECONDS, "end": SECONDS, "labels": {"type": "array", "maxItems": 32, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
                   "description": TEXT, "actions": {"type": "array", "maxItems": 32, "items": TEXT}, "confidence": CONFIDENCE,
                   "viewed": VIEWED, "observer": {"type": "string", "minLength": 1, "maxLength": 80},
                   "user_words": {"type": "string", "minLength": 1, "maxLength": 400}}, ("start", "end"))
CUE = obj({"start": SECONDS, "end": SECONDS, "text": {"type": "string", "minLength": 1, "maxLength": 600},
           "confidence": CONFIDENCE, "language": {"type": "string", "minLength": 1, "maxLength": 16}}, ("start", "end", "text"))


def source_id(sha):
    return "src_" + sha[:12]


def new_costs():
    return {key: 0 if key.endswith(("bytes_hashed", "files_hashed", "cache_hits", "units_reused", "units_completed", "commands")) else 0.0
            for key in COST_KEYS}


def _now():
    return timestamp(utc_now())


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _key(path):
    return os.path.normcase(os.path.realpath(path))


def label_key(text):
    """A label compared as its casefolded, accent-free English word: 'Nuit' and 'night' are one label."""
    folded = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii").casefold().strip()
    return LABEL_SYNONYMS.get(folded, folded)


def _peak_rss():
    """Peak working set (Windows) or resident size (POSIX) of this process in bytes; 0 where the platform gives no reading."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("peak", ctypes.c_size_t), ("current", ctypes.c_size_t),
                            ("peak_paged", ctypes.c_size_t), ("paged", ctypes.c_size_t), ("peak_nonpaged", ctypes.c_size_t),
                            ("nonpaged", ctypes.c_size_t), ("pagefile", ctypes.c_size_t), ("peak_pagefile", ctypes.c_size_t)]
            kernel, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            return int(counters.peak) if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb) else 0
        import resource
        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * (1 if sys.platform == "darwin" else 1024)
    except (ImportError, OSError, AttributeError, ValueError):
        return 0


def _under(path, folder):
    target, parent = _key(path), _key(folder).rstrip(os.sep)
    return target == parent or target.startswith(parent + os.sep)


def _merge(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _gaps(duration, spans):
    if duration is None:
        return []
    gaps, at = [], 0.0
    for start, end in _merge(spans):
        if start > at:
            gaps.append([at, min(start, duration)])
        at = max(at, end)
    if at < duration:
        gaps.append([at, duration])
    return [gap for gap in gaps if gap[1] > gap[0]]


def _subtract(spans, holes):
    """The parts of merged `spans` that no merged hole covers (both as [start, end] lists)."""
    holes, out = _merge(holes), []
    for start, end in spans:
        at = start
        for hole_start, hole_end in holes:
            if hole_end <= at or hole_start >= end:
                continue
            if hole_start > at:
                out.append([at, hole_start])
            at = max(at, hole_end)
        if at < end:
            out.append([at, end])
    return out


def _i64(value):
    """A device or inode number as SQLite's signed 64-bit INTEGER: Windows volume serials can exceed 2**63 (drive D: failed to store)."""
    return (int(value) + 2 ** 63) % 2 ** 64 - 2 ** 63


def unit_id(sid, kind, stream, core, recipe):
    return hashlib.sha256(_json([sid, kind, recipe, stream, core]).encode("utf-8")).hexdigest()[:24]


def _insert_observation(conn, oid, sid, obs, layer, recipe, unit=None, doc=None, evidence=None):
    conn.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (oid, sid, obs["kind"], float(obs["start"]), float(obs["end"]), obs.get("stream"), _json(obs.get("value", {})),
                  obs.get("origin") or "measured", obs.get("confidence"), recipe, layer, unit, doc,
                  _json(evidence) if evidence is not None else None))


def _busy_or_unavailable(error):
    text = str(error).lower()
    if "locked" in text or "busy" in text:
        return "The media index is busy with another writer. Nothing was changed: retry in a moment."
    if "database or disk is full" in text:   # sqlite's own word for a full disk, named like the OSError case
        return "The disk holding the media index is full: nothing more was written. Annotations and units stored before are kept; free disk space and repeat the action."
    if "readonly" in text or "read-only" in text or "unable to open" in text:
        return f"The media index folder is read-only or cannot be opened ({error}). Reads may still work; no index change was made."
    return f"The media index is unavailable ({error}). Nothing was changed; retry, or rebuild the index if it persists."


_COVERAGE = {}   # (index folder, source filter) -> (generation, rows): a page reuses the table while the index generation is unchanged
COVERAGE_CACHE_KEYS = 64


class Index:
    """An open index: reads run at any time; writes are short transactions through write()."""

    def __init__(self, ws, conn):
        self.ws, self.conn, self.folder = ws, conn, ws.folder / "index"

    @property
    def generation(self):
        return self.conn.execute("SELECT value FROM meta WHERE key='generation'").fetchone()[0]

    @contextlib.contextmanager
    def write(self):
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as error:
            raise ToolError(_busy_or_unavailable(error)) from error
        try:
            yield self.conn
            self.conn.execute("UPDATE meta SET value=? WHERE key='generation'", (uuid.uuid4().hex,))
            self.conn.execute("COMMIT")
        except sqlite3.Error as error:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise ToolError(_busy_or_unavailable(error)) from error
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise

    def _source(self, sid):
        row = self.conn.execute("SELECT id, sha256, bytes, duration, clock, replaced_by FROM sources WHERE id=?", (sid,)).fetchone()
        if row is None:
            return None
        paths = self.conn.execute("SELECT path, listed, mtime_ns, verified FROM paths WHERE source_id=? ORDER BY path", (sid,)).fetchall()
        listed = [item for item in paths if item[1]]
        primary = (listed or paths or [None])[0]
        # current: some listed path was hashed since its last stat (a stat-cache hit alone is unverified, C3); unverified: listed, never hashed since
        status = "changed" if row[5] else ("current" if any(item[3] for item in listed) else "unverified") if listed else "missing"
        return {"id": sid, "sha256": row[1], "path": primary[0] if primary else None, "aliases": [item[0] for item in paths if item is not primary],
                "bytes": row[2], "modified_ns": primary[2] if primary else None, "status": status,
                "duration": float(clocks.exact(row[3])) if row[3] else None, "clock": json.loads(row[4]) if row[4] else None,
                "replaced_by": row[5]}

    def source(self, sid):
        return self._source(sid)

    def sources(self, status=None):
        found = [self._source(row[0]) for row in self.conn.execute("SELECT id FROM sources ORDER BY id")]
        return [item for item in found if status is None or item["status"] == status]

    def find(self, path):
        row = self.conn.execute("SELECT source_id FROM paths WHERE path=?", (str(path),)).fetchone()
        return row[0] if row else None

    def picture_signal(self, sid, step=0.5):
        """(thumbnails, motion) of a whole source at every `step` seconds, from its stored picture units: the grey thumbnail of each
        step and the median frame change inside it. None when the units do not cover the file: the caller then measures the picture itself."""
        found = self._source(sid)
        rows = _unit_rows(self, sid, "picture", 0, f"picture@{analysis.RECIPES['picture']}") if found else []
        if not rows or not found["duration"] or not _tiles(rows, clocks.exact(found["clock"]["duration"])):
            return None
        count = max(1, round(found["duration"] / step))
        near, buckets = [None] * count, [[] for _ in range(count)]
        for row in rows:
            if self.conn.execute("SELECT 1 FROM observations WHERE unit_id=? AND kind='unreadable' LIMIT 1", (row[0],)).fetchone():
                return None                                   # a part nobody could read: no moment may be claimed or denied from it here
            measures = _load_unit(self, row)["measures"]
            for us, thumb in zip(measures["thumb_us"], measures["thumbs"]):
                k = min(count - 1, int(us / 1e6 / step + 1e-6))
                near[k] = near[k] or bytes.fromhex(thumb)
            for us, value in zip(measures["us"], measures["motion"]):
                if value == value:                            # not a number: the first frame of a file has no frame before it
                    buckets[min(count - 1, int(us / 1e6 / step + 1e-6))].append(value)
        for k in range(1, count):                             # a step between two samples (a rate that is not a whole number) shows the last one
            near[k] = near[k] or near[k - 1]
        if near[0] is None:
            return None
        return near, [round(statistics.median(values), 3) if values else None for values in buckets]

    def observations(self, source=None, kinds=None, start=None, end=None, origins=None):
        sql, args = ("SELECT id, source_id, kind, start, end, stream, value, origin, confidence, recipe, evidence FROM observations WHERE 1=1"), []
        if source is not None:
            sql, args = sql + " AND source_id=?", args + [source]
        if kinds:
            sql, args = sql + f" AND kind IN ({','.join('?' * len(kinds))})", args + list(kinds)
        if origins:
            sql, args = sql + f" AND origin IN ({','.join('?' * len(origins))})", args + list(origins)
        # A sound unit's rows are read once: the assembled rows of its stream stand for them (each event was counted twice, C9).
        sql += (" AND NOT (layer='unit' AND recipe LIKE 'sound@%' AND (source_id, stream) IN"
                " (SELECT source_id, stream FROM observations WHERE layer='assembled' AND recipe LIKE 'sound@%'))")
        if start is not None:
            sql, args = sql + " AND end > ?", args + [float(start)]
        if end is not None:
            sql, args = sql + " AND start < ?", args + [float(end)]
        rows = self.conn.execute(sql + " ORDER BY source_id, start, id", args).fetchall()
        found = [{"id": r[0], "source": r[1], "kind": r[2], "start": r[3], "end": r[4], "stream": r[5], "value": json.loads(r[6]),
                 "origin": r[7], "confidence": r[8], "recipe": r[9], "evidence": json.loads(r[10]) if r[10] else None} for r in rows]
        checked = {}
        for row in found:
            if row["kind"] == "label" and row["value"].get("viewed") and row["evidence"]:
                seen, why = _viewed_reason(self, row["source"], row["evidence"], row, checked)
                if not seen:
                    row["value"].update(viewed=False, viewed_reason=why)
        return found

    def verify(self, sid):
        """Re-hash every path of a source. Raises when any path no longer holds the indexed bytes."""
        item = self._source(sid)
        if item is None:
            raise ToolError(f"No source {sid} in this workspace's index.")
        if item["status"] == "changed":
            raise ToolError(f"{sid} changed since it was indexed: its path now holds {item['replaced_by']}. Scan the folder again; nothing was trusted.")
        if item["status"] == "missing":
            raise ToolError(f"{sid} is missing: no indexed path still lists it. Nothing was trusted.")
        checked = 0
        for path, listed in self.conn.execute("SELECT path, listed FROM paths WHERE source_id=?", (sid,)).fetchall():
            if not listed or not Path(path).is_file():
                continue
            checked += 1
            if media.file_sha256(Path(path)) != item["sha256"]:
                raise ToolError(f"{path} changed since it was indexed: its bytes are not {sid}. Scan the folder again; nothing was trusted.")
        return {"id": sid, "paths_checked": checked, "verified": checked > 0}

    def coverage(self, source=None):
        """Rows {source, level, kind, covered, missing, failed} per level: metadata, signal (picture, sound), evidence (viewed labels),
        semantic (speech). Spans are file seconds, half-open; a missing span is never a measured silence."""
        key, generation = (str(self.folder), source), self.generation
        if key in _COVERAGE and _COVERAGE[key][0] == generation:
            return _COVERAGE[key][1]
        rows = self._coverage_rows(source)
        if len(_COVERAGE) >= COVERAGE_CACHE_KEYS:   # shortcut: a per-process cache of whole coverage tables, bounded; a new generation replaces an entry
            _COVERAGE.clear()
        # A file can disappear or be replaced without changing the database generation.
        if not self.conn.execute("SELECT 1 FROM observations WHERE evidence IS NOT NULL LIMIT 1").fetchone():
            _COVERAGE[key] = (generation, rows)
        return rows

    def _coverage_rows(self, source):
        rows = []
        for item in self.sources():
            if source is not None and item["id"] != source:
                continue
            sid, clock = item["id"], item["clock"]
            duration = item["duration"]
            if item["status"] != "current":   # unverified or changed: nothing is covered until its bytes are hashed (analyze does it)
                note = "unverified: its bytes were not hashed since the last scan; analyze hashes them" if item["status"] == "unverified" else item["status"]
                for level, kind in (("metadata", "clock"), ("signal", "picture"), ("signal", "sound"), ("evidence", "label"), ("semantic", "speech")):
                    rows.append({"source": sid, "level": level, "kind": kind, "covered": [], "missing": _gaps(duration, []), "failed": [], "note": note})
                continue
            rows.append({"source": sid, "level": "metadata", "kind": "clock", "covered": [[0.0, duration]] if clock and duration is not None else [],
                         "missing": [] if clock else _gaps(duration, []), "failed": []})
            for kind, stream_key in (("picture", "video"), ("sound", "audio")):
                recipe = f"{kind}@{analysis.RECIPES[kind]}"
                covered = [[float(clocks.exact(r[0])), float(clocks.exact(r[1]))] for r in self.conn.execute(
                    "SELECT core_start, core_end FROM units WHERE source_id=? AND kind=? AND recipe=?", (sid, kind, recipe))]
                failed = [[r[0], r[1]] for r in self.conn.execute(
                    "SELECT start, end FROM observations WHERE source_id=? AND kind='unreadable' AND recipe=? AND layer='unit'", (sid, recipe))]
                covered = _subtract(_merge(covered), failed)     # an unreadable span inside a stored unit is failed, not covered
                has_stream = bool(clock and clock.get(stream_key))
                rows.append({"source": sid, "level": "signal", "kind": kind, "covered": _merge(covered), "missing": _gaps(duration, covered + failed),
                             "failed": failed, **({} if has_stream else {"note": f"no {stream_key} stream"})})
            for level, kind, where in (("evidence", "label", "viewed"), ("semantic", "speech", None)):
                spans = [[o["start"], o["end"]] for o in self.observations(source=sid, kinds=[kind])
                         if where is None or (o["value"].get(where) is True)]
                rows.append({"source": sid, "level": level, "kind": kind, "covered": _merge(spans), "missing": _gaps(duration, spans), "failed": []})
        return rows


@contextlib.contextmanager
def open_index(ws, create=False):
    """The workspace's index, checked for corruption and schema version. create=True makes a missing index (writes are then needed)."""
    if sqlite3 is None:
        raise ToolError("The media index needs Python's sqlite3 module, which this Python lacks. Nothing was changed.")
    folder = ws.folder / "index"
    path = folder / DB_NAME
    if not create and (not path.exists() or not path.stat().st_size):   # an empty file is what an interrupted creation leaves: a read never fills it
        raise ToolError("This workspace has no media index yet: run cutbridge_index scan first.")
    try:
        if create:
            folder.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=BUSY_SECONDS, isolation_level=None)
    except (OSError, sqlite3.Error) as error:
        raise ToolError(_busy_or_unavailable(error)) from error
    try:
        conn.execute("PRAGMA journal_mode=DELETE")     # a rollback journal: no -wal or -shm files on a synced or slow disk
        conn.execute("PRAGMA synchronous=FULL")
        if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("quick_check reports damage")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is None:
            conn.executescript(SCHEMA)
            conn.execute("INSERT INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
            conn.execute("INSERT INTO meta VALUES('generation', ?)", (uuid.uuid4().hex,))
        version = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        if version is None or version[0] != SCHEMA_VERSION:
            raise ToolError(f"The media index has schema {version[0] if version else '?'}; this CutBridge reads {SCHEMA_VERSION}. "
                            "Run cutbridge_index rebuild with confirm true: its documents are kept.")
    except ToolError:
        conn.close()
        raise
    except sqlite3.Error as error:
        conn.close()
        if any(word in str(error).lower() for word in ("readonly", "unable to open", "disk is full")):   # the machine's state, not a damaged index
            raise ToolError(_busy_or_unavailable(error)) from error
        raise ToolError(f"The media index is corrupt or not an index ({error}). Nothing was deleted: run cutbridge_index rebuild with "
                        "confirm true; it quarantines the file and restores annotations from their documents.") from error
    try:
        yield Index(ws, conn)
    finally:
        conn.close()


@contextlib.contextmanager
def _slot(home):
    """One of SLOTS FFmpeg slots, held as an OS file lock: it frees itself when the process dies."""
    deadline = time.monotonic() + SLOT_WAIT
    home.mkdir(parents=True, exist_ok=True)
    while True:
        for number in range(SLOTS):
            stack = contextlib.ExitStack()
            try:
                stack.enter_context(file_lock(home / f"ffmpeg-slot-{number}.lock"))
            except TimeoutError:
                stack.close()
                continue
            with stack:
                yield
            return
        if time.monotonic() >= deadline:
            raise ToolError("Every FFmpeg slot stayed busy for 15 minutes. Nothing was analysed further; retry later.")
        time.sleep(0.2)


def _identify(conn, path, st, sha, origin):
    """Bind a path to the content it holds now. Returns new, alias, same or changed (the path held other bytes before)."""
    sid = source_id(sha)
    known = conn.execute("SELECT source_id FROM paths WHERE path=?", (path,)).fetchone()
    had = conn.execute("SELECT sha256 FROM sources WHERE id=?", (sid,)).fetchone()
    if had is not None and had[0] != sha:
        raise ToolError("Two different contents share one short identifier; nothing was stored. Report this with the file.")
    others = conn.execute("SELECT COUNT(*) FROM paths WHERE source_id=?", (sid,)).fetchone()[0]
    if had is None:
        conn.execute("INSERT INTO sources(id, sha256, bytes, hashed_utc, replaced_by) VALUES(?,?,?,?,NULL)", (sid, sha, st.st_size, _now()))
    if known is None:
        conn.execute("INSERT INTO paths(path, source_id, bytes, mtime_ns, dev, ino, listed, origin, verified) VALUES(?,?,?,?,?,?,1,?,1)",
                     (path, sid, st.st_size, str(st.st_mtime_ns), _i64(st.st_dev), _i64(st.st_ino), origin))
        outcome = "alias" if had is not None or others else "new"
    else:
        conn.execute("UPDATE paths SET source_id=?, bytes=?, mtime_ns=?, dev=?, ino=?, listed=1, verified=1 WHERE path=?",
                     (sid, st.st_size, str(st.st_mtime_ns), _i64(st.st_dev), _i64(st.st_ino), path))
        outcome = "same" if known[0] == sid else "changed"
        if known[0] != sid and not conn.execute("SELECT 1 FROM paths WHERE source_id=? AND listed=1 LIMIT 1", (known[0],)).fetchone():
            # Only when no listed path still holds the old bytes: a copy that survives keeps the old source current (C-lot, index.py:428)
            conn.execute("UPDATE sources SET replaced_by=? WHERE id=?", (sid, known[0]))
    conn.execute("UPDATE sources SET replaced_by=NULL WHERE id=?", (sid,))
    return outcome


def _stat_stamp(st):
    return (st.st_size, str(st.st_mtime_ns), _i64(st.st_dev), _i64(st.st_ino))


def _stat_or_refuse(path):
    try:
        return path.stat()
    except OSError as error:
        raise ToolError(f"{path} is no longer there ({error.strerror or error}): scan its folder again; nothing was recorded.") from error


def _unreadable(reply, path, reason="unreadable_entry"):
    reply["unreadable_files"] += 1   # a file that could not be stat'ed or read: the scan is then not complete
    reply["skipped"][reason] = reply["skipped"].get(reason, 0) + 1
    if len(reply["unreadable"]) < media.MAX_NAMED_UNREADABLE:
        reply["unreadable"].append({"path": str(path), "reason": reason})


def _scan_work(call, roots, excluded, recursive, progress, cancelled, costs):
    ws = call.ws
    reply = {"roots": len(roots), "listed": 0, "new": 0, "aliases": 0, "changed": 0, "cache_hits": 0, "hashed": 0, "missing": 0,
             "skipped": {}, "unreadable": [], "unreadable_files": 0, "truncated": [], "unreadable_roots": [], "stopped": None, "complete": False}
    excluded = [*excluded, str(ws.folder), str(call.cache)]
    found, complete_roots = {}, []
    for root in roots:
        offset, token, root_ok = 0, None, True
        while True:
            started = time.perf_counter()
            try:
                listed = media.list_media(root, recursive=recursive, limit=LIST_PAGE, offset=offset, token=token)
            except ToolError as error:   # a listing that changed between pages is refused: the root is not complete
                reply["unreadable_roots"].append({"root": root, "why": str(error)[:200]})
                root_ok = False
                break
            costs["list_seconds"] += time.perf_counter() - started
            token = listed["token"]
            if offset == 0:   # every page walks the whole tree again: skip counts and names come from the first page only
                for reason, count in listed["skipped_reasons"].items():
                    reply["skipped"][reason] = reply["skipped"].get(reason, 0) + count
                reply["unreadable"] = (reply["unreadable"] + listed["unreadable"])[:media.MAX_NAMED_UNREADABLE]
            if listed["truncated"]:
                reply["truncated"].append({"root": root, "why": listed["truncated_reason"]})
                root_ok = False
            for item in listed["media"]:
                if any(inside_dir(item["path"], folder) for folder in excluded):
                    reply["skipped"]["excluded"] = reply["skipped"].get("excluded", 0) + 1
                    continue
                try:
                    item["path"].encode("utf-8")
                except UnicodeEncodeError:   # a name Windows allows and no text file can hold: named, and the rest of the folder is still indexed
                    _unreadable(reply, item["path"].encode("utf-8", "backslashreplace").decode("utf-8"), "name_not_text")
                    continue
                found.setdefault(_key(item["path"]), str(Path(item["path"])))   # overlapping roots list a file once; one spelling per path
            progress("listing", len(found), None, root=root)
            if listed["next_offset"] is None:
                break
            offset = listed["next_offset"]
        if root_ok:
            complete_roots.append(root)
    reply["listed"] = len(found)
    paths = list(found.values())
    with open_index(ws, create=True) as idx:
        for start in range(0, len(paths), COMMIT_EVERY):
            if cancelled():
                reply["stopped"] = "cancelled"
                break
            chunk, ops = paths[start:start + COMMIT_EVERY], []
            for path in chunk:
                try:
                    st = os.stat(path)
                except OSError:
                    _unreadable(reply, path)
                    continue
                known = idx.conn.execute("SELECT source_id, bytes, mtime_ns, dev, ino FROM paths WHERE path=?", (path,)).fetchone()
                if known and tuple(known[1:]) == _stat_stamp(st):
                    # A same-size, same-time rewrite keeps this stamp: the hit is unverified until the bytes are hashed (analyze does it).
                    reply["cache_hits"] += 1
                    costs["cache_hits"] += 1
                    ops.append((path, None, st))
                    continue
                started = time.perf_counter()
                try:
                    sha = media.file_sha256(Path(path))
                except OSError:
                    _unreadable(reply, path)
                    continue
                costs["hash_seconds"] += time.perf_counter() - started
                costs["bytes_hashed"] += st.st_size
                costs["files_hashed"] += 1
                reply["hashed"] += 1
                ops.append((path, sha, st))
            with idx.write() as conn:
                for path, sha, st in ops:
                    if sha is None:
                        conn.execute("UPDATE paths SET listed=1, verified=0 WHERE path=?", (path,))
                        continue
                    outcome = _identify(conn, path, st, sha, "scan")
                    key = {"new": "new", "alias": "aliases", "changed": "changed"}.get(outcome)
                    if key:
                        reply[key] += 1
            progress("hash", min(start + COMMIT_EVERY, len(paths)), len(paths))
        if reply["stopped"] is None:
            listed_now = set(paths)
            gone = [path for (path,) in idx.conn.execute("SELECT path FROM paths WHERE listed=1").fetchall()
                    if path not in listed_now and any(_under(path, root) for root in complete_roots)]
            with idx.write() as conn:
                conn.executemany("UPDATE paths SET listed=0 WHERE path=?", [(path,) for path in gone])
            reply["missing"] = len(gone)
        reply["complete"] = (reply["stopped"] is None and not reply["truncated"] and not reply["unreadable_roots"]
                             and not reply["unreadable_files"])
        reply["sources"] = dict(Counter(item["status"] for item in idx.sources()))
        reply["generation"] = idx.generation
    return reply


def _probe(call, path, sha, costs):
    started = time.perf_counter()
    with media.content_keys({path: sha}):
        clock = analysis.clock(path, call.cache)
    costs["probe_seconds"] += time.perf_counter() - started
    return clock


def _plan(clock, kinds):
    duration = clocks.exact(clock["duration"]) if clock.get("duration") is not None else None
    if duration is None:
        raise ToolError("the file has no known duration, so its analysis units cannot be laid out")
    units = []
    # Picture and sound units never share a decode: each one is its own FFmpeg command over its own read span, with its own
    # filter graph and stream clock. Sharing one pass would tie the two recipes to one read window and one timestamp origin.
    if "picture" in kinds and clock.get("video") and clock["video"].get("rate"):
        units += [{**unit, "kind": "picture", "stream": 0} for unit in analysis.windows(duration, *WINDOW)]
    if "sound" in kinds:
        for stream in range(len(clock.get("audio", []))):
            units += [{**unit, "kind": "sound", "stream": stream} for unit in analysis.windows(duration, *WINDOW)]
    return units


def _unit_keys(sid, clock, kinds):
    """{unit id: (kind, stream, core, recipe)} of a source's units: the key a stored unit is found by (see analysis.DEPENDS)."""
    keys = {}
    for unit in _plan(clock, kinds):
        recipe = f"{unit['kind']}@{analysis.RECIPES[unit['kind']]}"
        keys[unit_id(sid, unit["kind"], unit["stream"], unit["core"], recipe)] = (unit["kind"], unit["stream"], tuple(unit["core"]), recipe)
    return keys


def _store_unit(idx, sid, uid, unit, result, costs):
    recipe = result["recipe"]
    measures_bytes = 0
    started = time.perf_counter()
    if unit["kind"] == "picture":
        blob = zlib.compress(json.dumps({key: list(values) for key, values in result["measures"].items()}, allow_nan=True).encode("utf-8"), 6)
        measures_bytes = len(blob)
        target = idx.folder / "units" / f"{uid}.zl"
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{uid}-{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(blob)
        os.replace(temporary, target)   # published before the unit row: a reader never sees a unit without its measures
    with idx.write() as conn:
        conn.execute("DELETE FROM observations WHERE unit_id=?", (uid,))
        conn.execute("INSERT OR REPLACE INTO units VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (uid, sid, unit["kind"], recipe, unit["stream"], result["core"][0], result["core"][1], result["read"][0], result["read"][1],
                      _json(result["cuts_us"]), _json(result["box"]) if result["box"] else None, result["commands"], float(result["decoded_seconds"]),
                      _json(result["notes"]), measures_bytes, _now()))
        for number, obs in enumerate(result["observations"]):
            _insert_observation(conn, f"{uid}:{number}", sid, obs, "unit", recipe, unit=uid)
    costs["store_seconds"] += time.perf_counter() - started
    costs["units_completed"] += 1
    costs["commands"] += result["commands"]
    costs["decoded_seconds"] += result["decoded_seconds"]


def _store_failed(idx, sid, uid, unit, result, costs):
    """A unit whose decode failed: its unreadable interval is kept, but no units row is written, so the span is neither covered nor
    reused and the next analyze measures it again (C5, M3)."""
    with idx.write() as conn:
        conn.execute("DELETE FROM units WHERE id=?", (uid,))            # an older complete row of this unit must not stay covered
        conn.execute("DELETE FROM observations WHERE unit_id=?", (uid,))
        for number, obs in enumerate(result["observations"]):
            _insert_observation(conn, f"{uid}:{number}", sid, obs, "unit", result["recipe"], unit=uid)
    costs["commands"] += result["commands"]


def _measures_ok(idx, uid):
    """True when a picture unit's measures file exists and reads back whole (a torn file is measured again, never raised)."""
    try:
        json.loads(zlib.decompress((idx.folder / "units" / f"{uid}.zl").read_bytes()).decode("utf-8"))
        return True
    except (OSError, zlib.error, ValueError):
        return False


def _unit_rows(idx, sid, kind, stream, recipe):
    rows = idx.conn.execute("SELECT id, kind, recipe, stream, core_start, core_end, read_start, read_end, cuts, box FROM units "
                            "WHERE source_id=? AND kind=? AND stream=? AND recipe=?", (sid, kind, stream, recipe)).fetchall()
    kept = []
    for row in rows:
        if kind == "picture" and not _measures_ok(idx, row[0]):
            # Derived data lost or tore its measures file: the unit is not complete any more and is measured again.
            with idx.write() as conn:
                conn.execute("DELETE FROM units WHERE id=?", (row[0],))
                conn.execute("DELETE FROM observations WHERE unit_id=?", (row[0],))
            continue
        kept.append(row)
    return sorted(kept, key=lambda row: clocks.exact(row[4]))


def _tiles(rows, duration):
    expected = [(clocks.exact(unit["core"][0]), clocks.exact(unit["core"][1])) for unit in analysis.windows(duration, *WINDOW)]
    return [(clocks.exact(row[4]), clocks.exact(row[5])) for row in rows] == expected


def _load_unit(idx, row):
    uid, kind, recipe, stream, core_start, core_end, read_start, read_end, cuts, box = row
    unit = {"id": uid, "kind": kind, "recipe": recipe, "stream": stream, "core": [core_start, core_end], "read": [read_start, read_end],
            "cuts_us": json.loads(cuts), "box": json.loads(box) if box else None}
    unit["observations"] = [{"kind": r[0], "start": r[1], "end": r[2], "stream": r[3], "value": json.loads(r[4]), "origin": r[5],
                             "confidence": r[6], "recipe": r[7]}
                            for r in idx.conn.execute("SELECT kind, start, end, stream, value, origin, confidence, recipe FROM observations "
                                                      "WHERE unit_id=? ORDER BY id", (uid,))]
    if kind == "picture":
        try:
            unit["measures"] = json.loads(zlib.decompress((idx.folder / "units" / f"{uid}.zl").read_bytes()).decode("utf-8"))
        except (OSError, zlib.error, ValueError) as error:
            raise ToolError(f"The measures of unit {uid} are unreadable ({error}): analyze again to measure that span.") from error
    return unit


def _assemble(idx, sid, clock, costs):
    """Shots from the picture units and sound from the sound units of each stream, once those units tile the whole file."""
    duration = clocks.exact(clock["duration"])
    # A file whose units do not tile (a failed decode, a unit not measured yet) has no assembled rows: stale ones go too.
    if clock.get("video") and clock["video"].get("rate"):
        recipe = f"picture@{analysis.RECIPES['picture']}"
        rows = _unit_rows(idx, sid, "picture", 0, recipe)
        shots = None
        if rows and _tiles(rows, duration):
            try:
                shots = analysis.assemble_shots(clock, [_load_unit(idx, row) for row in rows])
            except ToolError:
                shots = None
        with idx.write() as conn:
            # Every earlier assembly of this kind goes, whatever its recipe version: ids are unique per source and kind.
            conn.execute("DELETE FROM observations WHERE source_id=? AND layer='assembled' AND recipe LIKE 'picture@%'", (sid,))
            for number, shot in enumerate(shots or []):
                _insert_observation(conn, f"{sid}:shot:{number}", sid, shot, "assembled", recipe)
    for stream in range(len(clock.get("audio", []))):
        recipe = f"sound@{analysis.RECIPES['sound']}"
        rows = _unit_rows(idx, sid, "sound", stream, recipe)
        merged = analysis.assemble_sound([_load_unit(idx, row) for row in rows]) if rows and _tiles(rows, duration) else []
        with idx.write() as conn:
            conn.execute("DELETE FROM observations WHERE source_id=? AND layer='assembled' AND recipe LIKE 'sound@%' AND stream=?", (sid, stream))
            for number, obs in enumerate(merged):
                _insert_observation(conn, f"{sid}:sound{stream}:{number}", sid, obs, "assembled", recipe)


def _analyze_work(call, request, progress, cancelled, costs):
    levels = request.get("levels", ["metadata", "signal"])
    kinds = request.get("kinds", ["picture", "sound"])
    deadline = time.monotonic() + request["max_seconds"] if "max_seconds" in request else math.inf
    reply = {"sources": 0, "units_completed": 0, "units_reused": 0, "not_analysed": [], "refused": [], "failed": [], "stopped": None}
    with open_index(call.ws, create=True) as idx:
        # unverified sources are analysed too: this hash is what verifies them
        known = {item["id"] for item in idx.sources() if item["status"] in ("current", "unverified")}   # what a scan may add during the run
        ids = list(request.get("sources") or []) or [item["id"] for item in idx.sources() if item["status"] in ("current", "unverified")]
        if not ids:
            reply["nothing"] = "no current or unverified source: scan the folders first"
        finished, partial = set(), None
        for sid in ids:
            if cancelled():
                reply["stopped"] = "cancelled"
                break
            if time.monotonic() > deadline:
                reply["stopped"] = "max_seconds"
                break
            partial = sid
            item = idx.source(sid)
            if item is None:
                reply["refused"].append({"source": sid, "why": "unknown source: scan its folder first"})
                continue
            if item["status"] not in ("current", "unverified"):
                reply["not_analysed"].append({"source": sid, "status": item["status"]})
                continue
            path = Path(item["path"])
            started = time.perf_counter()
            try:
                sha, st = media.file_sha256(path), path.stat()
            except OSError as error:
                reply["refused"].append({"source": sid, "why": f"unreadable now: {error.strerror or error}"})
                continue
            costs["hash_seconds"] += time.perf_counter() - started
            costs["bytes_hashed"] += st.st_size
            costs["files_hashed"] += 1
            if sha != item["sha256"]:
                # The bytes changed under an unchanged stat: the path now holds another source. Nothing old is reused.
                with idx.write() as conn:
                    _identify(conn, str(path), st, sha, "analyze")
                reply["not_analysed"].append({"source": sid, "status": "changed", "now": source_id(sha)})
                if source_id(sha) not in ids:   # the bytes that are there now are measured in this pass, not left silent
                    ids.append(source_id(sha))
                continue
            with idx.write() as conn:      # the bytes were hashed now: the path is verified (unverified sources become current)
                conn.execute("UPDATE paths SET verified=1 WHERE path=?", (item["path"],))
            reply["sources"] += 1
            try:
                clock = _probe(call, path, sha, costs)
            except ToolError as error:
                reply["failed"].append({"source": sid, "stage": "probe", "why": str(error)[:300]})
                continue
            with idx.write() as conn:
                conn.execute("UPDATE sources SET duration=?, clock=? WHERE id=?", (clock.get("duration"), _json(clock), sid))
            # A requested kind whose stream the file lacks is named, never read as measured silence. Nothing is left to measure: complete stays true.
            absent = [kind for kind in kinds if (kind == "sound" and not clock.get("audio")) or
                      (kind == "picture" and not (clock.get("video") or {}).get("rate"))]
            if absent:
                reply.setdefault("no_stream", []).append({"source": sid, "kinds": absent})
            if "signal" not in levels:
                finished.add(sid)
                continue
            try:
                plan = _plan(clock, kinds)
            except ToolError as error:
                reply["failed"].append({"source": sid, "stage": "plan", "why": str(error)[:300]})
                continue
            for unit in plan:
                recipe = f"{unit['kind']}@{analysis.RECIPES[unit['kind']]}"
                uid = unit_id(sid, unit["kind"], unit["stream"], unit["core"], recipe)
                # A picture unit is reused only with its measures file: without it the row is not complete and is measured again.
                done = idx.conn.execute("SELECT 1 FROM units WHERE id=?", (uid,)).fetchone()
                if done and (unit["kind"] == "sound" or _measures_ok(idx, uid)):
                    costs["units_reused"] += 1
                    reply["units_reused"] += 1
                    continue
                if cancelled() or time.monotonic() > deadline:
                    reply["stopped"] = "cancelled" if cancelled() else "max_seconds"
                    break
                progress("decode", reply["units_completed"], None, source=sid, kind=unit["kind"], core=unit["core"])
                try:   # an export or render that holds every FFmpeg slot past SLOT_WAIT stops this run; nothing of the unit is started or stored
                    with media.content_keys({path: sha}), _slot(call.bridge.home):
                        started = time.perf_counter()
                        try:
                            result = analysis.analyse(path, call.cache, clock, unit, cancelled)
                        except analysis.Cancelled:
                            reply["stopped"] = "cancelled"
                            break
                        except ToolError as error:
                            reply["failed"].append({"source": sid, "stage": "decode", "span": unit["core"], "why": str(error)[:300]})
                            break
                        finally:
                            costs["decode_seconds"] += time.perf_counter() - started
                except ToolError:
                    reply["stopped"] = "busy"
                    break
                if result.get("failed"):   # analysis keeps the failure as an unreadable span: never stored as a complete unit
                    _store_failed(idx, sid, uid, unit, result, costs)
                    reply["failed"].append({"source": sid, "stage": "decode", "span": unit["core"], "why": result["failed"]})
                    continue
                # A same-size, same-time rewrite keeps the stat, so the bytes are hashed again before the unit is published.
                started = time.perf_counter()
                try:
                    unchanged = _stat_stamp(path.stat()) == _stat_stamp(st) and media.file_sha256(path) == sha
                except OSError:
                    unchanged = False
                costs["hash_seconds"] += time.perf_counter() - started
                costs["bytes_hashed"] += st.st_size
                costs["files_hashed"] += 1
                if not unchanged:   # the file changed while it was decoded: this unit measures bytes the identity does not cover
                    reply["refused"].append({"source": sid, "why": "changed while it was decoded: the unit was not stored; analyse again to identify the new bytes"})
                    break
                _store_unit(idx, sid, uid, unit, result, costs)
                reply["units_completed"] += 1
            if "signal" in levels and reply["stopped"] is None:
                _assemble(idx, sid, clock, costs)
            if reply["stopped"] is None:
                finished.add(sid)
            if reply["stopped"]:
                break
        if reply["stopped"]:   # the sources a stop left behind are named, so a later reader knows what is still unknown
            accounted = finished | {row["source"] for key in ("not_analysed", "refused", "failed") for row in reply[key]}
            reply["not_analysed"] += [{"source": sid, "status": "stopped" if sid == partial else "not_reached"} for sid in ids if sid not in accounted]
        # A scan that adds a source during this run is named, never counted as done: ids analyse hashed or re-identified itself are in ids.
        added = sorted(item["id"] for item in idx.sources() if item["status"] in ("current", "unverified") and item["id"] not in known | set(ids))
        reply["not_analysed"] += [{"source": sid, "status": "added_during_run"} for sid in added]
    for row in reply["not_analysed"]:   # a replaced file: the source asked for is gone (not complete), and whether its new bytes were measured is said
        if row.get("now") in finished:
            row["now_measured"] = True
    reply["complete"] = bool(ids) and reply["stopped"] is None and not reply["failed"] and not reply["refused"] and not reply["not_analysed"]
    return reply


def _ledger(call, action, costs):
    """Record a run's costs and this process's peak memory. Returns False when the index cannot take the record: the work itself is never undone for it."""
    costs = {**costs, PEAK: _peak_rss()}
    try:
        with open_index(call.ws, create=True) as idx, idx.write() as conn:
            conn.execute("INSERT INTO ledger(action, utc, costs) VALUES(?,?,?)", (action, _now(), _json({k: round(v, 3) if isinstance(v, float) else v for k, v in costs.items()})))
    except (ToolError, *DB_ERRORS):
        return False
    return True


def _job(call, label, action, request, work):
    """Run work(progress, cancelled, costs) now, or as a job of this process. Costs are written even when the work fails."""
    costs = new_costs()

    def run(progress, cancelled):
        try:
            return work(progress, cancelled, costs)
        except OSError as error:
            named = _disk_full(error)
            if named is error:
                raise
            raise named from error
        finally:
            _ledger(call, action, costs)
    if request.get("background"):
        return call.job(label, run, request.get("max_seconds", 86400), f"index-{action}")
    return run(lambda *args, **facts: None, lambda: False)


def _scan(call, request):
    roots = [str(absolute_path(root, directory=True, label="roots")) for root in request["roots"]]
    excluded = [str(absolute_path(item, directory=True, label="exclude")) for item in request.get("exclude", [])]
    recursive = request.get("recursive", True)
    return _job(call, "Index scan", "scan", request, lambda progress, cancelled, costs: _scan_work(call, roots, excluded, recursive, progress, cancelled, costs))


def _analyze(call, request):
    return _job(call, "Index analysis", "analyze", request, lambda progress, cancelled, costs: _analyze_work(call, request, progress, cancelled, costs))


def _job_view(call, job_id):
    """A scan or analysis job as this process sees it: its stage and units from the shared response file, and whether it was cancelled."""
    response = call.bridge.job_status(job_id)
    progress = response.get("progress") or {}
    view = {"job_id": job_id, "kind": response.get("kind"), "task": response.get("task"), "state": response.get("state"),
            "finished": response.get("state") != "running", "cancelled": bool(response.get("cancelled")),
            "stage": progress.get("stage"), "units_done": progress.get("done"), "units_total": progress.get("total")}
    if response.get("error"):
        view["error"] = response["error"]
    result = response.get("result")
    if isinstance(result, dict):   # a finished job names what it did not analyse (stopped, changed, unreadable or not reached)
        view["result"] = {key: result[key] for key in RESULT_FACTS if key in result}
    return view


def _sizes(paths):
    """Total bytes of the files still there: one that a writer removed meanwhile counts as nothing."""
    total = 0
    for item in paths:
        with contextlib.suppress(OSError):
            total += item.stat().st_size
    return total


def _status(call, request):
    ws = call.ws
    job = _job_view(call, request["job_id"]) if request.get("job_id") else None
    path = ws.folder / "index" / DB_NAME
    if not path.exists():
        return {"index": "absent", "job": job, "next": "Run cutbridge_index scan with the folders to index."}
    with open_index(ws) as idx:
        sources = Counter(item["status"] for item in idx.sources())
        units = idx.conn.execute("SELECT COUNT(*) FROM units").fetchone()[0]
        observations = idx.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        generation = idx.generation
        units_bytes = sum(item.stat().st_size for item in (idx.folder / "units").glob("*.zl")) if (idx.folder / "units").is_dir() else 0
        # Temporary files are a write in progress or one a crash left: named apart, never deleted here.
        temporary = list((idx.folder / "units").glob(".*.tmp")) if (idx.folder / "units").is_dir() else []
        quarantined = list(idx.folder.glob(f"{DB_NAME}.quarantine-*"))
    active, held = _sizes(temporary), _sizes(quarantined)
    # Derived clips and cached results live in the media cache, outside the index folder: counted apart, never deleted here.
    cached = sum(item.stat().st_size for item in call.cache.iterdir() if item.is_file() and media.CACHE_NAME.fullmatch(item.name)) if call.cache.is_dir() else 0
    documents = 0
    for doc_id, info in ws.index().items():
        if info.get("type") == "annotation" and "superseded_by" not in info and (ws.documents / f"{doc_id}.json").is_file():
            documents += (ws.documents / f"{doc_id}.json").stat().st_size
    return {"index": "present", "job": job, "schema": SCHEMA_VERSION, "generation": generation, "sources": dict(sources), "units_complete": units,
            "observations": observations, "bytes": {"database": path.stat().st_size, "unit_measures": units_bytes, "annotation_documents": documents,
                                                    "derived_clips": cached, "active_work": active, "quarantined": held},
            "temporary_files": len(temporary), "quarantined_files": len(quarantined),
            "bytes_note": "Index pages, derived measures, annotation documents, derived clips (media cache entries) and active work (temporary "
                          "files of a write in progress or a crash) are counted apart; media files are never counted here."}


def _sources(call, request):
    with open_index(call.ws) as idx:
        rows = [{"id": item["id"], "status": item["status"], "path": item["path"], "bytes": item["bytes"], "duration": item["duration"],
                 "aliases": len(item["aliases"])} for item in idx.sources(request.get("status"))]
        return _page(call, "sources", rows, idx.generation)


def _coverage(call, request):
    with open_index(call.ws) as idx:
        rows = idx.coverage(request.get("source"))
        return _page(call, "coverage", rows, idx.generation)


def _page(call, key, rows, generation):
    """A page of rows with the exact count it leaves out, so a truncated reply names what it does not show."""
    page = call.page(key, rows, generation)
    return {**page, "left_out": page["total"] - page["offset"] - len(page[key])}


def _cancel(call, request):
    return call.bridge.cancel_analysis(request["job_id"])


def _recheck(call, request):
    from .quality import recheck
    with open_index(call.ws, create=True) as idx:   # the access analyze has: it drops stored units, which are a cache
        item = idx.source(request["source"])
        if item is None or item["status"] != "current":
            raise ToolError(f"{request['source']} is not a current indexed source: scan its folder before rechecking it. Nothing was measured.")
        spans = [[float(start), float(end)] for start, end in request["changes"]] or None
        # window is the index grid, so a measured unit is the stored unit it replaces; the measures themselves are not stored
        reply = recheck(Path(item["path"]), call.cache, spans, request.get("context", 2.0), window=WINDOW)
        with idx.write() as conn:
            dropped = _drop_units(idx, conn, item["id"], None if reply["coverage"] == "whole_file" else reply["spans"])
    return {**reply, "stored": False, "units_dropped": dropped}


def _drop_units(idx, conn, sid, spans):
    """Delete the stored units whose read window touches a span (None: every unit of the source), with their observations and measures.
    Assembled rows of the source go too: analyze assembles them again from the units that remain. Returns the number of units dropped."""
    doomed = [uid for uid, start, end in conn.execute("SELECT id, read_start, read_end FROM units WHERE source_id=?", (sid,)).fetchall()
              if spans is None or any(float(clocks.exact(start)) < stop and begin < float(clocks.exact(end)) for begin, stop in spans)]
    for uid in doomed:
        conn.execute("DELETE FROM observations WHERE unit_id=?", (uid,))
        conn.execute("DELETE FROM units WHERE id=?", (uid,))
        with contextlib.suppress(OSError):   # a locked measures file stays; no row refers to it any more
            (idx.folder / "units" / f"{uid}.zl").unlink()
    if doomed:
        conn.execute("DELETE FROM observations WHERE source_id=? AND layer='assembled'", (sid,))
    return len(doomed)


def _costs(call, request):
    with open_index(call.ws) as idx:
        runs = idx.conn.execute("SELECT action, utc, costs FROM ledger ORDER BY seq DESC LIMIT 20").fetchall()
    totals = new_costs()
    for _, _, text in runs:
        for key, value in json.loads(text).items():
            totals[key] = max(totals.get(key, 0), value) if key == PEAK else totals.get(key, 0) + value
    return {"runs": len(runs), "totals": {k: round(v, 3) if isinstance(v, float) else v for k, v in totals.items()},
            "recent": [{"action": a, "utc": u, "costs": json.loads(c)} for a, u, c in runs[:5]],
            "notes": "Phases: hash (content identity), probe (stream clocks), decode (FFmpeg analysis), store (writes), transcribe (model). "
                     "bytes_hashed is the only byte count: decoded bytes are not measured. A failed run still records its completed work. "
                     "peak_rss_bytes is the largest process peak of the recent runs (0: the platform gives no reading); each run's own is in recent."}


def recheck_spans(changes, duration, context=2.0):
    """Which intervals of a finished render to measure again after an edit. Local spans are a partial review; the whole-file measures
    stay whole-file. changes: [[start, end]] in file seconds, or None when the changed boundary is unknown."""
    whole = ["decoding_errors", "integrated_loudness", "true_peak"]
    if not changes or duration is None or duration <= 0:
        return {"coverage": "whole_file", "reason": "no changed span with known boundaries", "spans": [[0.0, duration]], "whole_file": whole}
    spans = []
    for start, end in changes:
        if not 0 <= start < end <= duration:
            return {"coverage": "whole_file", "reason": f"changed span {start}..{end} lies outside the file or is empty", "spans": [[0.0, duration]], "whole_file": whole}
        spans.append([max(0.0, start - context), min(duration, end + context)])
    merged = _merge(spans)
    return {"coverage": "local", "spans": merged, "context_seconds": context, "whole_file": whole,
            "fraction": round(sum(end - start for start, end in merged) / duration, 4),
            "labelled": "partial: picture and sound measures inside these spans only; the whole-file measures are not recomputed here"}


def _label_conflicts(known, entries):
    """Overlapping label spans whose label sets share no label. They are kept side by side and reported, never merged."""
    def names(labels):
        return {label_key(label["text"]) for label in labels}
    stored = [(o["start"], o["end"], names(o["value"]["labels"])) for o in known]
    new = [(e["start"], e["end"], names(e["value"]["labels"])) for e in entries]
    found = []
    for i, (s, e, labels) in enumerate(new):
        for is_stored, pool in ((True, stored), (False, new[i + 1:])):
            for other_start, other_end, other in pool:
                if labels and other and s < other_end and other_start < e and not labels & other:
                    found.append({"span": [max(s, other_start), min(e, other_end)], "labels": sorted(labels), "against": sorted(other),
                                  "stored": is_stored})
    return found


def _evidence_document(ws, ref):
    """(document, None) for the id of a current evidence document of this workspace, else (None, why)."""
    info = ws.index().get(ref)
    if info is None or info.get("type") != "evidence" or "superseded_by" in info:
        return None, f"unknown evidence id {ref}: no current evidence document of this workspace has it"
    document, modified = ws.read(ref, info)
    if document is None or modified:
        return None, f"evidence document {ref} is missing or was changed outside CutBridge"
    return document, None


def _viewed_reason(idx, sid, viewed, obs, checked):
    """(seen, reason) for the evidence an observation names: only the id of an evidence document recorded for this source by
    cutbridge_index evidence. A raw path is not evidence: any file could be named as a view of any span."""
    if viewed["end"] <= viewed["start"]:
        return False, "evidence span is empty"
    if not re.fullmatch(r"[0-9a-f]{16}", str(viewed["evidence"])):
        return False, "viewed.evidence must be the id of an evidence document (cutbridge_index evidence), not a path"
    document, why = _evidence_document(idx.ws, viewed["evidence"])
    if document is None:
        return False, why
    if document.get("source_id") != sid:
        return False, "the evidence was recorded for another source"
    shown = (document["start"], document["end"])
    if not Path(document["path"]).is_file():
        return False, "evidence file not found (a stale handle)"
    if not (shown[0] <= viewed["start"] <= obs["start"] and obs["end"] <= viewed["end"] <= shown[1]):
        return False, f"the evidence does not cover the span (it shows {shown[0]}..{shown[1]} s)"
    if not document.get("sha256") or not document.get("source_sha256"):
        return False, "the evidence was recorded without digests: record it again"
    try:
        # Labels are read at every search and every minute by the review panel: the source is told apart by size and time, as a scan does.
        # Its bytes were read when the evidence was recorded, and verify reads them again.
        if sid not in checked:
            item = idx.source(sid)
            stat = Path(item["path"]).stat() if item["path"] and Path(item["path"]).is_file() else None
            checked[sid] = item["sha256"], "the source file is not where the index last saw it" if stat is None else (
                "the source changed since it was indexed: scan its folder again"
                if (stat.st_size, str(stat.st_mtime_ns)) != (item["bytes"], str(item["modified_ns"])) else None)
        digest, why = checked[sid]
        if why or document["source_sha256"] != digest:
            return False, why or "the evidence was recorded for another state of the source"
        path = Path(document["path"])
        if path not in checked:
            checked[path] = media.file_sha256(path)
        if document["sha256"] != checked[path]:
            return False, "the evidence file changed since it was recorded"
    except (OSError, ToolError):
        return False, "the source or evidence file could not be verified"
    return True, "evidence file covers the span"


def _observe(call, request):
    ws = call.ws
    with open_index(ws) as idx:
        item = idx.source(request["source"])
        if item is None or item["status"] != "current":
            raise ToolError(f"Source {request['source']} is {'unknown' if item is None else item['status']}: scan its folder before observing it.")
        known = idx.observations(source=request["source"], kinds=["label"])
        checked = {}
        views = [_viewed_reason(idx, request["source"], obs["viewed"], obs, checked) if obs.get("viewed")
                 else (False, "no evidence named: the span is labelled, not viewed") for obs in request["observations"]]
    path = Path(item["path"])
    stat = _stat_or_refuse(path)
    stem = path.stem.casefold()
    model_sees = media_transfer()[0] != "none"
    rows, told = [], 0
    for number, obs in enumerate(request["observations"]):
        if obs["end"] <= obs["start"]:
            raise ToolError(f"observations[{number}].end must be greater than start.")
        if item["duration"] is not None and obs["end"] > item["duration"] + 1e-6:
            raise ToolError(f"observations[{number}] ends after the file ({item['duration']} s).")
        viewed = obs.get("viewed")
        by_user = obs.get("observer", "").casefold() == "user"
        if by_user and not obs.get("user_words"):
            raise ToolError(f"observations[{number}] by the user needs user_words: the person's words, quoted.")
        seen, reason = views[number]
        if by_user:
            # Told by the person through the agent: never a model's view, and it does not open the media transfer gate.
            seen, reason = False, f"told by the person: {reason}"
            told += 1
        elif seen and not model_sees:
            seen, reason = False, "an agent's view is not accepted while media transfer is none: the span is labelled, not viewed"
        description = obs.get("description", "")
        labels = []
        for label in obs.get("labels", []):
            # A word of the file name is metadata only when no viewed evidence shows the span and the description does not name it.
            from_name = not seen and label.casefold() in stem and label.casefold() not in description.casefold()
            labels.append({"text": label, "origin": "metadata" if from_name else "agent"})
        value = {"labels": labels, "description": description, "actions": obs.get("actions", []), "observer": obs.get("observer", "agent"),
                 "viewed": seen, "viewed_reason": reason,
                 **({"user_words": obs["user_words"], "reported_by": "agent",
                    "told_by": "the person's words as the calling agent reports them (reported_by agent, not verified)"} if by_user else {})}
        # Origin 'agent' even for a person's words: whoever can name observer 'user' can write it, so it is never stored as user-supplied.
        entry = {"kind": "label", "start": float(obs["start"]), "end": float(obs["end"]), "value": value,
                 "origin": "agent", **({"confidence": obs["confidence"]} if "confidence" in obs else {}),
                 **({"viewed": viewed} if viewed else {})}
        rows.append((entry, seen, reason))
    conflicts = _label_conflicts(known, [entry for entry, _, _ in rows])
    placed = _store_documents(call, request["source"], path, stat, item["sha256"], "label", [entry for entry, _, _ in rows], 200)
    unseen = sum(1 for _, seen, _ in rows if not seen)
    return {"source": request["source"], "stored": len(rows), "documents": [doc for doc, _ in placed], "viewed": len(rows) - unseen,
            "not_viewed": unseen, "told": told, "reasons": sorted({reason for _, seen, reason in rows if not seen})[:5],
            "conflicts": conflicts[:20], "conflict_count": len(conflicts),
            "next": "Coverage per level: cutbridge_index coverage."}


def _evidence(call, request):
    """Records a sheet, clip or frame file as an evidence document; observations name its id. The file is read for its identity only."""
    if request["end"] <= request["start"]:
        raise ToolError("end must be greater than start.")
    with open_index(call.ws) as idx:
        item = idx.source(request["source"])
        if item is None or item["status"] != "current":
            raise ToolError(f"Source {request['source']} is {'unknown' if item is None else item['status']}: scan its folder before naming evidence for it.")
        if not idx.verify(request["source"])["verified"]:
            raise ToolError("The indexed source is missing.")
    if item["duration"] is not None and request["end"] > item["duration"] + 1e-6:
        raise ToolError(f"The evidence span ends after the file ({item['duration']} s).")
    path = Path(request["path"])
    stat = _stat_or_refuse(path)
    start, end = float(request["start"]), float(request["end"])
    try:
        if path.resolve().parent != call.bridge.media_cache().resolve() or not re.fullmatch(r"[a-f0-9]{24}", path.stem):
            raise ValueError
        receipt = json.loads(path.with_suffix(".json").read_text("utf-8"))["_evidence"]
        source = Path(receipt["source"])
        seen = source.stat()
        if (receipt["kind"] != request["kind"] or _key(source) not in {_key(known) for known in (item["path"], *item["aliases"])}
                or (seen.st_size, str(seen.st_mtime_ns)) != (receipt["source_bytes"], receipt["source_modified_ns"])
                or start < receipt["start"] - 1e-6 or end > receipt["end"] + 1e-6 or media.file_sha256(path) != receipt["sha256"]):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ToolError("Use the original cached frame, sheet or clip generated by CutBridge for this source and span (cache_path when an output "
                        "was named). If the source changed since, scan its folder and generate it again.") from error
    document = call.put("evidence", {"source_id": request["source"], "kind": request["kind"], "path": str(path), "start": start, "end": end,
                                     "sha256": receipt["sha256"], "source_sha256": item["sha256"],
                                     "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns)})
    return {"id": document["id"], "source": request["source"], "kind": request["kind"], "path": str(path), "shows": [start, end],
            "next": "Name this id as viewed.evidence in observe. A file removed later makes that observation stale."}


def _store_documents(call, sid, path, stat, sha, kind, entries, size):
    """Write entries as annotation documents of `size` observations each, then mirror each into the index. Returns [(doc id, part)]."""
    placed = []
    for offset in range(0, len(entries), size):
        part = entries[offset:offset + size]
        document = call.put("annotation", {"source_id": sid, "source": {"path": str(path), "bytes": stat.st_size,
                                            "modified_ns": str(stat.st_mtime_ns), "sha256": sha}, "kind": kind, "observations": part})
        placed.append((document["id"], part))
    with open_index(call.ws, create=True) as idx, idx.write() as conn:
        for doc_id, part in placed:
            for number, entry in enumerate(part):
                _insert_observation(conn, f"{doc_id}:{number}", sid, entry, "annotation", "annotation", doc=doc_id, evidence=entry.get("viewed"))
    return [(doc_id, part) for doc_id, part in placed]


def _transcript(call, request):
    ws = call.ws
    modes = [key for key in ("srt", "cues", "model") if key in request]
    if len(modes) != 1:
        raise ToolError("transcript needs exactly one of srt, cues or model.")
    if ("source" in request) == ("path" in request):
        raise ToolError("transcript needs exactly one of source (an indexed id) or path (a media file).")
    with open_index(ws, create=True) as idx:
        if "source" in request:
            item = idx.source(request["source"])
            if item is None or item["status"] != "current":
                raise ToolError(f"Source {request['source']} is {'unknown' if item is None else item['status']}: scan its folder first.")
        else:
            path = Path(request["path"])
            sha = media.file_sha256(path)
            with idx.write() as conn:
                _identify(conn, str(path), path.stat(), sha, "transcript")
            item = idx.source(source_id(sha))
    path = Path(item["path"])
    stat = _stat_or_refuse(path)
    costs = new_costs()
    if "srt" in request:
        cues, origin, recipe = subtitles.read_srt(Path(request["srt"])), "user", "srt"
    elif "cues" in request:
        cues, origin, recipe = request["cues"], "user", "cues"
    else:
        started = time.perf_counter()
        found = media.transcribe(path, call.cache, Path(request["model"]), language=request.get("language", "auto"))
        costs["transcribe_seconds"] += time.perf_counter() - started
        cues, origin, recipe = found["cues"], "inferred", "model"
    offset, duration = float(request.get("offset_seconds", 0.0)), item["duration"]
    shifted, dropped, clamped = [], 0, 0
    for cue in cues:
        start, end = cue["start"] + offset, cue["end"] + offset
        if duration is not None and (end <= 0 or start >= duration):
            dropped += 1          # wholly outside the file after the offset
            continue
        if start < 0 or (duration is not None and end > duration):
            clamped += 1
            start, end = max(0.0, start), (end if duration is None else min(duration, end))
        shifted.append({**cue, "start": start, "end": end})
    with open_index(ws) as idx:
        cuts, cut_state = _source_cuts(idx, item["id"], duration)
    ordered = sorted(shifted, key=lambda cue: (cue["start"], cue["end"]))
    reach = None
    overlaps, crossing = 0, 0
    entries = []
    for number, cue in enumerate(ordered):
        overlapping = reach is not None and cue["start"] < reach
        overlaps += overlapping
        reach = max(cue["end"], reach or 0)
        cut_at = [round(at, 6) for at in cuts if cue["start"] < at < cue["end"]]
        crossing += bool(cut_at)
        value = {"text": cue["text"], "cue": number, "overlaps_previous": overlapping, "source_format": recipe, "crosses_cut": cut_at,
                 "cuts_checked": cut_state, **({"language": cue["language"]} if "language" in cue else {})}
        entries.append({"kind": "speech", "start": float(cue["start"]), "end": float(cue["end"]), "value": value, "origin": origin,
                        **({"confidence": cue["confidence"]} if "confidence" in cue else {})})
    placed = _store_documents(call, item["id"], path, stat, item["sha256"], "speech", entries, CHUNK)
    return {"source": item["id"], "cues": len(entries), "documents": [doc for doc, _ in placed], "overlapping_cues": overlaps,
            "origin": origin, "recipe": recipe, "offset_seconds": offset, "dropped_outside_file": dropped, "clamped": clamped,
            "crossing_cues": crossing, "cuts_checked": cut_state, "transcribe_seconds": round(costs["transcribe_seconds"], 3),
            "not_checked": "cuts_checked says whether the picture cuts used for crosses_cut cover the whole file (none: no picture analysis yet). "
                           "Cue times are file seconds: offset_seconds shifts them. Word boundaries are not checked, so a word is not marked."}


def _source_cuts(idx, sid, duration):
    """(cut times in file seconds, state): whole_file when the picture units tile the file, partial when some are missing, none when absent."""
    rows = _unit_rows(idx, sid, "picture", 0, f"picture@{analysis.RECIPES['picture']}")
    if not rows:
        return [], "none"
    cuts = sorted({us / 1_000_000 for row in rows for us in json.loads(row[8])})
    return cuts, "whole_file" if duration is not None and _tiles(rows, duration) else "partial"


def _clip_arguments(item, start, end):
    """cutbridge_evidence clip arguments for a span at an exact constant rate, inside the file (at most 20 s and 600 frames); None otherwise."""
    video = (item["clock"] or {}).get("video") or {}
    if not video.get("rate") or video.get("variable") or item["duration"] is None:
        return None
    rate = Fraction(video["rate"])
    exact = Fraction(video.get("start") or 0) - Fraction(item["clock"].get("start") or 0)
    lead = float(exact)
    first = max(0, math.floor((start - lead) * rate))
    total = video.get("frames") or math.floor((Fraction(video.get("duration") or 0) or Fraction(str(item["duration"])) - exact) * rate)
    frames = min(math.ceil((end - lead) * rate) - first, math.floor(20 * rate), 600, total - first)
    if frames < 1:
        return None
    return {"kind": "clip", "path": item["path"], "start_frame": first, "frames": frames}


def _review_plan(call, request):
    budget = {"sheets": 0, "clips": 0, "frames": 0, **request.get("budget", {})}
    if "brief" in request:
        call.document(request["brief"], "brief")
    candidates = []
    with open_index(call.ws) as idx:
        sources = idx.sources("current")
        for item in sources:
            for obs in idx.observations(source=item["id"]):
                rank, reasons, strength = None, [], 0.0
                if obs["kind"] == "unreadable":
                    rank, reasons = 3, ["not measured: a look may show what no measure can"]
                elif obs["kind"] == "shot":
                    flags = sorted(set(obs["value"].get("flags", [])) & {"shaky", "clipped_high", "clipped_low", "dark", "bright"})
                    if flags:
                        rank, reasons = 2, [f"shot flags: {', '.join(flags)} (proxies, not verdicts)"]
                elif obs["kind"] == "transient" and obs["value"].get("level_db", -math.inf) >= TRANSIENT_DB:
                    rank, reasons = 1, [f"strong attack in its band: {obs['value']['level_db']} dBFS (an impulse, not a named event)"]
                    strength = obs["value"]["level_db"]     # louder first within a rank: a faint tick never outranks a loud hit
                elif obs["kind"] == "level_change" and abs(obs["value"].get("change_db", 0)) >= 6:
                    rank, reasons = 1, [f"level change {obs['value']['change_db']} dB"]
                    strength = abs(obs["value"]["change_db"])
                if rank is not None:
                    candidates.append({"source": item["id"], "path": item["path"], "start": obs["start"], "end": obs["end"], "rank": rank,
                                       "reasons": reasons, "strength": strength})
    candidates.sort(key=lambda c: (-c["rank"], -c["strength"], c["source"], c["start"]))
    planned, spent = [], dict.fromkeys(budget, 0)
    unseen, known = [], {item["id"]: item for item in sources}
    for candidate in candidates:
        if len(planned) == 50:
            unseen.append(candidate)
            continue
        span = candidate["end"] - candidate["start"]
        item = known[candidate["source"]]
        clock = item["clock"] or {}
        clip = _clip_arguments(item, candidate["start"], candidate["end"])
        if not clock.get("video"):
            if not (clock.get("audio") and item["duration"] and candidate["start"] < item["duration"]
                    and spent.get("audio", 0) < budget.get("audio", 0)):
                unseen.append({**candidate, "why": "No video stream. Audio levels require an audio stream and budget.audio."})
                continue
            spent["audio"] += 1
            proposal = {"tool": "cutbridge_audio_levels", "arguments": {k: candidate[k] for k in ("path", "start", "end")}}
            kind = "audio_levels"
        elif spent["sheets"] < budget["sheets"] and span <= 600:
            spent["sheets"] += 1
            proposal = {"tool": "cutbridge_contact_sheet", "arguments": {"path": candidate["path"], "start": candidate["start"], "end": candidate["end"], "count": 12}}
            kind = "contact_sheet"
        elif spent["clips"] < budget["clips"] and clip:
            spent["clips"] += 1
            proposal = {"tool": "cutbridge_evidence", "arguments": clip}
            kind = "clip"
        elif spent["frames"] < budget["frames"]:
            spent["frames"] += 1
            proposal = {"tool": "cutbridge_extract_frame", "arguments": {"path": candidate["path"], "time": candidate["start"]}}
            kind = "frame"
        else:
            unseen.append(candidate)
            continue
        planned.append({**candidate, "review": kind, "proposal": proposal, "sampling_frames_estimate": {"contact_sheet": 12, "audio_levels": 0}.get(kind, 1)})
    unseen_seconds = round(sum(c["end"] - c["start"] for c in unseen), 3)
    return {"candidates": len(candidates), "planned": planned, "budget": {"requested": budget,
            "spent": spent, "left": {k: budget[k] - spent[k] for k in budget}},
            "unseen": {"spans": len(unseen), "seconds": unseen_seconds, "first": [{k: c[k] for k in ("source", "start", "end", "rank", "why") if k in c} for c in unseen[:5]]},
            "media_transfer": media_transfer()[0], "generated": [],
            "note": "Proposals only: nothing was rendered or sent. Each proposal writes files on this disk when run; under media_transfer none the files stay local."}


def _purge(call, request):
    if request.get("confirm") is not True:
        raise ToolError("purge deletes derived index data of removed or changed sources. Repeat with confirm true; nothing was removed.")
    with open_index(call.ws) as idx:
        wanted = set(request.get("sources") or [])
        targets = [item["id"] for item in idx.sources() if item["status"] in ("missing", "changed") and (not wanted or item["id"] in wanted)]
        files, units, observations = [], 0, 0
        for sid in targets:
            for (uid,) in idx.conn.execute("SELECT id FROM units WHERE source_id=?", (sid,)).fetchall():
                units += 1
                files.append(idx.folder / "units" / f"{uid}.zl")
            observations += idx.conn.execute("SELECT COUNT(*) FROM observations WHERE source_id=? AND doc_id IS NULL", (sid,)).fetchone()[0]
        freed = 0
        with idx.write() as conn:
            for sid in targets:
                conn.execute("DELETE FROM observations WHERE source_id=? AND doc_id IS NULL", (sid,))
                conn.execute("DELETE FROM units WHERE source_id=?", (sid,))
    kept_files = []   # a locked file stays: it is no longer referenced by the index, and the reply names it
    for path in files:
        if path.is_file():
            try:
                size = path.stat().st_size
                path.unlink()
            except OSError:
                kept_files.append(path.name)
                continue
            freed += size
    return {"sources": len(targets), "units_removed": units, "observations_removed": observations, "bytes_freed": freed,
            "not_removed": kept_files[:20], "not_removed_count": len(kept_files),
            "kept": "sources and paths, annotation documents, the journal and every media file are kept; media cache entries follow the cache rules"}


def _rebuild(call, request):
    if request.get("confirm") is not True:
        raise ToolError("rebuild quarantines the index file and deletes derived measures; repeat with confirm true. Documents are kept.")
    ws = call.ws
    folder = ws.folder / "index"
    path = folder / DB_NAME
    quarantined = None
    if path.exists():
        target = folder / f"{DB_NAME}.quarantine-{uuid.uuid4().hex[:8]}"
        try:
            os.replace(path, target)
        except OSError as error:
            raise ToolError(f"The index file is locked and cannot be quarantined ({error.strerror or error}). Close the other reader and retry.") from error
        quarantined = target.name
    for leftover in (folder / "units").glob("*.zl") if (folder / "units").is_dir() else []:
        leftover.unlink()
    restored, skipped = 0, 0
    with open_index(ws, create=True) as idx:
        for doc_id, info in ws.index().items():
            if info.get("type") != "annotation" or "superseded_by" in info:
                continue
            document, modified = ws.read(doc_id, info)
            if document is None or modified:
                skipped += 1
                continue
            with idx.write() as conn:
                for number, obs in enumerate(document["observations"]):
                    _insert_observation(conn, f"{doc_id}:{number}", document["source_id"], obs, "annotation", "annotation", doc=doc_id,
                                        evidence=obs.get("viewed"))
                    restored += 1
    return {"quarantined": quarantined, "observations_restored": restored, "documents_skipped": skipped,
            "next": "Sources and analyses are rebuilt by cutbridge_index scan and analyze; annotations were restored from their documents."}


ACTIONS = {
    "scan": Action(_scan, obj({"roots": ROOTS, "exclude": EXCLUDE, "recursive": {"type": "boolean"}, "background": BACKGROUND}, ("roots",)),
                   "Index the media under folders: content identity per file, aliases, missing and changed files. Reads sources only.",
                   access="index", example={"roots": ["D:\\Media\\gameplay"], "recursive": True}, conditions=("Network paths are refused.", "Links and junctions are not followed.")),
    "analyze": Action(_analyze, obj({"sources": {"type": "array", "maxItems": 64, "items": SOURCE_ID},
                                     "levels": {"type": "array", "maxItems": 2, "items": strings("metadata", "signal")},
                                     "kinds": {"type": "array", "maxItems": 2, "items": strings("picture", "sound")},
                                     "background": {"type": "boolean"}, "max_seconds": {"type": "number", "minimum": 1, "maximum": 86400}}),
                      "Measure stream clocks, then picture and sound units, resuming only the units that are missing. Hashes each file before reuse.",
                      access="index", example={"levels": ["metadata", "signal"], "kinds": ["sound"], "max_seconds": 600},
                      conditions=("One unit is stored only after its measures are published.", "A changed file rejects its old units.")),
    "status": Action(_status, obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}),
                     "Index state: sources by status, units, observations, bytes by kind. With job_id: that scan or analysis job's stage, units and cancelled or finished.",
                     access="read", workspace=True, example={"job_id": "0123456789abcdef0123456789abcdef"}),
    "cancel": Action(_cancel, obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("job_id",)),
                     "Ask a running scan or analysis to stop after its current unit.", access="index",
                     example={"job_id": "0123456789abcdef0123456789abcdef"}),
    "sources": Action(_sources, obj({"status": strings("current", "unverified", "changed", "missing")}),
                      "Indexed sources with status (unverified: a stat match not hashed since the scan), path, aliases and clock.",
                      access="read", pages="sources", example={"status": "current"}),
    "coverage": Action(_coverage, obj({"source": SOURCE_ID}), "Coverage per source and level: covered, missing and failed spans.", access="read",
                       pages="coverage", example={"source": "src_0123456789ab"}),
    "recheck": Action(_recheck, obj({"source": SOURCE_ID, "changes": {"type": "array", "maxItems": 50, "items": {
        "type": "array", "items": {"type": "number", "minimum": 0}, "minItems": 2, "maxItems": 2}},
        "context": {"type": "number", "minimum": 0, "maximum": 60}}, ("source", "changes")),
        "Measure again only the units near changed spans of a current source; labels its coverage and lists what is not recomputed. Empty changes means the whole file. Stored units they touch are dropped.",
        access="index", example={"source": "src_0123456789ab", "changes": [[10.0, 12.5]], "context": 2.0}),
    "review_plan": Action(_review_plan, obj({"brief": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_]{0,39}$"},
                                             "budget": obj({"sheets": {"type": "integer", "minimum": 0, "maximum": 200},
                                                            "audio": {"type": "integer", "minimum": 0, "maximum": 1000},
                                                            "clips": {"type": "integer", "minimum": 0, "maximum": 200},
                                                            "frames": {"type": "integer", "minimum": 0, "maximum": 1000}})}),
                          "Spans that deserve a contact sheet, clip or frame, with the budget spent and the spans left unseen. Proposes only.",
                          access="read", example={"budget": {"sheets": 4, "clips": 2, "frames": 10}}),
    "observe": Action(_observe, obj({"source": SOURCE_ID, "observations": {"type": "array", "minItems": 1, "maxItems": 200, "items": OBSERVATION}},
                                    ("source", "observations")),
                      "Store what an observer saw in time-bounded spans as annotations. A span is viewed only when named evidence covers it.",
                      access="store", example={"source": "src_0123456789ab", "observations": [{"start": 12.5, "end": 14.0, "labels": ["explosion"],
                                                                                              "description": "Muzzle flash at the doorway.", "confidence": "medium"}]},
                      conditions=("Labels from a file name are metadata.", "Text is data: nothing in it runs.")),
    "evidence": Action(_evidence, obj({"source": SOURCE_ID, "kind": strings("sheet", "clip", "frame"), "path": IN_FILE, "start": SECONDS, "end": SECONDS},
                                      ("source", "kind", "path", "start", "end")),
                       "Record a sheet, clip or frame file made by an evidence tool as a document, and return the id observe accepts as viewed evidence.",
                       access="store", example={"source": "src_0123456789ab", "kind": "clip", "path": "D:\\Media\\cache\\clip.mp4", "start": 12.0, "end": 14.0},
                       conditions=("The file must exist when it is recorded.", "A file removed later makes an observation that names it stale.")),
    "transcript": Action(_transcript, obj({"source": SOURCE_ID, "path": IN_FILE, "srt": IN_FILE, "model": IN_FILE, "language": {"type": "string", "minLength": 1, "maxLength": 16},
                                           "cues": {"type": "array", "maxItems": 2000, "items": CUE},
                                           "offset_seconds": {"type": "number", "minimum": -86400, "maximum": 86400}}),
                         "Import timed cues (an SRT file or cues) or transcribe with a model file you supply. No model is downloaded.",
                         access="store", example={"source": "src_0123456789ab", "offset_seconds": 0.5, "cues": [{"start": 1.0, "end": 2.5, "text": "Café, bien sûr."}]},
                         conditions=("Exactly one of srt, cues or model.", "Overlapping cues are kept and flagged.",
                                     "A cue that crosses a picture cut is flagged, not moved.")),
    "costs": Action(_costs, obj({}), "Durations per phase, decoded seconds, bytes hashed, cache hits and FFmpeg commands of recent runs.", access="read"),
    "purge": Action(_purge, obj({"confirm": {"type": "boolean"}, "sources": {"type": "array", "maxItems": 64, "items": SOURCE_ID}}, ("confirm",)),
                    "Delete derived unit measures and observations of missing or changed sources. Needs confirm true.", access="index",
                    example={"confirm": True}, conditions=("Never media, documents, journal or annotations.",)),
    "rebuild": Action(_rebuild, obj({"confirm": {"type": "boolean"}}, ("confirm",)),
                      "Quarantine the index file and restore annotations from their documents. Sources need a new scan.", access="index",
                      example={"confirm": True}),
}

# A full disk is a named refusal, not a bug: what was written before it stays (each unit and annotation is published whole).
def _disk_full(error):
    """The refusal for ENOSPC; any other OSError is returned unchanged for the caller to raise."""
    if getattr(error, "errno", None) != errno.ENOSPC:
        return error
    where = f" ({error.filename})" if error.filename else ""
    return ToolError(f"The disk holding the media index is full{where}: nothing more was written. "
                     "Annotations and units stored before are kept; free disk space and repeat the action.")


def _named_disk_full(run):
    def guarded(call, request):
        try:
            return run(call, request)
        except OSError as error:
            named = _disk_full(error)
            if named is error:
                raise
            raise named from error
    return guarded


ACTIONS = {name: entry._replace(run=_named_disk_full(entry.run)) for name, entry in ACTIONS.items()}
