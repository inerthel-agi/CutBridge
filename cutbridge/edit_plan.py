"""The edit plan (lot E8-E14): an edit described without VEGAS, checked, compiled into guarded vegas_batch units, previewed and applied one unit at a time.

Plan times are integer frames at timeline.rate; source times are exact seconds (clocks.text). VEGAS receives floats of those exact frame times.
A unit is one vegas_batch: one job, one undo entry. Planning sends nothing; apply_unit is the only writer, through Bridge.call.
"""

import hashlib
import json
import os
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

from . import clocks, media, music, protection, records
from .bridge import Bridge
from .direction import put_server_locked
from .editorial import Action
from .records.common import BOOL, ID, REVISION, TOKEN, strings
from .schemas import BATCH_ACTIONS, TEXT, ToolError, check_path_text, obj, validate, validate_step

STEPS, BYTES, OVERHEAD = 64, 262144, 512   # a request holds 256 KiB; _guard counts what each media file adds to it
ZERO = "0" * 16
READ_WAIT = 60.0
VIDEO_ROLES, AUDIO_ROLES, PICTURE_ROLES = ("picture", "overlay", "titles", "adjustment"), ("dialogue", "music", "ambience"), ("picture", "overlay", "titles")
ID_INPUTS = {"brief": "brief", "story": "story", "selection": "selection", "music_map": "music_map", "kit": "kit",
             "reframe": "reframe", "parent": "edit_plan", "variant": "variant", "repair": "repair_proposal"}
HEADER = ("cutbridge_doc", "id", "workspace", "created_utc", "author", "supersedes", "experimental", "media_transfer")
BASE_KEYS = ("plan", "version", "unit", "units", "steps_sha256", "step_items", "step_actions", "project_token", "project_path", "revision_before",
             "preview_id", "authorized", "reported_by", "bindings", "verdict", "protection_exception")
PIXELS = {"type": "integer", "minimum": 16, "maximum": 16384}
UNIT_NUMBER = {"type": "integer", "minimum": 0, "maximum": 1000}
EXCEPTION = {"type": "string", "pattern": "^ex_[0-9a-f]{12}$"}   # a one-use protection exception, as schemas.py's batch takes it
TICK = 1e-7                                                       # VEGAS keeps times in 100 ns ticks: a readback may differ by one
PLAN = obj(*records.DOCUMENTS["edit_plan"])
ITEM = records.plan.ITEM
BINDINGS = obj({"items": {"type": "object"}, "tracks": {"type": "object"}})
CONTEXT = obj({"project_token": TOKEN, "revision": REVISION,
               "tracks": {"type": "array", "maxItems": 256, "items": obj({"track_index": {"type": "integer", "minimum": 0, "maximum": 100000},
                                                                         "type": strings("video", "audio"), "adjustment": BOOL}, ("track_index", "type"))}},
              ("tracks",))
AUTHORIZATION = obj({"by": strings("user", "policy"), "text": TEXT, "policy": ID, "partial_ok": BOOL}, ("by", "text"))   # partial_ok: says the unverified facts are accepted


class Ref(NamedTuple):
    item: str        # the event a plan item made: $step.n inside its unit, else its binding


class TrackRef(NamedTuple):
    key: str         # the absolute index of a plan track, read when the unit is compiled


def _body(document):
    return {key: value for key, value in dict(document).items() if key not in HEADER}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _sec(frame, rate):
    return float(Fraction(frame) / rate)


def _rate_text(value):
    """A rate as the schema writes it (n/d, reduced): 30/1, 30000/1001."""
    rate = clocks.rate(value)
    return f"{rate.numerator}/{rate.denominator}"


def _disk(source):
    """Why a source no longer matches the identity its plan records, or None."""
    try:
        check_path_text(source["path"])   # before any access: Windows contacts the host of a network path as soon as it is resolved
    except ToolError as error:
        return str(error)
    path = Path(source["path"])
    if not path.is_absolute():
        return "a source path must be absolute"
    try:
        stat = path.stat()
    except OSError:
        return f"{path.name} is not on disk"
    if stat.st_size != source["bytes"] or str(stat.st_mtime_ns) != source["modified_ns"]:
        return "the file differs from the size and time its plan records: probe it again"
    return None


def _consumed(item, rate):
    """(low, high) source seconds an item reads: exact for a constant speed or a linear ramp, bounds for other ramp curves."""
    if not item.get("ramp"):
        value = Fraction(item["frames"]) / rate * clocks.exact(item.get("speed", 1))
        return value, value
    points = [(p["frame"], clocks.exact(p["speed"]), p.get("curve", "linear")) for p in item["ramp"]]
    exact = all(curve == "linear" for _, _, curve in points)
    low = high = Fraction(0)
    for (first, speed0, _), (last, speed1, _) in zip(points, points[1:]):
        seconds = Fraction(last - first) / rate
        if exact:
            low += seconds * (speed0 + speed1) / 2
            high = low
        else:
            low += seconds * min(speed0, speed1)
            high += seconds * max(speed0, speed1)
    return low, high


def _input_stale(ws, body):
    docs = ws.index()
    found = []
    inputs = body.get("inputs", {})
    for name, kind in ID_INPUTS.items():
        value = inputs.get(name)
        if not value:
            continue
        if name == "variant":  # format forks use a delivery label here instead of a document ID
            from .reframe import IDENTITY
            if value in IDENTITY.values() and inputs.get("parent"):
                continue
        info = docs.get(value)
        if not info or info.get("type") != kind:
            found.append({"input": name, "why": f"{value} is not a {kind} in this workspace"})
            continue
        if "superseded_by" in info:
            found.append({"input": name, "why": f"{value} has a newer version {info['superseded_by']}"})
            continue
        document, modified = ws.read(value, info)
        if not document or modified:
            found.append({"input": name, "why": f"{value} is missing or modified"})
        elif name == "music_map":
            reason = music.file_reason(music.body(document))
            if reason:
                found.append({"input": name, "why": reason})
    if "index_generation" in inputs:
        from .index import DB_NAME, open_index
        if not (ws.folder / "index" / DB_NAME).is_file():
            found.append({"input": "index_generation", "why": "the media index is missing"})
        else:
            with open_index(ws) as index:
                if inputs["index_generation"] != index.generation:
                    found.append({"input": "index_generation", "why": "the media index changed"})
    return found


def _digest_stale(ws, body):
    """Sources whose digest the media index no longer holds: changed or missing there, or a different sha256. [] without an index."""
    from .index import DB_NAME, open_index
    if not (ws.folder / "index" / DB_NAME).exists():
        return []   # nothing to compare with: validate_plan reports the digest as unknown
    found = []
    with open_index(ws) as index:
        for source in body["sources"]:
            sid = index.find(source["path"]) if source.get("sha256") else None
            info = index.source(sid) if sid else None
            if info is None:
                continue
            if info["status"] != "current":
                found.append({"input": source["key"], "why": f"the media index holds this file as {info['status']}: scan its folder again"})
            elif info["sha256"] != source["sha256"]:
                found.append({"input": source["key"], "why": "the file's digest differs from the one the plan records: make a new plan from it"})
    return found


def stale(ws, plan):
    """Why a plan's inputs are outdated: a newer version of a named input, a source that changed on disk or in the index. [] when current."""
    body = _body(plan)
    found = _input_stale(ws, body)
    for source in body["sources"]:
        reason = _disk(source)
        if reason:
            found.append({"input": source["key"], "why": reason})
    return found + _digest_stale(ws, body)


HASH_BYTES = 1 << 30   # shortcut: the smallest sources, up to this much in all, are read again at each preview and apply; a long recording is told apart
#                        by its size and time only, since reading 30 GB would take minutes before every unit. Raise it if a swapped long file must be caught.


def _content_changes(body):
    """Recheck bytes after live lookups, outside the VEGAS UI thread. Metadata alone cannot prove identity."""
    left = HASH_BYTES
    for source in sorted(body["sources"], key=lambda item: item["bytes"]):
        if reason := _disk(source):
            yield {"input": source["key"], "why": reason}
            continue
        if not source.get("sha256") or source["bytes"] > left:
            continue
        left -= source["bytes"]
        try:
            if media.file_sha256(source["path"]) == source["sha256"]:
                continue
        except OSError:
            pass
        yield {"input": source["key"], "why": "the recorded SHA-256 no longer matches or the file is unreadable"}


def _check_sources(body):
    change = next(_content_changes(body), None)
    if change:
        raise ToolError(f"An input is outdated: {change['input']}: {change['why']}. Nothing was queued.")


def asset_problems(call, body):
    """Problems with the files the plan uses under asset decisions: [{code, items, message}]. Reads the decisions, the latest scan and the files.

    A file the user rejected, or accepted without choosing, for any need is not used by the plan. A clip that cites an asset decision
    needs that decision to be the current choice, eligible for its need's context, of the same file, with the bytes it was decided on.
    """
    from . import asset_needs
    found, latest = [], asset_needs._decisions(call)[1]   # latest: {(need, sha256): (decision id, document)}
    sources = {source["key"]: source for source in body["sources"]}
    inventory = None

    def add(code, items, message):
        found.append({"code": code, "items": [str(item) for item in items][:50], "message": message})
    for item in body["items"]:
        source = sources.get(item.get("source")) if item["kind"] == "clip" else None
        if source is None:
            if "asset" in item:
                add("asset_kind", [item["id"]], f"{item['id']} cites an asset, but only a clip of a source uses a file: remove its asset")
            continue
        sha = source.get("sha256")
        if sha is None:
            if "asset" in item:
                add("asset_identity", [item["id"]], f"{source['key']} records no sha256, so no asset decision can bind it: probe the file again")
            continue
        for (need, digest), (decision_id, decision) in latest.items():
            if digest == sha and decision["decision"] != "choose":
                add("asset_rejected" if decision["decision"] == "reject" else "asset_undecided", [item["id"]],
                    f"{item['id']} uses a file that is {decision['decision']} for need {need} ({decision_id}): remove the item, or choose the file for that need")
        if "asset" not in item:
            continue
        try:
            decision, _ = call.document(item["asset"], "asset_decision")
        except ToolError:
            add("asset_missing", [item["id"]], f"{item['asset']} is not an asset decision of this workspace: decide the file again (asset decide)")
            continue
        need, decided = decision["need"], decision["asset"]
        current = latest.get((need, decided["sha256"]))
        if current is None or current[0] != item["asset"]:
            add("asset_superseded", [item["id"]], f"{item['asset']} is no longer the current decision for need {need}" +
                (f" ({current[0]}, {current[1]['decision']})" if current else "") + ": cite the current one, or decide the file again")
            continue
        if decision["decision"] != "choose":
            add("asset_not_chosen", [item["id"]], f"{item['asset']} is {decision['decision']}, not choose: decide the file with choose before using it")
            continue
        if sha != decided["sha256"] or asset_needs._key(source["path"]) != asset_needs._key(decided["path"]):
            add("asset_other_file", [item["id"]], f"{item['id']} uses {source['path']}, but {item['asset']} decided {decided['path']}: cite the decision of the file it uses")
            continue
        now = asset_needs._rehash(decided["path"])
        if now != decided["sha256"]:
            add("asset_changed", [item["id"]], f"{decided['path']} " + ("cannot be read now" if now is None else "changed since it was decided") +
                ": scan its folder again, then decide it again")
            continue
        if inventory is None:
            inventory = asset_needs._inventory(call)[2]
        if not inventory:
            add("asset_unscanned", [item["id"]], "no scan of the asset folders exists: run scan on them, then decide the file again")
            continue
        need_doc = call.document(need, "asset_need")[0]
        row = next((r for r in asset_needs._rows(call, need, need_doc, inventory) if r["provenance"]["sha256"] == sha), None)
        if row is None or not row["eligible"]:
            why = "; ".join(row["reasons"]) if row else "the file is not in the scan"
            add("asset_ineligible", [item["id"]], f"{decided['path']} is not eligible for need {need} in context {need_doc['context']}: {why}. "
                "Declare its rights for this context, or choose another file")
    return found


