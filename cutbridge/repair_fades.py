"""Transition, fade and hole repairs (lot K: K4, and the holes of K3), each a typed plan built from the snapshot's own geometry.

A cut is two events on the picture track that meet or overlap at a frame. A transition needs an overlap as long as its fade, so the
repair lengthens the outgoing event and/or starts the incoming one earlier, inside their source handles, by whole project frames.
A click at a cut gets a short fade on the sound of one side. Every proposal names the affected side with its existing and proposed
length, and what stays. A hole longer than one frame offers named alternatives: each executable one is a complete plan stored under
one choice id, so a person runs one of them. Grouped sound events follow their picture, or the proposal is a review.
"""

from fractions import Fraction
import math

from . import clocks, edit_plan, repair
from .schemas import ToolError

CROSSFADE = ("dissolve",)   # VEGAS 23: a plain crossfade names no plug-in, Dissolve overlaps as one does; every other plug-in is review only
SOUND_FADE = 2                            # shortcut: a fixed two frames for a click's sound; upgrade when the click's length is measured
TICKS = clocks.TICKS
HOLE_KEEP = "hard cut: keep the hole as it is"
HOLE_BLACK = "cover the hole with a black card or a title"


def _secs(frames, fps):
    return float(Fraction(frames) / fps)


def _plugin(value):
    """A transition's plug-in name in lower case (text, or a {plugin} object), None when none is set."""
    value = value.get("plugin") if isinstance(value, dict) else value
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _declared(row):
    """(outgoing, incoming) transition plug-in names of an event; None where none is set."""
    pair = row.get("transition") or [None, None]
    return _plugin(pair[1]), _plugin(pair[0])


def _fade_frames(row, key, fps):
    """A fade's length in frames (key fade_in or fade_out; 0 when none), None when unknown or off the frame grid."""
    fade = row.get(key)
    if fade is None or fade[0] is None:
        return None
    return repair._frames(fade[0], fps)


def _partners(row, grid):
    """The grouped mates of an event (its sound, or its picture): rows of the same group, other than itself."""
    if not row.get("group"):
        return []
    return [other for other in grid if other["id"] != row["id"] and other.get("group") == row["group"]]


def _handles(call, row, fps):
    """(source, frames before the in point, frames after the out point, why not) of a clip at speed 1 on the frame grid."""
    if row.get("rate") is None or Fraction(row["rate"]) != 1:
        return None, 0, 0, "it plays at another speed or its speed is unknown: its source is not measured for this change"
    found = repair._source(call, row["path"])
    if found is None or not found.get("duration"):
        return None, 0, 0, "its source is not in the media index: index it first"
    before, end = repair._frames(row["offset"], fps), repair._frames(row["offset"] + row["duration"], fps)
    if before is None or end is None:
        return None, 0, 0, "its source offset is off the frame grid"
    return found, before, math.floor(clocks.exact(found["duration"]) * fps) - end, None


def _item(number, row, found, fps, start, frames, shift=0, fade=None):
    """A plan item for an event already on the timeline: its place, length and source in (moved by shift frames)."""
    return {"id": f"e{number}", "kind": "clip", "track": "picture", "source": found["id"],
            "in": clocks.text(Fraction(row["offset"], TICKS) + Fraction(shift) / fps), "start": start, "frames": frames, "event_id": row["id"], **(fade or {})}


def _body(project, track, title, items, changes, sources):
    """The plan body: the picture track, the items, and changes given as (step, why) for the sound partners and the ripple."""
    origin, length = min(item["start"] for item in items), max(item["start"] + item["frames"] for item in items)
    return {"title": title, "purpose": "repair",
            "timeline": {"rate": project["rate"], "length": length, "width": project["width"], "height": project["height"], "origin": origin},
            "sources": list(sources.values()), "tracks": repair._tracks(project, track), "items": items,
            "changes": [{"id": f"fix{number}", "step": step, "why": why} for number, (step, why) in enumerate(changes, 1)],
            "inputs": {}, "history": [{"what": title}]}


def _seal(call, fields, project, body, blocked, events, span):
    """The status of a built proposal: unresolved with its blocker, blocked by protection, refused by the plan's rules, or ready with its plan."""
    if blocked:   # a reason that asks for a person (a grouped partner that differs) is a review; any other is unresolved
        return {**fields, "status": "review" if blocked[0].endswith(": review") else "unresolved", "blocked_by": blocked}
    protect = repair._protected(call, span, project["fps"], events)
    if protect:
        return {**fields, "status": "blocked", "blocked_by": [f"protection rule {name}" for name in protect]}
    try:
        plan = edit_plan.new_plan(call, body)["id"]
    except ToolError as error:
        return {**fields, "status": "refused", "blocked_by": [str(error)[:300]]}
    return {**fields, "status": "ready", "plan": plan}


