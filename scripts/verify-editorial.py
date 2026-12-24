"""Editorial scenarios on synthetic footage, planned by the editorial tools and built in VEGAS.

Requires a CutBridge 1.5.0 connector, an empty unsaved VEGAS project (--edit-empty-project says you accept that it is replaced), FFmpeg, and
the footage of scripts/make-editorial-fixtures.py, whose cuts, impacts, subjects, speech and beats are known. Each scenario goes from a
written request to a plan, a forecast and one applied unit per transaction, then checks the timeline VEGAS holds and the pictures it draws
against the known facts. --render also exports each cut and audits the file: with Auto export off in the panel, each render waits for the
person's Export press, once. Saved projects, renders, workspaces and the JSON record go to CutBridge/checks/verify-editorial/ in your profile.

Authorizations sent here are synthetic, for these disposable projects only. What only a person can judge (pace, taste, wording) is listed in
the record as not judged.
"""

import argparse
import json
import os
from fractions import Fraction
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge import analysis
from cutbridge.bridge import Bridge, user_folder
from cutbridge.schemas import ToolError

NTSC_FILM, NTSC30 = Fraction(24000, 1001), Fraction(30000, 1001)
APPROVED = {"by": "user", "text": "Synthetic authorization for a disposable check project.", "partial_ok": True}


