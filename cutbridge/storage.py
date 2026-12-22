"""`python -m cutbridge --storage`: what CutBridge keeps on disk, and a cleanup the user starts by hand.

No MCP tool runs this. It deletes only what the media cache's own rules allow, and staging files CutBridge named itself next to
an output, left by a crash. `--archive` moves old reports and discarded sketches into a folder the user names; it deletes nothing.
Projects, renders, bakes and sketches are never deleted.
"""

import contextlib
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
import uuid

from . import direction, media
from .bridge import SERVER_ROOT, read_json, timestamp, utc_now, write_json
from .schemas import ToolError, absolute_path, check_path_text, inside_dir

LEFTOVER_AGE = 24 * 3600  # seconds since the last write: longer than any job may run between two writes
# Staging names of master_audio, saved sheets, fx.bake, interpolate, downloads and their receipts.
LEFTOVER = re.compile(r"\.(?:.+\.)?[0-9a-f]{32}\.cutbridge-(?:master|sheet|fx|interpolation)(?:\.[^.]+)?|\..+\.cutbridge-partial|\.cutbridge-[^.]+\.tmp")
# A render's temporary file can be a complete render kept on purpose (docs/safety-model.md): reported, never deleted.
KEPT_RENDER = re.compile(r".+\.cutbridge-[0-9a-f]{32}\.partial(?:\.[^.]+)?")
INTERPOLATION_ENTRY = re.compile(r"b\d{3,}|chunk\d{3,}\.mp4|list\.txt|video\.mp4")
REPORT_NAME = re.compile(r"\d{4,6}")
WORKSPACE_ID = re.compile(r"[0-9a-f]{16}")   # direction.new_id: an archive's folders; an ordinary project folder has another name
BAKE_RECEIPT = re.compile(r".+\.fx-[0-9a-f]{12}\.json")
SIDE_FILES = (".sfk", ".sfap0", ".sfvp0", ".veg.bak")   # VEGAS side files: listed by name only, never opened or removed
NOT_READ = ("*.veg projects are not read (binary format, no offline reader). The side files above are matched by name only.")
LARGEST = 15
LIST_LIMIT = 50   # longest list printed in full; the total is always printed


def _note(unreadable, path, error):
    if unreadable is not None:
        unreadable.append({"path": str(path), "reason": type(error).__name__})


def _capped(items):
    return {"total": len(items), "listed": items[:LIST_LIMIT]}


def _reason(error):
    return str(error) if isinstance(error, ToolError) else type(error).__name__


def _walk(folder, unreadable=None):
    """(path, size, mtime, links, identity) of every file under a folder, links not followed. A folder or file that cannot be read
    is listed in `unreadable` and counted as missing, never silently; one that vanished during the scan is simply gone."""
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        metadata = os.lstat(entry.path)   # DirEntry.stat() has no inode or link count on Windows
                        if media.is_link(metadata):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            identity = (metadata.st_dev, metadata.st_ino) if metadata.st_ino else None
                            yield entry.path, metadata.st_size, metadata.st_mtime, metadata.st_nlink, identity
                    except FileNotFoundError:
                        continue
                    except OSError as error:
                        _note(unreadable, entry.path, error)
        except FileNotFoundError:
            continue
        except OSError as error:
            _note(unreadable, current, error)


def _measure(folder, seen=None, unreadable=None):
    """Files and bytes under a folder. A file whose identity is already in `seen` is counted once (a hard link to the cache)."""
    result = {"path": str(folder), "files": 0, "bytes": 0, "freed_bytes": 0, "shared_bytes": 0, "last": None}
    for _, size, last, links, identity in _walk(folder, unreadable):
        if seen is not None and identity is not None:
            if identity in seen:
                result["shared_bytes"] += size
                continue
            seen.add(identity)
        result["files"] += 1
        result["bytes"] += size
        if links == 1:   # removing a name frees the bytes only when no other name keeps them
            result["freed_bytes"] += size
        result["last"] = max(result["last"] or 0, last)
    return result


def _usage(folder, seen=None, unreadable=None):
    measured = _measure(folder, seen, unreadable)
    return {"path": str(folder), "files": measured["files"], "bytes": measured["bytes"]}


def _is_plain_dir(path):
    try:
        metadata = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(metadata.st_mode) and not media.is_link(metadata)