def _stop(base, status, why):
    """A proposal that cannot run, with the one reason a person reads."""
    return {**base, "status": status, "blocked_by": [why], "predicted": {}, "scope": {}, "objective": {}, "events": []}


def _cut_plan(call, left, right, x, y, grid, project, title, fade_out=None, fade_in=None, partner_fade=None, follow=True):
    """(plan body or None, blocked_by, events): the earlier event grows x frames at its end, the later one starts y frames earlier.

    fade_out and fade_in are the picture fades the plan states (its items must carry them for the overlap check). partner_fade holds the
    fades for the grouped sound events, only when the picture's fade changed. follow: the sound partners take the same change."""
    fps, blocked, changes = project["fps"], [], []
    events = [{"event": left["id"], "track": left["track"]}, {"event": right["id"], "track": right["track"]}]
    found_l, _, after_l, why = _handles(call, left, fps)
    if why:
        blocked.append(f"the earlier event: {why}")
    found_r, before_r, _, why = _handles(call, right, fps)
    if why:
        blocked.append(f"the later event: {why}")
    if blocked:
        return None, blocked, []
    if left.get("locked") or right.get("locked"):
        return None, ["a locked event cannot be lengthened or moved"], []
    if x > after_l:
        return None, ["no source handle: the earlier event would read past the end of its source (footage is never invented)"], []
    if y > before_r:
        return None, ["no source handle: the later event would begin before the first frame of its source"], []
    ranges = [(left["f1"], left["f1"] + x), (right["f0"] - y, right["f0"])]
    for other in grid:
        if other["track"] == left["track"] and other["id"] not in (left["id"], right["id"]) and any(b > a and other["f0"] < b and other["f1"] > a for a, b in ranges):
            return None, [f"event {other['id']} lies in the new overlap or extension: its picture would be covered"], []
    for row, earlier in ((left, True), (right, False)):
        for mate in _partners(row, grid) if follow else []:
            events.append({"event": mate["id"], "track": mate["track"]})
            if mate["f0"] != row["f0"] or mate["f1"] != row["f1"]:
                return None, [f"the sound partner {mate['id']} does not share the start and length of its event: review"], []
            found_m, before_m, after_m, why = _handles(call, mate, fps)
            if why or mate.get("locked"):
                return None, [f"the sound partner {mate['id']}: {why or 'it is locked'}"], []
            step = {"action": "edit_event", "event_id": mate["id"]}
            if earlier:
                if x > after_m:
                    return None, [f"no source handle for the sound partner {mate['id']}: its source would read past its end"], []
                if x:
                    step["duration"] = _secs(row["f1"] - row["f0"] + x, fps)
                if partner_fade and "fade_out" in partner_fade:
                    step["fade_out"] = _secs(partner_fade["fade_out"], fps)
            else:
                if y > before_m:
                    return None, [f"no source handle for the sound partner {mate['id']}: its source would begin before its first frame"], []
                if y:
                    step.update(start=_secs(row["f0"] - y, fps), duration=_secs(row["f1"] - row["f0"] + y, fps),
                                offset=float(Fraction(mate["offset"], TICKS) - Fraction(y) / fps))
                if partner_fade and "fade_in" in partner_fade:
                    step["fade_in"] = _secs(partner_fade["fade_in"], fps)
            if len(step) > 2:
                changes.append((step, f"the sound of {row['id']} follows its picture"))
    items = [_item(1, left, found_l, fps, left["f0"], left["f1"] - left["f0"] + x, fade={"fade_out": {"frames": fade_out}} if fade_out else None),
             _item(2, right, found_r, fps, right["f0"] - y, right["f1"] - right["f0"] + y, shift=-y, fade={"fade_in": {"frames": fade_in}} if fade_in else None)]
    sources = {found["id"]: edit_plan._source_record(found) for found in (found_l, found_r)}
    return _body(project, left["track"], title, items, changes, sources), [], events


