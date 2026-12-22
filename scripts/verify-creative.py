"""Live checks for the creative tools, with proof measured on rendered files.

Requires an empty, unsaved VEGAS project with the CutBridge extension open and
FFmpeg on PATH. The landscape and vertical sections need the rush, passed with
--rush PATH or CUTBRIDGE_RUSH: 1920x1080, 60 fps, with a static menu screen at
10-16 s. The SSIM thresholds are calibrated on that footage, so a synthetic
source needs new thresholds measured in VEGAS. A requested section that cannot
run is a failed check, never a silent skip. Rendered frames are compared with
references that FFmpeg computes from the same source, using SSIM.
Everything is written to CutBridge/checks/verify-creative-<id>/ in your profile.
"""

import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import time
import uuid
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge.bridge import Bridge, user_folder
from cutbridge.schemas import ToolError

RUSH = None  # set from --rush / CUTBRIDGE_RUSH in main()
SECTIONS = ("audio", "landscape", "vertical")
NEEDS_RUSH = ("landscape", "vertical")
bridge = Bridge()
checks = []


INDEX_ONLY_TOOLS = ("vegas_set_audio", "vegas_add_effect", "vegas_remove_effect")


def run(tool, params, timeout=300, approval_timeout=1860):
    if tool in INDEX_ONLY_TOOLS and "event_id" not in params and "expected_revision" not in params:
        # Index-only targeting needs the current revision (the server refuses it otherwise).
        params = {**params, "expected_revision": ok("vegas_get_project", {})["revision"]}
    receipt = bridge.call(tool, params)
    deadline = time.monotonic() + timeout
    approval_deadline = None
    announced_approval = False
    awaiting = False
    while time.monotonic() < (approval_deadline if awaiting else deadline):
        reply = bridge.job_status(receipt["job_id"])
        if reply["state"] in ("completed", "failed"):
            reply["job_id"] = receipt["job_id"]
            return reply
        if reply.get("connector_state") == "interrupted":
            raise ToolError(f"{tool}: connector interrupted ({reply.get('detail') or 'stopped'}); "
                            f"job_id {receipt['job_id']} has unknown effects, not replayed")
        payload = reply.get("result")
        held = reply["state"] == "running" and isinstance(payload, dict) and payload.get("awaiting_approval") is True
        if held:
            if not announced_approval:
                card = payload.get("render") if isinstance(payload.get("render"), dict) else {}
                target = card.get("file_name") or params.get("path") or tool
                tpl = f" ({card['template']})" if card.get("template") else ""
                print(f"WAITING FOR APPROVAL: {target}{tpl} - click Export in the CutBridge panel (job {receipt['job_id']}).", flush=True)
                announced_approval = True
            if not awaiting:
                awaiting = True
                approval_deadline = time.monotonic() + approval_timeout
        elif awaiting:
            awaiting = False
            deadline = time.monotonic() + timeout
            print(f"Approved; waiting for {tool} to finish...", flush=True)
        time.sleep(0.2)
    if awaiting:
        raise ToolError(f"{tool}: still awaiting approval in the CutBridge panel after {approval_timeout}s "
                        f"(job_id {receipt['job_id']}); click Export or Refuse, not replayed")
    raise ToolError(f"{tool} unresolved after {timeout}s; not replayed")


def ok(tool, params, timeout=300):
    reply = run(tool, params, timeout)
    if reply["state"] != "completed":
        raise ToolError(f"{tool} failed: {reply.get('error')}")
    return reply["result"]


def check(name, condition, evidence):
    checks.append({"check": name, "passed": bool(condition), "evidence": evidence})
    print(("PASS " if condition else "FAIL ") + name + ": " + json.dumps(evidence, ensure_ascii=False))


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def loudness(path, start=None, duration=None):
    window = (["-ss", str(start)] if start is not None else []) + (["-t", str(duration)] if duration else [])
    done = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *window, "-i", str(path), "-af", "ebur128,volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True)
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", done.stderr)[-1]), float(re.findall(r"mean_volume: (-?[\d.]+) dB", done.stderr)[-1])