def _parsable(plan, problems):
    """The plan without the items that fail the item schema, so the rest is still checked. Each bad item is named by its id in problems;
    None when the rest does not parse either (its message is added to problems)."""
    raw = _body(plan)
    kept = []
    for index, item in enumerate(raw.get("items") if isinstance(raw.get("items"), list) else []):
        try:
            validate(item, ITEM, "plan item")
            kept.append(item)
        except ToolError as error:
            ident = item.get("id") if isinstance(item, dict) else None
            problems.append({"code": "schema", "items": [] if ident is None else [str(ident)], "message": f"plan.items[{index}]: {error}"})
    try:
        return validate({**raw, "items": kept}, PLAN, "plan")
    except ToolError as error:
        problems.append({"code": "schema", "items": [], "message": str(error)})
        return None


def validate_plan(plan, ws=None):
    """Every rule a plan holds before it is stored or compiled: {ok, problems: [{code, items, message}], unknown: [{item, what, why}]}.

    Source identity is read from disk (size and time, not content). With ws, named inputs are checked for newer versions.
    """
    problems, unknown = [], []

    def add(code, items, message):
        problems.append({"code": code, "items": [str(item) for item in items][:50], "message": message})

    try:
        body = validate(_body(plan), PLAN, "plan")
    except ToolError as error:
        body = _parsable(plan, problems)
        if body is None:
            return {"ok": False, "problems": problems or [{"code": "schema", "items": [], "message": str(error)}], "unknown": []}
    timeline = body["timeline"]
    rate = clocks.rate(timeline["rate"])
    if _rate_text(timeline["rate"]) != timeline["rate"]:
        add("clock", [], f"timeline.rate must be written reduced: {_rate_text(timeline['rate'])}")
    origin, length = timeline.get("origin", 0), timeline["length"]
    if origin >= length:
        add("timeline", [], "timeline.origin must be before timeline.length")
    sources = {}
    for source in body["sources"]:
        key = source["key"]
        if key in sources:
            add("duplicate_id", [key], "two sources share a key")
        sources[key] = source
        reason = _disk(source)
        if reason:
            add("source_changed" if "differs" in reason else "source_path" if "absolute" in reason else "source_missing", [key], reason)
        if "sha256" not in source:
            unknown.append({"item": key, "what": "content", "why": "no sha256 recorded: identity is size and time only"})
        if "rate" in source and _rate_text(source["rate"]) != source["rate"]:
            add("clock", [key], "a source rate must be written reduced")
    tracks = {}
    for track in body["tracks"]:
        if track["key"] in tracks:
            add("duplicate_id", [track["key"]], "two tracks share a key")
        tracks[track["key"]] = track
        if track["role"] in VIDEO_ROLES and track["type"] != "video" or track["role"] in AUDIO_ROLES and track["type"] != "audio":
            add("track_role", [track["key"]], f"role {track['role']} does not fit a {track['type']} track")
    for kind in ("video", "audio"):
        ordered = sorted(t["order"] for t in body["tracks"] if t["type"] == kind)
        if ordered != list(range(len(ordered))):
            add("track_order", [t["key"] for t in body["tracks"] if t["type"] == kind], f"{kind} tracks are numbered 0 to {len(ordered) - 1}, got {ordered}")
    sequences = {}
    for sequence in body.get("sequences", []):
        if sequence["id"] in sequences:
            add("duplicate_id", [sequence["id"]], "two sequences share an id")
        sequences[sequence["id"]] = sequence
        if not 0 <= sequence["start"] < sequence["end"] <= length:
            add("sequence", [sequence["id"]], "a sequence lies inside the timeline")
    items = {}
    for item in body["items"]:
        if item["id"] in items:
            add("duplicate_id", [item["id"]], "two items share an id")
        items[item["id"]] = item
    groups, partners = {}, {}
    for item in items.values():
        if "group" in item:
            groups.setdefault(item["group"], []).append(item)
    for group, members in groups.items():
        ids = [m["id"] for m in members]
        for member in members:
            partners[member["id"]] = [i for i in ids if i != member["id"]]
        kinds = [tracks[m["track"]]["type"] for m in members if m["track"] in tracks]
        if kinds.count("video") > 1 or kinds.count("audio") > 1 or any(m["kind"] != "clip" for m in members):
            add("group", ids, f"group {group} holds at most one video clip and one audio clip")
        if len({(m["start"], m["frames"], m.get("speed", 1)) for m in members}) > 1:
            add("group", ids, f"group {group} shares start, length and speed")
    merged = set()   # audio items that ride on a video clip of the same file at the same in: one clip entry in VEGAS
    for item in items.values():
        if item["kind"] == "clip" and tracks.get(item["track"], {}).get("type") == "audio":
            for other in partners.get(item["id"], []):
                mate = items[other]
                if (mate["kind"] == "clip" and tracks.get(mate["track"], {}).get("type") == "video" and mate.get("source") == item.get("source")
                        and clocks.exact(mate["in"]) == clocks.exact(item["in"])):
                    merged.add(item["id"])
    for item in items.values():
        key = item["id"]
        track = tracks.get(item["track"])
        if track is None:
            add("unknown_reference", [key], f"track {item['track']} is not declared")
            continue
        if item.get("sequence") and item["sequence"] not in sequences:
            add("unknown_reference", [key], f"sequence {item['sequence']} is not declared")
        if item["start"] < origin or item["start"] + item["frames"] > length:
            add("outside_timeline", [key], "the item leaves the timeline")
        fade_in, fade_out = item.get("fade_in", {}), item.get("fade_out", {})
        if fade_in.get("frames", 0) + fade_out.get("frames", 0) > item["frames"]:
            add("fade", [key], "the fades are longer than the item")
        if any("preset" in fade and "transition" not in fade for fade in (fade_in, fade_out)):
            add("fade", [key], "a fade preset needs its transition")
        if "color" in item and item["kind"] != "solid":
            add("color", [item["id"]], "color is the colour of a solid")
        if item["kind"] == "title" and not item.get("text"):
            add("title", [key], "a title needs text")
        target = item.get("anchor", {}).get("target")   # timeline seconds, where the frames are the item's own clock: a moment outside it is a mixed clock
        if target is not None and not Fraction(item["start"]) / rate - Fraction(1) / rate <= clocks.exact(target) <= Fraction(item["start"] + item["frames"]) / rate + Fraction(1) / rate:
            add("clock", [key], f"anchor target {target} s lies outside the item's span on the timeline (one frame of slack)")
        if item["kind"] != "clip":
            if track["type"] != "video":
                add("track_type", [key], "titles and solids go on video tracks")
            continue
        source = sources.get(item.get("source"))
        if source is None:
            add("unknown_reference", [key], "a clip needs a declared source")
            continue
        if track["type"] == "video" and source.get("has_video") is False:
            add("track_type", [key], "a video clip needs a source with picture")
        if track["type"] == "video" and source.get("variable") is True:
            add("variable_rate", [key], "a variable-rate source has no exact frame addressing: transcode it to a constant rate first")
        if track["type"] == "audio" and source.get("has_audio") is False:
            add("track_type", [key], "an audio clip needs a source with sound")
        if track["type"] == "audio" and key not in merged and source.get("has_video") is not False:
            add("track_type", [key], "an audio clip needs an audio-only source, or a grouped video clip of the same file at the same in")
        speed, ramp, ramp_ok = item.get("speed", 1), item.get("ramp"), True
        if ramp:
            points = [(p["frame"], p["speed"]) for p in ramp]
            if speed != 1:
                add("ramp_speed", [key], "a speed ramp needs the item at speed 1")
            if points[0][0] != 0 or points[-1][0] != item["frames"] or any(b[0] <= a[0] for a, b in zip(points, points[1:])):
                add("ramp", [key], "a ramp starts at frame 0, ends at the item's last frame, and its frames increase")
                ramp_ok = False
            if partners.get(key):
                add("ramp_group", [key], "a grouped clip keeps its sound at its speed: move the sound apart or drop the ramp")
        if item.get("crop"):
            if track["type"] != "video":
                add("crop_target", [key], "a crop goes on a video clip")
            frames = [k["frame"] for k in item["crop"]]
            if frames[0] != 0 or any(b <= a for a, b in zip(frames, frames[1:])) or frames[-1] >= item["frames"]:
                add("crop", [key], "crop keys start at frame 0, increase, and stay inside the item")
            width, height = source.get("width"), source.get("height")
            if width is None or height is None:
                unknown.append({"item": key, "what": "crop bounds", "why": "the source picture size is not recorded"})
            elif any(k["x"] < 0 or k["y"] < 0 or k["x"] + k["width"] > width or k["y"] + k["height"] > height for k in item["crop"]):
                add("crop_bounds", [key], "a crop leaves the source picture")
        if ramp_ok:
            low, high = _consumed(item, rate)
            start_in = clocks.exact(item["in"])
            if start_in < 0:
                add("span_outside_source", [key], "the source starts before its first frame")
            stream = "audio_start" if track["type"] == "audio" else "video_start"   # a file time: the stream that item reads must already run
            slack = Fraction(1) / rate                                              # one frame: priming and rounding are not a gap
            if source.get(stream) is not None and start_in + slack < clocks.exact(source[stream]):
                add("span_before_stream", [key], f"the {stream[:-6]} of {item['source']} starts at {float(clocks.exact(source[stream])):.3f} s; "
                    f"the item reads from {float(start_in):.3f} s")
            if key in merged and source.get("audio_start") is not None and source.get("video_start") is not None:
                offset = clocks.exact(source["audio_start"]) - clocks.exact(source["video_start"])
                if abs(offset) > slack:
                    add("sync", [key, *partners.get(key, [])], f"the sound of {item['source']} starts {float(offset):.3f} s from its picture; one grouped "
                        "clip carries one offset: split the sound apart or pair clips of one offset")
            if "duration" not in source:
                unknown.append({"item": key, "what": "source end", "why": "the source length is not recorded"})
            else:
                end = clocks.exact(source["duration"])
                if start_in + low > end:
                    add("span_outside_source", [key], f"it reads to {float(start_in + low):.3f} s; the source holds {float(end):.3f} s")
                elif start_in + high > end:
                    unknown.append({"item": key, "what": "source end", "why": "a ramp's exact integral is not known from its bounds"})
        for effect in item.get("effects", []):
            unknown.append({"item": key, "what": f"effect {effect['plugin']}", "why": "a native effect is not checked by the plan"})
    by_track = {}
    for item in items.values():
        by_track.setdefault(item["track"], []).append(item)
    for track_key, members in by_track.items():
        members.sort(key=lambda m: (m["start"], m["id"]))
        for index, first in enumerate(members):
            first_end = first["start"] + first["frames"]
            for second in members[index + 1:]:
                if second["start"] >= first_end:
                    break
                overlap = first_end - second["start"]
                if overlap > first.get("fade_out", {}).get("frames", 0) or overlap > second.get("fade_in", {}).get("frames", 0):
                    add("overlap", [first["id"], second["id"]], f"{overlap} frames overlap on {track_key} without fades that cover them")
    gone = {c.get("item") for c in body.get("changes", []) if c["step"].get("action") == "delete_event"}   # what the plan itself deletes covers nothing
    picture = [(i["start"], i["start"] + i["frames"]) for i in items.values()
               if i["id"] not in gone and tracks.get(i["track"], {}).get("type") == "video" and tracks[i["track"]]["role"] in PICTURE_ROLES]
    gap_spans = []
    for gap in body.get("gaps", []):
        if gap["end"] <= gap["start"]:
            add("gap", [], f"a gap ends after it starts ({gap['start']} to {gap['end']})")
        else:
            gap_spans.append((gap["start"], gap["end"]))
    # A plan that only changes events already on the timeline describes no picture of its own: there is nothing to find uncovered.
    edits_only = body.get("changes") and not items
    for start, end in [] if edits_only else clocks.subtract((origin, length), clocks.merge(picture)):
        for part in clocks.subtract((start, end), gap_spans):
            near = [i["id"] for i in items.values() if i["start"] + i["frames"] == part[0] or i["start"] == part[1]]
            add("uncovered", near, f"no picture from frame {part[0]} to {part[1]} and no gap says so")
    for duck in body.get("ducks", []):
        track = tracks.get(duck["track"])
        if track is None or track["type"] != "audio":
            add("duck_track", [duck["track"]], "ducking lowers an audio track")
        for span in duck["speech"]:
            if not 0 <= span["start"] < span["end"] <= length:
                add("duck", [duck["track"]], "a speech span lies inside the timeline")
    for envelope in body.get("envelopes", []):
        track = tracks.get(envelope["track"])
        if track is None or track["type"] != "audio":
            add("envelope_track", [envelope["track"]], "an envelope belongs to an audio track")
        frames = [p["frame"] for p in envelope["points"]]
        if any(b <= a for a, b in zip(frames, frames[1:])) or frames[-1] > length:
            add("envelope", [envelope["track"]], "envelope frames increase and stay inside the timeline")
    for track in body["tracks"]:
        if "volume_db" in track and track["type"] != "audio":
            add("track_type", [track["key"]], "a volume belongs to an audio track")
    cues = body.get("subtitles", {}).get("cues", [])
    for index, cue in enumerate(cues):
        if not 0 <= cue["start"] < cue["end"] <= length:
            add("subtitle", [], f"cue {index} lies outside the timeline or ends before it starts")
        if index and cue["start"] < cues[index - 1]["start"]:
            add("subtitle_order", [], f"cue {index} is out of order")
        elif index and cue["start"] < cues[index - 1]["end"]:
            add("subtitle_overlap", [], f"cue {index} overlaps the cue before it")
    for marker in body.get("markers", []):
        if not 0 <= marker["frame"] <= length or ("end" in marker and not marker["frame"] < marker["end"] <= length):
            add("marker", [], f"marker at frame {marker['frame']} lies outside the timeline")
    change_ids = [c["id"] for c in body.get("changes", [])]
    for change_id in {c for c in change_ids if change_ids.count(c) > 1}:
        add("duplicate_id", [change_id], "two changes share an id")
    for change in body.get("changes", []):
        # The picture above is the plan's own less what it deletes; any other change runs in VEGAS, so its effect on coverage is not checked here.
        unknown.append({"item": change.get("item") or change["id"], "what": "native change", "why": f"{change['step'].get('action')} runs in VEGAS: "
                        "its effect on picture coverage and timing is not checked by the plan"})
        if change.get("item") and change["item"] not in items and change["item"] not in tracks:
            add("unknown_reference", [change["id"]], f"change {change['id']} names an unknown item")
        if change["step"].get("action") not in BATCH_ACTIONS:
            add("change", [change["id"]], "a change is a batch edit action of vegas_batch")
        else:   # the step is the batch schema's own: an unknown field is refused here, at store, not sent to VEGAS
            try:
                validate_step([change["step"]], 0, ZERO)
            except ToolError as error:
                add("change", [change["id"]], f"change {change['id']} is not a valid batch step: {error}")
    if ws is not None:
        for entry in _input_stale(ws, body):
            add("stale_input", [entry["input"]], entry["why"])
    return {"ok": not problems, "problems": problems, "unknown": unknown}


