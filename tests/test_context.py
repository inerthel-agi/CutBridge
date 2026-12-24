"""Project context (lot O): digest, live reconciliation, job recovery, next step, handoff and the two-client walkthrough.

Simulated: temporary folders, a fake connector that answers get_project only, real `python -m cutbridge` processes for the
walkthrough. No VEGAS, no media, no personal path.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from cutbridge import brief, context, direction
from cutbridge.bridge import EXPECTED_CONNECTOR, READ_ACTIONS, Bridge, read_json, timestamp, utc_now, write_json
from cutbridge.context import RECORDED_JOB, UNRESOLVED, _next, clean
from cutbridge.schemas import ToolError

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"
REV, REV2 = "0123456789abcdef", "1111111111111111"


def tree(folder):
    """Every file under folder with its digest: a read that changes nothing leaves this equal."""
    if not folder.exists():
        return {}
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.rglob("*") if path.is_file()}


def strings(value):
    """Every string and every key inside a JSON value."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


def key_names(value):
    """Every key of a JSON value, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from key_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from key_names(item)


def media_info(duration=10.0):
    return {"kind": "info", "duration": duration, "streams": [{"type": "video", "fps": 30.0, "nominal_fps": 30.0, "variable_rate": False}]}


class Connector:
    """A fake VEGAS connector: it answers get_project requests with `reply` and nothing else."""

    def __init__(self, home, reply):
        self.home, self.reply, self.answered, self.seen = home, reply, set(), []   # seen: every action the connector claimed
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.stop.is_set():
            for path in (self.home / "requests").glob("*.json"):
                try:
                    request = read_json(path)
                except (OSError, ValueError, ToolError):
                    continue
                if request.get("action") == "get_project" and request["id"] not in self.answered:
                    # The connector's order: claim the request (processing), publish the reply, then release the claim.
                    processing = self.home / "processing"
                    processing.mkdir(exist_ok=True)
                    try:
                        os.rename(path, processing / path.name)
                    except OSError:
                        continue
                    self.answered.add(request["id"])
                    self.seen.append(request["action"])      # logged before the reply is published, so a reader never races it
                    write_json(self.home / "responses" / f"{request['id']}.json", {"id": request["id"], "state": "completed", "result": self.reply},
                               replace=False)
                    (processing / path.name).unlink(missing_ok=True)
            time.sleep(0.02)


class ContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT"):
            os.environ.pop(name, None)
        os.environ["CUTBRIDGE_MEMORY"] = str(self.root / "memory")
        self.bridge = Bridge(self.root / "bridge")
        self.home = self.bridge.home
        self.clip = self.root / "edit" / "clip.mp4"
        self.clip.parent.mkdir()
        self.clip.write_bytes(b"synthetic bytes")
        self.folder = self.workspace("direction")

    # helpers

    def workspace(self, name):
        folder = self.root / "edit" / name
        folder.mkdir(parents=True, exist_ok=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        return folder

    def ctx(self, action, limit=None, cursor=None, **request):
        arguments = {"action": action, "workspace": str(self.folder), **({"request": request} if request else {})}
        arguments.update({key: value for key, value in (("limit", limit), ("cursor", cursor)) if value is not None})
        return self.bridge.call("cutbridge_project_context", arguments)

    def ws(self):
        return direction.Workspace(self.folder, self.home)

    def server(self, doc_type, fields):
        return direction.put_server(self.ws(), doc_type, fields, {"agent": "test"})["id"]

    def put(self, doc_type, **fields):
        return self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder),
                                                        "document": {"cutbridge_doc": {"type": doc_type, "version": 1}, **fields}})["id"]

    def material(self):
        source = {"path": str(self.clip), "bytes": self.clip.stat().st_size, "modified_ns": str(self.clip.stat().st_mtime_ns)}
        with patch("cutbridge.media.info", return_value=media_info()):
            return self.put("material", items=[{"kind": "moment", "by": "user", "source": source, "time": 1.5}])

    def brief(self, text="Je fais un vlog sympa"):
        draft, _ = brief.draft_brief(text)
        return self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(self.folder), "request": {"document": draft}})["id"]

    def brief_topics(self):
        """Open questions as the brief's own question action lists them."""
        found = self.bridge.call("cutbridge_brief", {"action": "questions", "workspace": str(self.folder)})
        return sorted(item["topic"] for group in found["questions"] for item in group["questions"])

    def answer_all(self, **fields):
        """Stores brief versions that answer every open question, the way a person would, until none is open. Each one supersedes the last:
        a workspace holds one live brief."""
        try:
            found = self.bridge.call("cutbridge_brief", {"action": "questions", "workspace": str(self.folder)})
        except ToolError:   # no brief yet
            self.brief()
            found = self.bridge.call("cutbridge_brief", {"action": "questions", "workspace": str(self.folder)})
        for _ in range(12):
            topics = sorted(item["topic"] for group in found["questions"] for item in group["questions"])
            if not topics:
                return
            draft, _ = brief.draft_brief("Je fais un vlog sympa")
            draft.update(fields)
            draft["answers"] = [{"question": topic, "text": "Yes, as stated.", "by": "user"} for topic in topics]
            draft["supersedes"] = found["brief"]
            self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(self.folder), "request": {"document": draft}})
            found = self.bridge.call("cutbridge_brief", {"action": "questions", "workspace": str(self.folder)})
        self.fail("questions never closed")

    def journal(self, kind, text):
        return self.bridge.call("cutbridge_direction", {"action": "journal", "workspace": str(self.folder), "entry": {"kind": kind, "text": text}})

    def plan(self):
        return self.server("edit_plan", {"title": "Trailer", "purpose": "build", "timeline": {"rate": "30/1", "length": 900, "width": 1920, "height": 1080},
                                         "sources": [], "tracks": [{"key": "v1", "type": "video", "order": 0, "role": "picture"}], "items": [],
                                         "inputs": {}})

    def execution(self, plan, unit, state, job=None, **extra):
        return self.server("execution", {"plan": plan, "unit": unit, "units": 2, "steps_sha256": "a" * 64, "project_token": TOKEN,
                                         "revision_before": REV, "state": state, **({"job_id": job} if job else {}), **extra})

    def requests(self):
        return {path.name for path in (self.home / "requests").iterdir()}

    def queue(self, job, expires_in=120):
        now = utc_now()
        write_json(self.home / "requests" / f"{job}.json", {"id": job, "created_utc": timestamp(now), "expires_utc": timestamp(now + timedelta(seconds=expires_in)),
                                                             "action": "vegas_batch", "params": {}}, replace=False)

    def online(self, token=TOKEN, state=None, job=None, interrupted=None):
        heartbeat = {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                     "busy": False, "process_id": 123, "project_token": token}
        if state:
            heartbeat.update(state=state, job_id=job, approval={"job_id": job} if job else None)
        if interrupted is not None:
            heartbeat["interrupted_jobs"] = interrupted
        write_json(self.home / "heartbeat.json", heartbeat)

    def connector(self, reply):
        fake = Connector(self.home, reply)
        self.addCleanup(fake.stop.set)
        fake.thread.start()
        return fake

    # digest: empty, old and interrupted workspaces

    def test_an_empty_workspace_digest_names_what_is_missing_and_changes_no_file(self):
        before = (tree(self.folder), tree(self.home))
        reply = self.ctx("summary")
        self.assertEqual((reply["brief"], reply["intention"], reply["plans"]), (None, None, []))
        self.assertEqual(reply["unavailable"], {})
        self.assertEqual(reply["missing"], "not recorded: audit, brief, intention, materials, plans, protection")
        self.assertEqual((reply["next"]["action"], reply["next"]["who"]), ("draft_brief", "agent"))
        self.assertEqual(reply["urgent"]["total"], 0)
        self.assertFalse((self.folder / "index").exists())
        self.assertEqual((tree(self.folder), tree(self.home)), before)

    def test_a_v14_style_workspace_reads_its_version_one_documents_unchanged(self):
        self.put("brief", mode="guided", request="Vlog de 30 secondes.", budget={"sketches": 2})
        self.put("intention", stance="Quiet, then fast.")
        before = tree(self.folder)
        reply = self.ctx("summary")
        self.assertEqual((reply["brief"]["mode"], reply["brief"]["mode_set"]), ("guided", True))
        self.assertEqual(reply["intention"]["stance"], "Quiet, then fast.")
        self.assertEqual((reply["budget"]["sketches"]["limit"], reply["budget"]["sketches"]["remaining"]), (2, 2))
        self.assertEqual(tree(self.folder), before)

    def test_an_interrupted_write_is_a_blocker_and_a_deleted_entry_is_a_gap(self):
        self.brief()
        self.put("intention", stance="Quiet.")
        journal = self.folder / "journal"
        last = journal / "000003.json"
        last.write_bytes(last.read_bytes()[:20])
        reply = self.ctx("summary")
        codes = {item["code"]: item["severity"] for item in reply["urgent"]["first"]}
        self.assertEqual((codes.get("journal_unreadable"), codes.get("journal_head_differs")), ("blocker", "blocker"))
        self.assertIsNotNone(reply["brief"])
        self.assertIsNone(reply["intention"])
        other = self.workspace("gapped")
        self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(other), "request": {"document": brief.draft_brief("Vlog.")[0]}})
        self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(other), "document": {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "A."}})
        (other / "journal" / "000002.json").unlink()
        gapped = self.bridge.call("cutbridge_project_context", {"action": "technical", "workspace": str(other)})
        self.assertEqual(gapped["journal"]["gaps"], [2])
        self.assertIn("journal_gap", {item["code"] for item in self.bridge.call("cutbridge_project_context", {"action": "pending", "workspace": str(other)})["urgent"]["first"]})

    def test_a_damaged_head_copy_is_reported_and_never_stops_the_digest(self):
        self.brief()
        head = self.home / "direction" / f"{self.ws().id}.json"
        head.write_text("[1, 2]", encoding="utf-8")
        reply = self.ctx("technical")
        self.assertEqual(reply["journal"]["head"], "differs")
        self.assertEqual(reply["unavailable"], {})
        self.assertIn("journal_head_differs", {item["code"] for item in self.ctx("pending")["urgent"]["first"]})

    def test_the_summary_fits_its_size_target_with_long_and_many_records(self):
        self.brief("Trailer de 60 secondes. " + "Une scène très longue. " * 150)
        plan = self.plan()
        for unit in range(40):
            self.execution(plan, unit % 2, "submitted", uuid.uuid4().hex)
        reply = self.ctx("summary")
        size = len(json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLess(size, 4096, size)
        self.assertEqual(reply["jobs"]["unresolved"], 40)
        self.assertEqual(len(reply["jobs"]["first"]), 3)
        self.assertLess(len(reply["brief"]["request"]), 200)

    def test_unicode_survives_the_digest_and_its_pages(self):
        self.brief("Été à Paris — 9:16 🎬 « Ça marche »")
        self.assertIn("Été à Paris", self.ctx("summary")["brief"]["request"])
        rows = [row for row in self.ctx("full", limit=50)["rows"] if row.get("type") == "brief"]
        self.assertTrue(rows and "Été à Paris" in rows[0]["label"], rows)

    def test_full_pages_hold_every_row_once_and_refuse_a_cursor_from_another_snapshot(self):
        self.brief()
        self.put("intention", stance="Quiet.")
        self.journal("decision", "One.")
        self.material()
        expected = {entry["id"] for entry in self.bridge.call("cutbridge_direction", {"action": "list", "workspace": str(self.folder)})["documents"]}
        expected |= {f"journal:{number}" for number in range(1, len(list((self.folder / "journal").iterdir())) + 1)}
        seen, cursor = [], None
        while True:
            reply = self.ctx("full", limit=2, cursor=cursor)
            seen += [row.get("id") or f"journal:{row['journal']}" for row in reply["rows"]]
            cursor = reply["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(set(seen), expected)
        self.assertEqual(reply["total"], len(seen))
        first = self.ctx("full", limit=2)["next_cursor"]
        self.journal("decision", "Changes the snapshot.")
        with self.assertRaisesRegex(ToolError, "older state"):
            self.ctx("full", limit=2, cursor=first)

    def test_a_cursor_made_for_one_type_is_refused_for_another(self):
        self.brief()
        self.put("intention", stance="Quiet.")
        self.journal("decision", "One.")
        first = self.ctx("full", limit=1, type="journal")
        self.assertTrue(first["next_cursor"])
        with self.assertRaisesRegex(ToolError, "another query"):
            self.ctx("full", limit=1, cursor=first["next_cursor"], type="brief")
        second = self.ctx("full", limit=1, cursor=first["next_cursor"], type="journal")
        self.assertEqual([row["journal"] for row in second["rows"]], [2])

    # redaction: every form of path, with spaces

    def test_paths_are_redacted_in_every_form_and_keep_no_tail_of_a_user_name(self):
        # Built at run time: a literal profile path in a test is a publication finding; these are redaction inputs only.
        bs, who = "\\", "John Smith"
        for path in (f"C:{bs}Users{bs}{who}{bs}Videos{bs}clip.mp4", f"C:/Users/{who}/clip.mp4", f"{bs}{bs}server{bs}My Share{bs}a b{bs}c.mp4",
                     f"{bs}{bs}?{bs}C:{bs}Users{bs}{who}{bs}x.mp4", f"/home/{who}/Videos/a.mp4", "~/Videos/John/a.mp4", f"C:{bs}Été à Paris{bs}ça.mp4"):
            with self.subTest(path=path):
                self.assertEqual(clean(f"Keep {path}, then the cold open."), "Keep [path], then the cold open.")
        # A last name with spaces runs to the comma or sentence end, so its tail does not survive
        self.assertEqual(clean(f"Voir C:{bs}Users{bs}Ana{bs}Videos{bs}Mon Film Secret.mp4, en 16:9."), "Voir [path], en 16:9.")
        sl = "/"
        self.assertEqual(clean(f"Voir {sl}home{sl}Ana{sl}Mon Film Secret.mp4."), "Voir [path].")
        for path in (f"C:{bs}Ana{bs}Videos{bs}Client Secret{bs}film.mp4", f"{bs}{bs}nas{bs}Ana{bs}film.mp4"):      # inside JSON text every separator is doubled
            self.assertEqual(clean(json.dumps({"path": path, "start": 0})), '{"path": "[path]", "start": 0}')
        self.assertEqual(clean("and/or, 1/2 and 9:16 stay"), "and/or, 1/2 and 9:16 stay")
        self.assertEqual(clean(None), None)
        self.assertEqual(clean("x" * 200, 10), "xxxxxxxxxx...")

    # open questions: the brief's own list, answered ones closed

    def test_an_answered_question_is_closed_and_the_digest_shows_the_brief_list(self):
        self.brief()
        topics = self.brief_topics()
        self.assertTrue(topics)
        reply = self.ctx("pending")
        self.assertEqual(sorted(item["topic"] for item in reply["decisions"]), topics)
        self.answer_all()
        self.assertEqual(self.brief_topics(), [])
        self.assertEqual(self.ctx("pending")["decisions"], [])
        self.assertEqual(self.ctx("summary")["brief"]["questions"]["open"], 0)

    # live reconciliation

    def test_live_reports_disconnected_without_sending_anything(self):
        self.execution(self.plan(), 0, "completed", uuid.uuid4().hex, revision_after=REV)
        before = self.requests()
        reply = self.ctx("live")
        self.assertEqual((reply["state"], reply["vegas_requests"], reply["execution_authority"]), ("disconnected", [], "none"))
        self.assertEqual(self.requests(), before)

    def test_live_classifies_each_change_and_sends_only_get_project(self):
        self.execution(self.plan(), 0, "completed", uuid.uuid4().hex, revision_after=REV, bindings={"tracks": {"v1": {"track_index": 2}}})
        self.online()
        track = {"track_index": 2, "type": "video", "adjustment": False}
        cases = [
            (TOKEN, REV, [track], "verified_continuation"),
            (OTHER, REV, [track], "changed_session"),
            (TOKEN, REV2, [track], "changed_revision"),
            (TOKEN, REV, [{"track_index": 0, "type": "video"}, track], "changed_tracks"),
        ]
        for token, revision, tracks, expected in cases:
            with self.subTest(expected=expected):
                fake = self.connector({"project_token": token, "revision": revision, "tracks": tracks})
                reply = self.ctx("live")
                fake.stop.set()
                self.assertEqual(reply["state"], expected)
                if expected == "changed_session":   # a reopened project at the same path must be remapped, not continued
                    self.assertIn("same path", reply["detail"])
                self.assertEqual(reply["execution_authority"] == "none", expected != "verified_continuation")
                self.assertEqual(fake.seen, ["get_project"])                       # the connector's own log: the only request sent
                self.assertEqual(reply["vegas_requests"], ["get_project"])
                self.assertEqual(sum(action not in READ_ACTIONS for action in fake.seen), 0)

    def test_a_recorded_state_without_a_token_cannot_continue(self):
        self.online()
        self.connector({"project_token": TOKEN, "revision": REV, "tracks": []})
        reply = self.ctx("live")
        self.assertEqual((reply["state"], reply["execution_authority"]), ("unrecorded", "none"))

    def test_a_read_back_batch_records_its_revision_after_not_the_one_before(self):
        self.execution(self.plan(), 0, "unknown", uuid.uuid4().hex, revision_after=REV2)
        self.online()
        self.connector({"project_token": TOKEN, "revision": REV2, "tracks": []})
        reply = self.ctx("live")
        self.assertEqual((reply["state"], reply["recorded"]["revision"]), ("verified_continuation", REV2))

    def test_a_refused_read_is_unavailable_and_a_short_track_list_is_not_compared(self):
        plan = self.plan()
        self.execution(plan, 0, "completed", uuid.uuid4().hex, revision_after=REV, bindings={"tracks": {"v1": {"track_index": 2}}})
        self.online()
        original = Bridge._route

        def refuse(bridge, name, arguments, busy_wait=0.0):
            if name == "vegas_get_project":
                return {"state": "refused", "error": "VEGAS is busy with its own operation."}
            return original(bridge, name, arguments, busy_wait)
        with patch.object(Bridge, "_route", refuse):
            reply = self.ctx("live")
        self.assertEqual((reply["state"], reply["execution_authority"]), ("unavailable", "none"))
        self.assertIn("busy", reply["detail"])
        short = self.connector({"project_token": TOKEN, "revision": REV, "tracks": [{"track_index": 0, "type": "video", "adjustment": False}],
                                "tracks_truncated": True})
        reply = self.ctx("live")
        short.stop.set()
        self.assertEqual((reply["state"], reply["live"]["tracks_truncated"]), ("unavailable", True))   # not changed_tracks: the list is short

    # jobs: recovery at each boundary, polled from the mailbox, never resubmitted

    def test_jobs_are_polled_without_a_resubmission_at_each_boundary(self):
        plan = self.plan()
        queued, applied, processing, held, expired, unknown = (uuid.uuid4().hex for _ in range(6))
        self.queue(queued)                                                                         # after queue: waiting
        write_json(self.home / "responses" / f"{applied}.json", {"id": applied, "state": "completed", "result": {}})   # after application
        self.queue(processing)                                                                     # claimed, no reply yet
        (self.home / "processing").mkdir(exist_ok=True)
        (self.home / "requests" / f"{processing}.json").rename(self.home / "processing" / f"{processing}.json")
        write_json(self.home / "responses" / f"{held}.json", {"id": held, "state": "running", "result": {"awaiting_approval": True}})
        self.queue(expired, expires_in=-60)
        for index, job in enumerate((queued, applied, processing, held, expired, unknown)):
            self.execution(plan, index % 2, "submitted", job)
        self.online()   # a connector that is up: without a heartbeat the bridge reports queued jobs as interrupted
        before = self.requests()
        reply = self.bridge.call("cutbridge_project_context", {"action": "jobs", "workspace": str(self.folder), "request": {"poll": True}})
        states = {job["job_id"]: job["state"] for job in reply["jobs"]}
        self.assertEqual(
            [states[queued], states[applied], states[processing], states[held], states[expired], states[unknown]],
            ["pending", "completed", "pending", "held", "expired", "unknown"])
        self.assertEqual(reply["resubmitted"], 0)
        self.assertEqual(self.requests(), before - {f"{expired}.json"})   # the only change: the expired request is settled
        recorded = self.bridge.call("cutbridge_project_context", {"action": "jobs", "workspace": str(self.folder)})
        self.assertEqual({job["state"] for job in recorded["jobs"]}, {"pending"})

    def test_a_job_applied_before_its_record_was_written_is_reconciled_and_never_resubmitted(self):
        job = uuid.uuid4().hex
        plan = self.plan()
        submitted = self.execution(plan, 0, "submitted", job)
        write_json(self.home / "responses" / f"{job}.json", {"id": job, "state": "completed", "result": {}})   # applied; record not yet written
        self.online()
        before = self.requests()
        polled = self.ctx("jobs", poll=True)
        self.assertEqual((polled["jobs"][0]["state"], polled["resubmitted"]), ("completed", 0))
        step = self.ctx("next")
        self.assertEqual((step["action"], step["call"]["tool"], step["call"]["arguments"]["request"]["execution"]),
                         ("poll_job", "cutbridge_edit_plan", submitted))   # reconcile records the end; a bare poll would be asked again
        self.assertEqual(self.requests(), before)

    def test_a_superseded_execution_is_not_an_open_job(self):
        plan, job = self.plan(), uuid.uuid4().hex
        first = self.execution(plan, 0, "submitted", job)
        direction.put_server(self.ws(), "execution", {"plan": plan, "unit": 0, "units": 2, "steps_sha256": "a" * 64, "project_token": TOKEN,
                                                      "revision_before": REV, "state": "completed", "revision_after": REV2, "job_id": job,
                                                      "supersedes": first}, {"agent": "test"})
        jobs = self.ctx("jobs")["jobs"]
        self.assertEqual([(job["state"], job["basis"]) for job in jobs], [("completed", "recorded")])

    def test_the_summary_gates_use_the_viewing_permission_in_force_not_the_stored_one(self):
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"}):
            draft, _ = brief.draft_brief("Je fais un vlog sympa")
            draft["mode"] = "collaborative"
            self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(self.folder), "request": {"document": draft}})
            os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = "none"
            with patch("cutbridge.brief.gate", wraps=brief.gate) as gate:
                self.ctx("summary")
        self.assertTrue(gate.call_args_list)
        self.assertEqual({call.args[0]["media_transfer"] for call in gate.call_args_list}, {"none"})

    def test_a_handoff_from_a_session_that_may_see_media_grants_no_permission_to_the_next(self):
        draft, _ = brief.draft_brief("Je fais un vlog sympa")
        self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(self.folder), "request": {"document": draft}})
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"}):
            sent = self.ctx("handoff")
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "none"}):
            received = self.ctx("handoff")
        self.assertEqual(sent["media"], {"inherited": False, "rule": sent["media"]["rule"]})
        self.assertEqual(received["media"], sent["media"])   # the receiver evaluates its own permission; the handoff carries none
        text = json.dumps(received, ensure_ascii=False)
        self.assertNotIn(str(self.clip), text)                # no personal path or inline media leaves in the default handoff

    def test_a_settled_expiry_is_reported_as_expired_not_as_failed(self):
        self.execution(self.plan(), 1, "failed", uuid.uuid4().hex, error="Request expired before execution; no VEGAS action was started.")
        self.assertEqual(self.ctx("pending")["jobs"][0]["state"], "expired")

    def test_a_failed_unit_keeps_its_error_and_readback_evidence(self):
        self.execution(self.plan(), 1, "failed", uuid.uuid4().hex, error="Step 3 failed: rollback applied", undo="used", readback={"events": 0})
        failed = self.ctx("pending")["jobs"][0]
        self.assertEqual((failed["state"], failed["undo"]), ("failed", "used"))
        self.assertIn("rollback applied", failed["error"])
        self.assertIn("events", failed["readback"])

    def test_a_sketch_render_records_no_outcome_and_a_held_one_comes_from_the_heartbeat(self):
        render = uuid.uuid4().hex
        proposal = self.put("proposal", scope="edit", kind="repair", starting_point="Cold open")
        self.server("sketch", {"proposal": proposal, "output": {"path": str(self.clip), "bytes": self.clip.stat().st_size,
                                                                 "modified_ns": str(self.clip.stat().st_mtime_ns)}, "kind": "vegas_render", "render_job": render})
        self.assertEqual(self.ctx("jobs")["jobs"], [])                       # not "completed": the workspace never recorded its end
        self.assertEqual(self.ctx("jobs")["renders"]["recorded"], 1)
        self.online(state="awaiting_approval", job=render)
        self.assertEqual(self.ctx("summary")["jobs"]["held"], 1)
        held = self.ctx("next")
        self.assertEqual((held["action"], held["who"], held["call"]["arguments"]["job_id"]), ("held_export", "user", render))

    def test_the_heartbeat_reports_an_interrupted_job_that_is_never_replayed(self):
        job = uuid.uuid4().hex
        self.online(interrupted=[{"job_id": job, "action": "vegas_batch"}])
        step = self.ctx("next")
        self.assertEqual((step["action"], step["who"], step["call"]), ("interrupted_job", "user", None))
        self.assertIn(job, [item["job_id"] for item in self.ctx("jobs")["jobs"] if item["state"] == "interrupted"])

    # next: the eligible step at each recorded boundary

    def test_the_next_step_at_five_boundaries_matches_the_recorded_state(self):
        self.assertEqual(self.ctx("next")["action"], "draft_brief")                                    # 1 empty workspace
        self.folder = self.workspace("questions")
        self.brief()
        self.assertEqual(self.ctx("next")["action"], "answer_question")                               # 2 an open question
        self.folder = self.workspace("submitted")
        job = uuid.uuid4().hex
        submitted = self.execution(self.plan(), 0, "submitted", job)
        pending = self.ctx("next")
        self.assertEqual((pending["action"], pending["call"]["arguments"]["request"]["execution"]), ("poll_job", submitted))   # 3 submitted, not finished
        self.folder = self.workspace("failed")
        self.execution(self.plan(), 1, "failed", uuid.uuid4().hex, error="Step 2 failed")
        self.assertEqual(self.ctx("next")["action"], "inspect_failed")                                 # 4 a unit failed
        self.folder = self.workspace("held")
        render = uuid.uuid4().hex
        proposal = self.put("proposal", scope="edit", kind="repair", starting_point="Cold open")
        self.server("sketch", {"proposal": proposal, "output": {"path": str(self.clip), "bytes": self.clip.stat().st_size,
                                                                 "modified_ns": str(self.clip.stat().st_mtime_ns)}, "kind": "vegas_render", "render_job": render})
        self.online(state="awaiting_approval", job=render)
        held = self.ctx("next")
        self.assertEqual((held["action"], held["who"], held["call"]["arguments"]["job_id"]), ("held_export", "user", render))   # 5 held for approval
        self.assertIsNone(held["protected"])
        self.online()
        self.assertEqual(self.ctx("next")["action"], "draft_brief")                                    # the held render is gone once the heartbeat clears

    def fresh_next(self):
        """The next step read by a new Bridge on the same home and folder: no state from this process is reused."""
        return Bridge(self.root / "bridge").call("cutbridge_project_context", {"action": "next", "workspace": str(self.folder)})

    def test_the_next_step_at_five_recorded_boundaries_is_read_back_by_a_new_bridge(self):
        def journal_state():
            return sorted(path.name for path in (self.folder / "journal").iterdir()), sorted(path.name for path in (self.home / "requests").iterdir()) \
                if (self.home / "requests").exists() else []
        self.answer_all()
        brief_id = self.bridge.call("cutbridge_brief", {"action": "questions", "workspace": str(self.folder)})["brief"]
        self.bridge.call("cutbridge_brief", {"action": "seal", "workspace": str(self.folder), "request": {"id": brief_id}})
        self.assertEqual(self.fresh_next()["action"], "write_intention")                              # 1 after the sealed brief
        intention = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Warm and slow.", "inputs": {"brief": brief_id}}})["id"]
        self.bridge.call("cutbridge_direction", {"action": "seal", "workspace": str(self.folder), "id": intention})
        self.assertEqual(self.fresh_next()["action"], "store_plan")                                   # 2 after the sealed intention
        self.plan()
        self.assertEqual(self.fresh_next()["action"], "live_read")                                    # 3 after the plan, before any read
        before = journal_state()
        self.assertEqual(self.fresh_next()["action"], "live_read")
        self.assertEqual(journal_state(), before)                                                     # the recommendation sends and writes nothing
        preview = self.put("proposal", scope="edit", kind="repair", starting_point="Cold open")
        self.server("sketch", {"proposal": preview, "output": {"path": str(self.clip), "bytes": self.clip.stat().st_size,
                                                               "modified_ns": str(self.clip.stat().st_mtime_ns)}, "kind": "rhythm_mockup"})
        self.assertEqual(self.fresh_next()["action"], "live_read")                                    # 4 after a recorded preview, nothing waits
        self.folder = self.workspace("unfinished")
        job = uuid.uuid4().hex
        submitted = self.execution(self.plan(), 0, "submitted", job)
        pending = self.fresh_next()
        self.assertEqual((pending["action"], pending["call"]["arguments"]["request"]["execution"]), ("poll_job", submitted))   # 5 an unfinished job
        self.folder = self.workspace("held")
        render = uuid.uuid4().hex
        proposal = self.put("proposal", scope="edit", kind="repair", starting_point="Cold open")
        self.server("sketch", {"proposal": proposal, "output": {"path": str(self.clip), "bytes": self.clip.stat().st_size,
                                                                 "modified_ns": str(self.clip.stat().st_mtime_ns)}, "kind": "vegas_render", "render_job": render})
        self.online(state="awaiting_approval", job=render)
        held = self.fresh_next()
        self.assertEqual((held["action"], held["who"]), ("held_export", "user"))                    # 6 a held export outranks new work
        self.assertEqual(held["call"]["arguments"]["job_id"], render)

    def test_the_next_step_walks_the_brief_intention_plan_and_live_read_in_order(self):
        self.brief()
        self.assertEqual(self.ctx("next")["action"], "answer_question")
        self.answer_all()
        self.assertEqual(self.ctx("next")["action"], "seal_brief")
        self.bridge.call("cutbridge_brief", {"action": "seal", "workspace": str(self.folder), "request": {"id": self.ctx("summary")["brief"]["id"]}})
        self.assertEqual(self.ctx("next")["action"], "write_intention")
        self.put("intention", stance="Quiet, then fast.")
        self.assertEqual(self.ctx("next")["action"], "store_plan")
        self.assertEqual(self.ctx("next")["call"]["arguments"]["request"]["width"], "<width in pixels>")
        plan = self.plan()
        self.assertEqual(self.ctx("next")["action"], "live_read")                                     # a plan with no unit done: read before any edit
        self.execution(plan, 0, "completed", uuid.uuid4().hex, revision_after=REV, bindings={"tracks": {"v1": {"track_index": 0}}})
        self.assertEqual(self.ctx("next")["action"], "live_read")                                     # one unit of two is done
        self.execution(plan, 1, "completed", uuid.uuid4().hex, revision_after=REV, bindings={"tracks": {"v1": {"track_index": 0}}})
        self.assertEqual(self.ctx("summary")["plans"][0]["units"], {"completed": 2, "total": 2})
        self.assertEqual((self.ctx("next")["action"], self.ctx("next")["who"]), ("none", "none"))

    def test_a_protection_in_force_is_named_in_the_pre_edit_read_and_is_not_a_side_effect(self):
        self.brief()
        self.answer_all()
        self.bridge.call("cutbridge_brief", {"action": "seal", "workspace": str(self.folder), "request": {"id": self.ctx("summary")["brief"]["id"]}})
        self.put("intention", stance="Quiet, then fast.")
        self.plan()   # a plan with no unit done: the live read comes before any edit
        before = self.requests()
        self.assertNotIn("protection", self.ctx("next")["why"])
        policy = self.server("protection", {"rate": "30/1", "rules": [{"id": "r1", "mode": "locked", "origin": "user", "start": 0, "end": 90,
                                                                      "permitted": [], "forbidden": []}]})
        self.server("protection_decision", {"kind": "bind", "enforcement": "enforced", "by": "agent", "policy": policy, "rules": ["r1"],
                                            "generation": "0123456789abcdef"})
        step = self.ctx("next")
        self.assertEqual((step["action"], step["who"]), ("live_read", "agent"))
        self.assertIn("enforced protection is recorded", step["why"])   # the protection is named, not just the read
        self.assertEqual(self.requests(), before)                       # recommending it sends no VEGAS request

    def test_the_next_step_names_a_budget_that_is_used_up_and_a_brief_that_cannot_be_read(self):
        self.answer_all(budget={"sketches": 0})
        self.assertEqual(self.ctx("next")["action"], "budget_exhausted")
        self.assertEqual(self.ctx("summary")["budget"]["sketches"]["remaining"], 0)
        self.assertEqual(self.ctx("next")["who"], "user")
        self.folder = self.workspace("unreadable")
        self.brief()
        document = next((self.folder / "documents").glob("*.json"))
        document.write_text(document.read_text(encoding="utf-8").replace("Je fais", "Changed "), encoding="utf-8")
        reply = self.ctx("next")
        self.assertEqual(reply["action"], "brief_unreadable")
        self.assertIn("brief", self.ctx("summary")["unavailable"])

    # views and sections: each lot's documents, written with that lot's record schema

    def test_each_lot_document_is_read_by_its_section(self):
        policy = self.server("protection", {"rate": "30/1", "rules": [{"id": "r1", "mode": "locked", "origin": "user", "start": 0, "end": 90,
                                                                      "permitted": [], "forbidden": []}]})
        self.server("protection_decision", {"kind": "bind", "enforcement": "enforced", "by": "agent", "policy": policy, "rules": ["r1"],
                                            "generation": "0123456789abcdef"})
        self.server("protection_exception", {"exception": "ex_0123456789ab", "rules": ["r1"], "steps_sha256": "a" * 64, "revision": REV,
                                             "words": "Approved in chat.", "by": "user"})
        proposal = self.server("repair_proposal", {"audit": direction.new_id(), "audit_key": "0" * 24, "kind": "gap", "class": "deterministic",
                                                   "code": "gap", "status": "ready", "digest": "b" * 64})
        self.server("repair_run", {"key": "run-1", "budget": 3, "used": 1, "digests": [REV], "proposals": ["b" * 64], "flat": 0})
        self.server("repair_verdict", {"proposal": proposal, "before": direction.new_id(), "after": direction.new_id(), "recommendation": "keep",
                                       "objective": {}, "collateral": [], "output": False})
        self.server("snapshot", {"key": "0123456789abcdef", "label": "before", "project": {"token": TOKEN, "revision": REV}, "tracks": [],
                                 "counts": {"events": 4, "tracks": 1, "pages": 0}, "digest": "c" * 64, "pages": [], "capabilities": {}, "unverified": []})
        self.server("comparison", {"before": direction.new_id(), "after": direction.new_id(), "digests": {"before": "c" * 64, "after": "d" * 64},
                                   "verdict": "unexpected", "counts": {}, "coverage": {}, "unverified": [], "unresolved": []})
        variant = direction.new_id()
        self.server("variant_adoption", {"variant": variant, "plan": direction.new_id(), "decision": "adopted", "words": "Keep it.", "by": "user", "sequences": [], "reason": "fits"})
        reference = self.server("reference", {"title": "Cuts", "target": {"path": str(self.clip), "bytes": self.clip.stat().st_size,
                                                                         "modified_ns": str(self.clip.stat().st_mtime_ns), "sha256": "e" * 64},
                                              "allowed_use": "traits"})
        reply = self.ctx("technical")
        self.assertEqual((reply["protection"]["state"], reply["protection"]["rules_total"], reply["protection"]["last"]["kind"]), ("enforced", 1, "bind"))
        self.assertEqual((reply["repair"]["proposals"], reply["repair"]["status"], reply["repair"]["run"]["used"]), (1, {"ready": 1}, 1))
        self.assertEqual((reply["revision"]["comparison"]["verdict"], reply["revision"]["latest_snapshot"]["revision"]), ("unexpected", REV))
        self.assertEqual(reply["revision"]["latest_snapshot"]["events"], 4)
        self.assertEqual(self.ctx("pending")["urgent"]["first"][0]["code"], "revision_unexpected")
        editorial = self.ctx("editorial")
        self.assertEqual(editorial["variants"]["adopted"]["variant"], variant)
        self.assertEqual(editorial["references"], {"references": 1, "analyses": 0, "selections": 0, "kits": 0})
        self.assertTrue(reference)

    def test_the_story_selection_music_and_reframe_documents_are_read_by_their_sections(self):
        from cutbridge.reframe import FORMAT_NAMES
        from cutbridge.records.media import DIMENSION_NAMES
        identity = {"path": str(self.clip), "bytes": self.clip.stat().st_size, "modified_ns": str(self.clip.stat().st_mtime_ns), "sha256": "e" * 64}
        self.server("story", {"timeline": {"rate": "30/1", "length": 900}, "structure": [{"id": direction.new_id(), "role": "hook", "preferred": 2}],
                              "sequences": [{"id": direction.new_id(), "role": "hook", "start": 0, "end": 60, "min": 30, "preferred": 60, "max": 90,
                                             "filled": 60}],
                              "curve": [], "order": [], "discarded": [], "unresolved": [], "status": "partial"})
        self.server("selection", {"generation": "g1", "recipe": "vlog@1", "weights": {name: 0.5 for name in DIMENSION_NAMES}, "sources": [],
                                  "candidates": [], "decisions": [], "groups": [], "relations": [], "pool": {}, "normalisation": "none"})
        self.server("music_map", {"target": identity, "audio_stream": 0, "start": 0, "end": 10, "segments": [], "gaps": [], "recipe": {}})
        self.server("reframe", {"source": {"path": identity["path"], "bytes": identity["bytes"], "modified_ns": identity["modified_ns"]},
                                "geometry": {"width": 1920, "height": 1080, "rotation": 0, "pixel_aspect": "1/1", "rate": "30/1",
                                             "display_width": "1920", "display_height": "1080", "variable_rate": False},
                                "format": {"name": FORMAT_NAMES[0], "identity": direction.new_id(), "width": 1080, "height": 1920},
                                "limits": {"max_speed": 1, "max_acceleration": 5, "dead_zone": 0.05, "hold_seconds": 0.5}, "step": 1.0,
                                "grid": {"columns": 1, "rows": 1}, "regions": [], "shots": [], "metrics": {}, "baselines": {}, "review": [], "choices": []})
        editorial = self.ctx("editorial")
        self.assertEqual(editorial["story"]["sequences"], 1)
        self.assertEqual((editorial["story"]["order"], editorial["story"]["discarded"], editorial["story"]["unresolved"]), (0, 0, 0))
        self.assertEqual((editorial["selection"]["generation"], editorial["selection"]["candidates"]), ("g1", 0))
        self.assertEqual((editorial["music"]["start"], editorial["music"]["end"], editorial["music"]["audio_stream"]), (0, 10, 0))
        self.assertEqual((editorial["reframe"]["format"], editorial["reframe"]["shots"], editorial["reframe"]["choices"]), (FORMAT_NAMES[0], 0, 0))

    def test_a_document_changed_on_disk_is_unavailable_in_its_section_and_the_rest_stands(self):
        self.server("comparison", {"before": direction.new_id(), "after": direction.new_id(), "digests": {"before": "c" * 64, "after": "d" * 64},
                                   "verdict": "no_change", "counts": {}, "coverage": {}, "unverified": [], "unresolved": []})
        self.brief()
        comparison = next(row for row in self.ws().index().items() if row[1]["type"] == "comparison")[0]
        path = self.folder / "documents" / f"{comparison}.json"
        path.write_text(path.read_text(encoding="utf-8").replace("no_change", "missing"), encoding="utf-8")
        reply = self.ctx("technical")
        self.assertIsNone(reply["revision"])
        self.assertIsNotNone(self.ctx("summary")["brief"])

    def test_the_summary_stays_small_with_many_open_questions_and_long_text(self):
        self.brief("Trailer. " + "Une question très longue ? " * 80)
        reply = self.ctx("summary")
        self.assertLess(len(json.dumps(reply, ensure_ascii=False).encode("utf-8")), 4096)
        self.assertNotIn("question", reply["brief"])

    def test_two_hundred_documents_and_forty_jobs_keep_the_summary_small(self):
        self.brief("Trailer. " + "Une scène très longue. " * 150)
        for number in range(200):
            self.server("comparison", {"before": direction.new_id(), "after": direction.new_id(), "digests": {"before": "c" * 64, "after": "d" * 64},
                                       "verdict": "no_change", "counts": {"n": number}, "coverage": {}, "unverified": [], "unresolved": []})
        plan = self.plan()
        for unit in range(40):
            self.execution(plan, unit % 2, "submitted", uuid.uuid4().hex)
        reply = self.ctx("summary")
        self.assertLess(len(json.dumps(reply, ensure_ascii=False).encode("utf-8")), 4096)
        self.assertEqual((reply["counts"]["documents"], reply["jobs"]["unresolved"]), (242, 40))   # 200 comparisons, brief, plan, 40 executions

    def test_a_claimed_job_with_no_reply_is_interrupted_when_the_connector_is_gone_and_looking_writes_nothing(self):
        job, expired = uuid.uuid4().hex, uuid.uuid4().hex
        self.execution(self.plan(), 0, "submitted", job)
        self.queue(job)
        self.queue(expired, expires_in=-60)
        (self.home / "processing").mkdir(exist_ok=True)
        (self.home / "requests" / f"{job}.json").rename(self.home / "processing" / f"{job}.json")   # claimed by a connector that then stopped
        before = tree(self.home)
        reply = self.ctx("jobs")
        step = self.ctx("next")
        self.assertEqual(tree(self.home), before)                       # the expired request is not settled by looking
        self.assertTrue((self.home / "requests" / f"{expired}.json").exists())
        self.assertEqual([(item["state"], item["basis"]) for item in reply["jobs"]], [("interrupted", "connector")])
        self.assertEqual((step["action"], step["who"]), ("interrupted_job", "user"))

    def test_a_recorded_interrupted_execution_is_reconciled_after_a_restart_and_never_replayed(self):
        job = uuid.uuid4().hex
        interrupted = self.execution(self.plan(), 0, "interrupted", job, error="the connector was interrupted: poll the job or restart VEGAS")
        step = self.ctx("next")
        self.assertEqual((step["action"], step["who"], step["call"]["tool"], step["call"]["arguments"]["request"]["execution"]),
                         ("interrupted_job", "user", "cutbridge_edit_plan", interrupted))
        self.assertEqual(self.ctx("jobs")["jobs"][0]["state"], "interrupted")

    # handoff

    def test_a_brief_that_a_1_4_client_replaced_names_the_statements_it_lost(self):
        self.brief("Vlog de 30 secondes, 9:16. Pas de flash.")
        first = next(doc_id for doc_id, info in self.ws().index().items() if info.get("type") == "brief")
        self.assertEqual([item["code"] for item in self.ctx("pending")["urgent"]["first"] if item["code"].startswith("brief_")], [])
        self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided", "supersedes": first}})
        found = [item for item in self.ctx("pending")["urgent"]["first"] if item["code"] == "brief_replaced_by_1_4"]
        self.assertIn(first, found[0]["message"])

    def test_a_key_or_a_password_in_the_request_never_reaches_a_handoff(self):
        keys = ("sk-" + "ant-api03-AAAABBBBCCCCDDDDEEEE", "ghp_" + "AAAABBBBCCCCDDDDEEEEFFFF1234", "AKIA" + "ABCDEFGHIJKLMNOP", "hunter2-hunter2")
        self.brief(f"Vlog de 30 secondes. Clé {keys[0]}, {keys[1]} et {keys[2]}. Mot de passe: {keys[3]}. Garde la scène secrète.")
        text = json.dumps(self.ctx("handoff"), ensure_ascii=False)
        for key in keys:
            self.assertNotIn(key, text)
        self.assertIn("[secret]", text)
        self.assertIn("30 secondes", text)                                     # ordinary words stay, "secret" among them
        self.assertEqual(context.clean("the secret reveal at 0:12, a token gesture"), "the secret reveal at 0:12, a token gesture")

    def test_the_handoff_is_redacted_and_grants_no_media_permission(self):
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"}):
            self.brief("Vlog de 30 secondes, 9:16.")
            self.material()
            self.journal("decision", f"Keep the cold open from {self.clip}.")
            handoff = self.ctx("handoff")
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "none"}):
            from cutbridge.bridge import media_transfer
            self.assertEqual(media_transfer()[0], "none")   # the second session's own permission
        values = list(strings(handoff))
        keys = set(key_names(handoff))
        self.assertFalse(any(str(self.root) in value for value in values))
        self.assertFalse(any(re.search(r"[A-Za-z]:[\\/]", value) for value in values))
        self.assertTrue(keys.isdisjoint({"author", "media_transfer", "session", "session_label", "inline_image", "bytes", "names"}), keys)
        self.assertFalse(handoff["media"]["inherited"])
        self.assertIn("personal absolute paths", handoff["excluded"])
        self.assertIn("[path]", handoff["decisions"]["recent"][0]["text"])
        self.assertEqual(handoff["sources"]["items"], 1)
        self.assertNotIn("clip.mp4", json.dumps(handoff))

    def test_a_default_handoff_emits_only_the_allowlisted_keys(self):
        # Every key a default handoff may carry. A new key fails here until it is read, redacted and listed.
        top = {"audit", "brief", "budget", "decisions", "excluded", "intention", "jobs", "kind", "live", "media", "next", "pending", "plans",
               "protection", "snapshot", "sources", "stale_documents", "version", "workspace"}
        below = {"action", "alternatives", "basis", "call", "deliveries", "directions", "entries", "exhausted", "files", "id", "inherited", "items",
                 "iterations", "journal_seq", "kinds", "limit", "mode_set", "moment", "protected", "question", "recent", "remaining", "request",
                 "requirements", "requirements_total", "rule", "sealed", "seq", "sketches", "strength", "text", "topic", "total", "unsolicited",
                 "used", "who", "why"}
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"}):
            self.brief("Vlog de 30 secondes, 9:16.")
            self.material()
            self.journal("decision", f"Keep the cold open from {self.clip}.")
            handoff = self.ctx("handoff")
        self.assertEqual(set(handoff), top)
        self.assertEqual(set(key_names(handoff)), top | below, sorted(set(key_names(handoff)) ^ (top | below)))

    def test_the_handoff_names_a_document_an_amendment_made_stale_with_its_journal_number(self):
        old = self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(self.folder),
                                                   "request": {"document": brief.draft_brief("Trailer de 45 s.")[0]}})["id"]
        self.bridge.call("cutbridge_brief", {"action": "seal", "workspace": str(self.folder), "request": {"id": old}})
        intention = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Cut tight.", "inputs": {"brief": old, "topics": ["duration"]}}})["id"]
        self.bridge.call("cutbridge_direction", {"action": "seal", "workspace": str(self.folder), "id": intention})
        document = brief.draft_brief("Trailer de 60 s.")[0]
        document["supersedes"] = old
        amended = self.bridge.call("cutbridge_brief", {"action": "amend", "workspace": str(self.folder), "request": {"document": document}})
        self.assertEqual([item["id"] for item in amended["stale"]], [intention])
        handoff = self.ctx("handoff")
        self.assertEqual([(item["id"], item["journal"]) for item in handoff["stale_documents"]], [(intention, amended["stale"][0]["sealed_seq"])])

    def test_a_second_model_receives_no_attachment_from_the_handoff(self):
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"}):
            self.material()
            self.journal("decision", "Keep the cold open.")
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "none"}):
            status, _ = self.cli("cutbridge_status", {})
            handoff, _ = self.cli("cutbridge_project_context", {"action": "handoff", "workspace": str(self.folder)})
        self.assertEqual(status["media_transfer"], "none")
        self.assertFalse(handoff["media"]["inherited"])
        self.assertTrue(set(key_names(handoff)).isdisjoint({"image", "images", "inline_image", "base64", "content", "attachment"}))

    # views, restart and degraded lots

    def test_every_view_answers_on_an_empty_and_on_a_populated_workspace(self):
        views = ("summary", "editorial", "technical", "pending", "full", "jobs", "handoff", "next", "live")
        for folder in (self.folder, self.populated()):
            self.folder = folder
            for view in views:
                with self.subTest(view=view, folder=folder.name):
                    reply = self.ctx(view)
                    self.assertIsInstance(reply, dict)
                    if view == "summary":
                        self.assertIn("next", reply)
                    if view == "next":
                        self.assertIn("action", reply)
                    if view == "live":
                        self.assertIn(reply["state"], ("disconnected", "unavailable", "unrecorded", "changed_session", "changed_revision",
                                                       "changed_tracks", "verified_continuation"))

    def populated(self):
        folder = self.workspace("populated")
        self.folder = folder
        self.brief()
        self.put("intention", stance="Quiet.")
        self.material()
        self.execution(self.plan(), 0, "completed", uuid.uuid4().hex, revision_after=REV)
        self.journal("decision", "Kept.")
        return folder

    def test_a_new_reader_gets_the_same_verdict_as_the_one_before(self):
        self.execution(self.plan(), 0, "completed", uuid.uuid4().hex, revision_after=REV)
        self.online()
        self.connector({"project_token": TOKEN, "revision": REV, "tracks": []})
        first = self.ctx("live")
        restarted = Bridge(self.home).call("cutbridge_project_context", {"action": "live", "workspace": str(self.folder)})
        self.assertEqual((first["state"], restarted["state"]), ("verified_continuation", "verified_continuation"))
        self.assertEqual(restarted["recorded"], first["recorded"])

    def test_a_corrupt_index_is_unavailable_and_the_rest_of_the_digest_stands(self):
        self.brief()
        (self.folder / "index").mkdir()
        (self.folder / "index" / "media.sqlite").write_bytes(b"not a database" * 40)
        reply = self.ctx("summary")
        self.assertIn("index", reply["unavailable"])
        self.assertIsNotNone(reply["brief"])
        self.assertEqual(reply["next"]["action"], "answer_question")

    def test_an_empty_index_is_read_as_built_with_no_sources(self):
        from cutbridge.index import open_index
        with open_index(self.ws(), create=True):
            pass
        reply = self.ctx("technical")
        self.assertEqual((reply["sources"]["index"]["built"], reply["sources"]["index"]["sources"], reply["sources"]["index"]["status"]), (True, 0, {}))
        self.assertEqual(reply["unavailable"], {})

    def test_the_last_audit_reports_its_freshness_against_the_file_on_disk(self):
        target = {"path": str(self.clip), "bytes": self.clip.stat().st_size, "modified_ns": str(self.clip.stat().st_mtime_ns)}
        self.server("audit", {"target": target, "audit_key": "0" * 24, "verdict": "pass", "scope": "render", "counts": {},
                              "coverage": [{"check": "duration", "domain": "video", "required": True, "status": "measured"}], "findings": []})
        self.assertEqual(self.ctx("summary")["audit"]["freshness"], "current")
        time.sleep(0.01)
        self.clip.write_bytes(b"synthetic bytes, edited")
        reply = self.ctx("pending")
        self.assertEqual(self.ctx("summary")["audit"]["freshness"], "changed")
        self.assertIn("audit_changed", {item["code"] for item in reply["urgent"]["first"]})

    def test_a_plan_whose_source_changed_on_disk_is_stale_and_the_next_step_replans_it(self):
        plan = self.server("edit_plan", {"title": "Trailer", "purpose": "build", "timeline": {"rate": "30/1", "length": 900, "width": 1920, "height": 1080},
                                         "sources": [{"key": "s1", "path": str(self.clip), "bytes": self.clip.stat().st_size,
                                                      "modified_ns": str(self.clip.stat().st_mtime_ns)}],
                                         "tracks": [{"key": "v1", "type": "video", "order": 0, "role": "picture"}], "items": [], "inputs": {}})
        self.brief()
        self.assertEqual(self.ctx("summary")["plans"][0]["stale"], [])
        self.clip.write_bytes(b"a different length of content")
        reply = self.ctx("next")
        self.assertEqual(self.ctx("summary")["plans"][0]["stale"][0]["input"], "s1")
        self.assertEqual((reply["action"], reply["call"]["arguments"]["request"]["id"]), ("replan_stale", plan))
        handed = self.ctx("handoff")
        self.assertEqual((handed["plans"][0]["state"], handed["plans"][0]["stale"][0]["input"]), ("not started", "s1"))      # the next agent is told why
        # Once every unit of it is on the timeline, a changed input asks for nothing: what was made stays as it was made.
        self.server("execution", {"plan": plan, "unit": 0, "units": 1, "steps_sha256": "a" * 64, "project_token": TOKEN, "revision_before": "0" * 16,
                                  "preview_id": "b" * 32, "authorized": {"by": "user", "text": "Yes."}, "state": "completed", "job_id": "1" * 32})
        handed = self.ctx("handoff")
        self.assertEqual(handed["plans"][0]["state"], "applied")
        self.assertNotEqual(handed["next"]["action"], "replan_stale")
        self.assertEqual({item["strength"] for item in handed["brief"]["requirements"]} - {"must", "forbidden"}, set())
        self.assertEqual(handed["brief"]["requirements_total"], len(handed["brief"]["requirements"]))

    def test_a_compact_cli_keeps_the_cursor_and_the_next_step_and_a_second_process_pages_on(self):
        self.brief()
        self.journal("decision", "One.")
        self.journal("decision", "Two.")
        first, _ = self.cli("cutbridge_project_context", {"action": "full", "workspace": str(self.folder), "limit": 2})
        self.assertTrue(first["next_cursor"])
        second, _ = self.cli("cutbridge_project_context", {"action": "full", "workspace": str(self.folder), "limit": 2, "cursor": first["next_cursor"]})
        self.assertEqual(len(second["rows"]), 2)
        summary, _ = self.cli("cutbridge_project_context", {"action": "summary", "workspace": str(self.folder)})
        self.assertIn("next", summary)

    # two-client walkthrough (adapter-level evidence)

    def mcp(self, messages):
        env = {**os.environ, "CUTBRIDGE_MEMORY": str(self.root / "memory")}
        env.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        text = "\n".join(json.dumps(message) for message in messages) + "\n"
        process = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.home)], input=text, capture_output=True, text=True,
                                 encoding="utf-8", cwd=ROOT, env=env, timeout=120)
        self.assertEqual(process.returncode, 0, process.stderr)
        return [json.loads(line) for line in process.stdout.splitlines() if line.strip()], len(process.stdout.encode("utf-8"))

    def cli(self, tool, arguments, summary=True):
        path = self.root / f"args-{uuid.uuid4().hex}.json"
        path.write_text(json.dumps(arguments), encoding="utf-8")
        command = [sys.executable, "-m", "cutbridge", "--home", str(self.home), "--call", tool, "--arguments-file", str(path)]
        command += ["--summary"] if summary else []
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
                                 env={**os.environ, "CUTBRIDGE_MEMORY": str(self.root / "memory")}, timeout=120)
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout), len(process.stdout.encode("utf-8"))

    def test_two_clients_continue_in_both_directions_with_no_vegas_request(self):
        init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                                              "clientInfo": {"name": "walkthrough-a", "version": "0"}}}
        ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}

        def tool(identifier, name, arguments):
            return {"jsonrpc": "2.0", "id": identifier, "method": "tools/call", "params": {"name": name, "arguments": arguments}}

        def payload(replies, identifier):
            return json.loads(next(reply for reply in replies if reply.get("id") == identifier)["result"]["content"][0]["text"])

        before = self.requests()
        draft, _ = brief.draft_brief("Vlog de 30 secondes, 9:16.")
        first, first_bytes = self.mcp([init, ready, tool(1, "cutbridge_brief", {"action": "store", "workspace": str(self.folder), "request": {"document": draft}}),
                                       tool(2, "cutbridge_direction", {"action": "put", "workspace": str(self.folder),
                                                                       "document": {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Quiet, then fast."}})])
        brief_id = payload(first, 1)["id"]
        resumed, cli_bytes = self.cli("cutbridge_project_context", {"action": "summary", "workspace": str(self.folder)})
        self.assertEqual((resumed["brief"]["id"], resumed["intention"]["stance"]), (brief_id, "Quiet, then fast."))
        self.cli("cutbridge_direction", {"action": "journal", "workspace": str(self.folder), "entry": {"kind": "decision", "text": "Keep the 9:16 frame."}},
                 summary=False)
        second, second_bytes = self.mcp([init, ready, tool(3, "cutbridge_project_context", {"action": "handoff", "workspace": str(self.folder)})])
        handoff = payload(second, 3)
        self.assertIn("Keep the 9:16 frame.", json.dumps(handoff, ensure_ascii=False))
        self.assertNotIn("walkthrough-a", json.dumps(handoff))
        self.assertEqual(self.requests(), before)
        self.assertEqual(handoff["brief"]["id"], brief_id)
        # Adapter-level evidence only: two processes of this code, not two models.
        print(f"[adapter-level walkthrough] MCP write {first_bytes} B; CLI resume {cli_bytes} B; MCP handoff {second_bytes} B; "
              f"mailbox requests added {len(self.requests() - before)}; VEGAS requests 0", file=sys.stderr)

    def session(self, client, calls):
        """One MCP process under a client label: the payload of each tools/call in order, and the bytes it wrote."""
        init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                                              "clientInfo": {"name": client, "version": "0"}}}
        messages = [init, {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        messages += [{"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                     for index, (name, arguments) in enumerate(calls, 1)]
        replies, size = self.mcp(messages)
        return [json.loads(next(reply for reply in replies if reply.get("id") == index)["result"]["content"][0]["text"])
                for index in range(1, len(calls) + 1)], size

    def test_a_page_token_moves_from_mcp_to_cli_and_back_to_mcp_with_no_transcript(self):
        # Adapter-level evidence: separate processes of this code under client labels, not a model switch.
        before = self.requests()
        draft, _ = brief.draft_brief("Vlog de 30 secondes, 9:16.")
        folder = str(self.folder)
        writes = [("cutbridge_brief", {"action": "store", "workspace": folder, "request": {"document": draft}}),
                  ("cutbridge_direction", {"action": "put", "workspace": folder,
                                           "document": {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Quiet, then fast."}}),
                  *[("cutbridge_direction", {"action": "journal", "workspace": folder, "entry": {"kind": kind, "text": text}})
                    for kind, text in (("decision", "Keep the 9:16 frame."), ("decision", "Cut the intro."), ("checkpoint", "Story chosen."))]]
        first, first_bytes = self.session("walkthrough-a", [*writes, ("cutbridge_project_context", {"action": "full", "workspace": folder, "limit": 2})])
        brief_id = first[0]["id"]
        page_one = first[-1]
        self.assertEqual(len(page_one["rows"]), 2)
        # The CLI resumes with the token from the MCP reply: the compact output keeps next_cursor, and the rows stay whole.
        page_two, cli_bytes = self.cli("cutbridge_project_context", {"action": "full", "workspace": folder, "limit": 2, "cursor": page_one["next_cursor"]})
        self.assertEqual(len(page_two["rows"]), 2)
        self.assertIn("next_cursor", page_two)
        # Back to MCP, under a second label, with the token the CLI printed.
        page_three, third_bytes = self.session("walkthrough-b", [("cutbridge_project_context", {"action": "full", "workspace": folder, "limit": 2,
                                                                                               "cursor": page_two["next_cursor"]})])
        page_four, fourth_bytes = self.session("walkthrough-b", [("cutbridge_project_context", {"action": "full", "workspace": folder, "limit": 2,
                                                                                                "cursor": page_three[0]["next_cursor"]})])
        self.assertIsNone(page_four[0]["next_cursor"])   # the last page ends the walk
        rows = [row for page in (page_one, page_two, page_three[0], page_four[0]) for row in page["rows"]]
        keys = [row.get("id") or f"journal {row.get('journal')}" for row in rows]
        self.assertEqual(len(keys), len(set(keys)), "every row comes once across the hops")
        self.assertEqual(len(rows), 8)   # two documents and six journal entries (init, two puts, three entries)
        # The last hop is the CLI again: a short summary of the recorded state, with the handoff written by MCP under a third label.
        summary, _ = self.cli("cutbridge_project_context", {"action": "summary", "workspace": folder})
        self.assertEqual(summary["brief"]["id"], brief_id)
        handoff_reply, handoff_bytes = self.session("walkthrough-c", [("cutbridge_project_context", {"action": "handoff", "workspace": folder})])
        handoff = handoff_reply[0]
        text = json.dumps(handoff, ensure_ascii=False)
        self.assertIn("Keep the 9:16 frame.", text)
        self.assertIn("Story chosen.", text)
        self.assertEqual(handoff["brief"]["id"], brief_id)
        self.assertNotIn("walkthrough-", text)   # client labels are session labels: never carried into a handoff
        self.assertEqual(self.requests(), before)   # no VEGAS request in any hop
        print(f"[adapter-level walkthrough] MCP write {first_bytes} B; CLI page {cli_bytes} B; MCP page {third_bytes} B; "
              f"MCP page {fourth_bytes} B; MCP handoff {handoff_bytes} B; mailbox requests added {len(self.requests() - before)}; "
              f"VEGAS requests 0", file=sys.stderr)


class RecoveryAndRedactionTests(unittest.TestCase):
    """Audit memory-brief-context O4, O5, O6: a refused job is final, journal blockers come first, a comma in a name does not leak."""

    def test_a_refused_job_is_final_and_never_unresolved(self):
        self.assertEqual(RECORDED_JOB["refused"], "refused")
        self.assertNotIn("refused", UNRESOLVED)

    def test_a_journal_blocker_puts_verify_before_any_other_step(self):
        st = {"jobs": [], "plans": [], "budget": {}, "unavailable": {}, "brief_row": {}, "questions": [{"topic": "duration", "question": "How long?"}],
              "issues": [{"code": "journal_unreadable", "severity": "blocker", "message": "x", "next": "y"}]}
        self.assertEqual(_next(st)["action"], "verify_journal")
        st["issues"] = [{"code": "job_interrupted", "severity": "blocker", "message": "x", "next": "y"}]
        self.assertEqual(_next(st)["action"], "answer_question")

    def test_a_path_with_a_comma_in_its_name_leaves_no_tail(self):
        self.assertNotIn("v2", clean("C:\\Users" + "\\ana\\Videos\\Mon Film, v2.mp4 ok"))
        self.assertNotIn("x.mp4", clean("/home/" + "ana/" + "d" * 90 + "/x.mp4"))


if __name__ == "__main__":
    unittest.main()
