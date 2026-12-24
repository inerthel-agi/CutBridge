"""Sound repairs (lot K, K5): one bounded gain, track volume or duck, proposed from an audit's level finding as an edit_plan.

A proposal changes only what the snapshot shows: one event's gain_db (VEGAS keeps it at 0 or below, so it only lowers), one audio
track's volume_db, or one duck on an audio track that has no envelope yet. Candidates are the snapshot's audio events of the measured
file (of the music stem for a duck). Several candidates, an envelope a duck would replace, a clipped source, an unread value, a change
above MAX_DB and a missing music stem are reviews: nothing runs from them. The predicted level is the measured value plus the change;
verify reads a fresh audit of the after state and compares it with that prediction.
"""

from fractions import Fraction
import array
import sys

from . import clocks, edit_plan, media, quality
from .schemas import ToolError

MAX_DB = 12.0               # the largest change of one proposal: a bigger one is a decision for a person
TRACK_DB = (-60.0, 12.0)    # vegas_set_audio volume_db
EVENT_DB = -60.0            # edit_event gain_db is 0 or below
CLIP_RUN = 3                # full-scale samples in a row: the flat tops of a clipped source
CLIP_CHECK = -0.5           # dBTP from which a source is checked for flat tops
TOLERANCE_DB = 0.5          # verify: the fresh measure against the prediction
OBJECTIVE_DB = 0.1          # verify: the limit is met when the fresh measure is within this of it (the measure's own rounding)
RELEASE = 0.8               # seconds a duck lasts after its speech (the envelope's default release)
ENDS = ("audio_ends_early", "audio_ends_late")


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _at(ticks, fps):
    return round(Fraction(ticks, clocks.TICKS) * fps)


