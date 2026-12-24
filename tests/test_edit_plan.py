"""The edit plan (lot E8-E14): validation, compilation, storage, and the guarded path to VEGAS through a fake connector.

The fake answers in the shapes of replies recorded on VEGAS 23 (tests/replies): batch receipts name created events in step.event_ids,
dry runs carry steps, events and preview_id, get_project has a summary form and an event form, times are 100 ns ticks.
"""

import copy
import hashlib
import json
import os
from fractions import Fraction
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cutbridge import clocks, edit_plan
from cutbridge.bridge import EXPECTED_CONNECTOR, READ_ACTIONS, Bridge, read_json, timestamp, utc_now, write_json
from cutbridge.direction import Workspace
from cutbridge.editorial import Call
from cutbridge.index import open_index
from cutbridge.schemas import BATCH_ACTIONS, ToolError

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "f" * 32
ACTIONS = sorted({*BATCH_ACTIONS, "batch", "preview_batch", "get_project"})
CONTEXT = {"tracks": [{"track_index": 0, "type": "video"}, {"track_index": 1, "type": "audio"}, {"track_index": 2, "type": "audio"}]}   # a fresh read of the plan's tracks


class Refused(Exception):
    """The fake connector refuses one step or one request."""


def tick(value):
    """VEGAS reads a time back in 100 ns ticks, printed with seven decimals."""
    return round(float(value), 7)


def made(step):
    """The events a step's reply names, in order: event_ids, or the one event_id of add_generated."""
    return step["event_ids"] if "event_ids" in step else [step["event_id"]]


class FakeVegas:
    """The connector's side of the mailbox: heartbeat, request taking, and a small timeline that runs batches, dry runs and reads."""

    def __init__(self, home):
        self.home = Path(home)
        (self.home / "requests").mkdir(parents=True, exist_ok=True)
        (self.home / "responses").mkdir(parents=True, exist_ok=True)
        self.tracks, self.events, self.markers = [], {}, []
        self.sent = []          # actions taken from the mailbox, in order
        self.sizes = []         # (action, bytes of the request file as it reached the mailbox), in order
        self.taken = set()      # ids of the requests already answered: a request file whose removal failed is never run twice
        self.received = []      # the params of each batch and dry run, in order
        self.hold = set()       # actions whose requests wait unanswered (a batch that a slow or lost connector has not taken)
        self.fail = None        # an action that fails inside a batch (a dry run reports it as blocked)
        self.leave = False      # a failed batch keeps what it changed (VEGAS did not roll back)
        self.pool = set()       # media VEGAS already has in its pool: any other file makes its forecast partial
        self.policy = None      # a policy object returned with each dry run; with one, the heartbeat says this connector enforces protections
        self.echo = None        # a preview id reported instead of the one Bridge sent
        self.skew = 0.0         # added to the start times that a readback reports
        self.omit = ()          # fields left out of each event in a readback
        self.issues = []        # forecast issues a dry run reports as introduced
        self.project_path = str(self.home / "main.veg")   # the project VEGAS has open, as get_project names it
        self.counter = 0
        self.lock = threading.RLock()
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        self.thread.join(5)

    def _next(self):
        self.counter += 1
        return self.counter

    def _run(self):
        while self.running:
            self._beat()
            for path in sorted((self.home / "requests").glob("*.json")):
                try:   # a request the bridge is still reading (Windows locks it) is taken on a later pass
                    request = read_json(path)
                    if request["action"] in self.hold:
                        continue
                    if request["id"] in self.taken:   # answered already; only the file was left to remove
                        path.unlink()
                        continue
                    size = path.stat().st_size
                except (OSError, ValueError):
                    continue
                self.taken.add(request["id"])
                self.sizes.append((request["action"], size))
                reply = {"id": request["id"], "job_id": request["id"], **self._answer(request)}
                target = self.home / "responses" / f"{request['id']}.json"
                temp = target.with_suffix(".tmp")
                temp.write_text(json.dumps(reply), encoding="utf-8")
                os.replace(temp, target)   # answered before the request is removed, as the connector does
                try:
                    path.unlink()
                except OSError:
                    pass
            time.sleep(0.02)

    def _beat(self):
        enforcing = {} if self.policy is None else {"capabilities": ["protection", "detail2"], "protection": {
            "state": "enforced", "generation": 1, "rules": 1, "detail": None, "project": self.project_path}}
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                 "busy": False, "process_id": 1, "project_token": TOKEN, "actions": ACTIONS, **enforcing})

    def _answer(self, request):
        action, params = request["action"], request.get("params") or {}
        with self.lock:
            self.sent.append(action)
            try:
                if action == "get_project":
                    return {"state": "completed", "result": self._project(params)}
                if action in ("preview_batch", "batch"):
                    return self._batch(params, dry=action == "preview_batch")
                raise Refused(f"the fake connector has no {action}")
            except Refused as error:
                return {"state": "failed", "error": str(error)}

    # The timeline

    def revision(self):
        blob = json.dumps([[t["id"], t["type"]] for t in self.tracks] + [sorted(self.events.items()), self.markers], sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def bump(self):
        """A change nobody asked for (a manual edit): the revision moves."""
        with self.lock:
            self.tracks.append({"id": self._next(), "type": "audio"})

    def _track(self, kind, typed):
        mine = [t for t in self.tracks if t["type"] == kind]
        while len(mine) <= typed:
            track = {"id": self._next(), "type": kind}
            self.tracks.insert(len([t for t in self.tracks if t["type"] == "video"]) if kind == "video" else len(self.tracks), track)
            mine.append(track)
        return mine[typed]

    def _make(self, track, clip, kind="clip"):
        number = str(self._next())
        self.events[number] = {"track": track["id"], "path": clip.get("path", ""), "start": float(clip["start"]), "duration": float(clip["duration"]),
                               "offset": float(clip.get("offset", 0)), "mute": False, "fade_in": float(clip.get("fade_in", 0)),
                               "fade_out": float(clip.get("fade_out", 0)), "playback_rate": 1.0, "kind": kind, "name": Path(clip.get("path", "")).stem}
        return {"event_id": number}

    def seed(self, path, start, duration, offset=0.0):
        """An event VEGAS already had on the timeline before the plan (an edit made by hand)."""
        with self.lock:
            return self._make(self._track("video", 0), {"path": str(path), "start": start, "duration": duration, "offset": offset})["event_id"]

    def _event(self, event_id):
        if event_id not in self.events:
            raise Refused(f"event {event_id} does not exist")
        return self.events[event_id]

    def _reference(self, text, results):
        try:
            step, number = text[1:].split(".")
            return made(results[int(step)])[int(number)]
        except (ValueError, IndexError, KeyError, TypeError) as error:
            raise Refused(f"{text} names no event") from error

    def _step(self, action, args, dry):
        """One step's reply, as the connector answers it: event_ids for what the step made, nothing else it does not make."""
        if action == self.fail:
            raise Refused(f"injected failure in {action}")
        if action == "add_clips":
            ids = []
            for clip in args["clips"]:
                if "video_track" in clip:
                    ids.append(self._make(self._track("video", clip["video_track"]), clip)["event_id"])
                if "audio_track" in clip and clip.get("include_audio", True):
                    ids.append(self._make(self._track("audio", clip["audio_track"]), clip)["event_id"])
            return {"event_ids": ids, "added_clips": len(args["clips"]), "warnings": []}
        if action == "add_generated":   # the real receipt: one event_id (no event_ids list), as Actions.cs EventReceipt names it
            track = self._track("video", args["video_track"])
            made = self._make(track, {"start": args["start"], "duration": args["duration"]}, kind=args["kind"])["event_id"]
            return {"track_index": self.tracks.index(track), "event_index": 0, "event_id": made, "generator": "Titles & Text", "preset": "(Default)"}
        if action == "add_subtitles":
            track = {"id": self._next(), "type": "video"}
            self.tracks.insert(0, track)
            return {"event_ids": [self._make(track, {"start": c["start"], "duration": c["end"] - c["start"]}, "subtitle")["event_id"] for c in args["cues"]],
                    "track_index": 0, "created_track": True}
        if action == "set_audio":
            if not 0 <= args["track_index"] < len(self.tracks) or self.tracks[args["track_index"]]["type"] != "audio":
                raise Refused(f"track {args['track_index']} is not an audio track")
            self.tracks[args["track_index"]].update({key: args[key] for key in ("volume_db", "envelope") if key in args})
            return {"event_ids": []}
        if action == "edit_event":
            event = self._event(args["event_id"])
            event.update({key: args[key] for key in ("mute", "fade_in", "fade_out", "start", "duration", "offset") if key in args})
            return {"event_ids": [], "event_id": args["event_id"]}
        if action == "set_event_speed":
            event = self._event(args["event_id"])
            event["playback_rate"] = float(args["rate"])
            if args.get("include_group"):
                for other in self.events.values():
                    if other is not event and other["path"] == event["path"] and other["start"] == event["start"] and other["track"] != event["track"]:
                        other["playback_rate"] = float(args["rate"])
            return {"event_ids": []}
        if action == "split_event":
            left = self._event(args["event_id"])
            position = float(args["position"])
            if not left["start"] < position < left["start"] + left["duration"]:
                raise Refused("the split point is not strictly inside the event")
            right = dict(left, start=position, duration=left["start"] + left["duration"] - position,
                         offset=left["offset"] + (position - left["start"]) * left["playback_rate"])
            left["duration"] = position - left["start"]
            number = str(self._next())
            self.events[number] = right
            return {"event_ids": [number], "event_id": args["event_id"], "right_event_id": number}
        if action == "set_markers":
            self.markers.append(args)
            return {"event_ids": []}
        if action in ("set_event_motion", "set_event_velocity", "add_effect", "set_transition"):
            self._event(args["event_id"])
            return {"event_ids": []}
        raise Refused(f"the fake connector does not run {action}")

    def _after(self, number):
        event = self.events[number]
        return {"track_index": [t["id"] for t in self.tracks].index(event["track"]), "start": event["start"], "duration": event["duration"],
                "offset": event["offset"], "playback_rate": event["playback_rate"], "name": event["name"]}

    def _batch(self, params, dry):
        self.received.append({"dry": dry, **params})
        if params.get("project_token") != TOKEN:
            raise Refused("project_token is not the open project's")
        if params.get("expected_revision") != self.revision():
            raise Refused("expected_revision is stale: the project changed")
        before = self.revision()
        saved = copy.deepcopy((self.tracks, self.events, self.markers))
        results, failure = [], None
        for position, step in enumerate(params["steps"]):
            try:
                args = dict(step["params"])
                if isinstance(args.get("event_id"), str) and args["event_id"].startswith("$"):
                    args["event_id"] = self._reference(args["event_id"], results)
                results.append({"index": position, "action": step["action"], **self._step(step["action"], args, dry)})
            except Refused as error:
                failure = (position, step["action"], str(error))
                break
        listed = []
        if dry:   # a forecast names created events by the placeholder a later step can use: $step.number
            for result in results:
                for number, real in enumerate(made(result)):
                    listed.append({"change": "created", "event_id": f"${result['index']}.{number}", "steps": [result["index"]], "after": self._after(real)})
                if result["action"] == "split_event":
                    listed.append({"change": "changed", "event_id": result["event_id"], "steps": [result["index"]], "after": self._after(result["event_id"])})
        if dry or (failure and not self.leave):
            self.tracks, self.events, self.markers = saved   # a dry run and a failed batch leave no trace (unless the test says VEGAS kept them)
        if dry:
            rows = []
            for position, step in enumerate(params["steps"]):
                row = {"index": position, "action": step["action"]}
                notes = [f"how VEGAS reads {Path(clip['path']).name}: it is not in the project's media yet (vegas_probe_media opens it)"
                         for clip in step["params"].get("clips", []) if clip.get("path") not in self.pool]
                if failure and position == failure[0]:
                    row["status"] = "blocked"
                elif failure and position > failure[0]:
                    row["status"] = "not_evaluated"
                else:
                    row["status"] = "partial" if notes else "ready"
                if notes:
                    row["unverified"] = notes
                rows.append(row)
            verdict = "blocked" if failure else "partial" if any(row["status"] == "partial" for row in rows) else "ready"
            result = {"preview": True, "applied": False, "verdict": verdict, "step_count": len(rows),
                      "blocked_step": {"index": failure[0], "action": failure[1], "reason": failure[2]} if failure else None,
                      "steps": rows, "events": {"created": len([x for x in listed if x["change"] == "created"]), "deleted": 0,
                                                "changed": len([x for x in listed if x["change"] == "changed"]), "listed": listed, "truncated": False},
                      "issues": {"introduced": self.issues, "introduced_total": len(self.issues), "resolved_total": 0, "preexisting": [], "preexisting_total": 0},
                      "project_token": TOKEN, "revision": before, "timeline_unchanged": True, "preview_id": self.echo or params.get("preview_id")}
            if self.policy is not None:
                result["policy"] = self.policy
            return {"state": "completed", "result": result}
        if failure:
            return {"state": "failed", "error": f"Step {failure[0]} ({failure[1]}) failed: {failure[2]}. VEGAS was asked to undo the whole batch "
                                                f"({failure[0]} step(s) had applied). Confirm with get_project that the revision is expected_revision. Do not replay the batch.",
                    "result": {"action": "batch", "project_token": TOKEN, "revision_before": before, "failed_step": failure[0],
                               "failed_action": failure[1], "applied_steps": failure[0], "rollback": "requested", "expected_revision": before}}
        return {"state": "completed", "result": {"steps": results, "step_count": len(results), "project_token": TOKEN,
                                                 "revision": self.revision(), "revision_before": before}}

    def _project(self, params):
        wanted = set(params.get("event_ids") or [])
        tracks = []
        for position, track in enumerate(self.tracks):
            events = [(number, e) for number, e in sorted(self.events.items(), key=lambda pair: int(pair[0])) if e["track"] == track["id"]]
            entry = {"track_index": position, "type": track["type"], "name": "", "mute": False, "solo": False,
                     "event_count": len(events), "matched_events": len(events)}
            if params.get("summary"):
                entry.update(start=min([e["start"] for _, e in events], default=0), end=max([e["start"] + e["duration"] for _, e in events], default=0))
            else:
                entry["events"] = [{"track_index": position, "event_index": index, "event_id": number, "name": e["name"],
                                    "start": tick(e["start"] + self.skew), "duration": tick(e["duration"]), "path": e["path"],
                                    "offset": tick(e["offset"]), "mute": e["mute"], "fade_in": tick(e["fade_in"]), "fade_out": tick(e["fade_out"]),
                                    "playback_rate": tick(e["playback_rate"])}
                                   for index, (number, e) in enumerate(events) if not wanted or number in wanted]
                for event in entry["events"]:
                    for key in self.omit:   # a reply that names the event but not every field: the readback cannot verify them
                        event.pop(key, None)
            tracks.append(entry)
        return {"project_token": TOKEN, "path": self.project_path, "revision": self.revision(), "tracks": tracks,
                **({"summary": True} if params.get("summary") else {})}


class PlanCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(self.root / "bridge")
        for target in (patch.object(Bridge, "format_problems", return_value=([], [])), patch.object(Bridge, "_media_facts", return_value=[])):
            target.start()
            self.addCleanup(target.stop)
        self.edit = self.root / "edit"
        self.edit.mkdir()
        self.clip = self.edit / "clip.mp4"
        self.clip.write_bytes(b"synthetic picture and sound" * 40)
        self.music = self.edit / "music.wav"
        self.music.write_bytes(b"synthetic music" * 90)
        self.vegas = FakeVegas(self.bridge.home)
        self.addCleanup(self.vegas.stop)
        self.folder = self.edit / "direction"
        self.folder.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})
        self.ws = str(self.folder)

    def act(self, action, default_wait=0, **request):
        return self.bridge.call("cutbridge_edit_plan", {"action": action, "workspace": self.ws, "request": request}, default_wait=default_wait)

    def documents(self, doc_type):
        return [key for key, info in Workspace(self.folder, self.bridge.home).index().items() if info.get("type") == doc_type]

    def execution(self, receipt):
        return self.bridge.call("cutbridge_direction", {"action": "get", "workspace": self.ws, "id": receipt["execution"]})["document"]

    def source(self, path, key, duration, has_video=True):
        stat = path.stat()
        record = {"key": key, "path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "duration": duration,
                  "has_video": has_video, "has_audio": True}
        if has_video:
            record.update(width=640, height=360, rate="30/1")
        return record

    def index_source(self, sid, path, sha):
        """A row of the real media index for one file (the index lot's own schema)."""
        stat = path.stat()
        clock = {"video": {"stream": 0, "start": "0", "duration": "20", "rate": "30/1", "variable": False, "frames": 600, "width": 640, "height": 360,
                           "par": "1/1", "rotation": 0, "display_width": 640, "display_height": 360},
                 "audio": [{"stream": 1, "start": "0", "duration": "20", "sample_rate": 48000, "channels": 2}], "duration": "20", "start": "0", "notes": []}
        with open_index(Workspace(self.folder, self.bridge.home), create=True) as index, index.write() as conn:
            conn.execute("INSERT INTO sources(id, sha256, bytes, duration, clock, replaced_by, hashed_utc) VALUES (?,?,?,?,?,NULL,?)",
                         (sid, sha, stat.st_size, "20", json.dumps(clock), "2026-12-23T00:00:00Z"))
            conn.execute("INSERT INTO paths(path, source_id, bytes, mtime_ns, dev, ino, listed, origin) VALUES (?,?,?,?,0,0,1,'test')",
                         (str(path), sid, stat.st_size, str(stat.st_mtime_ns)))

    def tracks(self):
        return [{"key": "picture", "type": "video", "order": 0, "role": "picture"}, {"key": "titles", "type": "video", "order": 1, "role": "titles"},
                {"key": "dialogue", "type": "audio", "order": 0, "role": "dialogue"},
                {"key": "music", "type": "audio", "order": 1, "role": "music", "volume_db": -6}]

    def items(self):
        return [{"id": "v1", "kind": "clip", "track": "picture", "source": "clip", "in": "2", "start": 0, "frames": 90, "group": "g1",
                 "fade_out": {"frames": 15, "curve": "smooth"}},
                {"id": "a1", "kind": "clip", "track": "dialogue", "source": "clip", "in": "2", "start": 0, "frames": 90, "group": "g1"},
                {"id": "v2", "kind": "clip", "track": "picture", "source": "clip", "in": "5", "start": 90, "frames": 60, "speed": 2},
                {"id": "m1", "kind": "clip", "track": "music", "source": "music", "in": "0", "start": 0, "frames": 180},
                {"id": "t1", "kind": "title", "track": "titles", "start": 120, "frames": 60, "text": "Hook"}]

    def plan(self, items=None, **fields):
        """A valid two-unit plan: unit 0 makes the clips, unit 1 sets the music's level and ducks it (it needs the music track's index)."""
        body = {"title": "Two units", "purpose": "build", "timeline": {"rate": "30/1", "length": 180, "width": 640, "height": 360, "origin": 0},
                "sources": [self.source(self.clip, "clip", "20"), self.source(self.music, "music", "30", has_video=False)],
                "tracks": self.tracks(), "items": items if items is not None else self.items(),
                "ducks": [{"track": "music", "speech": [{"start": 0, "end": 90}], "depth_db": -12}], "inputs": {}}
        body.update(fields)
        return body

    def stored(self, body=None):
        return self.act("store", plan=body or self.plan())["id"]

    def wait_for(self, action, condition, seconds=10, **request):
        deadline = time.monotonic() + seconds
        while True:
            reply = self.act(action, **request)
            if condition(reply) or time.monotonic() > deadline:
                return reply
            time.sleep(0.1)

    def approve(self, plan, unit, preview, wait=10, authorization=None):
        return self.act("apply", default_wait=wait, id=plan, unit=unit, preview_id=preview["preview_id"], project_token=TOKEN,
                        expected_revision=self.vegas.revision(), authorization=authorization or {"by": "user", "text": "Approved in chat.", "partial_ok": True})