def _transition(call, base, left, right, frame, code, project, grid):
    """The overlap of a transition (or of a fade cut short): one overlap as long as the fades allow, inside the handles."""
    fps, overlap = project["fps"], left["f1"] - right["f0"]
    if code == "transition_without_overlap" and overlap != 0 or code == "fade_cut_short" and overlap <= 0:
        return _stop(base, "review", f"the events overlap by {overlap} frame(s): the finding does not describe this cut")
    names = [name for name in (_declared(left)[0], _declared(right)[1]) if name]
    if any(name not in CROSSFADE for name in names):
        return _stop(base, "review", f"an unknown plug-in transition ({', '.join(names)}): its overlap is not known, review only")
    tl, tr = _fade_frames(left, "fade_out", fps), _fade_frames(right, "fade_in", fps)
    if tl is None or tr is None:
        return _stop(base, "unresolved", "a fade length is unknown or off the frame grid")
    if tl and tr:
        length = min(tl, tr)   # both sides have a fade: the overlap is the shorter one, and neither fade changes (asymmetry stays)
    elif tl or tr:
        length = tl or tr      # one side has a fade: the other side gets one as long as it
    else:
        return _stop(base, "review", "the transition declares no length: set a fade first" if names else "a hard cut: no fade or transition is set here, so it is kept")
    need = length - overlap
    if need <= 0:
        return _stop(base, "review", "the events already overlap as long as the fades: nothing to repair")
    _, _, out_l, why_l = _handles(call, left, fps)
    _, in_r, _, why_r = _handles(call, right, fps)
    if why_l or why_r:
        return _stop(base, "unresolved", why_l or why_r)
    x = max(0, min(out_l, need))
    y = need - x
    if y > in_r:
        y = max(0, min(in_r, need))
        x = need - y
    fade_out, fade_in = tl or length, tr or length
    sides = [{"event": left["id"], "side": "fade_out", "existing": tl, "proposed": fade_out}] if tl != fade_out else []
    sides += [{"event": right["id"], "side": "fade_in", "existing": tr, "proposed": fade_in}] if tr != fade_in else []
    partner = {name: frames for name, frames, existing in (("fade_out", fade_out, tl), ("fade_in", fade_in, tr)) if frames != existing}
    title = f"Repair: transition overlap of {length} frame(s) at frame {frame}"
    body, blocked, events = _cut_plan(call, left, right, x, y, grid, project, title, fade_out, fade_in, partner)
    fields = {**base, "objective": {"frame": frame, "closes": f"the overlap of {length} frame(s)"},
              "scope": {"frames": [min(left["f0"], right["f0"] - y), max(left["f1"] + x, right["f1"])], "track": left["track"]},
              "events": events, "check": {"left": left["id"], "right": right["id"], "overlap": length},
              "baseline": {"left_end": left["f1"], "right_start": right["f0"], "overlap": overlap},
              "predicted": {"overlap_frames": length, "extend": {"earlier": x, "later": y}, "handles": {"earlier": out_l, "later": in_r},
                            "sides": sides, "kept": ["the frames of both events outside the overlap keep their timing",
                                                     f"the outgoing curve stays {left['fade_out'][1] if left.get('fade_out') else 'unknown'}",
                                                     f"the incoming curve stays {right['fade_in'][1] if right.get('fade_in') else 'unknown'}"]}}
    return _seal(call, fields, project, body, blocked, events, fields["scope"]["frames"])


def _click(call, base, left, right, frame, project, grid):
    """A short fade on the sound of a click at a cut: the sound side that has no fade yet, grouped with the picture."""
    fps = project["fps"]
    if left["f1"] != right["f0"]:
        return _stop(base, "review", "the events overlap or leave a gap: a sound click is not fixed here")
    lm, rm = next(iter(_partners(left, grid)), None), next(iter(_partners(right, grid)), None)
    if lm and _fade_frames(lm, "fade_out", fps) == 0:
        mate, key = lm, "fade_out"
    elif rm and _fade_frames(rm, "fade_in", fps) == 0:
        mate, key = rm, "fade_in"
    elif lm or rm:
        return _stop(base, "review", "the sound on both sides of the cut already has a fade, or its length is unknown: a person decides")
    else:
        return _stop(base, "review", "no grouped sound event at this cut: the click is not on a sound that a fade can reach")
    if mate["f1"] - mate["f0"] < SOUND_FADE:
        return _stop(base, "review", "the sound event is shorter than the fade")
    title = f"Repair: short sound fade at the cut at frame {frame}"
    body, blocked, events = _cut_plan(call, left, right, 0, 0, grid, project, title, follow=False)
    if blocked:
        return _stop(base, "unresolved", blocked[0])
    body["changes"].append({"id": "fix1", "step": {"action": "edit_event", "event_id": mate["id"], key: _secs(SOUND_FADE, fps)},
                            "why": f"a {SOUND_FADE}-frame fade on the sound at the cut: the click is a sample step"})
    events.append({"event": mate["id"], "track": mate["track"]})
    fields = {**base, "objective": {"frame": frame, "closes": "the click at the cut"}, "scope": {"frames": [left["f0"], right["f1"]], "track": left["track"]},
              "events": events, "check": {"left": left["id"], "right": right["id"], "overlap": 0, "fade": {"event": mate["id"], "side": key, "frames": SOUND_FADE}},
              "predicted": {"sound": {"event": mate["id"], "side": key, "existing": 0, "proposed": SOUND_FADE},
                            "kept": ["the picture of both events keeps its timing", "the other sound side keeps its fade and curve"]}}
    return _seal(call, fields, project, body, blocked, events, fields["scope"]["frames"])


