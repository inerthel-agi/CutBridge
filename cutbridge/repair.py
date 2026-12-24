"""cutbridge_repair: from audit findings to bounded, reviewed corrections (lot K).

Phases: classify (what a finding may lead to), propose (locate it on the timeline, make a typed edit_plan), critique (creative notes, never
run), preview (VEGAS dry run and protection check), apply (one unit, one explicit authorization, one job), verify (what the change did,
measured on two snapshots), status (the run's budget and stop). Localisation reads codes, frames and numbers only, never the text of a
finding. A run keeps its budget, digests and stop reason in documents, so a second process sees them.
"""

from fractions import Fraction
import hashlib
import json
import re

from . import clocks, direction, edit_plan, music as music_map, preferences, protection, quality, references, repair_fades, repair_sound, repair_titles, revision_compare
from .editorial import Action, IN_FILE
from .index import open_index
from .records.common import BOOL, EVENT, ID, RATE, REVISION, TOKEN, strings
from .repair_titles import caption_fix
from .schemas import TEXT, ToolError, obj

DET, CON, CRE, MAN = "deterministic", "contextual", "creative", "manual"
TICKS = clocks.TICKS
BUDGET = 3              # applies of one audit's repairs; the run stops at the next one
FLAT = 2                # verified iterations without gain before the run stops
RUN_KEYS = ("key", "budget", "used", "digests", "proposals", "flat", "stop", "last", "chain")   # the body of a repair_run; headers are the workspace's
NEAR = 12               # frames either side of a repair that are reported as nearby effects
TEMPO_TOLERANCE = 0.5   # bpm between the first and the last beat segment of a map: more is an unstable tempo
SPREAD_MS = 20.0        # residual spread of the measure above this is no constant delay
OPEN = ("ready", "review")   # statuses that a conflicting proposal leaves
FIELDS = ("start", "duration", "offset", "rate", "fade_in", "fade_out", "gain", "mute", "locked", "group", "path", "track")
# Every code quality.py can emit, with what a repair may do with it. Anything not listed is manual and never executes.
CLASS = {
    "black_flash": (DET, "one or two black frames between two pictures: a one-frame gap, closed from a verified handle"),
    "gap": (DET, "a gap in the picture found by the preflight: the same remedy as black_flash"),
    "true_peak_above_zero": (DET, "true peak above 0 dBTP: a bounded gain"),
    "true_peak_above": (DET, "true peak above the expectation: a bounded gain"),
    "loudness_below": (DET, "integrated loudness below the expectation: a bounded gain"),
    "loudness_above": (DET, "integrated loudness above the expectation: a bounded gain"),
    "music_over_speech": (DET, "music masks speech in separate stems: a bounded duck"),
    "sound_click": (DET, "a click at a cut: a short fade on the cut side"),
    "transition_without_overlap": (DET, "a transition with no overlap: the overlap is made inside the handles, or the cut stays hard"),
    "fade_cut_short": (DET, "a fade longer than the overlap it has: the overlap is lengthened inside the handles (no check emits it yet)"),
    "black": (CON, "black whose intent is unknown: planned or not is the edit's to say"),
    "black_outside_allowed": (CON, "black outside expect.allowed_black: a planned fade or a gap"),
    "black_borders": (CON, "bars around the picture: a reframe choice"),
    "light_flash": (CON, "the whole picture brightens or darkens for a few frames: a cut, a grade or an effect"),
    "still_picture": (CON, "a picture that does not change: a freeze, a still or a deliberate hold"),
    "repeated_frame": (CON, "a repeated frame in moving picture: a stutter to compare with the source"),
    "short_shot": (CON, "a very short shot: a leftover of a cut or a flash"),
    "cut_unexpected": (CON, "a cut that is not in expect.cuts"),
    "cuts_off_beat": (CON, "cuts away from the beat: a fix needs a confirmed accent and a steady tempo"),
    "lower_source_rate": (CON, "slower material: nothing to fix when the source has that rate"),
    "sound_cut_at_end": (CON, "the file ends while the sound still plays: a fade out or a hard end"),
    "silence": (CON, "silence: planned or a gap"),
    "level_jump": (CON, "the level changes at once: planned contrast or an uneven clip"),
    "very_dark": (CRE, "almost the whole picture is nearly black: a look to judge"),
    "very_bright": (CRE, "almost the whole picture is nearly white: a look to judge"),
    "kit_colour_absent": (CRE, "a colour of the kit is absent from the picture: a departure to judge"),
    "kit_rhythm_differs": (CRE, "the shot rhythm differs from the kit: a departure to judge"),
    "kit_loudness_differs": (CRE, "the loudness differs from the kit: a departure to judge"),
    "audio_starts_late": (MAN, "the sound starts after the picture: investigate; no shift is computed from stream ends"),
    "audio_starts_early": (MAN, "the sound starts before the picture: investigate; no shift is computed from stream ends"),
    "audio_ends_early": (MAN, "the sound ends early (a truncated stream): re-export; never padded with silence"),
    "audio_ends_late": (MAN, "the sound ends late: re-export; no shift is computed from stream ends"),
    "endpoints_unknown": (MAN, "stream endpoints are unknown: the sync check cannot run"),
    "stem_length_differs": (MAN, "a stem does not cover the file: export the stems over the same region"),
    "video_missing": (MAN, "no picture stream: export with video"),
    "audio_missing": (MAN, "no sound stream: export with audio"),
    "audio_absent": (MAN, "no sound stream: nothing to fix if silent is meant"),
    "audio_streams_multiple": (MAN, "more than one sound stream: choose the one that is delivered"),
    "variable_frame_rate": (MAN, "variable frame rate: export at a constant rate"),
    "frame_count_off": (MAN, "the frame count disagrees with the length and rate: export again"),
    "rate_differs_from_project": (MAN, "the file rate differs from the project: export at the project's rate"),
    "region_length_differs": (MAN, "the file length differs from the exported region: export again"),
    "export_warning": (MAN, "the renderer reported a warning: read it"),
    "frame_luma_low": (MAN, "a frame is nearly black by luma: look at it"),
    "frame_luma_high": (MAN, "a frame is nearly white by luma: look at it"),
    "frame_white_high": (MAN, "a frame is almost all white: look at it"),
    "mostly_black": (MAN, "most of the file is black: look at it"),
    "black_too_long": (MAN, "a black interval is too long: look at it"),
    "black_min_duration_long": (MAN, "a black interval is longer than expected: look at it"),
    "listing_truncated": (MAN, "the list of findings was cut: rerun with a narrower check"),
    "cut_missing": (MAN, "an expected cut is missing: compare with the edit"),
    "memory_case_not_named": (MAN, "the intention does not name a user's case: name it"),
    "declared": (MAN, "a declared exception was used: nothing to fix"),
    "source_overrun": (MAN, "the timeline reads past the end of a source: footage cannot be invented"),
    "media_offline": (MAN, "a source file is offline: restore or relink it"),
    "close_media_preference": (MAN, "the preference about closing media is not met: an export note"),
    "heavy_effect": (MAN, "a heavy effect: an export note"),
}
PROPOSED = {"black_flash": "gap", "gap": "gap", "true_peak_above_zero": "mix", "true_peak_above": "mix", "loudness_below": "mix",
            "loudness_above": "mix", "music_over_speech": "mix", "level_jump": "mix", "audio_ends_early": "mix", "audio_ends_late": "mix",
            "sound_click": "fade", "transition_without_overlap": "fade", "fade_cut_short": "fade"}


def classify_code(code):
    """(class, why, automatic). An unknown code is manual and never automatic: a new check cannot change a file by itself."""
    cls, why = CLASS.get(code, (MAN, "unknown code: no repair is known for it"))
    return cls, why, cls == DET


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _frames(ticks, fps):
    """Ticks as the nearest frame at fps, or None when the time is more than two ticks off the frame grid (VEGAS rounds to ticks)."""
    value = Fraction(ticks, TICKS) * fps
    nearest = round(value)
    return nearest if abs(value - nearest) <= Fraction(2, TICKS) * fps else None


def _ticks(frame, fps):
    return round(Fraction(frame) / fps * TICKS)


# Localisation

def _frame(finding, fps):
    """The finding's frame on the project grid, or None: timeline_frame, else preflight seconds that sit on the grid."""
    frame = finding.get("timeline_frame")
    if frame is None and isinstance(finding.get("timeline_start"), (int, float)) and not isinstance(finding["timeline_start"], bool):
        scaled = finding["timeline_start"] * float(fps)   # preflight gaps carry seconds only: a frame only when it sits on the grid
        frame = round(scaled) if abs(scaled - round(scaled)) < 0.01 else None
    return frame if isinstance(frame, int) and not isinstance(frame, bool) else None


