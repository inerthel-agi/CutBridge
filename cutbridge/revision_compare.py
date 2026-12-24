"""Comparisons of two timeline snapshots (lot I): what changed between two versions of an edit, and the evidence for each change.

A snapshot is one get_project read at one revision (pages stored as snapshot_page documents, with its tracks and markers). A comparison
matches events (by event_id inside one project; by path, source offset and neighbours across a reopen), aligns the timelines with
one constant offset per run of matched events, explains each offset by inserted or removed material (a ripple) or reports it as an
unexplained shift, and classifies every other difference. Dimensions the connector cannot prove are named, never compared as equal.
Deterministic: the same two snapshots give the same change ids. Times are exact ticks (clocks.TICKS); a shown time is seconds.
"""

import array
import bisect
import json
import math
import re
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path

from . import analysis, clocks, fx, media
from .direction import digest, identity, new_id
from .editorial import Action, Call, IN_FILE
from .records.common import BOOL, EVENT, ID, strings
from .schemas import MAX_SECONDS, TEXT, ToolError, obj

KINDS = ("added", "removed", "moved", "trimmed", "replaced", "split", "merged", "retimed", "shift", "ripple", "group", "lock", "fade", "transition",
         "mute", "gain", "envelope", "effect", "animation", "lut", "marker", "picture", "sound")
DIMENSION = {"added": "timing", "removed": "timing", "trimmed": "timing", "retimed": "timing", "shift": "timing", "ripple": "timing",
             "moved": "tracks", "replaced": "sources", "split": "sources", "merged": "sources", "group": "groups", "lock": "locks",
             "fade": "fades", "transition": "fades", "mute": "gain", "gain": "gain", "envelope": "gain", "effect": "effects", "lut": "effects",
             "animation": "animation", "marker": "markers", "picture": "picture", "sound": "sound"}
DIMENSIONS = ("timing", "sources", "tracks", "gain", "fades", "effects", "animation", "groups", "locks", "markers", "picture", "sound")
READ_WAIT = 60.0
READ_LIMIT = 500
MAX_READS = 200
PAGE_ROWS = 200                # rows per snapshot_page at most
PAGE_BYTES = 128 * 1024        # and at most this much JSON per page: a document over 256 KiB is refused by the workspace
MAX_KEYS = 500                 # keyframes or velocity points per event read in full; more is named unverified, never cut
MAX_EFFECTS = 64
CORNERS = ("top_left", "top_right", "bottom_right", "bottom_left")
GAIN_TOLERANCE_DB = 0.05
PICTURE_SAME = 0.95            # SSIM at 64x36 gray at or above which a sampled frame pair counts as the same picture (provisional)
PICTURE_STEP = 1.0             # seconds between sampled anchors inside a span
PICTURE_SAMPLES = 4            # per span: each sample decodes three frames
SHIFT_FRAMES = 2               # after-file frames either side tried for a shift (one-frame insertions, drift)
BLOCK_SAME = 0.85              # SSIM of one 8x8 block below which that block differs (a masked title); provisional
FILE_SAMPLES = 12              # aligned samples over a whole pair of files (compare without snapshots)
FILE_SPACING = 0.2             # seconds: the sample count of a file pair is capped by its length, not by PICTURE_STEP
MEASURE_SPANS = 20             # spans measured per comparison (each costs decodes); the rest are named as not measured
SAMPLE = (64, 36)
SOUND_RATE = 8000
SOUND_BLOCK = 16               # samples per envelope block: 2 ms at 8 kHz
SOUND_SILENCE_DB = -50.0       # a window below this (full scale) never anchors
SOUND_LOUD_DB = -40.0
SOUND_LIMIT = 0.5              # seconds of lag searched either way
SOUND_WINDOW = 1.5             # seconds per measured window
TOL = 1                        # ticks: one tick is 100 ns, the connector's own resolution

INTENT = obj({"id": ID, "kind": strings(*KINDS), "statement": TEXT, "event_ids": {"type": "array", "maxItems": 64, "items": EVENT},
              "track_index": {"type": "integer", "minimum": 0, "maximum": 100000},
              "start": {"type": "number", "minimum": 0, "maximum": MAX_SECONDS}, "end": {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_SECONDS}},
             ("id", "kind", "statement"))
CHANGE_ID = {"type": "string", "pattern": "^chg_[0-9a-f]{12}$"}


# ---- values -----------------------------------------------------------------------------------------------------------------------