def _is_plain_file(path):
    try:
        metadata = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(metadata.st_mode) and not media.is_link(metadata)


def _has_link(folder):
    """True when a link or junction lies anywhere below folder, or a folder cannot be read (refused, not guessed)."""
    pending = [folder]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    metadata = entry.stat(follow_symlinks=False)
                    if media.is_link(metadata):
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
        except OSError:
            return True
    return False


def _inside(text, folders):
    """Lexical test: is this absolute path text under one of the folders? Nothing is opened."""
    if not os.path.isabs(text):
        return False
    target = os.path.normcase(os.path.abspath(text))
    for folder in folders:
        base = os.path.normcase(os.path.abspath(folder)).rstrip("\\/")
        if target == base or target.startswith(base + os.sep):
            return True
    return False


def _within(path, folders):
    """The --folder holding path, when no component below it is a link or junction and it exists; else None."""
    for folder in folders:
        if _inside(str(path), [folder]) and os.path.abspath(path) != os.path.abspath(folder):
            current = Path(folder)
            for part in Path(os.path.abspath(path)).relative_to(os.path.abspath(folder)).parts:
                current = current / part
                try:
                    if media.is_link(os.lstat(current)):
                        return None
                except OSError:
                    return None
            return folder
    return None


def _local(text):
    """The path as a local Path, or None for network, device or relative text. Those are never opened (opening one contacts a host)."""
    if text.replace("/", "\\").startswith("\\\\") or not os.path.isabs(text):
        return None
    try:
        check_path_text(text)
    except ToolError:
        return None
    return Path(text)


def _present(text):
    local = _local(text)
    return None if local is None else os.path.lexists(local)