def ssim(a, b):
    done = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(a), "-i", str(b), "-lavfi", "ssim", "-f", "null", "-"],
                          capture_output=True, text=True)
    return round(float(re.findall(r"All:([\d.]+)", done.stderr)[-1]), 4)


def tone(path, seconds):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(i * 2 * math.pi * 440 / 48000))) for i in range(int(48000 * seconds))))


def template(renderer, name):
    return next(r for r in ok("vegas_list_renderers", {})["renderers"] if r["name"] == renderer)["templates"].index(name) >= 0 and name


class Session:
    def __init__(self, token, scratch):
        self.g, self.token, self.scratch = {"project_token": token}, token, scratch

    def render_wav(self, name, start, duration):
        path = self.scratch / name
        ok("vegas_render", {**self.g, "path": str(path), "renderer": "Wave", "template": "Default Template", "start": start, "duration": duration})
        return path

    def render_mp4(self, name, start, duration, portrait=False):
        path = self.scratch / name
        label = "Internet HD 1080p 29.97 fps 9:16 (portrait)" if portrait else "Internet HD 1080p 29.97 fps"
        ok("vegas_render", {**self.g, "path": str(path), "renderer": "AVC (H.264)", "template": template("AVC (H.264)", label),
                            "start": start, "duration": duration})
        return path

    def grab(self, video, t, name):
        out = self.scratch / name
        ffmpeg("-ss", str(t), "-i", str(video), "-frames:v", "1", str(out))
        return out

    def reference(self, source_t, filters, name):
        out = self.scratch / name
        ffmpeg("-ss", str(source_t), "-i", str(RUSH), "-vf", filters, "-frames:v", "1", str(out))
        return out

    def clip(self, **fields):
        return ok("vegas_add_clips", {**self.g, "clips": [{"path": str(RUSH), "include_audio": False, **fields}]})["added_events"][0]


def audio_section(s):
    source = s.scratch / "tone.wav"
    tone(source, 6)
    ok("vegas_add_clips", {**s.g, "clips": [{"path": str(source), "start": 0, "duration": 6, "audio_track": 0, "name": "tone"}]})
    base_lufs, base_mean = loudness(s.render_wav("gain0.wav", 0, 6))
    track = next(t for t in ok("vegas_get_project", {"detail": True})["tracks"] if t["type"] == "audio")
    check("detail reports the default track volume", abs(track["volume"] - 1) < 1e-6 and track["volume_envelope"] is None, {"volume": track["volume"]})
    index = track["track_index"]
    receipt = ok("vegas_set_audio", {**s.g, "track_index": index, "volume_db": -6})
    check("track gain reads back from VEGAS", abs(receipt["volume_db"] + 6) < 0.01, {"volume": receipt["volume"], "volume_db": receipt["volume_db"]})
    lufs, mean = loudness(s.render_wav("gain-6.wav", 0, 6))
    check("render is about 6 dB lower after -6 dB", abs((base_mean - mean) - 6) < 0.5 and abs((base_lufs - lufs) - 6) < 0.5,
          {"mean_before": base_mean, "mean_after": mean, "lufs_before": base_lufs, "lufs_after": lufs})
    ok("vegas_set_audio", {**s.g, "track_index": index, "volume_db": 0})
    points = [{"time": 0, "volume_db": 0}, {"time": 2, "volume_db": 0}, {"time": 3, "volume_db": -20}, {"time": 6, "volume_db": -20}]
    stored = ok("vegas_set_audio", {**s.g, "track_index": index, "envelope": points})["volume_envelope"]
    check("envelope scale and points read back", abs(stored["neutral"] - 1) < 1e-6 and len(stored["points"]) == 4,
          {"min": stored["min"], "max": stored["max"], "neutral": stored["neutral"], "points": [(p["time"], p["volume_db"]) for p in stored["points"]]})
    refused = run("vegas_set_audio", {**s.g, "track_index": index, "envelope": points})
    check("existing automation is not overwritten silently", refused["state"] == "failed" and "replace_envelope" in refused["error"], refused.get("error"))
    loud = run("vegas_set_audio", {**s.g, "track_index": index, "envelope": [{"time": 0, "volume_db": 8}], "replace_envelope": True})
    check("envelope point above the VEGAS range is refused unchanged", loud["state"] == "failed" and "outside the envelope range" in loud["error"]
          and loud["result"].get("timeline_changed") is False, loud.get("error"))
    later = ok("vegas_set_audio", {**s.g, "track_index": index, "replace_envelope": True,
                                   "envelope": [{"time": 1, "volume_db": -10}, {"time": 2, "volume_db": -10}]})["volume_envelope"]["points"]
    check("a first point after 0 s leaves no ramp from 0 dB", all(abs(p["volume_db"] + 10) < 0.01 for p in later),
          [(p["time"], p["volume_db"]) for p in later])
    ok("vegas_set_audio", {**s.g, "track_index": index, "envelope": points, "replace_envelope": True})
    ramp = s.render_wav("ramp.wav", 0, 6)
    early, late = loudness(ramp, 0.2, 1.5)[1], loudness(ramp, 4, 1.5)[1]
    check("rendered envelope: late part 20 dB below early part", abs((early - late) - 20) < 1.0, {"early_mean_db": early, "late_mean_db": late})


