"""`python -m cutbridge --storage`: what CutBridge keeps on disk, and a cleanup the user starts by hand.

No MCP tool runs this. It deletes only what the media cache's own rules allow, and staging files CutBridge named itself next to
an output, left by a crash. Projects, renders, bakes and sketches are never deleted.
"""

import os
from pathlib import Path
import re
import shutil
import time

from . import media
from .bridge import SERVER_ROOT
from .schemas import ToolError, absolute_path

LEFTOVER_AGE = 24 * 3600  # seconds since the last write: longer than any job may run between two writes
# Staging names of master_audio, saved sheets, fx.bake, interpolate, downloads and their receipts.
LEFTOVER = re.compile(r"\.(?:.+\.)?[0-9a-f]{32}\.cutbridge-(?:master|sheet|fx|interpolation)(?:\.[^.]+)?|\..+\.cutbridge-partial|\.cutbridge-[^.]+\.tmp")
# A render's temporary file can be a complete render kept on purpose (docs/safety-model.md): reported, never deleted.
KEPT_RENDER = re.compile(r".+\.cutbridge-[0-9a-f]{32}\.partial(?:\.[^.]+)?")
INTERPOLATION_ENTRY = re.compile(r"b\d{3,}|chunk\d{3,}\.mp4|list\.txt|video\.mp4")
LARGEST = 15


def _files(folder):
    """(path, size, mtime) of every file under a folder, links not followed; what cannot be read is left out."""
    pending = [folder]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                        if media.is_link(metadata):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            yield entry.path, metadata.st_size, metadata.st_mtime
                    except OSError:
                        continue
        except OSError:
            continue


def _usage(folder):
    sizes = [size for _, size, _ in _files(folder)]
    return {"path": str(folder), "files": len(sizes), "bytes": sum(sizes)}


def _leftovers(folder):
    """Staging files and folders CutBridge left directly in `folder`, each with whether a cleanup may delete it."""
    if media.is_link(os.lstat(folder)):
        raise ToolError(f"--folder cannot be a symbolic link or junction: {folder}")
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            kept = KEPT_RENDER.fullmatch(entry.name)
            if not kept and not LEFTOVER.fullmatch(entry.name):
                continue
            metadata = entry.stat(follow_symlinks=False)
            if media.is_link(metadata):
                continue
            size, last, expected = metadata.st_size, metadata.st_mtime, True
            if entry.is_dir(follow_symlinks=False):
                inside = list(_files(entry.path))
                size, last = sum(item[1] for item in inside), max([last, *(item[2] for item in inside)])
                expected = entry.name.endswith(".cutbridge-interpolation") and all(INTERPOLATION_ENTRY.fullmatch(name) for name in os.listdir(entry.path))
            found.append({"path": entry.path, "bytes": size, "age_hours": round((time.time() - last) / 3600, 1),
                          "removable": not kept and expected and time.time() - last > LEFTOVER_AGE})
    return found


def _reports(folders):
    """Disk use of HTML review reports under each inspected folder (workspace or project), never linked or deleted."""
    found, seen = [], set()
    for folder in folders:
        for candidate in (folder / "reports", folder / "direction" / "reports"):
            try:
                metadata = os.lstat(candidate)
            except OSError:
                continue
            if media.is_link(metadata) or not candidate.is_dir():
                continue
            key = os.path.normcase(os.path.realpath(candidate))
            if key in seen:
                continue
            seen.add(key)
            usage = _usage(candidate)
            if usage["files"]:
                found.append(usage)
    return found


def storage(bridge, folders=(), clean=False):
    """The report; with clean, the cache rules are applied and removable leftovers deleted first."""
    folders = [absolute_path(folder, directory=True, label="--folder") for folder in folders]
    cache = bridge.media_cache()
    before = _usage(cache)
    leftovers = [item for folder in folders for item in _leftovers(folder)]
    removed = []
    if clean:
        media._prune(cache)
        for item in leftovers:
            if item["removable"]:
                path = Path(item["path"])
                try:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                except OSError as error:   # held by another program: reported again next time
                    item["error"] = type(error).__name__
                else:
                    removed.append(item)
    usage = _usage(cache)
    report = {"cache": {**usage, "limit_bytes": media.CACHE_LIMIT, "max_unused_days": media.cache_days()}, "mailbox": _usage(bridge.home)}
    previous = bridge.home.parent / "media-cache"
    if previous != cache and previous.is_dir():
        report["previous_cache"] = {**_usage(previous), "detail": "No longer read or cleaned. A project may still use one of its snapshots: open your "
                                                                  "projects before deleting it."}
    work = SERVER_ROOT / "work"
    if work.is_dir():
        with os.scandir(work) as scan:
            entries = [_usage(Path(entry.path)) if entry.is_dir(follow_symlinks=False) else
                       {"path": entry.path, "files": 1, "bytes": entry.stat(follow_symlinks=False).st_size} for entry in scan]
        report["cutbridge_work"] = {"path": str(work), "bytes": sum(item["bytes"] for item in entries),
                                    "largest": sorted(entries, key=lambda item: -item["bytes"])[:LARGEST]}
    report["free_bytes"] = {str(place): shutil.disk_usage(place).free for place in {Path(folder.anchor) for folder in (cache, bridge.home, *folders)}}
    report["leftovers"] = [item for item in leftovers if item not in removed]
    reports = _reports(folders)
    if reports:
        report["reports"] = reports
    if clean:
        report["removed"] = {"cache_files": before["files"] - usage["files"], "cache_bytes": before["bytes"] - usage["bytes"], "leftovers": removed}
    return report
