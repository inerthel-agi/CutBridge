"""Sequence protection: declared policy, its binding, what steps would touch, one-use exceptions, amendments and releases.

A 1.5 connector enforces the binding itself: it compares the timeline with what was bound before every edit, forecasts the edit, refuses what
reaches a protected axis and checks VEGAS again before the edit is final. Python then only declares, asks and records. With an older
connector a binding is advisory: it is kept in the mailbox (protection-advisory.json) and guard, called by Bridge.submit, refuses every
protected write, unless a one-use exception matches the exact batch steps and revision. Reads and recovery are never refused.
"""

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import NamedTuple

from . import clocks
from .bridge import read_json, write_json
from .editorial import ANY_PATH, Action
from .records.common import EVENT, EXACT, FRAME, ID, RATE, REVISION, strings
from .schemas import BOOL, TEXT, ToolError, obj, validate_step

FILE = "protection-advisory.json"    # bindings no connector enforces; the connector keeps its own in protection.json
UNENFORCED = "advisory: this connector cannot enforce"
WRITES = "every edit of a protected project needs project_token and expected_revision from a fresh get_project: the connector refuses one without them"
CLAIM = "claimed by the calling agent, not verified as the person's own words"   # origin user, by user and words are the caller's claim
AXES = ("timing", "content", "audio", "visual")
MODE_AXES = {"locked": AXES, "timing_locked": ("timing",), "visual_locked": ("visual",), "audio_locked": ("audio",),
             "content_locked": ("content",), "review_required": AXES}
# What a person reads in a declaration: the axes each operation changes. A mode forbids every operation that touches one of its axes.
OPERATIONS = {"trim": AXES, "split": AXES, "delete": AXES, "move": ("timing", "visual", "audio"), "replace": ("content", "visual", "audio"),
              "fade": ("audio", "visual"), "mute": ("audio", "visual"), "new layer": ("audio", "visual"), "colour": ("visual",), "gain": ("audio",)}
READ, ENFORCE, RECOVERY, REFUSE = "read", "enforce", "recovery", "refuse"
READ_ACTIONS = ("get_project", "list_renderers", "list_effects", "probe_media", "preflight", "preview_batch", "snapshot", "render", "generate_proxies",
                "bind_protection", "protection_status")
ENFORCE_ACTIONS = ("split_event", "delete_event", "edit_event", "ripple", "set_audio", "add_clips", "replace_media", "set_markers", "set_captions",
                   "add_subtitles", "set_event_speed", "set_event_motion", "set_event_velocity", "set_track_motion", "add_effect", "set_effect",
                   "remove_effect", "set_transition", "add_generated", "add_adjustment_track", "preview_effect", "batch")
RECOVERY_ACTIONS = ("undo_last", "new_project", "open_project", "save_project")
REFUSE_ACTIONS = ("set_project", "merge_project")
ACTION_CLASS = {**{a: READ for a in READ_ACTIONS}, **{a: ENFORCE for a in ENFORCE_ACTIONS}, **{a: RECOVERY for a in RECOVERY_ACTIONS},
                **{a: REFUSE for a in REFUSE_ACTIONS}}
INF = 1 << 62                        # an open-ended span (a ripple moves everything after its start)
LISTED = 200                         # violations listed; the count is exact
ALL_DIMS = ("timing", "sources", "gain", "fades", "effects", "animation", "groups", "locks")

# ---- requests -----------------------------------------------------------------------------------------------------------------------

RULE_ID = {"type": "string", "pattern": "^[A-Za-z0-9_.-]{1,64}$"}
NEW_MEDIA = ("batch", "add_clips", "replace_media")   # edits that may bring in a file VEGAS has not opened
DIGESTS = {"type": "object", "maxProperties": 32, "additionalProperties": {"type": "string", "pattern": "^[0-9a-f]{16}$"}}
STEPS = {"type": "array", "minItems": 1, "maxItems": 64, "items": {"type": "object"}}   # flat steps, as vegas_batch takes them
RULE_IN = obj({"id": RULE_ID, "mode": strings(*MODE_AXES), "origin": strings("user", "agent"), "start": FRAME, "end": FRAME,
               "sequence": {"type": "string", "minLength": 1, "maxLength": 64}, "plan": ID,
               "tracks": {"type": "array", "maxItems": 32, "items": ID}, "events": {"type": "array", "maxItems": 256, "items": EVENT},
               "content": obj({"source": TEXT, "in": EXACT}, ("source", "in")), "label": {"type": "string", "maxLength": 120},
               "words": {"type": "string", "maxLength": 2000}}, ("id", "mode", "origin"))
DECLARE = obj({"rate": RATE, "rules": {"type": "array", "minItems": 1, "maxItems": 32, "items": RULE_IN}, "supersedes": ID}, ("rate", "rules"))
BIND = obj({"policy": ID, "project": ANY_PATH, "expected_digests": DIGESTS}, ("policy",))
STATUS = obj({"project": ANY_PATH, "live": BOOL, "snapshot": ID}, ())
IMPACT = obj({"steps": STEPS, "plan": ID, "unit": {"type": "integer", "minimum": 0, "maximum": 1000}, "policy": ID, "project": ANY_PATH,
              "snapshot": ID, "live": BOOL}, ())
EXCEPTION = obj({"steps": STEPS, "rules": {"type": "array", "minItems": 1, "maxItems": 32, "items": RULE_ID}, "words": TEXT, "by": strings("user"),
                 "project": ANY_PATH, "revision": REVISION}, ("steps", "rules", "words", "by", "revision"))
AMEND = obj({"policy": ID, "words": TEXT, "by": strings("user"), "project": ANY_PATH, "expected_digests": DIGESTS}, ("policy", "words", "by"))
RELEASE = obj({"rules": {"type": "array", "maxItems": 32, "items": RULE_ID}, "words": TEXT, "by": strings("user"), "project": ANY_PATH,
               "expected_digests": DIGESTS}, ("words", "by"))


class Declared(NamedTuple):
    id: str; mode: str; origin: str; start: int; end: int; plan: object; sequence: object; tracks: object; events: object; content: object; label: object; words: object


class Scope(NamedTuple):
    """A protected range in VEGAS ticks; tracks and events None mean all of them."""
    id: str; mode: str; start: int; end: int; tracks: object; events: object; label: object


class Change(NamedTuple):
    """What one step may do: axes, the tracks and events it reaches, its span in ticks, and what must be proven to judge it."""
    axes: frozenset; tracks: object; span: tuple; events: object; created: bool; needs: tuple; unknown: bool; shift: object


# ---- small helpers --------------------------------------------------------------------------------------------------------------------

def _text(value):
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=True)


