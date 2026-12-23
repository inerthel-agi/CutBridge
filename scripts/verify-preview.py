"""Compare vegas_batch forecasts (dry_run) with the real edits, in VEGAS.

Requires an empty, unsaved VEGAS project with the CutBridge extension open and
FFmpeg on PATH. For each case the script builds a small timeline from generated
media, asks for a forecast, checks that a full read of the project (events, tracks,
markers, captions, envelopes, revision) is unchanged, applies the same
steps with the preview_id, reads VEGAS back, compares every value the forecast
gave, and undoes the batch once. A forecast that says "blocked" is also applied:
VEGAS must refuse the same step, and the timeline must come back. The undo entry of
the edit before a forecast is checked once, at the end; the media pool is not read.
Projects made here are never saved. Media and the JSON record go to
CutBridge/checks/verify-preview/ in your profile.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge.bridge import Bridge, user_folder
from cutbridge.schemas import ToolError

NTSC30, NTSC60 = 30000 / 1001, 60000 / 1001
FIELDS = ("start", "duration", "offset", "fade_in", "fade_out", "mute", "playback_rate")
TICK = 1.6e-7     # seconds: values are read back to 100 ns


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def make_media(folder):
    folder.mkdir(parents=True, exist_ok=True)
    x264 = ("-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p")
    recipes = {
        "a.mp4": ("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=12", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=12", *x264, "-c:a", "aac", "-shortest"),
        "b.mp4": ("-f", "lavfi", "-i", "testsrc=s=1920x1080:r=30:d=12", "-f", "lavfi", "-i", "sine=f=660:r=48000:d=12", *x264, "-c:a", "aac", "-shortest"),
        "small.mp4": ("-f", "lavfi", "-i", "smptehdbars=s=1280x720:r=30:d=12", *x264),
        "music.wav": ("-f", "lavfi", "-i", "sine=f=220:r=48000:d=40", "-ac", "2"),
        "still.png": ("-f", "lavfi", "-i", "color=0x336699:s=1920x1080:d=1", "-frames:v", "1"),
    }
    for name, recipe in recipes.items():
        if not (folder / name).exists():
            ffmpeg(*recipe, folder / name)
    return {name.split(".")[0]: str(folder / name) for name in recipes}


class Live:
    def __init__(self, home=None):
        self.bridge, self.token = Bridge(home), None

    def call(self, tool, params=None, wait=45):
        reply = self.bridge.call(tool, params or {}, wait)
        if reply.get("state") not in ("completed", "failed"):
            raise ToolError(f"{tool}: {reply.get('state')} ({reply.get('detail') or reply.get('error')}); job {reply.get('job_id')} is not replayed")
        return reply

    def ok(self, tool, params=None, wait=45):
        reply = self.call(tool, params, wait)
        if reply["state"] != "completed":
            raise ToolError(f"{tool} failed: {reply.get('error')}")
        return reply["result"]

    def read(self):
        """The whole timeline with detail, every page at one revision."""
        first, offset, guard = None, 0, {}
        while offset is not None:
            page = self.ok("vegas_get_project", {"detail": True, "offset": offset, **guard})
            if first is None:
                first, guard = page, {"expected_revision": page["revision"]}
            else:
                for whole, more in zip(first["tracks"], page["tracks"]):
                    whole["events"] += more["events"]
            offset = page["next_offset"]
        return first

    def fresh(self, fps):
        """A new empty project; only ever over the one this script made (or the empty one it was started on)."""
        if self.token is None:
            now = self.ok("vegas_get_project", {"summary": True})
            if now["path"] or now["event_count"] or now["markers"]["marker_count"]:
                raise ToolError("The open project is not empty and unsaved. Nothing was changed.")
            self.token, discard = now["project_token"], True   # nothing on it, never saved: an emptied project still counts as modified
        else:
            discard = True      # the token names the project this script made: another one is refused
        self.token = self.ok("vegas_new_project", {"discard_changes": discard, "project_token": self.token})["project_token"]
        self.ok("vegas_set_project", {"width": 1920, "height": 1080, "fps": fps, "project_token": self.token})


def events(project):
    return {event["event_id"]: event for track in project["tracks"] for event in track["events"]}


def guards(project):
    return {"project_token": project["project_token"], "expected_revision": project["revision"]}


def near(a, b):
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return a == b
    return abs(a - b) <= TICK * max(1, abs(b)) if isinstance(a, (int, float)) else a == b


def track_places(count, created):
    """Old track index -> index once the created tracks are in."""
    places, new = {}, 0
    taken = {item["track_index"] for item in created}
    for old in range(count):
        while new in taken:
            new += 1
        places[old], new = new, new + 1
    return places


def compare(before, forecast, after, receipt):
    """(differences, values compared, values the forecast left open) between what was forecast and what VEGAS holds."""
    differences, compared, left_open = [], 0, 0

    def same(label, expected, actual):
        nonlocal compared
        compared += 1
        if not near(expected, actual):
            differences.append(f"{label}: forecast {expected}, VEGAS {actual}")

    names = {f"${step['index']}.{number}": event_id for step in receipt["steps"] for number, event_id in enumerate(step["event_ids"])}
    was, now = events(before), events(after)
    if forecast["duration"]["after"] is None:
        left_open += 1
    else:
        same("project length", forecast["duration"]["after"], after["duration"])
    same("events", forecast["event_count"]["after"], after["event_count"])
    same("tracks", forecast["track_count"]["after"], after["track_count"])
    places = track_places(before["track_count"], forecast["tracks"]["created"])
    expected = {event_id: {key: event[key] for key in FIELDS} | {"track_index": places[event["track_index"]]} for event_id, event in was.items()}
    if forecast["events"]["truncated"]:   # a long ripple is told by its move
        for move in forecast["moves"]:
            for event_id, values in expected.items():
                if was[event_id]["track_index"] in move["tracks"] and values["start"] >= move["from"] - TICK:
                    values["start"] += move["shift_seconds"]
    for item in forecast["events"]["listed"]:
        event_id = names.get(item["event_id"], item["event_id"])
        if item["change"] == "deleted":
            expected.pop(event_id, None)
            continue
        values = {key: value for key, value in item["after"].items() if key in FIELDS or key == "track_index"}
        expected[event_id] = {**expected.get(event_id, {}), **values}
        if item["change"] == "created":
            same(f"name of {item['event_id']}", item["after"].get("name"), now[event_id]["name"] if event_id in now else None)
        if "effects" in item["after"]:
            same(f"effects of {item['event_id']}", item["after"]["effects"], [effect["plugin"] for effect in now[event_id]["effects"]])
    same("event IDs", sorted(expected), sorted(now))
    for event_id, values in expected.items():
        for key, value in values.items():
            if event_id not in now:
                continue
            if value is None:
                left_open += 1
            else:
                same(f"{key} of {event_id}", value, now[event_id][key])
    for name, key in (("markers", "marker_count"), ("regions", "region_count"), ("captions", "caption_count")):
        same(name, forecast[name]["after"], after["markers"][key])
    same("markers moved", forecast["markers"]["moved"], sum(1 for a, b in zip(before["markers"]["markers"], after["markers"]["markers"]) if not near(a["time"], b["time"]))
         if forecast["markers"]["moved"] else 0)
    for item in forecast["envelopes"]:
        points = after["tracks"][item["track_index"]]["volume_envelope"]["points"]
        same(f"points of track {item['track_index']}", item["points_after"], len(points))
        for number, (told, held) in enumerate(zip(item["points"], points)):
            same(f"point {number} time", told["time"], held["time"])
            same(f"point {number} level", told["volume_db"], held["volume_db"])
    for created in forecast["tracks"]["created"]:
        track = after["tracks"][created["track_index"]]
        same(f"track {created['track_index']}", [created["type"], created["name"]], [track["type"], track["name"]])
    return differences, compared, left_open


def cases(media):
    """(name, fps, setup calls, steps, verdict). In setup and steps, "V0" is the first video event, "A1" the second sound, and so on."""
    pair = lambda start, length=3, **more: {"path": media["a"], "start": start, "duration": length, **more}
    add = lambda *clips: ("vegas_add_clips", {"clips": list(clips)})
    two = add(pair(0), pair(5, offset=1))
    volume = lambda *points: ("vegas_set_audio", {"track_index": 1, "envelope": [{"time": at, "volume_db": db} for at, db in points]})
    marks = ("vegas_set_markers", {"markers": [{"time": 6, "label": "m"}]})
    edit = lambda event, **values: {"action": "edit_event", "event_id": event, **values}
    split = lambda event, at: {"action": "split_event", "event_id": event, "position": at}
    delete = lambda event: {"action": "delete_event", "event_id": event}
    ripple = lambda start, delta=None, **more: {"action": "ripple", "start": start, **({"delta": delta} if delta else {"close_gap": True}), **more}
    out = []
    case = lambda name, setup, steps, verdict="ready", fps=30: out.append((name, fps, setup, steps, verdict))
    # The reference edit of the plan.
    case("reference: edge levels of -3 and -12 dB", [two, volume((3, -3), (5, -12)), marks], [ripple(4)], "blocked")
    for fps in (24000 / 1001, 24, 25, NTSC30, 30, 50, NTSC60, 60):
        case(f"reference: equal edge levels at {fps:.2f} fps", [two, volume((3, -3), (5, -3)), marks], [ripple(4)], fps=fps)
    # Cuts, references, groups.
    case("split and delete the right part", [add(pair(0))], [split("V0", 1.2), delete("$0.0")])
    case("split of a split", [add(pair(0, 6))], [split("V0", 2), split("$0.0", 4), delete("$0.0")])
    case("split with fades, picture and sound", [add(pair(5, offset=2, fade_in=0.5, fade_out=0.4))], [split("V0", 6.2), split("A0", 6.2)])
    case("split both, insert 1 s, close it", [add(pair(0, 6))], [split("V0", 3), split("A0", 3), ripple(3, 1), ripple(3.5)])
    case("split both, insert 1 s", [add(pair(0, 6)), marks], [split("V0", 3), split("A0", 3), ripple(3, 1)], fps=NTSC30)
    case("split one, ripple its track alone", [add(pair(0, 6))], [split("V0", 3), ripple(3, 1, track_indices=[0])], "blocked")
    case("split at the edge", [add(pair(0))], [split("V0", 3)], "blocked")
    case("an event deleted twice", [add(pair(0, 6))], [split("V0", 3), delete("$0.0"), delete("$0.0")], "blocked")
    case("a picture moved without its sound", [two], [edit("V1", start=4)])
    # Overlaps and fades, as VEGAS draws them.
    solo = lambda *spans: add(*({"path": media["small"], "start": at, "duration": length, **more} for at, length, more in spans))
    case("stretched over the next", [solo((0, 3, {}), (4, 3, {}))], [edit("V0", duration=4.7)])
    case("moved onto the first, own fade hidden", [solo((0, 3, {}), (4, 3, {"fade_in": 1}))], [edit("V1", start=2.6)])
    case("onto the first and away", [solo((0, 3, {}), (4, 3, {"fade_in": 1}))], [edit("V1", start=2.6), edit("V1", start=5)])
    case("overlap undone by deleting the first", [solo((0, 3, {}), (2, 3, {}))], [delete("V0")], "partial")
    case("three stacked", [solo((0, 3, {}), (4, 3, {}), (8, 3, {}))], [edit("V1", start=2), edit("V2", start=2.5)])
    case("crossfaded pair rippled", [solo((0, 3, {}), (2, 3, {}))], [ripple(0, 1)])
    case("inside another", [solo((0, 6, {}), (8, 1, {}))], [edit("V1", start=2)], "partial")
    case("split under an overlap", [solo((0, 3, {}), (2, 3, {}))], [split("V1", 2.5)], "partial")
    # Values of one event.
    case("offset, mute, fades and curves", [two], [edit("V0", offset=2.5, mute=True, fade_in=0.3, fade_out=0.6, fade_in_curve="slow", resample_mode="disable")])
    case("gain and normalize", [two], [edit("A0", gain_db=-6), edit("A1", normalize=True)], "partial")
    case("past the end of the source", [two], [edit("V0", duration=12.5)], "blocked")
    case("half speed with the group", [two], [{"action": "set_event_speed", "event_id": "V1", "rate": 0.5, "include_group": True}])
    case("double speed, picture alone", [two], [{"action": "set_event_speed", "event_id": "V0", "rate": 2}])
    case("speed after a split, whole group", [add(pair(0, 6))], [split("V0", 2), {"action": "set_event_speed", "event_id": "$0.0", "rate": 0.5, "include_group": True}])
    # Sound.
    case("new volume points", [two], [{"action": "set_audio", "track_index": 1, "volume_db": -4.5, "envelope": [{"time": 1, "volume_db": 0}, {"time": 2, "volume_db": -12}]}])
    case("points already there", [two, volume((1, -3))], [{"action": "set_audio", "track_index": 1, "envelope": [{"time": 0, "volume_db": 0}]}], "blocked")
    case("duck cut by the new project end", [two], [delete("V1"), delete("A1"), {"action": "set_audio", "track_index": 1, "duck": {"speech": [{"start": 1, "end": 2}, {"start": 6, "end": 7}]}}])
    case("ripple at 0 s with points", [two, volume((0, -6), (3, -3))], [ripple(0, 1)])
    # Tracks and media.
    case("clips on tracks that do not exist", [], [{"action": "add_clips", "clips": [pair(0, video_track=2, audio_track=1)]}, edit("$0.0", mute=True), split("$0.1", 1)], None)
    case("a clip on an inserted track", [two], [{"action": "add_clips", "clips": [{"path": media["small"], "start": 1, "duration": 2}], "insert_video_track": 0}, edit("$0.0", fade_in=0.5)], None)
    case("media already open", [two], [{"action": "add_clips", "clips": [pair(8), pair(12, offset=2)]}, delete("$0.2")])
    case("a file that is too short", [two], [{"action": "add_clips", "clips": [pair(8, 12.5)]}], "blocked")
    case("a still", [], [{"action": "add_clips", "clips": [{"path": media["still"], "start": 0, "duration": 4}]}], None)
    case("another file, same size", [two, add({"path": media["b"], "start": 20, "duration": 1})], [{"action": "replace_media", "items": [{"event_id": "V0", "path": media["b"], "offset": 2}]}])
    case("another file, smaller", [two], [{"action": "replace_media", "items": [{"event_id": "V0", "path": media["small"]}]}], "partial")
    case("adjustment track then an edit", [two], [{"action": "add_adjustment_track", "name": "look"}, edit("V0", mute=True)])
    case("adjustment track in the middle", [two], [{"action": "add_adjustment_track", "index": 1}])
    # Markers and captions.
    case("markers and a region past the end", [two], [{"action": "set_markers", "markers": [{"time": 2, "label": "a"}, {"time": 2, "label": "b"}], "regions": [{"start": 10, "duration": 4}]}])
    case("captions past the end, then a ripple", [two], [{"action": "set_captions", "captions": [{"time": 12, "text": "late"}]}, ripple(4)])
    case("markers replaced", [two, marks], [{"action": "set_markers", "replace": True, "markers": [{"time": 1}]}])
    # Generated media, effects, transitions, motion.
    case("subtitles, then one shortened", [two], [{"action": "add_subtitles", "cues": [{"start": 0.5, "end": 1.5, "text": "one"}, {"start": 1.5, "end": 2.5, "text": "two"}]}, edit("$0.1", duration=0.8)], "partial")
    case("a title made longer than its media", [two], [{"action": "add_generated", "kind": "text", "text": "Hi", "start": 1, "duration": 1, "insert_at": 0}, edit("$0.0", duration=1.5)], "blocked")
    case("a solid on a new track", [two], [{"action": "add_generated", "kind": "solid", "start": 1, "duration": 2, "video_track": 1}], "partial")
    case("effect added, first one removed", [two, ("vegas_add_effect", {"event_id": "V0", "plugin": "Brightness and Contrast"})],
         [{"action": "add_effect", "event_id": "V0", "plugin": "Gaussian Blur"}, {"action": "remove_effect", "event_id": "V0", "index": 0, "plugin": "Brightness and Contrast"}], "partial")
    case("effect settings checked", [two, ("vegas_add_effect", {"event_id": "V0", "plugin": "Brightness and Contrast"})],
         [{"action": "set_effect", "event_id": "V0", "index": 0, "plugin": "Brightness and Contrast", "parameters": [{"name": "No Such", "number": 1}]}], "blocked")
    case("transition on a crossfade", [solo((0, 3, {}), (2, 3, {}))], [{"action": "set_transition", "event_id": "V1", "side": "in", "plugin": "Cross Effect", "duration": 0.5}], "partial")
    case("pan/crop, then again without replace", [two], [{"action": "set_event_motion", "event_id": "V0", "keyframes": [{"time": 0, "x": 480, "y": 270, "width": 960, "height": 540}]}] * 2, "blocked")
    case("a speed ramp", [solo((0, 3, {}))], [{"action": "set_event_velocity", "event_id": "V0", "points": [{"time": 0, "speed": 1}, {"time": 3, "speed": 0.5}]}])
    case("a ramp cut in two", [solo((0, 3, {})), ("vegas_set_event_velocity", {"event_id": "V0", "points": [{"time": 0, "speed": 1}, {"time": 3, "speed": 0.5}]})], [split("V0", 1)], "partial")
    case("a ramp past the source", [solo((0, 3, {"offset": 8}))], [{"action": "set_event_velocity", "event_id": "V0", "points": [{"time": 0, "speed": 2}]}], "blocked")
    case("track motion and blending", [two], [{"action": "set_track_motion", "track_index": 0, "keyframes": [{"time": 0, "x": 100, "y": 0, "width": 640, "height": 360}], "composite_mode": "screen"}])
    case("ripple under track motion", [two, ("vegas_set_track_motion", {"track_index": 0, "keyframes": [{"time": 0, "x": 0, "y": 0, "width": 640, "height": 360}, {"time": 6, "x": 9, "y": 0, "width": 640, "height": 360}]})], [ripple(4)], "blocked")
    case("64 steps", [add(*(pair(k, 1) for k in range(12)))], [edit(f"V{k % 12}", offset=round(0.1 * k, 3)) for k in range(63)] + [ripple(4, 1)])
    case("a mistake in the last of 64 steps", [add(*(pair(k, 1) for k in range(12)))], [edit(f"V{k % 12}", offset=round(0.1 * k, 3)) for k in range(63)] + [ripple(4.5)], "blocked")
    return out


def named(value, project):
    """V0, A1... become the event IDs of the timeline just built."""
    order = {letter: [event["event_id"] for track in project["tracks"] if track["type"] == kind for event in track["events"]] for letter, kind in (("V", "video"), ("A", "audio"))}
    if isinstance(value, dict):
        return {key: order[item[0]][int(item[1:])] if key == "event_id" and item[0] in "VA" else named(item, project) for key, item in value.items()}
    return [named(item, project) for item in value] if isinstance(value, list) else value


def run_case(live, name, fps, setup, steps, verdict):
    live.fresh(fps)
    for tool, params in setup:
        if "event_id" in params or "track_index" in params:
            project = live.read()
            params = named(params, project)
            if "track_index" in params:
                params = {**params, **guards(project)}
        previous = live.call(tool, params)
        if previous["state"] != "completed":
            raise ToolError(f"{tool}: {previous.get('error')}")
    before = live.read()
    steps = named(steps, before)
    row = {"case": name, "fps": round(fps, 3), "steps": len(steps)}
    problems = []
    started = time.perf_counter()
    told = live.ok("vegas_batch", {"dry_run": True, "steps": steps, **guards(before)})
    row.update(verdict=told["verdict"], preview_seconds=round(time.perf_counter() - started, 3), timing_ms=told["timing_ms"], bytes=len(json.dumps(told, separators=(",", ":"))))
    if verdict and told["verdict"] != verdict:
        problems.append(f"verdict {told['verdict']}, expected {verdict}: {told['blocked_step'] or [s.get('unverified') for s in told['steps']]}")
    untouched = live.read()
    if untouched != before:
        problems.append("the forecast changed the timeline: " + ", ".join(key for key in before if before[key] != untouched[key]))
    if told["verdict"] == "blocked":
        if "preview_id" in told:
            problems.append("a blocked forecast gave a preview_id")
        reply = live.call("vegas_batch", {"steps": steps, **guards(before)})
        result = reply.get("result") or {}
        row.update(blocked=told["blocked_step"], vegas=reply.get("error"))
        if reply["state"] != "failed" or result.get("failed_step") != told["blocked_step"]["index"]:
            problems.append(f"VEGAS answered {reply['state']} at step {result.get('failed_step')}, forecast step {told['blocked_step']['index']}")
        elif told["blocked_step"]["reason"].split(".")[0][:60] not in reply["error"] and not told["blocked_step"]["reason"].startswith("event_id"):
            problems.append(f"other words: forecast \"{told['blocked_step']['reason']}\", VEGAS \"{reply['error']}\"")
    else:
        reply = live.call("vegas_batch", {"steps": steps, "preview_id": told["preview_id"], **guards(before)})
        if reply["state"] != "completed":
            problems.append(f"VEGAS refused what was forecast {told['verdict']}: {reply.get('error')}")
        else:
            differences, compared, left_open = compare(before, told, live.read(), reply["result"])
            row.update(compared=compared, left_open=left_open)
            problems += differences
            live.ok("vegas_undo_last", {"job_id": reply["job_id"]})
    after = live.read()
    if after["revision"] != before["revision"]:
        problems.append(f"revision {after['revision']} after undo, {before['revision']} before")
    row["problems"] = problems
    print(("PASS " if not problems else "FAIL ") + f"{name} [{row['verdict']}] " + (f"{row.get('compared', 0)} values" if row["verdict"] != "blocked" else row["blocked"]["reason"][:80]), flush=True)
    for problem in problems[:12]:
        print("     " + problem, flush=True)
    return row


def isolation(live, media):
    """What a forecast must leave alone, beyond the timeline: the undo entry of the edit before it, and a stale forecast must not apply."""
    rows = []

    def check(name, passed, evidence):
        rows.append({"case": name, "problems": [] if passed else [str(evidence)], "evidence": evidence})
        print(("PASS " if passed else "FAIL ") + name + ": " + json.dumps(evidence), flush=True)

    clip = {"path": media["a"], "start": 0, "duration": 6}
    live.fresh(30)
    live.ok("vegas_add_clips", {"clips": [clip]})
    first = live.read()
    video = first["tracks"][0]["events"][0]["event_id"]
    job = live.call("vegas_edit_event", {"event_id": video, "duration": 4})
    edited = live.read()
    steps = [{"action": "split_event", "event_id": video, "position": 2}, {"action": "add_subtitles", "cues": [{"start": 0, "end": 1, "text": "x"}]},
             {"action": "add_clips", "clips": [{"path": media["b"], "start": 8, "duration": 2}]}]
    for _ in range(3):
        live.ok("vegas_batch", {"dry_run": True, "steps": steps, **guards(edited)})
    # undo_last is refused as soon as VEGAS reports any project or media-pool change after the edit: accepting it is VEGAS's own word.
    undone = live.call("vegas_undo_last", {"job_id": job["job_id"]})
    after = live.read()
    check("the edit before three forecasts is still the one VEGAS undoes", undone["state"] == "completed" and after["revision"] == first["revision"],
          {"undo": undone["state"], "error": undone.get("error"), "restored": after["revision"] == first["revision"]})
    told = live.ok("vegas_batch", {"dry_run": True, "steps": [{"action": "ripple", "start": 0, "delta": 1}], **guards(after)})
    live.ok("vegas_edit_event", {"event_id": video, "mute": True})
    stale = live.call("vegas_batch", {"steps": [{"action": "ripple", "start": 0, "delta": 1}], "preview_id": told["preview_id"], **guards(after)})
    now = live.read()
    check("a forecast made stale by an edit is refused", stale["state"] == "failed" and now["tracks"][0]["events"][0]["start"] == 0, {"state": stale["state"], "error": stale.get("error")})
    stale = live.call("vegas_batch", {"dry_run": True, "steps": [{"action": "ripple", "start": 0, "delta": 1}], **guards(after)})
    check("a dry run on an old revision is refused", stale["state"] == "failed", {"error": stale.get("error")})
    try:
        live.bridge.call("vegas_batch", {"steps": [{"action": "ripple", "start": 0, "delta": 2}], "preview_id": told["preview_id"], **guards(after)}, 5)
        check("other steps under the same preview_id are refused", False, "accepted")
    except ToolError as error:
        check("other steps under the same preview_id are refused", "preview_id does not match" in str(error), str(error)[:120])
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", help="Mailbox matching the VEGAS connector")
    parser.add_argument("--edit-empty-project", action="store_true", help="Required: the open project must be empty and unsaved; it is replaced")
    parser.add_argument("--only", metavar="TEXT", help="Run only the cases whose name holds TEXT")
    parser.add_argument("--from", dest="start", metavar="TEXT", help="Start at the first case whose name holds TEXT")
    parser.add_argument("--repeat", type=int, default=1, metavar="N", help="Run each case N times (a hang is not always there the first time)")
    options = parser.parse_args()
    if not options.edit_empty_project:
        parser.error("this script edits the open project: pass --edit-empty-project on an empty, unsaved one")
    live = Live(options.home)
    status = live.bridge.status()
    if not status["online"]:
        raise ToolError(f"Connector not online ({status['state']}).")
    connector = status["connector"]
    if "preview_batch" not in connector.get("actions", []):
        raise ToolError(f"Connector {connector.get('version')} has no preview_batch.")
    folder = user_folder() / "checks" / "verify-preview"
    media = make_media(folder / "media")
    rows, started, todo = [], time.perf_counter(), cases(media)
    if options.start:
        todo = todo[next((index for index, item in enumerate(todo) if options.start.lower() in item[0].lower()), len(todo)):]
    for name, fps, setup, steps, verdict in [item for item in todo for _ in range(options.repeat)]:
        if not options.only or options.only.lower() in name.lower():
            try:
                rows.append(run_case(live, name, fps, setup, steps, verdict))
            except ToolError as error:
                rows.append({"case": name, "problems": [str(error)]})
                print(f"FAIL {name}: {error}", flush=True)
                if live.bridge.status()["state"] not in ("ready", "busy"):
                    break
    if not options.only:
        rows += isolation(live, media)
    live.fresh(30)
    failed = [row for row in rows if row["problems"]]
    record = {"connector": connector["version"], "build_sha256": connector["build_sha256"], "seconds": round(time.perf_counter() - started, 1), "cases": len(rows), "failed": len(failed),
              "values_compared": sum(row.get("compared", 0) for row in rows), "values_left_open": sum(row.get("left_open", 0) for row in rows), "rows": rows}
    target = folder / f"record-{time.strftime('%Y%m%dT%H%M%S')}.json"
    target.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(rows) - len(failed)} of {len(rows)} passed, {record['values_compared']} values compared, {record['values_left_open']} left open by the forecast, {record['seconds']} s. Record: {target}")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ToolError, OSError, KeyError, ValueError) as error:
        print(str(error) or type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