def _grid(rows, fps):
    """The events with their frames: (list, None), or (None, id) for the first event that is off the frame grid."""
    grid = []
    for row in rows:
        first, end = _frames(row["start"], fps), _frames(row["start"] + row["duration"], fps)
        if first is None or end is None:
            return None, row["id"]
        grid.append({**row, "f0": first, "f1": end})
    return grid, None


def _seen(rows, project):
    """The events that can show a picture: on a video track that is neither muted nor an adjustment track. Sound under a hole does not fill it."""
    return [row for row in rows if row["track"] not in project.get("muted", ()) and ("video" not in project or row["track"] in project["video"])]


def _lane(rows, fps, track):
    """_grid of one track's events and of the events grouped with them: an event elsewhere may be off the frame grid."""
    groups = {row["group"] for row in rows if row["track"] == track and row.get("group")}
    return _grid([row for row in rows if row["track"] == track or row.get("group") in groups], fps)


def _tracks(project, track):
    """The plan's tracks for a change on this video track: those above it are named so that the plan addresses the right one."""
    order = project["video"].index(track)
    return [{"key": f"above{number}", "type": "video", "order": number, "role": "overlay"} for number in range(order)] + [
        {"key": "picture", "type": "video", "order": order, "role": "picture"}]


def locate(finding, link, project, rows):
    """Where a finding sits on the live timeline: {status, frame, covering, pairs} or a reason it cannot be placed.

    status: located (one event covers the frame, or one gap joins two events on one track), ambiguous (more than one candidate),
    unresolved (nothing fits), unlinked / wrong_project / stale (the render receipt does not belong to this project state)."""
    if not isinstance(link, dict) or link.get("status") != "joined":
        return {"status": "unlinked", "why": (link or {}).get("reason", "the finding has no render receipt")}
    if link.get("project_token") is None or link.get("revision") is None:
        return {"status": "unlinked", "why": "the render receipt does not name the project state it rendered"}
    if link["project_token"] != project["token"]:
        return {"status": "wrong_project", "why": "the render was made from another project"}
    if link["revision"] != project["revision"]:
        return {"status": "stale", "why": "the project changed after the render: read it and audit again"}
    fps = project["fps"]
    frame = _frame(finding, fps)
    if frame is None:
        return {"status": "unresolved", "why": "the finding has no position on the timeline"}
    grid, bad = _grid(_seen(rows, project), fps)
    if grid is None:
        return {"status": "unresolved", "why": f"event {bad} is off the frame grid"}
    covering = [row["id"] for row in grid if row["f0"] <= frame < row["f1"]]
    if covering:
        return {"status": "located" if len(covering) == 1 else "ambiguous", "frame": frame, "covering": covering, "pairs": []}
    # The hole runs from the end of the event before it to the start of the next one on the same track (any length).
    pairs = []
    for left in grid:
        after = [right for right in grid if right["track"] == left["track"] and right["f0"] > frame]
        if left["f1"] == frame and after:
            pairs.append((left, min(after, key=lambda right: right["f0"])))
    if len(pairs) == 1:
        return {"status": "located", "frame": frame, "covering": [], "pairs": [[pairs[0][0]["id"], pairs[0][1]["id"]]], "_pair": pairs[0]}
    return {"status": "ambiguous" if pairs else "unresolved", "frame": frame, "covering": [], "pairs": [[a["id"], b["id"]] for a, b in pairs],
            "why": "more than one gap of this frame" if pairs else "no event ends at this frame with one starting after it on its track"}


def _protected(call, frames, fps, events):
    """Names of protection rules that reach any of these events ({event, track}) inside a frame range. The connector's own rules when it
    enforces them (one protection_status read), else the advisory record. A rule that names no track or event reaches all of them."""
    lo, hi = _ticks(frames[0], fps), _ticks(frames[1], fps)
    status = call.bridge.status()
    if protection.connector_confirms(status):
        state = protection._tell(call, "protection_status", {})
        if not isinstance(state.get("rules"), list):   # fail closed: a repair is never ready on protection it cannot see
            raise ToolError("VEGAS did not say which ranges it protects: read protection status, then propose again. Nothing was stored.")
        rules = [{**rule, "start_ticks": round(float(rule["start"]) * clocks.TICKS), "end_ticks": round(float(rule["end"]) * clocks.TICKS)}
                 if "start" in rule and "end" in rule else {**rule, "start_ticks": 0, "end_ticks": protection.INF}   # no span: the whole timeline
                 for rule in state["rules"]]
    else:
        open_path = protection._beat(status).get("project")   # the heartbeat names the open project: other projects' records do not apply
        rules = [rule for key, record in protection._load(call.bridge.home).items() if not open_path or key == protection._key(open_path)
                 for rule in record.get("rules", [])]
    names = []
    for rule in rules:
        if int(rule["start_ticks"]) < hi and lo < int(rule["end_ticks"]) and any(
                (not rule.get("track_indices") or item["track"] in rule["track_indices"])
                and (not rule.get("event_ids") or item["event"] in [str(known) for known in rule["event_ids"]]) for item in events):
            names.append(str(rule.get("id") or "rule"))
    return names


# Proposals

def _snapshot(call, snapshot_id, facts=None):
    """(normalized snapshot, project, event rows). facts (rate, width, height, length) come from the caller: a stored snapshot does not hold them."""
    snap = revision_compare.load(call, snapshot_id)
    rows = [row for row in snap["rows"] if row.get("kind") == "event"]
    video = sorted(t["index"] for t in snap["tracks"] if t["type"] == "video" and not t.get("adjustment"))   # in the order that edit_plan numbers them
    project = {"token": snap["token"], "revision": snap["revision"], "fps": Fraction(facts["rate"]) if facts else None,
               "muted": {t["index"] for t in snap["tracks"] if t.get("mute")}, "video": video, "tracks": snap["tracks"], **(facts or {})}
    return snap, project, rows


def _gap(call, loc, project, rows):
    """A one-frame gap closed by lengthening the event before it, from its own source handle, with the sound that ends with it.
    Returns (plan body or None, blocked_by)."""
    left, right = loc["_pair"]
    fps, blocked = project["fps"], []   # only one-frame holes get here: _proposal sends longer ones to alternatives
    for side, event in (("fade_out", left), ("fade_in", right)):
        if event.get(side) and event[side][0]:
            blocked.append(f"a {side} fade touches the gap: a planned fade stays as it is")
    if left.get("locked"):
        blocked.append("the event before the gap is locked")
    if Fraction(left.get("rate") or 1) != 1:
        blocked.append("the event before the gap plays at another speed: its source is not measured for a one-frame change")
    found, after = _source(call, left["path"]), _source(call, right["path"])
    if found is None or not found.get("duration"):
        blocked.append("the source of the event before the gap is not in the media index: index it first")
    if after is None:
        blocked.append("the source of the event after the gap is not in the media index: index it first")
    if blocked:
        return None, blocked
    source_end = Fraction(left["offset"], TICKS) + Fraction(left["duration"], TICKS)
    if source_end + 1 / fps > clocks.exact(found["duration"]):
        return None, ["no source handle: the source ends before the gap can be closed (footage is never invented)"]
    new_frames = left["f1"] - left["f0"] + 1
    sound = [mate for mate in repair_fades._partners(left, _lane(rows, fps, left["track"])[0] or []) if mate["f1"] == left["f1"] and not mate.get("locked")
             and Fraction(mate.get("rate") or 1) == 1]
    # The plan describes the window around the gap, as it should read after the repair: the picture is covered from its origin to its end.
    body = {"title": f"Repair: one-frame gap at frame {loc['frame']}", "purpose": "repair",
            "timeline": {"rate": project["rate"], "length": right["f1"], "width": project["width"], "height": project["height"], "origin": left["f0"]},
            "sources": list({found["id"]: edit_plan._source_record(found), after["id"]: edit_plan._source_record(after)}.values()),
            "tracks": _tracks(project, left["track"]),
            "items": [{"id": "e1", "kind": "clip", "track": "picture", "source": found["id"], "in": clocks.text(Fraction(left["offset"], TICKS)),
                       "start": left["f0"], "frames": new_frames, "event_id": left["id"]},
                      {"id": "e2", "kind": "clip", "track": "picture", "source": after["id"], "in": clocks.text(Fraction(right["offset"], TICKS)),
                       "start": right["f0"], "frames": right["f1"] - right["f0"], "event_id": right["id"]}],
            "changes": [{"id": "gap1", "step": {"action": "edit_event", "event_id": left["id"], "duration": float(Fraction(new_frames) / fps)},
                         "why": f"extend one frame into the gap at frame {loc['frame']}", "item": "e1"}] +
                       [{"id": f"gap1s{number}", "step": {"action": "edit_event", "event_id": mate["id"], "duration": float(Fraction(mate["f1"] - mate["f0"] + 1) / fps)},
                         "why": f"the sound of {left['id']} ends with its picture"} for number, mate in enumerate(sound, 1)],
            "inputs": {}, "history": [{"what": f"one-frame gap at frame {loc['frame']} closed from the handle of event {left['id']}"}]}
    return body, []


