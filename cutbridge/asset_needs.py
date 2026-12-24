"""Creative needs for sound, texture, look, font and graphic, matched with local files in named folders (lot P).

Nothing here downloads, searches the web, installs a font or touches VEGAS. A scan reads only the folders it names: links are counted and
never followed. A font is read as bytes (its name table), a LUT through fx.read_lut. A declaration records what was supplied about rights,
bound to one content hash; it is never legal clearance. A decision is recorded; insertion stays with the edit plan's ordinary checks.
"""

import hashlib
import json
import os
import re
import struct
import uuid
from collections import Counter
from pathlib import Path

from . import clocks, direction, fx, media, preferences
from .bridge import read_json, timestamp, utc_now
from .editorial import Action, IN_FILE, IN_FOLDER
from .records.assets import CONSTRAINTS, CONTEXT, KINDS
from .records.common import FRAMES, ID, strings
from .schemas import TEXT, ToolError, obj

KIND_TYPES = {"sfx": ("audio",), "ambience": ("audio",), "music": ("audio",), "vfx": ("video",), "gfx": ("image", "video"),
              "graphic": ("image", "video"), "texture": ("image", "video"), "lut": ("lut",), "font": ("font",)}
TIMED = ("audio", "video")
CUE_KINDS = ("sfx", "vfx", "gfx", "graphic")      # a cue must fit its window; a bed (ambience, music) may be looped or trimmed
BED_KINDS = ("ambience", "music")
EXTENSIONS = {**dict.fromkeys(".wav .mp3 .flac .aac .m4a .ogg .aiff .aif .wma".split(), "audio"),
              **dict.fromkeys(".mp4 .mov .mxf .avi .mkv .webm .m4v .mts .m2ts .mpg .mpeg .wmv".split(), "video"),
              **dict.fromkeys(".png .jpg .jpeg .gif .bmp .tif .tiff .webp".split(), "image"),
              **dict.fromkeys(".ttf .otf".split(), "font"), ".cube": "lut"}
SIDECAR = ".cutbridge.json"       # the rights sidecar a download writes beside its file: read as supplied evidence
PAGE, MAX_ITEMS = 40, 800         # items per asset_page document, and the scan's cap (reported as truncated)
PEAK_MAX_SECONDS = 600            # longer audio is not decoded for its peak level
FILE_LIMIT = 32 * 2**20           # fonts and catalogues are read whole up to this size
SIDECAR_LIMIT = 65536
SUPPLIED = ("license", "author", "source", "attribution", "evidence")
NAME_IDS = {1: "family", 2: "style", 4: "full"}
NOT_VERIFIED_SCAN = ["rights: a scan never certifies them", "peak level: audio of 600 s or less only", "fonts: names read from the file, never installed"]
OUTCOME_NOTE = "Keep the fallback, scan other folders, or declare the rights of a candidate."


def _key(path):
    return os.path.normcase(os.path.normpath(str(path)))


def _stamp(metadata):
    return metadata.st_size, str(metadata.st_mtime_ns)


def _identity(path):
    """The file's identity now: bytes, modified_ns and the sha256 of the bytes read. Refused when the file changes while it is read."""
    try:
        before = os.stat(path)
        digest = media.file_sha256(path)
        after = os.stat(path)
    except OSError as error:
        raise ToolError(f"{path} cannot be read ({error.strerror or type(error).__name__}). Nothing was recorded.") from error
    if _stamp(before) != _stamp(after):
        raise ToolError(f"{path} changed while it was read; run the action again. Nothing was recorded.")
    return {"path": str(path), "bytes": after.st_size, "modified_ns": str(after.st_mtime_ns), "sha256": digest}


def _same(item, identity):
    return item.get("sha256") == identity["sha256"] and item.get("bytes") == identity["bytes"] and item.get("modified_ns") == identity["modified_ns"]


def _still(item):
    """Size and timestamp as at the scan (a cheap check; inspect and decide hash the file)."""
    try:
        return "bytes" in item and _stamp(os.stat(item["path"])) == (item["bytes"], item["modified_ns"])
    except OSError:
        return False


def _count(table, key):
    table[key] = table.get(key, 0) + 1


def _top(table):
    return dict(sorted(table.items(), key=lambda pair: (-pair[1], pair[0]))[:50])


def _clean(text):
    """Text read from a file is data: printable characters only, short."""
    return "".join(char for char in text if char.isprintable()).strip()[:200]


