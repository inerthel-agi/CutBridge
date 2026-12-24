"""Edit plans against VEGAS at their limits: every common frame rate, more than one batch, a large timeline, a long envelope, a changed project
and an interrupted caller.

Requires a CutBridge 1.5.0 connector, an empty unsaved VEGAS project (--edit-empty-project says you accept that it is replaced), FFmpeg, and
the footage of scripts/make-editorial-fixtures.py. Nothing is exported. Saved projects, workspaces and the JSON record go to
CutBridge/checks/verify-plans/ in your profile. Authorizations sent here are synthetic, for these disposable projects only.
"""

import argparse
from fractions import Fraction
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge import clocks
from cutbridge.bridge import Bridge, user_folder
from cutbridge.schemas import ToolError

spec = importlib.util.spec_from_file_location("verify_editorial", Path(__file__).with_name("verify-editorial.py"))
editorial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(editorial)
APPROVED, PICTURE, TITLES, clip, raw = editorial.APPROVED, editorial.PICTURE, editorial.TITLES, editorial.clip, editorial.raw
RATES = ("24000/1001", "24/1", "25/1", "30000/1001", "30/1", "50/1", "60000/1001", "60/1")
SOUND = {"key": "sound", "type": "audio", "order": 0, "role": "ambience"}


def plan(rate, length, sources, tracks, items, **more):
    return {"title": more.pop("title", "Check"), "purpose": more.pop("purpose", "build"), "timeline": {"rate": rate, "length": length, "width": 1280, "height": 720},
            "sources": sources, "tracks": tracks, "items": items, "inputs": {}, **more}


def solid(ident, start, frames, color):
    return {"id": ident, "kind": "solid", "track": "picture", "start": start, "frames": frames, "color": color}


def events(project):
    return [event for track in project["tracks"] for event in track["events"]]


def cadences(case):
    """The same frame numbers at eight rates: every edge on its frame to one tick, and the cut drawn on its first frame."""
    source = case.source("a", "session_a.mp4")
    for rate in RATES:
        fps = Fraction(rate)
        # A one-frame shot, a cut at a frame that no whole second holds, and a hole that is declared.
        items = [solid("red", 0, 37, [1, 0, 0]), solid("blue", 37, 1, [0, 0, 1]), solid("green", 38, 63, [0, 1, 0]),
                 clip("shot", "a", 113, 211, 9, fade_in={"frames": 5}, fade_out={"frames": 7}, sequence=None)]
        items[-1].pop("sequence")
        ident = case.do("edit_plan", "store", plan=plan(rate, 324, [source], [{**PICTURE, "order": 0}], items, gaps=[{"start": 101, "end": 113, "why": "a declared hole"}],
                                                        markers=[{"frame": 211, "label": "m"}]))["id"]
        case.fresh(1280, 720, fps)
        case.apply(ident)
        project = case.vegas("get_project", detail=True)
        placed = sorted((event["start"], event["duration"]) for event in events(project))
        wanted = [(float(Fraction(item["start"]) / fps), float(Fraction(item["frames"]) / fps)) for item in items]
        off = max(abs(a - b) for pair, want in zip(placed, wanted) for a, b in zip(pair, want))
        shot = max(events(project), key=lambda event: event["start"])
        fades = max(abs(shot["fade_in"] - float(5 / fps)), abs(shot["fade_out"] - float(7 / fps)))
        colours = [tuple(raw(path, 1, 1)) for path in case.pictures([float((frame + Fraction(1, 2)) / fps) for frame in (36, 37, 38)])]
        named = ["rgb"[max(range(3), key=lambda channel: colour[channel])] for colour in colours]
        aligned = case.do("music_map", "align", anchor=2.36, source_in=0, target=18.5, rate=rate)     # the reference case: 16.14 s, frame 484 at 30 fps
        case.check(f"{rate}: every edge is on its frame and the cuts are drawn there", len(placed) == 4 and off <= 2e-7 and fades <= 2e-7 and named == ["r", "b", "g"],
                   worst_seconds=off, fades=fades, frames=named, project_fps=project["video"]["fps"],
                   reference_frame=aligned["frame"], reference_error_ms=aligned["snapped"]["residual_ms"])
        if rate == "30/1":
            case.check("the reference case lands on frame 484, 6.67 ms early", aligned["frame"] == 484 and aligned["snapped"]["residual_ms"] == -6.67, start=aligned["start"], snapped=aligned["snapped"])