def _proposal(call, audit_id, audit, finding, project, rows, music=None, sound=None):
    """One proposal (dict for repair_proposal) for one finding, or (None, reason) when the finding has no typed repair."""
    code = finding["code"]
    cls, why, _auto = classify_code(code)
    kind = "alignment" if code == "cuts_off_beat" else PROPOSED.get(code)
    if kind is None:
        return None, f"{code}: {cls}, no typed repair"
    fields = {"audit": audit_id, "audit_key": audit["audit_key"], "kind": kind, "class": cls, "code": code, "finding": finding["n"],
              "project": {"token": project["token"], "revision": project["revision"]}, "why": [why]}
    if kind == "alignment":
        return _align(call, fields, finding, music, project, rows), None
    if kind == "mix":
        return repair_sound.propose(call, fields, finding, audit, project, rows, sound), None
    if kind == "fade":
        return repair_fades.propose(call, fields, finding, audit.get("links", {}).get("render"), project, rows), None
    loc = locate(finding, audit.get("links", {}).get("render"), project, rows)
    if loc["status"] != "located":
        return {**fields, "status": "ambiguous" if loc["status"] == "ambiguous" else "unresolved", "predicted": {}, "scope": {},
                "blocked_by": [loc.get("why", loc["status"])], "objective": {}}, None
    if "_pair" not in loc:
        return {**fields, "status": "unresolved", "predicted": {}, "scope": {}, "blocked_by": ["the black is picture inside an event: it is content, not a gap"],
                "objective": {}}, None
    left, right = loc["_pair"]
    width = right["f0"] - left["f1"]
    if width != 1:
        return repair_fades.hole(call, fields, left, right, project, rows), None
    body, blocked = _gap(call, loc, project, rows)
    fields.update(objective={"frame": loc["frame"], "closes": "the one-frame gap"}, scope={"frames": [loc["frame"], loc["frame"] + 1], "track": left["track"]},
                  events=[{"event": left["id"], "track": left["track"]}] + [
                      {"event": change["step"]["event_id"], "track": next(row["track"] for row in rows if row["id"] == change["step"]["event_id"])}
                      for change in (body or {"changes": []})["changes"][1:]], baseline={"end": left["f1"], "next_start": right["f0"]},
                  predicted={"event_end_after": left["f1"] + 1, "nearby": NEAR}, blocked_by=blocked, status="unresolved")
    if blocked:
        return fields, None
    protect = _protected(call, (loc["frame"], loc["frame"] + 1), project["fps"], fields["events"])
    if protect:
        return {**fields, "status": "blocked", "blocked_by": [f"protection rule {name}" for name in protect]}, None
    try:
        plan = edit_plan.new_plan(call, body)["id"]
    except ToolError as error:
        return {**fields, "status": "refused", "blocked_by": [str(error)[:300]]}, None
    return {**fields, "status": "ready", "plan": plan}, None


def _source(call, path):
    """The media index entry of a path, or None when the index is unavailable, or the file is not in it or changed since."""
    try:
        with open_index(call.ws) as index:
            ident = index.find(path)
            found = index.source(ident) if ident else None
    except ToolError:
        return None
    return found if found and found["status"] == "current" else None


def alignment(time, doc, measure, fps, pinned=False):
    """Residual of a cut against the nearest accent of the music after a whole-frame move: {refused: why} or the move and what stays.
    The measure's delay is added to the map: the sound plays that much after its planned time. Only a constant delay is trusted."""
    fps = float(fps)
    if pinned:
        return {"refused": "a pinned off-beat cut is a choice: no fix"}
    bpms = [seg["bpm"] for seg in doc.get("segments", [])]
    if not bpms:
        return {"refused": "the music map has no beat segments: no beat to align to"}
    if max(bpms) - min(bpms) > TEMPO_TOLERANCE:
        return {"refused": "unstable tempo: the beat changes inside the map, no automatic fix"}
    if measure.get("verdict") != "constant_delay" or measure.get("matched", 0) < 2 or measure.get("delay_ms") is None:
        return {"refused": f"the measure does not confirm a constant delay ({measure.get('verdict')}, {measure.get('matched', 0)} matched)"}
    if (measure.get("residual_spread_ms") or 0) > SPREAD_MS:
        return {"refused": "the measure's residual spread is too wide for a fix"}
    delay, half = measure["delay_ms"] / 1000, 30 / bpms[0]
    near = [item["time"] + delay for item in doc.get("accents", []) if abs(item["time"] + delay - time) <= half]
    if not near:
        return {"refused": "no accent within half a beat of the cut"}
    best = min(near, key=lambda at: abs(at - time))
    if sum(1 for at in near if abs(at - time) - abs(best - time) < 1 / fps) > 1:
        return {"refused": "two accents are as near as one frame: ambiguous"}
    shift = best - time
    frames = round(shift * fps)
    if frames == 0:
        return {"refused": "the cut is already within one frame of the accent"}
    residual = shift - frames / fps
    return {"accent": round(best, 4), "shift_frames": frames, "shift_ms": round(shift * 1000, 1), "residual_frames": round(residual * fps, 2),
            "residual_ms": round(residual * 1000, 1)}


def _align(call, fields, finding, music, project, rows):
    fps = project["fps"]
    if music is None:
        return {**fields, "status": "review", "predicted": {}, "scope": {}, "objective": {}, "blocked_by": ["no music map and measure were given: the beat cannot be checked"]}
    grid, _ = _grid(_seen(rows, project), fps)
    frame = _frame(finding, fps)
    if grid is None or frame is None:
        return {**fields, "status": "unresolved", "predicted": {}, "scope": {}, "objective": {}, "blocked_by": ["the cut has no position on the frame grid"]}
    cut = _cut(frame, grid)
    if cut is None:
        return {**fields, "status": "unresolved", "predicted": {}, "scope": {}, "objective": {},
                "blocked_by": ["no edit cut at this frame: the frame is inside one event, or no two visible events meet there"]}
    found = alignment(float(Fraction(frame) / fps), music["doc"], music["measure"], float(fps), pinned=music["pinned"])
    if "refused" in found:
        return {**fields, "status": "unresolved", "predicted": {}, "scope": {}, "objective": {}, "blocked_by": [found["refused"]]}
    left, right = cut
    body, blocked = _move(call, cut, found["shift_frames"], project, rows)
    scope = {"frames": [left["f0"], right["f1"]], "track": left["track"]}
    events = [{"event": left["id"], "track": left["track"]}, {"event": right["id"], "track": right["track"]}] + [
        {"event": change["step"]["event_id"], "track": next(row["track"] for row in rows if row["id"] == change["step"]["event_id"])}
        for change in (body or {"changes": []})["changes"]]   # the grouped sound that moves with each picture
    fields.update(objective={"closes": "the cut meets the accent"}, scope=scope, predicted=found, baseline={"cut": frame, "left": left["id"]},
                  events=events, blocked_by=blocked, status="unresolved")
    if blocked:
        return fields
    protect = _protected(call, scope["frames"], fps, events)
    if protect:
        return {**fields, "status": "blocked", "blocked_by": [f"protection rule {name}" for name in protect]}
    try:
        plan = edit_plan.new_plan(call, body)["id"]
    except ToolError as error:
        return {**fields, "status": "refused", "blocked_by": [str(error)[:300]]}
    return {**fields, "status": "ready", "plan": plan}


def _cut(frame, grid):
    """The two events that meet at a frame on one track (the earlier one ends where the later one starts): (earlier, later) or None."""
    pairs = [(a, b) for a in grid for b in grid if a["track"] == b["track"] and a["f1"] == frame and b["f0"] == frame]
    return pairs[0] if len(pairs) == 1 else None