class Case:
    """One scenario: its workspace, its checks and the VEGAS project it builds."""

    def __init__(self, bridge, media, root, name, renders=False):
        self.bridge, self.media, self.name, self.renders, self.rows, self.judge = bridge, media, name, renders, [], []
        self.root = root / name
        self.ws = self.root / "direction"
        self.ws.mkdir(parents=True)
        self.labels = json.loads((media / "labels.json").read_text(encoding="utf-8"))
        bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.ws)})

    def do(self, tool, action, **request):
        reply = self.bridge.call(f"cutbridge_{tool}", {"action": action, "workspace": str(self.ws), "request": request}, 50)
        while reply.get("state") == "running" and reply.get("job_id"):
            reply = self.bridge.wait(reply["job_id"], 50, 0.2)
        return reply.get("result", reply) if reply.get("state") == "completed" and "job_id" in reply and "result" in reply else reply

    def job(self, tool, wait=60, **arguments):
        reply = self.bridge.call(tool, arguments, min(wait, 50))
        until = time.monotonic() + wait
        while reply.get("state") not in ("completed", "failed", "cancelled") and time.monotonic() < until:
            reply = {**self.bridge.wait(reply["job_id"], 50, 0.05), "job_id": reply["job_id"]}
        if reply["state"] != "completed":
            raise ToolError(f"{tool}: {reply.get('error') or reply['state']}")
        return reply

    def vegas(self, tool, wait=60, **arguments):
        return self.job(f"vegas_{tool}", wait, **arguments)["result"]

    def render(self, name, renderer, template, expect, blockers=(), region=None, **audit):
        """One export of the open project and its audit. blockers: the finding codes this cut must give, and no other. None without --render."""
        if not self.renders:
            return None
        now = self.vegas("get_project", summary=True)
        guard = {"project_token": now["project_token"]}
        preflight = self.job("vegas_preflight", 120, renderer=renderer, template=template, **guard)
        path = self.root / f"{name}{'.mov' if renderer == 'Apple ProRes' else '.mp4'}"
        span = {"start": region[0], "duration": region[1]} if region else {}
        # Longer than the 30 minutes a held render waits for the person: this script never asks twice.
        made = self.job("vegas_render", 2400, path=str(path), renderer=renderer, template=template, expected_revision=now["revision"], **guard, **span)
        report = self.job("cutbridge_quality_check", 900, path=str(path), workspace=str(self.ws), expect=expect, preflight_job_id=preflight["job_id"],
                          render_job_id=made["job_id"], background=True, limit=100, **audit)["result"]
        found = sorted({row["code"] for row in report["findings"] if row["severity"] == "blocker"})
        self.check(f"{path.name} is exported and audited, with the blockers this cut holds and no other", found == sorted(blockers) and report["scope"] == "linked",
                   verdict=report["verdict"], blockers=found, others=sorted({row["code"] for row in report["findings"]} - set(found)), measures=report["measures"],
                   export_seconds=made["result"].get("elapsed_seconds"))
        return {"path": path, "report": report, "render": made["result"], "preflight": preflight["result"]}

    def check(self, name, ok, **detail):
        self.rows.append({"scenario": self.name, "name": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + f"{self.name}: {name} " + json.dumps(detail, default=str)[:260], flush=True)

    def refused(self, name, call, expect):
        try:
            reply = call()
        except ToolError as error:
            return self.check(name, expect in str(error), error=str(error)[:300])
        self.check(name, False, reply=str(reply)[:300])

    def source(self, key, name, media=None):
        path = self.media / name
        stat, clock = path.stat(), analysis.clock(path, self.bridge.media_cache())
        video, audio = clock["video"], clock["audio"]
        row = {"key": key, "path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "duration": clock["duration"], "has_video": bool(video), "has_audio": bool(audio)}
        if media:
            row["media"] = media
        if video:
            row.update(rate=video["rate"], variable=video["variable"], width=video["display_width"], height=video["display_height"], video_start=video["start"])
        if audio:
            row["audio_start"] = audio[0]["start"]
        return row

    def index(self, *names, **analyze):
        self.do("index", "scan", roots=[str(self.media)])
        rows, cursor = [], None
        while True:
            page = self.bridge.call("cutbridge_index", {"action": "sources", "workspace": str(self.ws), "request": {}, "limit": 200, **({"cursor": cursor} if cursor else {})})
            rows += page["sources"]
            cursor = page.get("next_cursor")
            if not cursor:
                break
        found = {Path(row["path"]).name: row["id"] for row in rows}
        started = time.monotonic()
        reply = self.do("index", "analyze", sources=[found[name] for name in names], **analyze)
        self.check("the footage is measured completely", reply["complete"], seconds=round(time.monotonic() - started, 1), units=reply["units_completed"])
        return found

    def fresh(self, width, height, fps):
        """An empty project over the disposable one of this check."""
        now = self.vegas("get_project", summary=True)
        if now["path"] and Path(now["path"]).resolve().parents[2] != self.root.parent.resolve() and self.root.parent.resolve() not in Path(now["path"]).resolve().parents:
            raise ToolError("Another project is open in VEGAS. Nothing was changed.")
        token = self.vegas("new_project", discard_changes=True, project_token=now["project_token"])["project_token"]
        self.vegas("set_project", width=width, height=height, fps=float(fps), project_token=token)

    def apply(self, plan):
        """Every unit of a plan, each forecast, authorized and applied once."""
        total, jobs = self.do("edit_plan", "compile", id=plan)["total"], []
        for unit in range(total):
            preview = self.do("edit_plan", "preview", id=plan, unit=unit)
            if preview["verdict"] == "blocked":
                raise ToolError(f"unit {unit} is blocked: {json.dumps(preview['forecast'])[:600]}")
            receipt = self.do("edit_plan", "apply", id=plan, unit=unit, preview_id=preview["preview_id"], project_token=preview["project_token"],
                              expected_revision=preview["revision"], authorization=APPROVED)
            until = time.monotonic() + 900
            while receipt["state"] == "submitted" and time.monotonic() < until:     # VEGAS builds the peaks of a long file before it answers again
                time.sleep(2)
                receipt = {**receipt, **self.do("edit_plan", "reconcile", execution=receipt["execution"])}
            if receipt["state"] != "completed":
                raise ToolError(f"unit {unit} ended as {receipt}")
            jobs.append(receipt["job_id"])
        return jobs

    def pictures(self, times):
        project = self.vegas("get_project", summary=True)
        shots = self.vegas("snapshot", 90, times=[round(float(at), 6) for at in times], project_token=project["project_token"])
        return [shot["path"] for shot in shots.get("snapshots") or shots["shots"]]

    def save(self, name):
        path = self.root / f"{name}.veg"
        self.vegas("save_project", path=str(path), project_token=self.vegas("get_project", summary=True)["project_token"])
        return path


def raw(path, width, height, extra="", at=None):
    """A picture as RGB bytes at this size: a still, or the frame of a video whose middle is at this time (24 to 30 fps)."""
    # FFmpeg takes the first frame that starts at or after the time it is given: a little more than half a frame before the middle.
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *(["-ss", f"{max(0, at - 0.022):.6f}"] if at is not None else []), "-i", str(path), "-frames:v", "1", "-vf", f"{extra}scale={width}:{height}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                          capture_output=True, check=True).stdout


def luma(path, at=None):
    data = raw(path, 1, 1, at=at)
    return round(0.2126 * data[0] + 0.7152 * data[1] + 0.0722 * data[2], 1)


def columns(path, near, width=540, height=960, at=None):
    """(first, last) column that holds this colour in at least a sixteenth of the picture's height, or None."""
    data = raw(path, width, height, at=at)
    counts = [0] * width
    for index in range(0, len(data), 3):
        if all(abs(data[index + channel] - near[channel]) < 40 for channel in range(3)):
            counts[index // 3 % width] += 1
    held = [column for column, count in enumerate(counts) if count >= height / 16]
    return (held[0], held[-1]) if held else None


def white_box(path, width=540, height=960, at=None):
    """(left, top, right, bottom) of the white pixels of a picture, or None: the captions, when nothing else in it is white."""
    data = raw(path, width, height, at=at)
    held = [divmod(index // 3, width) for index in range(0, len(data), 3) if min(data[index:index + 3]) > 235]
    rows, across = zip(*held) if held else ((), ())
    return (min(across), min(rows), max(across), max(rows)) if held else None


def clip(ident, source, start, frames, at, **more):
    return {"id": ident, "kind": "clip", "track": "picture", "source": source, "in": str(at), "start": start, "frames": frames, "sequence": more.pop("sequence", "story"), **more}


PICTURE, MUSIC = {"key": "picture", "type": "video", "order": 1, "role": "picture"}, {"key": "music", "type": "audio", "order": 0, "role": "music"}
TITLES = {"key": "titles", "type": "video", "order": 0, "role": "titles"}


# ---- 45 s cinematic trailer -----------------------------------------------------------------------------------------------------------

def trailer(case):
    fr = lambda seconds: round(Fraction(str(seconds)) * NTSC_FILM)
    text = "A 45-second cinematic trailer in 16:9. Keep the opening shot untouched. The final hit must land on a strong beat. Leave a silence before the climax."
    draft = case.do("brief", "draft", text=text, title="Trailer", genre="trailer", mode="collaborative")
    durations = [item["value"] for item in draft["draft"]["statements"] if item["topic"] == "duration"]
    case.check("the request is read: 45 s, and what was not read is named", durations == [45.0] and draft["not_read"] == ["Leave a silence before the climax"], not_read=draft.get("not_read"))
    brief = case.do("brief", "store", document=draft["draft"])["id"]
    case.do("brief", "seal", id=brief)
    found = case.index(*(f"shot_{item['name']}.mp4" for item in case.labels["trailer"]))
    music = case.do("music_map", "analyze", path=str(case.media / "music.wav"))["map"]
    beats = [row["time"] for row in case.do("music_map", "beats", map=music, start=37.0, end=47.0)["beats"] if row.get("downbeat")]
    truth = case.labels["music"]["bars"]
    errors = [min(abs(beat - bar) for bar in truth) * 1000 for beat in beats]
    case.check("strong beats of the chorus are found", len(beats) == 5 and max(errors) < 10, count=len(beats), worst_ms=round(max(errors), 2))

    hit = next(item["impact"] for item in case.labels["trailer"] if item["name"] == "hit")
    music_in = beats[0]                       # the chorus starts with the climax, at 30 s
    target = 30 + (beats[3] - beats[0])       # the final hit lands three bars later
    aligned = case.do("music_map", "align", anchor=hit, source_in=0, target=target, rate="24000/1001")
    start = aligned["frame"]
    names = {item["name"]: f"shot_{item['name']}.mp4" for item in case.labels["trailer"]}
    items = [clip("opening", "opening", 0, fr(6), 1, sequence="opening", fade_in={"frames": 12, "curve": "slow"}),
             clip("face", "face", fr(6), fr(10) - fr(6), 1), clip("city", "city", fr(10), fr(16) - fr(10), 1), clip("chase", "chase", fr(16), fr(21) - fr(16), "1/2"),
             clip("storm", "storm", fr(21), fr(27.5) - fr(21), 1, fade_out={"frames": 12}),
             {"id": "black", "kind": "solid", "track": "picture", "start": fr(27.5), "frames": fr(30) - fr(27.5), "sequence": "pause", "why": "The silence the request asks for."},
             clip("chase2", "chase", fr(30), start - fr(30), 5, sequence="climax"),
             clip("hit", "hit", start, fr(40) - start, 0, sequence="climax", anchor={"source": "16/5", "target": str(Fraction(str(round(target, 6)))), "what": "impact", "tolerance_frames": 1}),
             clip("calm", "calm", fr(40), fr(45) - fr(40), 1, sequence="ending", fade_out={"frames": 24}),
             {"id": "title", "kind": "title", "track": "titles", "start": fr(41), "frames": fr(44) - fr(41), "text": "THE LAST BRIDGE", "size": 60, "sequence": "ending"},
             {"id": "music_a", "kind": "clip", "track": "music", "source": "music", "in": "10", "start": 0, "frames": fr(27.5), "fade_out": {"frames": 12}},
             {"id": "music_b", "kind": "clip", "track": "music", "source": "music", "in": str(Fraction(str(music_in))), "start": fr(30), "frames": fr(45) - fr(30), "fade_out": {"frames": 36}}]
    spans = (("opening", 0, 6, "hook"), ("story", 6, 27.5, "build_up"), ("pause", 27.5, 30, "breathing"), ("climax", 30, 40, "climax"), ("ending", 40, 45, "ending"))
    plan = {"title": "Trailer", "purpose": "build", "timeline": {"rate": "24000/1001", "length": fr(45), "width": 1920, "height": 1080},
            "sources": [case.source(key, name, found.get(name)) for key, name in names.items()] + [case.source("music", "music.wav")],
            "tracks": [TITLES, PICTURE, MUSIC], "items": items, "sequences": [{"id": i, "start": fr(a), "end": fr(b), "role": role} for i, a, b, role in spans],
            "markers": [{"frame": start + fr(hit), "label": "final hit"}], "inputs": {"brief": brief, "music_map": music, "music_start": "0"}}
    plan_id = case.do("edit_plan", "store", plan=plan)["id"]
    case.fresh(1920, 1080, NTSC_FILM)
    case.apply(plan_id)
    project = case.vegas("get_project", detail=True)
    picture = project["tracks"][1]["events"]
    planned = [item for item in items if item["track"] == "picture"]
    off = max(abs(event["start"] - float(item["start"] / NTSC_FILM)) for event, item in zip(picture, planned))
    case.check("VEGAS holds the plan to one tick", len(picture) == len(planned) and off < 2e-7, events=project["event_count"], worst_seconds=off, duration=project["duration"])
    impact = float(start / NTSC_FILM) + hit
    case.check("the final hit is within one frame of the strong beat", abs(impact - target) <= float(1 / NTSC_FILM), planned=round(target, 4), placed=round(impact, 4), error_ms=round((impact - target) * 1000, 2))
    first = -(-int(Fraction(str(round(impact, 6))) * NTSC_FILM * 1000) // 1000)     # the first project frame at or after the impact
    at = lambda frame: float((frame + Fraction(1, 2)) / NTSC_FILM)                  # the middle of a frame: no rounding at its edge
    before, flash, silence = (luma(path) for path in case.pictures([at(first - 2), at(first), at(fr(29))]))
    case.check("the flash of the hit is drawn on that frame, black fills the silence", flash > 200 > before and silence < 20, before=before, flash=flash, silence=silence)

    # The opening is locked by the user; everything after it stays editable.
    version = case.do("revision_compare", "capture", label="first cut", plan=plan_id)["snapshot"]
    policy = case.do("protect", "declare", rate="24000/1001", rules=[{"id": "opening", "mode": "locked", "origin": "user", "plan": plan_id, "sequence": "opening", "words": "Keep the opening shot untouched."}])["id"]
    bound = case.do("protect", "bind", policy=policy)
    case.check("the opening is locked by the connector", bound["enforcement"] == "enforced" and bound["rules"][0]["events"] == 2, rules=bound["rules"])
    opening, face = picture[0]["event_id"], picture[1]["event_id"]
    change = lambda *steps: {"title": "Change", "purpose": "change", "timeline": plan["timeline"], "sources": [], "tracks": [], "items": [], "inputs": {},
                             "changes": [{"id": f"c{number}", "step": step, "why": "requested"} for number, step in enumerate(steps)]}
    touched = case.do("edit_plan", "store", plan=change({"action": "edit_event", "event_id": face, "fade_in": 0.2}, {"action": "edit_event", "event_id": opening, "fade_in": 1.0}))["id"]
    preview = case.do("edit_plan", "preview", id=touched)
    case.refused("a change that reaches the opening is refused as a whole", lambda: case.do(
        "edit_plan", "apply", id=touched, unit=0, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], authorization=APPROVED), "protection")
    allowed = case.do("edit_plan", "store", plan=change({"action": "edit_event", "event_id": face, "fade_in": 0.25},
                      {"action": "set_audio", "track_index": 2, "envelope": [{"time": 0, "volume_db": 0}, {"time": 7, "volume_db": 0}, {"time": 9, "volume_db": -4}]}))["id"]
    case.apply(allowed)
    after = case.do("revision_compare", "capture", label="softer", plan=allowed)["snapshot"]
    compared = case.do("revision_compare", "compare", before=version, after=after)
    kinds = sorted(item["kind"] for item in compared["changes"])
    case.check("the comparison finds the two changes and nothing else", kinds == ["envelope", "fade"], kinds=kinds, counts=compared["counts"])
    case.check("the opening is intact after them", case.do("protect", "status")["rules"][0]["intact"] is True)
    case.save("trailer")
    length = float(fr(45) / NTSC_FILM)
    out = case.render("trailer", "Apple ProRes", "ProRes 422 (Proxy)  - 1920x1080-23.976p", {"duration": round(length, 4), "width": 1920, "height": 1080, "fps": 23.976, "true_peak_max": 0,
                      "allowed_black": [{"start": 0, "end": 0.6}, {"start": 6, "end": 6.3}, {"start": 26.9, "end": 30.1}, {"start": 43.9, "end": 45.1}]},
                      intent={"silence": [{"start": 26.9, "end": 30.1}], "flashes": [round(impact, 3)], "dark": [{"start": 26.9, "end": 30.1}]})
    if out:
        before, flash, silence = (luma(out["path"], at(frame)) for frame in (first - 2, first, fr(29)))
        case.check("the exported file holds the flash on that frame and black in the silence", flash > 200 > before and silence < 20, before=before, flash=flash, silence=silence)
        quiet = case.bridge.call("cutbridge_audio_levels", {"path": str(out["path"]), "start": 28, "end": 29.5}, 50)
        case.check("the pause before the climax is silent in the exported file", quiet["rms_db_max"] is None or quiet["rms_db_max"] <= -60, loudest_db=quiet["rms_db_max"])
        case.check("the lock on the opening still holds after the export", case.do("protect", "status")["rules"][0]["intact"] is True)
    case.judge += ["pace and emotion of the trailer", "whether the pause reads as intended", "the sound of the mix by ear"]


# ---- 30 s vertical with an impossible framing ---------------------------------------------------------------------------------------------

def vertical(case):
    wide = case.labels["wide"]
    items = [clip("w1", "wide", 0, 240, 0), clip("w2", "wide", 240, 179, 8), clip("a1", "a", 419, 240, 8), clip("c1", "c", 659, 240, 52),
             {"id": "m", "kind": "clip", "track": "music", "source": "music", "in": "38", "start": 0, "frames": 899, "fade_out": {"frames": 30}}]
    plan = {"title": "Landscape 30 s", "purpose": "build", "timeline": {"rate": "30000/1001", "length": 899, "width": 1920, "height": 1080},
            "sources": [case.source("wide", "wide.mp4"), case.source("a", "session_a.mp4"), case.source("c", "session_c.mp4"), case.source("music", "music.wav")],
            "tracks": [{**PICTURE, "order": 0}, MUSIC], "items": items, "sequences": [{"id": "story", "start": 0, "end": 899, "role": "development"}], "inputs": {},
            "subtitles": {"cues": [{"start": 440, "end": 520, "text": "Watch the crosshair."}, {"start": 700, "end": 800, "text": "It never leaves the middle of the frame."}]}}
    landscape = case.do("edit_plan", "store", plan=plan)["id"]
    case.fresh(1920, 1080, NTSC30)
    case.apply(landscape)
    original = case.save("landscape")
    digest = original.read_bytes()

    def subject(ident, row):
        times = [row["span"][0] + (row["span"][1] - row["span"][0]) * step / 8 for step in range(9)]
        return {"id": ident, "kind": "subject", "domain": "source", "hard": True, "origin": "user", "certainty": "high", "span": {"start": row["span"][0], "end": row["span"][1]},
                "points": [{"at": at, "x": round(min(max(row["x0"] + row["speed"] * (at - row["span"][0]), 0), 1920 - row["width"]) / 1920, 4), "y": round(row["y"] / 1080, 4),
                            "width": round(row["width"] / 1920, 4), "height": round(row["height"] / 1080, 4)} for at in times]}
    orange, blue, orange2, blue2 = wide["subjects"]
    proposal = case.do("reframe", "propose", path=str(case.media / "wide.mp4"), format={"name": "9:16", "width": 1080}, cuts=[wide["cut"]],
                       regions=[subject("orange", orange), subject("orange_left", orange2), subject("blue_right", blue2)])
    unsolved = proposal["unsolved"]
    case.check("the moving subject is followed; two subjects at opposite edges are called impossible", proposal["shots"] == {"total": 2, "solved": 1}
               and unsolved[0]["conflict"] == ["orange_left", "blue_right"], centre_missed=proposal["baselines"]["centre_missed"], unsolved=unsolved)
    chosen = case.do("reframe", "alternatives", proposal=proposal["proposal"], shot=unsolved[0]["shot"], choose="fit_bars", reason="Both subjects must stay visible.")
    cross = dict(zip(("x", "y", "width", "height"), case.labels["regions"]["crosshair"]))
    hud = {"id": "crosshair", "kind": "crosshair", "domain": "source", "hard": True, "origin": "user", "certainty": "high", "rect": cross}
    band = {"x": 0.05, "y": 0.75, "width": 0.9, "height": 0.2}                # where the captions go in the finished picture
    captions = {"id": "captions", "kind": "captions", "domain": "output", "hard": True, "origin": "user", "certainty": "high", "rect": band}
    forks = case.do("reframe", "formats", plan=landscape, formats=[{"name": "9:16", "width": 1080}, {"name": "1:1", "width": 1080}, {"name": "4:5", "width": 1080}, {"name": "2.39:1", "width": 1920}])["forks"]
    portrait, keyed = next(fork["plan"] for fork in forks if fork["format"] == "9:16"), []
    for number, (name, made) in enumerate((("wide", chosen), ("session_a.mp4", None), ("session_c.mp4", None))):
        made = made or case.do("reframe", "propose", path=str(case.media / name), format={"name": "9:16", "width": 1080}, regions=[hud, captions])
        portrait = case.do("reframe", "compile", proposal=made["proposal"], plan=portrait)["plan"]
        keyed.append(made["proposal"])
    case.fresh(1080, 1920, NTSC30)
    case.apply(portrait)
    project = case.vegas("get_project", detail=True)
    keys = [len(event["motion"]["keyframes"]) for event in next(track for track in project["tracks"] if track["event_count"] == 4)["events"]]
    case.check("the portrait project holds its own crops", (project["video"]["width"], project["video"]["height"]) == (1080, 1920) and all(count <= 16 for count in keys), keys=keys)
    times = [float((round(second * NTSC30) + Fraction(1, 2)) / NTSC30) for second in (0.5, 2, 4, 6)]     # later the other subject passes in front of it
    seen = [columns(path, (0xe0, 0x60, 0x30)) for path in case.pictures(times)]
    whole = 160 / (1920 * 81 / 256) * 540           # the subject's width once a 9:16 window fills 540 columns
    case.check("the subject is whole in every picture looked at", all(span and span[0] > 0 and span[1] < 539 and span[1] - span[0] >= whole - 4 for span in seen), columns=seen, expected_width=round(whole, 1))
    path = case.pictures([10.0])[0]
    both = columns(path, (0xe0, 0x60, 0x30)), columns(path, (0x30, 0x80, 0xe0))
    top = raw(path, 1, 1, "crop=1080:200:0:0,")
    case.check("the impossible shot is fitted with bars and shows both subjects", all(both) and both[0][1] < both[1][0] and max(top) < 24, orange=both[0], blue=both[1], bar=list(top))
    centres = [raw(path, 3, 3, "crop=48:48:516:936,")[12:15] for path in case.pictures([float((frame + Fraction(1, 2)) / NTSC30) for frame in (425, 500, 580, 640, 700, 800, 890)])]
    case.check("the crosshair stays in the middle of the portrait picture", all(green > red and green > blue for red, green, blue in centres), centres=[list(row) for row in centres])
    middle = lambda frame: float((frame + Fraction(1, 2)) / NTSC30)
    inside = lambda box: box is not None and box[0] >= band["x"] * 540 and box[1] >= band["y"] * 960 and box[2] < (band["x"] + band["width"]) * 540 and box[3] < (band["y"] + band["height"]) * 960
    drawn = [white_box(path) for path in case.pictures([middle(frame) for frame in (480, 720, 560, 860)])]        # during each caption, then after it
    case.check("each caption is whole inside its declared zone, and gone after its time", all(inside(box) for box in drawn[:2]) and drawn[2:] == [None, None], boxes=drawn, zone=band)
    case.save("portrait")
    case.check("the landscape project file is untouched", original.read_bytes() == digest)
    out = case.render("portrait", "AVC (H.264)", "Internet HD 1080p 29.97 fps 9:16 (portrait-NVENC)",
                      {"duration": round(float(899 / NTSC30), 4), "width": 1080, "height": 1920, "fps": 29.97, "allowed_black": []}, intent={"borders": True})
    if out:
        exported = [columns(out["path"], (0xe0, 0x60, 0x30), at=at) for at in times]
        case.check("the exported portrait shows the subject where the preview did", all(a and abs(a[0] - b[0]) <= 3 and abs(a[1] - b[1]) <= 3 for a, b in zip(exported, seen)), exported=exported)
        verified = [case.do("reframe", "verify", path=str(out["path"]), proposal=ident, plan=portrait) for ident in keyed]
        case.check("the export holds each declared region where its proposal puts it", all(row["geometry_ok"] and not row["subject_outside_safe"] and not row["pixels"]["not_located"]
                   and row["pixels"]["located"] for row in verified), pixels=[row["pixels"] for row in verified], outside=[row["subject_outside_safe"] for row in verified])
        # The other subject walks into the picture: at this frame the crop cuts it at the right edge. Its place follows from the followed one's, in columns of 540.
        reached = [columns(out["path"], colour, at=middle(195)) for colour in ((0xe0, 0x60, 0x30), (0x30, 0x80, 0xe0))]
        gap = blue["x0"] - orange["x0"] + (blue["speed"] - orange["speed"]) * 195 / 30
        due = [round(reached[0][0] + distance * 540 / 607.5, 1) for distance in (gap, gap + blue["width"])] if reached[0] else []
        case.check("at a known frame the crop cuts the subject that was not kept where the geometry says", all(reached) and abs(reached[1][0] - due[0]) <= 3 and reached[1][1] == 539 < due[1], columns=reached, due=due)
        written = [white_box(out["path"], at=middle(frame)) for frame in (480, 720, 560, 860)]
        case.check("the export holds each caption in the same place, inside its zone, and none after it", all(inside(a) and max(abs(x - y) for x, y in zip(a, b)) <= 2 for a, b in zip(written[:2], drawn))
                   and written[2:] == [None, None], boxes=written)
    case.judge += ["readability on a phone", "whether the bars are acceptable: the choice was synthetic"]


# ---- vlog -------------------------------------------------------------------------------------------------------------------------------------

def vlog(case):
    row = case.labels["vlog"]
    found = case.index(row["file"], row["voice"])
    case.do("index", "transcript", source=found[row["file"]], srt=str(case.media / row["srt"]), language="en")
    cues, pause = row["cues"], row["meant_pause"]
    ranked = case.do("highlights", "rank", sources=[found[row["file"]]], recipe="vlog@1")
    case.check("spoken ideas become candidates", ranked["total"] >= 1, total=ranked["total"])
    fps, fr = Fraction(25), lambda seconds: round(Fraction(str(round(seconds, 3))) * 25)
    # Everything is kept from just before the first phrase to the end, with its pause: only the silence before it goes.
    begin, length = 0.8, fr(row["seconds"] - 0.8)
    speech = [{"id": f"cue{number}", "start": cue["start"], "end": cue["end"]} for number, cue in enumerate(cues)]
    mix = case.do("music_map", "mix", rate="25/1", track="music", length=float(length / fps), speech=speech, kept=[{"source_start": begin, "source_end": row["seconds"], "timeline_start": 0}],
                  depth_db=-12, stems=False)
    duck = {"track": "music", "speech": [{"start": fr(cue["start"] - begin), "end": fr(cue["end"] - begin)} for cue in cues], "depth_db": -12, "why": "speech stays in front"}
    plan = {"title": "Vlog", "purpose": "build", "timeline": {"rate": "25/1", "length": length, "width": 1920, "height": 1080},
            "sources": [case.source("talk", row["file"]), case.source("voice", row["voice"]), case.source("music", "music.wav")],
            "tracks": [{**PICTURE, "order": 0}, {"key": "voice", "type": "audio", "order": 0, "role": "dialogue"}, {**MUSIC, "order": 1}],
            "items": [clip("talk", "talk", 0, length, "4/5", mandatory=True, sequence="talk"),
                      {"id": "voice", "kind": "clip", "track": "voice", "source": "voice", "in": "4/5", "start": 0, "frames": length, "mandatory": True},
                      {"id": "bed", "kind": "clip", "track": "music", "source": "music", "in": "12", "start": 0, "frames": length, "fade_out": {"frames": 20}}],
            "sequences": [{"id": "talk", "start": 0, "end": length, "role": "development"}], "ducks": [duck],
            "subtitles": {"cues": [{"start": fr(cue["start"] - begin), "end": fr(cue["end"] - begin), "text": cue["text"]} for cue in cues]}, "inputs": {}}
    plan_id = case.do("edit_plan", "store", plan=plan)["id"]
    case.fresh(1920, 1080, 25)
    jobs = case.apply(plan_id)
    project = case.vegas("get_project", detail=True)
    titles = next(track for track in project["tracks"] if track["event_count"] == len(cues) and track["type"] == "video")
    spans = [(round(event["start"], 3), round(event["start"] + event["duration"], 3)) for event in titles["events"]]
    wanted = [(fr(cue["start"] - begin) / 25, fr(cue["end"] - begin) / 25) for cue in cues]
    case.check("every phrase has its subtitle where it is spoken", all(abs(a - c) < 1e-3 and abs(b - d) < 1e-3 for (a, b), (c, d) in zip(spans, wanted)), units=len(jobs), spans=spans[:3])
    points = next(track for track in project["tracks"] if track.get("volume_envelope"))["volume_envelope"]["points"]
    level = lambda at: next((a["volume_db"] + (b["volume_db"] - a["volume_db"]) * (at - a["time"]) / (b["time"] - a["time"]) for a, b in zip(points, points[1:]) if a["time"] <= at <= b["time"]), points[-1]["volume_db"])
    under = [round(level((cue["start"] + cue["end"]) / 2 - begin), 1) for cue in cues]
    rest = round(level((pause[0] + pause[1]) / 2 - begin), 1)
    case.check("the music is 12 dB lower under each phrase and comes back in the meant pause", all(abs(value + 12) < 0.2 for value in under) and rest > -1, under=under, pause=rest)
    held = project["tracks"][1]["events"] if project["tracks"][0]["event_count"] == len(cues) else project["tracks"][0]["events"]
    case.check("no mandatory phrase is cut and the pause is kept", len(held) == 1 and abs(held[0]["duration"] - float(length / fps)) < 1e-6, duration=held[0]["duration"], balance=mix.get("balance") or mix.get("verified"))
    said, silent = (sum(min(data[i:i + 3]) > 235 for i in range(0, len(data), 3)) for data in (
        raw(path, 960, 540) for path in case.pictures([cues[1]["start"] - begin + 0.6, (pause[0] + pause[1]) / 2 - begin])))
    case.check("the subtitle is drawn while it is said and gone in the pause", said > 500 and silent == 0, white_pixels=[said, silent])
    case.save("vlog")
    if case.renders:
        stems = {}
        voice, music = (track["events"][0]["event_id"] for track in project["tracks"] if track["type"] == "audio")
        for role, muted in (("speech", music), ("music", voice)):       # each stem is the project's own mix with the other track silent
            for state in (True, False):
                now = case.vegas("get_project", summary=True)
                case.vegas("edit_event", event_id=muted, mute=state, project_token=now["project_token"], expected_revision=now["revision"])
                if state:
                    now = case.vegas("get_project", summary=True)
                    stems[role] = case.root / f"stem-{role}.wav"
                    case.vegas("render", 2400, path=str(stems[role]), renderer="Wave", template="48,000 Hz, 16 Bit, Stereo, PCM", project_token=now["project_token"], expected_revision=now["revision"])
        out = case.render("vlog", "AVC (H.264)", "Internet HD 1080p 25 fps (NVENC)", {"duration": round(float(length / fps), 4), "width": 1920, "height": 1080, "fps": 25, "allowed_black": []},
                          stems=[{"path": str(path), "role": role} for role, path in stems.items()], intent={"still": [{"start": 0, "end": float(length / fps)}]})
        masked = [row for row in out["report"]["findings"] if row["code"] == "music_over_speech"]
        checked = {row["check"]: row["status"] for row in out["report"]["coverage"]}
        case.check("the exported voice and music stems were measured, and the music never covers the voice", not masked and checked.get("music_under_speech", "measured") == "measured", masked=len(masked))     # the reply lists what was not measured
        said, silent = (sum(min(data[i:i + 3]) > 235 for i in range(0, len(data), 3)) for data in (
            raw(out["path"], 960, 540, at=at) for at in (cues[1]["start"] - begin + 0.6, (pause[0] + pause[1]) / 2 - begin)))
        case.check("the exported file holds the subtitle while it is said and none in the pause", said > 500 and silent == 0, white_pixels=[said, silent])
    case.judge += ["wording and reading speed of the subtitles", "intelligibility of the voice by ear"]


# ---- gaming -----------------------------------------------------------------------------------------------------------------------------------------

def gaming(case):
    sessions = case.labels["sessions"]
    names = [session["file"] for session in sessions]
    found = case.index(*names)
    text = "Un montage gaming dynamique de 90 secondes en 16:9, deux directions différentes. Garde absolument la révélation de la deuxième session. Pas de menus."
    draft = case.do("brief", "draft", text=text, title="Highlights", mode="autonomous")["draft"]
    brief = case.do("brief", "store", document={**draft, "budget": {"directions": 3, "alternatives": 3, "sketches": 2, "iterations": 3}})["id"]
    case.do("brief", "seal", id=brief)
    ranked = case.do("highlights", "rank", brief=brief, sources=[found[name] for name in names], recipe="gaming@1", setup_seconds=5, payoff_seconds=9)
    known = {name: ident for name, ident in found.items()}
    missed, wanted = [], [(known[session["file"]], event) for session in sessions for event in session["events"] if event["kind"] in ("impact", "reveal")]
    chosen = {}
    for source, event in wanted:
        near = [item for item in ranked["candidates"] if item["source"] == source and abs(item["anchor"] - event["at"]) <= 0.5]
        if near:
            chosen[(source, event["at"])] = near[0]
        else:
            missed.append(event)
    case.check("every impact and reveal of the sessions is a candidate", not missed, candidates=ranked["total"], missed=missed)
    menus = [item for item in ranked["candidates"] if "menu_like" in item["flags"]]
    best = max(item["score"] for item in menus) if menus else 0
    case.check("menus rank below every impact", all(item["score"] > best for (source, at), item in chosen.items() if any(event["at"] == at and event["kind"] == "impact" for _, event in wanted)), menus=len(menus))
    second = next((known[session["file"]], event["at"]) for session in sessions for event in session["events"] if event.get("mandatory") and event["kind"] == "reveal")

    def decided(kept, menus):
        pinned = case.do("highlights", "decide", candidate=kept, decision="pin", reason="The request names it.", by="user")["selection"]
        for item in menus:
            pinned = case.do("highlights", "decide", candidate=item["id"], decision="reject", reason="No menus.", by="user")["selection"]
        return pinned
    pinned = decided(chosen[second]["id"], menus)
    structure = [{"id": ident, "role": role, "preferred": seconds, "min": 3, "max": seconds * 1.6} for ident, role, seconds in (
        ("hook", "hook", 9), ("intro", "introduction", 11), ("rise", "development", 22), ("push", "build_up", 13), ("peak", "climax", 24), ("out", "ending", 11))]
    request = {"brief": brief, "selection": pinned, "seconds": 90, "rate": "30000/1001", "non_linear": True, "fill": True, "structure": structure}
    arranged = case.do("story", "arrange", **request)
    order = arranged["order"]
    case.check("a 90 s story holds the mandatory reveal once and no menu", any(item["candidate"] == chosen[second]["id"] for item in order)
               and len({item["candidate"] for item in order}) == len(order), status=arranged["status"], moments=len(order), unresolved=arranged["unresolved"])
    story = case.do("story", "store", **request)["id"]
    case.gaming = {"story": story, "arranged": arranged}
    plan = case.do("edit_plan", "store", story=story, title="Highlights A", width=1920, height=1080)
    case.check("the story becomes a plan", bool(plan.get("id")), counts=plan.get("counts"))
    made = case.do("variants", "generate", plan=plan["id"])
    case.check("a second direction differs in structure, or the reply says why none does", bool(made.get("made")) or bool(made.get("refused") or made.get("disclosure")), reply=made)
    plans = [plan["id"]] + [item["plan"] for item in made.get("made", [])][:1]
    crosshair = []
    for number, ident in enumerate(plans):
        case.fresh(1920, 1080, NTSC30)
        case.apply(ident)
        project = case.vegas("get_project", detail=True)
        case.check(f"direction {'AB'[number]} is on the timeline for 90 s, each clip with its own sound", abs(project["duration"] - 90) < 0.04
                   and [track["event_count"] for track in project["tracks"]] == [project["event_count"] // 2] * 2, events=project["event_count"], duration=project["duration"])
        case.save(f"direction-{'AB'[number].lower()}")
        middle = raw(case.pictures([45.02])[0], 3, 3, "crop=30:30:945:525,")
        crosshair.append(middle[13] > middle[12] and middle[13] > middle[14])
        faded = [event for event in project["tracks"][0]["events"] if event["fade_in"] or event["fade_out"]]      # a direction may fade: that black is its own
        spans = [{"start": max(0, at - 0.02), "end": at + length + 0.02} for event in faded for at, length in (
            (event["start"], event["fade_in"]), (event["start"] + event["duration"] - event["fade_out"], event["fade_out"])) if length]
        case.render(f"direction-{'AB'[number].lower()}", "AVC (H.264)", "Internet HD 1080p 29.97 fps (NVENC)",
                    {"duration": round(project["duration"], 4), "width": 1920, "height": 1080, "fps": 29.97, "allowed_black": spans})
    case.check("the HUD is whole in the landscape versions", all(crosshair), green=crosshair)

    # The 30 s portrait cut is its own arrangement of shorter moments of the same sessions, then a format of it.
    ranked = case.do("highlights", "rank", brief=brief, sources=[found[name] for name in names], recipe="gaming@1", setup_seconds=3, payoff_seconds=5)
    kept = min((item for item in ranked["candidates"] if item["source"] == second[0]), key=lambda item: abs(item["anchor"] - second[1]))
    pinned = decided(kept["id"], [item for item in ranked["candidates"] if "menu_like" in item["flags"]])
    short = {"brief": brief, "selection": pinned, "seconds": 30, "rate": "30000/1001", "non_linear": True, "fill": True,
             "structure": [{"id": ident, "role": role, "preferred": seconds, "min": 2, "max": 20} for ident, role, seconds in (("hook", "hook", 6), ("rise", "build_up", 11), ("peak", "climax", 13))]}
    arranged = case.do("story", "arrange", **short)
    case.check("a 30 s story keeps the mandatory reveal", arranged["status"] == "solved" and any(item["candidate"] == kept["id"] for item in arranged["order"]),
               status=arranged["status"], moments=len(arranged["order"]), unresolved=arranged["unresolved"])
    landscape = case.do("edit_plan", "store", story=case.do("story", "store", **short)["id"], title="Highlights 30 s", width=1920, height=1080)["id"]
    portrait = case.do("reframe", "formats", plan=landscape, formats=[{"name": "9:16", "width": 1080}])["forks"][0]["plan"]
    cross = dict(zip(("x", "y", "width", "height"), case.labels["regions"]["crosshair"]))
    hud = {"id": "crosshair", "kind": "crosshair", "domain": "source", "hard": True, "origin": "user", "certainty": "high", "rect": cross}
    for name in names:
        if any(item["source"] == found[name] for item in arranged["order"]):
            made = case.do("reframe", "propose", path=str(case.media / name), format={"name": "9:16", "width": 1080}, regions=[hud])
            portrait = case.do("reframe", "compile", proposal=made["proposal"], plan=portrait)["plan"]
    case.fresh(1080, 1920, NTSC30)
    case.apply(portrait)
    project = case.vegas("get_project", detail=True)
    centres = [raw(path, 3, 3, "crop=48:48:516:936,") for path in case.pictures([3.02, 12.02, 25.02])]
    case.check("the 30 s portrait cut is built from its own crops with the crosshair in the middle", (project["video"]["width"], project["video"]["height"]) == (1080, 1920)
               and abs(project["duration"] - 30) < 0.04 and all(data[13] > data[12] and data[13] > data[14] for data in centres), duration=project["duration"], centres=[list(data[12:15]) for data in centres])
    case.save("portrait-30")
    case.render("portrait-30", "AVC (H.264)", "Internet HD 1080p 29.97 fps 9:16 (portrait-NVENC)",
                {"duration": round(project["duration"], 4), "width": 1080, "height": 1920, "fps": 29.97, "allowed_black": []})
    case.judge += ["which direction is better", "rhythm against music: none was asked for", "whether the shortened moments read well"]


# ---- one correction pass, from the audit of an export to the audit of the corrected one -------------------------------------------------------------

def correction(case):
    """A cut with known faults: a one-frame hole and a sound too loud for its limit. A locked shot, two changed speeds, a title and music sit beside them."""
    found = case.index("session_a.mp4", "session_b.mp4", "music.wav")
    fr = lambda seconds: round(Fraction(str(seconds)) * NTSC30)
    first = clip("locked", "a", 0, fr(4), 60, sequence="opening")
    sound = {"key": "sound", "type": "audio", "order": 1, "role": "ambience"}
    items = [first, clip("fast", "a", fr(4), fr(2), 20, speed=2), clip("left", "a", fr(6), fr(2), 40, group="left"),
             {**clip("left_sound", "a", fr(6), fr(2), 40, group="left"), "track": "sound", "gain_db": -12},
             clip("right", "b", fr(8) + 1, fr(4), 70), clip("slow", "b", fr(12) + 1, fr(4) - 1, 30, speed=0.5),
             {"id": "title", "kind": "title", "track": "titles", "start": fr(1), "frames": fr(2), "text": "BRIDGE", "size": 60, "sequence": "opening"},
             # The music of the locked opening is its own event: a gain on one event for the whole cut would reach the lock, and is refused.
             {"id": "music_a", "kind": "clip", "track": "music", "source": "music", "in": "38", "start": 0, "frames": fr(4), "gain_db": -9},
             {"id": "music_b", "kind": "clip", "track": "music", "source": "music", "in": "42", "start": fr(4), "frames": fr(12)}]
    plan = {"title": "Faults", "purpose": "build", "timeline": {"rate": "30000/1001", "length": fr(16), "width": 1920, "height": 1080},
            "sources": [case.source("a", "session_a.mp4", found["session_a.mp4"]), case.source("b", "session_b.mp4", found["session_b.mp4"]), case.source("music", "music.wav", found["music.wav"])],
            "tracks": [TITLES, PICTURE, MUSIC, sound], "items": items, "gaps": [{"start": fr(8), "end": fr(8) + 1, "why": "The fault this check looks for."}],
            "sequences": [{"id": "opening", "start": 0, "end": fr(4), "role": "hook"}, {"id": "story", "start": fr(4), "end": fr(16), "role": "development"}], "inputs": {}}
    stored = case.do("edit_plan", "store", plan=plan)["id"]
    case.fresh(1920, 1080, NTSC30)
    case.apply(stored)
    policy = case.do("protect", "declare", rate="30000/1001", rules=[{"id": "opening", "mode": "locked", "origin": "user", "plan": stored, "sequence": "opening", "words": "The opening stays."}])["id"]
    case.do("protect", "bind", policy=policy)
    before = case.do("revision_compare", "capture", label="before", plan=stored)["snapshot"]
    # The export starts at 4 s: every time of the audit must come back on the timeline of the project.
    region, template = (float(fr(4) / NTSC30), float((fr(16) - fr(4)) / NTSC30)), ("AVC (H.264)", "Internet HD 1080p 29.97 fps (NVENC)")
    expect = {"duration": round(region[1], 4), "width": 1920, "height": 1080, "fps": 29.97, "allowed_black": [], "true_peak_max": -6}
    out = case.render("faults", *template, expect, blockers=("black_outside_allowed", "gap", "true_peak_above"), region=region)
    if out is None:
        return case.judge.append("the correction pass needs --render")
    hole = [row for row in out["report"]["findings"] if row["code"] == "black_outside_allowed"]
    case.check("the audit names the hole on its project frame, 8 s into the project and 4 s into the file", [row.get("timeline_frame") for row in hole] == [fr(8)], hole=hole)
    audit = out["report"]["audit"]
    wanted = {row["code"]: row["n"] for row in out["report"]["findings"] if row["code"] in ("black_outside_allowed", "gap", "true_peak_above")}
    proposed = case.do("repair", "propose", audit=audit, snapshot=before, project={"rate": "30000/1001", "width": 1920, "height": 1080}, findings=sorted(wanted.values()),
                       sound={"path": str(case.media / "music.wav")})
    rows = proposed["proposals"]
    case.check("the hole and the level each get one ready correction", sorted(row["code"] for row in rows if row["status"] == "ready") in (["gap", "true_peak_above"], ["black_outside_allowed", "true_peak_above"]), proposals=rows)
    states, applied, facts = [before], [], {"project": {"rate": "30000/1001", "width": 1920, "height": 1080}, "sound": {"path": str(case.media / "music.wav")}}
    for code in [row["code"] for row in rows if row["status"] == "ready"]:       # the second one is proposed again on the project the first one left
        fresh = case.do("repair", "propose", audit=audit, snapshot=states[-1], findings=[wanted[code]], **facts)["proposals"][0] if applied else next(row for row in rows if row["code"] == code)
        preview = case.do("repair", "preview", proposal=fresh["proposal"])
        receipt = case.do("repair", "apply", proposal=fresh["proposal"], preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], authorization=APPROVED)
        case.check(f"the {code} correction runs once", receipt["state"] == "completed", job=receipt.get("job_id"))
        applied.append((code, fresh["proposal"]))
        states.append(case.do("revision_compare", "capture", label=f"after {code}", plan=stored)["snapshot"])
    fixed = case.render("corrected", *template, expect, region=region)
    case.check("the locked opening is intact after the corrections", case.do("protect", "status")["rules"][0]["intact"] is True)
    for number, (code, proposal) in enumerate(applied):
        verdict = case.do("repair", "verify", proposal=proposal, before=states[number], after=states[number + 1], render=fixed["report"]["audit"])
        case.check(f"the {code} correction is confirmed on the new export", verdict["recommendation"] == "keep", verdict=verdict)
    speeds = [luma(out["path"], at=float((frame + Fraction(1, 2)) / NTSC30)) for frame in (fr(8) - fr(4) - 1, fr(8) - fr(4), fr(8) - fr(4) + 1)]
    closed = [luma(fixed["path"], at=float((frame + Fraction(1, 2)) / NTSC30)) for frame in (fr(8) - fr(4) - 1, fr(8) - fr(4), fr(8) - fr(4) + 1)]
    case.check("the hole is one black frame in the first file and a picture in the second", speeds[1] < 8 < min(speeds[0], speeds[2]) and min(closed) > 8, first=speeds, second=closed)
    case.judge += ["whether the held frame that closes the hole looks right"]


# ---- a transition with no overlap, a longer hole, a title past the edge, music over the voice ------------------------------------------------------

def stems(case, tracks):
    """One WAV per role: the project's own sound with every other sound event muted, then all of them back. tracks: {role: [event ids]}."""
    files = {}
    for role in tracks:
        for state in (True, False):
            for other in [ident for name, idents in tracks.items() if name != role for ident in idents]:
                now = case.vegas("get_project", summary=True)
                case.vegas("edit_event", event_id=other, mute=state, project_token=now["project_token"], expected_revision=now["revision"])
            if state:
                now, files[role] = case.vegas("get_project", summary=True), case.root / f"stem-{role}-{time.time_ns()}.wav"
                case.vegas("render", 2400, path=str(files[role]), renderer="Wave", template="48,000 Hz, 16 Bit, Stereo, PCM", project_token=now["project_token"], expected_revision=now["revision"])
    return [{"path": str(path), "role": role} for role, path in files.items()]


def finishing(case):
    """The other corrections, each from its own finding: they are proposed, forecast, run once and confirmed on a second export."""
    row = case.labels["vlog"]
    found = case.index("session_a.mp4", "session_b.mp4", row["voice"], "music.wav")
    fps, fr = Fraction(25), lambda seconds: round(Fraction(str(seconds)) * 25)
    items = [clip("one", "a", 0, fr(3), 20), clip("two", "b", fr(3), fr(3), 30, fade_in={"frames": 10, "transition": "Dissolve"}),
             clip("three", "a", fr(6) + 5, fr(4), 60), {"id": "card", "kind": "solid", "track": "picture", "start": fr(10) + 5, "frames": fr(3), "color": [0, 0, 0], "sequence": "story"},
             {"id": "title", "kind": "title", "track": "titles", "start": fr(10) + 10, "frames": fr(2), "text": "BRIDGE", "size": 60, "sequence": "story"},
             {"id": "voice", "kind": "clip", "track": "voice", "source": "voice", "in": "4/5", "start": 0, "frames": fr(10), "gain_db": -6},
             {"id": "bed", "kind": "clip", "track": "music", "source": "music", "in": "38", "start": 0, "frames": fr(13), "gain_db": -9}]
    length = fr(13) + 5
    plan = {"title": "Finishing", "purpose": "build", "timeline": {"rate": "25/1", "length": length, "width": 1920, "height": 1080},
            "sources": [case.source("a", "session_a.mp4", found["session_a.mp4"]), case.source("b", "session_b.mp4", found["session_b.mp4"]), case.source("voice", row["voice"], found[row["voice"]]),
                        case.source("music", "music.wav", found["music.wav"])],
            "tracks": [TITLES, PICTURE, {"key": "voice", "type": "audio", "order": 0, "role": "dialogue"}, {**MUSIC, "order": 1}], "items": items,
            "gaps": [{"start": fr(6), "end": fr(6) + 5, "why": "The fault this check looks for."}], "sequences": [{"id": "story", "start": 0, "end": length, "role": "development"}], "inputs": {}}
    stored = case.do("edit_plan", "store", plan=plan)["id"]
    case.fresh(1920, 1080, 25)
    case.apply(stored)
    project = case.vegas("get_project", detail=True)
    title = project["tracks"][0]["events"][0]["event_id"]
    now = case.vegas("get_project", summary=True)
    case.vegas("set_effect", event_id=title, plugin="Titles & Text", generator=True, parameters=[{"name": "Location", "point": [0.95, 0.5]}], project_token=now["project_token"], expected_revision=now["revision"])
    middle = float((fr(11) + 10 + Fraction(1, 2)) / 25)
    edges = columns(case.pictures([middle])[0], (255, 255, 255), 960, 540)
    sound = [track["events"][0]["event_id"] for track in project["tracks"] if track["type"] == "audio"]
    roles = {"speech": sound[:1], "music": sound[1:]}
    before = case.do("revision_compare", "capture", label="before", plan=stored)["snapshot"]
    template, expect = ("AVC (H.264)", "Internet HD 1080p 25 fps (NVENC)"), {"duration": length / 25, "width": 1920, "height": 1080, "fps": 25, "allowed_black": [{"start": 10.1, "end": 13.3}]}
    if case.renders:
        out = case.render("rough", *template, expect, blockers=("black_outside_allowed", "gap"), stems=stems(case, roles))
    else:           # nothing is exported: the same two sounds at the same places and levels, mixed outside VEGAS, stand in for the title and the sound
        files = {name: case.root / f"stand-in-{name}.wav" for name in ("speech", "music", "mix")}
        for name, source, start, gain, seconds in (("speech", row["voice"], 0.8, -6, 10), ("music", "music.wav", 38, -9, 13)):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(start), "-t", str(seconds), "-i", str(case.media / source), "-af", f"volume={gain}dB,apad=whole_dur={length / 25}", "-ar", "48000", "-ac", "2", str(files[name])], check=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(files["speech"]), "-i", str(files["music"]), "-filter_complex", "amix=inputs=2:normalize=0", str(files["mix"])], check=True)
        out = {"report": case.job("cutbridge_quality_check", 300, path=str(files["mix"]), workspace=str(case.ws), background=True, limit=100, stems=[{"path": str(files[name]), "role": name} for name in ("speech", "music")])["result"]}
    findings = out["report"]["findings"]
    codes = {row["code"] for row in findings}
    case.check("the audit reports the music over the voice" + (" and the missing overlap" if case.renders else ""), {"music_over_speech", *(["transition_without_overlap"] if case.renders else [])} <= codes, codes=sorted(codes))
    facts = {"project": {"rate": "25/1", "width": 1920, "height": 1080}, "sound": {"music": str(case.media / "music.wav"), "speech": [
        {"start": max(0, cue["start"] - 0.8), "end": min(10, cue["end"] - 0.8)} for cue in row["cues"] if cue["start"] - 0.8 < 10]}}
    zone = {"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.9}
    width = 2 * (0.95 - edges[0] / 960) + 0.02     # the text is centred on its Location: its left edge, in the picture, gives its whole width, with a margin for the space beside a letter
    states, applied = [before], []

    def run(name, choose, **request):
        """Propose on the state the last correction left, pick one ready proposal, forecast it, run it once."""
        reply = case.do("repair", "propose", audit=out["report"]["audit"], snapshot=states[-1], **request)
        chosen = choose(reply["proposals"])
        if chosen is None:
            stored_as = [case.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(case.ws), "id": item["proposal"]})["document"] for item in reply["proposals"]]
            return case.check(f"{name}: one ready correction", False, status=[(item["code"], item["status"], item.get("blocked_by")) for item in stored_as], not_proposed=reply["not_proposed"])
        preview = case.do("repair", "preview", proposal=chosen)
        receipt = case.do("repair", "apply", proposal=chosen, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], authorization=APPROVED)
        case.check(f"{name}: forecast, then run once", receipt["state"] == "completed", preview=preview["verdict"])
        applied.append((name, chosen))
        states.append(case.do("revision_compare", "capture", label=f"after {name}", plan=stored)["snapshot"])

    number = lambda code: [next(row["n"] for row in findings if row["code"] == code)]
    ready = lambda rows: next((row["proposal"] for row in rows if row["status"] == "ready" and row["code"] != "music_over_speech"), None)

    def extend(rows):
        """A hole of several frames is a review: the person picks one of its alternatives. Here, the later clip starts earlier."""
        document = case.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(case.ws), "id": rows[0]["proposal"]})["document"]
        case.check("a hole of five frames is offered as alternatives, never closed by itself", rows[0]["status"] == "review" and len(document["alternatives"]) == 6,
                   alternatives=[(item["option"], item["status"]) for item in document["alternatives"]])
        return next((item["proposal"] for item in document["alternatives"] if item["option"].startswith("extend the later") and item["status"] == "ready"), None)

    if case.renders:
        run("transition", ready, findings=number("transition_without_overlap"), **facts)
        run("hole", extend, findings=number("gap"), **facts)
        # One audit allows three corrections, then asks for a new export. The other two start from the audit of this one, as a person would work.
        out = case.render("halfway", *template, expect, stems=stems(case, roles))
        findings = out["report"]["findings"]
        case.check("the export halfway has neither the hole nor the missing overlap", not {row["code"] for row in findings} & {"gap", "black_outside_allowed", "transition_without_overlap"},
                   codes=sorted({row["code"] for row in findings}))
        states.append(case.do("revision_compare", "capture", label="halfway", plan=stored)["snapshot"])
        applied.append(None)                       # no correction between these two states: the stems were rendered and the mutes put back
    run("title", ready, findings=number("music_over_speech"), safe_zone=zone, titles=[{"event_id": title, "box": {"x": round(0.95 - width / 2, 4), "y": 0.45, "w": round(width, 4), "h": 0.1}}], project=facts["project"])
    run("duck", lambda rows: next((row["proposal"] for row in rows if row["status"] == "ready" and row["code"] == "music_over_speech"), None), findings=number("music_over_speech"), **facts)
    held = columns(case.pictures([middle])[0], (255, 255, 255), 960, 540)
    case.check("the title is whole and inside the safe zone", held and held[0] >= 48 and held[1] <= 912 and abs((held[1] - held[0]) / 960 - width) < 0.04, before=edges, after=held, width=round(width * 960))
    ducked = next(track["volume_envelope"] for track in case.vegas("get_project", detail=True)["tracks"] if track.get("volume_envelope"))["points"]
    case.check("the music is lower under the voice and back at its level after it", min(point["volume_db"] for point in ducked) <= -9 and abs(ducked[-1]["volume_db"]) < 0.01, points=len(ducked), lowest=min(point["volume_db"] for point in ducked))
    if not case.renders:
        return case.judge.append("the transition, the hole and the confirmation on a new export need --render")
    fixed = case.render("finished", *template, expect, stems=stems(case, roles))
    left = {row["code"] for row in fixed["report"]["findings"]}
    case.check("the second audit has none of these findings", not left & {"transition_without_overlap", "music_over_speech", "gap", "black_outside_allowed"}, codes=sorted(left))
    for index, (name, proposal) in ((index, item) for index, item in enumerate(applied) if item):
        verdict = case.do("repair", "verify", proposal=proposal, before=states[index], after=states[index + 1], render=(out if index < 2 else fixed)["report"]["audit"])
        case.check(f"{name}: confirmed on the new export", verdict["recommendation"] == "keep", verdict=verdict)