def propose(call, base, finding, link, project, rows):
    """Fields of the proposal for a transition, a fade cut short or a sound click at one cut on the picture track, or a review with the reason."""
    fps = project["fps"]
    loc = repair.locate(finding, link, project, rows)
    if loc["status"] in ("unlinked", "wrong_project", "stale"):
        return _stop(base, "unresolved", loc["why"])
    seen, bad = repair._grid(repair._seen(rows, project), fps)
    if seen is None:
        return _stop(base, "unresolved", f"event {bad} is off the frame grid")
    frame = repair._frame(finding, fps)
    if frame is None:
        return _stop(base, "unresolved", "the finding has no position on the timeline")
    if frame in project.get("hard_cuts", ()):
        return _stop(base, "review", "a declared hard cut: never changed")
    pairs = [(a, b) for a in seen for b in seen if a["track"] == b["track"] and a["f0"] < b["f0"] <= frame <= a["f1"]]
    if not pairs:
        return _stop(base, "review", "no cut at this frame on a picture track: no two events meet there, a person checks the finding")
    if len(pairs) > 1:
        return _stop(base, "unresolved", "more than one cut at this frame: ambiguous")
    left, right = pairs[0]
    grid, bad = repair._lane(rows, fps, left["track"])
    if grid is None:
        return _stop(base, "unresolved", f"event {bad} is off the frame grid")
    if base["code"] == "sound_click":
        return _click(call, base, left, right, frame, project, grid)
    return _transition(call, base, left, right, frame, base["code"], project, grid)


def _split(width, out_l, in_r):
    """(x, y) that closes a hole of width frames, x into the earlier event and y into the later one, both at least one frame, as even as the handles allow."""
    fits = [(x, width - x) for x in range(1, width) if x <= out_l and width - x <= in_r]
    return min(fits, key=lambda pair: (abs(pair[0] - pair[1]), pair[0])) if fits else None


def _ripple(call, base, left, right, grid, project, width):
    """Fields of the ripple: every picture event from the hole on moves back by the hole, and so do the sound events grouped with them."""
    fps, track = project["fps"], left["track"]
    picture = sorted((row for row in grid if row["track"] == track and row["f0"] >= left["f0"]), key=lambda row: row["f0"])
    items, changes, events, blocked, sources, moved = [], [], [{"event": left["id"], "track": left["track"]}], [], {}, 0
    for number, row in enumerate(picture, 1):
        found, _, _, why = _handles(call, row, fps)
        if why:
            blocked.append(f"event {row['id']}: {why}")
            continue
        sources[found["id"]] = edit_plan._source_record(found)
        shift = row["f0"] >= right["f0"]
        if shift and row.get("locked"):
            blocked.append(f"event {row['id']} is locked: it would not move")
        items.append(_item(number, row, found, fps, row["f0"] - width if shift else row["f0"], row["f1"] - row["f0"]))
        if shift:
            events.append({"event": row["id"], "track": row["track"]})
            moved += 1
            for mate in _partners(row, grid):
                if mate.get("locked"):
                    blocked.append(f"the sound partner {mate['id']} is locked: it would not move")
                changes.append(({"action": "edit_event", "event_id": mate["id"], "start": _secs(mate["f0"] - width, fps)}, f"the sound of {row['id']} moves with it"))
                events.append({"event": mate["id"], "track": mate["track"]})
                moved += 1
    if blocked or not items:
        return _seal(call, {**base}, project, None, blocked or ["nothing to ripple"], [], [0, 0])
    span = [right["f0"] - width, max(row["f1"] - width if row["f0"] >= right["f0"] else row["f1"] for row in picture)]
    body = _body(project, track, f"Repair: ripple back by {width} frame(s) at frame {left['f1']}", items, changes, sources)
    fields = {**base, "objective": {"frame": left["f1"], "closes": f"the {width}-frame hole"}, "scope": {"frames": span, "track": left["track"]},
              "events": events, "check": {"left": left["id"], "right": right["id"], "overlap": 0}, "cost": {"moves": moved, "frames": width}}
    return _seal(call, fields, project, body, [], events, span)