class ValidationTests(PlanCase):
    def problems(self, body):
        report = edit_plan.validate_plan(body)
        return report, {problem["code"] for problem in report["problems"]}

    def test_a_plan_document_read_by_a_fresh_process_gets_the_same_verdict(self):
        body = self.plan()
        here = edit_plan.validate_plan(body)
        code = ("import json, sys; from cutbridge import edit_plan; "
                "print(json.dumps(edit_plan.validate_plan(json.load(open(sys.argv[1], encoding='utf8')))))")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = Path(folder) / "plan.json"
            path.write_text(json.dumps(body), encoding="utf8")
            done = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(path)], cwd=str(Path(edit_plan.__file__).resolve().parents[1]),
                                  capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(done.stdout), json.loads(json.dumps(here)))

    def test_a_source_time_written_in_frames_is_refused_by_the_typed_schema(self):
        items = self.items()
        next(item for item in items if item["id"] == "v1")["in"] = 60   # frames where the source time is exact seconds text
        report, _codes = self.problems(self.plan(items))
        self.assertEqual([problem["items"] for problem in report["problems"] if problem["code"] == "schema"], [["v1"]])

    def test_a_change_step_with_an_unknown_action_or_field_is_refused_at_store(self):
        # A change is one vegas_batch step: its action and fields are the batch schema's, so an unknown one never reaches VEGAS.
        for step in ({"action": "edit_event", "event_id": "5", "fade_in": 0.5, "shell": "rm"}, {"action": "delete_everything", "event_id": "5"}):
            body = self.plan(changes=[{"id": "c1", "step": step, "why": "soften"}])
            report, codes = self.problems(body)
            self.assertIn("change", codes)
            self.assertFalse(report["ok"])
            with self.subTest(step=step["action"]), self.assertRaises(ToolError):
                self.stored(body)

    def test_a_bad_item_is_named_by_its_id_and_the_rest_of_the_plan_is_still_checked(self):
        items = self.items()
        next(item for item in items if item["id"] == "v1")["frames"] = -5          # fails the item schema
        other = next(item for item in items if item["id"] != "v1")
        other.update(start=170, frames=60)                                          # runs past the 180-frame timeline
        report, _codes = self.problems(self.plan(items))
        schema = [problem for problem in report["problems"] if problem["code"] == "schema"]
        self.assertEqual([problem["items"] for problem in schema], [["v1"]])
        self.assertFalse(report["ok"])
        self.assertTrue(any(problem["code"] != "schema" and other["id"] in problem["items"] for problem in report["problems"]))

    def test_the_base_plan_is_valid_and_says_what_it_cannot_check(self):
        report, codes = self.problems(self.plan())
        self.assertEqual((report["ok"], codes), (True, set()))
        self.assertIn({"item": "clip", "what": "content", "why": "no sha256 recorded: identity is size and time only"}, report["unknown"])

    def test_each_broken_rule_is_named(self):
        def with_item(item_id, drop=(), **changes):
            items = self.items()
            for item in items:
                if item["id"] == item_id:
                    item.update(changes)
                    for key in drop:
                        item.pop(key)
            return self.plan(items)
        cases = {
            "duplicate_id": self.plan(self.items() + [dict(self.items()[0])]),
            "unknown_reference": with_item("v2", track="nope"),
            "clock": self.plan(timeline={"rate": "60/2", "length": 180, "width": 640, "height": 360, "origin": 0}),
            "span_outside_source": with_item("v1", **{"in": "19"}),
            "overlap": with_item("v2", start=60),
            "uncovered": self.plan(timeline={"rate": "30/1", "length": 240, "width": 640, "height": 360, "origin": 0}),
            "group": with_item("a1", frames=80),
            "track_order": self.plan(tracks=[{"key": "picture", "type": "video", "order": 1, "role": "picture"}] + self.tracks()[1:]),
            "ramp_speed": with_item("v2", speed=2, ramp=[{"frame": 0, "speed": 1}, {"frame": 60, "speed": 2}]),
            "ramp_group": with_item("v1", ramp=[{"frame": 0, "speed": 1}, {"frame": 90, "speed": 2}]),
            "crop_bounds": with_item("v1", crop=[{"frame": 0, "x": 600, "y": 0, "width": 100, "height": 100}]),
            "fade": with_item("v1", fade_in={"frames": 60}, fade_out={"frames": 60}),
            "duck_track": self.plan(ducks=[{"track": "picture", "speech": [{"start": 0, "end": 30}]}]),
            "subtitle_overlap": self.plan(subtitles={"cues": [{"start": 0, "end": 30, "text": "a"}, {"start": 20, "end": 40, "text": "b"}]}),
            "track_type": with_item("v2", track="dialogue"),
            "title": with_item("t1", drop=("text",)),
            "change": self.plan(changes=[{"id": "c1", "step": {"action": "render"}, "why": "not an edit"}]),
        }
        for code, body in cases.items():
            with self.subTest(code=code):
                _, codes = self.problems(body)
                self.assertIn(code, codes)

    def test_an_anchor_target_in_seconds_must_lie_inside_its_item(self):
        items = self.items()
        next(item for item in items if item["id"] == "v1")["anchor"] = {"source": "1", "target": "9"}   # v1 spans 0 to 3 s on the timeline
        self.assertIn("clock", self.problems(self.plan(items))[1])
        next(item for item in items if item["id"] == "v1")["anchor"] = {"source": "1", "target": "1"}
        self.assertTrue(self.problems(self.plan(items))[0]["ok"])

    def test_source_identity_is_read_from_disk(self):
        body = self.plan()                       # the identity the plan records, read now
        self.clip.write_bytes(b"another length of bytes, changed after the plan")
        self.assertIn("source_changed", self.problems(body)[1])
        self.clip.unlink()
        self.assertIn("source_missing", self.problems(body)[1])

    def test_a_ramp_and_a_planned_gap_are_accepted_when_stated(self):
        items = self.items()
        items[2] = {**items[2], "speed": 1, "ramp": [{"frame": 0, "speed": 1}, {"frame": 60, "speed": 2}]}
        self.assertTrue(self.problems(self.plan(items))[0]["ok"])
        gapped = self.plan(timeline={"rate": "30/1", "length": 240, "width": 640, "height": 360, "origin": 0},
                           gaps=[{"start": 180, "end": 240, "why": "a planned black card"}])
        self.assertTrue(self.problems(gapped)[0]["ok"])

    def test_fades_that_cover_an_overlap_are_intended_and_missing_ones_are_not(self):
        items = self.items()
        items[0] = {**items[0], "fade_out": {"frames": 30}}
        items[2] = {**items[2], "start": 60, "fade_in": {"frames": 30}}
        self.assertNotIn("overlap", self.problems(self.plan(items))[1])
        items[2] = {**items[2], "fade_in": {"frames": 10}}
        self.assertIn("overlap", self.problems(self.plan(items))[1])

    def test_a_network_source_is_refused_from_its_text_before_the_disk_is_asked(self):
        for path in ("\\\\198.51.100.7\\share\\clip.mp4", "//198.51.100.7/share/clip.mp4", "\\\\?\\C:\\x\\clip.mp4", "\\\\.\\PhysicalDrive0"):
            with self.subTest(path=path), patch.object(Path, "stat", side_effect=AssertionError("the disk was asked")):
                self.assertRegex(edit_plan._disk({"path": path, "bytes": 1, "modified_ns": "1"}), "network|device")

    def test_native_effects_are_listed_as_unknown_not_checked(self):
        items = self.items()
        items[2] = {**items[2], "effects": [{"plugin": "Brightness and Contrast", "preset": "Very Bright"}]}
        report, _ = self.problems(self.plan(items))
        self.assertIn({"item": "v2", "what": "effect Brightness and Contrast", "why": "a native effect is not checked by the plan"}, report["unknown"])

    def test_a_change_is_unknown_because_its_effect_on_picture_coverage_is_not_checked(self):
        change = {"id": "c1", "item": "v2", "why": "a test change", "step": {"action": "edit_event", "event_id": "102", "mute": True}}
        report, _ = self.problems(self.plan(self.items(), changes=[change]))
        self.assertTrue(report["ok"], report["problems"])
        # The picture is whole (v1 and v2 cover the timeline); a plan that deletes v2 leaves 60 to 120 uncovered and is never reported ok.
        gone = {"id": "c1", "item": "v2", "why": "a test change", "step": {"action": "delete_event", "event_id": "102"}}
        deleted, codes = self.problems(self.plan(self.items(), changes=[gone]))
        self.assertEqual((deleted["ok"], "uncovered" in codes), (False, True))
        self.assertIn({"item": "v2", "what": "native change", "why": "edit_event runs in VEGAS: its effect on picture coverage and timing is "
                       "not checked by the plan"}, report["unknown"])

    def test_a_sound_or_picture_that_starts_after_the_read_names_its_items(self):
        def with_starts(**starts):
            return self.plan(sources=[{**self.source(self.clip, "clip", "20"), **starts}, self.source(self.music, "music", "30", has_video=False)])
        report, codes = self.problems(with_starts(audio_start="21/10"))
        self.assertEqual([p["items"] for p in report["problems"] if p["code"] == "span_before_stream"], [["a1"]])
        self.assertNotIn("sync", codes)                           # no video start recorded: no offset to compare
        report, codes = self.problems(with_starts(audio_start="101/50"))   # 2.02 s: within one frame (1/30 s) of the read
        self.assertNotIn("span_before_stream", codes)
        report, codes = self.problems(with_starts(video_start="5/2"))
        self.assertEqual([p["items"] for p in report["problems"] if p["code"] == "span_before_stream"], [["v1"]])
        report, codes = self.problems(with_starts(video_start="0", audio_start="1/2"))
        self.assertEqual([p["items"] for p in report["problems"] if p["code"] == "sync"], [["a1", "v1"]])   # one grouped clip, one offset

    def test_variable_rate_and_silent_sources_have_no_exact_placement(self):
        variable = self.plan(sources=[{**self.source(self.clip, "clip", "20"), "variable": True}, self.source(self.music, "music", "30", has_video=False)])
        self.assertIn("variable_rate", self.problems(variable)[1])
        silent = self.plan(sources=[{**self.source(self.clip, "clip", "20"), "has_audio": False}, self.source(self.music, "music", "30", has_video=False)])
        self.assertIn("track_type", self.problems(silent)[1])   # the dialogue item rides on a file with no sound

    def test_the_tool_limits_are_refused_by_the_schema(self):
        items = self.items()
        items[0] = {**items[0], "crop": [{"frame": n, "x": 0, "y": 0, "width": 100, "height": 100} for n in range(17)]}
        self.assertIn("schema", self.problems(self.plan(items))[1])
        items = self.items()
        items[2] = {**items[2], "speed": 0.05}
        self.assertIn("schema", self.problems(self.plan(items))[1])

    def test_an_empty_plan_has_no_units_and_a_unicode_path_is_kept(self):
        empty = {"title": "empty", "purpose": "build", "timeline": {"rate": "30/1", "length": 180, "width": 640, "height": 360, "origin": 0},
                 "sources": [], "tracks": [], "items": [], "gaps": [{"start": 0, "end": 180, "why": "nothing yet"}], "inputs": {}}
        self.assertTrue(self.problems(empty)[0]["ok"])
        compiled = edit_plan.compile_plan(empty)
        self.assertEqual((compiled["units"], compiled["total_steps"]), ([], 0))
        accented = self.edit / "édition – clip ünïcode.mp4"
        accented.write_bytes(self.clip.read_bytes())
        body = self.plan([{"id": "v1", "kind": "clip", "track": "picture", "source": "clip", "in": "0", "start": 0, "frames": 30}],
                         sources=[self.source(accented, "clip", "20")], ducks=[], timeline={"rate": "30/1", "length": 30, "width": 640, "height": 360, "origin": 0})
        self.assertTrue(self.problems(body)[0]["ok"])
        clip = edit_plan.compile_plan(body)["units"][0]["steps"][0]["clips"][0]
        self.assertEqual(clip["path"], str(accented))

    def test_a_superseded_brief_makes_the_plan_stale(self):
        first = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": self.ws,
                                                         "document": {"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided"}})["id"]
        body = self.plan(inputs={"brief": first})
        ws = Workspace(self.folder, self.bridge.home)
        self.assertNotIn("stale_input", self.problems_with(body, ws)[1])
        self.bridge.call("cutbridge_direction", {"action": "put", "workspace": self.ws,
                                                 "document": {"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "autonomous", "supersedes": first}})
        self.assertIn("stale_input", self.problems_with(body, Workspace(self.folder, self.bridge.home))[1])

    def test_a_source_whose_digest_the_index_no_longer_holds_makes_the_plan_stale(self):
        sid = "src_0123456789ab"
        self.index_source(sid, self.clip, "a" * 64)
        ws = Workspace(self.folder, self.bridge.home)
        body = self.plan(sources=[{**self.source(self.clip, "clip", "20"), "sha256": "a" * 64}, self.source(self.music, "music", "30", has_video=False)])
        self.assertEqual(edit_plan.stale(ws, body), [])
        with open_index(ws) as index, index.write() as conn:
            conn.execute("UPDATE sources SET sha256=? WHERE id=?", ("b" * 64, sid))
        self.assertIn("digest", edit_plan.stale(ws, body)[0]["why"])
        with open_index(ws) as index, index.write() as conn:
            conn.execute("UPDATE sources SET sha256=?, replaced_by=? WHERE id=?", ("a" * 64, "src_fedcba987654", sid))
        self.assertIn("changed", edit_plan.stale(ws, body)[0]["why"])

    def problems_with(self, body, ws):
        report = edit_plan.validate_plan(body, ws)
        return report, {problem["code"] for problem in report["problems"]}

    RATES = ("24000/1001", "24/1", "25/1", "30000/1001", "30/1", "50/1", "60000/1001", "60/1")

    def test_random_spans_match_a_frame_by_frame_sum_at_every_rate(self):
        """Ground truth: each frame reads its speed over one frame length (a ramp: the mean of its two ends); the sums agree exactly."""
        rng = random.Random(1515)
        for rate in self.RATES:
            fps = clocks.rate(rate)
            for trial in range(12):
                frames = rng.randint(2, 240)
                in_point = Fraction(rng.randint(0, 40), rng.choice((1, 7, 25)))
                if trial % 2:
                    cuts = sorted(rng.sample(range(1, frames), min(rng.randint(1, 4), frames - 1)))
                    points = [(0, Fraction(rng.randint(10, 40), 10))] + [(c, Fraction(rng.randint(1, 40), 10)) for c in cuts] + [(frames, Fraction(rng.randint(10, 40), 10))]
                    ramp = [{"frame": f, "speed": float(v)} for f, v in points]
                    item_speed = {"ramp": ramp, "speed": 1}

                    def speed_at(f, points=points):
                        for (f0, v0), (f1, v1) in zip(points, points[1:]):
                            if f0 <= f <= f1:
                                return v0 + (v1 - v0) * Fraction(f - f0, f1 - f0)
                        return points[-1][1]
                    truth = sum((speed_at(f) + speed_at(f + 1)) / 2 / fps for f in range(frames))
                else:
                    speed = rng.choice((Fraction(1, 2), Fraction(1), Fraction(3, 2), Fraction(2), Fraction(4)))
                    truth = sum((speed / fps for _ in range(frames)), Fraction(0))   # one frame at a time, as the ramp
                    item_speed = {"speed": float(speed)}
                self.assertEqual(edit_plan._consumed({"frames": frames, **item_speed}, fps), (truth, truth), (rate, trial))
                for duration, overrun in ((in_point + truth - Fraction(1, 1000), True), (in_point + truth, False)):
                    item = {"id": "v1", "kind": "clip", "track": "picture", "source": "clip", "in": clocks.text(in_point), "start": 0,
                            "frames": frames, **item_speed}
                    body = self.plan([item], timeline={"rate": rate, "length": frames, "width": 640, "height": 360, "origin": 0}, ducks=[],
                                     sources=[{**self.source(self.clip, "clip", clocks.text(duration)), "rate": rate}])
                    self.assertEqual("span_outside_source" in self.problems(body)[1], overrun, (rate, trial, clocks.text(duration)))

    def test_grouped_sound_offset_by_more_than_one_frame_is_refused_at_every_rate(self):
        """A grouped clip carries one offset: sound that starts within one frame of its picture is one clip; beyond it, a problem."""
        for rate in self.RATES:
            fps = clocks.rate(rate)
            for shift in (Fraction(0), Fraction(1, 2), Fraction(1), Fraction(3, 2), Fraction(-2), Fraction(5, 2)):
                items = [{"id": "v1", "kind": "clip", "track": "picture", "source": "clip", "in": "2", "start": 0, "frames": 30, "group": "g"},
                         {"id": "a1", "kind": "clip", "track": "dialogue", "source": "clip", "in": "2", "start": 0, "frames": 30, "group": "g"}]
                clip = {**self.source(self.clip, "clip", "20"), "rate": rate, "video_start": "0", "audio_start": clocks.text(shift / fps)}
                body = self.plan(items, sources=[clip, self.source(self.music, "music", "30", has_video=False)], ducks=[],
                                 timeline={"rate": rate, "length": 30, "width": 640, "height": 360, "origin": 0})
                self.assertEqual("sync" in self.problems(body)[1], abs(shift) > 1, (rate, shift))
                if abs(shift) <= 1:   # one clip with one offset compiles to one clip entry that carries the sound
                    clips = edit_plan.compile_plan(body)["units"][0]["steps"][0]["clips"]
                    self.assertEqual([round(c["duration"] * fps.numerator / fps.denominator, 9) for c in clips], [30.0] * len(clips), (rate, shift))

    def test_random_sound_spans_read_an_offset_stream_from_its_own_start_at_every_rate(self):
        """Sound that starts late in its file (audio_start) is read from that start: a span that begins more than a frame before it, or
        ends past the file, is named. Seeded; the boundary starts are drawn on purpose."""
        rng = random.Random(2424)
        for rate in ("24/1", "30/1", "60000/1001"):
            fps = clocks.rate(rate)
            slack = Fraction(1) / fps
            for trial in range(12):
                shift = Fraction(rng.randint(10, 60), 10)                  # the sound starts 1 to 6 s into its file
                frames = rng.randint(2, 120)
                truth = Fraction(frames) / fps                              # speed 1: each frame reads one frame of time
                start_in = rng.choice((shift - slack, shift, shift - slack - Fraction(1, 1000), shift + slack, Fraction(rng.randint(0, 80), 10)))
                duration = start_in + truth + rng.choice((-Fraction(1, 1000), Fraction(0), Fraction(1, 1000)))
                clip = {**self.source(self.clip, "clip", clocks.text(duration)), "rate": rate, "video_start": "0", "audio_start": clocks.text(shift)}
                item = {"id": "a1", "kind": "clip", "track": "dialogue", "source": "clip", "in": clocks.text(start_in), "start": 0, "frames": frames}
                body = self.plan([item], sources=[clip], ducks=[], timeline={"rate": rate, "length": frames, "width": 640, "height": 360, "origin": 0})
                codes = self.problems(body)[1]
                self.assertEqual("span_before_stream" in codes, start_in + slack < shift, (rate, trial, clocks.text(start_in)))
                self.assertEqual("span_outside_source" in codes, start_in + truth > duration, (rate, trial, clocks.text(duration)))


class CompileTests(PlanCase):

    def test_the_two_unit_plan_compiles_to_the_steps_written_by_hand(self):
        units = edit_plan.compile_plan(self.plan())["units"]
        self.assertEqual([unit["provisional"] for unit in units], [False, True])
        first = units[0]["steps"]
        self.assertEqual([step["action"] for step in first], ["add_clips", "edit_event", "set_event_speed"])
        clips = first[0]["clips"]
        self.assertEqual([(c["path"] == str(self.clip), c.get("video_track"), c.get("audio_track"), c.get("include_audio")) for c in clips],
                         [(True, 0, 0, True), (True, 0, None, False), (False, None, 1, True)])
        self.assertEqual((clips[0]["start"], clips[0]["duration"], clips[0]["offset"], clips[0]["fade_out"]), (0.0, 3.0, 2.0, 0.5))
        self.assertEqual(first[1], {"action": "edit_event", "event_id": "$0.0", "fade_out_curve": "smooth"})
        self.assertEqual(first[2], {"action": "set_event_speed", "event_id": "$0.2", "rate": 2})
        self.assertEqual(units[0]["step_items"], [["v1", "a1", "v2", "m1"], ["v1"], ["v2"]])
        self.assertEqual(units[0]["creates"], {"v1": [0, 0], "a1": [0, 1], "v2": [0, 2], "m1": [0, 3]})
        self.assertEqual([need["item"] for need in units[1]["needs_bindings"]], ["music"])

    def test_ramps_crops_transitions_effects_and_changes_compile_to_their_tools(self):
        item = {"id": "r1", "kind": "clip", "track": "picture", "source": "clip", "in": "1", "start": 0, "frames": 60,
                "ramp": [{"frame": 0, "speed": 1}, {"frame": 30, "speed": 0.5, "curve": "smooth"}, {"frame": 60, "speed": 1.5}],
                "crop": [{"frame": 0, "x": 0, "y": 0, "width": 320, "height": 180}, {"frame": 59, "x": 80, "y": 45, "width": 320, "height": 180}],
                "fade_out": {"frames": 15, "transition": "Cross Dissolve", "preset": "Default"},
                "effects": [{"plugin": "Brightness and Contrast", "preset": "Very Bright", "parameters": [{"name": "Brightness", "number": 0.2}]}]}
        body = self.plan([item], timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0}, ducks=[],
                         changes=[{"id": "c1", "step": {"action": "set_event_speed", "event_id": "5", "rate": 0.5}, "why": "slow the reaction"}])
        steps = edit_plan.compile_plan(body)["units"][0]["steps"]
        self.assertEqual([step["action"] for step in steps],
                         ["add_clips", "set_event_velocity", "set_event_motion", "set_transition", "add_effect", "set_event_speed"])
        self.assertEqual(steps[1]["points"][1], {"time": 1.0, "speed": 0.5, "curve": "smooth"})
        self.assertEqual(steps[2]["keyframes"][1], {"time": 59 / 30, "x": 80, "y": 45, "width": 320, "height": 180})
        self.assertEqual(steps[3], {"action": "set_transition", "event_id": "$0.0", "side": "out", "plugin": "Cross Dissolve", "duration": 0.5,
                                    "preset": "Default"})
        self.assertEqual(steps[4]["plugin"], "Brightness and Contrast")
        self.assertEqual(steps[5], {"action": "set_event_speed", "event_id": "5", "rate": 0.5})

    def test_track_steps_take_the_indices_the_project_reports(self):
        second = edit_plan.compile_plan(self.plan(), context=CONTEXT)["units"][1]
        self.assertFalse(second["provisional"])
        self.assertEqual([step["action"] for step in second["steps"]], ["set_audio", "set_audio", "add_generated"])
        self.assertEqual(second["steps"][0], {"action": "set_audio", "track_index": 2, "volume_db": -6})
        self.assertEqual(second["steps"][1]["track_index"], 2)
        self.assertEqual(second["steps"][1]["duck"]["speech"], [{"start": 0.0, "end": 3.0}])
        self.assertEqual(second["steps"][2], {"action": "add_generated", "kind": "text", "start": 4.0, "duration": 2.0, "video_track": 1, "text": "Hook"})

    def test_a_later_unit_resolves_the_events_an_earlier_unit_made(self):
        bindings = {"items": {"v1": {"event_id": "11"}, "a1": {"event_id": "12"}, "v2": {"event_id": "13"}, "m1": {"event_id": "14"}}, "tracks": {}}
        units = edit_plan.compile_plan(self.plan(), bindings, CONTEXT)["units"]
        self.assertTrue(all(not unit["provisional"] for unit in units))
        self.assertEqual(units[0]["steps"][1]["event_id"], "$0.0")   # made inside the unit: a reference, not a binding
        only_speed = edit_plan.compile_plan(self.plan(), {"items": {"v2": {"event_id": "13"}}, "tracks": {}}, CONTEXT)
        self.assertEqual(only_speed["units"][0]["steps"][2]["event_id"], "$0.2")

    def test_an_existing_event_is_moved_and_its_fades_are_set_by_one_edit(self):
        item = {"id": "mv1", "kind": "clip", "track": "picture", "source": "clip", "in": "3", "start": 20, "frames": 30, "event_id": "77",
                "fade_in": {"frames": 6, "curve": "fast"}}
        body = self.plan([item], ducks=[], tracks=self.tracks()[:1], timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0},
                         gaps=[{"start": 0, "end": 20, "why": "before"}, {"start": 50, "end": 60, "why": "after"}])
        steps = edit_plan.compile_plan(body)["units"][0]["steps"]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["action"], "edit_event")
        self.assertEqual(steps[0]["event_id"], "77")
        self.assertAlmostEqual(steps[0]["start"], 20 / 30)
        self.assertAlmostEqual(steps[0]["duration"], 1.0)
        self.assertAlmostEqual(steps[0]["offset"], 3.0)
        self.assertEqual((steps[0]["fade_in"], steps[0]["fade_in_curve"]), (0.2, "fast"))

    def test_a_plan_that_cannot_be_expressed_is_refused_not_degraded(self):
        items = self.items()
        items[2] = {**items[2], "track": "dialogue"}   # a picture clip on the sound track, not grouped: no honest VEGAS form
        with self.assertRaisesRegex(ToolError, "not valid.*track_type"):
            edit_plan.compile_plan(self.plan(items))

    def test_sixty_three_sixty_four_and_sixty_five_titles(self):
        def titles(count):
            return {"title": "many", "purpose": "build", "timeline": {"rate": "30/1", "length": count, "width": 640, "height": 360, "origin": 0},
                    "sources": [], "tracks": [{"key": "titles", "type": "video", "order": 0, "role": "titles"}],
                    "items": [{"id": f"t{n:03d}", "kind": "title", "track": "titles", "start": n, "frames": 1, "text": f"T{n}"} for n in range(count)],
                    "inputs": {}}
        self.assertEqual([len(unit["steps"]) for unit in edit_plan.compile_plan(titles(63))["units"]], [63])
        self.assertEqual([len(unit["steps"]) for unit in edit_plan.compile_plan(titles(64))["units"]], [64])
        split = edit_plan.compile_plan(titles(65))
        self.assertEqual([len(unit["steps"]) for unit in split["units"]], [64, 1])
        self.assertEqual((split["units"][1]["after"], split["total_steps"]), ([0], 65))

    def test_the_request_boundary_splits_on_bytes_and_each_split_is_maximal(self):
        def request_bytes(steps):
            wire = [{"action": s["action"], "params": {k: v for k, v in s.items() if k != "action"}} for s in steps]
            return len(json.dumps({"id": "0" * 32, "created_utc": "2026-01-01T00:00:00.0000000Z", "action": "batch",
                                   "params": {"steps": wire, "expected_revision": "0" * 16, "project_token": "0" * 32}},
                                  ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        count = 90
        body = {"title": "heavy", "purpose": "build", "timeline": {"rate": "30/1", "length": count, "width": 640, "height": 360, "origin": 0},
                "sources": [], "tracks": [{"key": "titles", "type": "video", "order": 0, "role": "titles"}],
                "items": [{"id": f"h{n:03d}", "kind": "title", "track": "titles", "start": n, "frames": 1, "text": "x" * 4000} for n in range(count)],
                "inputs": {}}
        units = edit_plan.compile_plan(body)["units"]
        self.assertGreater(len(units), 1)
        self.assertEqual(sum(len(unit["steps"]) for unit in units), count)
        for number, unit in enumerate(units):
            self.assertLessEqual(request_bytes(unit["steps"]), 262144)
            self.assertLessEqual(unit["bytes"], 262144)
            if number + 1 < len(units):
                # The reserve of edit_plan.OVERHEAD bytes is kept for the envelope: one more step must not fit even without that reserve.
                self.assertGreater(request_bytes(unit["steps"] + units[number + 1]["steps"][:1]), 262144 - edit_plan.OVERHEAD)

    def test_one_step_too_large_is_refused_with_its_way_out(self):
        cues = [{"start": 4 * n, "end": 4 * n + 3, "text": "y" * 1000} for n in range(500)]
        body = self.plan([], timeline={"rate": "30/1", "length": 2000, "width": 640, "height": 360, "origin": 0}, ducks=[],
                         subtitles={"cues": cues}, gaps=[{"start": 0, "end": 2000, "why": "subtitles only"}])
        with self.assertRaisesRegex(ToolError, "bytes.*Split"):
            edit_plan.compile_plan(body)

    def test_markers_and_subtitles_come_last_and_keep_their_times(self):
        body = self.plan(markers=[{"frame": 30, "label": "beat"}, {"frame": 60, "end": 90, "label": "region"}],
                         subtitles={"cues": [{"start": 10, "end": 20, "text": "hello"}], "style": {"style": "bold"}})
        last = edit_plan.compile_plan(body, context=CONTEXT)["units"][-1]["steps"]
        self.assertEqual([step["action"] for step in last][-2:], ["add_subtitles", "set_markers"])
        self.assertEqual(last[-2], {"action": "add_subtitles", "cues": [{"start": 10 / 30, "end": 20 / 30, "text": "hello"}], "style": "bold"})
        self.assertEqual(last[-1], {"action": "set_markers", "markers": [{"time": 1.0, "label": "beat"}],
                                    "regions": [{"start": 2.0, "duration": 1.0, "label": "region"}]})

    def test_an_audio_only_clip_is_one_clip_entry_with_sound_only(self):
        items = [{"id": "d1", "kind": "clip", "track": "dialogue", "source": "music", "in": "1", "start": 0, "frames": 60}]
        body = self.plan(items, ducks=[], tracks=self.tracks()[2:3], timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0},
                         gaps=[{"start": 0, "end": 60, "why": "sound only"}])
        clip = edit_plan.compile_plan(body)["units"][0]["steps"][0]["clips"]
        self.assertEqual(clip, [{"path": str(self.music), "start": 0.0, "duration": 2.0, "offset": 1.0, "audio_track": 0, "include_audio": True}])


    def test_an_include_group_speed_step_names_the_partner_its_forecast_moves(self):
        """include_group also moves the sound of a merged clip: the step that does it names both items, so a forecast of its event names both."""
        items = [{"id": "v1", "kind": "clip", "track": "picture", "source": "clip", "in": "2", "start": 0, "frames": 30, "group": "g", "speed": 0.5},
                 {"id": "a1", "kind": "clip", "track": "dialogue", "source": "clip", "in": "2", "start": 0, "frames": 30, "group": "g", "speed": 0.5}]
        body = self.plan(items, sources=[self.source(self.clip, "clip", "20")], ducks=[], timeline={"rate": "30/1", "length": 30, "width": 640, "height": 360, "origin": 0})
        unit = edit_plan.compile_plan(body)["units"][0]
        step = next(i for i, record in enumerate(unit["steps"]) if record["action"] == "set_event_speed")
        self.assertTrue(unit["steps"][step]["include_group"])
        self.assertEqual(unit["step_items"][step], ["v1", "a1"])
        # the preview lists the partner's sound event, changed by that step (VEGAS reply shape: listed events with their steps)
        result = {"steps": [{"index": step, "status": "ready"}],
                  "events": {"listed": [{"change": "changed", "event_id": "7", "steps": [step], "after": {"start": 0, "duration": 30}}]}}
        self.assertEqual({span["item"] for span in edit_plan._forecast(result, unit)["changes"]}, {"v1", "a1"})


class StoreTests(PlanCase):
    def test_a_valid_plan_is_stored_and_an_invalid_one_leaves_no_document(self):
        before = self.documents("edit_plan")
        plan_id = self.stored()
        self.assertEqual(self.act("validate", id=plan_id)["ok"], True)
        with self.assertRaisesRegex(ToolError, "Nothing was stored"):
            self.act("store", plan=self.plan(self.items() + [dict(self.items()[0])]))
        self.assertEqual(sorted(self.documents("edit_plan")), sorted(before + [plan_id]))

    def test_a_new_version_supersedes_and_a_superseded_plan_is_not_worked_on(self):
        first = self.stored()
        second = self.act("store", plan=self.plan(title="Version two"), supersedes=first)["id"]
        with self.assertRaisesRegex(ToolError, "superseded by"):
            self.act("compile", id=first)
        self.assertTrue(self.act("validate", id=second)["ok"])

    def test_a_changed_source_is_named_as_stale_before_anything_runs(self):
        plan_id = self.stored()
        self.clip.write_bytes(b"changed after the plan was stored, to a new length")
        reply = self.act("validate", id=plan_id)
        self.assertFalse(reply["ok"])
        self.assertIn("source_changed", [problem["code"] for problem in reply["problems"]])
        self.assertTrue(any(entry["input"] == "clip" for entry in reply["stale"]))

    def test_a_plan_from_a_story_needs_its_size_and_takes_identity_from_the_index(self):
        with self.assertRaisesRegex(ToolError, "needs title, width and height"):
            self.act("store", story="story0001")
        self.index_source("src_0123456789ab", self.clip, "a" * 64)
        story = {"brief": "brief0001", "timeline": {"rate": "30/1", "length": 180}, "sequences": [{"id": "s1", "start": 0, "end": 180, "role": "hook"}],
                 "order": [{"candidate": "cand_0123456789ab", "source": "src_0123456789ab", "in": "2", "sequence": "s1", "start": 0, "frames": 180,
                            "why": "reveal"}], "discarded": [], "unresolved": ["a moment with no label"]}
        from cutbridge.direction import put_server
        brief = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": self.ws,
                                 "document": {"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided"}})["id"]
        story.update(brief=brief, structure=[{"id": "s1", "role": "hook", "preferred": 6}], curve=[], status="partial")
        story["sequences"][0].update(min=180, preferred=180, max=180, filled=180)
        sid = put_server(Workspace(self.folder, self.bridge.home), "story", story, None)["id"]
        reply = self.act("store", story=sid, title="Trailer", width=640, height=360)
        document = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": self.ws, "id": reply["id"]})["document"]
        self.assertEqual(document["inputs"], {"brief": brief, "story": sid})
        self.assertIn("unresolved in the story: a moment with no label", document["exceptions"])
        picture, sound = document["items"]
        self.assertEqual((picture["track"], picture["source"], sound["track"]), ("picture", "src_0123456789ab", "sound"))
        self.assertEqual([picture[key] for key in ("source", "in", "start", "frames", "group", "sequence")],
                         [sound[key] for key in ("source", "in", "start", "frames", "group", "sequence")])     # a clip keeps its own sound
        self.assertEqual([track["key"] for track in document["tracks"]], ["picture", "sound"])
        self.assertEqual((document["sources"][0]["sha256"], document["sources"][0]["duration"], document["sources"][0]["has_video"]),
                         ("a" * 64, "20", True))

    def test_only_a_source_whose_sound_runs_with_its_picture_gives_its_sound(self):
        clip = {"id": "s001", "kind": "clip", "track": "picture", "source": "a", "in": "0", "start": 0, "frames": 30}
        for source, count in (({"has_audio": True, "rate": "30/1", "audio_start": "0", "video_start": "0"}, 2), ({"has_audio": False}, 1),
                              ({"has_audio": True, "rate": "30/1", "audio_start": "1/2", "video_start": "0"}, 1)):   # half a second late: placed by hand
            with self.subTest(source=source):
                self.assertEqual(len(edit_plan.ride([dict(clip)], {"a": source})), count)

    def test_a_story_source_the_index_holds_as_changed_is_refused(self):
        self.index_source("src_0123456789ab", self.clip, "a" * 64)
        with open_index(Workspace(self.folder, self.bridge.home)) as index, index.write() as conn:
            conn.execute("UPDATE sources SET replaced_by='src_fedcba987654' WHERE id='src_0123456789ab'")
        story = {"brief": "brief0001", "timeline": {"rate": "30/1", "length": 180}, "sequences": [{"id": "s1", "start": 0, "end": 180, "role": "hook"}],
                 "order": [{"candidate": "cand_0123456789ab", "source": "src_0123456789ab", "in": "2", "sequence": "s1", "start": 0, "frames": 180,
                            "why": "reveal"}], "discarded": [], "unresolved": []}
        with patch.object(Call, "document", return_value=(story, {})), self.assertRaisesRegex(ToolError, "changed in the media index"):
            self.act("store", story="story0001", title="Trailer", width=640, height=360)
        self.assertEqual(self.documents("edit_plan"), [])