def _sniff(head):
    """(container, family) from the first bytes of a file: a signature, not a parse. (None, None) when nothing is recognised."""
    tests = (
        (head[:4] == b"RIFF" and head[8:12] == b"WAVE", "wav", "audio"),
        (head[:4] == b"RIFF" and head[8:12] == b"WEBP", "webp", "image"),
        (head[:4] == b"RIFF" and head[8:12] == b"AVI ", "avi", "video"),
        (head[:4] == b"fLaC", "flac", "audio"),
        (head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"), "mp3", "audio"),
        (head[:2] in (b"\xff\xf1", b"\xff\xf9"), "aac", "audio"),                      # ADTS: raw AAC
        (head[:4] == b"OggS", "ogg", "audio"),
        (head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"), "aiff", "audio"),
        (head[4:8] == b"ftyp" and head[8:12] in (b"M4A ", b"M4B ", b"M4P "), "m4a", "audio"),   # before mp4: an AAC file is not a video
        (head[4:8] == b"ftyp", "mp4", "video"),
        (head[:4] == b"\x1a\x45\xdf\xa3", "matroska", "video"),
        (head[:8] == b"\x89PNG\r\n\x1a\n", "png", "image"),
        (head[:3] == b"\xff\xd8\xff", "jpeg", "image"),
        (head[:6] in (b"GIF87a", b"GIF89a"), "gif", "image"),
        (head[:2] == b"BM", "bmp", "image"),
        (head[:4] in (b"II*\x00", b"MM\x00*"), "tiff", "image"),
        (head[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true"), "sfnt", "font"),
        (head[:4] == b"ttcf", "collection", "font"),
    )
    return next(((container, family) for ok, container, family in tests if ok), (None, None))


def _font(path):
    """Family, style and full names of one sfnt font, read as bytes from its name table (Windows names first). ValueError when broken."""
    with open(path, "rb") as handle:
        data = handle.read(FILE_LIMIT + 1)
    if len(data) > FILE_LIMIT:
        raise ValueError("larger than 32 MiB: names not read")
    if len(data) < 12:
        raise ValueError("too short for a font header")
    tables = struct.unpack_from(">H", data, 4)[0]
    if 12 + 16 * tables > len(data):
        raise ValueError("the table directory runs past the end of the file")
    for index in range(tables):
        tag, _, offset, length = struct.unpack_from(">4sIII", data, 12 + 16 * index)
        if tag != b"name":
            continue
        if length < 6 or offset + length > len(data):
            raise ValueError("the name table runs past the end of the file")
        _, count, storage = struct.unpack_from(">HHH", data, offset)
        if 6 + 12 * count > length:
            raise ValueError("the name records run past the name table")
        found = {}
        for platform in (3, 1):
            for record in range(count):
                platform_id, _, _, name_id, size, at = struct.unpack_from(">HHHHHH", data, offset + 6 + 12 * record)
                start = offset + storage + at
                if platform_id != platform or name_id not in NAME_IDS or start + size > len(data):
                    continue
                text = _clean(data[start:start + size].decode("utf-16-be" if platform == 3 else "mac_roman", "replace"))
                if text:
                    found.setdefault(NAME_IDS[name_id], text)
        return found
    raise ValueError("no name table")


def _peak(path):
    """Highest sample level of the first audio stream, in dB (ffmpeg volumedetect). ToolError when there is none."""
    done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-i", str(path), "-map", "0:a:0", "-af", "volumedetect",
                       "-f", "null", "-"], 300)
    found = re.search(rb"max_volume: (-?[0-9.]+) dB", done.stderr)
    if not found:
        raise ToolError("no audio level was reported")
    return float(found[1])


def _measure(item, path, cache):
    """Duration and picture size by ffprobe, and the peak of short audio. A measure that is missing is named in unmeasured, never zero."""
    try:
        meta = media.info(path, cache)
    except (ToolError, OSError, ValueError, KeyError, TypeError) as error:
        item["unmeasured"] += ["duration", "dimensions"]
        item.setdefault("reason", f"ffprobe: {str(error)[:150]}")
        return
    if meta.get("duration") is not None:
        item["duration"] = round(meta["duration"], 6)
    elif item["type"] in TIMED:
        item["unmeasured"].append("duration")
    video = next((stream for stream in meta["streams"] if stream.get("type") == "video"), None)
    if video and video.get("width"):   # a quarter turn (phone footage) swaps the display size; the coded size is not what a viewer sees
        item["width"], item["height"] = (video["height"], video["width"]) if video.get("rotation", 0) % 180 == 90 else (video["width"], video["height"])
    elif item["type"] in ("image", "video"):
        item["unmeasured"].append("dimensions")
    if item["type"] == "audio" and item["status"] == "ok":
        if item.get("duration") is None or item["duration"] > PEAK_MAX_SECONDS:
            item["unmeasured"].append("peak_db")
        else:
            try:
                item["peak_db"] = round(_peak(path), 2)
            except ToolError:
                item["unmeasured"].append("peak_db")


def _describe(path, extension, cache):
    """One file of a named folder as an inventory item: identity, what its content is, what was measured and what was not."""
    kind = EXTENSIONS[extension]
    item = {"path": str(path), "extension": extension, "type": kind, "status": "ok", "unmeasured": []}
    try:
        metadata = os.stat(path)
        with open(path, "rb") as handle:
            head = handle.read(64)
        item.update(bytes=metadata.st_size, modified_ns=str(metadata.st_mtime_ns), sha256=media.file_sha256(path))
    except OSError as error:
        return _tidy({**item, "status": "unreadable", "reason": type(error).__name__, "unmeasured": ["sha256"]})
    container, family = _sniff(head)
    if container:
        item["content"] = container
    if kind == "lut":
        try:
            item["lut_size"] = fx.read_lut(str(path), "a LUT of the scan")["size"]
        except ToolError as error:
            item.update(status="malformed", reason=str(error)[:200])
    elif kind == "font":
        if container == "sfnt":
            try:
                item["font"] = _font(path)
            except ValueError as error:
                item.update(status="malformed", reason=str(error))
        elif container == "collection":
            item.update(status="unverified_content", reason="font collection: names not read")
        else:
            item.update(status="malformed", reason="not an sfnt font: no table directory")
    else:
        if family is None:
            item.update(status="unverified_content", reason="no recognised media header")
        else:
            item["type"] = family
            if family != kind:
                item["extension_mismatch"] = True
        _measure(item, path, cache)
    return _tidy(item)


def _tidy(item):
    if not item.get("unmeasured"):
        item.pop("unmeasured", None)
    return item


def _catalogue(path):
    """Entries of a supplied catalogue, by normalised path: untrusted metadata, joined to scanned files and never trusted as rights."""
    try:
        data = read_json(Path(path), FILE_LIMIT)
    except (OSError, ValueError, ToolError) as error:
        raise ToolError(f"tags_from cannot be read ({type(error).__name__}): give a JSON catalogue. Nothing was scanned.") from error
    rows = data if isinstance(data, list) else next((data[name] for name in ("assets", "items", "entries")
                                                     if isinstance(data, dict) and isinstance(data.get(name), list)), None)
    if rows is None:
        raise ToolError("tags_from must be a JSON list of entries, or an object with an assets, items or entries list. Nothing was scanned.")
    entries = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("path"), str):
            entries.setdefault(_key(row["path"]), row)
    return entries


def _claim(row, size):
    """What a catalogue says about one file. stale: its byte count differs from the file, so its tags are not used."""
    tags = row.get("tags") if isinstance(row.get("tags"), list) else []
    claim = {"tags": [tag[:80] for tag in tags if isinstance(tag, str)][:16],
             "stale": isinstance(row.get("bytes"), int) and row["bytes"] != size}
    if isinstance(row.get("commercial_safe"), bool):
        claim["commercial_safe"] = row["commercial_safe"]
    if isinstance(row.get("source"), str):
        claim["source"] = row["source"][:200]
    return claim


def _roots(values):
    """The named folders, once each. A link is refused as a root: name the folder itself."""
    folders, seen = [], set()
    for value in values:
        root = Path(value)
        if media.is_link(os.lstat(root)):
            raise ToolError(f"{value} is a link or junction: name the folder itself (links are not followed). Nothing was scanned.")
        if _key(root) not in seen:
            seen.add(_key(root))
            folders.append(root)
    return folders


def _walk(root, state, found):
    """Files with a known extension under root, without following links. Returns False when the root cannot be opened."""
    pending, readable = [root], True
    while pending and state["truncated"] is None:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    state["scanned"] += 1
                    if state["scanned"] > media.MAX_LISTED_ENTRIES:
                        state["truncated"] = "entries"
                        break
                    try:
                        if media.is_link(entry.stat(follow_symlinks=False)):
                            _count(state["skipped"], "link")
                        elif entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            extension = Path(entry.name).suffix.lower()
                            if entry.name.lower().endswith(SIDECAR):
                                state["sidecars"] += 1
                            elif extension in EXTENSIONS:
                                found.setdefault(_key(entry.path), (entry.path, extension))
                            else:
                                _count(state["unknown"], extension or "(none)")
                    except OSError:
                        _count(state["skipped"], "unreadable_entry")
        except OSError:
            _count(state["skipped"], "unreadable_directory")
            if current == root:
                readable = False
    return readable


def _link_renames(items, previous):
    """An item whose content was seen at a path that is gone now: a rename. Compared with the latest earlier scan."""
    old = {}
    for item in previous:
        if "sha256" in item:
            old.setdefault(item["sha256"], set()).add(item["path"])
    now = {_key(item["path"]) for item in items}
    for item in items:
        earlier = old.get(item.get("sha256"), set())
        gone = sorted(path for path in earlier if _key(path) not in now)
        if gone and _key(item["path"]) not in {_key(path) for path in earlier}:
            item["renamed_from"] = gone[0]


def _scan(call, request):
    ws = call.ws
    roots = _roots(request["roots"])
    catalogue = _catalogue(request["tags_from"]) if "tags_from" in request else {}
    state = {"scanned": 0, "truncated": None, "skipped": {}, "unknown": {}, "sidecars": 0}
    found, states = {}, []
    for root in roots:
        states.append({"path": str(root), "state": "listed" if _walk(root, state, found) else "unreadable"})
    listed = sorted(found.values(), key=lambda pair: str(pair[0]).casefold())
    if len(listed) > MAX_ITEMS:
        state["truncated"] = state["truncated"] or "items"
        listed = listed[:MAX_ITEMS]
    previous = _inventory(call)[2]
    items, matched = [], 0
    for path, extension in listed:
        item = _describe(path, extension, call.cache)
        row = catalogue.get(_key(path))
        if row is not None:
            item["claimed"] = _claim(row, item.get("bytes"))
            matched += 1
        items.append(item)
    _link_renames(items, previous)
    copies = Counter(item["sha256"] for item in items if "sha256" in item)
    for item in items:
        if copies.get(item.get("sha256"), 0) > 1:
            item["copies"] = copies[item["sha256"]]
    scan = uuid.uuid4().hex[:24]
    pages = [call.put("asset_page", {"scan": scan, "page": number, "items": items[start:start + PAGE]})["id"]
             for number, start in enumerate(range(0, len(items), PAGE), 1)]
    counts = {"listed": len(found), "items": len(items), "types": dict(Counter(item["type"] for item in items)),
              "statuses": dict(Counter(item["status"] for item in items)), "duplicate_groups": len({sha for sha, n in copies.items() if n > 1}),
              "renamed": sum(1 for item in items if "renamed_from" in item), "sidecars": state["sidecars"], "scanned_entries": state["scanned"]}
    complete = state["truncated"] is None and not {"unreadable_entry", "unreadable_directory"} & state["skipped"].keys() and all(
        row["state"] == "listed" for row in states)
    truncated = [state["truncated"]] if state["truncated"] else []
    summary = ({"path": request["tags_from"], "entries": len(catalogue), "matched": matched,
                "stale": sum(1 for item in items if item.get("claimed", {}).get("stale"))} if "tags_from" in request else None)
    header = call.put("asset_inventory", {"scan": scan, "roots": states, "counts": counts, "skipped": state["skipped"],
                                          "unknown_extensions": _top(state["unknown"]), "complete": complete, "truncated": truncated, "pages": pages,
                                          **({"catalogue": summary} if summary else {})})
    return {"scan": scan, "inventory": header["id"], "pages": pages, "complete": complete, "truncated": truncated, "roots": states,
            "counts": counts, "skipped": state["skipped"], "unknown_extensions": _top(state["unknown"]),
            **({"catalogue": summary} if summary else {}), "not_verified": NOT_VERIFIED_SCAN,
            "next": {"action": "list", "request": {"of": "assets"}}}


def _docs(call, doc_type, live=True):
    """(seq, id, document) of the intact documents of one type, in order. live leaves out those a later version supersedes."""
    found = []
    for doc_id, info in call.ws.index().items():
        if info.get("type") == doc_type and not (live and "superseded_by" in info):
            document, modified = call.ws.read(doc_id, info)
            if document is not None and not modified:
                found.append((info["seq"], doc_id, document))
    return sorted(found, key=lambda row: row[0])


def _declarations(call):
    """Live declarations by content hash: [(id, document, seq)] in order."""
    table = {}
    for seq, doc_id, document in _docs(call, "asset_declaration"):
        table.setdefault(document["asset"]["sha256"], []).append((doc_id, document, seq))
    return table


def _decisions(call):
    """Decisions in order, and the latest for each (need, content hash): {(need, sha256): (id, document)}."""
    rows = _docs(call, "asset_decision", live=False)
    latest = {}
    for _, doc_id, document in rows:
        latest[(document["need"], document["asset"]["sha256"])] = (doc_id, document)
    return rows, latest


def _inventory(call):
    """(id, document, items) of the latest intact scan, or (None, None, []) when there is none."""
    doc_id, document = call.latest("asset_inventory")
    if document is None:
        return None, None, []
    items = []
    for page_id in document["pages"]:
        items += call.document(page_id, "asset_page")[0]["items"]
    return doc_id, document, items


def _sidecar(path, sha):
    """The rights sidecar beside a file, read as supplied data. State: absent, link_refused (a link is never read), unreadable, unbound
    (no sha256 in it), bound or other_content."""
    name = Path(str(path) + SIDECAR)
    if not os.path.lexists(name):
        return {}, "absent"
    try:
        linked = media.is_link(os.lstat(name))
    except OSError:
        return {}, "unreadable"
    if linked:
        return {}, "link_refused"
    if not name.is_file():
        return {}, "absent"
    try:
        data = read_json(name, SIDECAR_LIMIT)
    except (OSError, ValueError, ToolError):
        return {}, "unreadable"
    if not isinstance(data, dict):
        return {}, "unreadable"
    if "sha256" not in data:
        return data, "unbound"
    return data, "bound" if data["sha256"] == sha else "other_content"


def _rights(sha, path, decls, context):
    """What the supplied records say about one file for one usage context, kept apart: person (the user's declarations, their words as
    the calling agent reports them), file (what the sidecar says) and the agents' declarations. Status: allowed (the person's declaration
    names the context; basis says so), agent_declared (only an agent named it), unresolved (no declaration names this use, or the
    sidecar cannot be used), or contradictory (the sources disagree). Never a clearance."""
    side, side_state = _sidecar(path, sha)
    user = [doc for _, doc, _ in decls if doc["by"] == "user"]
    agent = [doc for _, doc, _ in decls if doc["by"] == "agent"]
    person = [{"id": doc_id, "reported_by": "agent", "verified": False, "words": doc.get("words", ""), "allowed_contexts": doc["allowed_contexts"]}
              for doc_id, doc, _ in decls if doc["by"] == "user"]
    file = {"state": side_state, "verified": False, **({"license": side["license"]} if isinstance(side.get("license"), str) else {})}
    rights = {"status": "unresolved", "why": "", "basis": None, "declared_by": sorted({doc["by"] for _, doc, _ in decls}), "person": person, "file": file}
    if side_state == "other_content":
        return {**rights, "status": "contradictory", "why": "the sidecar names other content (its sha256 differs)"}
    if side_state in ("unreadable", "link_refused") or side_state == "unbound" and side.get("license"):
        why = {"unreadable": "the rights sidecar cannot be read", "link_refused": "the rights sidecar is a link and is not read"}.get(
            side_state, "the rights sidecar names a license but has no sha256, so it cannot be bound to this content")
        return {**rights, "why": why}
    if context is None:
        return {**rights, "why": "no usage context named: an unknown use stays unresolved"}
    if not decls:
        return {**rights, "why": "no declaration" + ("; a sidecar is supplied but not declared" if side_state == "bound" else "")}
    licences = [str(doc["license"]).strip() for _, doc, _ in decls if doc.get("license")]
    if side_state == "bound" and isinstance(side.get("license"), str) and side["license"].strip():
        licences.append(side["license"].strip())
    if len({text.casefold() for text in licences}) > 1:
        return {**rights, "status": "contradictory", "why": "the licences differ: " + "; ".join(sorted(set(licences)))}
    allowed_user = {name for doc in user for name in doc["allowed_contexts"]}
    allowed_agent = {name for doc in agent for name in doc["allowed_contexts"]}
    if user and agent and (context in allowed_user) != (context in allowed_agent):
        return {**rights, "status": "contradictory", "why": "the user's and an agent's declarations disagree on this context"}
    base = {**rights, "license": (licences or [""])[0], "attribution": next((doc["attribution"] for doc in user if doc.get("attribution")), "")}
    if context in allowed_user:
        return {**base, "status": "allowed", "basis": "the person's declaration, as the agent reported it (words quoted, not verified)",
                "why": f"the person's declaration names {context}"}
    if context in allowed_agent:
        return {**base, "status": "agent_declared", "basis": "an agent's declaration only, not the person's words", "why": "declared only by an agent"}
    return {**base, "why": f"no declaration names {context}: this use is unresolved"}


def _wanted(need):
    constraints = need.get("constraints", {})
    return {direction.fold(term) for term in [*constraints.get("tags", []), *([constraints["mood"]] if constraints.get("mood") else [])]}


def _seconds(need):
    rate = clocks.rate(need["timeline"]["rate"])
    window = need["window"]
    return float(clocks.frame_time(window["end"], rate) - clocks.frame_time(window["start"], rate))


def _supplied(decls):
    """What each live declaration says, as supplied: who, what license, source and credit. Never checked."""
    return [{"by": doc["by"], **{key: doc[key] for key in SUPPLIED if key in doc}} for _, doc, _ in decls]


def _judge(item, need_id, need, seconds, wanted, decls, latest, chosen):
    """One inventory item judged for one need: eligible, or the reasons it is not; its score and terms, rights and history."""
    kind, limits = need["kind"], need.get("constraints", {}).get("duration", {})
    reasons, notes = [], []
    sha = item.get("sha256")
    if item["status"] != "ok":
        reasons.append(f"file {item['status']}: {item.get('reason') or 'not usable'}")
    if item["type"] not in KIND_TYPES[kind]:
        reasons.append(f"a {item['type']} does not serve a {kind} need")
    if "bytes" in item and not _still(item):
        reasons.append("changed since the scan: run scan again")
    duration, fit = item.get("duration"), 0.5
    if item["type"] in TIMED:
        if duration is None:
            reasons.append("duration not measured: the window cannot be fitted")
        else:
            if kind in CUE_KINDS and duration > seconds + 1e-6:
                reasons.append(f"too long for the window ({duration:.2f} s > {seconds:.2f} s)")
            if kind in BED_KINDS and duration < seconds - 1e-6:
                notes.append(f"shorter than the window ({duration:.2f} s): a loop is needed")
            if kind in BED_KINDS and duration > seconds + 1e-6:
                notes.append(f"longer than the window: trim to {seconds:.2f} s")
            fit = max(0.0, 1 - abs(duration - seconds) / seconds)
    if duration is not None and ("max" in limits and duration > limits["max"] or "min" in limits and duration < limits["min"]):
        reasons.append("outside the duration limits")
    dims, dimension = need.get("constraints", {}).get("dimensions"), 0.5
    if dims:
        if "width" not in item:
            reasons.append("dimensions not measured")
        elif (item["width"], item["height"]) != (dims["width"], dims["height"]):
            reasons.append(f"dimensions {item['width']}x{item['height']} differ from {dims['width']}x{dims['height']}")
        else:
            dimension = 1.0
    claim = item.get("claimed", {})
    have = set() if claim.get("stale") else {direction.fold(tag) for tag in claim.get("tags", [])}
    tag_term = len(wanted & have) / len(wanted) if wanted else 0.5
    if claim.get("stale"):
        notes.append("catalogue entry is stale (its bytes differ): tags not used")
    elif wanted - have:
        notes.append("tags not found: " + ", ".join(sorted(wanted - have)))
    rights = _rights(sha, item["path"], decls, need["context"])
    decision = latest.get((need_id, sha))
    accepted = decision is not None and decision[1]["decision"] == "accept_unverified" and decision[1]["by"] == "user"
    if rights["status"] != "allowed" and not accepted:
        reasons.append(f"rights {rights['status']} ({rights['why']}): eligible only after a user's accept_unverified decision")
    if decision is not None and decision[1]["decision"] == "reject":
        reasons.append(f"rejected for this need ({decision[0]})")
    clip = 0.1 if item.get("peak_db", -99.0) >= -0.1 else 0.0   # a proxy: a peak at full scale may clip, a loud peak is not an event
    if clip:
        notes.append("peak at full scale: clipping risk")
    if item["type"] == "audio" and "peak_db" not in item:
        notes.append("sound level not measured")
    if item.get("copies"):
        notes.append(f"the same content is at {item['copies']} paths")
    if item.get("renamed_from"):
        notes.append(f"renamed from {item['renamed_from']}")
    rights_term = 1.0 if rights["status"] == "allowed" else 0.0
    score = min(1.0, max(0.0, 0.4 * fit + 0.25 * tag_term + 0.15 * dimension + 0.1 * rights_term - clip))
    row = {"path": item["path"], "type": item["type"], "eligible": not reasons, "score": round(score, 3),
           "terms": {"duration": round(fit, 3), "tags": round(tag_term, 3), "dimensions": dimension, "rights": rights_term, "clipping": clip},
           "reasons": reasons, "notes": notes,
           "rights": {key: rights[key] for key in ("status", "basis", "why", "license", "attribution", "person", "file") if key in rights},
           "provenance": {"sha256": sha, "source": claim.get("source", ""), "declared_by": rights["declared_by"], "declared": _supplied(decls),
                          "catalogue": "stale" if claim.get("stale") else ("supplied" if claim else "none")},
           "history": {"chosen_for": [other for other in chosen.get(sha, []) if other != need_id],
                       "decision": {"id": decision[0], "decision": decision[1]["decision"], "by": decision[1]["by"]} if decision else None}}
    row.update({key: item[key] for key in ("duration", "width", "height", "peak_db", "copies", "renamed_from") if key in item})
    return row


def _rows(call, need_id, need, items):
    """Every item judged for one need, eligible first, by score then path."""
    _, latest = _decisions(call)
    chosen = {}
    for (other, sha), (_, document) in latest.items():
        if document["decision"] == "choose":
            chosen.setdefault(sha, []).append(other)
    declared, seconds, wanted = _declarations(call), _seconds(need), _wanted(need)
    rows = [_judge(item, need_id, need, seconds, wanted, declared.get(item.get("sha256"), []), latest, chosen) for item in items]
    return _order(rows)


def _order(rows):
    rows.sort(key=lambda row: (not row["eligible"], -row["score"], row["path"].casefold()))
    return rows


def _rehash(path):
    """The sha256 of the file now, or None when it cannot be read: a restored timestamp proves nothing about the bytes."""
    try:
        return media.file_sha256(path)
    except OSError:
        return None


def _generation(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


def _need(call, request):
    given = [key for key in ("plan", "story") if key in request]
    if len(given) != 1:
        raise ToolError("A need is tied to one edit plan (plan) or one story (story): pass exactly one. Nothing was stored.")
    doc_type = "edit_plan" if given[0] == "plan" else "story"
    bound = request[given[0]]
    document, _ = call.document(bound, doc_type)
    timeline, window = document["timeline"], request["window"]
    if window["end"] <= window["start"]:
        raise ToolError(f"window.end ({window['end']}) must be after window.start ({window['start']}). Nothing was stored.")
    if window["end"] > timeline["length"]:
        raise ToolError(f"window ends at frame {window['end']}, past the {doc_type} timeline ({timeline['length']} frames): the range is "
                        "not bound to it. Nothing was stored.")
    constraints = request.get("constraints", {})
    duration = constraints.get("duration", {})
    if "min" in duration and "max" in duration and duration["min"] > duration["max"]:
        raise ToolError("constraints.duration.min is greater than max. Nothing was stored.")
    fields = {"bound": {"document": bound, "type": doc_type}, "timeline": {"rate": timeline["rate"], "length": timeline["length"]},
              **{key: request[key] for key in ("kind", "purpose", "window", "context", "fallback")}, **({"constraints": constraints} if constraints else {})}
    stored = call.put("asset_need", fields)
    return {"id": stored["id"], "seq": stored["seq"], "kind": request["kind"], "bound": fields["bound"],
            "window": {**window, "seconds": round(_seconds(fields), 3)}, "context": request["context"], "fallback": request["fallback"],
            "next": "Scan the folders the user allows (action scan, roots): nothing outside them is read."}


def _match(call, request):
    need_id = request["need"]
    need, _ = call.document(need_id, "asset_need")
    inventory, scan, items = _inventory(call)
    if scan is None:
        raise ToolError("No scan yet: run action scan on named folders first. The plan is unchanged.")
    rows = _rows(call, need_id, need, items)
    hashed = {}                                         # a file named twice in one call is read once
    for row in rows:                                    # an eligible file is hashed again: same size and timestamp are not proof
        if not row["eligible"]:
            continue
        if _key(row["path"]) not in hashed:
            hashed[_key(row["path"])] = _rehash(row["path"])
        if (now := hashed[_key(row["path"])]) != row["provenance"]["sha256"]:
            row["eligible"] = False
            row["reasons"].insert(0, "content changed since the scan: run scan again" if now else "cannot be read now: run scan again")
    _order(rows)
    eligible = sum(row["eligible"] for row in rows)
    current = {_key(item["path"]): item for item in items}
    stale = [doc_id for _, doc_id, document in _docs(call, "asset_decision", live=False)
             if _key(document["asset"]["path"]) in current and current[_key(document["asset"]["path"])].get("sha256") != document["asset"]["sha256"]]
    found = preferences.resolve(call.bridge, None, keywords=sorted(_wanted(need)))   # no edit context here: only cases that name no selector apply
    page = call.page("candidates", rows, _generation(rows))
    reply = {"need": need_id, "kind": need["kind"], "context": need["context"], "seconds": round(_seconds(need), 3),
             "inventory": {"scan": scan["scan"], "items": len(items), "complete": scan["complete"]}, "eligible": eligible, **page,
             "outcome": "eligible" if eligible else "no_eligible_asset", "plan": "unchanged", "fallback": need["fallback"],
             "preferences": {"total": found["total"], "applicable": found["applicable"][:5]}}
    if stale:
        reply["stale_decisions"] = stale[:20]
    if not eligible:
        reply["next"] = OUTCOME_NOTE
    return reply


def _named(call, path):
    """Whether the latest scan listed this file, or it lies under a folder that scan named. Links are followed here, so a link
    that leaves the named folder is refused. inspect and declare open no other file."""
    _, scan, items = _inventory(call)
    if scan is None:
        return False
    key = _key(os.path.realpath(path))
    if key in {_key(os.path.realpath(item["path"])) for item in items}:
        return True
    for state in scan["roots"]:
        root = _key(os.path.realpath(state["path"]))
        if state["state"] == "listed" and key.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


def _inspect(call, request):
    path = request["asset"]
    if not _named(call, path):
        raise ToolError(f"{path} is not in the latest scan and lies under no folder it named: run scan on its folder first. Nothing was opened.")
    identity = _identity(path)
    _, _, items = _inventory(call)
    item = next((row for row in items if _key(row["path"]) == _key(path)), None)
    state = "not_inventoried" if item is None else ("same" if _same(item, identity) else "changed")
    decls = _declarations(call).get(identity["sha256"], [])
    reply = {"path": identity["path"], "sha256": identity["sha256"], "bytes": identity["bytes"], "state": state,
             "rights": _rights(identity["sha256"], identity["path"], decls, request.get("context")),
             "declarations": [{"id": doc_id, "by": doc["by"], "allowed_contexts": doc["allowed_contexts"], "seq": seq, **_supplied([(doc_id, doc, seq)])[0]}
                              for doc_id, doc, seq in decls],
             "decisions": [{"id": doc_id, "need": doc["need"], "decision": doc["decision"], "by": doc["by"], "seq": seq}
                           for seq, doc_id, doc in _docs(call, "asset_decision", live=False) if doc["asset"]["sha256"] == identity["sha256"]],
             "sidecar": _sidecar(identity["path"], identity["sha256"])[1], "clearance": "none"}
    if item is not None:
        reply["inventory"] = {key: item[key] for key in ("type", "status", "duration", "width", "height", "copies", "renamed_from", "reason")
                              if key in item}
    if state == "changed":
        reply["previous_sha256"] = item.get("sha256")
        reply["note"] = "The file changed since the scan: earlier declarations and decisions do not apply to this content. Run scan again."
    return reply


def _declare(call, request):
    if request["by"] == "user" and not request.get("words", "").strip():
        raise ToolError("A declaration by the user needs the person's words quoted (words). Nothing was recorded.")
    if not _named(call, request["asset"]):
        raise ToolError(f"{request['asset']} is not in the latest scan and lies under no folder it named: run scan on its folder first. "
                        "Nothing was recorded.")
    identity = _identity(request["asset"])
    same = [doc_id for doc_id, doc, _ in _declarations(call).get(identity["sha256"], []) if doc["by"] == request["by"]]
    fields = {"asset": identity, "by": request["by"], "allowed_contexts": sorted(set(request["allowed_contexts"])),
              **{key: request[key] for key in ("license", "author", "source", "attribution", "evidence", "words") if key in request},
              **({"reported_by": "agent"} if request["by"] == "user" else {})}
    stored = call.put("asset_declaration", fields, supersedes=same[-1] if same else None)
    return {"id": stored["id"], "seq": stored["seq"], "superseded": same[-1] if same else None, "by": request["by"],
            **({"reported_by": "agent"} if request["by"] == "user" else {}),
            "asset": {key: identity[key] for key in ("path", "bytes", "sha256")}, "allowed_contexts": fields["allowed_contexts"],
            "sidecar": _sidecar(identity["path"], identity["sha256"])[1], "clearance": "none",
            "note": "Recorded as supplied and bound to this content hash. A declaration is not legal clearance: it verifies no license, and a "
                    "user preference never certifies one.",
            "next": {"action": "inspect", "request": {"asset": identity["path"], "context": "monetized_video"}}}


def _decide(call, request):
    need_id = request["need"]
    need, _ = call.document(need_id, "asset_need")
    _, _, items = _inventory(call)
    item = next((row for row in items if _key(row["path"]) == _key(request["asset"])), None)
    if item is None:   # refused before the file is opened: only scanned files are ever read
        raise ToolError("This file is not in the latest scan: run action scan on its folder first. Nothing was recorded.")
    identity = _identity(request["asset"])
    if not _same(item, identity):
        raise ToolError("This file changed since the scan (content or timestamp): run scan again. Nothing was recorded.")
    decision, by = request["decision"], request["by"]
    if decision == "accept_unverified" and by != "user":
        raise ToolError("Only the user can accept unverified rights (accept_unverified needs by user). Nothing was recorded.")
    if decision == "accept_unverified" and not request.get("words", "").strip():
        raise ToolError("accept_unverified needs the person's words quoted (words). Nothing was recorded.")
    if decision == "choose":
        row = next((found for found in _rows(call, need_id, need, items) if found["provenance"]["sha256"] == identity["sha256"]), None)
        if row is None or not row["eligible"]:
            reasons = "; ".join(row["reasons"]) if row else "not in the scan"
            raise ToolError(f"Not eligible for this need: {reasons}. Nothing was recorded.")
    stored = call.put("asset_decision", {"need": need_id, "asset": identity, "decision": decision, "by": by, "checked_utc": timestamp(utc_now()),
                                         **({"words": request["words"]} if "words" in request else {}),
                                         **({"reported_by": "agent"} if by == "user" else {})})
    return {"id": stored["id"], "seq": stored["seq"], "need": need_id, "decision": decision, "by": by,
            **({"reported_by": "agent"} if by == "user" else {}),
            "asset": {key: identity[key] for key in ("path", "sha256")}, "insertion": "none",
            "next": "Insert only through an edit plan, where the ordinary checks run."}


def _list(call, request):
    kind = request["of"]
    if kind == "needs":
        rows = [{"id": doc_id, "kind": doc["kind"], "context": doc["context"], "window": doc["window"], "bound": doc["bound"]["document"],
                 "seq": seq} for seq, doc_id, doc in _docs(call, "asset_need")]
        generation = _generation(rows)
    elif kind == "decisions":
        rows = [{"id": doc_id, "need": doc["need"], "decision": doc["decision"], "by": doc["by"], "sha256": doc["asset"]["sha256"],
                 "path": doc["asset"]["path"], "seq": seq} for seq, doc_id, doc in _docs(call, "asset_decision", live=False)]
        generation = _generation(rows)
    else:
        scan_id, _, items = _inventory(call)
        rows = [{**item, "state": "stat_matches" if _still(item) else "changed"} for item in items]   # a stat check: inspect hashes
        generation = scan_id or _generation(rows)
    return {"of": kind, **call.page("rows", rows, generation)}


NEED_REQUEST = obj({"plan": ID, "story": ID, "kind": strings(*KINDS), "purpose": TEXT, "window": FRAMES, "context": CONTEXT,
                    "constraints": CONSTRAINTS, "fallback": TEXT}, ("kind", "purpose", "window", "context", "fallback"))
SCAN_REQUEST = obj({"roots": {"type": "array", "minItems": 1, "maxItems": 16, "items": IN_FOLDER}, "tags_from": IN_FILE}, ("roots",))
DECLARE_REQUEST = obj({"asset": IN_FILE, "license": TEXT, "author": TEXT, "source": TEXT, "attribution": TEXT,
                       "allowed_contexts": {"type": "array", "maxItems": 16, "items": CONTEXT},
                       "evidence": {"type": "array", "maxItems": 16, "items": TEXT}, "by": strings("user", "agent"), "words": TEXT},
                      ("asset", "by", "allowed_contexts"))
MATCH_REQUEST = obj({"need": ID}, ("need",))
INSPECT_REQUEST = obj({"asset": IN_FILE, "context": CONTEXT}, ("asset",))
DECIDE_REQUEST = obj({"need": ID, "asset": IN_FILE, "decision": strings("choose", "reject", "accept_unverified"),
                      "by": strings("user", "agent"), "words": TEXT}, ("need", "asset", "decision", "by"))
LIST_REQUEST = obj({"of": strings("needs", "assets", "decisions")}, ("of",))

ACTIONS = {
    "need": Action(_need, NEED_REQUEST, "Describe a sound, texture, look, font or graphic need tied to an edit plan or story window, with a no-asset fallback.",
                   access="store", example={"plan": "edit_plan_1", "kind": "sfx", "purpose": "impact on the punchline",
                                            "window": {"start": 120, "end": 150}, "context": "monetized_video",
                                            "constraints": {"duration": {"max": 2}, "tags": ["impact"]}, "fallback": "no sound: keep the cut silent"},
                   conditions=("the window must lie inside the bound timeline and end after it starts", "fallback is required")),
    "scan": Action(_scan, SCAN_REQUEST, "Inventory only the named folders: type by extension and content, sha256, duration, size, duplicates, renames; no download.",
                   access="store", example={"roots": ["D:\\Media\\library"], "tags_from": "D:\\Media\\catalogue.json"},
                   conditions=("links are counted and never followed", "fonts are read as data, never installed")),
    "declare": Action(_declare, DECLARE_REQUEST, "Record what was supplied about a file's rights (license, contexts, source), bound to its content hash. Not clearance.",
                      access="store", example={"asset": "D:\\Media\\library\\impact.wav", "license": "example license", "author": "example author",
                                               "source": "example source", "attribution": "credit the author", "allowed_contexts": ["monetized_video"],
                                               "by": "user"},
                      conditions=("a replaced file loses its declaration (the hash changes)",
                                  "opens only a file the latest scan listed or one under a folder that scan named: scan first",
                                  "by user: the words are the calling agent's report of what the person said (stored reported_by agent), "
                                  "not checked against the person's message")),
    "match": Action(_match, MATCH_REQUEST, "Rank the scanned files for one need by fit, tags and rights, with the reasons each is excluded. Unverified rights are not eligible.",
                    access="read", example={"need": "need_id"}, pages="candidates",
                    conditions=("no result keeps the plan unchanged, with the fallback",)),
    "inspect": Action(_inspect, INSPECT_REQUEST, "Verify a file's identity now and show its rights, declarations, sidecar and decisions.",
                      access="read", example={"asset": "D:\\Media\\library\\impact.wav", "context": "monetized_video"},
                      conditions=("opens only a file the latest scan listed or one under a folder that scan named",)),
    "decide": Action(_decide, DECIDE_REQUEST, "Record a choice for a need: choose (eligible only), reject, or accept_unverified (user only). Inserts nothing.",
                     access="store", example={"need": "need_id", "asset": "D:\\Media\\library\\impact.wav", "decision": "choose", "by": "user",
                                              "words": "use this one"},
                     conditions=("the file must match the latest scan", "insertion happens only through an edit plan")),
    "list": Action(_list, LIST_REQUEST, "List the needs, the scanned assets or the decisions, one page at a time.", access="read",
                   example={"of": "assets"}, pages="rows"),
}