def _path_values(value):
    """Every string stored under a key named "path", at any depth (FILE records, receipts' source)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "path" and isinstance(item, str):
                yield item
            else:
                yield from _path_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _path_values(item)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _documents(folder):
    """Readable documents of a workspace by id, and the ids of those that cannot be read (their references cannot be checked)."""
    found, broken = {}, []
    documents = folder / "documents"
    if not _is_plain_dir(documents):
        try:
            os.lstat(documents)
        except FileNotFoundError:
            if os.path.exists(documents.anchor):   # an unplugged drive also answers "not found"
                return found, broken
        except OSError:
            pass
        return found, ["documents folder"]
    try:
        names = sorted(documents.iterdir())
    except OSError:
        return found, ["documents folder"]
    for path in names:
        match = direction.DOCUMENT_NAME.fullmatch(path.name)
        if match:
            try:
                found[match[1]] = read_json(path, direction.MAX_DOCUMENT * 2)
            except (OSError, ValueError, ToolError):
                broken.append(match[1])
    return found, broken


def _place(path):
    return os.path.normcase(os.path.realpath(path))


def _name(text):
    return os.path.normcase(os.path.normpath(text))


def _references(bridge, workspaces):
    """(named, unread): which documents name each path, as {path: {(workspace, document id)}}, and what could not be read. It covers the
    workspaces found here and every one this mailbox has registered elsewhere: another edit may use the same sketch. A registered
    workspace whose folder is gone names nothing; one on a drive that is not there cannot be read."""
    places, unread, heads = {_place(folder): folder for folder in workspaces}, [], bridge.home / "direction"
    for head in sorted(heads.glob("*.json")) if heads.is_dir() else ():
        try:
            folder = read_json(head)["folder"]
            check_path_text(folder)   # a network path is never opened unless its host is allowed
            places.setdefault(_place(folder), Path(folder))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ToolError):
            unread.append(str(head))
    named = {}
    for place, folder in places.items():
        documents, broken = _documents(folder)
        unread += [f"{folder} ({item})" for item in broken]
        for doc_id, document in documents.items():
            for text in _strings(document):
                named.setdefault(_name(text), set()).add((place, doc_id))
    return named, unread


def _workspace_folders(folders):
    """Each --folder when it is a workspace, and each direct child that is one (never through a link), once each."""
    found, seen = [], set()
    for folder in folders:
        candidates = [folder]
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False) and not media.is_link(entry.stat(follow_symlinks=False)):
                            candidates.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            pass
        for candidate in candidates:
            if _is_plain_dir(candidate / "journal") and _is_plain_file(candidate / "journal" / "000001.json"):
                key = os.path.normcase(os.path.realpath(candidate))
                if key not in seen:
                    seen.add(key)
                    found.append(candidate)
    return found


def _report_folders(folder, seen=None, unreadable=None):
    """The numbered report folders reports/NNNN of a workspace, measured; links are never entered."""
    base = folder / "reports"
    if not _is_plain_dir(base):
        return []
    try:
        with os.scandir(base) as entries:
            names = sorted((entry.name for entry in entries if REPORT_NAME.fullmatch(entry.name)), key=int)
    except OSError as error:
        _note(unreadable, base, error)
        return []
    found = []
    for name in names:
        path = base / name
        if _is_plain_dir(path):
            found.append({"name": name, "path": path, **_measure(path, seen, unreadable)})
    return found


def _age_days(last, now):
    return round((now - last) / 86400, 1) if last else None


def _leftovers(folder, unreadable, *, archive_only=False):
    """Inspect direct leftovers and the two staging locations under each archived workspace."""
    if media.is_link(os.lstat(folder)):
        raise ToolError(f"--folder cannot be a symbolic link or junction: {folder}")
    archive_leaf = folder.name in ("reports", "sketches") and WORKSPACE_ID.fullmatch(folder.parent.name)
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not archive_only and WORKSPACE_ID.fullmatch(entry.name) and _is_plain_dir(entry.path):
                    for kind in ("reports", "sketches"):
                        child = Path(entry.path) / kind
                        if _is_plain_dir(child):
                            found.extend(_leftovers(child, unreadable, archive_only=True))
                archive_partial = archive_leaf and entry.name.endswith(".cutbridge-partial")
                if archive_only and not archive_partial:
                    continue
                kept = KEPT_RENDER.fullmatch(entry.name)
                if not archive_partial and not kept and not LEFTOVER.fullmatch(entry.name):
                    continue
                try:
                    metadata = entry.stat(follow_symlinks=False)
                    if media.is_link(metadata):
                        continue
                    size, last, expected = metadata.st_size, metadata.st_mtime, True
                    if entry.is_dir(follow_symlinks=False):
                        inside = list(_walk(entry.path, unreadable))
                        size, last = sum(item[1] for item in inside), max([last, *(item[2] for item in inside)])
                        try:
                            expected = entry.name.endswith(".cutbridge-interpolation") and all(
                                INTERPOLATION_ENTRY.fullmatch(name) for name in os.listdir(entry.path))
                        except OSError:
                            expected = False
                    found.append({"path": entry.path, "bytes": size, "age_hours": round((time.time() - last) / 3600, 1),
                                  "removable": not archive_partial and not kept and expected and time.time() - last > LEFTOVER_AGE})
                except FileNotFoundError:
                    continue
                except OSError as error:
                    _note(unreadable, entry.path, error)
    except OSError as error:
        _note(unreadable, folder, error)
    return found


def _left(path):
    """Bytes still under a path after a failed removal."""
    if not os.path.lexists(path):
        return 0
    return _usage(path)["bytes"] if path.is_dir() else path.stat().st_size


def _reports(folders, seen, unreadable):
    """Disk use of HTML review reports under each inspected folder, never linked or deleted (the legacy places)."""
    found, known = [], set()
    for folder in folders:
        for candidate in (folder / "reports", folder / "direction" / "reports"):
            if not _is_plain_dir(candidate):
                continue
            key = os.path.normcase(os.path.realpath(candidate))
            if key in known:
                continue
            known.add(key)
            usage = _usage(candidate, seen, unreadable)
            if usage["files"]:
                found.append(usage)
    return found


def _destination(value, folders, workspaces, bridge):
    """The --archive folder: not a link, not inside a --folder, a workspace, the media cache or the CutBridge folder."""
    destination = absolute_path(value, label="--archive")
    for place in (*folders, *workspaces, bridge.media_cache(), SERVER_ROOT):
        if inside_dir(destination, place):
            raise ToolError(f"--archive cannot be inside {place}: choose a folder elsewhere.")
    if os.path.lexists(destination):
        if not destination.is_dir() or media.is_link(os.lstat(destination)):
            raise ToolError(f"--archive must be a folder, not a link or a file: {destination}")
    elif not destination.parent.is_dir():
        raise ToolError(f"--archive: parent folder does not exist: {destination.parent}")
    return destination


def _scan(folders, unreadable):
    """VEGAS side files (by name) and bake receipts under the whole project folders, links not followed: one walk."""
    sides, receipts = [], []
    for folder in folders:
        for path, size, _, _, _ in _walk(folder, unreadable):
            name = os.path.basename(path)
            suffix = next((item for item in SIDE_FILES if name.lower().endswith(item)), None)
            if suffix:
                sides.append({"path": path, "bytes": size, "kind": suffix, "match": "name only"})
            if BAKE_RECEIPT.fullmatch(name):
                receipts.append(path)
    return sides, receipts


def _media_outside(folders, workspaces, receipts):
    """Paths named by direction documents and bake receipts that lie outside every --folder. Each is stat'ed only when it is a
    local absolute path; network, device and relative paths are listed as not opened. Rights files name a URL, not a local path."""
    origins = {}
    for folder in workspaces:
        documents, _ = _documents(folder)
        for document in documents.values():
            for text in _path_values(document):
                origins.setdefault(text, "direction document")
    for receipt in receipts:
        try:
            document = read_json(Path(receipt), direction.MAX_DOCUMENT)
        except (OSError, ValueError, ToolError):
            continue
        for text in _path_values(document):
            origins.setdefault(text, "bake receipt")
    listed, total = [], 0
    for text, origin in origins.items():
        if _inside(text, folders):
            continue
        total += 1
        if len(listed) >= LIST_LIMIT:
            continue
        local = _local(text)
        entry = {"path": text, "from": origin}
        if local is None:
            entry.update(exists=None, bytes=None, status="not opened: network, device or relative path")
        else:
            try:
                metadata = os.lstat(local)
                entry.update(exists=True, bytes=metadata.st_size if stat.S_ISREG(metadata.st_mode) else None)
            except FileNotFoundError:
                entry.update(exists=False, bytes=None)
            except OSError as error:
                entry.update(exists=None, bytes=None, status=f"unreadable: {type(error).__name__}")
        listed.append(entry)
    return {"total": total, "listed": listed, "note": "from direction documents and bake receipts only; .veg projects are not read"}


def _workspace_record(folder, bridge, seen, unreadable, now):
    """One workspace's audit: its reports, discarded sketches from verify (read-only), and verify's verdict."""
    try:
        ws = direction.Workspace(folder, bridge.home)
        result = direction.verify(ws, bridge)
    except (ToolError, OSError, ValueError, TypeError, KeyError) as error:
        return {"path": str(folder), "error": _reason(error)}
    sketches = [{"id": item["id"], "path": item["path"], "bytes": item["bytes"], "present": _present(item["path"])}
                for item in result["coherence"]["discarded_sketches"]]
    reports = [{"name": item["name"], "path": item["path"], "files": item["files"], "bytes": item["bytes"],
                "freed_bytes": item["freed_bytes"], "shared_bytes": item["shared_bytes"], "age_days": _age_days(item["last"], now)}
               for item in _report_folders(folder, seen, unreadable)]
    return {"path": str(folder), "id": ws.id, "verify_ok": result["ok"], "problems": _capped(result["problems"]),
            "reports": reports, "discarded_sketches": sketches}


def _same_volume(source, destination):
    place = destination
    while not os.path.lexists(place) and place != place.parent:
        place = place.parent
    return os.stat(source).st_dev == os.stat(place).st_dev


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_file(source, target):
    shutil.copy2(source, target)   # with its dates: a sketch is recognised by its modified time
    if os.path.getsize(source) != os.path.getsize(target) or _sha256(source) != _sha256(target):
        raise ValueError("the copy differs from its source")


def _archive_tree(root):
    """Include empty directories. Unlike the audit, any unreadable entry must abort an archive."""
    entries = {}
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as children:
            for child in children:
                path = Path(child.path)
                metadata = os.lstat(path)
                if media.is_link(metadata) or not (stat.S_ISDIR(metadata.st_mode) or stat.S_ISREG(metadata.st_mode)):
                    raise ValueError(f"cannot archive a link or special file: {path}")
                directory = stat.S_ISDIR(metadata.st_mode)
                entries[path.relative_to(root)] = None if directory else (metadata.st_size, metadata.st_mtime_ns)
                if directory:
                    pending.append(path)
    return entries


def _execute(item, units, same):
    """Move the units (source, destination, is_folder); on failure nothing is left half-moved. Sets the item's status."""
    if same:
        done = []
        try:
            for source, target, _ in units:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.rename(source, target)
                done.append((source, target))
        except OSError as error:
            stuck = []
            for source, target in reversed(done):
                try:
                    os.rename(target, source)
                except OSError:
                    stuck.append(str(target))
            item["status"] = f"failed: {type(error).__name__}; " + (f"move back by hand: {', '.join(stuck)}" if stuck else "nothing was moved")
            return
        item.update(status="archived", copy_bytes=0, freed_bytes=0)
        return
    finals, partials, trees = [], [], []
    try:
        for source, target, is_dir in units:
            partial = target.with_name(f".{uuid.uuid4().hex}.cutbridge-partial")   # the name LEFTOVER lists after a crash
            target.parent.mkdir(parents=True, exist_ok=True)
            if is_dir:
                partial.mkdir()
            else:
                partial.touch(exist_ok=False)
            partials.append((partial, is_dir))
            if is_dir:
                tree = _archive_tree(source)
                trees.append((source, target, tree))
                for relative, metadata in tree.items():
                    if metadata is None:
                        (partial / relative).mkdir()
                    else:
                        _copy_file(source / relative, partial / relative)
            else:
                _copy_file(source, partial)
            if os.path.lexists(target):
                raise FileExistsError(str(target))
            os.rename(partial, target)
            partials.pop()
            finals.append((target, is_dir))
        for source, target, tree in trees:
            copied = _archive_tree(target)
            if tree != _archive_tree(source) or tree.keys() != copied.keys() or any(
                    (entry is None) != (copied[path] is None) for path, entry in tree.items()):
                raise ValueError("the report changed or its copy is incomplete")
    except (OSError, ValueError) as error:
        for path, is_dir in [*finals, *partials]:
            if os.path.lexists(path):
                shutil.rmtree(path, ignore_errors=True) if is_dir or path.is_dir() else os.unlink(path)
        item["status"] = f"failed: {_reason(error)}; the source is unchanged"
        return
    kept = []
    for source, _, is_dir in units:
        try:
            shutil.rmtree(source) if is_dir else os.unlink(source)
        except OSError as error:
            kept.append(f"{source} ({type(error).__name__})")
    if kept:
        item.update(status=(f"copied_source_kept: the copy is complete at {item['destination']}, but this could not be removed in full: "
                            f"{', '.join(kept)}. Delete it by hand: the next run refuses it because the copy is there."),
                    copy_bytes=item["bytes"], freed_bytes=0)
        return
    item.update(status="archived", copy_bytes=item["bytes"], freed_bytes=item["freed_bytes"])