class ConnectorTests(PlanCase):
    def test_continuation_requires_the_same_session_and_a_revision_someone_looked_at(self):
        pid = self.stored()
        self.assertEqual(self.approve(pid, 0, self.act("preview", id=pid, unit=0))["state"], "completed")
        with patch(__name__ + ".TOKEN", "e" * 32), self.assertRaisesRegex(ToolError, "not the project session the preceding unit"):
            self.act("preview", id=pid, unit=1)
        left = self.vegas.revision()
        self.vegas.seed(self.clip, start=12, duration=2)             # the person adds a clip by hand
        now = self.vegas.revision()
        for seen in ({}, {"after_change": left}):
            with self.assertRaisesRegex(ToolError, f"changed after the preceding unit.*after_change {now}"):
                self.act("preview", id=pid, unit=1, **seen)
        self.assertEqual(self.vegas.sent.count("batch"), 1)
        preview = self.act("preview", id=pid, unit=1, after_change=now)
        self.assertEqual(self.approve(pid, 1, preview)["state"], "completed")
        self.assertEqual(self.vegas.sent.count("batch"), 2)

    def test_a_project_saved_between_two_units_goes_on(self):
        self.vegas.project_path = None                               # never saved before
        pid = self.stored()
        self.assertEqual(self.approve(pid, 0, self.act("preview", id=pid, unit=0))["state"], "completed")
        self.vegas.project_path = str(self.edit / "saved.veg")
        self.assertEqual(self.approve(pid, 1, self.act("preview", id=pid, unit=1))["state"], "completed")

    def test_a_long_recording_is_not_read_again_before_each_unit(self):
        source = {"key": "clip", "path": str(self.clip), "bytes": self.clip.stat().st_size, "modified_ns": str(self.clip.stat().st_mtime_ns), "sha256": "0" * 64}
        self.assertEqual(len(list(edit_plan._content_changes({"sources": [source]}))), 1)
        with patch.object(edit_plan, "HASH_BYTES", source["bytes"] - 1), patch.object(edit_plan.media, "file_sha256") as hashed:
            self.assertEqual(list(edit_plan._content_changes({"sources": [source]})), [])
        hashed.assert_not_called()

    def test_changed_revision_on_an_event_page_never_completes_the_unit(self):
        pid = self.stored()
        preview = self.act("preview", id=pid, unit=0)
        original = self.vegas._project

        def changed(params):
            result = original(params)
            if "event_ids" in params:
                result["revision"] = "d" * 16
            return result
        with patch.object(self.vegas, "_project", side_effect=changed):
            self.assertEqual(self.approve(pid, 0, preview)["state"], "unknown")
        self.assertEqual(self.vegas.sent.count("batch"), 1)

    def test_declarations_require_current_documents_index_and_live_protection(self):
        pid = self.stored()
        self.index_source("src_0123456789ab", self.clip, "a" * 64)
        for inputs in ({"story": "missing"}, {"brief": pid}, {"index_generation": "unknown"}):
            with self.assertRaisesRegex(ToolError, "stale_input"):
                self.stored(self.plan(inputs=inputs))
        protected = self.stored(self.plan(protections=["missing_lock"]))
        with self.assertRaisesRegex(ToolError, "protection"):
            self.act("preview", id=protected, unit=0)
        self.assertNotIn("preview_batch", self.vegas.sent)
        self.assertNotIn("batch", self.vegas.sent)

    def test_same_size_and_time_replacement_after_preview_blocks_apply_even_with_index(self):
        sha = hashlib.sha256(self.clip.read_bytes()).hexdigest()
        self.index_source("src_" + sha[:12], self.clip, sha)
        plan = self.plan()
        plan["sources"][0]["sha256"] = sha
        pid = self.stored(plan)
        preview = self.act("preview", id=pid, unit=0)
        stat = self.clip.stat()
        self.clip.write_bytes(b"x" * stat.st_size)
        os.utime(self.clip, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertFalse(self.act("validate", id=pid)["ok"])
        with self.assertRaisesRegex(ToolError, "SHA-256"):
            self.approve(pid, 0, preview)
        self.assertNotIn("batch", self.vegas.sent)

    def test_two_units_run_in_order_read_back_and_never_run_twice(self):
        plan_id = self.stored()
        self.assertEqual([unit["state"] for unit in self.act("status", id=plan_id)["units"]], ["ready", "blocked"])
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        self.assertEqual((receipt["state"], receipt["unit"], self.vegas.sent.count("batch")), ("completed", 0, 1))
        self.assertEqual([unit["state"] for unit in self.act("status", id=plan_id)["units"]], ["completed", "ready"])
        self.approve(plan_id, 1, self.act("preview", id=plan_id, unit=1))
        self.assertEqual(self.vegas.sent.count("batch"), 2)
        self.assertEqual(self.act("status", id=plan_id)["next"], "every unit is completed and read back")
        with self.assertRaisesRegex(ToolError, "already submitted|is completed|completed"):
            self.approve(plan_id, 0, {"preview_id": "0" * 32}, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 2)

    def test_the_unit_binds_the_events_it_made_from_event_ids(self):
        plan_id = self.stored()
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        bound = self.execution(receipt)["bindings"]["items"]
        self.assertEqual(sorted(bound), ["a1", "m1", "v1", "v2"])
        self.assertEqual(len(set(bound.values())), 4)
        tracks = {t["id"]: t["type"] for t in self.vegas.tracks}
        self.assertEqual(tracks[self.vegas.events[bound["a1"]]["track"]], "audio")
        self.assertEqual(tracks[self.vegas.events[bound["v1"]]["track"]], "video")
        self.assertEqual(self.vegas.events[bound["m1"]]["path"], str(self.music))
        self.assertEqual(self.vegas.events[bound["v2"]]["playback_rate"], 2.0)

    def test_a_plan_with_every_kind_of_item_and_step_completes_on_the_real_reply_shape(self):
        # add_generated answers one event_id, not an event_ids list: a title and a solid must bind and read back, not turn unknown.
        items = self.items() + [{"id": "s1", "kind": "solid", "track": "titles", "start": 0, "frames": 30}]
        items[0] = {**items[0], "effects": [{"plugin": "Glow"}], "crop": [{"frame": 0, "x": 0, "y": 0, "width": 640, "height": 360}],
                    "fade_in": {"frames": 9, "transition": "Cross Fade"}}
        body = self.plan(items, markers=[{"frame": 30, "label": "beat"}],
                         envelopes=[{"track": "music", "points": [{"frame": 0, "volume_db": 0}, {"frame": 90, "volume_db": -6}]}])
        plan_id = self.stored(body)
        total = self.act("compile", id=plan_id)["total"]
        bound = {}
        for unit in range(total):
            receipt = self.approve(plan_id, unit, self.act("preview", id=plan_id, unit=unit))
            self.assertEqual(receipt["state"], "completed", f"unit {unit}")
            bound.update(self.execution(receipt)["bindings"]["items"])
        self.assertTrue({"v1", "a1", "v2", "m1", "t1", "s1"} <= set(bound))

    def test_the_timeline_holds_what_the_plan_says(self):
        plan_id = self.stored()
        self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        fields = sorted((e["start"], e["duration"], e["offset"], e["playback_rate"], e["fade_out"]) for e in self.vegas.events.values())
        self.assertIn((0.0, 3.0, 2.0, 1.0, 0.5), fields)     # the video of v1, with its planned fade
        self.assertIn((3.0, 2.0, 5.0, 2.0, 0.0), fields)     # v2 at speed 2: two seconds of timeline, four of source
        self.assertIn((0.0, 6.0, 0.0, 1.0, 0.0), fields)     # the music, from the start of the music file

    def test_a_partial_forecast_needs_the_authorization_to_say_so(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.assertEqual((preview["verdict"], preview["forecast"]["unverified_total"]), ("partial", 3))
        self.assertEqual([row["items"] for row in preview["forecast"]["steps"] if row["step"] == 0], [["v1", "a1", "v2", "m1"]])
        with self.assertRaisesRegex(ToolError, "partial.*partial_ok"):
            self.approve(plan_id, 0, preview, wait=0, authorization={"by": "user", "text": "Approved in chat."})
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        receipt = self.approve(plan_id, 0, preview, authorization={"by": "user", "text": "Approved; the media is not in the pool yet.", "partial_ok": True})
        self.assertEqual(receipt["state"], "completed")
        self.assertEqual(self.execution(receipt)["verdict"], "partial")

    def test_a_solid_is_black_unless_the_plan_gives_its_colour(self):
        def colour(**item):
            body = self.plan(items=[{"id": "gap", "kind": "solid", "track": "picture", "start": 0, "frames": 60, **item}])
            body.update(ducks=[], envelopes=[], markers=[], tracks=[track for track in body["tracks"] if track["key"] == "picture"], timeline={**body["timeline"], "length": 60})
            plan_id = self.stored(body)
            total = self.act("compile", id=plan_id)["total"]
            steps = [step for unit in range(total) for step in self.act("compile", id=plan_id, unit=unit)["unit_detail"]["steps"]]
            return next(step for step in steps if step["action"] == "add_generated")["parameters"]
        self.assertEqual(colour(), [{"name": "Color", "color": [0, 0, 0, 1]}])       # VEGAS alone would draw white
        self.assertEqual(colour(color=[1, 0.5, 0]), [{"name": "Color", "color": [1, 0.5, 0]}])

    def test_a_plan_that_only_changes_existing_events_has_no_picture_to_cover_and_its_guards_come_with_the_preview(self):
        event = self.vegas.seed(self.clip, 0.0, 4.0)
        body = {"title": "Softer", "purpose": "change", "timeline": {"rate": "30/1", "length": 120, "width": 1920, "height": 1080}, "sources": [], "tracks": [],
                "items": [], "inputs": {}, "changes": [{"id": "c1", "step": {"action": "edit_event", "event_id": event, "fade_in": 0.5}, "why": "soften"}]}
        plan_id = self.stored(body)
        preview = self.act("preview", id=plan_id)
        self.assertEqual((preview["project_token"], preview["revision"]), (TOKEN, self.vegas.revision()))
        self.assertEqual(self.approve(plan_id, 0, preview)["state"], "completed")
        self.assertEqual(self.vegas.events[event]["fade_in"], 0.5)

    def test_the_forecast_names_each_changed_span_by_the_item_that_made_it(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        spans = {(c["item"], c["start"], c["end"]) for c in preview["forecast"]["changes"] if c["change"] == "created"}
        self.assertEqual(spans, {("v1", 0.0, 3.0), ("a1", 0.0, 3.0), ("v2", 3.0, 5.0), ("m1", 0.0, 6.0)})
        self.assertEqual(preview["forecast"]["events"]["created"], 4)

    def test_a_policy_violation_and_an_introduced_issue_name_their_items(self):
        plan_id = self.stored()
        self.vegas.policy = {"state": "enforced", "eligible": False,
                             "violations": [{"rule": "r1", "mode": "locked", "step": 0, "axis": "timing", "event_id": "$0.0", "message": "moves a locked clip"}]}
        self.vegas.issues = [{"step": 2, "kind": "overlap", "note": "two events share the lane"}]
        preview = self.act("preview", id=plan_id, unit=0)
        self.assertEqual((preview["forecast"]["violations"][0]["items"], preview["forecast"]["violations"][0]["rule"]), (["v1", "a1", "v2", "m1"], "r1"))
        self.assertEqual((preview["forecast"]["issues"][0]["items"], preview["forecast"]["issues_total"]), (["v2"], 1))
        first = preview["forecast"]["first_violation"]   # the blocking fact: rule, first step, what it affects, and the way out
        self.assertEqual((first["rule"], first["step"], first["event"], first["items"]), ("r1", 0, "$0.0", ["v1", "a1", "v2", "m1"]))
        alternatives = preview["forecast"]["alternatives"]
        self.assertTrue(any("Move the change after the protected range" in text for text in alternatives))
        self.assertTrue(any("exception for r1" in text for text in alternatives))
        with self.assertRaisesRegex(ToolError, "not eligible"):
            self.approve(plan_id, 0, preview, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_an_echoed_preview_id_that_differs_is_refused_and_stores_nothing(self):
        plan_id = self.stored()
        before = self.documents("preview")
        self.vegas.echo = "0" * 32
        with self.assertRaisesRegex(ToolError, "preview id differs"):
            self.act("preview", id=plan_id, unit=0)
        self.assertEqual(self.documents("preview"), before)

    def test_a_protection_exception_keeps_the_preview_and_reaches_the_edit(self):
        plan_id = self.stored()
        exception = "ex_0123456789ab"
        auth = {"by": "user", "text": "Approved in chat.", "partial_ok": True}
        preview = self.act("preview", id=plan_id, unit=0)   # the forecast comes first: the person gives the exception after reading it
        self.assertEqual(preview["preview_id"], self.act("preview", id=plan_id, unit=0, protection_exception=exception)["preview_id"])
        # This connector enforces nothing: the Bridge's guard stands in for an enforcing one that accepts the exception.
        with patch("cutbridge.protection.guard", side_effect=lambda bridge, action, params, status: params):
            receipt = self.act("apply", default_wait=10, id=plan_id, unit=0, preview_id=preview["preview_id"], project_token=TOKEN,
                               expected_revision=self.vegas.revision(), authorization=auth, protection_exception=exception)
        self.assertEqual(receipt["state"], "completed")
        sent = [r for r in self.vegas.received if not r["dry"]][-1]
        self.assertEqual(sent["protection_exception"], exception)
        self.assertEqual(self.execution(receipt)["protection_exception"], exception)

    def test_an_exception_the_bridge_refuses_before_queueing_is_refused_and_can_be_tried_again(self):
        plan_id = self.stored()
        auth = {"by": "user", "text": "Approved in chat.", "partial_ok": True}
        preview = self.act("preview", id=plan_id, unit=0, protection_exception="ex_0123456789ab")
        with self.assertRaisesRegex(ToolError, "was not run"):
            self.act("apply", default_wait=0, id=plan_id, unit=0, preview_id=preview["preview_id"], project_token=TOKEN,
                     expected_revision=self.vegas.revision(), authorization=auth, protection_exception="ex_0123456789ab")
        self.assertEqual((self.vegas.sent.count("batch"), self.act("status", id=plan_id)["units"][0]["state"]), (0, "refused"))
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        self.assertEqual(receipt["state"], "completed")

    def test_a_stale_preview_is_refused_and_nothing_is_sent(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.vegas.bump()
        with self.assertRaisesRegex(ToolError, "changed since the preview|another project state"):
            self.act("apply", default_wait=0, id=plan_id, unit=0, preview_id=preview["preview_id"], project_token=TOKEN,
                     expected_revision=self.vegas.revision(), authorization={"by": "user", "text": "ok", "partial_ok": True})
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_two_applies_of_one_unit_at_once_run_it_once(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        results = []

        def apply():
            try:
                results.append(self.approve(plan_id, 0, preview, wait=10))
            except ToolError as error:
                results.append(error)
        workers = [threading.Thread(target=apply) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(self.vegas.sent.count("batch"), 1)
        self.assertEqual(sum(isinstance(result, ToolError) for result in results), 1)
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)

    def test_a_preview_of_one_open_project_is_refused_when_another_project_is_open(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.assertNotEqual(preview["verdict"], "blocked")
        self.vegas.project_path = str(self.root / "other.veg")
        with self.assertRaisesRegex(ToolError, "another project"):
            self.approve(plan_id, 0, preview, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        self.vegas.project_path = str(self.root / "main.veg")
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        self.assertEqual(self.execution(receipt)["project_path"], str(self.root / "main.veg"))

    def test_an_edited_source_makes_an_earlier_preview_unusable(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.clip.write_bytes(b"edited after the preview, to another length of bytes")
        with self.assertRaisesRegex(ToolError, "outdated"):
            self.approve(plan_id, 0, preview, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_a_failure_after_the_first_unit_blocks_the_rest(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.vegas.fail = "add_clips"   # the connector fails the batch after a clean forecast
        receipt = self.approve(plan_id, 0, preview)
        self.assertEqual(receipt["state"], "failed")
        self.assertEqual(self.vegas.events, {})
        self.assertEqual([unit["state"] for unit in self.act("status", id=plan_id)["units"]], ["failed", "blocked"])
        self.vegas.fail = None
        with self.assertRaisesRegex(ToolError, "Unit 0 is not completed"):
            self.approve(plan_id, 1, {"preview_id": "0" * 32}, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 1)

    def test_a_failure_at_the_last_step_of_a_unit_undoes_the_whole_unit(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.vegas.fail = "set_event_speed"          # the last step of unit 0: the clips before it must not remain
        receipt = self.approve(plan_id, 0, preview)
        self.assertEqual((receipt["state"], self.vegas.events, self.vegas.tracks), ("failed", {}, []))
        execution = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": self.ws, "id": receipt["execution"]})
        self.assertIn("rollback: requested", json.dumps(execution))

    def test_a_failed_batch_that_left_its_changes_is_unknown_not_failed(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.vegas.fail = "set_event_speed"
        self.vegas.leave = True
        receipt = self.approve(plan_id, 0, preview)
        self.assertEqual(receipt["state"], "unknown")
        self.assertIn("NOT at its revision", self.execution(receipt)["error"])
        self.assertEqual(self.act("status", id=plan_id)["units"][0]["state"], "unknown")
        with self.assertRaisesRegex(ToolError, "already submitted"):
            self.approve(plan_id, 0, preview, wait=0)

    def test_a_timeout_is_reconciled_by_polling_and_never_resubmitted(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        self.vegas.hold = {"batch"}
        receipt = self.approve(plan_id, 0, preview, wait=0)
        self.assertEqual(receipt["state"], "submitted")
        self.assertEqual(self.act("reconcile", execution=receipt["execution"])["state"], "submitted")
        self.vegas.hold = set()
        final = self.wait_for("reconcile", lambda reply: reply["state"] == "completed", execution=receipt["execution"])
        self.assertEqual((final["state"], final["job_id"]), ("completed", receipt["job_id"]))
        self.assertEqual(self.vegas.sent.count("batch"), 1)
        self.assertEqual(self.act("reconcile", execution=receipt["execution"])["next"], "terminal: nothing to poll")

    def test_a_batch_that_ran_while_vegas_cannot_be_read_stays_open_until_it_can(self):
        # Seen on VEGAS: the first clip of a three-hour file makes it build peaks for minutes, during which no job is answered.
        plan_id = self.stored()
        preview, answer = self.act("preview", id=plan_id, unit=0), self.vegas._answer

        def busy_after(request):
            if request["action"] == "batch":
                self.vegas.hold = {"get_project"}
            return answer(request)
        self.vegas._answer = busy_after
        with patch.object(edit_plan, "READ_WAIT", 0.2):
            receipt = self.approve(plan_id, 0, preview)
            self.assertEqual(receipt["state"], "submitted")
            self.assertIn("busy", self.act("reconcile", execution=receipt["execution"])["next"])
        self.vegas.hold = set()
        final = self.wait_for("reconcile", lambda reply: reply["state"] == "completed", execution=receipt["execution"])
        self.assertEqual((final["state"], self.vegas.sent.count("batch")), ("completed", 1))

    def test_a_fresh_process_resumes_from_the_stored_identifiers_alone(self):
        plan_id = self.stored()
        self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        code = ("import json, sys\nsys.path.insert(0, %r)\nfrom pathlib import Path\nfrom cutbridge.bridge import Bridge\n"
                "bridge = Bridge(Path(%r))\nprint(json.dumps(bridge.call('cutbridge_edit_plan', {'action': 'status', 'workspace': %r, "
                "'request': {'id': %r}})))\n") % (str(ROOT), str(self.bridge.home), self.ws, plan_id)
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stderr)
        reply = json.loads(done.stdout)
        self.assertEqual([unit["state"] for unit in reply["units"]], ["completed", "ready"])
        self.assertTrue(reply["next"].startswith("preview unit 1"))

    def test_a_blocked_forecast_names_the_items_of_the_blocked_step(self):
        forecast = edit_plan._forecast({"blocked_step": {"index": 0}, "issues": {"introduced_total": 73, "introduced": [{}]},
                                        "policy": {"count": 44, "violations": [{}]}}, {"step_items": [["a"]], "creates": {}})
        self.assertEqual((forecast["blocked"]["items"], forecast["issues_total"], forecast["violations_total"]), (["a"], 73, 44))
        plan_id = self.stored()
        self.vegas.fail = "add_clips"
        preview = self.act("preview", id=plan_id, unit=0)
        self.assertEqual(preview["verdict"], "blocked")
        self.assertEqual(preview["forecast"]["blocked"]["items"], ["v1", "a1", "v2", "m1"])
        self.vegas.fail = None
        with self.assertRaisesRegex(ToolError, "blocked"):
            self.approve(plan_id, 0, preview, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_every_refusal_before_the_request_is_written_says_that_nothing_was_queued(self):
        import inspect
        source = inspect.getsource(Bridge.submit).split("write_json(target", 1)[0]
        refusals = source.split("raise ToolError(")[1:]
        self.assertGreater(len(refusals), 8)
        for refusal in refusals:   # the words an execution is recorded by: without them a unit that never left would stay "unknown"
            self.assertIn("Nothing was queued", refusal.split("\n            if ", 1)[0], refusal[:120])

    def test_a_submission_refused_before_queueing_is_tried_again_and_a_lost_one_never_is(self):
        real = Bridge.submit
        for error, state in ((ToolError("VEGAS connector is offline. Nothing was queued."), "refused"), (OSError("the mailbox vanished"), "unknown")):
            with self.subTest(state=state):
                before = self.vegas.sent.count("batch")
                plan_id = self.stored(self.plan(self.items(), title=state))
                preview = self.act("preview", id=plan_id, unit=0)

                def refuse(bridge, action, params, busy_wait=0.0, error=error):
                    if action == "batch":
                        raise error
                    return real(bridge, action, params, busy_wait)
                expected = "was not run" if state == "refused" else "outcome is unknown"
                with patch.object(Bridge, "submit", refuse), self.assertRaisesRegex(ToolError, expected) as raised:
                    self.approve(plan_id, 0, preview, wait=0)
                self.assertEqual(self.act("status", id=plan_id)["units"][0]["state"], state)
                next_step = self.act("status", id=plan_id)["next"]
                self.assertIn("preview it again" if state == "refused" else "no recorded job", next_step)
                self.assertEqual(self.vegas.sent.count("batch"), before)
                if state == "refused":
                    execution = re.search(r"\(execution ([0-9a-f]+)\)", str(raised.exception)).group(1)
                    self.assertEqual(self.act("reconcile", execution=execution)["state"], "refused")
                    receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0), wait=10)
                    self.assertEqual((receipt["state"], self.vegas.sent.count("batch")), ("completed", before + 1))
                else:
                    with self.assertRaisesRegex(ToolError, "already submitted"):
                        self.approve(plan_id, 0, preview, wait=0)
                    self.assertEqual(self.vegas.sent.count("batch"), before)

    def test_a_policy_authorization_needs_the_brief_gate_to_allow_the_unit(self):
        brief = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": self.ws,
                                                         "document": {"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "autonomous"}})["id"]
        plan_id = self.stored(self.plan(self.items(), inputs={"brief": brief}))
        preview = self.act("preview", id=plan_id, unit=0)
        policy = {"by": "policy", "text": "unattended unit under the agreed policy", "policy": "policy_a", "partial_ok": True}
        with patch("cutbridge.brief.gate", create=True, return_value={"allowed": False, "why": "the brief forbids it", "needs": ["user"]}):
            with self.assertRaisesRegex(ToolError, "does not allow unit 0"):
                self.approve(plan_id, 0, preview, wait=0, authorization=policy)
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        seen = []

        def allow(document, decision):
            seen.append(decision)
            return {"allowed": True, "why": "", "needs": []}
        with patch("cutbridge.brief.gate", create=True, side_effect=allow):
            receipt = self.approve(plan_id, 0, preview, wait=10, authorization=policy)
        self.assertEqual((receipt["state"], self.vegas.sent.count("batch")), ("completed", 1))
        self.assertEqual(seen[0], "structure")   # the unit's own decision comes before any the Bridge asks for the send

    def test_the_real_brief_gate_refuses_a_policy_unit_while_media_may_not_be_viewed(self):
        brief = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": self.ws,
                                                         "document": {"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "autonomous"}})["id"]
        plan_id = self.stored(self.plan(self.items(), inputs={"brief": brief}))
        preview = self.act("preview", id=plan_id, unit=0)
        with self.assertRaisesRegex(ToolError, "does not allow unit 0 under policy policy_a \\(structure\\)"):
            self.approve(plan_id, 0, preview, wait=0, authorization={"by": "policy", "text": "agreed", "policy": "policy_a", "partial_ok": True})
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_planning_actions_never_send_an_edit(self):
        plan_id = self.stored()
        self.act("validate", id=plan_id)
        self.act("compile", id=plan_id, context=CONTEXT)
        self.act("preview", id=plan_id, unit=0)
        self.act("status", id=plan_id)
        self.assertNotIn("batch", self.vegas.sent)
        self.assertEqual(set(self.vegas.sent) - READ_ACTIONS - {"preview_batch"}, set())

    def test_authorization_is_explicit_and_a_policy_must_be_eligible(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        with self.assertRaisesRegex(ToolError, "quote the user's approval"):
            self.approve(plan_id, 0, preview, wait=0, authorization={"by": "user", "text": "   ", "partial_ok": True})
        with self.assertRaisesRegex(ToolError, "names the policy id"):
            self.approve(plan_id, 0, preview, wait=0, authorization={"by": "policy", "text": "ok", "partial_ok": True})
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        self.vegas.policy = {"state": "enforced", "eligible": False, "violations": []}
        blocked = self.act("preview", id=plan_id, unit=0)
        with self.assertRaisesRegex(ToolError, "not eligible"):
            self.approve(plan_id, 0, blocked, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_a_preview_id_names_one_set_of_steps_and_one_plan(self):
        plan_id = self.stored()
        preview = self.act("preview", id=plan_id, unit=0)
        changed = self.items()
        changed[2] = {**changed[2], "speed": 3}
        other = self.stored(self.plan(changed))
        other_preview = self.act("preview", id=other, unit=0)
        self.assertNotEqual(other_preview["preview_id"], preview["preview_id"])
        with self.assertRaisesRegex(ToolError, "No preview"):
            self.approve(plan_id, 0, other_preview, wait=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_a_new_version_with_the_same_steps_never_submits_the_unit_again(self):
        plan_id = self.stored()
        self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        newer = self.act("store", plan=self.plan(title="same edit, new title"), supersedes=plan_id)["id"]
        self.assertEqual(self.act("status", id=newer)["units"][0]["state"], "completed")
        with self.assertRaisesRegex(ToolError, "is completed"):
            self.act("preview", id=newer, unit=0)
        self.assertEqual(self.vegas.sent.count("batch"), 1)

    def test_a_move_of_an_existing_event_is_one_edit_that_reads_back(self):
        existing = self.vegas.seed(self.clip, start=10.0, duration=2.0)
        items = [{"id": "mv1", "kind": "clip", "track": "picture", "source": "clip", "in": "0", "start": 20, "frames": 30, "event_id": existing}]
        plan_id = self.stored(self.plan(items, ducks=[], tracks=self.tracks()[:1], timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0},
                                        gaps=[{"start": 0, "end": 20, "why": "before the move"}, {"start": 50, "end": 60, "why": "after the move"}]))
        preview = self.act("preview", id=plan_id, unit=0)
        self.assertEqual(preview["verdict"], "ready")
        receipt = self.approve(plan_id, 0, preview, authorization={"by": "user", "text": "Approved in chat."})
        self.assertEqual(receipt["state"], "completed")
        self.assertAlmostEqual(self.vegas.events[existing]["start"], 20 / 30, delta=1e-7)   # one 100 ns tick
        self.assertEqual(self.vegas.events[existing]["duration"], 1.0)
        self.assertEqual(self.execution(receipt)["bindings"]["items"], {"mv1": existing})

    def test_a_split_from_changes_runs_and_both_parts_are_on_the_timeline(self):
        existing = self.vegas.seed(self.clip, start=0.0, duration=4.0)
        plan_id = self.stored(self.plan([], ducks=[], tracks=self.tracks()[:1], gaps=[{"start": 0, "end": 180, "why": "changes only"}],
                                        changes=[{"id": "cut1", "step": {"action": "split_event", "event_id": existing, "position": 1.5}, "why": "cut"}]))
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0), authorization={"by": "user", "text": "Approved in chat."})
        self.assertEqual(receipt["state"], "completed")
        self.assertEqual(sorted((e["start"], e["duration"]) for e in self.vegas.events.values()), [(0.0, 1.5), (1.5, 2.5)])

    def test_an_audio_only_clip_binds_its_one_event(self):
        items = [{"id": "d1", "kind": "clip", "track": "dialogue", "source": "music", "in": "1", "start": 0, "frames": 60}]
        plan_id = self.stored(self.plan(items, ducks=[], tracks=self.tracks()[2:3], timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0},
                                        gaps=[{"start": 0, "end": 60, "why": "sound only"}]))
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        bound = self.execution(receipt)["bindings"]["items"]["d1"]
        self.assertEqual(len(self.vegas.events), 1)
        event = self.vegas.events[bound]
        self.assertEqual((event["path"], event["offset"], event["duration"]), (str(self.music), 1.0, 2.0))
        self.assertEqual(self.vegas.events[bound]["track"], [t["id"] for t in self.vegas.tracks if t["type"] == "audio"][0])

    def test_a_readback_within_one_tick_matches_and_a_larger_difference_does_not(self):
        plan_id = self.stored()
        self.vegas.skew = 5e-8
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        self.assertEqual(receipt["state"], "completed")
        second = self.stored(self.plan(title="second"))
        self.vegas.skew = 3e-7
        receipt = self.approve(second, 0, self.act("preview", id=second, unit=0))
        self.assertEqual(receipt["state"], "unknown")
        self.assertIn("readback difference", self.execution(receipt)["error"])

    def test_a_supported_field_the_readback_does_not_report_leaves_the_unit_unknown(self):
        plan_id = self.stored()
        self.vegas.omit = ("duration",)   # the reply names each event but not its length
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        self.assertEqual(receipt["state"], "unknown")   # not verified is not verified as done: the next unit must not run
        self.assertIn("not reported", self.execution(receipt)["error"])

    def test_a_move_that_the_project_does_not_show_is_a_readback_difference(self):
        existing = self.vegas.seed(self.clip, start=10.0, duration=2.0)
        items = [{"id": "mv1", "kind": "clip", "track": "picture", "source": "clip", "in": "0", "start": 20, "frames": 30, "event_id": existing}]
        plan_id = self.stored(self.plan(items, ducks=[], tracks=self.tracks()[:1], timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0},
                                        gaps=[{"start": 0, "end": 20, "why": "before"}, {"start": 50, "end": 60, "why": "after"}]))
        preview = self.act("preview", id=plan_id, unit=0)
        real_batch = self.vegas._batch

        def moved_elsewhere(params, dry):
            reply = real_batch(params, dry)
            if not dry and reply.get("state") == "completed":
                self.vegas.events[existing]["start"] = 12.0
                reply["result"]["revision"] = self.vegas.revision()  # same revision, wrong position
            return reply
        with patch.object(self.vegas, "_batch", side_effect=moved_elsewhere):
            receipt = self.approve(plan_id, 0, preview, authorization={"by": "user", "text": "Approved in chat."})
        self.assertEqual(receipt["state"], "unknown")
        self.assertIn("start", json.dumps(self.execution(receipt)["readback"]))


class ReplyTests(PlanCase):
    def test_compile_pages_its_units_and_names_one_unit_on_request(self):
        plan_id = self.stored()
        reply = self.act("compile", id=plan_id, unit=0)
        self.assertEqual((reply["total"], len(reply["units"])), (2, 2))
        self.assertEqual((reply["unit_detail"]["index"], len(reply["unit_detail"]["steps"])), (0, 3))
        self.assertEqual(reply["units"][0]["steps"], 3)   # the count only: the steps come with unit_detail


def tone(path, seconds, amplitude=0.5):
    """A mono WAV tone of the given length and level, made by FFmpeg (the content of an asset in these tests)."""
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc={amplitude}*sin(2*PI*440*t):d={seconds}:s=44100", "-ac", "1", str(path)], check=True, capture_output=True)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe are not on PATH")
class AssetPlanTests(PlanCase):
    """A plan item that cites an asset decision (lot P): every refusal names the decision, the file and the way out."""

    def setUp(self):
        super().setUp()
        self.library = self.edit / "library"
        self.library.mkdir()
        self.impact = self.library / "impact.wav"
        tone(self.impact, 1)
        self.assets("scan", roots=[str(self.library)])
        self.assets("declare", asset=str(self.impact), by="user", words="Use it.", allowed_contexts=["monetized_video"])
        self.need_id = self.need("impact on the punchline")
        self.decision = self.assets("decide", need=self.need_id, asset=str(self.impact), decision="choose", by="user", words="Choose it.")["id"]

    def assets(self, action, **request):
        return self.bridge.call("cutbridge_assets", {"action": action, "workspace": self.ws, "request": request})

    def need(self, purpose):
        return self.assets("need", plan=self.stored(), kind="sfx", purpose=purpose, window={"start": 0, "end": 30}, context="monetized_video",
                           fallback="no sound")["id"]

    def sfx_plan(self, decision=None, path=None):
        path = path or self.impact
        sfx = {**self.source(path, "sfx", "1", has_video=False), "sha256": digest(path)}
        items = [{"id": "sfx1", "kind": "clip", "track": "dialogue", "source": "sfx", "in": "0", "start": 0, "frames": 30, "asset": decision or self.decision}]
        return self.plan(items, sources=[sfx], ducks=[], timeline={"rate": "30/1", "length": 180, "width": 640, "height": 360, "origin": 0},
                         gaps=[{"start": 0, "end": 180, "why": "sound only"}])

    def codes(self, plan_id):
        return {problem["code"]: problem["message"] for problem in self.act("validate", id=plan_id)["problems"]}

    def test_a_cited_choice_validates_previews_and_applies_once(self):
        plan_id = self.stored(self.sfx_plan())
        self.assertEqual(self.act("validate", id=plan_id)["ok"], True)
        receipt = self.approve(plan_id, 0, self.act("preview", id=plan_id, unit=0))
        self.assertEqual((receipt["state"], self.vegas.sent.count("batch")), ("completed", 1))

    def test_a_file_rejected_for_another_need_blocks_the_items_that_use_it(self):
        plan_id = self.stored(self.sfx_plan())
        self.assets("decide", need=self.need("another need"), asset=str(self.impact), decision="reject", by="agent")
        self.assertIn("asset_rejected", self.codes(plan_id))
        with self.assertRaisesRegex(ToolError, "do not allow.*asset_rejected sfx1"):
            self.act("preview", id=plan_id, unit=0)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_a_file_accepted_without_a_choice_is_undecided_and_blocks_its_items(self):
        plan_id = self.stored(self.sfx_plan())
        self.assets("decide", need=self.need("another need"), asset=str(self.impact), decision="accept_unverified", by="user", words="Accept it.")
        self.assertIn("asset_undecided", self.codes(plan_id))
        with self.assertRaisesRegex(ToolError, "do not allow"):
            self.act("preview", id=plan_id, unit=0)

    def test_a_newer_decision_supersedes_the_cited_one_and_a_new_version_can_cite_it(self):
        plan_id = self.stored(self.sfx_plan())
        newer = self.assets("decide", need=self.need_id, asset=str(self.impact), decision="choose", by="user", words="again")["id"]
        problems = self.codes(plan_id)
        self.assertIn("asset_superseded", problems)
        self.assertIn(newer, problems["asset_superseded"])
        second = self.act("store", plan=self.sfx_plan(newer), supersedes=plan_id)["id"]
        self.assertTrue(self.act("validate", id=second)["ok"])
        receipt = self.approve(second, 0, self.act("preview", id=second, unit=0))
        self.assertEqual((receipt["state"], self.vegas.sent.count("batch")), ("completed", 1))

    def test_a_file_changed_since_its_decision_is_named_and_not_previewed(self):
        old = digest(self.impact)
        tone(self.impact, 1.0, amplitude=0.25)          # other bytes under the same name
        plan = self.sfx_plan()                          # size and time are read again, so the source identity matches the file now
        plan["sources"][0]["sha256"] = old              # while the plan still names the digest that was decided
        renewed = self.stored(plan)
        self.assertIn("asset_changed", self.codes(renewed))
        with self.assertRaisesRegex(ToolError, "asset_changed"):
            self.act("preview", id=renewed, unit=0)

    def test_an_item_that_uses_another_file_than_the_decided_one_is_refused(self):
        other = self.library / "other.wav"
        tone(other, 1, amplitude=0.3)
        plan_id = self.stored(self.sfx_plan(path=other))   # the decision names impact.wav
        self.assertIn("asset_other_file", self.codes(plan_id))
        with self.assertRaisesRegex(ToolError, "asset_other_file"):
            self.act("preview", id=plan_id, unit=0)

    def test_a_choice_no_longer_eligible_for_its_context_stops_an_apply_already_previewed(self):
        plan_id = self.stored(self.sfx_plan())
        preview = self.act("preview", id=plan_id, unit=0)
        self.assets("declare", asset=str(self.impact), by="user", words="Preview only.", allowed_contexts=["private_preview"])
        self.assertIn("asset_ineligible", self.codes(plan_id))
        with self.assertRaisesRegex(ToolError, "not eligible for need"):
            self.approve(plan_id, 0, preview)
        self.assertEqual(self.vegas.sent.count("batch"), 0)


class PolicyTests(PlanCase):
    """Authorization by policy (point 5): a build unit under an autonomous brief with the user's delegation, and nothing else."""
    POLICY = {"by": "policy", "text": "agreed build policy", "policy": "policy_a", "partial_ok": True}

    def brief(self, mode="autonomous", delegations=()):
        document = {"cutbridge_doc": {"type": "brief", "version": 2}, "mode": mode, "delegations": list(delegations)}
        if getattr(self, "live", None):   # one live brief per workspace: a second root names the unsealed one it replaces
            document["supersedes"] = self.live
        self.live = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": self.ws, "document": document})["id"]
        return self.live

    def build(self, brief, items=None, **fields):
        return self.stored(self.plan(self.items() if items is None else items, inputs={"brief": brief}, **fields))

    def delegation(self, what="structure"):
        return {"what": what, "by": "user", "text": "Build the cut yourself."}

    def apply_by_policy(self, plan_id, unit=0):
        return self.approve(plan_id, unit, self.act("preview", id=plan_id, unit=unit), wait=10, authorization=self.POLICY)

    def test_an_autonomous_brief_with_the_users_delegation_applies_a_build_unit(self):
        plan_id = self.build(self.brief(delegations=[self.delegation()]))
        receipt = self.apply_by_policy(plan_id)
        self.assertEqual((receipt["state"], self.vegas.sent.count("batch")), ("completed", 1))

    def test_without_the_users_delegation_or_in_another_mode_a_build_unit_does_not_apply(self):
        for mode, delegations, why in (("autonomous", (), "structure"), ("guided", [self.delegation()], "structure")):
            brief = self.brief(mode=mode, delegations=delegations)   # each brief is the newest when its plan is built
            plan_id = self.build(brief)
            with self.subTest(mode=why, brief=brief), self.assertRaisesRegex(ToolError, f"does not allow unit 0 under policy policy_a \\({why}\\)"):
                self.apply_by_policy(plan_id)
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_a_protected_change_never_applies_by_policy_even_with_a_delegation(self):
        exception = "ex_0123456789ab"
        reached = {"state": "enforced", "eligible": False, "count": 1, "rules": ["lock"], "violations": [{"rule": "lock", "mode": "locked", "step": 0, "axis": "timing", "message": "reached"}]}
        self.vegas.policy = {**reached, "exception": {"id": exception, "covers": True, "detail": None}}
        plan_id = self.build(self.brief(delegations=[self.delegation()]))
        preview = self.act("preview", id=plan_id, unit=0, protection_exception=exception)
        ask = dict(id=plan_id, unit=0, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"], protection_exception=exception)
        with self.assertRaisesRegex(ToolError, "does not allow unit 0 under policy policy_a \\(protected_change\\)"):
            self.act("apply", authorization=self.POLICY, **ask)
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        self.assertIn(self.act("apply", authorization={"by": "user", "text": "Yes, this once.", "partial_ok": True}, **ask)["state"], ("submitted", "completed"))
        self.vegas.policy = {**reached, "exception": {"id": exception, "covers": False, "detail": "already used"}}
        other = self.build(self.brief(delegations=[self.delegation()]))
        preview = self.act("preview", id=other, unit=0, protection_exception=exception)
        with self.assertRaisesRegex(ToolError, "protected range is reached"):
            self.act("apply", id=other, unit=0, preview_id=preview["preview_id"], project_token=preview["project_token"], expected_revision=preview["revision"],
                     protection_exception=exception, authorization={"by": "user", "text": "Again.", "partial_ok": True})

    def test_a_unit_that_stays_outside_the_protected_ranges_is_not_a_protected_change(self):
        self.vegas.policy = {"state": "enforced", "eligible": True, "count": 0, "rules": [], "violations": []}
        self.assertEqual(self.apply_by_policy(self.build(self.brief(delegations=[self.delegation()])))["state"], "completed")

    def test_a_unit_that_changes_an_event_already_on_the_timeline_is_a_revision(self):
        existing = self.vegas.seed(self.clip, start=10.0, duration=2.0)
        items = [{"id": "mv1", "kind": "clip", "track": "picture", "source": "clip", "in": "0", "start": 20, "frames": 30, "event_id": existing}]
        plan_id = self.build(self.brief(delegations=[self.delegation()]), items, ducks=[], tracks=self.tracks()[:1],
                             timeline={"rate": "30/1", "length": 60, "width": 640, "height": 360, "origin": 0},
                             gaps=[{"start": 0, "end": 20, "why": "before"}, {"start": 50, "end": 60, "why": "after"}])
        with self.assertRaisesRegex(ToolError, "does not allow unit 0 under policy policy_a \\(revision\\)"):
            self.apply_by_policy(plan_id)
        self.assertEqual(self.vegas.sent.count("batch"), 0)


    def test_a_repair_unit_applies_under_the_users_repair_delegation(self):
        # The brief decides a repair unit as "repair" (the delegation for repair), not as a build revision: the gate is reached and allows it.
        plan_id = self.build(self.brief(delegations=[self.delegation("repair")]), purpose="repair")
        self.assertEqual(self.apply_by_policy(plan_id)["state"], "completed")

    def test_the_decision_of_a_repair_unit_is_repair_unless_it_is_protected(self):
        body, unit = {"purpose": "repair", "items": [], "changes": []}, {"step_items": [["v1"]]}
        self.assertEqual(edit_plan._decision(body, unit, False), "repair")
        self.assertEqual(edit_plan._decision(body, unit, True), "protected_change")

    def test_an_apply_records_its_authorization_as_reported_by_the_agent(self):
        receipt = self.apply_by_policy(self.build(self.brief(delegations=[self.delegation()])))
        document = self.execution(receipt)
        self.assertEqual((document["reported_by"], document["authorized"]["by"]), ("agent", "policy"))


class LimitTests(PlanCase):
    """Request limits with the protection check's media facts present (E11): 63, 64 and 65 steps, and 256 KiB per request."""

    def enforcing(self):
        """A connector that enforces protection, as the guard sees it: each batch carries the media facts of its files."""
        facts = lambda bridge, paths: [{"path": path, "video": {"seconds": 20.0, "width": 640, "height": 360}, "audio": {"seconds": 20.0}} for path in paths]
        for target in (patch("cutbridge.protection.connector_confirms", return_value=True),
                       patch("cutbridge.protection._beat", return_value={"state": "enforced"}), patch.object(Bridge, "_media_facts", facts)):
            target.start()
            self.addCleanup(target.stop)

    def clips(self, count, speed=2, source=None, tracks=None):
        """count clips of 30 frames end to end on the picture track; a speed other than 1 is one set_event_speed step per clip."""
        items = [{"id": f"c{n:03d}", "kind": "clip", "track": "picture", "source": source or "clip", "in": "0", "start": 30 * n, "frames": 30, "speed": speed}
                 for n in range(count)]
        return self.plan(items, ducks=[], tracks=tracks or self.tracks()[:1], sources=[self.source(self.clip, "clip", "20")],
                         timeline={"rate": "30/1", "length": 30 * count, "width": 640, "height": 360, "origin": 0})

    def test_sixty_three_sixty_four_and_sixty_five_steps_split_as_one_two_or_two_units(self):
        """Each clip adds one set_event_speed step and every 32 clips one add_clips step: 61, 62 and 63 clips make 63, 64 and 65 steps."""
        for clips, shape in ((61, [63]), (62, [64]), (63, [64, 1])):
            with self.subTest(clips=clips):
                units = edit_plan.compile_plan(self.clips(clips))["units"]
                counted = [unit["pending"] if unit["provisional"] else len(unit["steps"]) for unit in units]
                self.assertEqual(counted, shape)
                self.assertEqual(sum(counted), clips + 2)

    def test_every_request_with_the_media_facts_of_protection_stays_within_256_KiB(self):
        self.enforcing()
        plan_id = self.stored(self.clips(63))
        units = edit_plan.compile_plan(self.clips(63))["units"]
        self.assertEqual(len(units), 2)
        for number in range(2):
            receipt = self.approve(plan_id, number, self.act("preview", id=plan_id, unit=number))
            found = self.execution(receipt)
            self.assertEqual(receipt["state"], "completed", json.dumps({key: found.get(key) for key in ("error", "readback")}, ensure_ascii=False)[:1500])
        sent = [size for action, size in self.vegas.sizes if action == "batch"]
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(size <= edit_plan.BYTES for size in sent), sent)
        self.assertIn("media", self.vegas.received[-1])

    def test_long_accented_paths_split_units_by_bytes_with_their_guards_counted(self):
        self.enforcing()
        folder = self.edit / ("é" * 40)
        folder.mkdir()
        sources = []
        for number in range(40):
            path = folder / f"clip_{number:02d}_{'ü' * 60}.mp4"
            path.write_bytes(b"synthetic picture and sound" * 4)
            sources.append(self.source(path, f"s{number:02d}", "20"))
        items = [{"id": f"p{n:03d}", "kind": "clip", "track": "picture", "source": f"s{n % 40:02d}", "in": "0", "start": 15 * n, "frames": 15}
                 for n in range(500)]
        body = self.plan(items, sources=sources, ducks=[], tracks=self.tracks()[:1],
                         timeline={"rate": "30/1", "length": 15 * 500, "width": 640, "height": 360, "origin": 0})
        plan_id = self.stored(body)
        units = edit_plan.compile_plan(body)["units"]
        self.assertGreaterEqual(len(units), 2)
        self.assertTrue(all(unit["bytes"] <= edit_plan.BYTES for unit in units))
        for number in range(len(units)):
            self.approve(plan_id, number, self.act("preview", id=plan_id, unit=number))
        sent = [size for action, size in self.vegas.sizes if action == "batch"]
        self.assertEqual(len(sent), len(units))
        self.assertTrue(all(size <= edit_plan.BYTES for size in sent), sent)


if __name__ == "__main__":
    unittest.main()