def steps_sha256(steps):
    """The canonical hash of wire steps (protection.Steps in the connector): json of [{action, params}] as Python writes it."""
    pairs = [{"action": step["action"], "params": step.get("params") or {}} for step in steps]
    try:
        text = json.dumps(pairs, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    except ValueError as error:
        raise ToolError("A step holds a number that is not finite; nothing was checked.") from error
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _key(project):
    return os.path.abspath(str(project)).lower()


def _ticks(frame, rate):
    return clocks.ticks(clocks.frame_time(frame, rate))


def _seconds(ticks):
    return float(clocks.from_ticks(ticks))


def _mode_axes(mode):
    if mode not in MODE_AXES:
        raise ToolError(f"Unknown protection mode {mode}: this CutBridge knows {', '.join(MODE_AXES)}. Nothing was unlocked.")
    return MODE_AXES[mode]


def _layout(snap):
    return {"tracks": [{"track_index": t["index"], "type": t["type"], "adjustment": bool(t["adjustment"])} for t in snap["tracks"]]}


def _plan(call, plan_id):
    from .edit_plan import _plan as plan_body
    return plan_body(call, plan_id)


def _await(call, receipt):
    from .edit_plan import _await as wait_for
    return wait_for(call, receipt)


def _policy(call, policy_id):
    from .direction import check_version
    document, info = call.document(policy_id, "protection")
    check_version("protection", document["cutbridge_doc"]["version"], policy_id)     # a newer policy format never unlocks: refused here
    if "superseded_by" in info:
        raise ToolError(f"{policy_id} is superseded by {info['superseded_by']}; use the newer policy. Nothing was changed.")
    return document


def _declared(call, raw, rate):
    where = f"rule {raw['id']}"
    if raw["origin"] == "user" and not str(raw.get("words", "")).strip():
        raise ToolError(f"{where}: origin user needs words, the user's own text for this rule. Nothing was stored.")
    if raw["origin"] == "agent" and "words" in raw:
        raise ToolError(f"{where}: words are the user's text; an agent rule cannot carry them. Nothing was stored.")
    if "sequence" in raw:
        if "start" in raw or "end" in raw:
            raise ToolError(f"{where}: give start and end, or sequence, not both. Nothing was stored.")
        if "plan" not in raw:
            raise ToolError(f"{where}: sequence needs plan, the edit plan that names it. Nothing was stored.")
        items = [item for item in _plan(call, raw["plan"])["items"] if item.get("sequence") == raw["sequence"]]
        if not items:
            raise ToolError(f"{where}: plan {raw['plan']} has no item in sequence {raw['sequence']}. Nothing was stored.")
        start = min(int(item["start"]) for item in items)
        end = max(int(item["start"]) + int(item["frames"]) for item in items)
    else:
        if "start" not in raw or "end" not in raw:
            raise ToolError(f"{where}: give start and end (timeline frames) or sequence with plan. Nothing was stored.")
        start, end = raw["start"], raw["end"]
    if end <= start:
        raise ToolError(f"{where}: end must be later than start (frames {start} to {end}). Nothing was stored.")
    if raw.get("tracks") and "plan" not in raw:
        raise ToolError(f"{where}: tracks are plan track keys; give plan as well. Nothing was stored.")
    if "content" in raw:
        try:
            if clocks.exact(raw["content"]["in"]) < 0:
                raise ValueError
        except (ValueError, ZeroDivisionError) as error:
            raise ToolError(f"{where}: content.in must be a time in seconds (text such as 59/25). Nothing was stored.") from error
    _mode_axes(raw["mode"])
    return Declared(raw["id"], raw["mode"], raw["origin"], int(start), int(end), raw.get("plan"), raw.get("sequence"),
                    raw.get("tracks"), raw.get("events"), raw.get("content"), raw.get("label"), raw.get("words"))


def _stored(d):
    axes = _mode_axes(d.mode)
    rule = {"id": d.id, "mode": d.mode, "origin": d.origin, "start": d.start, "end": d.end,
            "permitted": [op for op, used in OPERATIONS.items() if not set(used) & set(axes)],
            "forbidden": [op for op, used in OPERATIONS.items() if set(used) & set(axes)]}
    for key in ("plan", "sequence", "tracks", "events", "content", "label", "words"):
        if getattr(d, key) is not None:
            rule[key] = getattr(d, key)
    if d.origin == "user":
        rule["claim"] = CLAIM
    return rule


def _declared_from_document(rule):
    return Declared(rule["id"], rule["mode"], rule["origin"], rule["start"], rule["end"], rule.get("plan"), rule.get("sequence"),
                    rule.get("tracks"), rule.get("events"), rule.get("content"), rule.get("label"), rule.get("words"))


def _anchored(snap, d, start, end):
    """The range starts where its content anchor (source, in) is on the timeline now. Zero or several places: review, never a guess."""
    source = os.path.normcase(os.path.abspath(d.content["source"]))
    at = clocks.ticks(clocks.exact(d.content["in"]))
    found = []
    for row in snap["rows"]:
        if not row["path"] or os.path.normcase(os.path.abspath(row["path"])) != source:
            continue
        if row["offset"] is None or row["rate"] is None:
            raise ToolError(f"rule {d.id}: the source offset or speed of {row['path']} is not read: review the range by hand. Nothing was bound.")
        speed = float(row["rate"])
        if row["offset"] <= at < row["offset"] + row["duration"] * speed:
            found.append((row, speed))
    if len(found) != 1:
        state = "not in the project" if not found else f"in {len(found)} places"
        raise ToolError(f"rule {d.id}: its content anchor (source {d.content['source']}, in {d.content['in']}) is {state}: review the range "
                        "and declare it again. Nothing was bound.")
    row, speed = found[0]
    begin = row["start"] + round((at - row["offset"]) / speed)
    return begin, begin + (end - start)


def _scopes(call, declared, rate, snap):
    """The declared rules resolved against one read of the project: frames to ticks, plan tracks to indices, anchors and events checked."""
    from .edit_plan import _track_map
    present = {row["id"] for row in snap["rows"]}
    scopes = []
    for d in declared:
        start, end = _ticks(d.start, rate), _ticks(d.end, rate)
        tracks = None
        if d.tracks:
            mapping = _track_map(_plan(call, d.plan), _layout(snap))
            missing = [key for key in d.tracks if key not in mapping]
            if missing:
                raise ToolError(f"rule {d.id}: track {', '.join(missing)} of plan {d.plan} is not in the project: review. Nothing was bound.")
            tracks = frozenset(mapping[key]["track_index"] for key in d.tracks)
        if d.content:
            start, end = _anchored(snap, d, start, end)
        events = None
        if d.events:
            if not set(d.events) <= present:
                raise ToolError(f"rule {d.id}: event {', '.join(sorted(set(d.events) - present))} is not in the project: review. Nothing was bound.")
            events = frozenset(d.events)
        scopes.append(Scope(d.id, d.mode, start, end, tracks, events, d.label))
    return scopes


def _scope_of(rule):
    return Scope(rule["id"], rule["mode"], int(rule["start_ticks"]), int(rule["end_ticks"]),
                 frozenset(rule["track_indices"]) if "track_indices" in rule else None,
                 frozenset(rule["event_ids"]) if "event_ids" in rule else None, rule.get("label"))


def _wire_rule(scope):
    rule = {"id": scope.id, "mode": scope.mode, "start": _seconds(scope.start), "end": _seconds(scope.end)}
    if scope.tracks is not None:
        rule["track_indices"] = sorted(scope.tracks)
    if scope.events is not None:
        rule["event_ids"] = sorted(scope.events)
    if scope.label:
        rule["label"] = scope.label
    return rule


# ---- digests --------------------------------------------------------------------------------------------------------------------------

def _fields(row, axes):
    out = {}
    if "timing" in axes:
        out.update(start=row["start"], duration=row["duration"])
    if "content" in axes:
        out.update(offset=row["offset"], path=row["path"], rate=row["rate"], group=row["group"], locked=row["locked"])
    if row["type"] == "audio":
        if "audio" in axes:
            out.update(mute=row["mute"], gain=row["gain"], normalize=row["normalize"], fade_in=row["fade_in"], fade_out=row["fade_out"])
    else:
        if "visual" in axes:
            out.update(mute=row["mute"], fade_in=row["fade_in"], fade_out=row["fade_out"], resample=row["resample"], effects=row["effects"], keys=row["keys"])
        if "audio" in axes:
            out.update(gain=row["gain"], normalize=row["normalize"])
    return out


def digest(snap, scope):
    """16 hex: the fields of the scope's axes, of the events in range on the tracks in scope, and of those tracks (Python digest)."""
    axes = set(_mode_axes(scope.mode))
    parts = []
    for track in snap["tracks"]:
        if (scope.tracks is None or track["index"] in scope.tracks) and axes & {"audio", "visual"}:
            parts.append(_text(["T", track["index"], track["type"], track["mute"], track["volume"], track["envelope"], track["adjustment"]]))
    for row in snap["rows"]:
        if not (row["start"] < scope.end and scope.start < row["start"] + row["duration"]):
            continue
        if (scope.tracks is not None and row["track"] not in scope.tracks) or (scope.events is not None and row["id"] not in scope.events):
            continue
        parts.append(_text(["E", row["track"], row["type"], _fields(row, axes)]))
    return hashlib.sha256("\n".join(sorted(parts)).encode("utf-8")).hexdigest()[:16]


# ---- what a step may reach ------------------------------------------------------------------------------------------------------------

def _unknown(shift=None):
    return [Change(frozenset(AXES), None, (0, INF), None, False, (), True, shift)]


MOVE = frozenset({"timing", "visual", "audio"})


def _kind(row):
    return "visual" if row["type"] == "video" else "audio"


def _row_change(row, axes, needs=(), events=None, created=False):
    return Change(frozenset(axes), frozenset({row["track"]}), (row["start"], row["start"] + row["duration"]),
                  frozenset({row["id"]}) if events is None else events, created, needs, False, None)


def _field_axes(key, video):
    """(axes, dimensions proven) of one edit_event field, as Protection.cs classifies event fields; None for an unknown field."""
    kind = "visual" if video else "audio"
    if key == "start":
        return ("timing", kind), ()
    if key == "duration":
        return ("timing", "content", kind), ()
    if key == "offset":
        return ("content", kind), ("sources",)
    if key == "resample_mode":
        return ("visual",), ()
    if key == "mute" or key.startswith("fade_"):
        return (kind,), ("fades",) if key.startswith("fade_") else ("gain",)
    if key in ("gain_db", "normalize"):
        return ("audio",), ("gain",)
    return None


def _edit(p, row):
    video = row["type"] == "video"
    axes, needs, span = set(), set(), (row["start"], row["start"] + row["duration"])
    for key, value in p.items():
        if key == "event_id":
            continue
        found = _field_axes(key, video)
        if found is None:
            return _unknown()
        axes.update(found[0]); needs.update(found[1])
        if key == "start":
            begin = clocks.ticks(clocks.exact(value))
            span = (min(span[0], begin), max(span[1], begin + row["duration"]))
        if key == "duration":
            span = (span[0], max(span[1], row["start"] + clocks.ticks(clocks.exact(value))))
    if not axes:
        return _unknown()
    return [Change(frozenset(axes), frozenset({row["track"]}), span, frozenset({row["id"]}), False, tuple(sorted(needs)), False, None)]


def _reach(step, snap, rows, tracks):
    action, p = step["action"], step.get("params") or {}
    if action in READ_ACTIONS or action in ("set_markers", "preview_effect"):
        return []                                   # markers, previews and reads are not protected axes
    if action == "save_project":
        return []
    if action in ("merge_project", "undo_last", "new_project", "open_project"):
        return _unknown()
    if action == "set_project":
        if set(p) != {"render_quality"}:
            return _unknown()
        return [_row_change(row, {"visual"}) for row in snap["rows"] if row["type"] == "video"]   # a picture change of every video event
    if action in ("edit_event", "split_event", "delete_event", "set_event_speed", "set_event_motion", "set_event_velocity", "set_transition"):
        row = rows.get(str(p.get("event_id")))
        if row is None:
            return _unknown()                       # unknown or created by an earlier step: its reach is not known here
        if action == "edit_event":
            return _edit(p, row)
        if action == "split_event":
            return [_row_change(row, {"timing", "content", _kind(row)}, ("sources",))]
        if action == "delete_event":
            changes = [_row_change(row, {"timing", "content", _kind(row)})]
            if p.get("close_gap"):
                changes.append(Change(MOVE, None, (row["start"] + row["duration"], INF), None, False, (), False, None))
            return changes
        if action == "set_event_speed":
            group = row["group"]
            members = {r["id"] for r in snap["rows"] if p.get("include_group") and group and r["group"] == group} | {row["id"]}
            return [_row_change(r, {"content", _kind(r)}, ("sources", "groups")) for r in snap["rows"] if r["id"] in members]
        if action == "set_event_velocity":
            return [_row_change(row, {"content", "visual"}, ("animation",))]
        return [_row_change(row, {"visual"}, ("animation",) if action == "set_event_motion" else ())]
    if action == "ripple":
        if "start" not in p:
            return _unknown()
        begin = clocks.ticks(clocks.exact(p["start"]))
        grouped = any(r["group"] and r["start"] >= begin for r in snap["rows"])
        scope = None if grouped or not p.get("track_indices") else frozenset(p["track_indices"])
        return [Change(MOVE, scope, (begin, INF), None, False, ("groups",) if grouped else (), False, None)]
    if action in ("set_audio", "set_track_motion", "add_effect", "set_effect", "remove_effect"):
        if "event_id" in p and action != "set_audio":
            row = rows.get(str(p["event_id"]))
            return _unknown() if row is None else [_row_change(row, {_kind(row), *(("content",) if p.get("generator") else ())}, ("effects",))]
        index = p.get("track_index")
        if index not in tracks:
            return _unknown()
        if action == "set_audio":
            return [Change(frozenset({"audio"}), frozenset({index}), (0, INF), None, False, ("gain",), False, None)]
        if action == "set_track_motion":
            return [Change(frozenset({"visual"}), frozenset({index}), (0, INF), None, False, ("animation",), False, None)]
        below = {t for t in tracks if tracks[t]["type"] == "video" and t > index} if tracks[index]["adjustment"] else set()
        return [Change(frozenset({_kind(tracks[index])}), frozenset({index, *below}), (0, INF), None, False, ("effects",), False, None)]
    if action == "add_adjustment_track":
        shift = p.get("index", 0)
        video = {t for t in tracks if tracks[t]["type"] == "video" and t >= shift}
        return [Change(frozenset({"visual"}), frozenset(video), (0, INF), None, False, ("effects",), False, shift)]
    if action in ("add_clips", "add_generated", "add_subtitles"):
        return _created(action, p)
    if action == "replace_media":
        changes = []
        for item in p.get("items", []):
            row = rows.get(str(item.get("event_id")))
            if row is None:
                return _unknown()
            shared = {r["id"] for r in snap["rows"] if r["path"] and r["path"] == row["path"]}
            changes += [Change(frozenset({"content", _kind(r)}), frozenset({r["track"]}), (r["start"], r["start"] + r["duration"]),
                               frozenset({r["id"]}), False, ("sources",), False, None) for r in snap["rows"] if r["id"] in shared]
        return changes
    return _unknown()


def _created(action, p):
    """New events: their track position is not known offline, so they reach every track; a track inserted above shifts indices."""
    spans, shift = [], p.get("insert_video_track", p.get("insert_at"))
    if action == "add_subtitles":
        shift = 0                                    # subtitles go on a new top track unless a track is named (then its own check)
        for cue in p.get("cues", []):
            end = cue.get("end", None)
            if end is None and "duration" in cue:
                end = cue["start"] + cue["duration"]
            if end is None or "start" not in cue:
                return _unknown()
            spans.append((clocks.ticks(clocks.exact(cue["start"])), clocks.ticks(clocks.exact(end)), {"timing", "content", "visual"}))
    elif action == "add_generated":
        if "start" not in p or "duration" not in p:
            return _unknown()
        spans.append((clocks.ticks(clocks.exact(p["start"])), clocks.ticks(clocks.exact(p["start"])) + clocks.ticks(clocks.exact(p["duration"])), {"timing", "content", "visual"}))
    else:
        for clip in p.get("clips", []):
            if "start" not in clip or "duration" not in clip:
                return _unknown()
            begin = clocks.ticks(clocks.exact(clip["start"]))
            spans.append((begin, begin + clocks.ticks(clocks.exact(clip["duration"])), {"timing", "content", "visual", "audio"}))   # all axes: a new clip of any kind
    return [Change(frozenset(axes), None, (begin, end), None, True, (), False, shift) for begin, end, axes in spans]


def _hits(change, scope):
    if not (change.span[0] < scope.end and scope.start < change.span[1]):
        return False
    if change.tracks is not None and scope.tracks is not None and not change.tracks & scope.tracks:
        return False
    return scope.events is None or change.created or change.events is None or bool(change.events & scope.events)


def analyse(steps, scopes, snap):
    """Every step against every protected range. Returns (violations, unknown step numbers, rules touched)."""
    rows = {row["id"]: row for row in snap["rows"]}
    tracks = {t["index"]: t for t in snap["tracks"]}
    proven = snap.get("capabilities") or {}
    found, seen, unknown, touched = [], set(), [], {}
    video = {t for t in tracks if tracks[t]["type"] == "video"}
    pictures = {scope.id: "visual" in MODE_AXES[scope.mode] and (scope.tracks is None or bool(scope.tracks & video)) and
                (scope.events is None or any(rows[e]["track"] in video for e in scope.events if e in rows)) for scope in scopes}
    for index, step in enumerate(steps):
        changes = _reach(step, snap, rows, tracks)
        if any(change.unknown for change in changes):
            unknown.append(index)
        for scope in scopes:
            for change in changes:
                if not _hits(change, scope):
                    # A layer on another track over a protected picture changes what is seen.
                    if pictures[scope.id] and "visual" in change.axes and change.span[0] < scope.end and scope.start < change.span[1] \
                            and (change.tracks is None or change.tracks & video):
                        _add(found, seen, touched, scope, index, step["action"], "visual", change)
                    continue
                if change.unknown or any(proven.get(dim) != "proven" for dim in change.needs) \
                        or (change.shift is not None and scope.tracks and any(t >= change.shift for t in scope.tracks)):
                    axes = ["unknown"]
                else:
                    axes = sorted(change.axes & set(MODE_AXES[scope.mode]))
                for axis in axes:
                    _add(found, seen, touched, scope, index, step["action"], axis, change)
    return found, unknown, touched


def _add(found, seen, touched, scope, index, action, axis, change):
    event = next(iter(change.events)) if change.events and len(change.events) == 1 else None
    track = next(iter(change.tracks)) if change.tracks and len(change.tracks) == 1 else None
    where = f"event {event}" if event else f"track {track}" if track is not None else "the timeline"
    touched.setdefault(scope.id, set()).add(index)
    if (scope.id, index, axis, where) in seen:
        return
    seen.add((scope.id, index, axis, where))
    message = (f"Step {index} ({action}) may reach {where} inside protected range {scope.id}, which cannot be judged here."
               if axis == "unknown" else f"Step {index} ({action}) changes the {axis} of {where} inside protected range {scope.id} ({scope.mode}).")
    item = {"rule": scope.id, "mode": scope.mode, "step": index, "axis": axis, "message": message}
    if event:
        item["event_id"] = event
    if track is not None:
        item["track_index"] = track
    found.append(item)


def _alternatives(found, unknown, rules):
    if not found and not unknown:
        return []
    out = []
    if any(item["axis"] == "timing" for item in found):
        out.append("Move the change after the protected range ends or before it starts, or keep only the picture, sound or grade changes (mute, gain, colour).")
    if unknown or any(item["axis"] == "unknown" for item in found):
        out.append("Split the change into supported steps: an unknown action or influence is never approved.")
    out.append(f"Ask the user for a one-use exception for {', '.join(rules)} with their own words, for these exact steps at this revision (exception).")
    out.append("Ask the user whether the range should be narrowed or amended, with their words (amend).")
    return out


# ---- the advisory record: bindings of projects whose connector cannot enforce them ----------------------------------------------------------

def _store_path(home):
    return Path(home) / FILE


def _check_record(record):
    for rule in record["rules"]:
        _mode_axes(rule["mode"])
        int(rule["start_ticks"]), int(rule["end_ticks"])
    for exception in record["exceptions"]:
        if not isinstance(exception["used"], bool):
            raise ValueError("used")


def _load(home):
    """{key: record} of the advisory bindings. A file that exists and cannot be read refuses every protected write."""
    path = _store_path(home)
    if not path.exists():
        return {}
    try:
        bindings = read_json(path)["bindings"]
        if not isinstance(bindings, dict):
            raise ValueError("bindings")
        for record in bindings.values():
            _check_record(record)
        return bindings
    except (OSError, ValueError, KeyError, TypeError, IndexError, ToolError) as error:
        raise ToolError(f"The saved protection record {path} is unreadable ({type(error).__name__}): protected writes are refused and the file "
                        "was not changed. Inspect it.") from None


def _save(home, bindings):
    write_json(_store_path(home), {"bindings": bindings})


def _active(bindings):
    return {key: record for key, record in bindings.items() if record.get("rules")}


def _record(project, policy, generation, workspace, scopes, digests, exceptions):
    rules = []
    for scope in scopes:
        item = {"id": scope.id, "mode": scope.mode, "start_ticks": str(scope.start), "end_ticks": str(scope.end)}
        if scope.label:
            item["label"] = scope.label
        if scope.tracks is not None:
            item["track_indices"] = sorted(scope.tracks)
        if scope.events is not None:
            item["event_ids"] = sorted(scope.events)
        rules.append(item)
    return {"path": str(project), "generation": generation, "workspace": workspace, "policy": policy, "enforcement": "advisory",
            "rules": rules, "digests": digests, "exceptions": exceptions}


# ---- the check before every submission --------------------------------------------------------------------------------------------------

def connector_confirms(status):
    """The connector checks protected writes itself (capability "protection"): the only case called enforced."""
    capabilities = (status.get("connector") or {}).get("capabilities")
    return isinstance(capabilities, list) and "protection" in capabilities


def _beat(status):
    return (status.get("connector") or {}).get("protection") or {}


def guard(bridge, action, params, status):
    """Bridge.submit's check, before anything is queued: returns the params to send, or refuses a protected write no connector would check."""
    params = dict(params)
    exception = params.pop("protection_exception", None)
    kind = ACTION_CLASS.get(action)
    if connector_confirms(status):
        beat = _beat(status)
        if exception is not None and action in ("batch", "preview_batch"):
            params["protection_exception"] = exception
        elif exception is not None:
            raise ToolError("protection_exception goes with vegas_batch: send this change as a batch of one step. Nothing was queued.")
        if kind == ENFORCE:
            if beat.get("state") == "none" and beat.get("project") and _key(beat["project"]) in _active(_load(bridge.home)):
                raise ToolError(f"{action} is refused: this project's protected ranges were declared while its connector could not enforce them. Bind the policy "
                                "again (protect bind) so that this connector checks them, or release it with the user's words. Nothing was queued.")
            if beat.get("state") not in (None, "none") and action in NEW_MEDIA:
                # The connector forecasts the edit before it runs it: it needs the facts of the files that VEGAS has not opened.
                params["media"] = bridge._media_facts(bridge._step_paths(params["steps"] if action == "batch" else [{"params": params}]))
        return params
    if kind in (None, READ, RECOVERY):
        return params
    bindings = _load(bridge.home)
    active = _active(bindings)
    if not active:
        if exception is not None:
            raise ToolError("protection_exception names no recorded exception for this VEGAS: nothing was queued.")
        return params
    if exception is not None and action == "batch":
        digest_ = steps_sha256(params["steps"])
        for record in active.values():   # the token names the open project: an exception is for that project and no other with the same revision
            for item in record["exceptions"]:
                if item["id"] == exception and not item["used"] and item["steps_sha256"] == digest_ and item.get("revision") == params.get("expected_revision") \
                        and item.get("project_token") is not None and item["project_token"] == params.get("project_token"):
                    item["used"] = True                        # one use: recorded before the request exists
                    _save(bridge.home, bindings)
                    return params
    names = ", ".join(sorted({rule["id"] for record in active.values() for rule in record["rules"]}))
    raise ToolError(f"{action} is refused: protected ranges ({names}) are recorded and {UNENFORCED}, so a protected write cannot be checked by "
                    "the connector. Nothing was queued. Read protection status; a one-use exception (with the user's words) can allow exactly these steps at this revision.")


def unclaim(home, exception):
    """Gives a one-use exception back when guard passed it but its request was not written: Bridge.submit calls this on OSError."""
    bindings = _load(home)
    for record in bindings.values():
        for item in record["exceptions"]:
            if item["id"] == exception and item["used"]:
                item["used"] = False
                _save(home, bindings)
                return True
    return False


# ---- live reads ---------------------------------------------------------------------------------------------------------------------------

def _live(call):
    """One project state: every page of the detail read (revision_compare's reader), so that gain, fades and keys are proven when reported."""
    from .revision_compare import _reads, snapshot_from_reads
    pages = _reads(call)
    return {**snapshot_from_reads(pages), "path": pages[0].get("path")}


def _snapshot(call, request):
    if request.get("snapshot"):
        from .revision_compare import load
        stored = load(call, request["snapshot"])
        document = call.document(request["snapshot"], "snapshot")[0]
        return {**stored, "capabilities": document.get("capabilities") or {}}
    if not request.get("live"):
        raise ToolError("Give snapshot (a stored one) or live: true (reads VEGAS once). Nothing was checked.")
    return _live(call)


def _open_project(request, snap):
    """The path of the open project; a named project that is not the open one is refused."""
    if request.get("project") and snap["path"] and _key(request["project"]) != _key(snap["path"]):
        raise ToolError("Another project is open in VEGAS than the one named. Nothing was changed.")
    return request.get("project") or snap["path"]


def _tell(call, action, params):
    """One protection job of the connector, waited for; its refusal is told as it is."""
    receipt = call.bridge.submit(action, params)
    reply = call.bridge.wait(receipt["job_id"], 60, 0.05)
    if reply.get("state") == "failed":
        raise ToolError(str(reply.get("error")))
    if reply.get("state") != "completed" or not isinstance(reply.get("result"), dict):
        raise ToolError(f"The connector did not answer {action} in time (job {receipt['job_id']}): read protection status before anything else; do not send it again.")
    return reply["result"]


def _decide(call, fields, authority):
    call.put("protection_decision", {**{key: value for key, value in fields.items() if value is not None}, "by": authority["by"] if authority else "agent",
                                     **({"words": authority["words"], "claim": CLAIM} if authority else {})})


def _decisions(call, project):
    """This workspace's decisions about a project, newest last."""
    out = []
    if call.ws is None:      # status and impact answer without a workspace: no decision is recorded there
        return out
    for key, info in call.ws.index().items():
        if info.get("type") == "protection_decision":
            document = call.document(key, "protection_decision")[0]
            if (document.get("project") or None) == (_key(project) if project else None):
                out.append(document)
    return out


def _bound(call, generation):
    """The policy of this workspace that the connector's binding of that generation comes from, or None. Not looked up by the project's path:
    a project saved under another name keeps its binding."""
    policies, found = {}, None
    for key, info in call.ws.index().items() if call.ws is not None and generation else ():
        if info.get("type") == "protection_decision":
            document = call.document(key, "protection_decision")[0]
            if document.get("policy"):
                policies[document.get("project")] = document["policy"]
            if document.get("generation") == generation:
                found = policies.get(document.get("project"))
    return found


# ---- content that may move, found again ------------------------------------------------------------------------------------------------------

def _members(snap, scope):
    """What a content rule is bound to, without event IDs: they change each time a project is opened."""
    rows = [row for row in snap["rows"] if row["id"] in scope.events] if scope.events is not None else \
        [row for row in snap["rows"] if row["start"] < scope.end and scope.start < row["start"] + row["duration"] and (scope.tracks is None or row["track"] in scope.tracks)]
    return [_signature(row) for row in rows]


def _signature(row):
    return [row["type"], os.path.normcase(row["path"] or ""), row["offset"], row["duration"], str(row["rate"]), json.dumps(row.get("generator"), sort_keys=True, default=str)]


def _found_again(snap, rule_id, members):
    """The events that hold the bound content now. Another number of look-alikes than was bound: review, never a guess."""
    wanted, ids = {}, set()
    for item in members:
        wanted[json.dumps(item)] = wanted.get(json.dumps(item), 0) + 1
    for text, count in wanted.items():
        rows = [row["id"] for row in snap["rows"] if json.dumps(_signature(row)) == text]
        if len(rows) != count:
            state = "is no longer on the timeline as it was bound" if len(rows) < count else f"is now in {len(rows)} places"
            raise ToolError(f"rule {rule_id}: protected content ({os.path.basename(json.loads(text)[1]) or 'generated'}) {state}: show it to the user and declare the rule again. Nothing was bound.")
        ids.update(rows)
    return frozenset(ids)


# ---- binding ------------------------------------------------------------------------------------------------------------------------------

def _enforce(call, document, policy_id, request, kind, authority=None):
    """Binds a policy in the connector. A range that changed since it was bound is only accepted by amend, with the user's words."""
    snap = _live(call)
    project = _open_project(request, snap)
    state = _tell(call, "protection_status", {"project_token": snap["token"]})
    if state["rules"] and state.get("workspace") not in (None, "", call.ws.id):
        raise ToolError(f"The open project is protected by another workspace ({state['workspace']}): release or amend it there. Nothing was changed.")
    changed = [rule["id"] for rule in state["rules"] if rule.get("intact") is False]
    expected = request.get("expected_digests")
    if kind == "bind" and (changed or expected):
        what = f"Protected range(s) {', '.join(changed)} changed since they were bound" if changed else "expected_digests accept a changed range"
        raise ToolError(f"{what}: show the user what changed, then amend with their words and the current digests of protection status. Nothing was changed.")
    earlier = _decisions(call, project)
    declared = [_declared_from_document(rule) for rule in document["rules"]]
    scopes = _scopes(call, declared, document["rate"], snap)
    for index, scope in enumerate(scopes):
        held = next((item["members"][scope.id] for item in reversed(earlier) if scope.id in (item.get("members") or {})), None)
        if scope.mode == "content_locked" and held and declared[index].events is None and declared[index].content is None:
            scopes[index] = scope._replace(events=_found_again(snap, scope.id, held), tracks=None)
    generation = uuid.uuid4().hex[:16]
    reply = _tell(call, "bind_protection", {"project_token": snap["token"], "expected_revision": snap["revision"], "generation": generation, "workspace": call.ws.id,
                                            "rules": [_wire_rule(scope) for scope in scopes], "replace": True, **({"digests": expected} if expected else {})})
    if reply.get("generation") != generation or reply.get("state") != "enforced":
        raise ToolError(f"The connector answered {reply.get('state')} for another binding: read protection status. Nothing is recorded as enforced.")
    _drop_advisory(call.bridge.home, project)
    _decide(call, {"kind": kind, "policy": policy_id, "rules": [scope.id for scope in scopes], "generation": generation, "enforcement": "enforced",
                   "digests": {rule["id"]: rule["digest"] for rule in reply["rules"]}, "project": _key(project) if project else None,
                   "members": {scope.id: _members(snap, scope) for scope in scopes if scope.mode == "content_locked"}}, authority)
    return {"generation": generation, "enforcement": "enforced", "state": "enforced", "project_token": snap["token"], "revision": reply["revision"],
            "rules": [{key: rule[key] for key in ("id", "mode", "start", "end", "digest", "events") if key in rule} for rule in reply["rules"]],
            "persisted": reply.get("persisted"), **({"warning": reply["warning"]} if reply.get("warning") else {}),
            "next": "the connector checks every edit of this project before and after it runs; earlier exceptions are void"}


def _drop_advisory(home, project):
    bindings = _load(home)
    if project and bindings.pop(_key(project), None) is not None:
        _save(home, bindings)


def _verify(prior, snap, expected, accept_changes=False):
    """An advisory binding is checked before it is replaced: the caller holds its digests, and the live ranges match them.
    accept_changes: a release or an amend with the user's words accepts a range changed by hand (as the connector's Amend does)."""
    stored = prior["digests"]
    scopes = [_scope_of(rule) for rule in prior["rules"]]
    if set(expected or {}) != {s.id for s in scopes} or any(expected[s.id] != stored.get(s.id) for s in scopes):
        raise ToolError("A binding of this project is recorded: read protection status with live: true, then bind again with its digests as "
                        "expected_digests. Nothing was changed.")
    diverged = sorted(s.id for s in scopes if digest(snap, s) != stored.get(s.id))
    if diverged and not accept_changes:
        raise ToolError(f"Manual divergence: {', '.join(diverged)} changed since the binding. Nothing was bound or changed: ask the user to inspect the range.")


def _publish(call, project, policy, scopes, digests, exceptions, kind, authority=None):
    """Records an advisory binding (none when no rule is left) and the decision."""
    generation, bindings = uuid.uuid4().hex[:16], _load(call.bridge.home)
    if scopes:
        bindings[_key(project)] = _record(project, policy, generation, call.ws.id, scopes, digests, exceptions)
    else:
        bindings.pop(_key(project), None)
    _save(call.bridge.home, bindings)
    _decide(call, {"kind": kind, "policy": policy, "rules": [s.id for s in scopes], "generation": generation, "enforcement": "advisory", "digests": digests,
                   "project": _key(project)}, authority)
    return generation


def _rebind(call, policy_id, request, kind, authority=None):
    document = _policy(call, policy_id)
    if connector_confirms(call.bridge.status()):
        return _enforce(call, document, policy_id, request, kind, authority)
    snap = _live(call)
    project = _open_project(request, snap)
    if not project:
        raise ToolError("This connector cannot enforce protection, and an advisory binding is kept by project path: save the project first. Nothing was changed.")
    prior = _active(_load(call.bridge.home)).get(_key(project))
    if prior:
        _verify(prior, snap, request.get("expected_digests"), accept_changes=authority is not None)
    scopes = _scopes(call, [_declared_from_document(rule) for rule in document["rules"]], document["rate"], snap)
    digests = {s.id: digest(snap, s) for s in scopes}
    generation = _publish(call, project, policy_id, scopes, digests, prior["exceptions"] if prior else [], kind, authority)
    return {"generation": generation, "enforcement": "advisory", "state": "advisory", "project_token": snap["token"], "revision": snap["revision"],
            "rules": [{"id": s.id, "mode": s.mode, "digest": digests[s.id]} for s in scopes],
            "next": f"{UNENFORCED}: protected writes are refused here until the protection is released"}


# ---- actions -----------------------------------------------------------------------------------------------------------------------------

def _declare(call, request):
    rate = request["rate"]
    clocks.rate(rate)
    declared = [_declared(call, raw, rate) for raw in request["rules"]]
    if len({d.id for d in declared}) != len(declared):
        raise ToolError("Two rules have the same id. Nothing was stored.")
    supersedes = request.get("supersedes")
    if supersedes:
        _policy(call, supersedes)
    put = call.put("protection", {"rate": rate, "rules": [_stored(d) for d in declared]}, supersedes)
    return {"id": put["id"], "seq": put["seq"], "enforcement": "none", "rules": [
        {"id": d.id, "mode": d.mode, "frames": [d.start, d.end], "seconds": [float(clocks.frame_time(d.start, rate)), float(clocks.frame_time(d.end, rate))],
         "permitted": _stored(d)["permitted"], "forbidden": _stored(d)["forbidden"], **({"claim": CLAIM} if d.origin == "user" else {})} for d in declared],
            "next": "bind this policy to the open project (bind): nothing is protected until then"}


def _bind(call, request):
    return _rebind(call, request["policy"], request, "bind")


def _status(call, request):
    status = call.bridge.status()
    latest_id, latest = call.latest("protection") if call.ws is not None else (None, None)
    out = {"policy": {"id": latest_id, "rules": len(latest["rules"])} if latest else None, "connector": {"online": status.get("online"), "state": status.get("state")},
           "writes": WRITES}
    if connector_confirms(status):
        state = _tell(call, "protection_status", {})
        return {**out, "enforcement": "enforced" if state["state"] == "enforced" else "none" if state["state"] == "none" else "writes_refused",
                "state": state["state"], "detail": state["detail"], "bound_policy": _bound(call, state.get("generation")),
                **({"workspace": state["workspace"]} if state["rules"] and state.get("workspace") != call.ws.id else {}),
                "rules": state["rules"], "exceptions": state["exceptions"], "project_token": state["project_token"], "revision": state["revision"],
                "next": {"none": "nothing is protected: declare and bind a policy", "enforced": "the connector checks every edit",
                         "unverified": "bind the policy again: every edit is refused until then",
                         "violated": "a protected range was changed outside CutBridge: show the user, then amend with their words and the current digests, or undo it in VEGAS"}[state["state"]]}
    bindings = _load(call.bridge.home)
    key = _key(request["project"]) if "project" in request else None
    record = _active(bindings).get(key) if key else None
    out.update(enforcement="advisory" if record else "none", note=UNENFORCED, active_records=len(_active(bindings)))
    if record is None:
        return {**out, "state": "none", "rules": [], "next": "no binding recorded for this project (name it with project): declare and bind a policy to protect ranges"}
    snap = _live(call) if request.get("live") else None
    rules = []
    for rule in record["rules"]:
        item = {"id": rule["id"], "mode": rule["mode"], "digest": record["digests"].get(rule["id"]), "intact": None}
        if snap is not None:
            item["current"] = digest(snap, _scope_of(rule))
            item["intact"] = item["current"] == item["digest"]
        rules.append(item)
    state = "unverified" if snap is None else "intact" if all(r["intact"] for r in rules) else "violated"
    return {**out, "state": state, "generation": record["generation"], "exceptions": [{"id": e["id"], "used": e["used"]} for e in record["exceptions"]], "rules": rules,
            "next": "advisory binding intact" if state == "intact" else "read it with live: true, or bind again with these digests as expected_digests"}


def _dry_run(call, steps, snap):
    dry = _await(call, call.bridge.call("vegas_batch", {"steps": steps, "dry_run": True, "project_token": snap["token"], "expected_revision": snap["revision"]}))
    if dry.get("state") != "completed" or not isinstance(dry.get("result"), dict):
        raise ToolError(f"VEGAS did not make the forecast ({dry.get('error') or dry.get('state')}). Nothing was changed.")
    return dry["result"]


def _impact(call, request):
    if call.ws is None and {"policy", "plan", "snapshot"} & request.keys():
        raise ToolError("policy, plan and snapshot are read from the workspace: give workspace (cutbridge_direction init makes one). Nothing was checked.")
    snap = _snapshot(call, request)
    steps = request.get("steps")
    if steps is None:
        if "plan" not in request or "unit" not in request:
            raise ToolError("Give steps, or plan with unit. Nothing was checked.")
        from . import edit_plan
        body = _plan(call, request["plan"])
        root = edit_plan._lineage(call.ws, request["plan"])
        units = edit_plan._lineage_units(call.ws, root, body, _layout(snap))
        if request["unit"] >= len(units):
            raise ToolError(f"The plan has {len(units)} unit(s); unit {request['unit']} does not exist.")
        steps = units[request["unit"]]["steps"]
    wire = _wire_steps(call, steps, snap["revision"])
    base = {"steps": len(wire), "steps_sha256": steps_sha256(wire), "writes": WRITES}
    if request.get("live") and not request.get("policy") and connector_confirms(call.bridge.status()):
        result = _dry_run(call, steps, snap)                 # the bound rules, judged by the connector that enforces them
        policy = result.get("policy") or {}
        found, rules = policy.get("violations", []), policy.get("rules", [])
        unknown = sorted({item["step"] for item in found if item["axis"] == "unknown" and "step" in item})
        return {**base, "basis": "connector forecast of this project's bound rules", "rules": rules, "count": policy.get("count", 0), "violations": found, "unknown_steps": unknown,
                "eligible": policy.get("eligible") is True, "technical": {"readiness": result.get("verdict"), "blocked_step": result.get("blocked_step")},
                "enforcement": policy.get("state"), "alternatives": _alternatives(found, unknown, rules)}
    bindings, active = _load(call.bridge.home), None
    if request.get("project"):
        active = _key(request["project"])
    elif len(_active(bindings)) == 1:
        active = next(iter(_active(bindings)))
    if request.get("policy"):
        document = _policy(call, request["policy"])
        scopes = _scopes(call, [_declared_from_document(rule) for rule in document["rules"]], document["rate"], snap)
    else:
        scopes = [_scope_of(rule) for rule in _active(bindings).get(active, {}).get("rules", [])] if active else []
        if not scopes:
            raise ToolError("No rules to check against: give policy, or live: true with a connector that enforces one. Nothing was checked.")
    found, unknown, touched = analyse(wire, scopes, snap)
    rules = sorted({item["rule"] for item in found})
    technical = {"readiness": "not_run", "blocked_step": None}
    if request.get("live"):
        result = _dry_run(call, steps, snap)
        technical = {"readiness": result.get("verdict", "unknown"), "blocked_step": result.get("blocked_step")}
    return {**base, "basis": "estimate over one read of the timeline, coarser than the connector's own check", "rules": rules,
            "checked": [{"id": s.id, "mode": s.mode, "touched_steps": sorted(touched.get(s.id, ()))} for s in scopes], "count": len(found), "violations": found[:LISTED],
            "unknown_steps": unknown, "eligible": not found and not unknown, "technical": technical, "enforcement": "advisory" if active in _active(bindings) else "none",
            "alternatives": _alternatives(found, unknown, rules)}


def _wire_steps(call, steps, revision):
    out = []
    for index in range(len(steps)):
        checked = validate_step(steps, index, revision)
        action, params, _ = call.bridge._vegas_params(f"vegas_{checked['action']}", {k: v for k, v in checked.items() if k != "action"})
        out.append({"action": action, "params": params})
    return out


def _words(value):
    """The user's own words: a blank text is no authority."""
    if not value.strip():
        raise ToolError("words must be the user's own text (not blank). Nothing was changed.")
    return value


def _exception(call, request):
    _words(request["words"])
    snap = _live(call)
    project = _open_project(request, snap)
    enforced = connector_confirms(call.bridge.status())
    if snap["revision"] != request["revision"]:
        raise ToolError("The project changed since the impact check: read it again and check the steps. Nothing was changed.")
    listed = set(request["rules"])
    wire = _wire_steps(call, request["steps"], snap["revision"])
    if enforced:
        policy = _dry_run(call, request["steps"], snap).get("policy") or {}
        if policy.get("state") != "enforced":
            raise ToolError(f"The protection of this project is {policy.get('state')}: an exception needs an enforced one. Nothing was changed.")
        state = _tell(call, "protection_status", {"project_token": snap["token"]})
        bound = {rule["id"] for rule in state["rules"]}
        found, touched = policy["count"], set(policy.get("rules", []))
        unknown = any(item["axis"] == "unknown" for item in policy["violations"])
    else:
        bindings = _load(call.bridge.home)
        record = _active(bindings).get(_key(project)) if project else None
        if record is None:
            raise ToolError("No binding is recorded for this project: an exception needs one. Nothing was changed.")
        bound = {rule["id"] for rule in record["rules"]}
        hits, unknown, _ = analyse(wire, [_scope_of(rule) for rule in record["rules"]], snap)
        found, touched = len(hits), {item["rule"] for item in hits}
    if not listed <= bound:
        raise ToolError(f"Rules {', '.join(sorted(listed - bound))} are not in this binding. Nothing was changed.")
    if unknown:
        raise ToolError("These steps hold an influence that cannot be described: no exception can cover it. Nothing was changed.")
    if not found:
        raise ToolError("These steps reach no protected range: no exception is needed. Nothing was changed.")
    if touched - listed:
        raise ToolError(f"The steps also reach {', '.join(sorted(touched - listed))}: list them too, with the user's words. Nothing was changed.")
    exception_id, digest_ = f"ex_{uuid.uuid4().hex[:12]}", steps_sha256(wire)
    if enforced:
        # Told to the connector without the rules, which stay bound as they are.
        generation = uuid.uuid4().hex[:16]
        _tell(call, "bind_protection", {"project_token": snap["token"], "expected_revision": snap["revision"], "generation": generation, "workspace": call.ws.id,
                                        "exceptions": [{"id": exception_id, "rules": sorted(listed), "steps_sha256": digest_}]})
        _decide(call, {"kind": "exception", "policy": _bound(call, state.get("generation")), "rules": sorted(listed), "generation": generation, "enforcement": "enforced", "project": _key(project) if project else None},
                {"by": "user", "words": request["words"]})
    else:
        record["exceptions"].append({"id": exception_id, "rules": sorted(listed), "steps_sha256": digest_, "used": False, "revision": snap["revision"],
                                     "project_token": snap["token"]})
        _save(call.bridge.home, bindings)
    call.put("protection_exception", {"exception": exception_id, "rules": sorted(listed), "steps_sha256": digest_, "revision": snap["revision"],
                                      "steps": len(wire), "words": request["words"], "by": "user", "claim": CLAIM, "project_token": snap["token"]})
    return {"exception": exception_id, "rules": sorted(listed), "steps_sha256": digest_, "revision": snap["revision"], "one_use": True,
            "enforcement": "enforced" if enforced else "advisory", "claim": CLAIM, "note": "Its words are recorded and it is not a standing preference.",
            "next": f"vegas_batch with these exact steps, expected_revision {snap['revision']} and protection_exception {exception_id}; once"}


def _bound_policy(call, project):
    """The policy this workspace last bound to the project, by an advisory record or by its decisions."""
    record = _active(_load(call.bridge.home)).get(_key(project)) if project else None
    return record["policy"] if record else next((item["policy"] for item in reversed(_decisions(call, project)) if item.get("policy")), None)


def _amend(call, request):
    authority = {"by": "user", "words": _words(request["words"])}
    _, info = call.document(request["policy"], "protection")
    bound = _bound_policy(call, _open_project(request, _live(call)))
    if bound is None:
        raise ToolError("Nothing is bound to this project: bind a policy first. Nothing was changed.")
    if request["policy"] != bound and info.get("supersedes") != bound:
        raise ToolError(f"Policy {request['policy']} must supersede the bound policy {bound}, or be it, to accept a change. Nothing was changed.")
    return _rebind(call, request["policy"], request, "amend", authority)


def _release(call, request):
    authority = {"by": "user", "words": _words(request["words"])}
    if connector_confirms(call.bridge.status()):
        state = _tell(call, "protection_status", {})
        ids, project = [rule["id"] for rule in state["rules"]], state.get("project_path")
        if request.get("project") and project and _key(request["project"]) != _key(project):
            raise ToolError("Another project is open in VEGAS than the one named. Nothing was changed.")
        released = _released(request, ids)
        reply = _tell(call, "bind_protection", {"project_token": state["project_token"], "expected_revision": state["revision"], "generation": uuid.uuid4().hex[:16],
                                                "workspace": call.ws.id, "release": released})
        _drop_advisory(call.bridge.home, project)
        generation, enforcement = reply["generation"], "enforced"
        _decide(call, {"kind": "release", "policy": _bound_policy(call, project), "rules": [rule["id"] for rule in reply["rules"]], "generation": generation, "enforcement": enforcement,
                       "digests": {rule["id"]: rule["digest"] for rule in reply["rules"]}, "project": _key(project) if project else None}, authority)
        remaining = [rule["id"] for rule in reply["rules"]]
    else:
        snap = _live(call)
        project = _open_project(request, snap)
        record = _active(_load(call.bridge.home)).get(_key(project)) if project else None
        released = _released(request, [rule["id"] for rule in record["rules"]] if record else [])
        _verify(record, snap, request.get("expected_digests"), accept_changes=True)   # the user's words accept what changed by hand
        kept = [_scope_of(rule) for rule in record["rules"] if rule["id"] not in released]
        remaining, enforcement = [s.id for s in kept], "advisory"
        generation = _publish(call, project, record["policy"], kept, {s.id: record["digests"][s.id] for s in kept}, record["exceptions"], "release", authority)
    return {"released": sorted(released), "remaining": remaining, "generation": generation, "enforcement": enforcement if remaining else "none",
            "next": "the remaining rules stay bound" if remaining else "the protection is gone for this project"}


def _released(request, ids):
    if not ids:
        raise ToolError("Nothing is bound to this project. Nothing was changed.")
    released = list(dict.fromkeys(request.get("rules") or ids))
    if not set(released) <= set(ids):
        raise ToolError(f"Rules {', '.join(sorted(set(released) - set(ids)))} are not in this binding. Nothing was changed.")
    return released


ACTIONS = {
    "declare": Action(_declare, DECLARE, "Declare a protection policy: rules with a mode, frames or a plan sequence, and what each mode forbids.",
                      access="store", example={"rate": "30/1", "rules": [{"id": "hook", "mode": "timing_locked", "origin": "user", "start": 0, "end": 180,
                                                                         "words": "Keep the opening where it is."}]}),
    "bind": Action(_bind, BIND, "Bind a declared policy to the open project after a fresh read. Enforced by a 1.5 connector, else advisory.",
                   access="vegas_guard", example={"policy": "0123456789abcdef"}),
    "status": Action(_status, STATUS, "What is bound to the open project, who enforces it, and whether each range is intact now.",
                     access="vegas_read", example={}, workspace=False),
    "impact": Action(_impact, IMPACT, "What steps would reach in protected ranges: the connector's forecast when live, an estimate for a policy or a stored snapshot.",
                     access="vegas_read", example={"steps": [{"action": "ripple", "start": 2.0, "close_gap": True}], "live": True}, workspace=False),
    "exception": Action(_exception, EXCEPTION, "One use: allow exactly these steps at this revision for the named rules, with the user's words.",
                        access="vegas_guard", example={"steps": [{"action": "edit_event", "event_id": "12", "mute": True}], "rules": ["hook"],
                                                       "words": "Mute that clip only.", "by": "user", "revision": "0123456789abcdef"}),
    "amend": Action(_amend, AMEND, "Replace the bound policy with its declared successor, or accept a changed range, with the user's words.",
                    access="vegas_guard", example={"policy": "0123456789abcdef", "words": "Narrow the hook to 3 seconds.", "by": "user"}),
    "release": Action(_release, RELEASE, "Release some or all rules of the open project, with the user's words.",
                      access="vegas_guard", example={"rules": ["hook"], "words": "Release the hook.", "by": "user"}),
}