def _finish(item, units, refusal, apply):
    """Set an item's status: refused, or would_archive, or the outcome of moving it when apply is set."""
    item["destination"] = str(units[0][1]) if units else None
    if refusal is None:
        for source, target, _ in units:
            if os.path.lexists(target):
                refusal = f"already archived: {target} exists, so the copy is there"
                break
    if refusal:
        item.update(status=f"refused: {refusal}", copy_bytes=0, freed_bytes=0)
        return item
    same = _same_volume(units[0][0], units[0][1])
    item.update(copy_bytes=0 if same else item["bytes"], freed_bytes=0 if same else item["freed_bytes"])
    if apply:
        _execute(item, units, same)
    else:
        item["status"] = "would_archive"
    return item


def _workspace_items(folder, bridge, folders, destination, days, sketches, apply, vegas, references, now):
    try:
        ws = direction.Workspace(folder, bridge.home)
        result = direction.verify(ws, bridge)
    except (ToolError, OSError, ValueError, TypeError, KeyError) as error:
        return [{"kind": "workspace", "source": str(folder), "status": f"refused: {_reason(error)}"}]
    if not result["ok"]:
        return [{"kind": "workspace", "workspace": ws.id, "source": str(folder),
                 "status": "refused: verify reports problems in this workspace; nothing in it is moved",
                 "problems": _capped(result["problems"])["listed"]}]
    items, documents = [], _documents(folder)[0]
    limit = days * 86400
    if sketches:
        for entry in result["coherence"]["discarded_sketches"]:
            items.append(_sketch_item(ws, folder, entry, documents, references, folders, destination, limit, vegas, now, apply))
    reports = _report_folders(folder)
    newest = reports[-1]["name"] if reports else None
    for report in reports:
        item = {"kind": "report", "workspace": ws.id, "source": str(report["path"]), "bytes": report["bytes"],
                "freed_bytes": report["freed_bytes"], "age_days": _age_days(report["last"], now)}
        refusal = None
        if report["name"] == newest:
            refusal = "the newest report of this workspace is always kept"
        elif (report["last"] or 0) > now - limit:
            refusal = f"newer than {days} days"
        elif _has_link(report["path"]):
            refusal = "it contains a link or junction, which is never followed or moved"
        items.append(_finish(item, [(report["path"], destination / ws.id / "reports" / report["name"], True)], refusal, apply))
    return items


