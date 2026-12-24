"""Try to break protected sequences in VEGAS: every refusal must come before any change.

Requires a CutBridge 1.5.0 connector, an empty unsaved VEGAS project (--edit-empty-project says you accept that it is replaced) and FFmpeg.
The script builds a disposable timeline, protects parts of it through the connector's own mailbox actions, then sends edits that must
pass and edits that must be refused, directly and in batches, and compares the whole timeline (events, tracks, envelopes, markers,
effects, revision) before and after each refusal. It saves one project in its own folder to check what a reopen does. The JSON record
goes to CutBridge/checks/verify-protection/ in your profile.

Exceptions used here are synthetic, for this disposable project only. Nothing stands for a person's approval of a real edit.
"""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge.bridge import user_folder
from cutbridge.schemas import ToolError

_spec = importlib.util.spec_from_file_location("verify_preview", Path(__file__).with_name("verify-preview.py"))
preview = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preview)
guards = preview.guards


def steps_sha256(steps):
    """The canonical form the connector hashes, from the Python side's own implementation."""
    from cutbridge.protection import steps_sha256 as canonical
    return canonical(steps)


class Session:
    def __init__(self, folder):
        self.live, self.rows, self.folder = preview.Live(), [], folder

    def raw(self, action, params, wait=45):
        """One mailbox action as the bridge queues it, waited for."""
        receipt = self.live.bridge.submit(action, params, 5)
        reply = self.live.bridge.wait(receipt["job_id"], wait, 0.05)
        if reply["state"] not in ("completed", "failed"):
            raise ToolError(f"{action} ended as {reply['state']}; job {receipt['job_id']} is not replayed")
        return reply

    def bind(self, rules, **extra):
        project = self.live.read()
        reply = self.raw("bind_protection", {**guards(project), "generation": hashlib.sha256(json.dumps([rules, extra, time.time()]).encode()).hexdigest()[:16],
                                             "workspace": "liveprotection", "rules": rules, "exceptions": extra.pop("exceptions", []), "replace": True, **extra})
        if reply["state"] != "completed":
            raise ToolError(f"bind_protection failed: {reply.get('error')}")
        return reply["result"]

    def row(self, name, ok, detail):
        self.rows.append({"name": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + ": " + json.dumps(detail)[:200], flush=True)

    def refused(self, name, tool, arguments, guard=True, extra=None):
        """The edit must fail before any change, and say which rule stopped it."""
        before = self.live.read()
        action = tool.removeprefix("vegas_")
        params = {**arguments, **(guards(before) if guard else {}), **(extra or {})}
        reply = self.raw(action, params)
        after = self.live.read()
        told = (reply.get("result") or {}).get("protection")
        same = before == {**after, "project_token": before["project_token"]}
        self.row(name, reply["state"] == "failed" and same and told, {"error": reply.get("error"), "protection": told, "timeline_unchanged": same})
        return reply

    def allowed(self, name, tool, arguments, extra=None):
        before = self.live.read()
        reply = self.raw(tool.removeprefix("vegas_"), {**arguments, **guards(before), **(extra or {})})
        after = self.live.read()
        self.row(name, reply["state"] == "completed" and after["revision"] != before["revision"], {"state": reply["state"], "error": reply.get("error")})
        return reply


def step(action, **params):
    return {"action": action, "params": params}


def timeline(session, media):
    """V0: a 0-4, b 4-8, a 8-12, b 12-16 with their sound; music under all; a title over 9-11; an effect on the second clip."""
    live = session.live
    live.fresh(30)
    clips = [{"path": media["a" if n % 2 == 0 else "b"], "start": 4 * n, "duration": 4, "offset": 1} for n in range(4)]
    live.ok("vegas_add_clips", {"clips": clips, **guards(live.read())})
    live.ok("vegas_add_clips", {"clips": [{"path": media["music"], "start": 0, "duration": 16, "audio_track": 1}], **guards(live.read())})
    live.ok("vegas_add_generated", {"kind": "text", "start": 9, "duration": 2, "text": "Kept", "insert_at": 0, **guards(live.read())})
    project = live.read()
    video = [event["event_id"] for event in project["tracks"][1]["events"]]
    sound = [event["event_id"] for event in project["tracks"][2]["events"]]
    return {"video": video, "sound": sound, "title": project["tracks"][0]["events"][0]["event_id"], "sound_track": 2, "music_track": 3}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--edit-empty-project", action="store_true", required=True, help="The open VEGAS project is empty, unsaved and disposable")
    parser.parse_args()
    folder = user_folder() / "checks" / "verify-protection"
    media = preview.make_media(folder / "media")
    session = Session(folder)
    live, started = session.live, time.monotonic()
    status = live.bridge.status()
    if "protection" not in ((status.get("connector") or {}).get("capabilities") or []):
        raise ToolError("This connector does not enforce protection. Install the 1.5.0 connector.")
    ids = timeline(session, media)
    v, a = ids["video"], ids["sound"]
    span = {"start": 8, "end": 12}

    # locked, 8 to 12 s: everything that reaches it is refused, directly or not.
    session.bind([{"id": "climax", "mode": "locked", **span}])
    session.refused("delete the protected clip", "vegas_delete_event", {"event_id": v[2]})
    session.refused("move the protected clip", "vegas_edit_event", {"event_id": v[2], "start": 8.5})
    session.refused("move its sound, the grouped partner", "vegas_edit_event", {"event_id": a[2], "start": 8.5})
    session.refused("ripple one second in, before it", "vegas_ripple", {"start": 4, "delta": 1, "track_indices": [0, 1, 2]})
    session.refused("gain of the track that feeds it", "vegas_set_audio", {"track_index": ids["music_track"], "volume_db": -6})
    session.refused("envelope of the track that feeds it", "vegas_set_audio", {"track_index": ids["music_track"], "envelope": [{"time": 0, "volume_db": 0}, {"time": 10, "volume_db": -12}]})
    session.refused("an effect on it", "vegas_add_effect", {"event_id": v[2], "plugin": "Brightness and Contrast"})
    session.refused("an effect on its whole track", "vegas_add_effect", {"track_index": 1, "plugin": "Brightness and Contrast"})
    session.refused("an effect on a new adjustment track above it", "vegas_batch", {"steps": [step("add_adjustment_track", name="Grade", index=0),
                                                                                              step("add_effect", track_index=0, plugin="Brightness and Contrast")]})
    session.refused("its speed", "vegas_set_event_speed", {"event_id": v[2], "rate": 0.5, "include_group": True})
    session.refused("a crossfade that crosses its first cut", "vegas_edit_event", {"event_id": v[1], "duration": 4.5})
    session.refused("a fade written on it", "vegas_edit_event", {"event_id": v[2], "fade_in": 0.5})
    session.refused("another file under it", "vegas_replace_media", {"items": [{"event_id": v[2], "path": media["b"]}]})
    session.refused("its crop", "vegas_set_event_motion", {"event_id": v[2], "keyframes": [{"time": 0, "x": 0, "y": 0, "width": 960, "height": 540}]})
    session.refused("the text of the title over it", "vegas_set_effect", {"event_id": ids["title"], "plugin": "Titles & Text", "generator": True, "text": "Changed"})
    session.refused("a new layer over it", "vegas_add_generated", {"kind": "solid", "start": 11, "duration": 3, "video_track": 0})
    session.refused("the size of the project", "vegas_set_project", {"width": 1280, "height": 720})
    session.refused("a request without guards, as an old client sends it", "vegas_delete_event", {"event_id": v[2]}, guard=False)
    before = live.read()
    reply = session.raw("delete_event", {"event_id": v[2], "project_token": before["project_token"], "expected_revision": "0" * 16})
    session.row("a request on an old revision", reply["state"] == "failed" and "expected_revision" in reply["error"] and live.read() == before, {"error": reply["error"]})
    many = [step("edit_event", event_id=v[0], fade_in=0.01 + n / 1000) for n in range(63)] + [step("delete_event", event_id=v[2])]
    session.refused("the last of 64 steps touches it", "vegas_batch", {"steps": many})
    session.allowed("an edit elsewhere", "vegas_edit_event", {"event_id": v[0], "fade_in": 0.5})
    session.allowed("two edits elsewhere in one batch", "vegas_batch", {"steps": [step("edit_event", event_id=v[0], fade_in=0.25), step("edit_event", event_id=v[3], fade_out=0.5)]})

    # The forecast says it too, and changes nothing.
    project = live.read()
    told = session.raw("preview_batch", {"steps": [step("ripple", start=4, delta=1, track_indices=[0, 1, 2])], **guards(project), "media": [], "preview_id": "0" * 32})
    policy = (told.get("result") or {}).get("policy") or {}
    session.row("a forecast names the rule", told["state"] == "completed" and policy.get("eligible") is False and policy["violations"][0]["rule"] == "climax" and live.read() == project, policy)

    # Each mode lets through what it does not protect.
    session.bind([{"id": "cuts", "mode": "timing_locked", **span}])
    session.allowed("timing lock: a colour effect passes", "vegas_add_effect", {"event_id": v[2], "plugin": "Brightness and Contrast"})
    session.refused("timing lock: a longer crossfade over the cut is refused", "vegas_edit_event", {"event_id": v[1], "duration": 4.5})
    session.bind([{"id": "look", "mode": "visual_locked", **span}])
    session.allowed("visual lock: the gain of the music passes", "vegas_set_audio", {"track_index": ids["music_track"], "volume_db": -3})
    session.refused("visual lock: an effect on a new adjustment track above it is refused", "vegas_batch",
                    {"steps": [step("add_adjustment_track", name="Grade", index=0), step("add_effect", track_index=0, plugin="Brightness and Contrast")]})
    session.refused("visual lock: moving a layer into the range is refused", "vegas_edit_event", {"event_id": ids["title"], "start": 7.5})
    session.bind([{"id": "mix", "mode": "audio_locked", **span}])
    session.allowed("audio lock: a crop passes", "vegas_set_event_motion", {"event_id": v[2], "keyframes": [{"time": 0, "x": 0, "y": 0, "width": 960, "height": 540}]})
    session.refused("audio lock: the gain of a track feeding it is refused", "vegas_set_audio", {"track_index": ids["music_track"], "volume_db": -9})
    session.bind([{"id": "shots", "mode": "content_locked", "track_indices": [1, 2], **span}])
    session.refused("content lock: one frame trimmed is refused", "vegas_edit_event", {"event_id": v[2], "duration": 4 - 1 / 30})
    session.refused("content lock: a look-alike source is refused", "vegas_replace_media", {"items": [{"event_id": v[2], "path": media["b"]}]})
    session.refused("content lock: another clip put between is refused", "vegas_add_generated", {"kind": "solid", "start": 11, "duration": 2, "video_track": 1})
    moved = session.allowed("content lock: an intact move passes", "vegas_ripple", {"start": 0, "delta": 1})
    session.refused("content lock: it is protected where it went", "vegas_edit_event", {"event_id": v[2], "offset": 2})
    moved = session.allowed("content lock: it moves again", "vegas_ripple", {"start": 0, "delta": 1})
    undone = session.raw("undo_last", {"job_id": moved["id"]})
    time.sleep(1)
    state = session.raw("protection_status", {})["result"]
    session.row("undoing the move keeps the protection", undone["state"] == "completed" and state["state"] == "enforced" and abs(state["rules"][0]["start"] - 9) < 1e-6, state)
    moved = session.allowed("content lock: and back", "vegas_ripple", {"start": 1, "delta": -1})

    # What the forecast cannot show is caught in VEGAS and undone: two halves of a title share one text.
    session.bind([])
    halves = session.allowed("a title split in two", "vegas_split_event", {"event_id": ids["title"], "position": 10})
    right = halves["result"]["right_event_id"]
    session.bind([{"id": "words", "mode": "locked", "start": 9, "end": 10}])
    session.refused("the text of the other half, which is the same text", "vegas_set_effect", {"event_id": right, "plugin": "Titles & Text", "generator": True, "text": "Changed"})

    # review_required: one exception, for one exact change, once.
    wanted = [step("edit_event", event_id=a[2], gain_db=-2)]
    session.bind([{"id": "ask", "mode": "review_required", **span}])
    session.refused("review: a change without an exception is refused", "vegas_batch", {"steps": wanted})
    session.bind([{"id": "ask", "mode": "review_required", **span}], exceptions=[{"id": "once", "rules": ["ask"], "steps_sha256": steps_sha256(wanted)}])
    session.refused("review: the exception does not cover other steps", "vegas_batch", {"steps": [step("edit_event", event_id=a[2], gain_db=-3)]}, extra={"protection_exception": "once"})
    session.allowed("review: the exact change passes once", "vegas_batch", {"steps": wanted}, extra={"protection_exception": "once"})
    session.refused("review: the exception is spent", "vegas_batch", {"steps": wanted}, extra={"protection_exception": "once"})

    # A reopened project is not trusted until its binding is confirmed.
    bound = session.bind([{"id": "climax", "mode": "locked", **span}])
    path = folder / f"reopen-{int(time.time())}.veg"
    saved = session.raw("save_project", {"path": str(path), **guards(live.read())})
    session.raw("new_project", {"project_token": live.read()["project_token"]})
    session.row("a new project does not inherit the protection", session.raw("protection_status", {})["result"]["state"] == "none", {})
    opened = session.raw("open_project", {"path": str(path), "project_token": live.read()["project_token"]}, 90)
    live.token = live.read()["project_token"]
    state = session.raw("protection_status", {})["result"]
    session.row("after a reopen the binding is unverified", saved["state"] == opened["state"] == "completed" and state["state"] == "unverified", state)
    first = live.read()["tracks"][1]["events"][0]["event_id"]
    session.refused("unverified: even an edit elsewhere waits", "vegas_edit_event", {"event_id": first, "fade_in": 0.1})
    again = session.bind([{"id": "climax", "mode": "locked", **span}], digests={rule["id"]: rule["digest"] for rule in bound["rules"]})
    session.row("the same content confirms the binding", again["state"] == "enforced", again)
    session.allowed("and edits elsewhere resume", "vegas_edit_event", {"event_id": first, "fade_in": 0.1})
    # Another project may not be saved over the file of a protected one.
    session.raw("save_project", {"path": str(path), "overwrite": True, **guards(live.read())})
    session.raw("new_project", {"discard_changes": True, "project_token": live.read()["project_token"]})
    over = session.raw("save_project", {"path": str(path), "overwrite": True, **guards(live.read())})
    session.row("another project is not saved over a protected one", over["state"] == "failed" and "protected ranges" in str(over.get("error")), {"error": over.get("error")})
    session.raw("open_project", {"path": str(path), "project_token": live.read()["project_token"]}, 90)
    live.token = live.read()["project_token"]
    held = session.raw("protection_status", {})["result"]
    session.bind([{"id": "climax", "mode": "locked", **span}], digests={rule["id"]: rule["current"] or rule["digest"] for rule in held["rules"]})
    # A project changed while CutBridge was not watching: the file of a changed copy is put in its place.
    changed = folder / f"changed-{int(time.time())}.veg"
    session.raw("save_project", {"path": str(path), "overwrite": True, **guards(live.read())})
    digests = {rule["id"]: rule["digest"] for rule in session.raw("protection_status", {})["result"]["rules"]}
    session.bind([])
    session.allowed("released: the clip can be edited", "vegas_edit_event", {"event_id": live.read()["tracks"][1]["events"][2]["event_id"], "fade_out": 0.3})
    session.raw("save_project", {"path": str(changed), **guards(live.read())})
    session.raw("new_project", {"discard_changes": True, "project_token": live.read()["project_token"]})
    shutil.copyfile(changed, path)
    session.raw("open_project", {"path": str(path), "project_token": live.read()["project_token"]}, 90)
    project = live.read()
    rules = [{"id": "climax", "mode": "locked", **span}]
    request = {**guards(project), "generation": "00000000000000aa", "workspace": "liveprotection", "rules": rules, "replace": True}
    refused = session.raw("bind_protection", {**request, "digests": digests})
    session.row("a range changed meanwhile is not bound with its old digest", refused["state"] == "failed" and "not what was expected" in refused["error"], {"error": refused.get("error")})
    session.bind([])
    session.allowed("nothing bound: the clip can be edited", "vegas_edit_event", {"event_id": live.read()["tracks"][1]["events"][2]["event_id"], "fade_in": 0.1})
    live.token = live.read()["project_token"]
    live.fresh(30)

    failed = [row["name"] for row in session.rows if not row["ok"]]
    record = folder / f"record-{time.strftime('%Y%m%dT%H%M%S')}.json"
    record.write_text(json.dumps({"build_sha256": (status.get("connector") or {}).get("build_sha256"), "seconds": round(time.monotonic() - started, 1),
                                  "failed": failed, "rows": session.rows}, indent=1), "utf-8")
    print(f"{len(session.rows) - len(failed)} of {len(session.rows)} passed, {time.monotonic() - started:.1f} s. Record: {record}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