def _mates(rows, fps, event):
    """The grouped partners of an event (its sound, or its picture) on the frame grid: (list, None), or (None, id) when one is off it."""
    if not event.get("group"):
        return [], None
    mates, bad = _grid([row for row in rows if row.get("group") == event["group"] and row["id"] != event["id"]], fps)
    return (mates, None) if mates is not None else (None, bad)


def _mate_blocked(call, mate, fps, frames, shift):
    """Why a grouped partner cannot take its new span of frames (its in point moves by shift frames), or None: its own source must be indexed."""
    if mate.get("locked"):
        return f"grouped event {mate['id']} is locked"
    if Fraction(mate.get("rate") or 1) != 1:
        return f"grouped event {mate['id']} plays at another speed: its source is not measured for a move"
    if mate.get("offset") is None:
        return f"the source offset of grouped event {mate['id']} is not read: review its sound by hand"
    found = _source(call, mate["path"])
    if found is None or not found.get("duration"):
        return f"the source of grouped event {mate['id']} is not in the media index: index it first"
    begin = Fraction(mate["offset"], clocks.TICKS) + Fraction(shift) / fps
    if begin < 0:
        return f"no source handle: grouped event {mate['id']} would begin before the first frame of its source"
    if begin + Fraction(frames) / fps > clocks.exact(found["duration"]):
        return f"no source handle: grouped event {mate['id']} would read past the end of its source (footage is never invented)"
    return None


def _move(call, cut, shift, project, rows):
    """A plan that moves a cut by shift frames: the earlier event grows or shrinks, the later one starts at the new cut and keeps its picture.
    The grouped sound of each event moves with it (edit steps). Returns (plan body or None, blocked_by). Each event keeps its source handle:
    no in point before the source's start, no out point past its end."""
    left, right = cut
    fps, blocked = project["fps"], []
    for event in (left, right):
        if event.get("locked"):
            blocked.append(f"event {event['id']} is locked")
        if Fraction(event.get("rate") or 1) != 1:
            blocked.append(f"event {event['id']} plays at another speed: its source is not measured for a move")
    new_left, new_right = left["f1"] - left["f0"] + shift, right["f1"] - left["f1"] - shift
    if new_left < 1 or new_right < 1:
        blocked.append("the move leaves one of the two events empty")
    found, after = _source(call, left["path"]), _source(call, right["path"])
    if found is None or not found.get("duration"):
        blocked.append("the source of the earlier event is not in the media index: index it first")
    if after is None or not after.get("duration"):
        blocked.append("the source of the later event is not in the media index: index it first")
    partners = {}
    for event in (left, right):
        partners[event["id"]], bad = _mates(rows, fps, event)
        if partners[event["id"]] is None:
            blocked.append(f"grouped event {bad} is off the frame grid: its sound cannot be checked")
        elif any((mate["f0"], mate["f1"]) != (event["f0"], event["f1"]) for mate in partners[event["id"]]):
            blocked.append(f"a grouped event of {event['id']} does not share its span: review the sound by hand")
    if not blocked:
        blocked += [why for mate in partners[left["id"]] for why in [_mate_blocked(call, mate, fps, new_left, 0)] if why]
        blocked += [why for mate in partners[right["id"]] for why in [_mate_blocked(call, mate, fps, new_right, shift)] if why]
    if blocked:
        return None, blocked
    left_in = Fraction(left["offset"], clocks.TICKS)
    right_in = Fraction(right["offset"], clocks.TICKS) + Fraction(shift) / fps
    if right_in < 0:
        return None, ["no source handle: the later event would begin before the first frame of its source"]
    if left_in + Fraction(new_left) / fps > clocks.exact(found["duration"]):
        return None, ["no source handle: the earlier event would read past the end of its source (footage is never invented)"]
    body = {"title": f"Repair: cut moved {shift:+d} frame(s) at frame {left['f1']}", "purpose": "repair",
            "timeline": {"rate": project["rate"], "length": right["f1"], "width": project["width"], "height": project["height"], "origin": left["f0"]},
            "sources": list({found["id"]: edit_plan._source_record(found), after["id"]: edit_plan._source_record(after)}.values()),
            "tracks": _tracks(project, left["track"]),
            "items": [{"id": "e1", "kind": "clip", "track": "picture", "source": found["id"], "in": clocks.text(left_in), "start": left["f0"],
                       "frames": new_left, "event_id": left["id"]},
                      {"id": "e2", "kind": "clip", "track": "picture", "source": after["id"], "in": clocks.text(right_in), "start": left["f1"] + shift,
                       "frames": new_right, "event_id": right["id"]}],
            "changes": [{"id": f"mv{number}", "step": {"action": "edit_event", "event_id": mate["id"], "duration": float(Fraction(new_left) / fps)},
                         "why": f"the sound of {left['id']} ends with its picture"} for number, mate in enumerate(partners[left["id"]], 1)] +
                      [{"id": f"mvr{number}", "step": {"action": "edit_event", "event_id": mate["id"], "start": float(Fraction(left["f1"] + shift) / fps),
                                                        "duration": float(Fraction(new_right) / fps),
                                                        "offset": float(Fraction(mate["offset"], clocks.TICKS) + Fraction(shift) / fps)},
                        "why": f"the sound of {right['id']} starts with its picture"} for number, mate in enumerate(partners[right["id"]], 1)],
            "inputs": {}, "history": [{"what": f"cut at frame {left['f1']} moved {shift} frame(s) to meet an accent"}]}
    return body, []


def _objective(prop):
    """The frame where the objective is read on a render: a gap's frame, or the moved cut."""
    if prop["kind"] == "alignment":
        return prop["baseline"]["cut"] + prop["predicted"]["shift_frames"]
    return prop["objective"]["frame"] if "frame" in prop["objective"] else prop["objective"]["frames"][0]


def _native_done(prop, old, new):
    """A title or an effect window holds the times that were planned, and a moved title no longer has the settings it had."""
    ident, planned = prop["events"][0]["event"], prop["predicted"]["after"]
    if ident not in old or ident not in new:
        return False
    row = new[ident]
    timed = all(abs(row[key] - repair_titles.ticks_of(planned[key])) <= repair_titles.EPS for key in ("start", "duration") if key in planned)
    return timed and ("location" not in planned or row["generator"] != old[ident]["generator"])


def _ours(call, key, start, end):
    """The corrections of one audit that lead from one project revision to another, in order: [] when they are the same, None when anything else
    changed the project between them. A correction that moved later events is not in the chain: the audit's times no longer hold after it."""
    path, at = [], start
    for step in _run_latest(call, key)[1].get("chain", []) if start != end else []:
        if step["before"] == at:
            path.append(step)
            at = step["after"]
            if at == end:
                break
    return path if at == end else None


def _shows(call, prop, link, after):
    """The render is of the after state, or of a later one that only holds more corrections of the same audit."""
    return link.get("status") == "joined" and link.get("project_token") == after["token"] and link.get("revision") is not None \
        and _ours(call, prop["audit_key"], after["revision"], link["revision"]) is not None


def _render_check(call, audit_id, prop, after, at):
    """What a fresh render's audit shows at the objective frame: None without a render, else {audit, checked, why} or {audit, checked, objective}.
    The render must be of the after state (_shows) and must not be the audit the repair was proposed from."""
    if not audit_id:
        return None
    if prop["kind"] in ("title", "effect"):
        return {"audit": audit_id, "checked": False, "why": "an audit does not measure where a title sits or what an effect window shows: look at the picture"}
    audit = quality._load(call.ws, audit_id)
    link = (audit.get("links") or {}).get("render") or {}
    if audit["audit_key"] == prop["audit_key"]:
        return {"audit": audit_id, "checked": False, "why": "the audit is the one this repair was proposed from: it cannot show the result"}
    if not _shows(call, prop, link, after):
        return {"audit": audit_id, "checked": False, "why": "the render is not of the after state (its link, project token or revision differs)"}
    still = [item["n"] for item in audit["findings"] if item["code"] == prop["code"] and isinstance(item.get("timeline_frame"), int)
             and abs(item["timeline_frame"] - at) <= 1]
    return {"audit": audit_id, "checked": True, "objective": not still, "still_present": still[:20]}


def _rivals(call, prop_id, prop):
    """Open proposals stored by earlier calls for the same project state whose events or frames overlap this one (their ids)."""
    found = []
    for doc_id, info in call.ws.index().items():
        if info.get("type") != "repair_proposal" or doc_id == prop_id or "superseded_by" in info:
            continue
        doc, modified = call.ws.read(doc_id, info)
        if doc is None or modified or doc.get("project") != prop.get("project") or doc.get("digest") == prop.get("digest"):
            continue
        if doc.get("status") in OPEN and _overlap(doc, prop):
            found.append(doc_id)
    return found