def _sketch_item(ws, folder, entry, documents, references, folders, destination, limit, vegas, now, apply):
    named, unread = references
    item = {"kind": "sketch", "workspace": ws.id, "source": entry["path"], "bytes": entry["bytes"] or 0, "freed_bytes": 0}
    sketch = documents.get(entry["id"])
    output = sketch.get("output") if isinstance(sketch, dict) else None
    refusal, units = None, []
    if unread:
        refusal = f"a workspace or document cannot be read, so its references cannot be checked: {unread[0]}"
    elif not isinstance(output, dict) or not isinstance(output.get("path"), str):
        refusal = "its document names no output file"
    elif vegas:
        refusal = f"{vegas}: an open project may use this sketch, and a .veg project is not read. Close VEGAS first"
    else:
        source = Path(output["path"])
        if _within(source, folders) is None:
            refusal = "it is outside every --folder, or reached through a link"
        else:
            try:
                metadata = os.lstat(source)
                companions = _companions(source)
            except OSError as error:
                refusal = f"it cannot be read ({type(error).__name__})"
                metadata = None
            if metadata is None:
                pass
            else:
                item.update(bytes=metadata.st_size, freed_bytes=metadata.st_size if metadata.st_nlink == 1 else 0,
                            age_days=_age_days(metadata.st_mtime, now))
                if metadata.st_size != output.get("bytes") or str(metadata.st_mtime_ns) != output.get("modified_ns"):
                    refusal = "it changed since its sketch was recorded (size or modified time differ)"
                elif metadata.st_mtime > now - limit:
                    refusal = f"newer than {limit // 86400} days"
                elif others := named.get(_name(str(source)), set()) - {(_place(folder), entry["id"])}:
                    refusal = f"another document names it, so it is still in use ({', '.join(sorted(f'{doc_id} in {place}' for place, doc_id in others)[:3])})"
                else:
                    units = [(source, destination / ws.id / "sketches" / source.name, False)]
                    for companion in companions:
                        if not _is_plain_file(companion):
                            refusal = f"its companion {companion.name} is a link or folder: move the sketch by hand"
                            break
                        units.append((companion, destination / ws.id / "sketches" / companion.name, False))
                    item["companions"] = [unit[0].name for unit in units[1:]]
                    item["bytes"] = sum(os.lstat(unit[0]).st_size for unit in units)
    if refusal is None and not units:
        refusal = "it cannot be archived"
    return _finish(item, units, refusal, apply)