# ---- picture and sound against their planned times, on the exported file --------------------------------------------------------------------------------

def sync(case):
    """Eight flashes with a click on the same frame, placed on uneven frames: the export's sound and picture are measured against the plan."""
    if not case.renders:
        return case.judge.append("the sync measure needs --render")
    for name, fps, template in (("29.97", NTSC30, "Internet HD 1080p 29.97 fps (NVENC)"), ("59.94", 2 * NTSC30, "Internet HD 1080p 59.94 fps (NVENC)")):
        source = case.root / f"pulse-{name}.mov"
        at = Fraction(round(Fraction(1, 2) * fps)) / fps               # the flash and the click start on this frame of the source
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=0x202020:s=1920x1080:r={fps.numerator}/{fps.denominator}:d=2", "-f", "lavfi", "-i",
                        f"aevalsrc='if(between(t,{float(at):.9f},{float(at) + 0.02:.9f}),0.8*sin(2*PI*1000*(t-{float(at):.9f})),0)':s=48000:d=2", "-vf",
                        f"drawbox=c=white:t=fill:enable='between(t,{float(at) - 0.001:.6f},{float(at) + 0.09:.6f})'", "-c:v", "libx264", "-qp", "12", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(source)], check=True)
        length, items = round(12 * fps), []
        for number in range(8):
            start = number * round(Fraction(3, 2) * fps) + (number * 7) % 5
            following = (number + 1) * round(Fraction(3, 2) * fps) + ((number + 1) * 7) % 5 if number < 7 else length
            for track, suffix in (("picture", ""), ("sound", "_sound")):
                item = clip(f"p{number}{suffix}", "pulse", start, following - start, 0, group=f"g{number}")
                item.pop("sequence")
                items.append({**item, "track": track})
        clock, info = analysis.clock(source, case.bridge.media_cache()), source.stat()
        stat = {"key": "pulse", "path": str(source), "bytes": info.st_size, "modified_ns": str(info.st_mtime_ns), "duration": clock["duration"], "has_video": True, "has_audio": True,
                "rate": clock["video"]["rate"], "variable": False, "width": 1920, "height": 1080, "video_start": clock["video"]["start"], "audio_start": clock["audio"][0]["start"]}
        plan = {"title": f"Sync {name}", "purpose": "build", "timeline": {"rate": f"{fps.numerator}/{fps.denominator}", "length": length, "width": 1920, "height": 1080}, "sources": [stat],
                "tracks": [{**PICTURE, "order": 0}, {"key": "sound", "type": "audio", "order": 0, "role": "ambience"}], "items": items, "inputs": {}}
        stored = case.do("edit_plan", "store", plan=plan)["id"]
        case.fresh(1920, 1080, fps)
        case.apply(stored)
        out = case.render(f"sync-{name.replace('.', '-')}", "AVC (H.264)", template, {"duration": round(float(length / fps), 4), "width": 1920, "height": 1080, "fps": float(name), "allowed_black": []},
                          intent={"off_beat": True})
        anchors = [{"id": f"a{number}", "time": round(float(item["start"] / fps + at), 6)} for number, item in enumerate(item for item in items if item["track"] == "picture")]
        found = case.do("music_map", "measure", path=str(out["path"]), anchors=anchors, window=0.2, picture=True)
        # VEGAS 23 writes the AAC sound of its NVENC exports one AAC frame (21 ms) early: a constant delay inside the audit's 40 ms limit, told, never called drift.
        case.check(f"{name}: every flash of the export is on its frame, and the sound keeps one small delay without drift", found["matched"] == found["picture"]["matched"] == 8
                   and found["verdict"] == found["picture"]["verdict"] == "constant_delay" and abs(found["picture"]["delay_ms"]) < 1 and abs(found["delay_ms"]) <= 40,
                   sound_ms=found["delay_ms"], sound_spread_ms=found["residual_spread_ms"], picture_ms=found["picture"]["delay_ms"], agreement=found["agreement"])