def landscape_section(s):
    settings = ok("vegas_set_project", {**s.g, "width": 1920, "height": 1080, "fps": 29.97})
    check("set_project reads back", (settings["width"], settings["height"]) == (1920, 1080) and abs(settings["fps"] - 29.97) < 0.01, settings)
    event = s.clip(path=str(RUSH), start=10, duration=6, offset=10, video_track=0, name="menu")
    keys = [{"time": 0, "x": 0, "y": 0, "width": 1920, "height": 1080}, {"time": 4, "x": 300, "y": 170, "width": 1248, "height": 702}]
    receipt = ok("vegas_set_event_motion", {**s.g, "event_id": event["event_id"], "keyframes": keys})
    stored = receipt["motion"]["keyframes"]
    check("keyframes read back in source pixels", len(stored) == 2 and stored[1]["top_left"] == [300, 170] and stored[1]["bottom_right"] == [1548, 872],
          {"source": receipt["source_size"], "keyframes": [(k["time"], k["top_left"], k["bottom_right"]) for k in stored]})
    refused = run("vegas_set_event_motion", {**s.g, "event_id": event["event_id"], "keyframes": keys[:1]})
    check("existing pan/crop is not replaced silently", refused["state"] == "failed" and "replace" in refused["error"], refused.get("error"))
    video = s.render_mp4("zoom.mp4", 10, 6)

    def rect(f):  # linear interpolation from the full frame to (300, 170, 1248, 702)
        return round(300 * f), round(170 * f), round(1920 - 672 * f), round(1080 - 378 * f)
    # The menu's 3D background moves, so absolute SSIM is capped; the evidence is which rectangle fits best.
    for rel, fractions, expected in ((2.0, (0.4, 0.5, 0.6), 0.5), (4.8, (0.8, 0.9, 1.0), 1.0)):
        got = s.grab(video, rel, f"zoom-{rel}.png")
        scores = {}
        for f in fractions:
            x, y, w, h = rect(f)
            scores[f] = ssim(got, s.reference(10 + rel, f"crop={w}:{h}:{x}:{y},scale=1920:1080:flags=lanczos", f"zoom-{rel}-f{f}.png"))
        check(f"rendered zoom at {rel}s is best matched by the linear rectangle f={expected}", max(scores, key=scores.get) == expected,
              {str(k): v for k, v in scores.items()})
    # Speed: half speed from source 96 s; 2 s into the event the source is at 97 s.
    clip = s.clip(path=str(RUSH), start=20, duration=4, offset=96, video_track=1, name="slow")
    speed = ok("vegas_set_event_speed", {**s.g, "event_id": clip["event_id"], "rate": 0.5})
    check("speed keeps start, length and source offset", abs(speed["rate"] - 0.5) < 1e-6 and abs(speed["duration"] - 4) < 0.01
          and abs(speed["start"] - 20) < 0.01 and abs(speed["source_offset"] - 96) < 0.01,
          {k: speed[k] for k in ("rate", "previous_rate", "start", "duration", "source_offset", "source_seconds_used")})
    video = s.render_mp4("speed.mp4", 20, 4)
    got = s.grab(video, 2.0, "speed-2.png")
    candidates = {"97 s (correct)": 97, "98 s (rate ignored)": 98, "49 s (offset scaled)": 49}
    scores = {label: ssim(got, s.reference(t, "scale=1920:1080", f"speed-{t}.png")) for label, t in candidates.items()}
    check("half speed renders source 97 s at 2 s into the event", max(scores, key=scores.get) == "97 s (correct)" and scores["97 s (correct)"] > 0.9, scores)
    alpha_overlay(s)
    return event