def _companions(source):
    """Files that travel with a sketch, and only those CutBridge or VEGAS made for it: its rights file, its VEGAS side files, and its
    bake receipt when that receipt names it. Any other neighbour (a .psd, notes) is the user's and stays."""
    found = [source.with_name(source.name + suffix) for suffix in (".cutbridge.json", ".sfk", ".sfap0", ".sfvp0")]
    receipt = source.with_suffix(".json")
    if BAKE_RECEIPT.fullmatch(receipt.name) and _is_plain_file(receipt):
        try:
            named = read_json(receipt, direction.MAX_DOCUMENT)
        except (OSError, ValueError, ToolError):
            named = None
        if isinstance(named, dict) and os.path.normcase(str(named.get("output"))) == os.path.normcase(str(source)):
            found.append(receipt)
    return [path for path in found if os.path.lexists(path)]


def _vegas_open(bridge):
    """Why VEGAS may be open, or None when it is proven closed. A stale heartbeat proves nothing: a render or a dialog stops it while
    the connector still holds its lock. Nor does a free lock: VEGAS runs without the CutBridge window, or with another mailbox."""
    state = bridge.status()["state"]
    if state != "disconnected":
        return f"VEGAS may be open (connector state: {state})"
    tasklist = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tasklist.exe"
    try:
        listed = subprocess.run([str(tasklist), "/FI", "IMAGENAME eq vegas*", "/NH", "/FO", "CSV"], capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as error:
        return f"VEGAS may be open (its processes could not be listed: {type(error).__name__})"
    if listed.returncode:
        return "VEGAS may be open (its processes could not be listed)"
    return "VEGAS is running" if b'"vegas' in listed.stdout.lower() else None


def _archive(bridge, folders, workspaces, destination, days, sketches, apply):
    now = time.time()
    if apply:
        destination.mkdir(parents=True, exist_ok=True)
    items = []
    try:
        for folder in workspaces:
            # Asked again for each workspace: a long copy leaves time to open VEGAS or to write a document.
            vegas, references = (_vegas_open(bridge), _references(bridge, workspaces)) if sketches else (None, ({}, []))
            items.extend(_run_workspace(folder, bridge, folders, destination, days, sketches, apply, vegas, references, now))
    finally:
        if apply:
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            manifest = destination / f"cutbridge-archive-{stamp}-{uuid.uuid4().hex[:8]}.json"
            write_json(manifest, {"utc": timestamp(utc_now()), "archive": str(destination), "items": items}, replace=False)
    plan = {"dry_run": not apply, "destination": str(destination), "older_than_days": days, "sketches": sketches, "items": items}
    if apply:
        plan["manifest"] = str(manifest)
    return plan


def _run_workspace(folder, bridge, folders, destination, days, sketches, apply, vegas, references, now):
    try:
        ws = direction.Workspace(folder, bridge.home)
    except (ToolError, OSError, ValueError) as error:
        return [{"kind": "workspace", "source": str(folder), "status": f"refused: {_reason(error)}"}]
    guard = ws.lock() if apply else contextlib.nullcontext()
    try:
        with guard:
            return _workspace_items(folder, bridge, folders, destination, days, sketches, apply, vegas, references, now)
    except TimeoutError:
        return [{"kind": "workspace", "workspace": ws.id, "source": str(folder),
                 "status": "refused: the workspace is busy, another process holds its lock"}]


def storage(bridge, folders=(), clean=False, archive=None, older_than=30, sketches=False, apply=False):
    """The report; with clean, the cache rules are applied and removable leftovers deleted first; with archive, the plan (and with
    apply, the moves) of old reports and, with sketches, discarded sketches into that folder."""
    folders = [absolute_path(folder, directory=True, label="--folder") for folder in folders]
    workspaces = _workspace_folders(folders)
    destination = None
    if archive is not None:
        if not folders:
            raise ToolError("--archive needs --folder: name the project folder whose reports and sketches are archived.")
        destination = _destination(archive, folders, workspaces, bridge)
    cache = bridge.media_cache()
    before = _usage(cache)
    unreadable = []
    leftovers = list({_name(item["path"]): item for folder in folders for item in _leftovers(folder, unreadable)}.values())
    removed = []
    if clean:
        media._prune(cache)
        for item in leftovers:
            if not item["removable"]:
                continue
            path = Path(item["path"])
            try:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            except OSError as error:   # held by another program: reported with what remains, again next time
                if not os.path.lexists(path):
                    removed.append(item)
                    continue
                item.update(error=type(error).__name__, bytes=_left(path))
            else:
                removed.append(item)
    seen = set()
    usage = _usage(cache, seen)   # first, so a hard link from a report to the cache is counted once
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
    cached = set(seen)
    legacy = _reports(folders, seen, unreadable)
    if legacy:
        report["reports"] = legacy
    now = time.time()
    if workspaces:
        report["workspaces"] = [_workspace_record(folder, bridge, set(cached), unreadable, now) for folder in workspaces]   # the same files as `reports`, by report
    sides, receipts = _scan(folders, unreadable)
    report["vegas_side_files"] = {**_capped(sides), "match": "by file name only; not opened"}
    report["media_outside_project"] = _media_outside(folders, workspaces, receipts) if folders else {"total": 0, "listed": []}
    report["not_read"] = [NOT_READ]
    if unreadable:
        report["unreadable"] = _capped(list({(item["path"], item["reason"]): item for item in unreadable}.values()))
    if clean:
        report["removed"] = {"cache_files": before["files"] - usage["files"], "cache_bytes": before["bytes"] - usage["bytes"], "leftovers": removed}
    if archive is not None:
        report["archive"] = _archive(bridge, folders, workspaces, destination, older_than, sketches, apply)
    return report