# ---- three hours of play --------------------------------------------------------------------------------------------------------------------------------

def gaming_long(case):
    """A 90 s cut out of one three-hour recording: every chosen moment is checked against the known events. Minutes long: only on request."""
    long = case.labels["long"]
    parts = {session["file"]: session["events"] for session in case.labels["sessions"]}
    known = [{**event, "at": event["at"] + number * long["part_seconds"], **({"end": event["end"] + number * long["part_seconds"]} if "end" in event else {})}
             for number, name in enumerate(long["parts"]) for event in parts[name]]
    if not (case.media / long["file"]).exists():
        return case.judge.append("the three-hour recording is missing: make-editorial-fixtures.py FOLDER --hours 3")
    found = case.index(long["file"])[long["file"]]
    draft = case.do("brief", "draft", text="A 90 s highlight film out of a three-hour gaming session, for YouTube, in 16:9. Open on a strong hook.", title="Three hours", mode="autonomous")["draft"]
    brief = case.do("brief", "store", document=draft)["id"]
    case.do("brief", "seal", id=brief)
    began = time.monotonic()
    ranked = case.do("highlights", "rank", brief=brief, sources=[found], recipe="gaming@1", setup_seconds=5, payoff_seconds=9)
    case.check("three hours are ranked, and the reply says how many moments its pool left out", ranked["total"] >= 50 and "pool" in ranked, candidates=ranked["total"], pool=ranked["pool"], seconds=round(time.monotonic() - began, 1), events=len(known))
    began = time.monotonic()
    short = case.do("highlights", "shortlist", count=12)
    hits = [min(((abs(item["anchor"] - event["at"]), event["kind"]) for event in known), default=(9, "")) for item in short["picks"]]
    menus = [event for event in known if event["kind"] == "menu"]
    inside = [item for item in short["picks"] if any(event["at"] < item["anchor"] < event["end"] for event in menus)]
    case.check("the shortlist holds real events and no menu", len(hits) >= 8 and sum(near <= 0.5 for near, _ in hits) >= 0.8 * len(hits) and not inside,
               picks=len(hits), on_events=sum(near <= 0.5 for near, _ in hits), menus=len(inside), seconds=round(time.monotonic() - began, 1))
    began = time.monotonic()
    request = {"brief": brief, "seconds": 90, "rate": "30000/1001", "non_linear": True, "fill": True, "structure": [{"id": ident, "role": role, "preferred": seconds, "min": 3, "max": seconds * 1.6} for ident, role, seconds in (
        ("hook", "hook", 9), ("intro", "introduction", 11), ("rise", "development", 22), ("push", "build_up", 13), ("peak", "climax", 24), ("out", "ending", 11))]}
    arranged = case.do("story", "arrange", **request)
    case.check("a 90 s story is found in them", arranged["status"] == "solved", status=arranged["status"], moments=len(arranged.get("order", [])), unresolved=arranged.get("unresolved"), seconds=round(time.monotonic() - began, 1))
    plan = case.do("edit_plan", "store", story=case.do("story", "store", **request)["id"], title="Three hours", width=1920, height=1080)["id"]
    case.fresh(1920, 1080, NTSC30)
    case.apply(plan)
    project = case.vegas("get_project", detail=True)
    case.check("the cut of three hours is on the timeline for 90 s", abs(project["duration"] - 90) < 0.04, events=project["event_count"], furthest_source_second=max(event["offset"] for event in project["tracks"][0]["events"]))
    case.save("three-hours")
    case.render("three-hours", "AVC (H.264)", "Internet HD 1080p 29.97 fps (NVENC)", {"duration": round(project["duration"], 4), "width": 1920, "height": 1080, "fps": 29.97, "allowed_black": []})
    case.judge += ["whether the chosen moments are the best of the evening"]


