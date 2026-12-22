"""Live checks for stable targets, guards, undo, paging and region render.

Requires an empty, unsaved VEGAS project with the CutBridge extension open and
FFmpeg on PATH (it generates the video for the long render; a missing FFmpeg is a
failed check unless --skip-long-render says so).
Generated media and the saved test project go to CutBridge/checks/verify-<id>/ in your profile.
Run with --stale-token TOKEN after opening another project to check invalidation.
"""

import argparse
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge.bridge import Bridge, user_folder
from cutbridge.schemas import ToolError

bridge = Bridge()
checks = []


def run(tool, params, timeout=180, approval_timeout=1860):
    """Submit one job and wait for its terminal reply; failures are returned, not raised."""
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


def ok(tool, params, timeout=180):
    reply = run(tool, params, timeout)
    if reply["state"] != "completed":
        raise ToolError(f"{tool} failed: {reply.get('error')}")
    return reply["result"], reply["job_id"]


def check(name, condition, evidence):
    checks.append({"check": name, "passed": bool(condition), "evidence": evidence})
    print(("PASS " if condition else "FAIL ") + name + ": " + json.dumps(evidence, ensure_ascii=False))


def all_events(**filters):
    """Follow next_offset to the end; the revision must not move between pages."""
    events, offset, revision, pages = [], 0, None, 0
    while offset is not None:
        params = {**filters, "offset": offset, "limit": 500}
        if revision:
            params["expected_revision"] = revision
        page, _ = ok("vegas_get_project", params)
        revision = page["revision"]
        pages += 1
        events += [event for track in page["tracks"] for event in track["events"]]
        offset = page["next_offset"]
    return events, page, pages