def clipped(path):
    """Runs of CLIP_RUN or more full-scale samples in the first audio stream of a file (0 when none)."""
    done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", "0:a:0",
                       "-f", "s16le", "-ac", "1", "-ar", "48000", "-"], 1800)
    samples = array.array("h")
    samples.frombytes(done.stdout[:len(done.stdout) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    runs = run = 0
    for value in samples:
        run = run + 1 if abs(value) >= 32767 else 0
        if run == CLIP_RUN:
            runs += 1
    return runs


def _held(fields, status, why, predicted=None, **parts):
    """A proposal that is not ready: its status, the reasons, and what was predicted or named so far."""
    return {**fields, "status": status, "predicted": predicted or {}, "scope": {}, "objective": {}, "events": [], "blocked_by": why, **parts}


def _track(project, index):
    return next((track for track in project["tracks"] if track["index"] == index), None)


def _order(project, index):
    """The plan's track order of an audio track: its position among the project's own audio tracks (edit_plan maps it back)."""
    typed = sorted(t["index"] for t in project["tracks"] if t["type"] == "audio" and not t.get("adjustment"))
    return typed.index(index) if index in typed else None


def _tracks(order, role, **fields):
    """The plan's tracks for a change on this audio track: those above it are named so that the plan addresses the right one."""
    return [{"key": f"above{number}", "type": "audio", "order": number, "role": "effects"} for number in range(order)] + [
        {"key": "sound", "type": "audio", "order": order, "role": role, **fields}]


def _candidates(rows, path):
    return [row for row in rows if row["type"] == "audio" and quality._same_path(row["path"] or "", path)]


def _listed(events):
    """The events of a proposal as the stored record holds them: at most 16 (the schema's limit); a review names the first ones."""
    return [{"event": row["id"], "track": row["track"]} for row in events[:16]]


def _body(project, title, tracks, changes=(), ducks=(), extra=()):
    """A plan that writes sound only: no items, every frame of its timeline marked as meant to be without picture."""
    rows = project["rows"]
    fps = project["fps"]
    length = max([1, *[_at(row["start"] + row["duration"], fps) for row in rows], *extra])
    return {"title": title, "purpose": "repair", "timeline": {"rate": project["rate"], "length": length, "width": project["width"],
            "height": project["height"], "origin": 0}, "sources": [], "tracks": tracks, "items": [], "inputs": {},
            "gaps": [{"start": 0, "end": length, "why": "audio-only repair: the picture is not written here"}],
            **({"changes": list(changes)} if changes else {}), **({"ducks": list(ducks)} if ducks else {}),
            "history": [{"what": title}]}


def propose(call, fields, finding, audit, project, rows, sound):
    """The sound proposal of one finding: ready (a stored plan) or held with its reasons. Stores only the plan it makes."""
    sound = sound or {}
    code, value, limit, unit = finding["code"], finding.get("value"), finding.get("limit"), finding.get("unit")
    if code in ENDS:
        return _held(fields, "review", [f"the sound ends {code.rsplit('_', 1)[1]}: export again; a stream is never padded or shifted"], {"seconds": value})
    if not (_num(value) and _num(limit)):
        return _held(fields, "unresolved", ["the measure or its limit is missing"])
    if code == "level_jump":
        return _held(fields, "review", ["a level change may be planned contrast: a person decides; no change is proposed"], {"change_db": value})
    project = {**project, "rows": rows}
    if code == "music_over_speech":
        return _duck(call, fields, finding, audit, project, sound, value, limit, unit)
    region = ((audit.get("links") or {}).get("render") or {}).get("region")
    return _level(call, fields, code, sound.get("path") or audit["target"]["path"], project, sound, value, limit, unit, region)


def _heard(events, region):
    """The events that the measured export holds: all of them without a region."""
    if not region or not _num(region.get("start")) or not _num(region.get("duration")):
        return events
    first, last = (Fraction(str(value)) * clocks.TICKS for value in (region["start"], region["start"] + region["duration"]))
    return [row for row in events if row["start"] < last and row["start"] + row["duration"] > first]


def _level(call, fields, code, path, project, sound, value, limit, unit, region=None):
    """One gain or volume change that brings a peak or a loudness to its limit. region: the span of the project that was measured."""
    from .repair import _protected
    true_peak, fps = code.startswith("true_peak"), project["fps"]
    measure = "true_peak_dbfs" if true_peak else "integrated_lufs"
    needed = round(limit - value, 3)
    predicted = {"measure": measure, "unit": unit, "measured": value, "limit": limit, "change_db": needed, "predicted": round(value + needed, 3),
                 "bound_db": MAX_DB}
    direction = "at_least" if code == "loudness_below" else "at_most"
    if (direction == "at_most" and needed >= 0) or (direction == "at_least" and needed <= 0):
        return _held(fields, "unresolved", [f"{measure} {value} is not outside its limit {limit}: nothing to correct"], predicted)
    if abs(needed) > MAX_DB:
        return _held(fields, "review", [f"the change of {needed} dB is more than the {MAX_DB:g} dB bound: a limiter or a new mix is a person's choice"], predicted)
    events = _candidates(project["rows"], path)
    if not events:
        return _held(fields, "unresolved", [f"no audio event of {path} is on the timeline: name the source to change in sound.path. Nothing was changed"], predicted)
    given = sound.get("clipped")
    flag = given if given is not None else (clipped(path) > 0 if true_peak and value >= CLIP_CHECK else None)
    predicted["clipping"] = "given by the caller" if given is not None else "not checked" if flag is None else "flat tops found" if flag else "none found"
    if flag:
        return _held(fields, "unresolved", ["the source has clipped flat tops: a gain cannot restore the lost samples; export or source the file again"], predicted)
    heard = _heard(events, region)
    if needed < 0 and len(heard) == 1:   # one event of the file was measured: its own gain, which only lowers
        row = heard[0]
        if not _num(row.get("gain")):
            return _held(fields, "review", ["the event's gain_db is not reported: its level is unknown"], predicted, candidates=_listed(events))
        new = round(row["gain"] + needed, 3)
        if new < EVENT_DB:
            return _held(fields, "review", [f"the event would reach {new} dB: below the range of its gain"], predicted)
        change, step = {"kind": "gain", "event": row["id"], "track": row["track"], "to": new}, {"action": "edit_event", "event_id": row["id"], "gain_db": new}
        changes, affected, track_set = [{"id": "gain1", "step": step, "why": f"lower the event by {-needed} dB", "item": "sound"}], [row], {}
    else:   # the volume of the one audio track that carries the file
        tracks_of = sorted({row["track"] for row in events})
        if len(tracks_of) != 1:
            return _held(fields, "review", ["the file sits on more than one audio track: pick the track or the event"], predicted, candidates=_listed(events))
        track = _track(project, tracks_of[0])
        if track is None or track.get("volume") is None:
            return _held(fields, "review", ["the track volume is not reported: its level is unknown"], predicted, candidates=_listed(events))
        new = round(track["volume"] + needed, 3)
        if not TRACK_DB[0] <= new <= TRACK_DB[1]:
            return _held(fields, "review", [f"the track would reach {new} dB: outside its volume range"], predicted)
        if len(events) > 16:
            return _held(fields, "review", [f"{len(events)} events of this file sit on the track: a change of its volume names at most 16"], predicted)
        change, changes, affected, track_set = {"kind": "volume", "track": track["index"], "to": new}, [], events, {"volume_db": new}
    order = _order(project, change["track"])
    if order is None:
        return _held(fields, "unresolved", ["the track is not an audio track of the project"], predicted)
    tracks = _tracks(order, "effects", **track_set)
    starts, ends = [_at(row["start"], fps) for row in affected], [_at(row["start"] + row["duration"], fps) for row in affected]
    scope = [min(starts), max(ends)]
    names = _protected(call, scope, fps, [{"track": row["track"], "event": row["id"]} for row in affected])
    if names:
        return _held(fields, "blocked", [f"protection rule {name}" for name in names], predicted)
    body = _body(project, f"Repair: {measure} {value} to {limit} at {path}", tracks, changes, extra=scope)
    try:
        plan = edit_plan.new_plan(call, body)["id"]
    except ToolError as error:
        return _held(fields, "refused", [str(error)[:300]], predicted)
    return {**fields, "status": "ready", "predicted": predicted, "change": change, "plan": plan, "blocked_by": [],
            "scope": {"frames": scope, "track": change["track"]}, "events": _listed(affected),
            "objective": {"measure": measure, "limit": limit, "predicted": predicted["predicted"], "direction": direction, "unit": unit},
            "baseline": {"measured": value}}


def _duck(call, fields, finding, audit, project, sound, value, limit, unit):
    """A duck of the music under the speech, from the stems. Its depth is the change the limit needs, at most MAX_DB."""
    from .repair import _protected
    fps = project["fps"]
    # One envelope covers every speech span, and a later duck would replace it: the most masked passage under it sets the depth.
    # A passage without a place on the timeline may lie under it too, so it counts.
    given = [[item["start"], item["end"]] for item in sound.get("speech", [])]
    value = min([value, *(row["value"] for row in audit["findings"] if given and row["code"] == finding["code"] and _num(row.get("value"))
                          and (not _num(row.get("timeline_start")) or _overlaps(row, given)))])
    needed = round(limit - value, 3)
    if needed <= 0:
        return _held(fields, "unresolved", [f"the music is {value} dB under the speech, not under its limit {limit}: nothing to duck"],
                     {"measure": "music_gap_db", "measured": value, "limit": limit})
    depth = -min(MAX_DB, needed)
    predicted = {"measure": "music_gap_db", "unit": unit or "dB", "measured": value, "limit": limit, "change_db": round(-depth, 3),
                 "depth_db": round(depth, 3), "predicted": round(value - depth, 3), "bound_db": MAX_DB}
    if not sound.get("music"):
        return _held(fields, "review", ["no music stem was given: the balance is unverified and the music cannot be targeted"], predicted)
    if needed > MAX_DB:
        return _held(fields, "review", [f"the duck of {needed} dB needed is more than the {MAX_DB:g} dB bound: a person decides"], predicted)
    music = _candidates(project["rows"], sound["music"])
    if not music:
        return _held(fields, "unresolved", ["no audio event of the music stem is on the timeline: nothing to duck"], predicted)
    tracks_of = sorted({row["track"] for row in music})
    if len(tracks_of) != 1:
        return _held(fields, "review", ["the music sits on more than one audio track: pick the track"], predicted, candidates=_listed(music))
    track = _track(project, tracks_of[0])
    if track is None or track.get("envelope") is None:
        return _held(fields, "review", ["the track's volume envelope is not reported: a duck cannot be checked against it"], predicted)
    if track["envelope"]:
        return _held(fields, "review", [f"the track has an envelope of {len(track['envelope'])} point(s): a duck would replace it, and only the user can allow that"],
                     predicted, candidates=_listed(music))
    if "speech" in sound:
        spans = [(round(item["start"] * float(fps)), round(item["end"] * float(fps))) for item in sound["speech"]]
    elif "timeline_start" in finding and "timeline_end" in finding:
        spans = [(round(finding["timeline_start"] * float(fps)), round(finding["timeline_end"] * float(fps)))]
    else:
        return _held(fields, "unresolved", ["the masked span has no place on the timeline: give the speech spans in sound.speech"], predicted)
    spans = [span for span in spans if span[0] >= 0 and span[0] < span[1]]
    if not spans:
        return _held(fields, "unresolved", ["no speech span lies on the timeline"], predicted)
    order = _order(project, track["index"])
    if order is None:
        return _held(fields, "unresolved", ["the track is not an audio track of the project"], predicted)
    tail = round(RELEASE * float(fps))
    scope = [min(span[0] for span in spans), max(span[1] for span in spans) + tail]
    names = _protected(call, scope, fps, [{"track": row["track"], "event": row["id"]} for row in music])
    if names:
        return _held(fields, "blocked", [f"protection rule {name}" for name in names], predicted)
    ducks = [{"track": "sound", "speech": [{"start": a, "end": b} for a, b in spans], "depth_db": round(depth, 3),
              "why": f"music {round(-depth, 3)} dB lower under the speech"}]
    tracks = _tracks(order, "music")
    body = _body(project, f"Repair: music under speech, {len(spans)} span(s)", tracks, ducks=ducks, extra=[scope[1]])
    try:
        plan = edit_plan.new_plan(call, body)["id"]
    except ToolError as error:
        return _held(fields, "refused", [str(error)[:300]], predicted)
    seconds = [[round(a / float(fps), 3), round(b / float(fps), 3)] for a, b in spans]
    return {**fields, "status": "ready", "predicted": predicted, "change": {"kind": "duck", "track": track["index"], "depth_db": round(depth, 3), "spans": seconds},
            "plan": plan, "blocked_by": [], "scope": {"frames": scope, "track": track["index"]}, "events": _listed(music),
            "objective": {"measure": "music_gap_db", "limit": limit, "predicted": predicted["predicted"], "direction": "at_least", "unit": unit or "dB"},
            "baseline": {"measured": value}}


# Verify

def _changed(old, new, keys):
    return [key for key in keys if old.get(key) != new.get(key)]


def _collateral(prop, before, after):
    """Events and tracks that changed although the repair did not name them."""
    targets, tracks = {item["event"] for item in prop["events"]}, {item["track"] for item in prop["events"]}
    old = {row["id"]: row for row in before["rows"] if row.get("kind") == "event"}
    new = {row["id"]: row for row in after["rows"] if row.get("kind") == "event"}
    out = []
    for event_id in sorted(old.keys() | new.keys()):
        if event_id in targets:
            continue
        if event_id not in old or event_id not in new:
            out.append({"event": event_id, "fields": ["added" if event_id not in old else "removed"]})
        elif diff := _changed(old[event_id], new[event_id], ("start", "duration", "offset", "gain", "mute", "track", "path")):
            out.append({"event": event_id, "fields": diff})
    old_tracks = {t["index"]: t for t in before["tracks"]}
    for track in after["tracks"]:
        if track["index"] in tracks or track["index"] not in old_tracks:
            continue
        if diff := _changed(old_tracks[track["index"]], track, ("volume", "envelope", "mute")):
            out.append({"track": track["index"], "fields": diff})
    return out


def _applied(prop, after):
    """Whether the after state holds the planned value (a gain, a volume, or an envelope on a duck's track)."""
    change = prop["change"]
    if change["kind"] == "gain":
        row = next((r for r in after["rows"] if r.get("id") == change["event"]), None)
        return row is not None and _num(row.get("gain")) and abs(row["gain"] - change["to"]) <= 0.05
    track = _track({"tracks": after["tracks"]}, change["track"])
    if track is None:
        return False
    if change["kind"] == "volume":
        return _num(track.get("volume")) and abs(track["volume"] - change["to"]) <= 0.05
    return bool(track.get("envelope"))


def _overlaps(finding, spans):
    start = finding.get("timeline_start")
    end = finding.get("timeline_end", float("inf") if "count" in finding else start)     # a finding that counts further places only gives the first
    return _num(start) and any(start < b and end > a for a, b in spans)


def _measure(call, render, prop, after):
    """The fresh audit of the after state, read as the objective: its measure against the limit, and against the prediction."""
    from .repair import _shows
    if not render:
        return {"checked": False, "why": "no render of the after state was given: the objective is not measured"}
    audit = quality._load(call.ws, render)
    link = (audit.get("links") or {}).get("render") or {}
    if not _shows(call, prop, link, after):
        return {"audit": render, "checked": False, "why": "the render is not of the after state (its link, project token or revision differs)"}
    if audit["audit_key"] == prop["audit_key"]:
        return {"audit": render, "checked": False, "why": "the audit is the one this repair was proposed from: it cannot show the result"}
    objective = prop["objective"]
    if objective["measure"] == "music_gap_db":
        if not any(c["check"] == "music_under_speech" and c["status"] == "measured" for c in audit["coverage"]):
            return {"audit": render, "checked": False, "why": "the balance is not measured (the stems are missing): unverified"}
        masked = [f for f in audit["findings"] if f["code"] == "music_over_speech" and _overlaps(f, prop["change"]["spans"])]
        return {"audit": render, "checked": True, "objective": not masked, "measured": min((f["value"] for f in masked), default=None)}
    measured = (audit.get("measures") or {}).get(objective["measure"])
    if not _num(measured):
        return {"audit": render, "checked": False, "why": f"{objective['measure']} was not measured in the render"}
    met = measured <= objective["limit"] + OBJECTIVE_DB if objective["direction"] == "at_most" else measured >= objective["limit"] - OBJECTIVE_DB
    return {"audit": render, "checked": True, "objective": met, "measured": measured, "held": abs(measured - objective["predicted"]) <= TOLERANCE_DB}


def verify(call, request, prop_id, prop):
    """Compares the after state with the prediction and a fresh audit of it: keep, revert or unresolved, stored as one verdict."""
    from . import repair
    if prop.get("status") != "ready" or "change" not in prop:
        raise ToolError(f"Proposal {prop_id} is {prop.get('status')}: nothing was applied, so there is nothing to verify. Nothing was stored.")
    before, _facts, rows_before = repair._snapshot(call, request["before"])
    after, _facts, rows_after = repair._snapshot(call, request["after"])
    before, after = {**before, "rows": rows_before}, {**after, "rows": rows_after}
    if before["token"] != prop["project"]["token"] or before["revision"] != prop["project"]["revision"]:
        raise ToolError("The before snapshot is not the one the proposal was made from. Nothing was stored.")
    if after["token"] != before["token"]:
        raise ToolError("The after snapshot is another project. Nothing was stored.")
    applied, collateral = _applied(prop, after), _collateral(prop, before, after)
    claim = _measure(call, request.get("render"), prop, after)
    if not applied:
        verdict = "unresolved"
    elif not claim["checked"]:
        verdict = "unresolved"
    elif not claim["objective"]:
        verdict = "revert"
    elif collateral or claim.get("held") is False:
        verdict = "unresolved"
    else:
        verdict = "keep"
    run_id, run = repair._run_latest(call, prop["audit_key"])
    run_id, run = repair._write(call, run_id, run, flat=0 if verdict == "keep" else run["flat"] + 1)
    if verdict == "unresolved":
        reason = "collateral" if collateral else "render" if claim["checked"] else "unverified"
        repair._write(call, run_id, run, stop={"reason": reason, "proposal": prop_id})
    output = verdict == "keep"
    stored = call.put("repair_verdict", {"proposal": prop_id, "before": request["before"], "after": request["after"], "recommendation": verdict,
                                         "applied": applied, "objective": {**prop["objective"], "measured": claim.get("measured")}, "collateral": collateral[:200],
                                         "output": output, "render": claim,
                                         "why": ["the objective is read on a fresh audit of the after state; the timeline alone never certifies the level"]})["id"]
    shown = "no passage" if claim.get("measured") is None else f"{prop['objective']['measure']} {claim['measured']}"      # a duck that worked leaves no masked passage to measure
    text = (f"checked on render {claim['audit']}: {shown} {'past the limit' if claim.get('measured') is None else 'against'} {prop['objective']['limit']}"
            if output else f"not claimed: {claim.get('why', 'the objective is not met or the timeline differs')}")
    return {"verdict": stored, "recommendation": verdict, "applied": applied, "objective_met": bool(claim.get("objective")), "collateral": len(collateral),
            "output": text, "next": "keep, or revert by proposing the inverse change; read the stop reason in status"}