def _policy_refusal(call, prop, preview_id):
    """Why the stored dry run of this repair is not eligible under the protection policy, or None (apply_unit checks the rest)."""
    for doc_id, info in call.ws.index().items():
        if info.get("type") != "preview":
            continue
        doc, modified = call.ws.read(doc_id, info)
        if doc and not modified and doc.get("preview_id") == preview_id and doc.get("plan") == prop["plan"]:
            policy = doc.get("policy")
            if isinstance(policy, dict) and not policy.get("eligible", False):
                rules = [str(item.get("rule")) for item in policy.get("violations", [])[:3] if isinstance(item, dict)]
                return ", ".join(rules) or "a rule of the protection policy"
    return None


def _caption(audit_id, audit_key, caption, zone):
    fix = caption_fix(caption["box"], zone)
    base = {"audit": audit_id, "audit_key": audit_key, "kind": "title", "class": CON, "caption": caption["id"], "objective": {}, "scope": {}, "events": [],
            "why": ["a declared caption box against the safe zone"]}
    if "refused" in fix:
        return {**base, "code": "caption_geometry_unknown" if caption["box"] is None else "caption_larger_than_zone", "status": "unresolved", "predicted": {},
                "blocked_by": [fix["refused"]]}
    if not fix["moved"]:
        return None
    return {**base, "code": "caption_outside_safe_zone", "status": "review", "predicted": fix,
            "blocked_by": ["the caption position is set in the subtitle tool or the kit: nothing is edited here"]}


def _title_fields(call, audit_id, audit_key, item, zone, project, rows):
    """One native title's placement or window (K7): a ready plan, or the reason it cannot change; None when it is already placed."""
    base = {"audit": audit_id, "audit_key": audit_key, "kind": "title", "class": CON, "code": "title_placement", "caption": f"title {item['event_id']}",
            "objective": {"closes": "the title sits inside its safe zone and window"}, "why": ["a declared title box and window against the safe zone"],
            "project": {"token": project["token"], "revision": project["revision"]}, "events": [], "scope": {}}
    row = next((r for r in rows if r["id"] == item["event_id"]), None)
    if row is None:
        return {**base, "status": "unresolved", "predicted": {}, "blocked_by": ["the event is not in the snapshot: capture the timeline again"]}
    decision = repair_titles.title_decision(row, item.get("box"), zone, item.get("window"))
    if decision.get("fine"):
        return None
    return _native(call, base, row, decision, project, [repair_titles.secs(row["start"])])


def _effect_fields(call, audit_id, audit_key, item, project, rows):
    """One declared effect window that must cover a measured moment (K7): a ready plan that extends or shortens it, or a reason."""
    base = {"audit": audit_id, "audit_key": audit_key, "kind": "effect", "class": CON, "code": "effect_window_misses_moment", "caption": f"effect {item['event_id']}",
            "objective": {"closes": "the declared window covers the measured moment and its tail"}, "why": ["a declared effect window against a measured moment"],
            "project": {"token": project["token"], "revision": project["revision"]}, "events": [], "scope": {}}
    row = next((r for r in rows if r["id"] == item["event_id"]), None)
    if row is None:
        return {**base, "status": "unresolved", "predicted": {}, "blocked_by": ["the event is not in the snapshot: capture the timeline again"]}
    decision = repair_titles.window_decision(row, item["moment"], item["tail"], True)
    if decision.get("fine"):
        return None
    return _native(call, base, row, decision, project, [item["moment"]])


def _native(call, base, row, decision, project, times):
    """Stores one native decision: ready with its plan, blocked by protection, refused by the plan's own check, or unresolved."""
    fps = project["fps"]
    f0, f1 = _frames(row["start"], fps), _frames(row["start"] + row["duration"], fps)
    base.update(events=[{"event": row["id"], "track": row["track"]}], scope={"frames": [f0, f1] if f0 is not None and f1 is not None else [], "track": row["track"]},
                predicted={"comparison": repair_titles.comparison(project["token"], times)})
    if "refused" in decision or f0 is None or f1 is None:
        return {**base, "status": "unresolved", "blocked_by": [decision.get("refused", f"event {row['id']} is off the frame grid")]}
    base["predicted"].update(before=decision["before"], after=decision["after"], **({"direction": decision["direction"]} if "direction" in decision else {}),
                             kept=decision.get("kept", []))
    base["objective"] = {**base["objective"], "frames": [f0, f1]}
    protect = _protected(call, (f0, f1), fps, base["events"])
    if protect:
        return {**base, "status": "blocked", "blocked_by": [f"protection rule {name}" for name in protect]}
    changes = [{"id": f"c{number}", "step": step, "why": base["why"][0]} for number, step in enumerate(decision["steps"], 1)]
    body = {"title": f"Repair: {base['caption']}", "purpose": "repair",
            "timeline": {"rate": project["rate"], "length": f1, "width": project["width"], "height": project["height"], "origin": f0},
            "sources": [], "tracks": [], "items": [], "changes": changes, "inputs": {}, "history": [{"what": f"{base['caption']} changed: {base['code']}"}],
            "gaps": [{"start": f0, "end": f1, "why": "a change to an event already on the timeline: no picture is built by this plan"}]}
    try:
        plan = edit_plan.new_plan(call, body)["id"]
    except ToolError as error:
        return {**base, "status": "refused", "blocked_by": [str(error)[:300]]}
    return {**base, "status": "ready", "plan": plan}


def _overlap(a, b):
    """Two proposals touch one event, or one track over the same frames. Alternatives of one hole share a choice and never conflict."""
    if a.get("choice") and a.get("choice") == b.get("choice"):
        return False
    if {item["event"] for item in a.get("events", [])} & {item["event"] for item in b.get("events", [])}:
        return True
    sa, sb = a.get("scope") or {}, b.get("scope") or {}
    return bool(sa.get("frames") and sb.get("frames") and sa.get("track") == sb.get("track") and sa["frames"][0] < sb["frames"][1] and sb["frames"][0] < sa["frames"][1])


def _conflicts(built):
    """Overlapping open proposals block each other: neither runs until a person picks one."""
    pairs = [(a, b) for i, a in enumerate(built) for b in built[i + 1:] if a["status"] in OPEN and b["status"] in OPEN and _overlap(a, b)]
    for a, b in pairs:
        for item, other in ((a, b), (b, a)):
            item["status"] = "blocked"
            item["blocked_by"] = [*item["blocked_by"], f"conflicts with {other.get('caption') or 'finding ' + str(other.get('finding'))}: pick one"]


def _digest_of(fields):
    return _digest({key: value for key, value in fields.items() if key not in ("digest", "run")})


def _store_proposal(call, fields):
    fields = {**fields, "digest": _digest_of(fields)}
    return call.put("repair_proposal", fields)["id"], fields