def hole(call, base, left, right, project, rows):
    """The review of a hole longer than one frame, with named alternatives. Each executable alternative is stored as its own complete proposal."""
    fps = project["fps"]
    grid, bad = repair._lane(rows, fps, left["track"])
    if grid is None:
        return _stop(base, "unresolved", f"event {bad} is off the frame grid")
    by_id = {row["id"]: row for row in grid}
    left, right = by_id[left["id"]], by_id[right["id"]]
    width, choice = right["f0"] - left["f1"], f"{base['audit_key']}:{base['finding']}"
    _, _, out_l, _ = _handles(call, left, fps)
    _, in_r, _, _ = _handles(call, right, fps)
    split = _split(width, out_l, in_r)
    options = [("extend the earlier event into its source handle", width, 0, out_l, out_l >= width, f"the earlier event grows by {width} frame(s)"),
               ("extend the later event back into its source handle", 0, width, in_r, in_r >= width,
                f"the later event starts {width} frame(s) earlier; nothing after it moves"),
               ("extend both events into their handles", *(split or (0, 0)), None, split is not None,
                f"the earlier event grows and the later one starts earlier, {split[0]} and {split[1]} frame(s)" if split else "no split fits both handles")]
    alternatives = []
    for option, x, y, handle, possible, text in options:
        if not possible:
            alternatives.append({"option": option, "frames": width, "changes": text, "handle_frames": handle, "possible": False, "status": "not possible",
                                 "proposal": None, "why": ["the source handle is shorter than the hole"]})
            continue
        title = f"Repair: {option} at frame {left['f1']}"
        body, blocked, events = _cut_plan(call, left, right, x, y, grid, project, title)
        fields = {**base, "option": option, "choice": choice, "objective": {"frame": left["f1"], "closes": f"the {width}-frame hole"},
                  "scope": {"frames": [left["f0"], right["f1"]], "track": left["track"]}, "events": events,
                  "check": {"left": left["id"], "right": right["id"], "overlap": 0}, "cost": {"events": len(events), "frames": width}}
        sealed = _seal(call, fields, project, body, blocked, events, [left["f0"], right["f1"]])
        proposal, _ = repair._store_proposal(call, sealed)
        alternatives.append({"option": option, "frames": width, "changes": text, "handle_frames": handle, "possible": True, "status": sealed["status"],
                             "proposal": proposal, "cost": {"events": len(events)}, "why": sealed.get("blocked_by", [])})
    ripple = _ripple(call, {**base, "option": "ripple the later material back by the hole", "choice": choice}, left, right, grid, project, width)
    proposal, _ = repair._store_proposal(call, ripple)
    alternatives.append({"option": "ripple the later material back by the hole", "frames": width,
                         "changes": f"moves every later event on this track and its sound back by {width} frame(s): {ripple.get('cost', {}).get('moves', 0)} move(s)",
                         "handle_frames": None, "possible": ripple["status"] == "ready", "status": ripple["status"], "proposal": proposal,
                         "cost": ripple.get("cost", {}), "why": ripple.get("blocked_by", [])})
    alternatives.insert(0, {"option": HOLE_KEEP, "frames": width, "changes": "none", "handle_frames": None, "possible": True, "status": "kept", "proposal": None,
                            "why": []})
    alternatives.append({"option": HOLE_BLACK, "frames": width, "changes": "a new event the edit chooses: never invented footage", "handle_frames": None,
                         "possible": False, "status": "not executable", "proposal": None, "why": ["a black card or title is a new event, not a repair"]})
    return {**base, "status": "review", "predicted": {"gap_frames": width, "gap_ms": round(float(width / fps) * 1000, 1)},
            "scope": {"frames": [left["f1"], right["f0"]], "track": left["track"]},
            "events": [{"event": left["id"], "track": left["track"]}, {"event": right["id"], "track": right["track"]}], "objective": {}, "choice": choice,
            "alternatives": alternatives, "blocked_by": [f"a hole of {width} frames: nothing is repaired automatically; pick one alternative"]}


def closed(prop, new, fps):
    """Whether the stored check holds on an after snapshot (rows by id): the overlap of the two events, and the fade of one of them."""
    check = prop.get("check") or {}
    left, right = new.get(check.get("left")), new.get(check.get("right"))
    if left is None or right is None:
        return False
    end, start = repair._frames(left["start"] + left["duration"], fps), repair._frames(right["start"], fps)
    if end is None or start is None or end - start != check.get("overlap"):
        return False
    fade = check.get("fade")
    if fade is None:
        return True
    event = new.get(fade["event"])
    return event is not None and _fade_frames(event, fade["side"], fps) == fade["frames"]