def _refusal(prefix, problems):
    shown = "; ".join(f"{p['code']} {','.join(p['items'][:4])}: {p['message']}" for p in problems[:5])
    return f"{prefix}. {len(problems)} problem(s): {shown}"


def _wire(step):
    """The step as the connector receives it: duck and subtitles expanded the way Bridge._vegas_params expands them."""
    args = {key: value for key, value in step.items() if key != "action"}
    if step["action"] == "set_audio" and "duck" in args:
        from .ducking import envelope
        points, _info = envelope(args.pop("duck"))
        args.update(envelope=points, trim_to_project=True)
    elif step["action"] == "add_subtitles":
        from .subtitles import connector_params
        args = connector_params(args)[0]
    return {"action": step["action"], "params": args}


def _paths(params):
    return [item["path"] for key in ("clips", "items") for item in params.get(key, []) if isinstance(item, dict) and "path" in item]


def _guard(paths):
    """Bytes a request adds for its media files: a file guard and a media fact each, both with the path text (plus fixed fields)."""
    return sum(2 * len(json.dumps(path, ensure_ascii=False)) + 300 for path in paths)


def _wire_bytes(wire_steps):
    return OVERHEAD + sum(len(json.dumps(step, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")) + 1
                          + _guard(_paths(step["params"])) for step in wire_steps)


def _fill(value, resolve):
    if isinstance(value, (Ref, TrackRef)):
        return resolve(value)
    if isinstance(value, dict):
        return {key: _fill(item, resolve) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, resolve) for item in value]
    return value


def _estimate(value):
    return "9" * 19 if isinstance(value, Ref) else 999999


def _point(point, rate):
    return {"time": _sec(point["frame"], rate), "speed": point["speed"], **({"curve": point["curve"]} if "curve" in point else {})}


def _event_steps(item, ref, rate, merged_audio, merged_video):
    """The per-event steps of one item, in the order they must run after its event exists."""
    steps, edit = [], {}
    if "mute" in item:
        edit["mute"] = item["mute"]
    if "gain_db" in item:
        edit["gain_db"] = item["gain_db"]
    if "event_id" in item:   # an event already on the timeline is placed where the plan says: a move is this edit, and the readback checks it
        edit.update(start=_sec(item["start"], rate), duration=_sec(item["frames"], rate))
        if "in" in item:
            edit["offset"] = float(clocks.exact(item["in"]))
    for side, fade in (("in", item.get("fade_in")), ("out", item.get("fade_out"))):
        if not fade:
            continue
        if fade.get("frames") and (item["kind"] != "clip" or merged_audio or "event_id" in item):   # other clips take their fades when VEGAS adds them
            edit[f"fade_{side}"] = _sec(fade["frames"], rate)
        if "curve" in fade:
            edit[f"fade_{side}_curve"] = fade["curve"]
    if edit:
        steps.append({"action": "edit_event", "event_id": ref, **edit})
    speed = item.get("speed", 1)
    if speed != 1 and not merged_audio:   # the sound of a merged pair follows its video through include_group
        step = {"action": "set_event_speed", "event_id": ref, "rate": speed}
        if merged_video:
            step["include_group"] = True
        steps.append(step)
    if item.get("ramp"):
        steps.append({"action": "set_event_velocity", "event_id": ref, "points": [_point(p, rate) for p in item["ramp"]]})
    if item.get("crop"):
        step = {"action": "set_event_motion", "event_id": ref, "keyframes": [
            {"time": _sec(k["frame"], rate), "x": k["x"], "y": k["y"], "width": k["width"], "height": k["height"],
             **({"interpolation": k["interpolation"]} if "interpolation" in k else {})} for k in item["crop"]]}
        if item.get("crop_replaces"):
            step["replace"] = True
        steps.append(step)
    for side, fade in (("in", item.get("fade_in")), ("out", item.get("fade_out"))):
        if fade and fade.get("transition") and fade.get("frames"):
            step = {"action": "set_transition", "event_id": ref, "side": side, "plugin": fade["transition"], "duration": _sec(fade["frames"], rate)}
            if "preset" in fade:
                step["preset"] = fade["preset"]
            steps.append(step)
    for effect in item.get("effects", []):
        steps.append({"action": "add_effect", "event_id": ref, "plugin": effect["plugin"],
                      **{key: effect[key] for key in ("preset", "parameters") if key in effect}})
    return steps


def _records(body):
    """The plan as ordered step records {tpl, items, phase}: tpl holds Ref and TrackRef placeholders, creator maps an item to the record that made it."""
    rate = clocks.rate(body["timeline"]["rate"])
    tracks = {t["key"]: t for t in body["tracks"]}
    sources = {s["key"]: s for s in body["sources"]}
    items = {i["id"]: i for i in body["items"]}
    groups, merged, video_of = {}, {}, {}
    for item in body["items"]:
        if "group" in item:
            groups.setdefault(item["group"], []).append(item)
    for members in groups.values():
        video = [m for m in members if m["kind"] == "clip" and tracks[m["track"]]["type"] == "video"]
        audio = [m for m in members if m["kind"] == "clip" and tracks[m["track"]]["type"] == "audio"]
        if len(video) == 1 and len(audio) == 1 and video[0]["source"] == audio[0]["source"] and clocks.exact(video[0]["in"]) == clocks.exact(audio[0]["in"]):
            merged[audio[0]["id"]] = video[0]["id"]
            video_of[video[0]["id"]] = audio[0]["id"]
    recs, creator, notes = [], {}, []

    def make(tpl, item_ids, phase, creates=None):
        recs.append({"tpl": tpl, "items": list(item_ids), "phase": phase})
        for owner, number in (creates or {}).items():
            creator[owner] = (len(recs) - 1, number)

    entries = []
    for item in body["items"]:
        if item["kind"] != "clip" or item["id"] in merged or "event_id" in item:
            continue
        track, source = tracks[item["track"]], sources[item["source"]]
        clip = {"path": source["path"], "start": _sec(item["start"], rate), "duration": _sec(item["frames"], rate), "offset": float(clocks.exact(item["in"]))}
        owners = [item["id"]]
        if track["type"] == "video":
            mate = video_of.get(item["id"])
            clip.update(video_track=track["order"], include_audio=mate is not None)
            if mate:
                clip["audio_track"] = tracks[items[mate]["track"]]["order"]
                owners.append(mate)
        else:
            clip.update(audio_track=track["order"], include_audio=True)
        fade = item.get("fade_in", {})
        if fade.get("frames"):
            clip["fade_in"] = _sec(fade["frames"], rate)
        fade = item.get("fade_out", {})
        if fade.get("frames"):
            clip["fade_out"] = _sec(fade["frames"], rate)
        entries.append((clip, owners))
    chunks, current = [], []
    for entry in entries:   # at most 32 clip entries and 64 item ids per add_clips step
        if current and (len(current) >= 32 or sum(len(o) for _, o in current) + len(entry[1]) > STEPS):
            chunks.append(current)
            current = []
        current.append(entry)
    if current:
        chunks.append(current)
    for chunk in chunks:
        clips, creates, ids = [], {}, []
        for clip, owners in chunk:
            clips.append(clip)
            for owner in owners:
                creates[owner] = len(creates)   # reply order: each clip's video event, then its audio event
                ids.append(owner)
        make({"action": "add_clips", "clips": clips}, ids, "clips", creates)
    if any(item["kind"] == "clip" for item in body["items"]):
        notes.append("add_clips takes each clip's events in reply order, video then audio: check this on the first live unit")
    for item in body["items"]:
        if item["kind"] == "clip" or "event_id" in item:
            ref = item["event_id"] if "event_id" in item else Ref(item["id"])
            for step in _event_steps(item, ref, rate, item["id"] in merged, item["id"] in video_of):
                partner = [video_of[item["id"]]] if step.get("include_group") else []   # include_group also moves the audio event: name it
                make(step, [item["id"], *partner], "events")
    for change in body.get("changes", []):
        make(change["step"], [change.get("item") or change["id"]], "changes")
    for track in body["tracks"]:
        if track["type"] == "audio" and "volume_db" in track:
            make({"action": "set_audio", "track_index": TrackRef(track["key"]), "volume_db": track["volume_db"]}, [track["key"]], "track")
    for duck in body.get("ducks", []):
        step = {"action": "set_audio", "track_index": TrackRef(duck["track"]), "duck": {
            "speech": [{"start": _sec(s["start"], rate), "end": _sec(s["end"], rate)} for s in duck["speech"]],
            **{key: duck[key] for key in ("depth_db", "attack", "hold", "release") if key in duck}}}
        if duck.get("replaces"):
            step["replace_envelope"] = True
        make(step, [duck["track"]], "track")
    for envelope in body.get("envelopes", []):
        step = {"action": "set_audio", "track_index": TrackRef(envelope["track"]),
                "envelope": [{"time": _sec(p["frame"], rate), "volume_db": p["volume_db"]} for p in envelope["points"]]}
        if envelope.get("replaces"):
            step["replace_envelope"] = True
        make(step, [envelope["track"]], "track")
    for item in body["items"]:
        if item["kind"] in ("title", "solid") and "event_id" not in item:
            step = {"action": "add_generated", "kind": "text" if item["kind"] == "title" else "solid", "start": _sec(item["start"], rate),
                    "duration": _sec(item["frames"], rate), "video_track": tracks[item["track"]]["order"],
                    **{key: item[key] for key in ("text", "font", "size") if key in item}}
            if item["kind"] == "solid":           # VEGAS's own default is white: a plan that says nothing means a black picture
                step["parameters"] = [{"name": "Color", "color": item.get("color", [0, 0, 0, 1])}]
            make(step, [item["id"]], "titles", {item["id"]: 0})
            for event_step in _event_steps(item, Ref(item["id"]), rate, False, False):
                make(event_step, [item["id"]], "titles")
    subtitles = body.get("subtitles", {})
    if subtitles.get("cues"):
        step = {"action": "add_subtitles", "cues": [{"start": _sec(c["start"], rate), "end": _sec(c["end"], rate), "text": c["text"]} for c in subtitles["cues"]]}
        style = subtitles.get("style")
        if style is not None:
            if not isinstance(style, dict) or {"action", "cues"} & style.keys():
                raise ToolError("subtitles.style must be an object of add_subtitles fields (not action or cues)")
            step.update(style)
        make(step, ["subtitles"], "titles")
    markers = body.get("markers", [])
    if markers:
        marks = [{"time": _sec(m["frame"], rate), **({"label": m["label"]} if "label" in m else {})} for m in markers if "end" not in m]
        regions = [{"start": _sec(m["frame"], rate), "duration": _sec(m["end"] - m["frame"], rate), **({"label": m["label"]} if "label" in m else {})}
                   for m in markers if "end" in m]
        make({"action": "set_markers", **({"markers": marks} if marks else {}), **({"regions": regions} if regions else {})}, ["markers"], "titles")
    notes.append("track-wide steps use absolute track indices read from a fresh get_project: they start a unit after the clips")
    notes.append("add_subtitles and add_generated may add tracks, so they run last; ANCHOR, purpose and confidence are planning notes, never sent")
    return recs, creator, notes


def _weight(rec):
    filled = _fill(rec["tpl"], _estimate)
    wire = _wire(filled)
    return len(json.dumps(wire, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")) + 1 + _guard(_paths(wire["params"]))


def _pack(recs):
    """Units as lists of record numbers: at most 64 steps and 256 KiB of request, sized with placeholders so a binding never moves a boundary."""
    units, current, total, placed = [], [], 0, False
    for index, rec in enumerate(recs):
        weight = _weight(rec)
        if OVERHEAD + weight > BYTES:
            raise ToolError(f"{rec['tpl']['action']} for {', '.join(rec['items'][:3])} is {weight} bytes; one VEGAS request holds {BYTES - OVERHEAD} bytes "
                            "of steps. Split those items into two plan items (fewer cues, clips or points per step). Nothing was compiled.")
        if current and (len(current) >= STEPS or OVERHEAD + total + weight > BYTES or (rec["phase"] == "track" and placed)):
            units.append(current)
            current, total, placed = [], 0, False
        current.append(index)
        total += weight
        placed = placed or rec["phase"] in ("clips", "titles")
    if current:
        units.append(current)
    return units


def _track_index(key, track, marks, context):
    if context is not None:   # a fresh read: the typed position among the project's own tracks
        typed = sorted(t["track_index"] for t in context["tracks"] if t["type"] == track["type"] and not t.get("adjustment"))
        return typed[track["order"]] if track["order"] < len(typed) else None
    bound = marks["tracks"].get(key, {}).get("track_index")
    return None if bound is None else int(bound)


def _unit(number, members, recs, creator, tracks, marks, context):
    local = {rec: position for position, rec in enumerate(members)}
    needs = []

    def resolve(value):
        if isinstance(value, Ref):
            owner, count = creator[value.item]
            if owner in local:
                return f"${local[owner]}.{count}"
            bound = marks["items"].get(value.item, {}).get("event_id")
            if bound is not None:
                return str(bound)
            needs.append({"item": value.item, "kind": "event"})
            return "0"
        index = _track_index(value.key, tracks[value.key], marks, context)
        if index is None:
            needs.append({"item": value.key, "kind": "track"})
            return 0
        return index

    creates = {item: [local[owner], count] for item, (owner, count) in creator.items() if owner in local}
    unit = {"index": number, "after": list(range(number)), "undo": "one entry", "creates": creates,
            "step_items": [recs[rec]["items"] for rec in members]}
    raw = [_fill(recs[rec]["tpl"], resolve) for rec in members]
    if needs:
        seen, unique = set(), []
        for need in needs:
            if (need["item"], need["kind"]) not in seen:
                seen.add((need["item"], need["kind"]))
                unique.append(need)
        unit.update(steps=[], provisional=True, pending=len(members), needs_bindings=unique, steps_sha256=None, bytes=None)
        return unit
    steps = [validate_step(raw, position, ZERO) for position in range(len(raw))]
    size = _wire_bytes([_wire(step) for step in steps])
    if size > BYTES:
        raise ToolError(f"unit {number} is {size} bytes; one VEGAS request holds {BYTES}. Nothing was compiled.")
    unit.update(steps=steps, provisional=False, pending=0, needs_bindings=[], steps_sha256=_digest(steps), bytes=size)
    return unit


def _item_marks(items):
    """Item bindings as {event_id}: a unit's record keeps the bare id, a caller's binding names it as an object."""
    return {key: value if isinstance(value, dict) else {"event_id": value} for key, value in (items or {}).items()}


def _bindings(value):
    value = value or {}
    return {"items": _item_marks(value.get("items")), "tracks": dict(value.get("tracks") or {})}


def compile_plan(plan, bindings=None, context=None):
    """Units of guarded vegas_batch steps for a valid plan: {units, total_steps, notes}. Reads nothing from VEGAS.

    bindings: {items: {item: {event_id}}, tracks: {track: {track_index}}} from finished units. context: a fresh get_project summary
    ({tracks: [{track_index, type, adjustment?}]}). A step that needs a value not given is kept back (its unit is provisional), never guessed.
    """
    body = _body(plan)
    report = validate_plan(body)
    if not report["ok"]:
        raise ToolError(_refusal("The plan is not valid, so nothing was compiled", report["problems"]))
    recs, creator, notes = _records(body)
    tracks = {t["key"]: t for t in body["tracks"]}
    marks = _bindings(bindings)
    units = [_unit(number, members, recs, creator, tracks, marks, context) for number, members in enumerate(_pack(recs))]
    return {"units": units, "total_steps": len(recs), "notes": notes}


def executions(ws, plan):
    """Every execution document of a plan's lineage, whichever version is named: [(id, document, superseded)], in journal order."""
    root = _lineage(ws, plan)
    found = []
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: pair[1].get("seq") or 0):
        if info.get("type") != "execution":
            continue
        doc, modified = ws.read(doc_id, info)
        if doc is not None and not modified and doc.get("plan") == root:
            found.append((doc_id, doc, "superseded_by" in info))
    return found


def _lineage(ws, plan_id):
    docs, current = ws.index(), plan_id
    while "supersedes" in docs.get(current, {}):
        current = docs[current]["supersedes"]
    return current


def _head(ws, doc_id):
    docs = ws.index()
    while "superseded_by" in docs.get(doc_id, {}):
        doc_id = docs[doc_id]["superseded_by"]
    return doc_id


def _completed(ws, root):
    """(unit, bindings) of every completed unit of a plan lineage, in unit order."""
    found = [(doc["unit"], doc.get("bindings", {})) for _, doc, superseded in executions(ws, root) if not superseded and doc.get("state") == "completed"]
    return sorted(found, key=lambda pair: pair[0])


def _merged(pairs, extra=None):
    marks = {"items": {}, "tracks": {}}
    for _, bindings in pairs:
        marks["items"].update(_item_marks(bindings.get("items")))
        marks["tracks"].update(bindings.get("tracks", {}))
    if extra:
        marks["items"].update(_item_marks(extra.get("items")))
        marks["tracks"].update(extra.get("tracks") or {})
    return marks


def _lineage_units(ws, root, body, context=None, extra=None):
    """The plan's units, each compiled from the bindings of the units before it only: a unit's steps never change when a later unit runs."""
    done = _completed(ws, root)
    count = len(compile_plan(body, _merged(done, extra), context)["units"])
    return [compile_plan(body, _merged([pair for pair in done if pair[0] < number], extra), context)["units"][number] for number in range(count)]


def _states(ws, root, units):
    heads = {}
    for doc_id, doc, superseded in executions(ws, root):
        if not superseded:
            heads[(doc["unit"], doc["steps_sha256"])] = (doc_id, doc)
    rows, before_done = [], True
    for unit in units:
        head = None if unit["provisional"] else heads.get((unit["index"], unit["steps_sha256"]))
        if head:
            state = head[1]["state"]
        elif not before_done:
            state = "blocked"
        elif unit["provisional"]:
            state = "provisional"
        else:
            state = "ready"
        rows.append({"index": unit["index"], "state": state, "execution": head[0] if head else None, "job_id": head[1].get("job_id") if head else None})
        before_done = before_done and state == "completed"
    return rows


def _next(rows):
    for row in rows:
        state = row["state"]
        if state == "completed":
            continue
        if state == "ready":
            return f"preview unit {row['index']}, then apply it with the returned preview_id"
        if state == "unknown" and not row["job_id"]:
            return f"unit {row['index']} has no recorded job: read the project and the undo list before anything else; it is never resent"
        if state in ("submitted", "interrupted", "unknown"):
            return f"reconcile execution {row['execution']} (job {row['job_id']}); never resubmit the unit"
        if state == "failed":
            return f"unit {row['index']} failed: read its execution error and get_project; a new plan version is needed"
        if state == "refused":
            return f"unit {row['index']} was refused before it was queued (nothing ran): preview it again, then apply it"
        if state == "provisional":
            return f"unit {row['index']} needs bindings from earlier units: apply those first, then compile again"
        return f"unit {row['index']} waits for the units before it"
    return "every unit is completed and read back"


def _required_protection(call, body, project):
    required = set(body.get("protections", []))
    if not required:
        return {}
    if not protection.connector_confirms(call.bridge.status()):
        raise ToolError("The plan requires enforced protection. Check the connector and bind the policy. Nothing was queued.")
    state = protection._tell(call, "protection_status", {"project_token": project["project_token"], "expected_revision": project["revision"]})
    generation = state.get("generation")
    bound = protection._bound(call, generation)
    if state.get("state") != "enforced" or state.get("workspace") != call.ws.id or not bound or not _matches_project(project, state, project["revision"]):
        raise ToolError("The required protection is not bound to this project and workspace. Nothing was queued.")
    active = {r["id"] for r in state["rules"] if r.get("intact") is True}
    policy, info = call.document(bound, "protection")
    if "superseded_by" in info:
        raise ToolError("The required protection was superseded. Bind its successor. Nothing was queued.")
    if active and all(rule["id"] in active for rule in policy["rules"]):
        active.add(bound)
    missing = required - active
    if missing:
        raise ToolError(f"Missing protection: {', '.join(sorted(missing))}. Nothing was queued.")
    return {"expected_protection": generation}


def _preview_id(bridge, steps, token, revision, exception=None, **required):
    """The id Bridge gives the same steps and guards: a dry run and an edit with it refer to one set of steps."""
    expanded = [{"action": step["action"], "params": _wire(step)["params"]} for step in steps]
    paths = Bridge._step_paths(expanded)
    guards = {"expected_revision": revision, "project_token": token, **required, **({"protection_exception": exception} if exception else {})}
    files = Bridge._file_guards(paths) if paths else []
    if files:
        guards["file_guards"] = files
    return Bridge._preview_id(expanded, guards)


def _await(call, receipt):
    if receipt.get("state") in ("completed", "failed"):
        return receipt
    return call.bridge.wait(receipt["job_id"], READ_WAIT, 0.05)


def _path_key(path):
    return None if path is None else os.path.normcase(os.path.normpath(str(path)))


def _project(call):
    status =_await(call, call.bridge.call("vegas_get_project", {"summary": True}))
    if status.get("state") != "completed" or not isinstance(status.get("result"), dict):
        raise ToolError(f"VEGAS did not return the project ({status.get('state')}): {status.get('error', 'no detail')}. Nothing was queued.")
    result = status["result"]
    path = result.get("path") if isinstance(result.get("path"), str) else None   # None for a project that was never saved
    return {"project_token": result.get("project_token"), "revision": result.get("revision"), "project_path": path,
            "tracks": [{"track_index": t["track_index"], "type": t["type"], "adjustment": bool(t.get("adjustment", False))} for t in result.get("tracks", [])]}


def _matches_project(record, project, revision):
    """The same open project at that revision. Its token names it: a new one is given when a project is opened or made, not when it is saved."""
    return bool(revision and record.get("project_token") and project.get("project_token") == record["project_token"] and project.get("revision") == revision)


def _continuation(call, rows, unit_no, project, seen=None):
    """A unit goes on from the project the preceding one left. seen: a changed revision the caller looked at first (after_change)."""
    if unit_no and rows[unit_no - 1]["state"] == "completed":
        prior = call.document(rows[unit_no - 1]["execution"], "execution")[0]
        if project.get("project_token") != prior["project_token"]:
            raise ToolError("This is not the project session the preceding unit ran in: another project is open, or it was opened again and its events have "
                            "new ids. Store a new plan for what remains. Nothing was queued.")
        now = project.get("revision")
        if now != prior.get("revision_after") and (not now or now != seen):
            raise ToolError(f"The project changed after the preceding unit (revision {prior.get('revision_after')}, now {now}): the rest of the plan may no "
                            f"longer fit its tracks and frames. Look at the timeline; if it still fits, preview unit {unit_no} with after_change {now}. Nothing was queued.")


def _plan(call, plan_id):
    document, info = call.document(plan_id, "edit_plan")
    if "superseded_by" in info:
        raise ToolError(f"{plan_id} is superseded by {info['superseded_by']}; work from the newer version.")
    return _body(document)


def _track_map(body, project):
    typed = {kind: sorted(t["track_index"] for t in project["tracks"] if t["type"] == kind and not t["adjustment"]) for kind in ("video", "audio")}
    return {t["key"]: {"track_index": typed[t["type"]][t["order"]]} for t in body["tracks"] if t["order"] < len(typed[t["type"]])}


def _made(step):
    """The events a step made, in reply order: add_clips lists them as event_ids; add_generated answers its one event as event_id."""
    if isinstance(step.get("event_ids"), list):
        return step["event_ids"]
    return [step["event_id"]] if step.get("event_id") is not None else []


def _events(result, creates):
    """Event ids of the events a unit made: step i's events, in reply order (picture then sound of each clip)."""
    steps = result.get("steps") if isinstance(result.get("steps"), list) else []
    found, missing = {}, []
    for item, (position, number) in creates.items():
        try:
            found[item] = str(_made(steps[position])[number])
        except (IndexError, KeyError, TypeError, AttributeError):
            missing.append(item)
    return found, missing


def _actions(head):
    """Per plan item, the actions of this unit's steps that name it: a readback checks only what those steps set."""
    found = {}
    for names, action in zip(head["step_items"], head["step_actions"]):
        for item in names:
            found.setdefault(item, set()).add(action)
    return found


def _readback(call, body, events, actions, head, revision):
    """Rereads the events the unit made and compares what its steps set: start, length and source always; speed, mute and fades only
    when a step of this unit sets them (a later unit may set the speed of an event this unit created)."""
    rate = clocks.rate(body["timeline"]["rate"])
    sources = {s["key"]: s for s in body["sources"]}
    wanted = {}
    for item in body["items"]:
        if item["id"] not in actions or item["id"] not in events:
            continue
        mine = actions[item["id"]]
        want = {"start": _sec(item["start"], rate), "duration": _sec(item["frames"], rate)}
        if item["kind"] == "clip":
            want.update(path=sources[item["source"]]["path"], offset=float(clocks.exact(item["in"])))
        if "set_event_speed" in mine:
            want["playback_rate"] = item.get("speed", 1)
        if "edit_event" in mine and "mute" in item:
            want["mute"] = item["mute"]
        for side in ("in", "out"):
            fade = item.get(f"fade_{side}", {})
            if fade.get("frames") and ("edit_event" in mine or item["kind"] == "clip" and "add_clips" in mine):
                want[f"fade_{side}"] = _sec(fade["frames"], rate)
        wanted[item["id"]] = want
    actual = {}
    ids = sorted({events[item] for item in wanted})
    for start in range(0, len(ids), 100):
        status = _await(call, call.bridge.call("vegas_get_project", {"event_ids": ids[start:start + 100],
                        "project_token": head["project_token"], "expected_revision": revision}))
        result = status.get("result") or {}
        if status["state"] not in ("completed", "failed"):
            raise ToolError("VEGAS is busy. Reconcile the submitted batch later.")
        if status["state"] != "completed" or not _matches_project(head, {**result, "project_path": result.get("path")}, revision):
            return None
        for track in result.get("tracks", []):
            for event in track.get("events", []):
                actual[str(event.get("event_id"))] = event
    checked, mismatched, unverified = 0, [], []
    for item, want in wanted.items():
        event = actual.get(events[item])
        if event is None:
            mismatched.append({"item": item, "field": "event", "why": "not in the project"})
            continue
        for field, value in want.items():
            if field not in event:
                unverified.append({"item": item, "field": field})
                continue
            got = event[field]
            if field == "path":
                same = os.path.normcase(str(got)) == os.path.normcase(str(value))
            elif field == "mute":
                same = got == value
            else:
                same = got is not None and abs(float(got) - float(value)) <= (1e-6 if field == "playback_rate" else TICK + 1e-9)
            checked += 1
            if not same:
                mismatched.append({"item": item, "field": field, "expected": value, "actual": got})
    return {"checked": checked, "mismatched": mismatched[:20], "mismatched_total": len(mismatched),
            "unverified": unverified[:20], "unverified_total": len(unverified)}


def _settle(call, body, head_id, status):
    """Writes the superseding execution record for what the job reached. Returns (execution id, state)."""
    head = call.document(head_id, "execution")[0]
    base = {key: head[key] for key in BASE_KEYS if key in head}
    job = head.get("job_id")
    if status.get("state") == "completed":
        result = status.get("result") if isinstance(status.get("result"), dict) else {}
        events, missing = _events(result, head["bindings"]["creates"])
        actions = _actions(head)
        events.update({item["id"]: str(item["event_id"]) for item in body["items"] if "event_id" in item and item["id"] in actions})
        try:
            revision = result.get("revision")
            valid = (revision and result.get("project_token") == head["project_token"]
                     and result.get("revision_before") == head["revision_before"])
            readback = _readback(call, body, events, actions, head, revision) if valid else None
            project = _project(call) if readback is not None else None
        except ToolError:
            # The batch ran, and VEGAS is busy with its own work (the peaks of a long recording take minutes): what it holds is read later,
            # by reconcile. Until then the unit is neither completed nor free to run again.
            return head_id, head["state"]
        if project is None or not _matches_project(head, project, revision):
            fields = {**base, "state": "unknown", "job_id": job, "undo": "refused",
                      "error": "The batch ran but its project and revision could not be verified. Inspect the project. Never resubmit."}
            return call.put("execution", fields, supersedes=head_id)["id"], "unknown"
        tracks = _track_map(body, project)
        ok = not missing and not readback["mismatched"] and not readback["unverified_total"]   # a field VEGAS did not report is unknown, not verified
        fields = {**base, "job_id": job, "state": "completed" if ok else "unknown", "undo": "available",
                  "bindings": {"items": events, "tracks": tracks}, "readback": readback}
        if isinstance(result.get("revision"), str):
            fields["revision_after"] = result["revision"]
        if not ok:
            fields["error"] = (f"{len(missing)} created event(s) not named by the reply; {readback['mismatched_total']} readback difference(s); "
                               f"{readback['unverified_total']} supported field(s) not reported (not verified): inspect the project before any later unit")
    elif status.get("state") == "failed":
        result = status.get("result") if isinstance(status.get("result"), dict) else {}
        try:
            now = _project(call)
        except ToolError:
            now = None
        clean = now is not None and _matches_project(head, now, head["revision_before"])
        note = ("the project is back at its revision before the batch" if clean else
                "the project is NOT at its revision before the batch: inspect it before any later unit")
        fields = {**base, "job_id": job, "state": "failed" if clean else "unknown", "undo": "refused",
                  "error": f"{status.get('error') or 'the batch failed'} (rollback: {result.get('rollback') or 'not reported'}; {note})"[:4000]}
    else:
        state = "interrupted" if status.get("connector_state") == "interrupted" else "submitted"
        if state == head["state"]:
            return head_id, state
        fields = {**base, "job_id": job, "state": state}
        if state == "interrupted":
            fields["error"] = "the connector was interrupted: poll the job or restart VEGAS, and never resubmit"
    new_id = call.put("execution", fields, supersedes=head_id)["id"]
    return new_id, fields["state"]


def _refuse_assets(call, body, unit):
    """Refuses a unit that uses a file the asset decisions do not allow; the refusal names the items and the way out."""
    items = {item for step in unit["step_items"] for item in step}
    blocked = [problem for problem in asset_problems(call, body) if items & set(problem["items"])]
    if blocked:
        raise ToolError(_refusal(f"Unit {unit['index']} uses a file its asset decisions do not allow", blocked) + ". Nothing was queued.")


def _find_preview(ws, plan_id, unit, sha, preview_id):
    """The newest preview with this id for this plan, unit and steps: a later forecast of the same steps replaces an earlier one."""
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") != "preview":
            continue
        doc, modified = ws.read(doc_id, info)
        if doc and not modified and doc.get("preview_id") == preview_id and doc.get("plan") == plan_id and doc.get("unit") == unit and doc.get("steps_sha256") == sha:
            return doc
    raise ToolError(f"No preview {preview_id} of unit {unit} for this plan and these steps. Run preview for the unit, then apply with its preview_id. Nothing was queued.")


def _decision(body, unit, protected):
    """The brief's decision a unit falls under: a protected change always needs the person; a repair plan's unit is a repair (the brief's
    repair delegation applies to it); a build plan's new cuts and sound are structure; a unit that changes an event already on the timeline
    is a revision (always the person's)."""
    if protected:
        return "protected_change"
    if body["purpose"] == "repair":
        return "repair"
    existing = {item["id"] for item in body["items"] if "event_id" in item} | {change.get("item") or change["id"] for change in body.get("changes", [])}
    if body["purpose"] != "build" or existing & {item for step in unit["step_items"] for item in step}:
        return "revision"
    return "structure"


def _authorize_policy(call, body, authorization, unit_no, decision):
    if not authorization.get("policy"):
        raise ToolError("authorization by policy names the policy id it relies on. Nothing was queued.")
    brief_id = body.get("inputs", {}).get("brief")
    if not brief_id:
        raise ToolError("A policy authorization needs the plan's brief (inputs.brief). Nothing was queued.")
    from . import brief
    verdict = brief.gate(call.document(brief_id, "brief")[0], decision)
    if not verdict.get("allowed"):
        raise ToolError(f"The brief does not allow unit {unit_no} under policy {authorization['policy']} ({decision}): {verdict.get('why')}. "
                        f"Needs: {verdict.get('needs')}. Nothing was queued.")


def _outstanding(ws, root, unit_no):
    """Refuses before any VEGAS read when an earlier job of this unit may still run (any version of the plan): the connector takes one job at
    a time, so a read would fail anyway, and the unit is never sent twice."""
    for doc_id, doc, superseded in executions(ws, root):
        if not superseded and doc["unit"] == unit_no and doc["state"] in ("submitted", "interrupted", "unknown"):
            raise ToolError(f"Unit {unit_no} was already submitted as execution {doc_id} (state {doc['state']}) and may still run: it is never sent "
                            "twice. Reconcile that execution instead.")


def _claim(ws, root, unit_no, sha):
    """The refused execution this submission supersedes (None when there is none). A unit with these steps that may have reached VEGAS is never sent again."""
    prior = None
    for doc_id, doc, superseded in executions(ws, root):
        if superseded or doc["unit"] != unit_no or doc["steps_sha256"] != sha:
            continue
        if doc["state"] != "refused":
            raise ToolError(f"Unit {unit_no} was already submitted with these steps as execution {doc_id} (state {doc['state']}): it is never sent "
                            "twice. Reconcile that execution instead.")
        prior = doc_id
    return prior


@contextmanager
def _exclusive(ws):
    """The workspace lock for one apply. A second applier that cannot get it in time is refused, and nothing it did was queued."""
    try:
        with ws.lock():
            yield
    except TimeoutError as error:
        raise ToolError("Another process is applying to this workspace. Nothing was queued. Read the status, then apply again if the unit is still ready.") from error


def apply_unit(call, plan_id, unit_no, preview_id, project_token, expected_revision, authorization, protection_exception=None):
    """Submit one unit once, after a matching preview and an explicit authorization. The execution is written before and after the job.

    The checks, the claim and the submission run under the workspace lock: a second process applying this unit waits there and then finds
    the claim. The job is waited for outside the lock, so a slow job never holds it.
    """
    if authorization.get("by") == "user" and not str(authorization.get("text", "")).strip():
        raise ToolError("authorization.text must quote the user's approval. Nothing was queued.")
    body = _plan(call, plan_id)
    root = _lineage(call.ws, plan_id)
    with _exclusive(call.ws):
        _outstanding(call.ws, root, unit_no)
        project = _project(call)
        if project["project_token"] != project_token or project["revision"] != expected_revision:
            raise ToolError("VEGAS's project changed since the preview (token or revision differs). Nothing was queued. Read the project and preview again.")
        problems = stale(call.ws, body)
        if problems:
            raise ToolError("An input is outdated: " + "; ".join(f"{p['input']}: {p['why']}" for p in problems[:5]) + ". Nothing was queued.")
        units = _lineage_units(call.ws, root, body, project)
        if not 0 <= unit_no < len(units):
            raise ToolError(f"The plan has {len(units)} unit(s); unit {unit_no} does not exist. Nothing was queued.")
        unit = units[unit_no]
        rows = _states(call.ws, root, units)
        earlier = [row["index"] for row in rows[:unit_no] if row["state"] != "completed"]
        if earlier:
            raise ToolError(f"Unit {earlier[0]} is not completed; units run in order. Nothing was queued.")
        if unit["provisional"]:
            raise ToolError(f"Unit {unit_no} needs bindings: {unit['needs_bindings'][:3]}. Apply the earlier units first. Nothing was queued.")
        prior = _claim(call.ws, root, unit_no, unit["steps_sha256"])   # a submitted unit is refused here, before anything is checked again
        _refuse_assets(call, body, unit)
        preview = _find_preview(call.ws, plan_id, unit_no, unit["steps_sha256"], preview_id)
        _continuation(call, rows, unit_no, project, preview.get("after_change"))
        if preview["project_token"] != project_token or preview["revision"] != expected_revision:
            raise ToolError("That preview was made for another project state. Nothing was queued. Preview the unit again.")
        if _path_key(preview.get("project_path")) != _path_key(project["project_path"]):   # a token alone does not name the project VEGAS has open
            raise ToolError("VEGAS has another project open than the one this preview was made for. Nothing was queued. Open the project and preview again.")
        if preview["verdict"] == "blocked":
            raise ToolError("The preview is blocked: fix the blocked step, then preview the unit again. Nothing was queued.")
        if preview["verdict"] == "partial" and not authorization.get("partial_ok"):
            raise ToolError(f"The preview is partial: {preview['forecast'].get('unverified_total', 0)} fact(s) are not verified yet (new media, for example). "
                            "Say so with authorization.partial_ok: true. Nothing was queued.")
        policy = preview.get("policy")
        covered = policy.get("exception") if isinstance(policy, dict) else None
        covered = isinstance(covered, dict) and covered.get("id") == protection_exception and covered.get("covers") is True
        if isinstance(policy, dict) and not policy.get("eligible", False) and not (protection_exception and covered):
            raise ToolError("The preview's protection policy is not eligible for this unit: a protected range is reached. Nothing was queued.")
        required = _required_protection(call, body, project)
        _check_sources(body)
        if _preview_id(call.bridge, unit["steps"], project_token, expected_revision, protection_exception, **required) != preview_id:
            raise ToolError("preview_id does not match the steps, media, protection exception or project now. Nothing was queued. Preview the unit again.")
        if authorization["by"] == "policy":
            protected = bool(protection_exception)      # an ineligible unit was refused above: only an exception lets one touch a protected range
            _authorize_policy(call, body, authorization, unit_no, _decision(body, unit, protected))
        base = {"plan": root, "version": plan_id, "unit": unit_no, "units": len(units), "steps_sha256": unit["steps_sha256"], "step_items": unit["step_items"],
                "step_actions": [step["action"] for step in unit["steps"]], "project_token": project_token, "revision_before": expected_revision,
                "preview_id": preview_id, "authorized": authorization, "reported_by": "agent", "verdict": preview["verdict"], "bindings": {"creates": unit["creates"]},
                **({"protection_exception": protection_exception} if protection_exception else {}),
                **({"project_path": project["project_path"]} if project["project_path"] else {})}
        head = put_server_locked(call.ws, "execution", {**base, "state": "submitted", **({"supersedes": prior} if prior else {})}, call.author)["id"]
        args = {"steps": unit["steps"], "project_token": project_token, "expected_revision": expected_revision, "preview_id": preview_id, **required,
                **({"protection_exception": protection_exception} if protection_exception else {})}
        try:
            receipt = call.bridge.call("vegas_batch", args)
        except (ToolError, OSError, ValueError, TypeError) as error:
            # Refused before anything was queued (a bare "Another agent is submitting" included): nothing ran, so it may be tried again
            refused = isinstance(error, ToolError) and ("nothing was queued" in str(error).lower() or str(error).startswith("Another agent is submitting"))
            head = put_server_locked(call.ws, "execution", {**base, "state": "refused" if refused else "unknown", **({"undo": "refused"} if refused else {}),
                                                            "error": str(error)[:4000], "supersedes": head}, call.author)["id"]
            if refused:
                raise ToolError(f"Unit {unit_no} was not run: {error} (execution {head}). Nothing ran: preview and apply it again.") from None
            raise ToolError(f"Unit {unit_no}'s outcome is unknown: the request may have reached VEGAS without a job id ({error}). Read the project "
                            f"and the undo list before anything else; it is never resent (execution {head}).") from None
    if call.wait > 0 and receipt.get("state") == "pending":
        try:
            receipt = call.bridge.merged(receipt, call.bridge.wait(receipt["job_id"], call.wait, 0.1, stop_on_approval=True))
        except (ToolError, OSError, ValueError, TypeError):
            pass   # the job is queued and keeps its id: reconcile reads its end
    head = call.put("execution", {**base, "state": "submitted", "job_id": receipt["job_id"]}, supersedes=head)["id"]
    if receipt.get("state") in ("completed", "failed") or receipt.get("connector_state") == "interrupted":
        head, state = _settle(call, body, head, receipt)
    else:
        state = "submitted"
    return {"execution": head, "unit": unit_no, "state": state, "job_id": receipt["job_id"],
            "next": "reconcile this execution to read the job's end; never resubmit" if state != "completed" else "continue with the next unit"}


def _reconcile(call, execution_id):
    head_id = _head(call.ws, execution_id)
    head = call.document(head_id, "execution")[0]
    if head["state"] == "refused":
        return {"execution": head_id, "state": "refused", "next": "nothing ran: preview the unit again, then apply it"}
    if head["state"] in ("completed", "failed"):
        return {"execution": head_id, "state": head["state"], "next": "terminal: nothing to poll"}
    if not head.get("job_id"):
        raise ToolError("This execution has no job id: the connector's answer was lost before one was recorded. Read the project and the undo "
                        "list; CutBridge never resends the unit. Nothing was changed.")
    status = call.bridge.job_status(head["job_id"])
    if status.get("state") in ("pending", "running") and status.get("connector_state") != "interrupted":
        return {"execution": head_id, "state": "submitted", "job_id": head["job_id"], "next": "poll again later; never resubmit"}
    body = _body(call.document(head["version"], "edit_plan")[0])
    new_id, state = _settle(call, body, head_id, status)
    if state == "submitted":
        return {"execution": new_id, "state": state, "job_id": head["job_id"],
                "next": "the batch ran and VEGAS cannot be read yet (it is busy): reconcile again later; never resubmit"}
    return {"execution": new_id, "state": state, "job_id": head["job_id"],
            "next": "continue with the next unit" if state == "completed" else "inspect the execution before any further unit"}


def new_plan(call, plan, supersedes=None):
    """Store a valid plan as a new document (a new version of supersedes). Refuses an invalid plan or a superseded one."""
    body = _body(plan)
    report = validate_plan(body, call.ws)
    if not report["ok"]:
        raise ToolError(_refusal("Nothing was stored", report["problems"]))
    if supersedes:
        _plan(call, supersedes)
    put = call.put("edit_plan", body, supersedes)
    return {"id": put["id"], "seq": put["seq"], "hash": put["hash"], "supersedes": supersedes,
            "counts": {"items": len(body["items"]), "sources": len(body["sources"]), "tracks": len(body["tracks"])},
            "unknown": report["unknown"][:20], "unknown_total": len(report["unknown"])}


def _source_record(found):
    clock = found.get("clock") or {}
    video, audio = clock.get("video"), clock.get("audio") or []
    record = {"key": found["id"], "path": found["path"], "bytes": found["bytes"], "modified_ns": str(found["modified_ns"]), "sha256": found["sha256"],
              "duration": clocks.text(clocks.exact(found["duration"])), "has_video": video is not None, "has_audio": bool(audio)}
    if video:
        record.update(rate=video["rate"], variable=bool(video.get("variable")), width=video["width"], height=video["height"],
                      video_start=clocks.text(clocks.exact(video["start"])))
    if audio:
        record["audio_start"] = clocks.text(clocks.exact(audio[0]["start"]))
    return record


SOUND = {"key": "sound", "type": "audio", "order": 0, "role": "ambience", "name": "Sound"}


def ride(items, sources, track="sound"):
    """The items with each picture clip's own sound beside it, grouped: same file, same span, same fades. A source with no sound, or whose sound
    starts more than a frame off its picture, gives none."""
    out = []
    for item in items:
        out.append(item)
        source = sources.get(item.get("source"), {})
        if item["kind"] != "clip" or item["track"] != "picture" or not source.get("has_audio") or "ramp" in item:
            continue
        if abs(clocks.exact(source.get("audio_start", 0)) - clocks.exact(source.get("video_start", 0))) > 1 / clocks.rate(source.get("rate", "30/1")):
            continue
        item["group"] = f"g_{item['id']}"
        out.append({"id": f"{item['id']}_sound", "track": track, **{key: item[key] for key in ("kind", "source", "in", "start", "frames", "speed", "group", "sequence",
                                                                                             "fade_in", "fade_out") if key in item}})
    return out


def _from_story(call, request):
    """A plan drafted from a story: its order becomes clips on one picture track, each with its own sound. Nothing is decided that the story does not say."""
    if not {"title", "width", "height"} <= request.keys():
        raise ToolError("A plan drafted from a story needs title, width and height: a story does not hold the project's size. Nothing was stored.")
    story = call.document(request["story"], "story")[0]
    timeline = story.get("timeline")
    if not timeline:
        raise ToolError(f"Story {request['story']} has no timeline {{rate, length}}. Nothing was stored.")
    from .index import open_index
    sources, items = {}, []
    with open_index(call.ws) as index:
        for number, entry in enumerate(story.get("order", []), 1):
            if entry["source"] not in sources:
                found = index.source(entry["source"])
                if found is None:
                    raise ToolError(f"Source {entry['source']} is not in the media index: index it first. Nothing was stored.")
                if found["status"] != "current":
                    raise ToolError(f"Source {entry['source']} is {found['status']} in the media index: scan its folder again. Nothing was stored.")
                sources[entry["source"]] = _source_record(found)
            items.append({"id": f"s{number:03d}", "kind": "clip", "track": "picture", "source": entry["source"], "in": entry["in"],
                          "start": entry["start"], "frames": entry["frames"],
                          **{key: entry[key] for key in ("candidate", "sequence", "why") if entry.get(key)}})
    unresolved = story.get("unresolved", [])
    placed = len(items)
    items = ride(items, sources)
    body = {"title": request["title"], "purpose": "build",
            "timeline": {"rate": timeline["rate"], "length": timeline["length"], "width": request["width"], "height": request["height"], "origin": 0},
            "sources": list(sources.values()), "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture", "name": "Picture"}, *([SOUND] if len(items) > placed else [])],
            "items": items,
            "sequences": [{k: v for k, v in s.items() if k in ("id", "start", "end", "role", "purpose") and v is not None} for s in story.get("sequences", [])],
            "inputs": {k: v for k, v in {"brief": story.get("brief"), "story": request["story"], "selection": story.get("selection")}.items() if v},
            "exceptions": [f"unresolved in the story: {str(u)}"[:4000] for u in unresolved],
            "history": [{"what": f"drafted from story: {placed} placed, {len(items) - placed} with their own sound, {len(story.get('discarded', []))} discarded, {len(unresolved)} unresolved",
                         "from": request["story"]}]}
    return body


