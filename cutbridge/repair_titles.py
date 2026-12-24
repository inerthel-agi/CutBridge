"""Title and effect-window decisions for repair proposals (lot K, K7). Pure geometry and time: no file, no VEGAS.

Boxes are fractions of the frame {x, y, w, h}: x and y are the top-left corner, y counted from the top. VEGAS Location is the text
centre as a fraction, y counted from the bottom (subtitles.py). A native title is a Titles & Text generator event; a burned-in title
(a plain file, no generator) or a title whose box is not declared is never an editable event. A decision is a refusal, nothing to do,
or the smallest change: only the Location or the times that must move, and the parameters that stay as they are.
"""

from . import clocks

TITLE = "Titles & Text"
KEPT = ("text", "font", "size", "colour", "outline", "preset")   # a Location change writes no other parameter: these stay as they are
EPS = 2   # ticks: a time this close to the declared one is the same time


def secs(ticks):
    return round(ticks / clocks.TICKS, 6)


def ticks_of(seconds):
    return round(seconds * clocks.TICKS)


def _push(at, size, zone_at, zone_size):
    if at < zone_at:
        return zone_at - at
    if at + size > zone_at + zone_size:
        return zone_at + zone_size - (at + size)
    return 0


def caption_fix(box, zone):
    """Smallest move that puts a declared box inside the safe zone. {refused: why} for a burned-in or unknown title (no box) or a box
    larger than the zone, else {dx, dy, after: {x, y}, moved}."""
    if box is None:
        return {"refused": "burned-in title with unknown geometry: never an editable event"}
    if box["w"] > zone["w"] or box["h"] > zone["h"]:
        return {"refused": "the box is larger than the safe zone: resize it, do not move it"}
    dx = _push(box["x"], box["w"], zone["x"], zone["w"])
    dy = _push(box["y"], box["h"], zone["y"], zone["h"])
    return {"dx": round(dx, 4), "dy": round(dy, 4), "after": {"x": round(box["x"] + dx, 4), "y": round(box["y"] + dy, 4)}, "moved": bool(dx or dy)}


def centre(box):
    """VEGAS Location of a box: the centre, x from the left and y from the bottom."""
    return [box["x"] + box["w"] / 2, 1 - (box["y"] + box["h"] / 2)]


def comparison(token, times):
    """The picture that would show the change, as the exact call to make. Offered only: nothing is taken or read here."""
    return {"offer": {"tool": "vegas_snapshot", "arguments": {"times": [round(t, 3) for t in times], "project_token": token}},
            "taken": False, "why": "a picture is offered for a visual check: call it when media transfer allows it; nothing was taken"}


def title_decision(row, box, zone, window=None):
    """What may change for one title (row: a snapshot event in ticks; box: declared or None; window: [start, end] seconds or None).
    Returns {refused}, {fine: True} or {steps, kept, before, after}: the steps are edit_plan changes in VEGAS's own words."""
    generator = row.get("generator")
    if not generator:
        return {"refused": "burned-in title (a file, not a generator): never an editable event"}
    if generator[0] != TITLE:
        return {"refused": f"generator {generator[0]} is not a title: nothing is edited"}
    if box is None:
        return {"refused": "title of unknown geometry: never an editable event; declare its box"}
    fix = caption_fix(box, zone)
    if "refused" in fix:
        return fix
    steps, before, after = [], {"box": box, "start": secs(row["start"]), "duration": secs(row["duration"])}, {}
    if fix["moved"]:
        cx, cy = centre(box)
        point = [round(cx + fix["dx"], 4), round(cy - fix["dy"], 4)]   # x moves with dx; y from the bottom moves against dy
        steps.append({"action": "set_effect", "event_id": row["id"], "plugin": TITLE, "generator": True, "parameters": [{"name": "Location", "point": point}]})
        after["box"] = {"x": fix["after"]["x"], "y": fix["after"]["y"], "w": box["w"], "h": box["h"]}
        after["location"] = point
    start, end = row["start"], row["start"] + row["duration"]
    if window is not None:
        low, high = ticks_of(window[0]), ticks_of(window[1])
        new_start, new_end = max(start, low), min(end, high)
        if new_end <= new_start:
            return {"refused": "the title lies outside its declared window: nothing of it is left"}
        if abs(new_start - start) > EPS or abs(new_end - end) > EPS:
            step = {"action": "edit_event", "event_id": row["id"], "duration": secs(new_end - new_start)}
            if abs(new_start - start) > EPS:
                step["start"] = secs(new_start)
            steps.append(step)
            after["start"], after["duration"] = secs(new_start), secs(new_end - new_start)
    if not steps:
        return {"fine": True}
    if row.get("locked"):
        return {"refused": "the title is locked: nothing is moved"}
    if row.get("group"):
        return {"refused": "the title is grouped: a change would move its partners"}
    return {"steps": steps, "kept": list(KEPT), "before": before, "after": {**before, **after}}


def window_decision(row, moment, tail, declared):
    """A declared effect window must cover a measured moment (seconds) and end tail seconds after it. Undeclared windows are only reported.
    Returns {reported}, {refused}, {fine: True} or {steps, before, after, direction}: the window is extended or shortened, nothing else moves."""
    if not declared:
        return {"reported": "the window is not declared: it is reported and nothing is changed"}
    start, end = row["start"], row["start"] + row["duration"]
    low, want_end = min(start, ticks_of(moment)), ticks_of(moment) + ticks_of(tail)
    if abs(low - start) <= EPS and abs(want_end - end) <= EPS:
        return {"fine": True}
    if not row.get("generator"):
        return {"refused": "not a generator effect: a footage event would be trimmed and its picture shift, so nothing is changed"}
    if row.get("locked"):
        return {"refused": "the event is locked: nothing is moved"}
    if row.get("group"):
        return {"refused": "the event is grouped: a change would move its partners"}
    step = {"action": "edit_event", "event_id": row["id"], "duration": secs(want_end - low)}
    if abs(low - start) > EPS:
        step["start"] = secs(low)
    edges = [label for label, moved in (("start earlier", low < start), ("end later", want_end > end), ("end earlier", want_end < end)) if moved]
    return {"steps": [step], "before": {"start": secs(start), "end": secs(end)}, "after": {"start": secs(low), "end": secs(want_end)}, "direction": edges}