def alpha_overlay(s):
    """Can VEGAS composite an FFmpeg overlay with alpha? Red box on the left, transparent elsewhere.

    ProRes 4444 is the only alpha format VEGAS 23 opened here; PNG-in-MOV, QuickTime Animation
    and VP9 alpha failed with E_FAIL and a modal "error opening the media file" dialog.
    """
    overlay = s.scratch / "overlay-prores4444.mov"
    ffmpeg("-f", "lavfi", "-i", "color=c=black@0.0:s=1920x1080:r=30:d=4,format=rgba,drawbox=x=100:y=100:w=400:h=200:color=red@1:t=fill",
           "-c:v", "prores_ks", "-profile:v", "4", "-pix_fmt", "yuva444p10le", str(overlay))
    probe = ok("vegas_probe_media", {"paths": [str(overlay)]})["media"][0]
    s.clip(path=str(RUSH), start=60, duration=4, offset=150, video_track=4, name="under overlay")
    added = ok("vegas_add_clips", {**s.g, "clips": [{"path": str(overlay), "start": 60, "duration": 4, "video_track": 3,
                                                    "include_audio": False, "alpha": "straight", "name": "alpha overlay"}]})
    probe["alpha_after_add"] = added["added_events"][0].get("alpha")
    got = s.grab(s.render_mp4("alpha.mp4", 60, 4), 2.0, "alpha-2.png")
    inside = subprocess.run(["ffmpeg", "-v", "error", "-i", str(got), "-vf", "crop=300:100:150:150,scale=1:1:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                            capture_output=True, check=True).stdout
    region = "crop=1000:600:800:400"  # well away from the box: must show the clip underneath
    ffmpeg("-i", str(got), "-vf", region, str(s.scratch / "alpha-2-out.png"))
    outside = ssim(s.scratch / "alpha-2-out.png", s.reference(152, f"scale=1920:1080,{region}", "alpha-under.png"))
    # Red stays dominant; the exact tint is measured, not asserted: straight alpha rendered (255, 67, 38)
    # where the same file without alpha rendered (254, 23, 1).
    check("FFmpeg ProRes 4444 overlay composites with its alpha in VEGAS",
          inside[0] > 200 and inside[0] > 2.5 * max(inside[1], inside[2]) and outside > 0.9,
          {"probe": {k: probe.get(k) for k in ("has_video", "width", "height", "duration", "alpha", "alpha_after_add")},
           "box_rgb": list(inside), "ssim_outside_box": outside})


def vertical_section(s):
    settings = ok("vegas_set_project", {**s.g, "width": 1080, "height": 1920})
    check("vertical project settings read back", (settings["width"], settings["height"]) == (1080, 1920), settings)
    cases = {
        "default": (30, None),
        "crop-9x16": (40, [{"time": 0, "x": 656, "y": 0, "width": 608, "height": 1080}]),
        "letterbox": (50, [{"time": 0, "x": 0, "y": -1166.667, "width": 1920, "height": 3413.333}]),
    }
    expected = {
        "crop-9x16": "crop=608:1080:656:0,scale=1080:1920:flags=lanczos",
        "letterbox": "scale=1080:608:flags=lanczos,pad=1080:1920:0:656:black",
        "stretch": "scale=1080:1920:flags=lanczos",
        "fit-letterbox": "scale=1080:608:flags=lanczos,pad=1080:1920:0:656:black",
        "cover-center": "scale=3413:1920:flags=lanczos,crop=1080:1920",
    }
    for name, (start, keys) in cases.items():
        event = s.clip(path=str(RUSH), start=start, duration=4, offset=10, video_track=2, name=name)
        if keys:
            ok("vegas_set_event_motion", {**s.g, "event_id": event["event_id"], "keyframes": keys})
        video = s.render_mp4(f"{name}.mp4", start, 4, portrait=True)
        got = s.grab(video, 1.0, f"{name}.png")
        candidates = [name] if keys else ["stretch", "fit-letterbox", "cover-center"]
        scores = {c: ssim(got, s.reference(11, expected[c], f"{name}-{c}.png")) for c in candidates}
        best = max(scores, key=scores.get)
        if keys:
            check(f"vertical render '{name}' matches the requested rectangle", scores[name] > 0.85, scores)
        else:
            check("vertical default placement identified", scores[best] > 0.85, {"best": best, "scores": scores})


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sections", default=",".join(SECTIONS), help="comma-separated subset of: " + ", ".join(SECTIONS))
    parser.add_argument("--rush", metavar="PATH", default=os.environ.get("CUTBRIDGE_RUSH"),
                        help="rush video for the landscape and vertical sections (or set CUTBRIDGE_RUSH)")
    parser.add_argument("--save", action="store_true",
                        help="save the test project; VEGAS then reopens it at startup if it reopens the last project")
    arguments = parser.parse_args()
    global RUSH
    wanted = [name.strip() for name in arguments.sections.split(",") if name.strip()]
    unknown = [name for name in wanted if name not in SECTIONS]
    if unknown or not wanted:
        raise SystemExit(f"Unknown or empty --sections {unknown or wanted}; choose from {', '.join(SECTIONS)}.")
    if not shutil.which("ffmpeg"):
        raise SystemExit("FFmpeg is required on PATH.")
    RUSH = Path(arguments.rush) if arguments.rush else None
    deadline = time.monotonic() + 10
    while (status := bridge.status())["state"] == "busy" and time.monotonic() < deadline:
        time.sleep(0.5)
    if status["state"] != "ready":
        raise ToolError(f"Connector state is {status['state']}; open the CutBridge extension first")
    if status.get("export_mode") == "approval":
        print("NOTE: export_mode is approval; each render will wait for Export in the CutBridge panel.", flush=True)
    project = ok("vegas_get_project", {})
    if project["event_count"] or project["path"]:
        raise ToolError("Open an empty, unsaved project first (File > New). Existing work was not changed.")
    scratch = user_folder() / "checks" / ("verify-creative-" + uuid.uuid4().hex[:8])
    scratch.mkdir(parents=True)
    s = Session(project["project_token"], scratch)
    functions = {"audio": audio_section, "landscape": landscape_section, "vertical": vertical_section}
    ran, skipped = [], [name for name in SECTIONS if name not in wanted]
    for name in wanted:
        if name in NEEDS_RUSH and not (RUSH and RUSH.is_file()):
            check(f"{name} source available", False, f"--rush {RUSH} is missing or not a file" if RUSH else "pass --rush PATH or set CUTBRIDGE_RUSH")
            continue
        ran.append(name)
        try:
            functions[name](s)
        except ToolError as error:  # keep going: later sections need the project, not this section's result
            check(f"{name} section completed", False, str(error))
    if arguments.save:
        ok("vegas_save_project", {**s.g, "path": str(scratch / "verify-creative.veg")})
    (scratch / "report.json").write_text(json.dumps({"artifacts": str(scratch), "checks": checks}, indent=2, ensure_ascii=False), encoding="utf-8")
    for name in skipped:
        print(f"SKIPPED: {name} section (not requested by --sections)")
    partial = f" (PARTIAL: only {', '.join(ran)} ran)" if skipped or len(ran) < len(SECTIONS) else ""
    passed = sum(c["passed"] for c in checks)
    print(f"artifacts={scratch}\n{passed}/{len(checks)} checks passed{partial}")
    if not all(c["passed"] for c in checks):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (ToolError, OSError, KeyError, ValueError, StopIteration, subprocess.CalledProcessError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1)