def _store(call, request):
    if ("plan" in request) == ("story" in request):
        raise ToolError("Pass plan (the whole plan) or story (a story id with title, width and height), not both. Nothing was stored.")
    body = _from_story(call, request) if "story" in request else request["plan"]
    return new_plan(call, body, request.get("supersedes"))


def _validate(call, request):
    body = _plan(call, request["id"])
    report = validate_plan(body, call.ws)
    problems = report["problems"] + asset_problems(call, body)
    outdated = stale(call.ws, body) or list(_content_changes(body))
    return {"id": request["id"], "ok": not problems and not outdated, "problems": problems[:20], "problems_total": len(problems),
            "unknown": report["unknown"][:20], "unknown_total": len(report["unknown"]), "stale": outdated[:10]}


def _compile_action(call, request):
    body = _plan(call, request["id"])
    root = _lineage(call.ws, request["id"])
    units = _lineage_units(call.ws, root, body, request.get("context"), _bindings(request.get("bindings")))
    rows = [{"index": u["index"], "steps": len(u["steps"]) if not u["provisional"] else u["pending"], "bytes": u["bytes"], "provisional": u["provisional"],
             "needs_bindings": len(u["needs_bindings"]), "steps_sha256": u["steps_sha256"]} for u in units]
    compiled = compile_plan(body, None, request.get("context"))
    reply = {"id": request["id"], "total_steps": compiled["total_steps"], "notes": compiled["notes"][:8], **call.page("units", rows, _digest(rows))}
    if "unit" in request:
        if not 0 <= request["unit"] < len(units):
            raise ToolError(f"The plan has {len(units)} unit(s).")
        unit = units[request["unit"]]
        reply["unit_detail"] = {"index": unit["index"], "steps": unit["steps"], "step_items": unit["step_items"], "needs_bindings": unit["needs_bindings"][:50]}
    return reply


