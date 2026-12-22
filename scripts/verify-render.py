"""Live checks for connector 0.5.0: render warnings, render cancellation, partial-output cleanup,
error values, status versions and cutbridge_check_render.

Requires an empty, unsaved VEGAS project with the CutBridge extension open, and FFmpeg on PATH.
Generated media and renders go to CutBridge/checks/verify-render-<id>/ in your profile. Nothing is saved over a project.
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge.bridge import EXPECTED_CONNECTOR, Bridge, user_folder
from cutbridge.schemas import ToolError

bridge = Bridge()
checks = []


def run(tool, params, timeout=300, during=None, approval_timeout=1860):
    """Submit one job and wait for its terminal reply; `during(job_id, reply)` runs on each poll."""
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
        if during:
            during(receipt["job_id"], reply)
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
    print(("PASS " if condition else "FAIL ") + name + ": " + json.dumps(evidence, ensure_ascii=False), flush=True)


def main():
    if not shutil.which("ffmpeg"):
        raise SystemExit("FFmpeg is required on PATH.")
    status = bridge.status()
    check("status reports matching versions and current server code",
          status["state"] == "ready" and "version_mismatch" not in status and status["server"]["restart_needed"] is False,
          {"state": status["state"], "connector": (status.get("connector") or {}).get("version"), "expected": EXPECTED_CONNECTOR,
           "server": status["server"]})
    if status.get("export_mode") == "approval":
        print("NOTE: export_mode is approval; each render will wait for Export in the CutBridge panel.", flush=True)
    project = ok("vegas_get_project", {})
    names = {event["name"] for track in project["tracks"] for event in track["events"]}
    if project["path"] or (project["event_count"] and names != {"verify"}):
        raise SystemExit("Open an empty, unsaved project first (File > New). Nothing was changed.")
    folder = user_folder() / "checks" / f"verify-render-{uuid.uuid4().hex[:8]}"
    folder.mkdir(parents=True)
    source = folder / "source-60fps.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=60:d=60", "-f", "lavfi", "-i", "sine=f=440:d=60",
                    "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest", str(source)], check=True)
    token = {"project_token": project["project_token"]}
    if not project["event_count"]:
        ok("vegas_add_clips", {**token, "clips": [{"path": str(source), "start": 0, "duration": 60, "name": "verify"}]})
    video_id = next(event["event_id"] for track in ok("vegas_get_project", {})["tracks"] for event in track["events"] if event["path"] and event["path"].endswith(".mp4"))
    fps = ok("vegas_get_project", {})["video"]["fps"]

    # 1. A value-bearing refusal.
    refused = run("vegas_set_event_motion", {**token, "event_id": video_id, "keyframes": [
        {"time": 0, "x": 0, "y": 0, "width": 1920, "height": 1080}, {"time": 61, "x": 0, "y": 0, "width": 960, "height": 540}]})
    check("refusal carries the numbers", refused["state"] == "failed" and "61 s is beyond the event duration (60 s)" in (refused.get("error") or ""),
          refused.get("error"))

    # 2. Frame-rate warning on a short region render, then cutbridge_check_render on it.
    template = "Internet HD 1080p 29.97 fps"
    short = folder / "short-2997.mp4"
    receipt = ok("vegas_render", {**token, "path": str(short), "renderer": "AVC (H.264)", "template": template, "start": 0, "duration": 2})
    check("render receipt reports the template and a 60 fps source warning",
          receipt.get("template", {}).get("fps") and any("60" in warning for warning in receipt.get("warnings", [])),
          {"project_fps": fps, "template": receipt.get("template"), "warnings": receipt.get("warnings")})
    measured = bridge.call("cutbridge_check_render", {"path": str(short)})
    # A region render right after adding clips has come out all black before (see docs/verification.md); the point of
    # the check is that the tool reports it instead of hiding it, so a black result is recorded, not failed.
    check("check_render measures the render and reports black", abs(measured["container_duration"] - 2) < 0.1
          and isinstance(measured["black_seconds"], float | int) and "integrated_lufs" in measured,
          {key: measured[key] for key in ("container_duration", "decoded_seconds", "fps", "black_seconds", "integrated_lufs", "true_peak_dbfs", "ok")})

    # 3. Cancel a full render once it reports progress; the partial file it created must be removed.
    full = folder / "full-cancelled.mp4"
    state = {"requested": None, "seen": []}

    def cancel_when_running(job_id, reply):
        percent = bridge.status().get("render_percent")
        state["seen"].append(percent)
        if state["requested"] is None and reply["state"] == "running" and percent is not None and percent >= 1:
            state["requested"] = bridge.call("vegas_cancel_render", {"job_id": job_id})["state"]
            state["at_percent"] = percent

    final = run("vegas_render", {**token, "path": str(full), "renderer": "AVC (H.264)", "template": "Internet UHD 2160p 59.94 fps",
                                 "start": 0, "duration": 60}, timeout=900, during=cancel_when_running)
    check("cancel stops the render and removes its partial file",
          state["requested"] == "cancel_requested" and final["state"] == "failed" and "cancelled" in (final.get("error") or "")
          and not full.exists(),
          {"requested": state["requested"], "at_percent": state.get("at_percent"), "state": final["state"], "error": final.get("error"), "file_left": full.exists(),
           "progress_seen": [value for value in state["seen"] if value is not None][-5:]})
    leftover = list((bridge.home / "cancel").glob("*"))
    check("cancel signal cleared after the job", not leftover, [str(path) for path in leftover])

    passed = sum(item["passed"] for item in checks)
    (folder / "results.json").write_text(json.dumps(checks, indent=2), "utf-8")
    print(f"{passed}/{len(checks)} checks passed. Results: {folder / 'results.json'}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