def tone(path, seconds):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(i * 2 * math.pi * 440 / 48000)))
                                    for i in range(int(48000 * seconds))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stale-token", help="project_token recorded before opening another project")
    parser.add_argument("--save", action="store_true", help="save the test project into work/")
    parser.add_argument("--skip-long-render", action="store_true", help="do not run the 40 s render section (reported as SKIPPED)")
    arguments = parser.parse_args()
    deadline = time.monotonic() + 10
    while (status := bridge.status())["state"] == "busy" and time.monotonic() < deadline:
        time.sleep(0.5)  # the heartbeat is rewritten just after the previous reply
    if status["state"] != "ready":
        raise ToolError(f"Connector state is {status['state']}; open the CutBridge extension first")
    if not arguments.stale_token and status.get("export_mode") == "approval":
        print("NOTE: export_mode is approval; each render will wait for Export in the CutBridge panel.", flush=True)
    if arguments.stale_token:
        stale = run("vegas_get_project", {"project_token": arguments.stale_token})
        check("old project_token refused after project change", stale["state"] == "failed" and "project changed" in stale["error"].lower(), stale.get("error"))
        return
    project, _ = ok("vegas_get_project", {})
    if project["event_count"] or project["path"]:
        raise ToolError("Open an empty, unsaved project first. Existing work was not changed.")
    token = project["project_token"]
    scratch = user_folder() / "checks" / ("verify-" + uuid.uuid4().hex[:8])
    scratch.mkdir(parents=True)
    audio = scratch / "tone.wav"
    tone(audio, 10)
    video = scratch / "bars.mp4"
    ffmpeg = shutil.which("ffmpeg")
    long_render = not arguments.skip_long_render
    if long_render and not ffmpeg:
        check("long render source available (ffmpeg on PATH)", False, "install FFmpeg or pass --skip-long-render")
        long_render = False
    if long_render:
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=40",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True)
    g = {"project_token": token}

    # 1. Stable targeting across an insertion before the target.
    added, _ = ok("vegas_add_clips", {**g, "clips": [{"path": str(audio), "start": 5, "duration": 1, "audio_track": 0, "name": "target"}]})
    target = added["added_events"][0]
    check("receipt carries event_id and revision", "event_id" in target and len(added["revision"]) == 16, target)
    ok("vegas_add_clips", {**g, "clips": [{"path": str(audio), "start": 1, "duration": 1, "audio_track": 0, "name": "inserted before"}]})
    events, page, _ = all_events()
    moved = next(event for event in events if event["event_id"] == target["event_id"])
    check("insertion shifts the index but not the id", moved["event_index"] != target["event_index"], {"before": target["event_index"], "after": moved["event_index"]})
    stale_index = run("vegas_edit_event", {**g, "event_id": target["event_id"], "track_index": target["track_index"],
                                          "event_index": target["event_index"], "mute": True})
    check("stale index with id is refused", stale_index["state"] == "failed" and "no longer designate" in stale_index["error"], stale_index.get("error"))
    edited, _ = ok("vegas_edit_event", {**g, "event_id": target["event_id"], "mute": True, "expected_revision": page["revision"]})
    events, page, _ = all_events()
    muted = {event["name"]: event["mute"] for event in events}
    check("edit by id reaches the intended event only", muted == {"target": True, "inserted before": False}, muted)

    # 2. Expected revision and project token guards.
    stale_revision = run("vegas_edit_event", {**g, "event_id": target["event_id"], "mute": False, "expected_revision": "0" * 16})
    after, _ = ok("vegas_get_project", {})
    check("stale expected_revision refused without change", stale_revision["state"] == "failed" and after["revision"] == page["revision"], stale_revision.get("error"))
    wrong_token = run("vegas_delete_event", {"event_id": target["event_id"], "project_token": "f" * 32})
    check("foreign project_token refused", wrong_token["state"] == "failed" and "project changed" in wrong_token["error"].lower(), wrong_token.get("error"))

    # 3. Delete by id, refuse the vanished id, then explicit undo.
    before_delete = after["revision"]
    deleted, delete_job = ok("vegas_delete_event", {**g, "event_id": target["event_id"]})
    gone = run("vegas_edit_event", {**g, "event_id": target["event_id"], "mute": False})
    check("deleted id is refused, not redirected", gone["state"] == "failed" and "no longer exists" in gone["error"], gone.get("error"))
    undone, _ = ok("vegas_undo_last", {"job_id": delete_job, **g})
    events, page, _ = all_events()
    check("undo_last restores the prior revision", page["revision"] == before_delete == undone["expected_revision"],
          {"restored": undone["restored"], "names": sorted(e["name"] for e in events), "ids_after_undo": [e["event_id"] for e in events]})
    again = run("vegas_undo_last", {"job_id": delete_job, **g})
    check("undo_last cannot run twice", again["state"] == "failed", again.get("error"))

    # 4. Split returns a distinct right id; ids are unique.
    restored = next(event for event in events if event["name"] == "target")
    split, _ = ok("vegas_split_event", {**g, "event_id": restored["event_id"], "position": 5.5})
    check("split reports distinct left/right ids", split["event_id"] != split["right_event_id"], split)

    # 5. Paging over more than 500 events without loss.
    for batch in range(3):
        ok("vegas_add_clips", {**g, "clips": [{"path": str(audio), "start": 20 + (batch * 256 + i) * 0.04, "duration": 0.03,
                                              "offset": 0, "audio_track": 1, "name": f"p{batch * 256 + i}"} for i in range(256)]})
    events, page, pages = all_events()
    ids = [event["event_id"] for event in events]
    check("all events reachable through pages", len(events) == page["event_count"] and pages >= 2, {"events": len(events), "event_count": page["event_count"], "pages": pages})
    check("event ids unique across tracks", len(set(ids)) == len(ids), {"unique": len(set(ids)), "total": len(ids)})
    window, window_page, _ = all_events(track_indices=[1], start=20, end=21)
    expected = sum(1 for e in events if e["track_index"] == 1 and e["start"] < 21 and e["start"] + e["duration"] > 20)
    check("track and time filters are exact", len(window) == expected == window_page["matched_events"], {"returned": len(window), "expected": expected})

    # 6. Region render length and observable state during a longer render.
    renderers, _ = ok("vegas_list_renderers", {})
    wav = next(r for r in renderers["renderers"] if r["name"] == "Wave")
    region = scratch / "region.wav"
    rendered, _ = ok("vegas_render", {**g, "path": str(region), "renderer": "Wave", "template": wav["templates"][0], "start": 4, "duration": 2})
    with wave.open(str(region)) as output:
        seconds = output.getnframes() / output.getframerate()
    check("region render has the requested duration", abs(seconds - 2) < 0.05, {"seconds": round(seconds, 4), "receipt": rendered})
    if long_render:
        ok("vegas_add_clips", {**g, "clips": [{"path": str(video), "start": 100, "duration": 40, "video_track": 0, "include_audio": False}]})
        seen, stop = [], threading.Event()

        def watch():
            while not stop.is_set():
                state = bridge.status()
                seen.append((state["state"], state.get("render_percent"), state.get("heartbeat_age_seconds")))
                time.sleep(0.5)
        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            mp4 = scratch / "long.mp4"
            ok("vegas_render", {**g, "path": str(mp4), "renderer": "AVC (H.264)", "template": "Internet HD 1080p 29.97 fps",
                                "start": 100, "duration": 40}, timeout=600)
        finally:
            stop.set()
            watcher.join()
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                               capture_output=True, text=True, check=True)
        states = sorted({entry[0] for entry in seen})
        check("long render keeps an explicit state", "rendering" in states and "uncertain" not in states and "disconnected" not in states,
              {"states": states, "samples": len(seen), "max_heartbeat_age": max((entry[2] or 0) for entry in seen),
               "last_percent": next((entry[1] for entry in reversed(seen) if entry[1] is not None), None)})
        check("long region render duration", abs(float(probe.stdout) - 40) < 0.2, {"seconds": float(probe.stdout)})
    if arguments.save:  # a saved test project becomes the one VEGAS may reopen at startup
        ok("vegas_save_project", {**g, "path": str(scratch / "verify-targets.veg")})
    report = {"project_token": token, "artifacts": str(scratch), "checks": checks}
    (scratch / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if not long_render:
        print("SKIPPED: long render section (" + ("--skip-long-render" if arguments.skip_long_render else "ffmpeg not on PATH") + ")")
    partial = "" if long_render else " (PARTIAL: long render section did not run)"
    print(f"project_token={token}\nartifacts={scratch}\n{sum(c['passed'] for c in checks)}/{len(checks)} checks passed{partial}")
    if not all(c["passed"] for c in checks):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (ToolError, OSError, KeyError, ValueError, StopIteration, subprocess.CalledProcessError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1)