def _forecast(result, unit):
    def items(step):
        return unit["step_items"][step] if isinstance(step, int) and 0 <= step < len(unit["step_items"]) else []

    out = {}
    blocked = result.get("blocked_step")
    if blocked is not None:
        number = blocked.get("index", blocked.get("step")) if isinstance(blocked, dict) else blocked
        why = blocked.get("reason") if isinstance(blocked, dict) else result.get("error")
        out["blocked"] = {"step": number, "items": items(number), "why": str(why or "")[:500]}
    issues = result.get("issues") if isinstance(result.get("issues"), dict) else {}
    introduced = [i for i in _listed(issues.get("introduced")) if isinstance(i, dict)]
    out["issues"] = [{"step": i.get("step"), "items": items(i.get("step")), "detail": {k: str(v)[:200] for k, v in list(i.items())[:6] if k != "step"}}
                     for i in introduced[:20]]
    out["issues_total"] = max(len(introduced), issues.get("introduced_total", 0))
    notes = []   # per step: what VEGAS could not verify or warned about, and every step that is not ready
    for step in (s for s in _listed(result.get("steps")) if isinstance(s, dict)):
        row = {"step": step.get("index"), "items": items(step.get("index")), "status": step.get("status")}
        if step.get("unverified"):
            row["unverified"] = [str(u)[:300] for u in _listed(step["unverified"])[:10]]
        if step.get("warnings"):
            row["warnings"] = [str(w)[:300] for w in _listed(step["warnings"])[:10]]
        if row["status"] != "ready" or "unverified" in row or "warnings" in row:
            notes.append(row)
    out["steps"] = notes[:64]
    out["unverified_total"] = sum(len(row.get("unverified", [])) for row in notes)
    events = result.get("events") if isinstance(result.get("events"), dict) else {}
    out["events"] = {key: events[key] for key in ("created", "deleted", "changed") if isinstance(events.get(key), int)}
    owners = {f"${position}.{number}": item for item, (position, number) in unit["creates"].items()}   # a placeholder names the item that made it
    spans = []   # the changed span of each event, named by the plan item that made it (or, for an event already there, the items of its steps)
    for event in (e for e in _listed(events.get("listed")) if isinstance(e, dict)):
        after = event.get("after") if isinstance(event.get("after"), dict) else {}
        start, length = after.get("start"), after.get("duration")
        end = start + length if isinstance(start, (int, float)) and isinstance(length, (int, float)) else None
        ref = str(event.get("event_id"))
        named = [owners[ref]] if ref in owners else list(dict.fromkeys(i for number in _listed(event.get("steps")) for i in items(number)))
        for item in named:
            spans.append({"item": item, "change": event.get("change"), "event_id": ref, "track": after.get("track_index"), "start": start, "end": end})
    out["changes"] = spans[:200]
    out["changes_total"] = len(spans)
    policy = result.get("policy") if isinstance(result.get("policy"), dict) else {}
    found = [{"step": v.get("step"), "items": items(v.get("step")), "rule": v.get("rule"), "mode": v.get("mode"), "axis": v.get("axis"),
              "event": v.get("event_id"), "message": str(v.get("message", ""))[:300]} for v in _listed(policy.get("violations")) if isinstance(v, dict)]
    out["violations"] = found[:20]
    out["violations_total"] = max(len(_listed(policy.get("violations"))), policy.get("count", 0))
    if found:   # the blocking fact a person decides on: the rule, the first conflicting step and what it affects
        out["first_violation"] = min(found, key=lambda v: v["step"] if isinstance(v["step"], int) else 1 << 30)
    out["alternatives"] = protection._alternatives(found, [], sorted({str(v["rule"]) for v in found if v["rule"]}))   # the protection's own list
    return out