SCENARIOS = {"trailer": trailer, "vertical": vertical, "vlog": vlog, "gaming": gaming, "correction": correction, "finishing": finishing, "sync": sync, "gaming_long": gaming_long}
ON_REQUEST = {"gaming_long"}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--edit-empty-project", action="store_true", required=True, help="The open VEGAS project is empty, unsaved and disposable")
    parser.add_argument("--media", type=Path, default=user_folder() / "checks" / "v150-fixtures", help="Folder made by make-editorial-fixtures.py")
    parser.add_argument("--only", choices=sorted(SCENARIOS), action="append", help="Run these scenarios only")
    parser.add_argument("--render", action="store_true", help="Export each cut and audit it. With Auto export off, press Export in the panel for each one")
    return run(SCENARIOS, parser.parse_args(), "verify-editorial")


def run(scenarios, arguments, folder):
    """Runs the scenarios on the empty project that is open, writes the record and returns the exit code."""
    bridge = Bridge()
    status = bridge.status()
    if "protection" not in ((status.get("connector") or {}).get("capabilities") or []):
        raise ToolError("This needs the 1.5.0 connector, online.")
    now = bridge.call("vegas_get_project", {"summary": True}, 45)["result"]
    if now["path"] or now["event_count"]:
        raise ToolError("The open project is not empty and unsaved. Nothing was changed.")
    root = user_folder() / "checks" / folder / time.strftime("%Y%m%dT%H%M%S")
    started, rows, judge = time.monotonic(), [], []
    for name in arguments.only or [name for name in scenarios if name not in ON_REQUEST]:
        case, began = Case(bridge, arguments.media, root, name, getattr(arguments, "render", False)), time.monotonic()
        try:
            scenarios[name](case)
        except (ToolError, KeyError, IndexError, StopIteration, TypeError) as error:
            case.check("the scenario runs to its end", False, error=f"{type(error).__name__}: {error}")
        rows += case.rows
        judge += [f"{name}: {item}" for item in case.judge]
        print(f"{name}: {time.monotonic() - began:.1f} s", flush=True)
    failed = [f"{row['scenario']}: {row['name']}" for row in rows if not row["ok"]]
    record = root / "record.json"
    record.write_text(json.dumps({"build_sha256": (status.get("connector") or {}).get("build_sha256"), "seconds": round(time.monotonic() - started, 1), "failed": failed,
                                  "not_judged": judge, "rows": rows}, indent=1, default=str), "utf-8")
    print(f"{len(rows) - len(failed)} of {len(rows)} passed, {time.monotonic() - started:.1f} s. Record: {record}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