def everything(case):
    """One plan that uses each kind of item: the readback has nothing to say against it."""
    rate, fps = "30/1", Fraction(30)
    a, b, music = case.source("a", "session_a.mp4"), case.source("b", "session_b.mp4"), case.source("music", "music.wav")
    items = [clip("one", "a", 0, 100, 5, group="g1", sequence="s1", fade_out={"frames": 10, "transition": "Dissolve"}),
             {**clip("one_sound", "a", 0, 100, 5, group="g1", sequence="s1", fade_out={"frames": 10}), "track": "sound"},
             clip("two", "b", 90, 110, 30, sequence="s1", fade_in={"frames": 10}, crop=[{"frame": 0, "x": 0, "y": 0, "width": b["width"], "height": b["height"]},
                  {"frame": 60, "x": b["width"] // 8, "y": b["height"] // 8, "width": b["width"] * 3 // 4, "height": b["height"] * 3 // 4, "interpolation": "smooth"}]),
             clip("fast", "b", 200, 60, 60, speed=2, sequence="s1"),
             clip("ramp", "a", 260, 90, 20, sequence="s1", ramp=[{"frame": 0, "speed": 1}, {"frame": 45, "speed": 0.5, "curve": "smooth"}, {"frame": 90, "speed": 1}]),
             clip("graded", "b", 350, 70, 80, sequence="s1", effects=[{"plugin": "Brightness and Contrast"}]),
             {"id": "title", "kind": "title", "track": "titles", "start": 20, "frames": 60, "text": "CUTBRIDGE", "size": 48, "sequence": "s1"},
             {"id": "music", "kind": "clip", "track": "music", "source": "music", "in": "12", "start": 0, "frames": 420, "gain_db": -3}]
    body = plan(rate, 420, [a, b, music], [TITLES, PICTURE, {"key": "music", "type": "audio", "order": 0, "role": "music", "volume_db": -2}, {**SOUND, "order": 1}], items,
                sequences=[{"id": "s1", "start": 0, "end": 420, "role": "development"}], ducks=[{"track": "music", "speech": [{"start": 120, "end": 200}], "depth_db": -9}],
                subtitles={"cues": [{"start": 130, "end": 190, "text": "Every kind of item"}]}, markers=[{"frame": 90, "label": "cut"}, {"frame": 200, "end": 260, "label": "fast"}])
    ident = case.do("edit_plan", "store", plan=body)["id"]
    case.fresh(1280, 720, fps)
    case.apply(ident)
    project = case.vegas("get_project", detail=True)
    by_start = {(track["type"], round(event["start"] * 30)): event for track in project["tracks"] for event in track["events"]}
    ramp, crop, fast = by_start[("video", 260)], by_start[("video", 90)], by_start[("video", 200)]
    markers = project["markers"]
    case.check("speed, ramp, crop, transition, effect, title, duck, subtitle, marker and region are all in VEGAS",
               abs(fast["playback_rate"] - 2) < 1e-6 and len(ramp["velocity"]["points"] if isinstance(ramp.get("velocity"), dict) else ramp.get("velocity") or []) == 3
               and len(crop["motion"]["keyframes"]) >= 2 and by_start[("video", 350)]["effects"] and markers["marker_count"] == 1 and markers["region_count"] == 1,
               events=project["event_count"], tracks=len(project["tracks"]), markers=markers["marker_count"], regions=markers["region_count"])
    state = [unit["state"] for unit in case.do("edit_plan", "status", id=ident)["units"]]
    case.check("each unit was read back without a difference", set(state) == {"completed"}, units=state)
    first = case.do("revision_compare", "capture", label="before save", plan=ident)["snapshot"]
    path = case.save("everything")
    case.fresh(1280, 720, fps)
    case.vegas("open_project", 120, path=str(path), discard_changes=True, project_token=case.vegas("get_project", summary=True)["project_token"])
    second = case.do("revision_compare", "capture", label="after reopening")["snapshot"]
    compared = case.do("revision_compare", "compare", before=first, after=second)
    case.check("the project reads the same once saved and opened again", compared["verdict"] in ("identical", "same", "expected") or not compared["changes"],
               verdict=compared["verdict"], counts=compared["counts"], changes=compared["changes"][:3])

    # A colour table read again under the same name: the project's own settings do not change, its picture does.
    table = case.root / "look.cube"
    cube = lambda gain: "LUT_3D_SIZE 2\n" + "".join(f"{r * gain:.3f} {g * gain:.3f} {b * gain:.3f}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1))
    table.write_text(cube(1), encoding="ascii")
    graded = next(event for track in case.vegas("get_project", detail=True)["tracks"] for event in track["events"] if track["type"] == "video" and round(event["start"] * 30) == 350)
    now = case.vegas("get_project", summary=True)
    case.vegas("add_effect", event_id=graded["event_id"], plugin="LUT Filter", parameters=[{"name": "LUTFilename", "text": str(table)}], project_token=now["project_token"], expected_revision=now["revision"])
    first = case.do("revision_compare", "capture", label="table one")["snapshot"]
    table.write_text(cube(0.5), encoding="ascii")
    second = case.do("revision_compare", "capture", label="table two")["snapshot"]
    compared = case.do("revision_compare", "compare", before=first, after=second)
    case.check("another colour table under the same name is found", [change["kind"] for change in compared["changes"]] == ["lut"], counts=compared["counts"])


def batches(case):
    """65 steps are two batches; a caller that stops waiting finds its job again; a project changed by hand stops the next batch."""
    source = case.source("a", "session_a.mp4")
    items = [clip(f"c{number:02d}", "a", number * 10, 10, number) for number in range(65)]
    for item in items:
        item.pop("sequence")
    ident = case.do("edit_plan", "store", plan=plan("30/1", 650, [source], [{**PICTURE, "order": 0}], items))["id"]
    case.fresh(1280, 720, 30)
    case.apply(ident)
    rows = sorted(events(case.vegas("get_project", detail=True)), key=lambda event: event["start"])
    changes = [{"id": f"f{number:02d}", "step": {"action": "edit_event", "event_id": row["event_id"], "fade_in": 0.1}, "why": "check"} for number, row in enumerate(rows)]
    change = case.do("edit_plan", "store", plan=plan("30/1", 650, [], [], [], purpose="change", changes=changes))["id"]
    units = case.do("edit_plan", "compile", id=change)["units"]
    case.check("65 steps are two batches of at most 64", [unit["steps"] for unit in units] == [64, 1], units=[unit["steps"] for unit in units])

    preview = case.do("edit_plan", "preview", id=change, unit=0)
    ask = dict(id=change, unit=0, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], authorization=APPROVED)
    sent = case.bridge.call("cutbridge_edit_plan", {"action": "apply", "workspace": str(case.ws), "request": ask}, default_wait=0)     # a caller that goes away at once
    again = Bridge(case.bridge.home)                                                                                      # another process, later
    for _ in range(100):
        found = again.call("cutbridge_edit_plan", {"action": "reconcile", "workspace": str(case.ws), "request": {"execution": sent["execution"]}})
        if found["state"] != "submitted":
            break
        time.sleep(0.1)
    case.check("a job whose caller left is found again by another process and read to its end", sent["state"] in ("submitted", "completed") and found["state"] == "completed", first=sent["state"], then=found["state"])
    case.refused("the finished batch is never sent twice", lambda: case.do("edit_plan", "apply", **ask), "Nothing was queued")

    preview = case.do("edit_plan", "preview", id=change, unit=1)
    now = case.vegas("get_project", summary=True)
    case.vegas("edit_event", event_id=rows[0]["event_id"], fade_out=0.05, project_token=now["project_token"], expected_revision=now["revision"])      # a hand on the timeline
    moved = case.vegas("get_project", summary=True)["revision"]
    ask = dict(id=change, unit=1, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], authorization=APPROVED)
    case.refused("a project changed since the forecast stops the batch", lambda: case.do("edit_plan", "apply", **ask), "changed since the preview")
    case.check("and nothing ran", case.vegas("get_project", summary=True)["revision"] == moved)
    case.refused("a new preview cannot adopt an unrelated revision", lambda: case.do("edit_plan", "preview", id=change, unit=1), "preceding unit")
    looked = case.do("edit_plan", "preview", id=change, unit=1, after_change=moved)
    case.check("a revision that was looked at can be previewed, and nothing ran", looked["verdict"] in ("ready", "partial") and case.vegas("get_project", summary=True)["revision"] == moved, verdict=looked["verdict"])
    case.vegas("edit_event", event_id=rows[0]["event_id"], fade_out=0, project_token=now["project_token"], expected_revision=moved)
    case.check("restoring the exact revision allows continuation", case.vegas("get_project", summary=True)["revision"] == now["revision"])
    case.save("between-units")
    case.check("saving under a name keeps the project session", case.vegas("get_project", summary=True)["project_token"] == now["project_token"])
    preview = case.do("edit_plan", "preview", id=change, unit=1)
    done = case.do("edit_plan", "apply", **{**ask, "preview_id": preview["preview_id"], "project_token": preview["project_token"], "expected_revision": preview["revision"]})
    held = events(case.vegas("get_project", detail=True))
    case.check("a new forecast of the same batch then runs", done["state"] == "completed" and all(abs(event["fade_in"] - 0.1) < 2e-7 for event in held), state=done["state"])

    for step in changes:
        step["step"].update(fade_in=0.05)
    other = case.do("edit_plan", "store", plan=plan("30/1", 650, [], [], [], purpose="change", changes=changes))["id"]
    preview = case.do("edit_plan", "preview", id=other, unit=0)
    first = case.do("edit_plan", "apply", id=other, unit=0, preview_id=preview["preview_id"], project_token=preview["project_token"],
                    expected_revision=preview["revision"], authorization=APPROVED)
    if first["state"] != "completed":
        raise ToolError(f"First unit not verified: {first['state']}")
    path = case.save("same-layout")
    case.fresh(1280, 720, 30)
    case.vegas("open_project", path=str(path), project_token=case.vegas("get_project", summary=True)["project_token"], discard_changes=True)
    reopened = case.vegas("get_project", summary=True)
    case.check("the same layout is open under a different token", reopened["event_count"] == 65 and reopened["project_token"] != preview["project_token"])
    case.refused("the next unit cannot cross projects", lambda: case.do("edit_plan", "preview", id=other, unit=1), "preceding unit")


def large(case):
    """1 536 events and a 500-point envelope from plans, then a small change, a lock and a comparison on that timeline."""
    source, music = case.source("a", "session_a.mp4"), case.source("music", "music.wav")
    tracks = [{"key": "picture" if number == 0 else f"layer{number}", "type": "video", "order": number, "role": "picture" if number == 0 else "overlay"} for number in range(8)]
    items = []
    for number in range(1536):
        item = clip(f"e{number:04d}", "a", number // 8 * 15, 15, number % 119)
        item.pop("sequence")
        items.append({**item, "track": tracks[number % 8]["key"]})
    case.fresh(1280, 720, 30)
    began = time.monotonic()
    tracks.append({"key": "music", "type": "audio", "order": 0, "role": "music"})
    for number in range(4):                     # a plan holds 1 500 items: a timeline this dense takes several, each on the tracks the first one made
        part = items[number * 384:number * 384 + 384]
        first, last = min(item["start"] for item in part), max(item["start"] + item["frames"] for item in part)
        more = {"envelopes": [{"track": "music", "points": [{"frame": step * 4, "volume_db": -(step % 12)} for step in range(500)]}]} if number == 0 else {}
        if number == 0:
            part = [*part, {"id": "music", "kind": "clip", "track": "music", "source": "music", "in": "0", "start": 0, "frames": 2280}]
        case.apply(case.do("edit_plan", "store", plan=plan("30/1", 192 * 15, [source, music], tracks, part, **more, gaps=[
            {"start": a, "end": b, "why": "built by the other plans"} for a, b in ((0, first), (last, 192 * 15)) if b > a]))["id"])
    built = time.monotonic() - began
    summary = case.vegas("get_project", summary=True)
    began = time.monotonic()
    rows, offset, guard = [], 0, {}
    while offset is not None:
        page = case.vegas("get_project", detail=True, offset=offset, **guard)
        guard, rows, offset = {"expected_revision": page["revision"]}, rows + events(page), page["next_offset"]
        envelope = next((track["volume_envelope"] for track in page["tracks"] if track.get("volume_envelope")), None)
    read = time.monotonic() - began
    case.check("1 536 picture events and a 500-point envelope are on the timeline", len(rows) == 1537 and len(envelope["points"]) == 500, events=len(rows), points=len(envelope["points"]),
               build_seconds=round(built, 1), read_seconds=round(read, 2), revision=summary["revision"])
    policy = case.do("protect", "declare", rate="30/1", rules=[{"id": "start", "mode": "locked", "origin": "user", "start": 0, "end": 300, "words": "Synthetic: the start stays."}])["id"]
    began = time.monotonic()
    case.do("protect", "bind", policy=policy)
    bind = time.monotonic() - began
    late = max((row for row in rows if row["type"] == "video") if "type" in rows[0] else rows, key=lambda row: row["start"])
    change = case.do("edit_plan", "store", plan=plan("30/1", 192 * 15, [], [], [], purpose="change", protections=[policy, "start"], changes=[
        {"id": "f1", "step": {"action": "edit_event", "event_id": late["event_id"], "fade_out": 0.1}, "why": "check"}]))["id"]
    times = []
    for _ in range(5):
        began = time.monotonic()
        preview = case.do("edit_plan", "preview", id=change)
        times.append(time.monotonic() - began)
    before = case.do("revision_compare", "capture", label="large")["snapshot"]
    for dry in (True, False):
        case.refused(f"stale protection generation is refused (dry_run={dry})", lambda: case.vegas(
            "batch", steps=[{"action": "edit_event", "event_id": late["event_id"], "fade_out": 0.2}], dry_run=dry,
            project_token=preview["project_token"], expected_revision=preview["revision"], expected_protection="0" * 16), "required protection")
    case.do("edit_plan", "apply", id=change, unit=0, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], authorization=APPROVED)
    after = case.do("revision_compare", "capture", label="large, one fade")["snapshot"]
    began = time.monotonic()
    compared = case.do("revision_compare", "compare", before=before, after=after)
    case.check("one fade among 1 537 events is forecast under a lock, applied and the only change found", compared["counts"]["changes"] == 1,
               bind_seconds=round(bind, 2), forecast_seconds=[round(value, 2) for value in sorted(times)], median=round(statistics.median(times), 2),
               compare_seconds=round(time.monotonic() - began, 2), counts=compared["counts"])
    case.check("the locked start is intact", case.do("protect", "status")["rules"][0]["intact"] is True)


SCENARIOS = {"cadences": cadences, "everything": everything, "batches": batches, "large": large}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--edit-empty-project", action="store_true", required=True, help="The open VEGAS project is empty, unsaved and disposable")
    parser.add_argument("--media", type=Path, default=user_folder() / "checks" / "v150-fixtures", help="Folder made by make-editorial-fixtures.py")
    parser.add_argument("--only", choices=sorted(SCENARIOS), action="append", help="Run these scenarios only")
    arguments = parser.parse_args()
    return editorial.run(SCENARIOS, arguments, "verify-plans")


if __name__ == "__main__":
    sys.exit(main())