def _listed(value):
    return value if isinstance(value, list) else []


def _preview(call, plan_id, unit_no, exception=None, after_change=None):
    body = _plan(call, plan_id)
    problems = stale(call.ws, body)
    if problems:
        raise ToolError("An input is outdated: " + "; ".join(f"{p['input']}: {p['why']}" for p in problems[:5]) + ". Nothing was queued.")
    root = _lineage(call.ws, plan_id)
    project = _project(call)
    units = _lineage_units(call.ws, root, body, project)
    rows = _states(call.ws, root, units)
    if unit_no is None:
        pending = [row["index"] for row in rows if row["state"] != "completed"]
        if not pending:
            return {"done": True, "units": len(units)}
        unit_no = pending[0]
    if not 0 <= unit_no < len(units):
        raise ToolError(f"The plan has {len(units)} unit(s); unit {unit_no} does not exist.")
    unit = units[unit_no]
    if unit["provisional"]:
        return {"unit": unit_no, "verdict": "provisional", "sent": False, "needs_bindings": unit["needs_bindings"][:50],
                "next": "apply the earlier units, read the project, then preview this unit again"}
    if rows[unit_no]["state"] not in ("ready", "blocked", "refused"):
        raise ToolError(f"Unit {unit_no} is {rows[unit_no]['state']}: it is not previewed again. Nothing was queued.")
    _continuation(call, rows, unit_no, project, after_change)
    _refuse_assets(call, body, unit)
    token, revision = project["project_token"], project["revision"]
    required = _required_protection(call, body, project)
    _check_sources(body)
    preview_id = _preview_id(call.bridge, unit["steps"], token, revision, exception, **required)
    args = {"steps": unit["steps"], "dry_run": True, "project_token": token, "expected_revision": revision, **required,
            **({"protection_exception": exception} if exception else {})}
    status = _await(call, call.bridge.call("vegas_batch", args))
    result = status.get("result") if status.get("state") == "completed" and isinstance(status.get("result"), dict) else {}
    if result.get("preview_id") not in (None, preview_id):   # VEGAS checked the steps Bridge sent; they must be the steps this unit compiled to
        raise ToolError("VEGAS checked other steps than this unit compiled to (its preview id differs). Nothing was stored. Compile the plan again.")
    verdict = result.get("verdict", "blocked") if result else "blocked"
    if verdict not in ("ready", "partial", "blocked"):
        verdict = "blocked"
    if not result:
        result = {"error": status.get("error") or "the forecast did not complete"}
    forecast = _forecast(result, unit)
    fields = {"plan": plan_id, "unit": unit_no, "units": len(units), "steps_sha256": unit["steps_sha256"], "preview_id": preview_id,
              "project_token": token, "revision": revision, "verdict": verdict, "steps": len(unit["steps"]), "forecast": forecast,
              **({"project_path": project["project_path"]} if project["project_path"] else {}),
              **({"after_change": after_change} if after_change == revision else {})}
    if isinstance(result.get("policy"), dict):
        fields["policy"] = result["policy"]
    stored = call.put("preview", fields)["id"]
    return {"preview": stored, "unit": unit_no, "verdict": verdict, "preview_id": preview_id, "project_token": token, "revision": revision,
            "steps": len(unit["steps"]), "forecast": forecast,
            "next": "apply this unit with this preview_id, project_token and revision (as expected_revision) and an explicit authorization" if verdict != "blocked" else "fix the blocked step, then preview again"}