def _propose(call, request):
    audit = quality._load(call.ws, request["audit"])
    _snap, project, rows = _snapshot(call, request["snapshot"], request["project"])
    project["hard_cuts"] = set(request.get("hard_cuts", []))   # frames the plan declares as deliberate hard cuts
    wanted = set(request.get("findings", []))
    if (request.get("captions") or request.get("titles")) and "safe_zone" not in request:
        raise ToolError("Caption and title boxes need the safe zone they are checked against: give safe_zone. Nothing was stored.")
    music = None if "music" not in request else {"doc": music_map.load_map(call, request["music"]["map"]), "measure": request["music"]["measure"],
                                                 "pinned": bool(request["music"].get("pinned"))}
    built, skipped = [], {}
    link = (audit.get("links") or {}).get("render") or {}
    since = _ours(call, audit["audit_key"], link.get("revision"), project["revision"]) if link.get("status") == "joined" and link.get("revision") else None
    if since:   # only this audit's own corrections came after its render: its other findings still hold, and those corrected are done
        audit = {**audit, "links": {**audit["links"], "render": {**link, "revision": project["revision"]}}}
    corrected = {_stored(call, step["proposal"])[1].get("finding") for step in since or []}
    for finding in audit["findings"]:
        if wanted and finding["n"] not in wanted:
            continue
        if finding["n"] in corrected:
            skipped["already corrected"] = skipped.get("already corrected", 0) + 1
            continue
        fields, _reason = _proposal(call, request["audit"], audit, finding, project, rows, music, request.get("sound"))
        if fields is None:
            skipped[finding["code"]] = skipped.get(finding["code"], 0) + 1
            continue
        built.append(fields)
    for caption in request.get("captions", []):
        fields = _caption(request["audit"], audit["audit_key"], caption, request["safe_zone"])
        if fields is not None:
            built.append(fields)
    for item in request.get("titles", []):   # native titles only: a burned-in or unknown-box title is refused inside, never edited
        fields = _title_fields(call, request["audit"], audit["audit_key"], item, request["safe_zone"], project, rows)
        if fields is not None:
            built.append(fields)
    reported = []
    for item in request.get("effects", []):   # an undeclared window is reported, never changed
        if not item["declared"]:
            reported.append(item["event_id"])
            continue
        fields = _effect_fields(call, request["audit"], audit["audit_key"], item, project, rows)
        if fields is not None:
            built.append(fields)
    _conflicts(built)
    for fields in built:   # a proposal that overlaps one stored by an earlier call waits for a person to pick one
        rivals = _rivals(call, None, fields) if fields["status"] in OPEN else []
        if rivals:
            fields.update(status="blocked", blocked_by=[*fields.get("blocked_by", []), f"conflicts with stored proposal {rivals[0]}: pick one"])
    stored, refused = [], []
    for fields in built:
        proposal_id, stored_fields = _store_proposal(call, fields)
        stored.append({"proposal": proposal_id, "n": fields.get("finding", fields.get("caption")), "code": stored_fields["code"], "class": stored_fields["class"],
                       "status": stored_fields["status"], "kind": stored_fields["kind"]})
        if stored_fields["status"] == "refused":
            refused.append(proposal_id)
    return {"audit": request["audit"], "snapshot": request["snapshot"], "proposals": stored[:50], "proposals_total": len(stored),
            "not_proposed": dict(sorted(skipped.items())[:30]), "refused": refused[:20], "reported": reported[:20],
            "next": "preview a ready proposal with its id; review proposals with status review or blocked by hand"}


# Reading

def _rows_of(audit):
    out = []
    for finding in audit["findings"]:
        cls, why, auto = classify_code(finding["code"])
        out.append({"n": finding["n"], "code": finding["code"], "severity": finding["severity"], "class": cls, "automatic": auto, "why": why,
                    "domain": finding["domain"], **({"frame": finding["frame"]} if "frame" in finding else {})})
    return out


def _classify(call, request):
    audit = quality._load(call.ws, request["audit"])
    rows = _rows_of(audit)
    counts = {cls: sum(1 for row in rows if row["class"] == cls) for cls in (DET, CON, CRE, MAN)}
    return {"audit": request["audit"], "audit_key": audit["audit_key"], "verdict": audit["verdict"], "counts": counts,
            "unknown_codes": sorted({row["code"] for row in rows if row["why"].startswith("unknown code")}),
            **call.page("findings", rows, audit["audit_key"]), "next": "propose repairs for the automatic classes, with a snapshot of the timeline"}


DELIBERATE = ("breathing", "build_up")   # plan roles that declare a pause or a long take
HOLD = re.compile(r"pause|long[- ]take|longue? prise|plan[- ]sequence|plan long")   # the user's words for a deliberate hold (folded text)


def _declared(call, request):
    """(spans, brief_hold): plan sequences of a deliberate role as [start, end, id, role] in frames, and whether the sealed brief's
    own words (quoted statements) declare a hold, without a place."""
    spans, brief_hold = [], False
    if "plan" in request:
        for item in call.document(request["plan"], "edit_plan")[0].get("sequences", []):
            if item.get("role") in DELIBERATE:
                spans.append([item["start"], item["end"], item["id"], item["role"]])
    if "brief" in request:
        document, info = call.document(request["brief"], "brief")
        if "sealed" not in info:
            raise ToolError("The brief is not sealed: seal it before a critique reads its declarations. Nothing was read.")
        brief_hold = any(HOLD.search(direction.fold(str(item.get("quote") or item.get("text") or ""))) for item in document.get("statements", [])
                         if item.get("origin") in ("quoted", "user"))
    return spans, brief_hold


def _critique(call, request):
    """Creative notes only: evidence, an alternative and a trade-off each. A declared pause is not a defect; two sources of taste that
    disagree give exactly one question; nothing here is executable."""
    audit = quality._load(call.ws, request["audit"])
    spans, brief_hold = _declared(call, request)
    by, frames = {}, {}
    for finding in audit["findings"]:
        by.setdefault(finding["code"], []).append(finding["n"])
        frames[finding["n"]] = finding.get("timeline_frame")   # a file frame is not on the timeline: only a linked render's frame places a hold
    notes, declared, unplaced_hold = [], [], False
    for code, about in (("still_picture", "long hold"), ("repeated_frame", "repetition")):
        accidental, undetermined = [], []
        for n in by.get(code, []):
            span = next((s for s in spans if isinstance(frames[n], int) and s[0] <= frames[n] < s[1]), None)
            if span:
                declared.append({"about": about, "evidence": [n], "source": f"plan sequence {span[2]} ({span[3]})"})
            elif not isinstance(frames[n], int):
                undetermined.append(n)
            else:
                accidental.append(n)   # the brief's words name a pause, but no span holds this frame: a hold to question, not to declare
                unplaced_hold = unplaced_hold or (brief_hold and code == "still_picture")
        if undetermined:
            notes.append({"about": about, "evidence": undetermined[:10], "suggestion": "the timeline frame is unknown without a linked render: check these by hand",
                          "alternative": "keep the hold if it is deliberate", "trade_off": "a check by hand against a guessed place in the timeline"})
        if accidental and code == "still_picture":
            notes.append({"about": about, "evidence": accidental[:10], "suggestion": "shorten the hold or cut to a related shot",
                          "alternative": "keep the hold as a deliberate long take, declared in the plan or the brief", "trade_off": "presence and mood against pacing"})
        elif accidental:
            notes.append({"about": about, "evidence": accidental[:10], "suggestion": "tighten the motion or accept the stutter as the look",
                          "alternative": "a hold on purpose, declared in the intention", "trade_off": "a hold reads as a choice only when it is named"})
    if "short_shot" in by:
        notes.append({"about": "pacing", "evidence": by["short_shot"][:10], "suggestion": "remove the leftover shots",
                      "alternative": "keep the flashes as a rhythm device", "trade_off": "energy against clarity"})
    if "very_dark" in by or "very_bright" in by:
        notes.append({"about": "exposure", "evidence": sorted(by.get("very_dark", []) + by.get("very_bright", []))[:10],
                      "suggestion": "grade the exposure", "alternative": "keep the mood", "trade_off": "readability against atmosphere"})
    taste = preferences.resolve(call.bridge, request.get("context") or {})
    applicable = {}
    for row in taste.get("applicable", []):
        if "setting" in row:
            applicable.setdefault(row["setting"]["parameter"], []).append(row)
    disagreements = []
    if "reference_departures" in request:
        found = call.document(request["reference_departures"], "reference_departures")[0]
        for measure in found["unintended"]:
            trait = references.MEASURE_TRAIT.get(measure, measure)
            evidence = [row for row in found["rows"] if row.get("measure") == measure]
            if trait in applicable:   # a preference speaks on this trait: the two sources of taste are asked, not merged
                prefs = applicable[trait]
                disagreements.append({"trait": trait, "measure": measure, "preferences": [row["id"] for row in prefs], "reference": found["reference"],
                                      "values": [row["setting"]["value"] for row in prefs]})
            else:
                notes.append({"about": f"reference: {trait}", "evidence": evidence[:4], "suggestion": "follow the reference on this trait or record the departure as an exception",
                              "alternative": "keep the departure: the candidate's own look", "trade_off": "fidelity to the chosen reference against the candidate's identity"})
    question = taste.get("question")   # a contradiction between preferences already names its one question
    if question is None and disagreements:
        first = disagreements[0]
        question = (f"Your preference {first['preferences'][0]} sets {first['trait']} to {first['values'][0]}, but the chosen reference departs on it "
                    f"and the selection does not mark it: which one applies to this video?")
    if question is None and unplaced_hold:
        question = "The sealed brief declares a long take or pause, but no plan sequence places it: which frames are deliberate?"
    questions = [question] if question else []
    return {"audit": request["audit"], "notes": notes[:20], "declared": declared[:20], "disagreements": disagreements[:10],
            "questions": questions[:1], "authority": "creative: never applied, never a defect", "executable": False,
            "next": "decide each note in the review; a critique never proposes or applies an edit"}