def _ticks(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return clocks.ticks(clocks.exact(value))
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _exact(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return clocks.exact(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _ratio(value):
    exact = _exact(value)
    return None if exact is None else clocks.text(exact)


def _differs(first, second):
    """True only when both values are known and unequal: an unreported value is never a change."""
    return first is not None and second is not None and first != second


def _gain(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(float(value), 3)


def _name(value):
    """Text as given: a cut name would make two long paths that differ late look the same."""
    return value if isinstance(value, str) else None


def _flag(value):
    return value if isinstance(value, bool) else None


def _seconds(ticks):
    return None if ticks is None else float(clocks.from_ticks(ticks))


def _text(ticks):
    return None if ticks is None else clocks.text(clocks.from_ticks(ticks))


def _source_end(row):
    """Where a clip's source range ends, in ticks (exact: the duration times the playback rate)."""
    rate = Fraction(row["rate"]) if row["rate"] else Fraction(1)
    return row["offset"] + Fraction(row["duration"]) * rate


# ---- reading projects -------------------------------------------------------------------------------------------------------

def _lut_identity(path, luts):
    """SHA-256 of a LUT's content, read by the effects engine's own reader: a copy at another path has the same identity. Each path is
    read once per capture (luts); a file that cannot be read is "unreadable", which leaves the effects dimension unverified."""
    if not isinstance(path, str):
        return None
    if path not in luts:
        try:
            luts[path] = fx.read_lut(path)["sha256"]
        except (ToolError, OSError):
            luts[path] = "unreadable"
    return luts[path]


def _bake(path, bakes):
    """The bake receipt written beside a clip by cutbridge_fx_bake (kind fx_bake): its key, frame count and a digest of its chain, which
    names each LUT by content. A clip with no such receipt has none (None); a receipt that cannot be read is "unreadable". Read once per capture."""
    if not isinstance(path, str) or not path:
        return None
    if path not in bakes:
        receipt, stored = Path(path).with_suffix(".json"), None
        try:
            stored = json.loads(receipt.read_text("utf-8")) if receipt.is_file() else None
        except (OSError, ValueError):
            bakes[path] = "unreadable"
        if path not in bakes:
            bakes[path] = None
            if isinstance(stored, dict) and stored.get("kind") == "fx_bake":
                bakes[path] = {"key": _name(stored.get("key")), "frames": stored.get("frames") if isinstance(stored.get("frames"), int) else None,
                               "chain_sha256": digest(stored.get("chain"))}
    return bakes[path]


def _effects(raw, luts):
    """Effect chain in order. A preset of null is stored as "" (a value); a missing key stays None (unknown). A LUT effect with no
    readable file is "unreadable", never a LUT with no identity."""
    if not isinstance(raw, list) or len(raw) > MAX_EFFECTS:
        return None
    return [{"index": index, "plugin": _name(item.get("plugin")), "preset": (_name(item["preset"]) or "") if "preset" in item else None,
             "bypass": _flag(item.get("bypass")), "fingerprint": _name(item.get("fingerprint")),
             "lut": _name(item.get("lut_sha256")) or _lut_identity(item.get("lut_path"), luts) or ("unreadable" if item.get("plugin") == fx.LUT else None)}
            for index, item in enumerate(raw) if isinstance(item, dict)]


def _motion(raw, kind):
    """Pan and crop keyframes (motion.keyframes) as ticks and corners. Audio events have no motion: an empty list, not unknown."""
    motion = raw.get("motion")
    if not isinstance(motion, dict) or not isinstance(motion.get("keyframes"), list):
        return [] if kind == "audio" and "motion" not in raw else None
    keys = motion["keyframes"]
    if len(keys) > MAX_KEYS:
        return None
    return [{"t": _ticks(k.get("time")), "type": _name(k.get("type")), "smoothness": _gain(k.get("smoothness")), "rotation": _gain(k.get("rotation")),
             "corners": [k.get(corner) for corner in CORNERS]} for k in keys if isinstance(k, dict)]


def _velocity(raw, kind):
    """Speed ramp points (null when there is none) as ticks, speed and curve; unknown when the key is missing (audio has none)."""
    if "velocity" not in raw:
        return [] if kind == "audio" else None
    if raw["velocity"] is None:
        return []
    if not isinstance(raw["velocity"], list) or len(raw["velocity"]) > MAX_KEYS:
        return None
    return [{"t": _ticks(p.get("time")), "speed": _gain(p.get("speed")), "curve": _name(p.get("curve"))} for p in raw["velocity"] if isinstance(p, dict)]


def _fade(raw, side):
    if f"fade_{side}" not in raw:
        return None
    return [_ticks(raw.get(f"fade_{side}")), _name(raw.get(f"fade_{side}_curve"))]


def _row(raw, track, kind, luts=None, bakes=None):
    luts, bakes = ({} if luts is None else luts), ({} if bakes is None else bakes)
    if not isinstance(raw, dict) or raw.get("event_id") is None:
        raise ToolError("A connector event has no event_id: read vegas_get_project again.")
    row = {"kind": "event", "id": str(raw["event_id"]), "track": track, "type": kind, "start": _ticks(raw.get("start")),
           "duration": _ticks(raw.get("duration")), "path": _name(raw.get("path")), "offset": _ticks(raw.get("offset")),
           "rate": _ratio(raw.get("playback_rate")), "mute": _flag(raw.get("mute")), "gain": _gain(raw.get("gain_db")),
           "fade_in": _fade(raw, "in"), "fade_out": _fade(raw, "out"), "normalize": _flag(raw.get("normalize")),
           "resample": _name(raw.get("resample_mode")), "locked": _flag(raw.get("locked")),
           "group": ("" if raw["group"] == 0 else str(raw["group"])) if isinstance(raw.get("group"), int) and not isinstance(raw.get("group"), bool) else None,
           "effects": _effects(raw.get("effects"), luts), "keys": _motion(raw, kind), "velocity": _velocity(raw, kind),
           "transition": [raw.get("transition_in"), raw.get("transition_out")] if "transition_in" in raw or "transition_out" in raw else None,
           "generator": [_name(raw["generator"].get("plugin")), _name(raw["generator"].get("preset")) or "", _name(raw["generator"].get("fingerprint"))]
           if isinstance(raw.get("generator"), dict) else None}
    if row["start"] is None or row["duration"] is None:
        raise ToolError(f"Event {row['id']} has no start or duration in the connector reply: read vegas_get_project again.")
    bake = _bake(row["path"], bakes)
    if bake is not None:   # only a clip that has a receipt carries the key (older snapshots keep their digests)
        row["bake"] = bake
    return row


def _read(reads):
    """One project state from one or more get_project replies: events, tracks and markers, each as a plain row."""
    if not isinstance(reads, list) or not reads or not isinstance(reads[0], dict):
        raise ToolError("A snapshot needs at least one project read (vegas_get_project replies).")
    if len(reads) > MAX_READS:
        raise ToolError(f"A snapshot takes at most {MAX_READS} project pages.")
    token, revision = reads[0].get("project_token"), reads[0].get("revision")
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token) or not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{16}", revision):
        raise ToolError("The project read carries no project_token or revision: read vegas_get_project again.")
    tracks, events, markers, luts, bakes = {}, {}, {}, {}, {}
    for page in reads:
        if not isinstance(page, dict) or page.get("project_token") != token or page.get("revision") != revision:
            raise ToolError("The pages come from different project states (the token or revision changed while reading): read the project again.")
        for track in page.get("tracks") or []:
            index, kind = track.get("track_index"), track.get("type")
            if not isinstance(index, int) or isinstance(index, bool) or index < 0 or kind not in ("video", "audio"):
                raise ToolError(f"Track {index!r} has no valid index or type (video or audio): read vegas_get_project again.")
            tracks.setdefault(index, _track(track, index, kind, luts))
            for raw in track.get("events") or []:
                row = _row(raw, index, kind, luts, bakes)
                if row["id"] in events:
                    if events[row["id"]] != row:
                        raise ToolError(f"Event {row['id']} differs between two pages of one read: read the project again.")
                    continue
                events[row["id"]] = row
        block = page.get("markers")
        for kind, key in (("marker", "markers"), ("region", "regions")):
            for raw in (block.get(key) or []) if isinstance(block, dict) else []:
                if isinstance(raw, dict) and _ticks(raw.get("time" if kind == "marker" else "start")) is not None:
                    item = {"kind": kind, "time": _ticks(raw.get("time" if kind == "marker" else "start")), "label": _name(raw.get("label")) or "",
                            "duration": _ticks(raw.get("duration")) if kind == "region" else None}
                    markers[(kind, item["time"], item["label"], item["duration"])] = item
    rows = sorted(events.values(), key=lambda r: (r["start"], r["track"], r["id"]))
    if len(reads) > 1:   # group numbers are only valid inside one reply
        for row in rows:
            row["group"] = None
    return {"token": token, "revision": revision, "rows": rows, "tracks": [tracks[i] for i in sorted(tracks)],
            "markers": [markers[k] for k in sorted(markers, key=lambda k: (k[1], k[0], k[2]))], "reads": len(reads),
            "markers_read": any(isinstance(p.get("markers"), dict) and isinstance(p["markers"].get("markers"), list) for p in reads),
            "project": _project(reads[0])}


def _track(track, index, kind, luts=None):
    """One track's own properties: mute, volume, envelope points, its effect chain, motion and compositing. Missing keys stay None."""
    luts = {} if luts is None else luts
    envelope = track.get("volume_envelope", "absent")
    if envelope == "absent":
        points = None
    elif envelope is None:
        points = []
    elif isinstance(envelope, dict) and isinstance(envelope.get("points"), list):
        points = [[_ticks(p.get("time")), _gain(p.get("volume_db")), _name(p.get("curve"))] for p in envelope["points"] if isinstance(p, dict)]
    else:
        points = None
    return {"kind": "track", "index": index, "type": kind, "name": _name(track.get("name")), "mute": _flag(track.get("mute")),
            "adjustment": _flag(track.get("adjustment")), "volume": _gain(track.get("volume_db")), "envelope": points,
            "effects": _effects(track.get("effects"), luts),
            "motion": track["track_motion"] if isinstance(track.get("track_motion"), list) and len(track["track_motion"]) <= MAX_KEYS else None,
            "composite": [_name(track.get("composite_mode")), _gain(track.get("composite_level"))] if "composite_mode" in track else None}


def _project(first):
    """Path, rate, frame size and length of the project (what repair needs to re-time an edit); a missing value is left out. The path tells
    two projects apart: a token only names one open session."""
    video = first.get("video") if isinstance(first.get("video"), dict) else {}
    project = {"path": _name(first.get("path")), "rate": _rate(video.get("fps")), "width": video.get("width"), "height": video.get("height"),
               "duration": _ratio(first.get("duration"))}
    return {key: value for key, value in project.items() if value is not None}


def _rate(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        rate = clocks.rate(value)
        return f"{rate.numerator}/{rate.denominator}"      # as the schema writes a rate: 30/1, never 30
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _capabilities(snap):
    """Which dimensions the reads prove. A dimension with a missing field says so; it is never reported as unchanged."""
    rows, found = snap["rows"], {}

    def check(dim, ok, reason):
        found[dim] = "proven" if ok else f"unverified: {reason}"
    check("timing", True, "")
    check("sources", all(r["offset"] is not None for r in rows if r["path"] is not None), "source offset missing")
    check("tracks", all(t["mute"] is not None for t in snap["tracks"]), "track mute not reported")
    check("gain", all(r["gain"] is not None and r["mute"] is not None for r in rows if r["type"] == "audio")
          and all(t["volume"] is not None and t["envelope"] is not None for t in snap["tracks"] if t["type"] == "audio"),
          "event gain or mute, or track volume and envelope, not reported")
    check("fades", all(r["fade_in"] is not None and r["fade_out"] is not None for r in rows), "fade curves not reported")
    lut_chains = [r["effects"] or [] for r in rows] + [t["effects"] or [] for t in snap["tracks"]]
    check("effects", all(r["effects"] is not None and all(e["fingerprint"] is not None for e in r["effects"]) for r in rows)
          and all(r["generator"] is None or r["generator"][2] is not None for r in rows)
          and all(t["effects"] is not None for t in snap["tracks"]) and all(t["composite"] is not None for t in snap["tracks"] if t["type"] == "video")
          and all(e["lut"] != "unreadable" for chain in lut_chains for e in chain),
          "effect chain, fingerprints or track compositing not reported (or over 64 effects), or a LUT file could not be read")
    check("animation", all(r["keys"] is not None and r["velocity"] is not None for r in rows)
          and all(t["motion"] is not None for t in snap["tracks"] if t["type"] == "video"),
          "keyframes or speed ramps not reported (or over 500 per event)")
    check("groups", snap["reads"] == 1 and all(r["group"] is not None for r in rows),
          "group numbers are per reply and the read used several replies" if snap["reads"] > 1 else "group numbers not reported")
    check("locks", all(r["locked"] is not None for r in rows), "lock state not reported")
    check("markers", snap["markers_read"], "markers not reported by the connector")
    check("picture", False, "not measured: compare with media on snapshots that hold a render")
    check("sound", False, "not measured: compare with media on snapshots that hold a render")
    unverified = [f"{dim}: {why[len('unverified: '):]}" for dim, why in found.items() if why != "proven"]
    if any(r["effects"] or r["generator"] for r in rows):
        unverified.append("effects: plug-in internal settings are not readable; effects are compared by fingerprint only")
    return found, unverified


def snapshot_from_reads(reads, *, label=None, render=None, plan=None, execution=None, key=None):
    """A normalized snapshot from project reads (no storage): {key, token, revision, rows, tracks, markers, capabilities, unverified, digest,
    pages (row lists), render, plan, execution}. Rows are events, tracks and markers, in that order of kind."""
    snap = _read(reads)
    capabilities, unverified = _capabilities(snap)
    body = snap["tracks"] + snap["markers"] + snap["rows"]
    snap.update(key=key or new_id(), label=label, render=render, plan=plan, execution=execution, capabilities=capabilities,
                unverified=unverified, digest=digest(body), pages=_pages(body))
    return snap


def _pages(body):
    """Rows cut into pages by count and by JSON size, so each stored page stays under the workspace's document limit."""
    pages, current, size = [], [], 0
    for row in body:
        cost = len(json.dumps(row, sort_keys=True, separators=(",", ":")))
        if current and (size + cost > PAGE_BYTES or len(current) >= PAGE_ROWS):
            pages.append(current)
            current, size = [], 0
        current.append(row)
        size += cost
    return pages + [current] if current or not pages else pages


def _split(body):
    """Tracks, markers and events from the stored rows of one snapshot."""
    tracks = [r for r in body if r.get("kind") == "track"]
    markers = [r for r in body if r.get("kind") == "marker"]
    rows = [r for r in body if r.get("kind") == "event"]
    return tracks, markers, rows


def _reads(call):
    """Every page of get_project at one project state, read with the detail fields; the state is checked on every page."""
    pages, offset, token, revision = [], 0, None, None
    while True:
        arguments = {"detail": True, "offset": offset, "limit": READ_LIMIT}
        if token:
            arguments.update({"project_token": token, "expected_revision": revision})
        receipt = call.bridge.call("vegas_get_project", arguments)
        if receipt.get("state") not in ("completed", "failed"):
            receipt = call.bridge.wait(receipt["job_id"], READ_WAIT, 0.05)
        if receipt.get("state") != "completed" or not isinstance(receipt.get("result"), dict):
            raise ToolError(f"VEGAS did not return the project ({receipt.get('state')}): {receipt.get('error', 'no detail')}. Nothing was stored.")
        reply = receipt["result"]
        if reply.get("tracks_truncated") is True:
            raise ToolError("VEGAS cut the track list of the project reply: a snapshot would miss tracks. Nothing was stored.")
        if token is None:
            token, revision = reply.get("project_token"), reply.get("revision")
        pages.append(reply)
        if len(pages) > MAX_READS:
            raise ToolError(f"The project has more than {MAX_READS} pages of events: capture a smaller project or filter by track.")
        offset = reply.get("next_offset")
        if offset is None:
            if reply.get("truncated") is True:
                raise ToolError("VEGAS reported more events without a next_offset: a snapshot would be incomplete. Nothing was stored.")
            _complete(pages)
            return pages
        if not isinstance(offset, int) or offset <= 0:
            raise ToolError("vegas_get_project returned an invalid next_offset: read the project again.")


def _complete(pages):
    """Every event the project reports was read: the events on the pages add up to matched_events (when the connector gives it)."""
    matched = pages[0].get("matched_events")
    returned = [p.get("returned_events") for p in pages]
    if isinstance(matched, int) and all(isinstance(r, int) for r in returned) and sum(returned) != matched:
        raise ToolError(f"The pages hold {sum(returned)} events but the project reports {matched}: a snapshot would be incomplete. Nothing was stored.")


def _render(path):
    """Identity of a render file, with its content hash (a stale link is found by comparing it again)."""
    found = identity(path)
    return {**found, "sha256": media.file_sha256(path), "kind": "render"}


def render_state(render):
    """current, stale or missing: a file replaced at the same path after capture is stale even when its name is unchanged."""
    if render is None:
        return "none"
    path = Path(render["path"])
    if not path.is_file():
        return "missing"
    now = identity(path)
    if now["bytes"] != render["bytes"] or now["modified_ns"] != render["modified_ns"] or media.file_sha256(path) != render["sha256"]:
        return "stale"
    return "current"


def body_of(snap, pages):
    """The stored snapshot document (its rows live in the pages)."""
    return {"key": snap["key"], **({"label": snap["label"]} if snap["label"] else {}),
            "project": {"token": snap["token"], "revision": snap["revision"], **snap["project"]},
            "tracks": [{"index": t["index"], "type": t["type"], "name": t["name"] or ""} for t in snap["tracks"]],
            "counts": {"events": len(snap["rows"]), "tracks": len(snap["tracks"]), "pages": len(pages), "markers": len(snap["markers"]),
                       "effects": sum(len(r["effects"] or []) for r in snap["rows"])},
            "digest": snap["digest"], "pages": pages, "capabilities": snap["capabilities"], "unverified": snap["unverified"],
            **({"render": snap["render"]} if snap["render"] else {}), **({"plan": snap["plan"]} if snap["plan"] else {}),
            **({"execution": snap["execution"]} if snap["execution"] else {})}


def load(call, snapshot_id):
    """A stored snapshot as a normalized snapshot; refused when a page is missing, foreign or changed (digest)."""
    document, _info = call.document(snapshot_id, "snapshot")
    rows = []
    for number, page_id in enumerate(document["pages"], 1):
        page, _page_info = call.document(page_id, "snapshot_page")
        if page["key"] != document["key"] or page["page"] != number:
            raise ToolError(f"{page_id} is not page {number} of snapshot {snapshot_id}; the snapshot cannot be used.")
        rows.extend(page["rows"])
    tracks, markers, events = _split(rows)
    if digest(rows) != document["digest"]:
        raise ToolError(f"The pages of {snapshot_id} do not match its digest; the snapshot cannot be used.")
    return {"id": snapshot_id, "key": document["key"], "label": document.get("label"), "token": document["project"]["token"],
            "revision": document["project"]["revision"], "project": document["project"], "rows": events, "tracks": tracks, "markers": markers,
            "capabilities": document["capabilities"], "unverified": document["unverified"], "digest": document["digest"],
            "render": document.get("render")}


# ---- matching ---------------------------------------------------------------------------------------------------------------

def _group(before, after, how, confidence, ambiguous=False):
    return {"before": before, "after": after, "how": how, "confidence": confidence, "ambiguous": ambiguous}


def _signature(row):
    return (row["path"], row["type"], row["offset"])


def _around(rows):
    """Each row's neighbours on its own track, as signatures (a repeated clip is told apart by where it sits)."""
    tracks = {}
    for row in rows:
        tracks.setdefault(row["track"], []).append(row)
    around = {}
    for items in tracks.values():
        for index, row in enumerate(items):
            around[row["id"]] = (_signature(items[index - 1]) if index else None, _signature(items[index + 1]) if index + 1 < len(items) else None)
    return around


def _offset(row):
    return row["offset"]


def _index(rows, used):
    """Unmatched rows with a source offset, by (path, type), each list in offset order: the candidates a split or a merge tiles."""
    index = {}
    for row in rows:
        if row["id"] not in used and row["path"] is not None and row["offset"] is not None:
            index.setdefault((row["path"], row["type"]), []).append(row)
    for items in index.values():
        items.sort(key=lambda r: (r["offset"], r["id"]))
    return index


def _cover(target, items, used, minimum=2):
    """Unmatched candidates (offset-ordered) that tile the target's source range in order (a split or a merge), or None.
    A bisect finds the first candidate near the start, so each row costs its own chain, not a scan of every event."""
    if target["offset"] is None:
        return None
    start, end, chain, at = target["offset"], _source_end(target), [], None
    for row in items[bisect.bisect_left(items, start - TOL, key=_offset):]:
        if row["id"] in used:
            continue
        reach = start if at is None else at
        if row["offset"] > reach + TOL:   # offsets only grow along the list, so no later candidate can tile
            break
        if abs(row["offset"] - reach) <= TOL:
            chain.append(row)
            at = _source_end(row)
            if at >= end - TOL:
                return chain if len(chain) >= minimum else None
    return None


def _roles(tracks):
    """Each track's role: its type and its order among the tracks of that type (what a reopened copy keeps), with its name beside it."""
    roles, count = {}, Counter()
    for track in sorted(tracks, key=lambda t: t["index"]):
        count[track["type"]] += 1
        roles[track["index"]] = ("order", track["type"], count[track["type"]]), track.get("name")
    return roles


def _match(before, after, same_project, tracks_b=(), tracks_a=()):
    """Groups of events. Same project: by event_id. Across a reopen: by path, type and source offset, then by neighbours; splits and
    merges tile one source range. Track role breaks a tie last, and only between otherwise equal events: it is never required, and two
    names that differ refuse the pair. Whatever stays ambiguous is reported, never matched."""
    if same_project:
        return _same_project(before, after)
    groups, used_b, used_a = [], set(), set()
    roles_b, roles_a = _roles(tracks_b), _roles(tracks_a)
    before = [{**row, "role": roles_b.get(row["track"], (None, None))} for row in before]
    after = [{**row, "role": roles_a.get(row["track"], (None, None))} for row in after]
    around_b, around_a = _around(before), _around(after)
    # Exact source range first, then tiling (splits and merges), then neighbours, then the clip's path and source start alone (a trim).
    # (key, confidence, tie): a tie pass runs last and only pairs events that the passes above left equal; a role of None is no key
    passes = (
        (lambda row, around: (_signature(row), _source_end(row) if row["offset"] is not None else None), "high", False),
        (None, "medium", False),
        (lambda row, around: (_signature(row), around[row["id"]]), "medium", False),
        (lambda row, around: _signature(row), "medium", False),
        (lambda row, around: (_signature(row), row["role"][0]) if row["role"][0] else None, "medium", True),
    )
    for key, confidence, tie in passes:
        if key is None:
            _tile(before, after, groups, used_b, used_a)
            continue
        pool_b, pool_a = {}, {}
        for row in before:
            if row["id"] not in used_b and key(row, around_b) is not None:
                pool_b.setdefault(key(row, around_b), []).append(row)
        for row in after:
            if row["id"] not in used_a and key(row, around_a) is not None:
                pool_a.setdefault(key(row, around_a), []).append(row)
        for signature, rows_b in pool_b.items():
            rows_a = pool_a.get(signature, [])
            if len(rows_b) == 1 and len(rows_a) == 1:
                names = rows_b[0]["role"][1], rows_a[0]["role"][1]
                if tie and all(names) and names[0] != names[1]:   # two named tracks that differ: not the same track
                    continue
                groups.append(_group([rows_b[0]["id"]], [rows_a[0]["id"]], "content", confidence))
                used_b.add(rows_b[0]["id"])
                used_a.add(rows_a[0]["id"])
    # An unmatched row whose identity another unmatched row shares (on either side) cannot be told apart from it.
    rest_b = [row for row in before if row["id"] not in used_b]
    rest_a = [row for row in after if row["id"] not in used_a]
    count_b, count_a = Counter(_signature(r) for r in rest_b), Counter(_signature(r) for r in rest_a)
    ambiguous = {("before", r["id"]) for r in rest_b if count_b[_signature(r)] > 1 or count_a[_signature(r)]}
    ambiguous |= {("after", r["id"]) for r in rest_a if count_a[_signature(r)] > 1 or count_b[_signature(r)]}
    return groups, ambiguous


def _tile(before, after, groups, used_b, used_a):
    """Splits (one before event tiled by several after events) and merges (several before events tiling one after event), same path."""
    later = _index(after, used_a)
    for row in before:
        if row["path"] is None or row["id"] in used_b or row["offset"] is None:
            continue
        chain = _cover(row, later.get((row["path"], row["type"]), []), used_a)
        if chain:
            groups.append(_group([row["id"]], [a["id"] for a in chain], "split", "medium"))
            used_b.add(row["id"])
            used_a.update(a["id"] for a in chain)
    earlier = _index(before, used_b)
    for row in after:
        if row["path"] is None or row["id"] in used_a or row["offset"] is None:
            continue
        chain = _cover(row, earlier.get((row["path"], row["type"]), []), used_b)
        if chain:
            groups.append(_group([b["id"] for b in chain], [row["id"]], "merged", "medium"))
            used_a.add(row["id"])
            used_b.update(b["id"] for b in chain)


def _same_project(before, after):
    """Same project: ids are stable. The connector keeps the left part's id when it splits or merges an event, so that pair covers less
    (a split) or more (a merge) source than its other side: the rest of the range is tiled by unmatched rows of the same path."""
    rb, ra = {row["id"]: row for row in before}, {row["id"]: row for row in after}
    matched = set(rb) & set(ra)
    later, earlier = _index(after, matched), _index(before, matched)
    groups, used_b, used_a = [], set(), set()
    for b in before:
        if b["id"] not in matched:
            continue
        a = ra[b["id"]]
        group = _group([b["id"]], [a["id"]], "event_id", "high")
        if b["path"] is not None and b["path"] == a["path"] and b["offset"] is not None and a["offset"] is not None:
            b_end, a_end = _source_end(b), _source_end(a)
            if a_end < b_end - TOL:
                tail = {"offset": a_end, "rate": 1, "duration": b_end - a_end}
                chain = _cover(tail, later.get((b["path"], b["type"]), []), used_a, minimum=1)
                if chain:
                    group = _group([b["id"]], [a["id"]] + [r["id"] for r in chain], "split", "medium")
                    used_a.update(r["id"] for r in chain)
            elif b_end < a_end - TOL:
                tail = {"offset": b_end, "rate": 1, "duration": a_end - b_end}
                chain = _cover(tail, earlier.get((b["path"], b["type"]), []), used_b, minimum=1)
                if chain:
                    group = _group([b["id"]] + [r["id"] for r in chain], [a["id"]], "merged", "medium")
                    used_b.update(r["id"] for r in chain)
        groups.append(group)
        used_b.add(b["id"])
        used_a.add(a["id"])
    _tile(before, after, groups, used_b, used_a)   # events with new ids (a split or merge in a reopened copy) as before
    return groups, set()


# ---- alignment --------------------------------------------------------------------------------------------------------------

def _fit(delta, tracks, start_a, start_b, rows_a, rows_b, trims):
    """Whether material before a shift on these tracks (None: every track) explains it: inserted minus removed, with or without
    the trims before it. Each rounded time may be one tick off. Returns the material that fits, or None."""
    inside = (lambda track: True) if tracks is None else (lambda track: track in tracks)
    inserted = [r for r in rows_a if r["start"] < start_a and inside(r["track"])]
    removed = [r for r in rows_b if r["start"] < start_b and inside(r["track"])]
    trimmed = [(ident, change) for at, change, ident, track in trims if at < start_b and change and inside(track)]
    base = sum(r["duration"] for r in inserted) - sum(r["duration"] for r in removed)
    slack = 1 + len(inserted) + len(removed)
    if abs(delta - base) <= slack:
        return {"inserted": inserted, "removed": removed, "trimmed": []}
    if abs(delta - base - sum(change for _ident, change in trimmed)) <= slack + len(trimmed):
        return {"inserted": inserted, "removed": removed, "trimmed": [ident for ident, _change in trimmed]}
    return None


def _merge(fits):
    """The material of several per-track fits, each row once, in timeline order."""
    out = {"inserted": {}, "removed": {}, "trimmed": []}
    for fit in fits:
        for name in ("inserted", "removed"):
            out[name].update((r["id"], r) for r in fit[name])
        out["trimmed"] += fit["trimmed"]
    return {"inserted": sorted(out["inserted"].values(), key=lambda r: (r["start"], r["id"])),
            "removed": sorted(out["removed"].values(), key=lambda r: (r["start"], r["id"])), "trimmed": out["trimmed"]}


def _spans(singles, before, after, rows_b, rows_a):
    """Runs of matched events that share one offset. Each run has a cause: a ripple (inserted or removed material before it, and any trims
    that closed the gap) or an unexplained shift. A retimed event always ends a run."""
    rb = {r["id"]: r for r in before}
    ra = {r["id"]: r for r in after}
    runs = {}   # order is kept inside one track only: events on different tracks interleave in time without meaning
    for group in sorted(singles, key=lambda g: (rb[g["before"][0]]["start"], g["before"][0])):
        b, a = rb[group["before"][0]], ra[group["after"][0]]
        delta, retimed = a["start"] - b["start"], _differs(b["rate"], a["rate"]) or _differs(b["velocity"], a["velocity"])
        track_runs = runs.setdefault(b["track"], [])
        if track_runs and not retimed and not track_runs[-1]["retimed"] and abs(track_runs[-1]["delta"] - delta) <= TOL:   # NTSC: one tick either way
            track_runs[-1]["groups"].append(group)
        else:
            track_runs.append({"from": b["start"], "delta": delta, "retimed": retimed, "groups": [group]})
    # Runs of one offset that overlap in time on different tracks are one cause (one ripple over those tracks).
    spans = []
    for run in sorted((run for track_runs in runs.values() for run in track_runs), key=lambda s: (s["from"], s["delta"])):
        run["to"] = max(rb[i]["start"] + rb[i]["duration"] for g in run["groups"] for i in g["before"])
        host = next((s for s in spans if not run["retimed"] and not s["retimed"] and abs(s["delta"] - run["delta"]) <= TOL
                     and run["from"] < s["to"]), None)
        if host:
            host["groups"] += run["groups"]
            host["to"] = max(host["to"], run["to"])
        else:
            spans.append(run)
    trims = [(rb[g["before"][0]]["start"], ra[g["after"][0]]["duration"] - rb[g["before"][0]]["duration"], g["before"][0], rb[g["before"][0]]["track"])
             for g in singles if ra[g["after"][0]]["duration"] != rb[g["before"][0]]["duration"]]
    previous_b = previous_a = None
    for span in spans:
        start_b, start_a = span["from"], span["from"] + span["delta"]
        span["to"] = max(rb[i]["start"] + rb[i]["duration"] for g in span["groups"] for i in g["before"])
        cause = None
        if span["delta"]:
            # Each track of the span must be explained by its own material; failing that, one ripple over every track; else a shift.
            members = sorted({rb[i]["track"] for g in span["groups"] for i in g["before"]})
            fits = [_fit(span["delta"], {track}, start_a, start_b, rows_a, rows_b, trims) for track in members]
            scope, fit = members, (_merge(fits) if all(fits) else None)
            if fit is None:
                scope, fit = "all", _fit(span["delta"], None, start_a, start_b, rows_a, rows_b, trims)
            if fit is None:
                cause = {"kind": "shift", "inserted": [], "removed": [], "trimmed": [], "scope": members}
            else:
                cause = {"kind": "ripple", "inserted": [r["id"] for r in fit["inserted"] if previous_a is None or r["start"] >= previous_a],
                         "removed": [r["id"] for r in fit["removed"] if previous_b is None or r["start"] >= previous_b],
                         "trimmed": fit["trimmed"], "scope": scope}
        span["cause"] = cause
        previous_b, previous_a = start_b, start_a
    return spans


# ---- diff -------------------------------------------------------------------------------------------------------------------

def _moved(singles, rb, ra):
    """Matched events whose order changed on their own track (order across tracks means nothing here)."""
    tracks = {}
    for group in singles:
        tracks.setdefault(rb[group["before"][0]]["track"], []).append(group)
    return set().union(*(_ordered_out(items, rb, ra) for items in tracks.values())) if tracks else set()


def _ordered_out(singles, rb, ra):
    """Matched events whose order changed: all but the longest run whose new starts never go back (a reordering is a
    move). Equal starts keep their order, so they are not a reordering."""
    ordered = sorted(singles, key=lambda g: (rb[g["before"][0]]["start"], g["before"][0]))
    starts = [ra[g["after"][0]]["start"] for g in ordered]
    tail_keys, tail_index, parent = [], [], [-1] * len(starts)
    for index, start in enumerate(starts):
        at = bisect.bisect_right(tail_keys, start)
        parent[index] = tail_index[at - 1] if at else -1
        if at == len(tail_keys):
            tail_keys.append(start)
            tail_index.append(index)
        else:
            tail_keys[at], tail_index[at] = start, index
    kept, at = set(), tail_index[-1] if tail_index else -1
    while at != -1:
        kept.add(at)
        at = parent[at]
    return {ordered[index]["before"][0] for index in range(len(ordered)) if index not in kept}


def _change(kind, events, tracks, before_at, after_at, detail, confidence="high", proof=None):
    return {"kind": kind, "events": sorted(events), "tracks": sorted(set(tracks)), "before": before_at, "after": after_at, "detail": detail,
            "confidence": confidence, "dimension": DIMENSION[kind], "proof": proof or {}}


def _at(row):
    return None if row is None else {"start": _text(row["start"]), "track": row["track"]}


def _pair(b, a, rows_a, unknown):
    """The differences of one matched event (not its shift: a span explains that)."""
    out = []
    span_b, span_a = {"start": _text(b["start"]), "track": b["track"]}, {"start": _text(a["start"]), "track": a["track"]}
    proof = {"before": {"path": b["path"], "offset": _text(b["offset"]), "duration": _text(b["duration"]), "rate": b["rate"]},
             "after": {"path": a["path"], "offset": _text(a["offset"]), "duration": _text(a["duration"]), "rate": a["rate"]}}

    def add(kind, detail):
        out.append(_change(kind, [b["id"]], [b["track"], a["track"]], span_b, span_a, detail, proof=proof))
    if b["track"] != a["track"]:
        add("moved", {"from_track": b["track"], "to_track": a["track"]})
    if b["path"] != a["path"] and b["path"] is not None and a["path"] is not None:
        add("replaced", {"from": b["path"], "to": a["path"]})
    if (b["offset"], b["duration"]) != (a["offset"], a["duration"]):
        add("trimmed", {"offset_ticks": a["offset"] - b["offset"], "duration_ticks": a["duration"] - b["duration"]})
    if _differs(b["rate"], a["rate"]):
        add("retimed", {"from": b["rate"], "to": a["rate"]})
    if b["mute"] is not None and a["mute"] is not None and b["mute"] != a["mute"]:
        add("mute", {"from": b["mute"], "to": a["mute"]})
    if b["gain"] is not None and a["gain"] is not None and abs(b["gain"] - a["gain"]) > GAIN_TOLERANCE_DB:
        add("gain", {"from_db": b["gain"], "to_db": a["gain"]})
    if b["normalize"] is not None and a["normalize"] is not None and b["normalize"] != a["normalize"]:
        add("gain", {"normalize": [b["normalize"], a["normalize"]]})
    if b["resample"] is not None and a["resample"] is not None and b["resample"] != a["resample"]:
        add("effect", {"resample": [b["resample"], a["resample"]]})
    for side in ("fade_in", "fade_out"):
        if b[side] is not None and a[side] is not None and b[side] != a[side]:
            overlapped = any(o["track"] == a["track"] and o["id"] != a["id"] and o["start"] < a["start"] + a["duration"] and a["start"] < o["start"] + o["duration"]
                             for o in rows_a)
            add("transition" if overlapped else "fade", {"side": side[5:], "from": b[side], "to": a[side]})
    if b["locked"] is not None and a["locked"] is not None and b["locked"] != a["locked"]:
        add("lock", {"from": b["locked"], "to": a["locked"]})
    if _differs(b["keys"], a["keys"]):
        index = next((i for i, (x, y) in enumerate(zip(b["keys"], a["keys"])) if x != y), min(len(b["keys"]), len(a["keys"])))
        add("envelope" if a["type"] == "audio" else "animation", {"keys": [len(b["keys"]), len(a["keys"])], "first_difference": index})
    if _differs(b["velocity"], a["velocity"]):
        add("retimed", {"velocity_points": [len(b["velocity"]), len(a["velocity"])]})
    if _differs(b["transition"], a["transition"]):
        add("transition", {"from": b["transition"], "to": a["transition"]})
    if (b["generator"] or a["generator"]) and (b["generator"] or [None])[0] != (a["generator"] or [None])[0]:
        add("replaced", {"generator": [b["generator"], a["generator"]]})
    elif b["generator"]:
        # The text, place and look of a title live in its generator: only the fingerprint shows that one of them changed.
        plugin, prints = a["generator"][0], [(row["generator"][2:] or [None])[0] for row in (b, a)]
        if None in prints:
            unknown.append({"event": b["id"], "dimension": "effects"})
        if None not in prints and prints[0] != prints[1]:
            add("effect", {"generator": plugin, "parameters_fingerprint": prints})
        elif b["generator"][1] != a["generator"][1]:
            add("effect", {"generator": plugin, "preset": [b["generator"][1], a["generator"][1]]})
    if b["effects"] is not None and a["effects"] is not None:
        for kind, detail in _effect_changes(b["effects"], a["effects"]):
            add(kind, detail)
    unreadable = any(e["lut"] == "unreadable" for e in (b["effects"] or []) + (a["effects"] or []))
    if b["effects"] is None or a["effects"] is None or unreadable:
        unknown.append({"event": b["id"], "dimension": "effects"})
    bake_b, bake_a = b.get("bake"), a.get("bake")
    if isinstance(bake_b, dict) and isinstance(bake_a, dict):   # a baked clip's chain (LUTs by content) is its effect evidence
        if bake_b != bake_a:
            add("effect", {"bake": {name: [bake_b[name], bake_a[name]] for name in ("key", "frames", "chain_sha256") if bake_b[name] != bake_a[name]}})
    elif bake_b != bake_a or bake_b == "unreadable":   # a receipt on one side only: the evidence came or went, so nothing is proven
        unknown.append({"event": b["id"], "dimension": "effects"})
    return out


def _effect_changes(before, after):
    """(kind, detail) for each difference of two effect chains: order and plug-ins, presets, bypass, parameters (fingerprint) and LUT contents."""
    out = []
    if [e["plugin"] for e in before] != [e["plugin"] for e in after]:
        out.append(("effect", {"chain": [[e["plugin"] for e in before], [e["plugin"] for e in after]]}))
    for x, y in zip(before, after):
        if _differs(x["preset"], y["preset"]):
            out.append(("effect", {"plugin": y["plugin"], "preset": [x["preset"], y["preset"]]}))
        if _differs(x["bypass"], y["bypass"]):
            out.append(("effect", {"plugin": y["plugin"], "bypass": [x["bypass"], y["bypass"]]}))
        if x["fingerprint"] and y["fingerprint"] and x["fingerprint"] != y["fingerprint"]:
            out.append(("effect", {"plugin": y["plugin"], "parameters_fingerprint": [x["fingerprint"], y["fingerprint"]]}))
        if x["lut"] != y["lut"] and (x["lut"] or y["lut"]) and "unreadable" not in (x["lut"], y["lut"]):   # an unread file is no evidence of change
            out.append(("lut", {"plugin": y["plugin"], "sha256": [x["lut"], y["lut"]]}))
    return out


def _partners(rows):
    members = {}
    for row in rows:
        if row["group"]:
            members.setdefault(row["group"], set()).add(row["id"])
    return {row["id"]: members.get(row["group"], set()) - {row["id"]} if row["group"] else set() for row in rows}


def _markers(before, after, spans):
    """Markers paired by label in time order; a marker moved with its span is explained, others are moved or added or removed."""
    out = []
    by_b, by_a = {}, {}
    for marker in before:
        by_b.setdefault((marker["kind"], marker["label"]), []).append(marker)
    for marker in after:
        by_a.setdefault((marker["kind"], marker["label"]), []).append(marker)
    for kind, label in sorted(set(by_b) | set(by_a)):
        mb = sorted(by_b.get((kind, label), []), key=lambda m: (m["time"], m["duration"] or 0))
        ma = sorted(by_a.get((kind, label), []), key=lambda m: (m["time"], m["duration"] or 0))
        for index in range(max(len(mb), len(ma))):
            b = mb[index] if index < len(mb) else None
            a = ma[index] if index < len(ma) else None
            if b and a:
                shift = a["time"] - b["time"]
                span = next((s for s in spans if s["from"] <= b["time"] < s["to"]), None)
                if shift != (span["delta"] if span else 0):
                    out.append(_change("marker", [], [], {"start": _text(b["time"])}, {"start": _text(a["time"])},
                                       {"label": label, "kind": kind, "change": "moved", "shift_ticks": shift}))
                if _differs(b["duration"], a["duration"]):
                    out.append(_change("marker", [], [], {"start": _text(b["time"])}, {"start": _text(a["time"])},
                                       {"label": label, "kind": kind, "change": "resized", "duration_ticks": a["duration"] - b["duration"]}))
            else:
                out.append(_change("marker", [], [], _at(None) if b is None else {"start": _text(b["time"])},
                                   None if a is None else {"start": _text(a["time"])}, {"label": label, "kind": kind, "change": "removed" if b else "added"}))
    return out


def _tracks(before, after, same_project):
    """Track changes: mute, volume, envelope, adjustment; added or removed tracks."""
    if same_project:
        pairs = [(t, next((u for u in after if u["index"] == t["index"]), None)) for t in before]
        extra = [u for u in after if u["index"] not in {t["index"] for t in before}]
    else:
        def role(track, ordinal):
            return (track["type"], track["name"] or "", ordinal)
        ordered_b = {}
        ordered_a = {}
        for t in before:
            ordered_b[role(t, sum(1 for x in before[:before.index(t)] if (x["type"], x["name"]) == (t["type"], t["name"])))] = t
        for u in after:
            ordered_a[role(u, sum(1 for x in after[:after.index(u)] if (x["type"], x["name"]) == (u["type"], u["name"])))] = u
        pairs = [(ordered_b[k], ordered_a.get(k)) for k in ordered_b]
        extra = [ordered_a[k] for k in ordered_a if k not in ordered_b]
    out = []
    for b, a in pairs:
        if a is None:
            out.append(_change("removed", [], [b["index"]], {"track": b["index"], "type": b["type"]}, None, {"track": b["index"], "type": b["type"]}))
            continue
        if b["mute"] is not None and a["mute"] is not None and b["mute"] != a["mute"]:
            out.append(_change("mute", [], [b["index"], a["index"]], {"track": b["index"]}, {"track": a["index"]}, {"from": b["mute"], "to": a["mute"]}))
        if b["volume"] is not None and a["volume"] is not None and abs(b["volume"] - a["volume"]) > GAIN_TOLERANCE_DB:
            out.append(_change("gain", [], [b["index"], a["index"]], {"track": b["index"]}, {"track": a["index"]}, {"from_db": b["volume"], "to_db": a["volume"]}))
        if b["envelope"] is not None and a["envelope"] is not None and b["envelope"] != a["envelope"]:
            out.append(_change("envelope", [], [b["index"], a["index"]], {"track": b["index"]}, {"track": a["index"]},
                               {"points": [len(b["envelope"]), len(a["envelope"])]}))
        where = ({"track": b["index"]}, {"track": a["index"]})
        if _differs(b["adjustment"], a["adjustment"]):
            out.append(_change("effect", [], [b["index"], a["index"]], *where, {"adjustment": [b["adjustment"], a["adjustment"]]}))
        if b["effects"] is not None and a["effects"] is not None:
            out += [_change(kind, [], [b["index"], a["index"]], *where, detail) for kind, detail in _effect_changes(b["effects"], a["effects"])]
        if _differs(b["motion"], a["motion"]):
            out.append(_change("animation", [], [b["index"], a["index"]], *where, {"track_motion": [len(b["motion"]), len(a["motion"])]}))
        if _differs(b["composite"], a["composite"]):
            out.append(_change("effect", [], [b["index"], a["index"]], *where, {"composite": [b["composite"], a["composite"]]}))
    for a in extra:
        out.append(_change("added", [], [a["index"]], None, {"track": a["index"], "type": a["type"]}, {"track": a["index"], "type": a["type"]}))
    return out


def _report(before, after, intended=None, plan_events=(), notes=(), with_media=False):
    """The whole comparison: changes with their status, counts, alignment, coverage, unchanged runs and the verdict."""
    same = before["token"] == after["token"]
    rb, ra = {r["id"]: r for r in before["rows"]}, {r["id"]: r for r in after["rows"]}
    groups, ambiguous = _match(before["rows"], after["rows"], same, before["tracks"], after["tracks"])
    used_b = {i for g in groups for i in g["before"]}
    used_a = {i for g in groups for i in g["after"]}
    rows_b = [r for r in before["rows"] if r["id"] not in used_b]
    rows_a = [r for r in after["rows"] if r["id"] not in used_a]
    singles = [g for g in groups if len(g["before"]) == 1 and len(g["after"]) == 1]
    moved = _moved(singles, rb, ra)
    spans = _spans([g for g in singles if g["before"][0] not in moved], before["rows"], after["rows"],
                   rows_b + [rb[i] for i in sorted(moved)], rows_a + [ra[g["after"][0]] for g in singles if g["before"][0] in moved])
    unknown, notes = [], list(notes)
    changes = []
    for span in spans:
        cause = span["cause"]
        if cause:
            members = [i for g in span["groups"] for i in g["before"]]
            changes.append(_change(cause["kind"], members, [rb[i]["track"] for i in members],
                                   {"start": _text(span["from"])}, {"start": _text(span["from"] + span["delta"])},
                                   {"delta_seconds": _seconds(span["delta"]), "delta_ticks": span["delta"], "inserted": cause["inserted"],
                                    "removed": cause["removed"], "trimmed": cause["trimmed"], "events": len(members), "scope": cause["scope"]},
                                   confidence="high" if cause["kind"] == "ripple" else "medium"))
    for g in groups:
        if len(g["before"]) == 1 and len(g["after"]) == 1 and g["before"][0] in rb:
            b, a = rb[g["before"][0]], ra[g["after"][0]]
            if g["before"][0] in moved:
                changes.append(_change("moved", [b["id"]], [b["track"], a["track"]], _at(b), _at(a),
                                       {"from_start": _text(b["start"]), "to_start": _text(a["start"]), "order": True}, confidence=g["confidence"]))
            for change in _pair(b, a, after["rows"], unknown):
                change["confidence"] = g["confidence"]
                changes.append(change)
        elif len(g["before"]) == 1:
            changes.append(_change("split", g["before"] + g["after"], [rb[g["before"][0]]["track"]], _at(rb[g["before"][0]]),
                                   {"track": ra[g["after"][0]]["track"], "start": _text(ra[g["after"][0]]["start"])},
                                   {"into": g["after"]}, confidence=g["confidence"]))
        else:
            changes.append(_change("merged", g["before"] + g["after"], [ra[g["after"][0]]["track"]], _at(rb[g["before"][0]]),
                                   _at(ra[g["after"][0]]), {"from": g["before"]}, confidence=g["confidence"]))
    partners_b, partners_a = _partners(before["rows"]), _partners(after["rows"])
    to_after = {g["before"][0]: g["after"][0] for g in singles}
    from_after = {a_id: b_id for b_id, a_id in to_after.items()}
    for g in singles:
        b_id, a_id = g["before"][0], g["after"][0]
        # A partner that did not match on either side changes the group too, so a dropped partner and an added one read the same in both directions
        expected = {to_after.get(p, f"unmatched:{p}") for p in partners_b[b_id]}
        unmatched = bool(partners_b[b_id] - set(to_after)) or bool(partners_a[a_id] - set(from_after))
        if expected != partners_a[a_id]:
            changes.append(_change("group", [b_id, a_id], [rb[b_id]["track"], ra[a_id]["track"]], _at(rb[b_id]), _at(ra[a_id]),
                                   {"before": sorted(partners_b[b_id]), "after": sorted(partners_a[a_id])},
                                   confidence="medium" if unmatched else "high"))
    for row in rows_b:
        changes.append(_change("removed", [row["id"]], [row["track"]], _at(row), None, {"path": row["path"], "duration": _text(row["duration"])},
                               confidence="low" if ("before", row["id"]) in ambiguous else "high"))
    for row in rows_a:
        changes.append(_change("added", [row["id"]], [row["track"]], None, _at(row), {"path": row["path"], "duration": _text(row["duration"])},
                               confidence="low" if ("after", row["id"]) in ambiguous else "high"))
    changes += _tracks(before["tracks"], after["tracks"], same)
    changes += _markers(before["markers"], after["markers"], spans)
    cause_of = {}
    for span in spans:
        if span["cause"] and span["cause"]["kind"] == "ripple":
            for g in span["groups"]:
                cause_of[g["before"][0]] = span["delta"]
    for change in changes:
        if change["kind"] == "trimmed" and change["events"] and change["events"][0] in cause_of:
            change["detail"]["within_ripple"] = True
    measures, measured_note = [], None
    if with_media:
        extra, measures, measured_note = measure(before, after, spans)
        changes += extra
        if measured_note:
            notes.append(measured_note)
    _number(changes)
    statements = _statements(intended, plan_events, notes)
    counts = {"changes": len(changes), "expected": 0, "unexpected": 0, "unresolved": 0, "missing": 0}
    satisfied = set()
    blocked = any(s.get("unresolved") for s in statements)   # a plan that cannot be scoped leaves its changes undecided
    for change in changes:
        found = next((s for s in statements if _matches(s, change)), None)
        if found:
            satisfied.add(found["id"])
        if change["confidence"] == "low" or (blocked and not found):
            change["status"] = "unresolved"
        elif found:
            change["status"] = "expected"
        else:
            change["status"] = "unexpected"
        counts[{"expected": "expected", "unexpected": "unexpected", "unresolved": "unresolved"}[change["status"]]] += 1
    missing = [{"id": s["id"], "kind": s["kind"], "statement": s["statement"]} for s in statements if s["id"] not in satisfied and s.get("unresolved") is not True]
    counts["missing"] = len(missing)
    unresolved_statements = [{"id": s["id"], "why": s["unresolved_why"]} for s in statements if s.get("unresolved")]
    verdict = ("unexpected" if counts["unexpected"] else "missing" if counts["missing"] else "unresolved" if counts["unresolved"] or unresolved_statements
               else "expected_only" if counts["expected"] else "no_change")
    touched = {e for c in changes for e in c["events"]}
    unchanged = [{"from": _text(s["from"]), "to": _text(s["to"]), "events": sum(len(g["before"]) for g in s["groups"]),
                  "tested": [dim for dim in DIMENSIONS if before["capabilities"].get(dim) == "proven" and after["capabilities"].get(dim) == "proven"]}
                 for s in spans if s["delta"] == 0 and not s["retimed"] and not any(i in touched for g in s["groups"] for i in g["before"])]
    coverage = {dim: {"status": "proven" if before["capabilities"].get(dim) == "proven" and after["capabilities"].get(dim) == "proven"
                      else "unverified", "changes": sum(1 for c in changes if c["dimension"] == dim)} for dim in DIMENSIONS}
    for dim in coverage:
        if coverage[dim]["status"] == "unverified":
            reason = before["capabilities"].get(dim) if before["capabilities"].get(dim) != "proven" else after["capabilities"].get(dim)
            coverage[dim]["reason"] = reason or "not measured"
    if measures:
        coverage["picture"] = {"status": "sampled", "changes": sum(1 for c in changes if c["kind"] == "picture"),
                               "reason": "sampled aligned frames only; never every frame"}
        coverage["sound"] = {"status": "measured", "changes": sum(1 for c in changes if c["kind"] == "sound"),
                             "reason": "2 ms envelope resolution; silent windows do not anchor"}
    confidence = {"high": 0, "medium": 0, "low": 0}
    for g in groups:
        confidence[g["confidence"]] += 1
    # "Identical" is claimed only when nothing differs and every dimension the reads prove was compared (picture and sound are sampled).
    identical = not changes and all(coverage[dim]["status"] == "proven" for dim in DIMENSIONS if dim not in ("picture", "sound"))
    if verdict == "no_change" and not identical:   # nothing found, but a dimension was not read: not a claim of equality
        verdict = "no_change_unproven"
    return {"changes": changes, "counts": counts, "verdict": verdict, "identical_proven": identical, "missing": missing, "unresolved": unresolved_statements,
            "matches": {"same_project": same, "groups": len(groups), "pairs": len(singles), "confidence": confidence,
                        "unmatched_before": len(rows_b), "unmatched_after": len(rows_a), "ambiguous": len(ambiguous)},
            "alignment": [{"from": _text(s["from"]), "to": _text(s["to"]), "delta": _seconds(s["delta"]), "cause": s["cause"]["kind"] if s["cause"] else None,
                           "events": sum(len(g["before"]) for g in s["groups"])} for s in spans][:200],
            "unchanged": unchanged[:200], "coverage": coverage, "unverified": sorted({*before["unverified"], *after["unverified"],
                                                                                    *(f"{u['event']}: {u['dimension']} unknown" for u in unknown[:20])}),
            "notes": list(notes), "measures": measures, "spans": spans}


def _statements(intended, plan_events, notes):
    """Normalized statements. A statement needs a scope (events, a track or a time range), so nothing excuses a whole timeline."""
    out = []
    for item in (intended or {}).get("changes", []):
        if ("start" in item) != ("end" in item):
            raise ToolError(f"intended change {item['id']} needs both start and end, in seconds.")
        if not (item.get("event_ids") or "track_index" in item or "start" in item):
            raise ToolError(f"intended change {item['id']} has no scope: name event_ids, a track_index, or a start and end.")
        if "start" in item and item["end"] <= item["start"]:
            raise ToolError(f"intended change {item['id']} ends before it starts.")
        out.append({"id": item["id"], "kind": item["kind"], "statement": item["statement"], "events": set(item.get("event_ids") or []),
                    "track": item.get("track_index"), "span": (_ticks(item["start"]), _ticks(item["end"])) if "start" in item else None})
    if plan_events is not None and (intended or {}).get("plan"):
        plan = intended["plan"]
        if plan_events:
            out.append({"id": f"plan:{plan}", "kind": "*", "statement": f"items of plan {plan}", "events": set(plan_events), "track": None, "span": None})
        else:
            notes.append(f"plan {plan} has no applied execution with bindings: its items are not in scope")
            out.append({"id": f"plan:{plan}", "kind": "*", "statement": f"items of plan {plan}", "events": set(), "track": None, "span": None,
                        "unresolved": True, "unresolved_why": "plan items cannot be scoped"})
    return out


def _sort_key(change):
    at = _ticks_of(change["before"]) if change["before"] else None
    if at is None:
        at = _ticks_of(change["after"])
    return (-1 if at is None else at, change["kind"], change["events"], change["tracks"])


def _number(changes):
    """Sorts the changes in timeline order and gives each a stable id from its content and position."""
    changes.sort(key=_sort_key)
    for number, change in enumerate(changes):
        change["id"] = "chg_" + digest({"n": number, "kind": change["kind"], "events": change["events"], "tracks": change["tracks"],
                                        "detail": change["detail"]})[:12]


def _matches(statement, change):
    if statement.get("unresolved") or statement["kind"] not in ("*", change["kind"]):
        return False
    if statement["events"] and not (statement["events"] & set(change["events"])):
        return False
    if statement["track"] is not None and statement["track"] not in change["tracks"]:
        return False
    if statement["span"] is not None:
        lo, hi = statement["span"]
        times = [_ticks_of(change.get("before")), _ticks_of(change.get("after"))]
        known = [t for t in times if t is not None]
        if not known or not any(lo <= t < hi for t in known):
            return False
    return True


def _ticks_of(point):
    return None if not point or "start" not in point else _ticks(point["start"])


# ---- pictures and sound -----------------------------------------------------------------------------------------------------

def _frame(path, at):
    """One frame at `at` seconds, 64x36 gray, as bytes (None when no frame can be decoded there)."""
    try:
        done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, at):.6f}", "-i", str(path),
                           "-frames:v", "1", "-vf", f"scale={SAMPLE[0]}:{SAMPLE[1]},format=gray", "-f", "rawvideo", "-"], 60)
    except ToolError:
        return None
    return done.stdout if len(done.stdout) == SAMPLE[0] * SAMPLE[1] else None