def _status(call, request):
    plan_id = request["id"]
    body = _plan(call, plan_id)
    root = _lineage(call.ws, plan_id)
    rows = _states(call.ws, root, _lineage_units(call.ws, root, body))
    return {"id": plan_id, "root": root, "next": _next(rows), **call.page("units", rows, _digest(rows))}


def _apply(call, request):
    return apply_unit(call, request["id"], request["unit"], request["preview_id"], request["project_token"], request["expected_revision"],
                      request["authorization"], request.get("protection_exception"))


def _reconcile_action(call, request):
    return _reconcile(call, request["execution"])


def _preview_action(call, request):
    return _preview(call, request["id"], request.get("unit"), request.get("protection_exception"), request.get("after_change"))


ACTIONS = {
    "store": Action(_store, obj({"plan": PLAN, "story": ID, "supersedes": ID, "title": TEXT, "width": PIXELS, "height": PIXELS}),
                    "Stores a valid plan (or drafts one from a story with title, width and height). Refuses problems; never guesses a size.",
                    access="store", example={"story": "story0001", "title": "Gameplay trailer", "width": 1920, "height": 1080},
                    conditions=("A plan is stored only when it validates. Give plan or story, not both.",)),
    "validate": Action(_validate, obj({"id": ID}, ("id",)),
                       "Checks a stored plan: problems, unknown facts, source identity on disk and stale inputs. Changes nothing.",
                       example={"id": "plan0001"}),
    "compile": Action(_compile_action, obj({"id": ID, "bindings": BINDINGS, "context": CONTEXT, "unit": UNIT_NUMBER}, ("id",)),
                      "Compiles a stored plan into guarded vegas_batch units, with the steps of one unit on request. Sends nothing to VEGAS.",
                      example={"id": "plan0001"}, pages="units",
                      conditions=("Track-wide steps need absolute track indices: pass context from a fresh get_project summary.",)),
    "preview": Action(_preview_action, obj({"id": ID, "unit": UNIT_NUMBER, "protection_exception": EXCEPTION, "after_change": REVISION}, ("id",)),
                      "Forecasts one unit with a dry run of vegas_batch (no edit) and stores the preview. Its result names a preview_id for apply.",
                      access="vegas_read", example={"id": "plan0001", "unit": 0},
                      conditions=("A unit with a provisional step is not sent: it names the bindings it needs.",
                                  "When the project changed after the preceding unit, look at the timeline first, then give its revision as after_change.")),
    "apply": Action(_apply, obj({"id": ID, "unit": UNIT_NUMBER, "preview_id": TOKEN, "project_token": TOKEN, "expected_revision": REVISION,
                                 "authorization": AUTHORIZATION, "protection_exception": EXCEPTION},
                                ("id", "unit", "preview_id", "project_token", "expected_revision", "authorization")),
                    "Submits one unit once, after its preview and an explicit authorization, then reads it back. The only action that edits VEGAS.",
                    access="vegas_edit", example={"id": "plan0001", "unit": 0, "preview_id": "0" * 32, "project_token": "0" * 32,
                                                  "expected_revision": "0" * 16, "authorization": {"by": "user", "text": "Approved in chat."}},
                    conditions=("Refused without authorization, for an unfinished earlier unit, a repeated unit, a stale preview or stale inputs.",)),
    "reconcile": Action(_reconcile_action, obj({"execution": ID}, ("execution",)),
                        "Polls the job of an unfinished execution and records its end and readback. Never resubmits.",
                        access="vegas_read", example={"execution": "exec0001"}),
    "status": Action(_status, obj({"id": ID}, ("id",)),
                     "Lists the units of a stored plan with their states and the next safe step. Reads only the workspace.",
                     example={"id": "plan0001"}, pages="units"),
}