def _preview(call, request):
    _id, prop = _stored(call, request["proposal"])
    if prop["status"] != "ready":
        raise ToolError(f"Proposal {request['proposal']} is {prop['status']}: it cannot be previewed. Nothing was queued.")
    project = edit_plan._project(call)
    if project["revision"] != prop["project"]["revision"] or project["project_token"] != prop["project"]["token"]:
        raise ToolError("The project changed since this proposal was made: propose again from a fresh snapshot. Nothing was queued.")
    fps = Fraction(call.document(prop["plan"], "edit_plan")[0]["timeline"]["rate"])
    if _protected(call, prop["scope"]["frames"], fps, prop["events"]):   # every event the plan changes, not only the first (a ripple moves later ones)
        raise ToolError("A protection rule now reaches this repair. Nothing was queued.")
    reply = edit_plan._preview(call, prop["plan"], 0)
    refusal = _policy_refusal(call, prop, reply["preview_id"])
    if refusal:
        return {**reply, "verdict": "blocked", "proposal": request["proposal"], "protection": {"blocked": True, "policy": refusal}, "class": prop["class"],
                "next": "the dry run's protection policy is not eligible: nothing will be applied; propose a narrower repair"}
    return {**reply, "proposal": request["proposal"], "protection": {"blocked": False}, "class": prop["class"],
            "next": "apply with preview_id and an explicit authorization (by user, with the approval quoted)" if reply.get("verdict") != "blocked" else
                    "the forecast is blocked: nothing will be applied"}


def _stored(call, proposal_id):
    return proposal_id, call.document(proposal_id, "repair_proposal")[0]


def _run_latest(call, key):
    best = None
    for doc_id, info in call.ws.index().items():
        if info.get("type") == "repair_run" and "superseded_by" not in info:
            doc, modified = call.ws.read(doc_id, info)
            if doc is not None and not modified and doc["key"] == key and (best is None or (info.get("seq") or 0) > best[2]):
                best = (doc_id, doc, info.get("seq") or 0)
    if best is None:
        return None, {"key": key, "budget": BUDGET, "used": 0, "digests": [], "proposals": [], "flat": 0}
    return best[0], {name: best[1][name] for name in RUN_KEYS if name in best[1]}


def _write(call, run_id, run, **changes):
    """A new state of the run, superseding the last one: returns (new id, its fields)."""
    fields = {**run, **changes}
    return call.put("repair_run", fields, supersedes=run_id)["id"], fields


def _stop_reason(run, prop, revision):
    if run.get("stop"):
        return f"stopped earlier ({run['stop']['reason']})"
    if run["used"] >= run["budget"]:
        return "budget"
    if prop["digest"] in run["proposals"]:
        return "repeated_proposal"
    if revision in run["digests"]:
        return "repeated_state"
    if run["flat"] >= FLAT:
        return "no_progress"
    return None


def _apply(call, request):
    prop_id, prop = _stored(call, request["proposal"])
    auth = dict(request["authorization"])
    if prop["status"] != "ready":
        raise ToolError(f"Proposal {prop_id} is {prop['status']}: only a ready proposal is applied. Nothing was queued.")
    if auth["by"] == "policy" and prop["class"] != DET:
        raise ToolError(f"A policy may authorize only deterministic repairs; {prop['code']} is {prop['class']}. Nothing was queued.")
    if auth["by"] != "user":
        auth.pop("partial_ok", None)   # a partial forecast is accepted by a person only, never by a policy
    rivals = _rivals(call, prop_id, prop)
    if rivals:
        raise ToolError(f"Proposal {prop_id} conflicts with stored proposal {rivals[0]}: pick one of them. Nothing was queued.")
    refusal = _policy_refusal(call, prop, request["preview_id"])
    if refusal:
        raise ToolError(f"The dry run's protection policy is not eligible ({refusal}). Nothing was queued.")
    run_id, run = _run_latest(call, prop["audit_key"])
    reason = _stop_reason(run, prop, request["expected_revision"])
    if reason:
        if not run.get("stop"):   # the first stop stays the record: a later refusal does not rename it
            run_id, run = _write(call, run_id, run, stop={"reason": reason, "proposal": prop_id})
        way_on = f" {run['used']} corrections were made from this audit: export and audit again, a new audit starts a new run." if reason == "budget" else ""
        raise ToolError(f"The repair run stopped: {reason}. No further automatic change is made. Nothing was queued.{way_on}")
    held = run
    run_id, run = _write(call, run_id, run, used=run["used"] + 1, proposals=[*run["proposals"], prop["digest"]],
                         digests=[*run["digests"], request["expected_revision"]], last={"proposal": prop_id, "state": "sending"})
    try:
        result = edit_plan.apply_unit(call, prop["plan"], 0, request["preview_id"], request["project_token"], request["expected_revision"], auth)
    except Exception as error:   # any failure after the run was written is a stop: the next apply is judged on this state, never on a half-sent one
        if isinstance(error, ToolError) and re.search("nothing (was queued|ran)", str(error), re.I):   # but a refusal sent nothing: it spends no iteration
            _write(call, run_id, held, last={"proposal": prop_id, "state": "refused"})
            raise
        _write(call, run_id, run, stop={"reason": "failed", "proposal": prop_id, "why": str(error)[:300]}, last={"proposal": prop_id, "state": "failed"})
        raise
    if result["state"] != "completed":
        _write(call, run_id, run, stop={"reason": "not_completed", "proposal": prop_id}, last={"proposal": prop_id, "state": result["state"]})
    else:
        after = call.document(result["execution"], "execution")[0].get("revision_after")
        step = [] if after is None or (prop.get("cost") or {}).get("moves") else [{"proposal": prop_id, "before": request["expected_revision"], "after": after}]
        _write(call, run_id, run, last={"proposal": prop_id, "state": "completed"}, chain=[*run.get("chain", []), *step][-20:])
    return {"proposal": prop_id, "execution": result["execution"], "state": result["state"], "job_id": result["job_id"], "next": result["next"]}


def _verify(call, request):
    prop_id, prop = _stored(call, request["proposal"])
    if prop["kind"] == "mix":
        return repair_sound.verify(call, request, prop_id, prop)
    fps = Fraction(call.document(prop["plan"], "edit_plan")[0]["timeline"]["rate"])
    before, _facts, rows_before = _snapshot(call, request["before"])
    after, _facts, rows_after = _snapshot(call, request["after"])
    if before["token"] != prop["project"]["token"] or before["revision"] != prop["project"]["revision"]:
        raise ToolError("The before snapshot is not the one the proposal was made from. Nothing was stored.")
    if after["token"] != before["token"]:
        raise ToolError("The after snapshot is another project. Nothing was stored.")
    old = {row["id"]: row for row in rows_before}
    new = {row["id"]: row for row in rows_after}
    targets = {item["event"] for item in prop["events"]}
    changed = []
    for event_id in sorted(old.keys() | new.keys()):
        if event_id not in old or event_id not in new:
            changed.append({"event": event_id, "fields": ["added" if event_id not in old else "removed"]})
            continue
        diff = [key for key in FIELDS if old[event_id].get(key) != new[event_id].get(key)]
        if diff:
            changed.append({"event": event_id, "fields": diff})
    collateral = [item for item in changed if item["event"] not in targets]
    frame = prop["scope"]["frames"][0]
    if prop["kind"] == "alignment":   # the cut meets the accent: the earlier event now ends at the moved cut
        left = prop["baseline"]["left"]
        closed = left in new and _frames(new[left]["start"] + new[left]["duration"], fps) == _objective(prop)
    elif prop["kind"] in ("title", "effect"):
        closed = _native_done(prop, old, new)
    elif prop.get("check"):   # a transition's overlap, a closed hole or a sound fade (repair_fades.propose stores a check; one-frame gaps have none)
        closed = repair_fades.closed(prop, new, fps)
    else:
        closed = False
        for event_id in targets:
            if event_id in new:
                closed = _frames(new[event_id]["start"] + new[event_id]["duration"], fps) == frame + 1
    nearby = []
    for item in collateral:
        row = new.get(item["event"]) or old.get(item["event"])
        at = _frames(row["start"], fps) if row else None
        if at is not None and abs(at - frame) <= NEAR:
            nearby.append(item["event"])
    verdict = "keep" if closed and not collateral else "unresolved" if closed else "revert"
    claim = _render_check(call, request.get("render"), prop, after, _objective(prop))
    if claim and claim.get("checked") and not claim["objective"] and verdict == "keep":
        verdict = "unresolved"   # the render still shows the defect at the objective frame
    output = bool(claim and claim.get("checked") and claim["objective"] and verdict == "keep")
    run_id, run = _run_latest(call, prop["audit_key"])
    run_id, run = _write(call, run_id, run, flat=0 if verdict == "keep" else run["flat"] + 1)
    if verdict == "unresolved":
        _write(call, run_id, run, stop={"reason": "collateral" if collateral else "render", "proposal": prop_id})
    stored = call.put("repair_verdict", {"proposal": prop_id, "before": request["before"], "after": request["after"], "recommendation": verdict,
                                         "objective": {"frame": frame, "closed": closed}, "nearby": {"events": nearby[:20], "window": NEAR},
                                         "collateral": collateral[:200], "output": output, **({"render": claim} if claim else {}),
                                         "why": ["the output claim needs a fresh render of the after state, audited on its own"]})["id"]
    if output:
        text = f"checked on render {claim['audit']}: the objective is absent there"
    elif claim is None:
        text = "not claimed: no render was checked"
    elif not claim.get("checked"):
        text = f"not claimed: {claim['why']}"
    elif claim["objective"]:
        text = "not claimed: the render shows the objective met, but the timeline changed elsewhere (collateral)"
    else:
        text = "not claimed: the render still shows the defect at the objective frame"
    return {"verdict": stored, "recommendation": verdict, "objective_met": closed, "collateral": len(collateral), "output": text,
            "next": "keep, or revert by proposing the inverse change; read the stop reason in status"}