def block_scores(first, second, width=SAMPLE[0], height=SAMPLE[1]):
    """Structural similarity of each 8x8 block of two gray frames, row by row (the frame score is their mean)."""
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    scores = []
    for top in range(0, height - 7, 8):
        for left in range(0, width - 7, 8):
            xs = [first[(top + y) * width + left + x] for y in range(8) for x in range(8)]
            ys = [second[(top + y) * width + left + x] for y in range(8) for x in range(8)]
            mx, my = sum(xs) / 64, sum(ys) / 64
            vx = sum((x - mx) ** 2 for x in xs) / 63
            vy = sum((y - my) ** 2 for y in ys) / 63
            cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / 63
            scores.append(((2 * mx * my + c1) * (2 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2)))
    return scores


def ssim(first, second, width=SAMPLE[0], height=SAMPLE[1]):
    """Mean structural similarity over 8x8 blocks of two gray frames (1.0 for identical frames)."""
    scores = block_scores(first, second, width, height)
    return sum(scores) / len(scores)


def _region(indices, width=SAMPLE[0], height=SAMPLE[1]):
    """The box (fractions of the frame) that holds the given 8x8 blocks, indexed row by row; None when there are none."""
    if not indices:
        return None
    cols = len(range(0, width - 7, 8))
    rows = [i // cols for i in indices]
    cells = [i % cols for i in indices]
    left, top = min(cells) * 8, min(rows) * 8
    return {"x": round(left / width, 3), "y": round(top / height, 3), "w": round((max(cells) * 8 + 8 - left) / width, 3),
            "h": round((max(rows) * 8 + 8 - top) / height, 3)}


def video_rate(path):
    """Frame duration in seconds of the first video stream (None when FFmpeg cannot tell): the step of a one-frame shift."""
    try:
        text = media._run([media._tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate",
                           "-of", "csv=p=0", str(path)], 60).stdout.decode("utf-8", "replace").strip()
        number, _slash, denominator = text.partition("/")
        if not denominator or int(number) <= 0 or int(denominator) <= 0:
            return None
        return int(denominator) / int(number)
    except (ToolError, ValueError):
        return None


def _picture_samples(before_path, after_path, span, step=None, count=PICTURE_SAMPLES, spacing=PICTURE_STEP):
    """Aligned frame pairs inside one span. With `step` (seconds per after-file frame), the after frames one and two frames either side
    are also tried: a best match there is a shift (a one-frame insertion or drift), and a block below BLOCK_SAME is a differing region
    (a masked title). The frames one second either side are compared too: a pair that is matched as well elsewhere (a repeated scene)
    gets low confidence."""
    length = _seconds(span["to"] - span["from"])
    pairs = []
    steps = max(1, min(count, int(length // spacing)))
    offsets = range(-SHIFT_FRAMES, SHIFT_FRAMES + 1) if step else (0,)
    for index in range(steps):
        at_b = _seconds(span["from"]) + 0.1 + index * (max(0.2, length - 0.2) / steps)
        at_a = at_b + _seconds(span["delta"])
        first = _frame(before_path, at_b)
        unit = step or 0.0
        found = {k: _frame(after_path, at_a + k * unit) for k in offsets if at_a + k * unit >= 0}
        if first is None or found.get(0) is None:
            pairs.append({"before": round(at_b, 3), "after": round(at_a, 3), "ssim": None, "same": None, "why": "no frame decoded"})
            continue
        scores = {k: ssim(first, f) for k, f in found.items() if f is not None}
        best = max(scores, key=lambda k: (scores[k], -abs(k)))
        score = scores[0]
        weak = [i for i, value in enumerate(block_scores(first, found[0])) if value < BLOCK_SAME]
        shift = best if best != 0 and scores[best] >= PICTURE_SAME and scores[best] > score + 0.01 else 0
        near = [round(ssim(first, f), 4) for f in (_frame(after_path, at_a + d) for d in (-1.0, 1.0)) if f is not None] if score >= PICTURE_SAME else []
        repeated = any(value >= PICTURE_SAME and value >= score - 0.01 for value in near)
        same = score >= PICTURE_SAME and not weak and not shift
        pairs.append({"before": round(at_b, 3), "after": round(at_a, 3), "ssim": round(score, 4), "same": same, "shift": shift,
                      "region": _region(weak) if weak and not shift else None, "blocks_differing": len(weak),
                      "confidence": "low" if repeated and score >= PICTURE_SAME else "medium", "near": near})
    return pairs


def _envelope(path, start, duration):
    """RMS per 2 ms block at full scale, from mono 8 kHz PCM (empty when the window is past the end)."""
    try:
        done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.6f}", "-t", f"{duration:.6f}",
                           "-i", str(path), "-vn", "-ac", "1", "-ar", str(SOUND_RATE), "-f", "s16le", "-"], 120)
    except ToolError:
        return []
    data = done.stdout[:len(done.stdout) // 2 * 2]
    samples = array.array("h")
    samples.frombytes(data)
    if sys.byteorder == "big":
        samples.byteswap()
    return [math.sqrt(sum(x * x for x in samples[i:i + SOUND_BLOCK]) / SOUND_BLOCK) / 32768.0
            for i in range(0, len(samples) - SOUND_BLOCK + 1, SOUND_BLOCK)]


def _db(value):
    return -200.0 if value <= 0 else 20 * math.log10(value)


def _rms(values):
    return math.sqrt(sum(x * x for x in values) / len(values)) if values else 0.0


def _lag(first, second, lags):
    """The lag (in blocks, from `lags`) at which second[i + lag] best matches first[i], and its normalized correlation."""
    mean_a, mean_b = sum(first) / len(first), sum(second) / len(second)
    a = [x - mean_a for x in first]
    b = [x - mean_b for x in second]
    norm = math.sqrt(sum(x * x for x in a) * sum(x * x for x in b)) or 1.0
    best = (lags[0], -2.0)
    for lag in lags:
        total = sum(a[i] * b[i + lag] for i in range(max(0, -lag), min(len(a), len(b) - lag)))
        if total / norm > best[1]:
            best = (lag, total / norm)
    return best


def sound_findings(before_path, after_path, span):
    """For one span: the delay (ms) that the audio shows beyond the timeline's own offset, the drift across the span, the level change
    and a missing tail. Windows below the silence floor never anchor. Resolution: one 2 ms block."""
    lead = SOUND_LIMIT
    start = _seconds(span["from"])
    length = _seconds(span["to"] - span["from"])
    if length < SOUND_WINDOW + 2 * lead:
        return {"status": "unverified", "why": "span shorter than one measured window plus the search margin"}
    offsets = [lead, (length - SOUND_WINDOW) / 2, length - SOUND_WINDOW - lead]
    lags, gains, tails = [], [], []
    for at in offsets:
        if start + at + _seconds(span["delta"]) - lead < 0:
            return {"status": "unverified", "why": "the shifted window starts before the file"}
        b = _envelope(before_path, start + at, SOUND_WINDOW)
        a = _envelope(after_path, start + at + _seconds(span["delta"]) - lead, SOUND_WINDOW + 2 * lead)
        window = int(lead * SOUND_RATE / SOUND_BLOCK)   # a starts `lead` seconds early: zero residual is lag == window
        if not b or len(a) < len(b) + 2 * window:
            return {"status": "unverified", "why": "audio window past the end of a file"}
        aligned, half = a[window:window + len(b)], len(b) // 2
        if _db(_rms(b[half:])) > SOUND_LOUD_DB and _db(_rms(aligned[half:])) < SOUND_SILENCE_DB:
            tails.append(at)
        level_b, level_a = _db(_rms(b)), _db(_rms(aligned))
        if level_b < SOUND_SILENCE_DB or level_a < SOUND_SILENCE_DB:
            continue
        lag, _score = _lag(b, a[:len(b) + 2 * window], range(0, 2 * window + 1))
        lags.append((lag - window) * SOUND_BLOCK / SOUND_RATE * 1000)
        gains.append(level_a - level_b)
    if not lags:
        return {"status": "unverified", "why": "silent windows never anchor alignment", "tails": tails}
    spread = max(lags) - min(lags)
    kind = "delay" if spread <= 2 * SOUND_BLOCK * 1000 / SOUND_RATE else "drift"
    return {"status": "measured", "kind": kind, "delay_ms": round(sum(lags) / len(lags), 2), "lags_ms": [round(v, 2) for v in lags],
            "gain_db": round(sum(gains) / len(gains), 2), "missing_tail": bool(tails), "resolution_ms": 2}


def measure(before, after, spans):
    """Picture and sound checks on the aligned spans, when both snapshots hold a current render: (changes found, measures, why not)."""
    rb, ra = before.get("render"), after.get("render")
    states = (render_state(rb) if rb else "none", render_state(ra) if ra else "none")
    if states != ("current", "current"):
        return [], [], f"picture and sound: renders are {states[0]} and {states[1]}; not measured"
    extra, measures, step = [], [], video_rate(ra["path"])
    for span in spans[:MEASURE_SPANS]:
        if not span["groups"] or span["delta"] is None:
            continue
        found, record = _span_findings(rb["path"], ra["path"], span, [g["before"][0] for g in span["groups"]], step)
        extra.extend(found)
        measures.append(record)
    note = None if len(spans) <= MEASURE_SPANS else f"picture and sound: {len(spans) - MEASURE_SPANS} spans beyond the first {MEASURE_SPANS} were not measured"
    return extra, measures[:200], note


def _span_findings(before_path, after_path, span, members, step, count=PICTURE_SAMPLES, spacing=PICTURE_STEP):
    """Changes and the measure record for one aligned span: picture shifts (frames), differing pictures (with their region), and sound
    (delay, drift, level, missing tail). `step` is the after file's frame duration; a picture shift needs it."""
    start, end = _text(span["from"]), _text(span["from"] + span["delta"])
    pictures = _picture_samples(before_path, after_path, span, step, count, spacing)
    sound = sound_findings(before_path, after_path, span)
    found = []
    shifted = [p for p in pictures if p.get("shift")]
    if shifted:
        plain = [p["before"] for p in pictures if p.get("same") is True and p["before"] < shifted[0]["before"]]
        between = [max(plain) if plain else None, shifted[0]["before"]]   # the shift starts after the last plain sample, at this one
        found.append(_change("shift", members, [], {"start": start}, {"start": end}, {"frames": shifted[0]["shift"], "source": "picture",
                             "samples": len(shifted), "between_before_seconds": between, "step_seconds": round(step, 6)}, confidence="medium"))
    differing = [p for p in pictures if p.get("same") is False and not p.get("shift")]
    if differing:
        regions = [p["region"] for p in differing if p.get("region")]
        width_height = [r["w"] * r["h"] for r in regions]
        localized = bool(regions) and len(regions) == len(differing) and max(width_height) < 0.5
        found.append(_change("picture", members, [], {"start": start}, {"start": end},
                             {"samples": len(pictures), "differing": len(differing), "min_ssim": min(p["ssim"] for p in differing),
                              "region": regions[0] if localized else None, "localized": localized},
                             confidence="low" if any(p.get("confidence") == "low" for p in differing) else "medium"))
    if sound.get("status") == "measured":
        if abs(sound["delay_ms"]) > 2 or sound["kind"] == "drift":
            found.append(_change("sound", members, [], {"start": start}, {"start": end},
                                 {"kind": sound["kind"], "delay_ms": sound["delay_ms"], "lags_ms": sound["lags_ms"], "resolution_ms": 2}, confidence="medium"))
        if abs(sound["gain_db"]) > 1.0:
            found.append(_change("gain", members, [], {"start": start}, {"start": end}, {"measured_db": sound["gain_db"], "audio": True}, confidence="medium"))
        if sound["missing_tail"]:
            found.append(_change("sound", members, [], {"start": start}, {"start": end}, {"kind": "missing_tail"}, confidence="medium"))
    return found, {"from": _text(span["from"]), "pictures": pictures, "sound": sound}


# ---- actions ----------------------------------------------------------------------------------------------------------------

def _plan_bindings(call, plan):
    """Item id -> event id, for the applied units of a plan (any version of its lineage)."""
    from .edit_plan import executions
    bound = {}
    for _id, document, superseded in executions(call.ws, plan):
        if superseded or document.get("state") != "completed":   # a failed or replaced unit never scopes an edit
            continue
        for item, binding in ((document.get("bindings") or {}).get("items") or {}).items():
            if isinstance(binding, dict) and binding.get("event_id") is not None:
                bound[item] = str(binding["event_id"])
    return bound


def _plan_events(call, plan):
    return set(_plan_bindings(call, plan).values())


def _sequence_events(call, plan, sequence):
    """Event ids bound to the items that a plan puts in one of its sequences (a time window it declares)."""
    from .edit_plan import _plan
    body = _plan(call, plan)
    if sequence not in {s["id"] for s in body.get("sequences", [])}:
        raise ToolError(f"Plan {plan} declares no sequence {sequence}.")
    bound = _plan_bindings(call, plan)
    return {bound[item["id"]] for item in body["items"] if item.get("sequence") == sequence and item["id"] in bound}


def _counts_by(changes):
    """How many changes touch each track (sequence), each dimension (domain) and each status (origin)."""
    return {"by_sequence": dict(sorted(Counter(str(t) for c in changes for t in c["tracks"]).items())),
            "by_domain": dict(sorted(Counter(c["dimension"] for c in changes).items())),
            "by_origin": dict(sorted(Counter(c["status"] for c in changes).items()))}


def _compact(change):
    keep = ("id", "kind", "status", "events", "tracks", "before", "after", "confidence", "dimension", "detail")
    return {key: change[key] for key in keep if key in change}


def _pair_of_snapshots(call, request):
    return load(call, request["before"]), load(call, request["after"])


class Reader:
    """The reads a report page makes: editorial.Call's document checks on the workspace the page is made from."""
    document = Call.document

    def __init__(self, ws):
        self.ws = ws


def page_view(ws, document):
    """The Comparison section of a report: the stored verdict and counts, and the changes recomputed from the two snapshots that the
    comparison names (changes are not stored). A snapshot that is missing, modified or not the one recorded gives the reason and no change."""
    stored = {key: document[key] for key in ("verdict", "counts", "coverage", "unverified", "unresolved") if key in document}
    reader = Reader(ws)
    try:
        before, after = load(reader, document["before"]), load(reader, document["after"])
        if (before["digest"], after["digest"]) != (document["digests"]["before"], document["digests"]["after"]):
            raise ToolError("a snapshot differs from the one the comparison recorded: its changes are not recomputed.")
        report, _paths, _other = _judge(reader, before, after, document.get("intended") or None, False)
    except ToolError as error:
        return {**stored, "changes": None, "reason": str(error)}
    return {**stored, "changes": [{**_compact(change), "proof": change["proof"]} for change in report["changes"]], "reason": None,
            "matches_stored": report["counts"] == document["counts"] and report["verdict"] == document["verdict"],
            "missing": report["missing"][:200], "notes": report["notes"][:20]}


def run_capture(call, request):
    reads = _reads(call)
    for name, kind in (("plan", "edit_plan"), ("execution", "execution")):
        if name in request:
            call.document(request[name], kind)
    render = _render(request["render"]) if "render" in request else None
    snap = snapshot_from_reads(reads, label=request.get("label"), render=render, plan=request.get("plan"), execution=request.get("execution"))
    page_ids = [call.put("snapshot_page", {"key": snap["key"], "page": number, "rows": rows})["id"] for number, rows in enumerate(snap["pages"], 1)]
    stored = call.put("snapshot", body_of(snap, page_ids))
    return {"snapshot": stored["id"], "key": snap["key"], "events": len(snap["rows"]), "tracks": len(snap["tracks"]), "pages": len(page_ids),
            "digest": snap["digest"], "dimensions": snap["capabilities"], "unverified": snap["unverified"],
            **({"render": {"path": render["path"], "sha256": render["sha256"], "state": "current"}} if render else {}),
            "next": "Compare two snapshots: cutbridge_revision_compare compare with before and after set to their ids."}


def _judge(call, before, after, intended, media_on):
    """The report of two loaded snapshots with their intended changes, and the project paths they come from."""
    plan = (intended or {}).get("plan")
    plan_events = _plan_events(call, plan) if plan else None
    paths = (before["project"].get("path"), after["project"].get("path"))
    other = bool(paths[0] and paths[1] and paths[0] != paths[1])
    report = _report(before, after, intended, plan_events, ["the two snapshots are of different project files: this is not one project's history"] if other else [],
                     with_media=media_on)
    return report, paths, other


def _selected(change, wanted):
    """A change passes the filter: its track (the sequence), its dimension (domain) and its status (origin), each when asked for."""
    return (wanted.get("sequence") is None or wanted["sequence"] in change["tracks"]) and wanted.get("domain") in (None, change["dimension"]) \
        and wanted.get("origin") in (None, change["status"])


def run_compare(call, request):
    before, after = _pair_of_snapshots(call, request)
    intended, media_on = request.get("intended"), bool(request.get("media"))
    wanted = request.get("filter") or {}
    report, paths, other = _judge(call, before, after, intended, media_on)
    in_sequence = None
    if wanted.get("sequence_id") is not None:
        if not (intended or {}).get("plan"):
            raise ToolError("filter sequence_id needs intended.plan: a sequence belongs to a plan.")
        in_sequence = _sequence_events(call, intended["plan"], wanted["sequence_id"])
    selected = [c for c in report["changes"] if _selected(c, wanted)
                and (in_sequence is None or in_sequence & {str(e) for e in c["events"]})]
    generation = digest({"before": before["digest"], "after": after["digest"], "intended": intended or {}, "media": media_on, "filter": wanted})
    page = call.page("changes", [_compact(c) for c in selected], generation)
    reply = {"verdict": report["verdict"], "counts": report["counts"], "missing": report["missing"][:50], "unresolved": report["unresolved"][:50],
             "matches": report["matches"], "alignment": report["alignment"][:50], "unchanged": report["unchanged"][:50],
             "coverage": report["coverage"], "unverified": report["unverified"][:50], "notes": report["notes"][:20],
             "identical_proven": report["identical_proven"], "measured_spans": len(report["measures"]),
             "measures": report["measures"], "counts_by": _counts_by(report["changes"]), "selected": len(selected),
             "projects": {"before": paths[0], "after": paths[1], "different": other}, "filter": wanted, **page}
    if request.get("record"):
        stored = call.put("comparison", {"before": before["id"], "after": after["id"], "digests": {"before": before["digest"], "after": after["digest"]},
                                         "verdict": report["verdict"], "counts": report["counts"], "coverage": report["coverage"],
                                         "unverified": report["unverified"][:200], "unresolved": report["unresolved"][:200], "intended": intended or {},
                                         "measures": report["measures"]})
        reply["comparison"] = stored["id"]
    return reply


def run_inspect(call, request):
    before, after = _pair_of_snapshots(call, request)
    report = _report(before, after, None, (), [], with_media=bool(request.get("media")))
    change = next((c for c in report["changes"] if c["id"] == request["change"]), None)
    if change is None:
        raise ToolError(f"No change {request['change']} between these two snapshots. Ids come from compare: run compare first, "
                        "with the same two snapshots and media setting.")
    return {"change": {**_compact(change), "proof": change["proof"]},
            "note": "status is set by compare with its intended changes; inspect shows the evidence only"}


def run_files(call, request):
    """Two render files compared without snapshots: pictures (frame shifts, differing regions) and sound (delay, drift, level, tail) on
    their overlap, and the end that one file lacks. Samples only: equality is never certified for every frame or sample."""
    paths = (request["before"], request["after"])
    lengths = [_ticks(analysis.clock(p, call.cache)["duration"]) for p in paths]
    if None in lengths or min(lengths) <= 0:
        raise ToolError("A file has no readable duration, so its overlap cannot be measured. Nothing was measured; check both files with cutbridge_media_info.")
    steps = [video_rate(p) for p in paths]
    length = min(lengths)
    gap = lengths[0] - lengths[1]
    found = []
    if abs(gap) > (steps[0] or 0.04) * clocks.TICKS:
        found.append(_change("removed" if gap > 0 else "added", [], [], {"start": _text(length)}, None,
                             {"endpoint": "after" if gap > 0 else "before", "seconds": round(abs(gap) / clocks.TICKS, 3)}, confidence="high"))
    span = {"from": 0, "to": length, "delta": 0, "groups": [{"before": ["file"]}]}
    changes, record = _span_findings(paths[0], paths[1], span, [], steps[1], FILE_SAMPLES, FILE_SPACING)
    found.extend(changes)
    notes = [] if steps[1] else ["picture: the after file's frame rate is unknown, so shifts are not searched"]
    return {"changes": [_compact(c) for c in found[:200]], "measured_seconds": _text(length), "pictures": record["pictures"], "sound": record["sound"],
            "renders": [{"path": p, "sha256": media.file_sha256(p)} for p in paths], "certified": False,
            "not_certified": "sampled frames and windows only: equal samples do not prove every frame or sample is equal",
            "notes": notes, "next": "Compare two timelines with cutbridge_revision_compare compare to attribute the changes to edits."}


def run_list(call, request):
    wanted =(request["type"],) if "type" in request else ("snapshot", "comparison")
    docs = call.ws.index()
    rows = [{"id": doc_id, "type": info.get("type"), "seq": info.get("seq"), **({"superseded_by": info["superseded_by"]} if "superseded_by" in info else {})}
            for doc_id, info in sorted(docs.items(), key=lambda pair: pair[1].get("seq") or 0) if info.get("type") in wanted]
    return call.page("documents", rows, digest([[doc_id, info.get("hash")] for doc_id, info in sorted(docs.items())]))


INTENT_CHANGES = {"type": "array", "maxItems": 64, "items": INTENT}
CAPTURE = obj({"render": IN_FILE, "plan": ID, "execution": ID, "label": {"type": "string", "maxLength": 512}}, ())
FILTER = obj({"sequence": {"type": "integer", "minimum": 0, "maximum": 100000}, "domain": strings(*DIMENSIONS),
              "origin": strings("expected", "unexpected", "unresolved"), "sequence_id": ID}, ())
# sequence: a track index; sequence_id: a sequence of intended.plan (its items' events); domain: the dimension; origin: the change's status
COMPARE = obj({"before": ID, "after": ID, "record": BOOL, "media": BOOL, "filter": FILTER,
               "intended": obj({"plan": ID, "changes": INTENT_CHANGES}, ())}, ("before", "after"))
INSPECT = obj({"before": ID, "after": ID, "change": CHANGE_ID, "media": BOOL}, ("before", "after", "change"))
FILES = obj({"before": IN_FILE, "after": IN_FILE}, ("before", "after"))
LIST = obj({"type": strings("snapshot", "comparison")}, ())
ACTIONS = {
    "capture": Action(run_capture, CAPTURE, "Read the project at one revision (every page, with the detail fields) and store it as a snapshot; a render is hashed.",
                      access="vegas_read", example={"render": "D:\\Media\\render.mp4", "label": "v1 export"},
                      conditions=("The connector must be open on the project; every page is read at one revision or the read is refused.",)),
    "compare": Action(run_compare, COMPARE, "Compare two snapshots: expected, unexpected, missing and unresolved changes, with the dimensions each proves.",
                      access="store", pages="changes",
                      example={"before": "0123456789abcdef", "after": "fedcba9876543210",
                               "intended": {"changes": [{"id": "drop", "kind": "removed", "statement": "Drop the middle clip", "event_ids": ["12"]}]}},
                      conditions=("filter narrows the changes page by sequence (track), domain and origin; sequence_id needs intended.plan. "
                                  "A cursor belongs to one filter. counts_by gives the totals per track, domain and origin.",
                                  "record stores the verdict and the measured spans as a comparison document; the changes are recomputed from the snapshots.",
                                  "media measures picture and sound on spans when both snapshots hold a current render.")),
    "inspect": Action(run_inspect, INSPECT, "Show one change of a comparison with its evidence: matched rows, span, and measured frames or sound.",
                      example={"before": "0123456789abcdef", "after": "fedcba9876543210", "change": "chg_0123456789ab"}),
    "files": Action(run_files, FILES, "Compare two render files without snapshots: picture shifts and regions, sound delay, drift, gain and a missing end.",
                    access="read", example={"before": "D:\\Media\\cut-v1.mp4", "after": "D:\\Media\\cut-v2.mp4"},
                    conditions=("pictures are sampled at FILE_SAMPLES instants; sound at 1.5 s windows; neither certifies every frame.",)),
    "list": Action(run_list, LIST, "List the snapshot and comparison documents of this workspace.", pages="documents",
                   example={"type": "snapshot"}),
}