def _status(call, request):
    if "proposal" in request:
        _id, prop = _stored(call, request["proposal"])
        key = prop["audit_key"]
    else:
        key = quality._load(call.ws, request["audit"])["audit_key"]
    run_id, run = _run_latest(call, key)
    return {"run": run_id, "budget": run["budget"], "used": run["used"], "remaining": max(0, run["budget"] - run["used"]), "flat": run["flat"],
            "stop": run.get("stop"), "last": run.get("last"), "next": "a stopped run makes no automatic change: a person decides" if run.get("stop") else
            "propose or apply the next ready proposal"}


# Schemas

ID_LIST = {"type": "array", "maxItems": 50, "items": {"type": "integer", "minimum": 1, "maximum": 100000}}
UNIT = {"type": "number", "minimum": 0, "maximum": 1}
BOX = obj({"x": UNIT, "y": UNIT, "w": UNIT, "h": UNIT}, ("x", "y", "w", "h"))
CAPTION = obj({"id": TEXT, "box": {"anyOf": [BOX, {"type": "null"}]}}, ("id", "box"))   # box null: a burned-in title of unknown geometry
WINDOW = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number", "minimum": 0, "maximum": 86400}}   # seconds: the plan's declared span
TITLE = obj({"event_id": EVENT, "box": {"anyOf": [BOX, {"type": "null"}]}, "window": WINDOW}, ("event_id", "box"))   # a native title (generator event)
EFFECT = obj({"event_id": EVENT, "moment": {"type": "number", "minimum": 0, "maximum": 86400}, "tail": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600},
              "declared": BOOL}, ("event_id", "moment", "tail", "declared"))   # moment: measured seconds; undeclared windows are only reported
CONTEXT = obj({"project": TEXT, "series": TEXT, "genre": TEXT, "sequence": TEXT, "effect": TEXT})   # the scope the preferences are resolved for
MEASURE = obj({"verdict": strings("constant_delay", "progressive_drift", "inconsistent", "no_match"),
               "matched": {"type": "integer", "minimum": 0, "maximum": 100000}, "delay_ms": {"type": ["number", "null"], "minimum": -5000, "maximum": 5000},
               "residual_spread_ms": {"type": ["number", "null"], "minimum": 0, "maximum": 5000}}, ("verdict", "matched"))   # the music measure's reply, as given
MUSIC = obj({"map": ID, "measure": MEASURE, "pinned": {"type": "boolean"}}, ("map", "measure"))
# Sound: the measured file (default: the audit's target), the music stem of a duck, speech spans in timeline seconds, and whether the source is known clipped.
SOUND = obj({"path": IN_FILE, "music": IN_FILE, "speech": {"type": "array", "maxItems": 200, "items": obj({"start": {"type": "number", "minimum": 0, "maximum": 86400},
             "end": {"type": "number", "minimum": 0, "maximum": 86400}}, ("start", "end"))}, "clipped": BOOL}, ())
# The timeline's facts as the caller read them from VEGAS (a stored snapshot holds none of them).
PROJECT = obj({"rate": RATE, "width": {"type": "integer", "minimum": 1, "maximum": 32768}, "height": {"type": "integer", "minimum": 1, "maximum": 32768}},
              ("rate", "width", "height"))
AUTH = obj({"by": strings("user", "policy"), "text": TEXT, "policy": ID, "partial_ok": BOOL}, ("by", "text"))   # partial_ok: a person accepts unverified facts
ACTIONS = {
    "classify": Action(_classify, obj({"audit": ID}, ("audit",)),
                       "Lists a stored audit's findings with their class (deterministic, contextual, creative, manual) and whether each may run. Changes nothing.",
                       example={"audit": "audit0001"}, pages="findings"),
    "propose": Action(_propose, obj({"audit": ID, "snapshot": ID, "findings": ID_LIST, "project": PROJECT, "music": MUSIC,
                                     "captions": {"type": "array", "maxItems": 50, "items": CAPTION}, "safe_zone": BOX, "sound": SOUND,
                                     "hard_cuts": {"type": "array", "maxItems": 200, "items": {"type": "integer", "minimum": 0, "maximum": 2147483647}},
                                     "titles": {"type": "array", "maxItems": 50, "items": TITLE}, "effects": {"type": "array", "maxItems": 50, "items": EFFECT}},
                                    ("audit", "snapshot", "project")),
                      "Locates findings on a snapshot of the timeline and stores one proposal each: a typed repair plan, or a review with the reason. "
                      "Music (map and measure) checks cut alignment; caption boxes with a safe zone check title position. Native titles (titles) move "
                      "inside the safe zone or their window; declared effect windows (effects) are extended or shortened to a measured moment.",
                      access="store", example={"audit": "audit0001", "snapshot": "snapshot0001", "findings": [1],
                                               "project": {"rate": "25/1", "width": 1920, "height": 1080}},
                      conditions=("A proposal is ready only when its frame is located and its source handle is known.",)),
    "critique": Action(_critique, obj({"audit": ID, "plan": ID, "brief": ID, "reference_departures": ID, "context": CONTEXT}, ("audit",)),
                       "Creative notes from a stored audit, each with evidence, an alternative and a trade-off. A pause or long take that the plan "
                       "(breathing or build-up sequences) or the sealed brief declares is not a defect. Preferences and a reference's departures that "
                       "disagree give one question. Never applied.",
                       example={"audit": "audit0001"}),
    "preview": Action(_preview, obj({"proposal": ID}, ("proposal",)),
                      "Dry-runs a ready proposal in VEGAS against the live project and checks protection. Changes nothing.", access="vegas_read",
                      example={"proposal": "repair0001"}),
    "apply": Action(_apply, obj({"proposal": ID, "preview_id": TOKEN, "project_token": TOKEN, "expected_revision": REVISION, "authorization": AUTH},
                                ("proposal", "preview_id", "project_token", "expected_revision", "authorization")),
                    "Sends one ready repair as one VEGAS job after a matching preview and an explicit authorization. Never resent.", access="vegas_edit",
                    example={"proposal": "repair0001", "preview_id": "0" * 32, "project_token": "f" * 32, "expected_revision": "0" * 16,
                             "authorization": {"by": "user", "text": "Approved in chat."}},
                    conditions=("A policy authorizes only deterministic repairs and only with the brief's delegation.",)),
    "verify": Action(_verify, obj({"proposal": ID, "before": ID, "after": ID, "render": ID}, ("proposal", "before", "after")),
                     "Compares two snapshots: the objective, the nearby effects and the collateral changes. Recommends keep, revert or unresolved. "
                     "An output claim needs render: the audit of a fresh render of the after state.",
                     access="store", example={"proposal": "repair0001", "before": "snapshot0001", "after": "snapshot0002"}),
    "status": Action(_status, obj({"proposal": ID, "audit": ID}, ()),
                     "The repair run of an audit or proposal: budget, applies used, verified iterations without gain, and the stop reason.",
                     example={"audit": "audit0001"}),
}
