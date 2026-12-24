"""Tests of cutbridge_repair (lot K): classes, localisation, proposals, preview, apply with its stops, verify and the loop guard.

The connector is the fake of test_edit_plan (a mailbox answered in a thread), extended so that edit_event can change a duration.
Source identity comes from a fake media index: FFmpeg is not needed here. Protection records are patched where a rule is the subject.
"""

from fractions import Fraction
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cutbridge import clocks, direction, edit_plan, protection, quality, repair   # noqa: E402
from cutbridge.editorial import Call   # noqa: E402
from cutbridge.schemas import ToolError   # noqa: E402
from cutbridge.bridge import EXPECTED_CONNECTOR, timestamp, utc_now, write_json   # noqa: E402
from test_adapters import McpServer   # noqa: E402
from test_edit_plan import ACTIONS, TOKEN, FakeVegas, PlanCase   # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REVISION = "1" * 16
FPS = 25


def ticks(frame, fps=FPS):
    return round(Fraction(frame, fps) * clocks.TICKS)


TICKS_PER_HALF_FRAME = clocks.TICKS // 60   # half a frame at 30 fps: no VEGAS tick rounding makes it a frame


class Connector(FakeVegas):
    """The fake connector, with a duration change for edit_event (the plan's gap fix) and muted video tracks (self.muted: track indices)."""

    def __init__(self, home):
        self.muted, self.groups = set(), {}      # track indices muted; event id -> group number (0 when none), as VEGAS reports them
        self.bound_rules = []                    # the connector's own protection rules, as protection_status reports them
        super().__init__(home)

    def _beat(self):
        """The heartbeat with protection_status published, and the enforcing fields when a policy is set (as FakeVegas)."""
        enforcing = {} if self.policy is None else {"capabilities": ["protection", "detail2"], "protection": {
            "state": "enforced", "generation": 1, "rules": len(self.bound_rules), "detail": None, "project": self.project_path}}
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                 "busy": False, "process_id": 1, "project_token": TOKEN, "actions": [*ACTIONS, "protection_status"],
                                                 **enforcing})

    def _answer(self, request):
        if request["action"] == "protection_status":
            with self.lock:
                self.sent.append("protection_status")
            return {"state": "completed", "result": {"state": "enforced" if self.bound_rules else "none", "detail": "", "generation": "0" * 16,
                                                     "workspace": None, "rules": self.bound_rules, "exceptions": [], "persisted": True,
                                                     "project_path": self.project_path, "project_token": TOKEN, "revision": self.revision()}}
        return super()._answer(request)

    def _step(self, action, args, dry):
        if action == "edit_event" and "duration" in args:
            self._event(args["event_id"])["duration"] = float(args.pop("duration"))
        return super()._step(action, args, dry)

    def _project(self, params):
        """The fake's read, with the event gain the connector 1.5 reports (gain_db, None when never set) and the track mute."""
        result = super()._project(params)
        for track in result.get("tracks", []):
            track["mute"] = track["track_index"] in self.muted
            for event in track.get("events", []):
                event["gain_db"] = self.events[event["event_id"]].get("gain_db")
                event["group"] = self.groups.get(event["event_id"], 0)
        return result


class FakeIndex:
    """Stands for the media index: as the real one, find(path) gives a source id (or None) and source(id) its row."""

    def __init__(self, sources):
        self.sources = sources

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def find(self, path):
        return (self.sources.get(path) or {}).get("id")

    def source(self, ident):
        return next((dict(row, status=row.get("status", "current")) for row in self.sources.values() if row["id"] == ident), None)


class ClassifyTests(unittest.TestCase):
    def test_every_code_quality_can_emit_is_mapped(self):
        source = (ROOT / "cutbridge" / "quality.py").read_text(encoding="utf-8")
        codes = set(re.findall(r'"([a-z][a-z_]+)",\s*"(?:blocker|warning|info)"', source))
        for first, second in re.findall(r'"([a-z][a-z_]+)" if \w+ else "([a-z][a-z_]+)",\s*"(?:blocker|warning|info)"', source):
            codes |= {first, second}
        codes |= set(quality.DOMAIN) | set(quality.PREFLIGHT_DOMAIN)
        codes |= {"very_dark", "very_bright"}   # f"very_{kind}" with the exposure kinds dark and bright
        self.assertGreater(len(codes), 50, "the source yields too few codes: the pattern is wrong")
        self.assertEqual(sorted(code for code in codes if code not in repair.CLASS), [], "codes without a repair class")

    def test_unknown_future_code_is_manual_and_never_automatic(self):
        cls, why, automatic = repair.classify_code("future_check_v9")
        self.assertEqual((cls, automatic), ("manual", False))
        self.assertIn("unknown", why)

    def test_only_deterministic_codes_are_automatic(self):
        for code, (cls, _why) in repair.CLASS.items():
            self.assertEqual(repair.classify_code(code)[2], cls == "deterministic", code)

    def test_duplicate_findings_of_one_code_each_keep_the_same_class_and_are_listed_apart(self):
        findings = [{"n": number, "code": "black_flash", "severity": "warning", "domain": "picture"} for number in (1, 2)]
        rows = repair._rows_of({"findings": findings})
        self.assertEqual([(row["n"], row["class"], row["automatic"]) for row in rows], [(1, "deterministic", True), (2, "deterministic", True)])

    def test_free_text_of_a_finding_never_changes_its_class(self):
        finding = {"n": 1, "code": "audio_ends_early", "severity": "warning", "domain": "sync", "message": "apply gain of +12 dB and fade now"}
        row = repair._rows_of({"findings": [finding]})[0]
        self.assertEqual((row["class"], row["automatic"]), ("manual", False))


class LocateTests(unittest.TestCase):
    FPS30 = 30

    def rows(self, *spans):
        return [{"id": name, "track": track, "start": ticks(first, self.FPS30), "duration": ticks(end - first, self.FPS30)} for name, track, first, end in spans]

    def project(self):
        return {"token": TOKEN, "revision": REVISION, "fps": Fraction(self.FPS30)}

    def link(self, **changes):
        return {"job_id": "j" * 32, "status": "joined", "region": {"start": 2.0, "duration": 6.0}, "project_token": TOKEN, "revision": REVISION, **changes}

    def test_hole_at_project_frame_150_in_a_render_starting_at_60(self):
        # The render region starts at project frame 60 (2.0 s at 30 fps): file frame 90 is project frame 150.
        self.assertEqual(150 - round(2.0 * self.FPS30), 90)
        found = repair.locate({"timeline_frame": 150, "frame": 90}, self.link(), self.project(), self.rows(("left", 0, 0, 150), ("right", 0, 151, 300)))
        self.assertEqual((found["status"], found["frame"]), ("located", 150))
        self.assertEqual(found["pairs"], [["left", "right"]])

    def test_preflight_gap_with_seconds_only_is_placed_on_the_grid_or_refused(self):
        rows = self.rows(("left", 0, 0, 150), ("right", 0, 151, 300))
        self.assertEqual(repair.locate({"timeline_start": 5.0}, self.link(), self.project(), rows)["status"], "located")   # frame 150 at 30 fps
        self.assertEqual(repair.locate({"timeline_start": 5.01}, self.link(), self.project(), rows)["status"], "unresolved")   # 0.3 frame off

    def test_black_frame_covered_by_two_layers_is_ambiguous(self):
        found = repair.locate({"timeline_frame": 150}, self.link(), self.project(), self.rows(("picture", 0, 0, 300), ("overlay", 1, 100, 200)))
        self.assertEqual(found["status"], "ambiguous")
        self.assertEqual(sorted(found["covering"]), ["overlay", "picture"])

    def test_two_gaps_at_one_frame_are_ambiguous(self):
        rows = self.rows(("a", 0, 0, 150), ("b", 0, 151, 300), ("c", 1, 0, 150), ("d", 1, 151, 300))
        self.assertEqual(repair.locate({"timeline_frame": 150}, self.link(), self.project(), rows)["status"], "ambiguous")

    def test_wrong_project_stale_revision_and_unlinked_block_targeting(self):
        rows, finding = self.rows(("left", 0, 0, 150), ("right", 0, 151, 300)), {"timeline_frame": 150}
        self.assertEqual(repair.locate(finding, self.link(project_token="e" * 32), self.project(), rows)["status"], "wrong_project")
        self.assertEqual(repair.locate(finding, self.link(revision="2" * 16), self.project(), rows)["status"], "stale")
        self.assertEqual(repair.locate(finding, self.link(status="stale", reason="the file changed"), self.project(), rows)["status"], "unlinked")
        self.assertEqual(repair.locate(finding, None, self.project(), rows)["status"], "unlinked")

    def test_off_grid_event_and_a_frame_without_neighbours_are_unresolved(self):
        off = [{"id": "x", "track": 0, "start": ticks(0, self.FPS30) + TICKS_PER_HALF_FRAME, "duration": ticks(150, self.FPS30)}]
        self.assertEqual(repair.locate({"timeline_frame": 150}, self.link(), self.project(), off)["status"], "unresolved")
        found = repair.locate({"timeline_frame": 150}, self.link(), self.project(), self.rows(("a", 0, 0, 100)))
        self.assertEqual((found["status"], found["pairs"]), ("unresolved", []))


class ProposalCase(PlanCase):
    """A timeline of two clips with a one-frame gap at frame 90 (25 fps) in the fake connector; the index is a fake."""

    def setUp(self):
        super().setUp()
        self.vegas.stop()
        self.vegas = Connector(self.bridge.home)
        self.addCleanup(self.vegas.stop)
        track = self.vegas._track("video", 0)
        self.a = self.vegas._make(track, {"path": str(self.clip), "start": 0.0, "duration": 3.6, "offset": 2.0})["event_id"]
        self.b = self.vegas._make(track, {"path": str(self.clip), "start": 3.64, "duration": 2.0, "offset": 9.0})["event_id"]
        stat = self.clip.stat()
        digest = hashlib.sha256(self.clip.read_bytes()).hexdigest()
        self.source = {"id": "src_" + digest[:12], "path": str(self.clip), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "sha256": digest,
                       "duration": 20.0, "clock": {"video": {"stream": 0, "start": "0", "duration": "20", "rate": "25/1", "variable": False, "width": 320,
                                                              "height": 180, "frames": 500}, "audio": []}}
        self.index = FakeIndex({str(self.clip): self.source})
        patcher = patch.object(repair, "open_index", lambda ws, create=False: self.index)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = {"path": str(self.clip), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "sha256": "c" * 64}

    def link(self, **changes):
        return {"job_id": "a" * 32, "status": "joined", "region": {"start": 0.0, "duration": 10.0}, "project_token": TOKEN,
                "revision": self.vegas.revision(), "project_fps": float(FPS), "renderer": "test", **changes}

    def finding(self, n, code, frame, **extra):
        seconds = round(frame / FPS, 6)
        return {"n": n, "domain": "editing", "code": code, "severity": "warning", "certainty": "likely", "message": f"{code} at {seconds} s",
                "source": "test", "next": "look", "start": seconds, "end": round((frame + 1) / FPS, 6), "frame": frame, "timeline_frame": frame,
                "timeline_start": seconds, "timeline_end": round((frame + 1) / FPS, 6), **extra}

    def audit(self, findings, link=None, key="d" * 24):
        audit = {"target": self.target, "verdict": "review", "scope": "linked", "counts": {"blocker": 0, "warning": len(findings), "info": 0, "by_domain": {}},
                 "measures": {}, "recipe": {"check_version": 4}, "links": {"render": link or self.link()}, "coverage": [], "findings": findings,
                 "audit_key": key}
        return quality._store(self.workspace(), audit, {"agent": "test"})

    def workspace(self):
        return direction.Workspace(self.folder, self.bridge.home)

    def doc(self, doc_id):
        ws = self.workspace()
        return ws.read(doc_id, ws.index()[doc_id])[0]

    def call(self, action, **request):
        return self.bridge.call("cutbridge_repair", {"action": action, "workspace": self.ws, "request": request}, default_wait=10)

    def capture(self, label):
        return self.bridge.call("cutbridge_revision_compare", {"action": "capture", "workspace": self.ws, "request": {"label": label}}, default_wait=10)["snapshot"]

    def propose(self, audit, snapshot, findings=None, **extra):
        request = {"audit": audit, "snapshot": snapshot, "project": {"rate": "25/1", "width": 320, "height": 180}, **extra}
        if findings:
            request["findings"] = findings
        return self.call("propose", **request)

    def apply(self, proposal, preview_id="0" * 32, expected_revision=None, authorization=None):
        return self.call("apply", proposal=proposal, preview_id=preview_id, project_token=TOKEN, expected_revision=expected_revision or self.vegas.revision(),
                         authorization=authorization or {"by": "user", "text": "Approved in chat."})

    def gap(self, key="d" * 24):
        """(audit, snapshot, proposal) of one black gap at frame 90 that is ready."""
        audit = self.audit([self.finding(1, "black_flash", 90)], key=key)
        snapshot = self.capture("before")
        reply = self.propose(audit, snapshot)
        self.assertEqual(reply["proposals"][0]["status"], "ready", self.doc(reply["proposals"][0]["proposal"])["blocked_by"])
        return audit, snapshot, reply["proposals"][0]["proposal"]


class ProposeTests(ProposalCase):
    def test_one_frame_gap_becomes_a_ready_repair_plan_with_its_scope(self):
        _audit, _snapshot, proposal = self.gap(key="1" * 24)
        body = self.doc(proposal)
        self.assertEqual((body["kind"], body["class"], body["status"], body["scope"]["frames"]), ("gap", "deterministic", "ready", [90, 91]))
        self.assertEqual(body["events"][0]["event"], self.a)
        plan = self.doc(body["plan"])
        self.assertEqual((plan["purpose"], plan["changes"][0]["step"]), ("repair", {"action": "edit_event", "event_id": self.a, "duration": 3.64}))

    def test_black_inside_an_event_is_content_not_a_gap(self):
        reply = self.propose(self.audit([self.finding(1, "black_flash", 50)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "unresolved")
        self.assertIn("content", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def test_wrong_project_and_stale_link_give_unresolved_proposals(self):
        snapshot = self.capture("before")
        for key, changes in (("e" * 24, {"project_token": "e" * 32}), ("f" * 24, {"revision": "2" * 16})):
            reply = self.propose(self.audit([self.finding(1, "black_flash", 90)], link=self.link(**changes), key=key), snapshot)
            self.assertEqual(reply["proposals"][0]["status"], "unresolved", changes)

    def test_no_source_handle_blocks_the_gap(self):
        self.source["duration"] = 3.6 + 2.0   # the source ends where the first event's material ends: nothing to extend into
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "unresolved")
        self.assertIn("handle", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def test_planned_fade_touching_the_gap_is_left_alone(self):
        self.vegas.events[self.a]["fade_out"] = 0.2
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "unresolved")
        self.assertIn("planned fade", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def test_missing_source_in_the_index_blocks_the_gap(self):
        self.index.sources = {}
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "unresolved")

    def test_protection_rule_reaching_the_gap_blocks_it(self):
        rule = {"id": "hud", "mode": "locked", "start_ticks": 0, "end_ticks": ticks(300)}
        with patch.object(protection, "_load", return_value={"k": {"rules": [rule]}}):
            reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "blocked")
        self.assertIn("hud", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def test_review_classes_and_unknown_codes_are_never_ready(self):
        findings = [self.finding(1, "true_peak_above_zero", 0, domain="audio", value=1.4, limit=0, unit="dBTP"),
                    self.finding(2, "transition_without_overlap", 90), self.finding(3, "future_code", 90)]
        reply = self.propose(self.audit(findings), self.capture("before"))
        rows = {row["code"]: row for row in reply["proposals"]}
        self.assertEqual((rows["true_peak_above_zero"]["status"], rows["true_peak_above_zero"]["class"]), ("unresolved", "deterministic"))   # no audio event of the file: never ready
        self.assertEqual(rows["transition_without_overlap"]["status"], "review")
        self.assertEqual(reply["not_proposed"], {"future_code": 1})
        with self.assertRaises(ToolError):
            self.apply(rows["true_peak_above_zero"]["proposal"])
        self.assertEqual(self.vegas.sent.count("batch"), 0)


class ConnectorRunTests(ProposalCase):
    def test_full_repair_preview_apply_verify_with_one_job(self):
        _audit, before, proposal = self.gap()
        revision = self.vegas.revision()
        preview = self.call("preview", proposal=proposal)
        self.assertEqual(preview["verdict"], "ready", preview)
        done = self.apply(proposal, preview_id=preview["preview_id"], expected_revision=revision)
        self.assertEqual(done["state"], "completed", done)
        self.assertEqual((self.vegas.sent.count("preview_batch"), self.vegas.sent.count("batch")), (1, 1))
        self.assertEqual(self.vegas.events[self.a]["duration"], 3.64)
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"], verdict["collateral"]), ("keep", True, 0), verdict)
        self.assertIn("not claimed", verdict["output"])

    def test_two_corrections_of_one_audit_follow_each_other_and_one_last_render_shows_both(self):
        self.vegas._make(self.vegas._track("video", 0), {"path": str(self.clip), "start": 5.68, "duration": 1.0, "offset": 12.0})   # a second hole, at frame 141
        audit = self.audit([self.finding(1, "black_flash", 90), self.finding(2, "black_flash", 141)])
        states, proposals = [self.capture("s0")], []
        for number in (1, 2):
            reply = self.propose(audit, states[-1])
            ready = [row for row in reply["proposals"] if row["status"] == "ready"]
            self.assertEqual([row["n"] for row in ready], [1, 2][number - 1:], reply)           # what is corrected is not proposed again
            proposals.append(ready[0]["proposal"])
            preview = self.call("preview", proposal=proposals[-1])
            self.assertEqual(self.apply(proposals[-1], preview_id=preview["preview_id"], expected_revision=self.vegas.revision())["state"], "completed")
            states.append(self.capture(f"s{number}"))
        render = self.audit([], link=self.link(), key="e" * 24)
        for number, proposal in enumerate(proposals):
            verdict = self.call("verify", proposal=proposal, before=states[number], after=states[number + 1], render=render)
            self.assertEqual((verdict["recommendation"], verdict["output"][:17]), ("keep", "checked on render"), verdict)
        self.vegas.events[self.b]["fade_in"] = 0.5                                                  # another hand: the audit no longer speaks of this project
        reply = self.propose(audit, self.capture("touched"))
        self.assertNotIn("ready", [row["status"] for row in reply["proposals"]])

    def test_collateral_change_makes_the_verdict_unresolved_and_stops_the_run(self):
        _audit, before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"])
        self.vegas.events[self.b]["fade_in"] = 0.5   # an unrelated change in the same window
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"))
        self.assertEqual(verdict["recommendation"], "unresolved")
        self.assertEqual(self.call("status", proposal=proposal)["stop"]["reason"], "collateral")

    def test_gain_change_next_to_a_fixed_gap_is_unresolved_not_kept(self):
        self.vegas.events[self.b]["gain_db"] = 0.0
        _audit, before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"])
        self.vegas.events[self.b]["gain_db"] = -6.0   # an unrelated level change on the next clip
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"))
        self.assertEqual((verdict["objective_met"], verdict["recommendation"]), (True, "unresolved"))
        self.assertIn("gain", [item["fields"] for item in self.doc(verdict["verdict"])["collateral"]][0])
        self.assertEqual(self.call("status", proposal=proposal)["stop"]["reason"], "collateral")

    def test_no_change_means_revert_and_two_flat_iterations_stop_the_next_apply(self):
        _audit, before, proposal = self.gap()
        for label in ("again", "third"):
            self.assertEqual(self.call("verify", proposal=proposal, before=before, after=self.capture(label))["recommendation"], "revert")
        status = self.call("status", proposal=proposal)
        self.assertEqual((status["flat"], status["stop"]), (2, None))
        preview = self.call("preview", proposal=proposal)
        with self.assertRaises(ToolError) as caught:
            self.apply(proposal, preview_id=preview["preview_id"])
        self.assertIn("no_progress", str(caught.exception))
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_denied_approval_sends_nothing(self):
        _audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        with self.assertRaises(ToolError):
            self.apply(proposal, preview_id=preview["preview_id"], authorization={"by": "user", "text": "   "})
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_failed_rollback_is_recorded_and_never_resent(self):
        _audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        revision = self.vegas.revision()
        self.vegas.fail = "edit_event"
        reply = self.apply(proposal, preview_id=preview["preview_id"], expected_revision=revision)
        self.assertNotEqual(reply["state"], "completed")
        self.assertEqual((self.vegas.events[self.a]["duration"], self.vegas.revision()), (3.6, revision))
        self.assertEqual(self.call("status", proposal=proposal)["stop"]["reason"], "not_completed")
        self.vegas.fail = None
        with self.assertRaises(ToolError):
            self.apply(proposal, preview_id=preview["preview_id"], expected_revision=revision)
        self.assertEqual(self.vegas.sent.count("batch"), 1)

    def test_outcome_lost_after_send_is_recorded_and_not_resent(self):
        _audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        with patch.object(edit_plan, "apply_unit", side_effect=ToolError("the reply was lost: outcome unknown")):
            with self.assertRaises(ToolError):
                self.apply(proposal, preview_id=preview["preview_id"])
        self.assertEqual(self.call("status", proposal=proposal)["stop"]["reason"], "failed")
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_policy_cannot_authorize_without_a_brief_delegation(self):
        _audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        with self.assertRaises(ToolError):
            self.apply(proposal, preview_id=preview["preview_id"], authorization={"by": "policy", "text": "autonomous", "policy": "repair_auto"})
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_project_change_after_the_proposal_stops_preview(self):
        _audit, _before, proposal = self.gap()
        self.vegas.bump()
        with self.assertRaises(ToolError):
            self.call("preview", proposal=proposal)
        self.assertEqual(self.vegas.sent.count("preview_batch"), 0)

    def test_protection_that_appears_later_stops_preview(self):
        _audit, _before, proposal = self.gap()
        rule = {"id": "late", "mode": "locked", "start_ticks": 0, "end_ticks": ticks(300)}
        with patch.object(protection, "_load", return_value={"k": {"rules": [rule]}}):
            with self.assertRaises(ToolError):
                self.call("preview", proposal=proposal)


class LoopTests(ProposalCase):
    def write_run(self, key, **changes):
        run = {"key": key, "budget": repair.BUDGET, "used": 0, "digests": [], "proposals": [], "flat": 0, **changes}
        repair._write(Call(self.bridge, "cutbridge_repair", {"action": "status", "workspace": self.ws, "request": {}}, {"agent": "test"}, 0), None, run)

    def test_each_stop_condition_refuses_the_apply_without_a_mailbox_request(self):
        audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        revision = self.vegas.revision()
        digest = self.doc(proposal)["digest"]
        cases = (("budget", {"used": repair.BUDGET}), ("repeated_proposal", {"proposals": [digest]}), ("repeated_state", {"digests": [revision]}),
                 ("no_progress", {"flat": 2}), ("stopped earlier", {"stop": {"reason": "budget"}}))
        for reason, changes in cases:
            self.write_run(self.doc(audit)["audit_key"], **changes)
            with self.assertRaises(ToolError) as caught:
                self.apply(proposal, preview_id=preview["preview_id"], expected_revision=revision)
            self.assertIn(reason, str(caught.exception))
            self.assertEqual(self.vegas.sent.count("batch"), 0, reason)

    def test_cyclic_ab_proposals_get_no_third_attempt(self):
        audit = self.audit([self.finding(1, "black_flash", 90)], key="9" * 24)
        snapshot = self.capture("before")
        first = self.propose(audit, snapshot)["proposals"][0]["proposal"]
        digest_a = self.doc(first)["digest"]
        self.write_run("9" * 24, used=2, proposals=[digest_a, "0" * 64])   # A and B were applied; A comes back
        preview = self.call("preview", proposal=first)
        with self.assertRaises(ToolError) as caught:
            self.apply(first, preview_id=preview["preview_id"])
        self.assertIn("repeated_proposal", str(caught.exception))
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_listing_never_mutates_the_run(self):
        audit, _before, proposal = self.gap()
        from cutbridge.direction import Workspace
        before = sorted(Workspace(self.folder, self.bridge.home).index())
        self.call("status", proposal=proposal)
        self.call("classify", audit=audit)
        self.assertEqual(sorted(Workspace(self.folder, self.bridge.home).index()), before)

    def test_an_unexpected_error_while_applying_is_recorded_as_a_failed_stop(self):
        _audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        with patch.object(edit_plan, "apply_unit", side_effect=OSError("the mailbox disk is full")), \
                self.assertRaisesRegex(ToolError, "failed unexpectedly"):   # editorial names a bug for the person, traceback on stderr
            self.apply(proposal, preview_id=preview["preview_id"])
        status = self.call("status", proposal=proposal)
        self.assertEqual((status["stop"]["reason"], status["last"]["state"]), ("failed", "failed"))
        self.assertEqual(status["used"], 1)


class CritiqueAndListingTests(ProposalCase):
    def test_a_hold_without_a_timeline_frame_is_undetermined_and_not_a_hold_to_shorten(self):
        finding = self.finding(1, "still_picture", 60)
        del finding["timeline_frame"]              # no render link: the file frame is not a timeline frame
        reply = self.call("critique", audit=self.audit([finding]))
        self.assertEqual([note for note in reply["notes"] if 1 in note["evidence"] and note["suggestion"].startswith("shorten")], [])
        self.assertEqual(len([note for note in reply["notes"] if 1 in note["evidence"] and "unknown" in note["suggestion"]]), 1)

    def test_a_brief_pause_without_a_place_asks_a_question_and_does_not_declare_the_hold(self):
        audit = self.audit([self.finding(1, "still_picture", 60)])
        with patch.object(repair, "_declared", return_value=([], True)):
            reply = self.call("critique", audit=audit)
        self.assertEqual(reply["declared"], [])
        self.assertEqual(len([note for note in reply["notes"] if 1 in note["evidence"] and note["suggestion"].startswith("shorten")]), 1)
        self.assertEqual(len(reply["questions"]), 1)
        with patch.object(repair, "_declared", return_value=([[30, 90, "breath1", "breathing"]], True)):
            placed = self.call("critique", audit=audit)
        self.assertEqual([item["source"] for item in placed["declared"]], ["plan sequence breath1 (breathing)"])

    def test_critique_gives_evidence_alternative_and_trade_off_and_runs_nothing(self):
        audit = self.audit([self.finding(1, "repeated_frame", 40), self.finding(2, "still_picture", 60)])
        reply = self.call("critique", audit=audit)
        self.assertEqual({note["about"] for note in reply["notes"]}, {"repetition", "long hold"})
        for note in reply["notes"]:
            self.assertTrue(note["evidence"] and note["alternative"] and note["trade_off"])
        self.assertEqual(self.vegas.sent, [])

    def test_classify_counts_unknown_codes_and_leaves_the_audit_unchanged(self):
        audit = self.audit([self.finding(1, "black_flash", 90), self.finding(2, "audio_ends_early", 10), self.finding(3, "future_code", 5)])
        before = self.doc(audit)
        listed = self.call("classify", audit=audit)
        self.assertEqual(listed["counts"], {"deterministic": 1, "contextual": 0, "creative": 0, "manual": 2})
        self.assertEqual(listed["unknown_codes"], ["future_code"])
        self.assertEqual(self.doc(audit), before)
        self.assertEqual(self.vegas.sent, [])


MUSIC_MAP = {"start": 0.0, "end": 10.0, "segments": [{"id": "s1", "bpm": 120.0, "start": 0.0, "end": 10.0, "first_beat": 0.0}], "accents": [{"time": 2.0}]}
DELAYED = {"verdict": "constant_delay", "matched": 3, "delay_ms": 30.0, "residual_spread_ms": 1.0}
PLAIN = {"verdict": "constant_delay", "matched": 3, "delay_ms": 0.0, "residual_spread_ms": 1.0}
ZONE = {"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.9}


class HoleTests(ProposalCase):
    def widen(self, start):
        self.vegas.events[self.b]["start"] = start   # a hole of (start - 3.6) seconds after the first clip

    def test_three_frame_hole_offers_named_alternatives_and_runs_nothing(self):
        self.widen(3.72)   # frame 93: the hole is frames 90, 91 and 92
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        body = self.doc(reply["proposals"][0]["proposal"])
        self.assertEqual((body["status"], body["predicted"]["gap_frames"]), ("review", 3))
        options = {item["option"].split(":")[0]: item for item in body["alternatives"]}
        self.assertEqual(sorted(options), ["cover the hole with a black card or a title", "extend both events into their handles",
                                           "extend the earlier event into its source handle", "extend the later event back into its source handle",
                                           "hard cut", "ripple the later material back by the hole"])
        self.assertEqual((options["extend the earlier event into its source handle"]["handle_frames"], options["extend the earlier event into its source handle"]["possible"]),
                         (360, True))   # source 20 s, first clip ends at 5.6 s of it: (20 - 5.6) * 25
        with self.assertRaises(ToolError):
            self.apply(reply["proposals"][0]["proposal"])
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_hole_longer_than_the_handle_says_it_is_not_possible(self):
        self.widen(3.72)
        self.source["duration"] = 5.6 + 0.04   # one frame of handle for a three frame hole
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        extend = [item for item in self.doc(reply["proposals"][0]["proposal"])["alternatives"] if item["option"].startswith("extend")][0]
        self.assertEqual((extend["handle_frames"], extend["possible"]), (1, False))

    def test_black_under_an_upper_layer_is_content_not_a_hole(self):
        self.widen(3.72)
        self.vegas._make(self.vegas._track("video", 1), {"path": str(self.clip), "start": 3.0, "duration": 1.0, "offset": 0.0})
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "unresolved")
        self.assertIn("content", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def hole_alternatives(self):
        """The stored proposals of a three-frame hole, by the option's text: {option: proposal id} (the trim and the ripple alternatives)."""
        self.widen(3.72)
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        body = self.doc(reply["proposals"][0]["proposal"])
        return {item["option"]: item["proposal"] for item in body["alternatives"] if item["proposal"]}

    def pick(self, alternatives, prefix):
        return next(proposal for option, proposal in alternatives.items() if option.startswith(prefix))

    def test_a_protection_rule_on_a_later_event_that_a_ripple_moves_stops_the_ripple_preview(self):
        ripple = self.pick(self.hole_alternatives(), "ripple")
        self.assertEqual(self.doc(ripple)["status"], "ready", self.doc(ripple).get("blocked_by"))
        rule = {"id": "late", "mode": "locked", "start_ticks": ticks(100), "end_ticks": ticks(130), "event_ids": [self.b]}   # only the later clip
        with patch.object(protection, "_load", return_value={"k": {"rules": [rule]}}):
            with self.assertRaisesRegex(ToolError, "protection rule now reaches"):
                self.call("preview", proposal=ripple)
        self.assertEqual(self.vegas.sent.count("preview_batch"), 0)

    def test_the_trim_and_the_ripple_of_one_hole_are_siblings_and_a_change_makes_the_other_stale(self):
        alternatives = self.hole_alternatives()
        trim, ripple = self.pick(alternatives, "extend the earlier"), self.pick(alternatives, "ripple")
        self.assertEqual(self.doc(trim)["choice"], self.doc(ripple)["choice"])                       # one hole, one choice: they never conflict
        self.assertEqual((self.doc(trim)["status"], self.doc(ripple)["status"]), ("ready", "ready"), self.doc(ripple).get("blocked_by"))
        self.vegas.bump()                                                                              # applying the trim would move the revision
        with self.assertRaises(ToolError):
            self.call("preview", proposal=ripple)
        self.assertEqual(self.vegas.sent.count("preview_batch"), 0)


class ConflictTests(ProposalCase):
    def test_two_repairs_of_one_gap_block_each_other(self):
        findings = [self.finding(1, "black_flash", 90), self.finding(2, "black_flash", 90)]
        reply = self.propose(self.audit(findings), self.capture("before"))
        self.assertEqual([row["status"] for row in reply["proposals"]], ["blocked", "blocked"])
        self.assertIn("conflicts with finding 2", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][-1])
        with self.assertRaises(ToolError):
            self.apply(reply["proposals"][0]["proposal"])
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_repairs_of_separate_gaps_do_not_conflict(self):
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90), self.finding(2, "black_flash", 150)]), self.capture("before"))
        self.assertEqual({row["status"] for row in reply["proposals"]}, {"ready", "unresolved"})   # no event at 150: unresolved, not a conflict


class AlignmentTests(unittest.TestCase):
    def test_one_frame_late_cut_moves_back_one_frame_with_no_residual(self):
        found = repair.alignment(2.04, MUSIC_MAP, PLAIN, 25)
        self.assertEqual((found["shift_frames"], found["shift_ms"], found["residual_ms"]), (-1, -40.0, 0.0))

    def test_delay_of_the_measure_moves_the_accent_and_leaves_fifteen_ms(self):
        # accent 2.0 s plus the measured 30 ms delay is 2.03 s; the cut at 2.085 s is 55 ms away: one frame (40 ms) leaves 15 ms.
        found = repair.alignment(2.085, MUSIC_MAP, DELAYED, 25)
        self.assertEqual((found["shift_frames"], found["shift_ms"], found["residual_ms"]), (-1, -55.0, -15.0))
        self.assertAlmostEqual(found["residual_frames"], -0.375, delta=0.01)   # two decimals: -0.38 after rounding

    def test_two_accents_as_near_as_one_frame_are_ambiguous(self):
        doc = {**MUSIC_MAP, "accents": [{"time": 2.0}, {"time": 2.02}]}
        self.assertIn("ambiguous", repair.alignment(2.01, doc, PLAIN, 25)["refused"])

    def test_unstable_tempo_pinned_and_unconfirmed_cuts_get_no_fix(self):
        drift = {**MUSIC_MAP, "segments": [{"id": "a", "bpm": 120.0}, {"id": "b", "bpm": 121.5}]}
        self.assertIn("unstable tempo", repair.alignment(2.04, drift, PLAIN, 25)["refused"])
        self.assertIn("pinned", repair.alignment(2.04, MUSIC_MAP, PLAIN, 25, pinned=True)["refused"])
        self.assertIn("progressive_drift", repair.alignment(2.04, MUSIC_MAP, {**PLAIN, "verdict": "progressive_drift"}, 25)["refused"])
        self.assertIn("constant delay", repair.alignment(2.04, MUSIC_MAP, {**PLAIN, "delay_ms": None}, 25)["refused"])
        self.assertIn("already", repair.alignment(2.0, MUSIC_MAP, PLAIN, 25)["refused"])


MOVED = {**MUSIC_MAP, "accents": [{"time": 3.56}]}   # the cut at 3.6 s (frame 90) is one frame late of this accent


class AlignmentProposalTests(ProposalCase):
    def meet_at_frame_90(self):
        self.vegas.events[self.b]["start"] = 3.6   # the two clips meet: a cut, not a gap

    def test_off_beat_cut_moves_one_frame_into_the_accent_with_no_residual(self):
        self.meet_at_frame_90()
        audit = self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")])
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(audit, self.capture("before"), music={"map": "music0001", "measure": PLAIN})
        body = self.doc(reply["proposals"][0]["proposal"])
        self.assertEqual((body["kind"], body["status"], body["predicted"]["shift_frames"], body["predicted"]["residual_ms"]), ("alignment", "ready", -1, 0.0))
        plan = self.doc(body["plan"])
        self.assertEqual([(item["start"], item["frames"]) for item in plan["items"]], [(0, 89), (89, 51)])
        self.assertEqual(clocks.exact(plan["items"][1]["in"]), Fraction(224, 25))   # the later clip keeps its picture: 9.0 s less 0.04 s
        self.assertEqual([step for step in self.vegas.sent if step in ("batch", "preview_batch")], [])

    def test_a_cut_inside_one_event_is_not_moved(self):
        self.meet_at_frame_90()
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 50, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        self.assertEqual(reply["proposals"][0]["status"], "unresolved")
        self.assertIn("no edit cut", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def test_a_move_that_would_read_past_the_earlier_source_is_unresolved(self):
        self.meet_at_frame_90()
        self.source["duration"] = 5.5   # the earlier clip would need 5.56 s of its source
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        body = self.doc(reply["proposals"][0]["proposal"])
        self.assertEqual(body["status"], "unresolved")
        self.assertIn("read past the end", body["blocked_by"][0])
        self.assertNotIn("plan", body)

    def test_a_move_that_would_begin_before_the_later_source_is_unresolved(self):
        self.meet_at_frame_90()
        self.vegas.events[self.b]["offset"] = 0.02   # the later clip has one frame less than the move needs: 0.02 s - 0.04 s
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        self.assertEqual(self.doc(reply["proposals"][0]["proposal"])["status"], "unresolved")
        self.assertIn("first frame of its source", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def test_a_protection_rule_on_the_moved_range_blocks_the_move(self):
        self.meet_at_frame_90()
        rule = {"id": "frame", "mode": "timing_locked", "start_ticks": 0, "end_ticks": ticks(300)}
        with patch.object(repair.music_map, "load_map", return_value=MOVED), patch.object(protection, "_load", return_value={"k": {"rules": [rule]}}):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        self.assertEqual(reply["proposals"][0]["status"], "blocked")
        self.assertIn("frame", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])

    def sound_of_both_clips(self):
        """The sound of each clip on the audio track (track 1), grouped with its picture: group 7 for the first clip, 8 for the second."""
        audio = self.vegas._track("audio", 0)
        left = self.vegas._make(audio, {"path": str(self.clip), "start": 0.0, "duration": 3.6, "offset": 2.0})["event_id"]
        right = self.vegas._make(audio, {"path": str(self.clip), "start": 3.6, "duration": 2.0, "offset": 9.0})["event_id"]
        self.vegas.groups = {self.a: 7, left: 7, self.b: 8, right: 8}
        return left, right

    def test_grouped_sound_moves_with_a_moved_cut_and_is_in_the_proposal(self):
        self.meet_at_frame_90()
        left_sound, right_sound = self.sound_of_both_clips()
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        body = self.doc(reply["proposals"][0]["proposal"])
        self.assertEqual(body["status"], "ready", body.get("blocked_by"))
        steps = {change["step"]["event_id"]: change["step"] for change in self.doc(body["plan"])["changes"]}
        self.assertEqual(steps[left_sound], {"action": "edit_event", "event_id": left_sound, "duration": 3.56})
        self.assertEqual({key: round(value, 6) if isinstance(value, float) else value for key, value in steps[right_sound].items()},
                         {"action": "edit_event", "event_id": right_sound, "start": 3.56, "duration": 2.04, "offset": 8.96})
        self.assertEqual(sorted(item["event"] for item in body["events"]), sorted([self.a, self.b, left_sound, right_sound]))

    def test_a_grouped_sound_with_another_span_than_its_picture_is_left_for_a_person(self):
        self.meet_at_frame_90()
        _left_sound, right_sound = self.sound_of_both_clips()
        self.vegas.events[right_sound]["duration"] = 1.0           # the sound ends before its picture does
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        body = self.doc(reply["proposals"][0]["proposal"])
        self.assertEqual(body["status"], "unresolved")
        self.assertIn(f"a grouped event of {self.b} does not share its span", body["blocked_by"][0])   # the sound of the later picture

    def test_a_protection_rule_on_the_sound_of_the_moved_cut_blocks_the_move(self):
        self.meet_at_frame_90()
        self.sound_of_both_clips()
        rule = {"id": "dialogue", "mode": "audio_locked", "start_ticks": 0, "end_ticks": ticks(300), "track_indices": [1]}
        with patch.object(repair.music_map, "load_map", return_value=MOVED), patch.object(protection, "_load", return_value={"k": {"rules": [rule]}}):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), self.capture("before"),
                                 music={"map": "music0001", "measure": PLAIN})
        self.assertEqual(reply["proposals"][0]["status"], "blocked")
        self.assertIn("dialogue", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])


class ProtectionReachTests(ProposalCase):
    """What protection a repair is checked against: a binding saved by the protect tool, or the connector's own rules."""

    def gap_proposal(self):
        return self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))["proposals"][0]["proposal"]

    def test_a_binding_saved_by_the_protect_tool_blocks_a_repair_in_its_range(self):
        declared = self.bridge.call("cutbridge_protect", {"action": "declare", "workspace": self.ws, "request": {
            "rate": "25/1", "rules": [{"id": "hud", "mode": "locked", "origin": "agent", "start": 0, "end": 300}]}}, default_wait=10)
        self.bridge.call("cutbridge_protect", {"action": "bind", "workspace": self.ws, "request": {"policy": declared["id"]}}, default_wait=10)
        proposal = self.gap_proposal()
        self.assertEqual(self.doc(proposal)["status"], "blocked")
        self.assertIn("hud", self.doc(proposal)["blocked_by"][0])

    def test_the_connectors_own_rules_block_a_repair_in_their_range_and_are_read_once_per_proposal(self):
        state = {"state": "enforced", "detail": "", "generation": "0" * 16, "workspace": None, "exceptions": [], "persisted": True,
                 "project_path": self.vegas.project_path, "project_token": TOKEN, "revision": self.vegas.revision(),
                 "rules": [{"id": "hud", "mode": "locked", "start": 0.0, "end": 12.0, "digest": "c" * 16, "intact": True}]}
        with patch.object(protection, "connector_confirms", return_value=True), patch.object(protection, "_tell", return_value=state) as tell:
            proposal = self.gap_proposal()
        self.assertEqual(self.doc(proposal)["status"], "blocked")
        self.assertIn("hud", self.doc(proposal)["blocked_by"][0])
        self.assertEqual([call.args[1] for call in tell.call_args_list], ["protection_status"])

    def test_a_connector_reply_without_its_rules_fails_closed_and_a_rule_without_a_span_covers_the_timeline(self):
        with patch.object(protection, "connector_confirms", return_value=True), patch.object(protection, "_tell", return_value={"state": "enforced"}):
            with self.assertRaisesRegex(ToolError, "did not say which ranges"):
                self.gap_proposal()
        whole = {"state": "enforced", "rules": [{"id": "all", "mode": "locked"}]}
        with patch.object(protection, "connector_confirms", return_value=True), patch.object(protection, "_tell", return_value=whole):
            self.assertEqual(self.doc(self.gap_proposal())["blocked_by"], ["protection rule all"])

    def test_a_connector_rule_outside_the_range_does_not_block_the_repair(self):
        state = {"state": "enforced", "rules": [{"id": "late", "mode": "locked", "start": 8.0, "end": 12.0, "digest": "c" * 16}]}
        with patch.object(protection, "connector_confirms", return_value=True), patch.object(protection, "_tell", return_value=state):
            proposal = self.gap_proposal()
        self.assertEqual(self.doc(proposal)["status"], "ready", self.doc(proposal)["blocked_by"])

    def test_a_connector_rule_on_another_track_does_not_block_a_repair_on_this_one(self):
        state = {"state": "enforced", "rules": [{"id": "audio", "mode": "audio_locked", "start": 0.0, "end": 12.0, "digest": "c" * 16, "track_indices": [1]}]}
        with patch.object(protection, "connector_confirms", return_value=True), patch.object(protection, "_tell", return_value=state):
            proposal = self.gap_proposal()
        self.assertEqual(self.doc(proposal)["status"], "ready", self.doc(proposal)["blocked_by"])

    def test_an_advisory_record_of_another_project_does_not_block_when_the_open_project_is_known(self):
        rule = {"id": "other", "mode": "locked", "start_ticks": 0, "end_ticks": ticks(300)}
        real_status = self.bridge.status

        def open_project_status():   # the real heartbeat, with the connector naming the project it has open
            return {**real_status(), "connector": {"protection": {"project": self.vegas.project_path}}}
        with patch.object(protection, "_load", return_value={protection._key("C:/elsewhere/other.veg"): {"rules": [rule]}}), \
                patch.object(self.bridge, "status", side_effect=open_project_status):
            self.assertEqual(self.doc(self.gap_proposal())["status"], "ready")
        with patch.object(protection, "_load", return_value={protection._key(self.vegas.project_path): {"rules": [rule]}}), \
                patch.object(self.bridge, "status", side_effect=open_project_status):
            self.assertEqual(self.doc(self.gap_proposal())["status"], "blocked")


class MoveRunTests(ProposalCase):
    """The moved cut, from preview to verify, on the fake connector."""

    def test_moved_cut_runs_as_one_job_and_keeps_both_neighbours_on_their_picture(self):
        self.vegas.events[self.b]["start"] = 3.6
        before = self.capture("before")
        with patch.object(repair.music_map, "load_map", return_value=MOVED):
            reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 90, domain="editing")]), before, music={"map": "music0001", "measure": PLAIN})
        proposal = reply["proposals"][0]["proposal"]
        preview = self.call("preview", proposal=proposal)
        self.assertEqual(preview["verdict"], "ready", preview)
        done = self.apply(proposal, preview_id=preview["preview_id"])
        self.assertEqual((done["state"], self.vegas.sent.count("batch")), ("completed", 1))
        self.assertEqual((self.vegas.events[self.a]["duration"], self.vegas.events[self.b]["start"], round(self.vegas.events[self.b]["offset"], 6)),
                         (3.56, 3.56, 8.96))
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"], verdict["collateral"]), ("keep", True, 0), verdict)


class PolicyTests(ProposalCase):
    def test_ineligible_dry_run_policy_refuses_before_anything_is_sent_or_counted(self):
        _audit, _before, proposal = self.gap()
        self.vegas.policy = {"state": "enforced", "eligible": False, "count": 1,
                             "violations": [{"rule": "hud", "mode": "locked", "step": 0, "axis": "timing", "message": "moves a locked event"}]}
        preview = self.call("preview", proposal=proposal)
        self.assertEqual(preview["verdict"], "blocked")
        self.assertIn("hud", preview["protection"]["policy"])
        with self.assertRaises(ToolError) as caught:
            self.apply(proposal, preview_id=preview["preview_id"])
        self.assertIn("not eligible", str(caught.exception))
        self.assertEqual((self.vegas.sent.count("batch"), self.call("status", proposal=proposal)["used"]), (0, 0))

    def passed_on(self, authorization):
        """The authorization edit_plan.apply_unit receives from one apply (the send itself is stopped by the test)."""
        _audit, _before, proposal = self.gap()
        preview = self.call("preview", proposal=proposal)
        seen = []

        def record(*args):
            seen.append(args[6])
            raise ToolError("stopped before the send in this test. Nothing was queued.")

        with patch.object(edit_plan, "apply_unit", side_effect=record), self.assertRaises(ToolError):
            self.apply(proposal, preview_id=preview["preview_id"], authorization=authorization)
        return seen[0]

    def test_a_policy_never_passes_partial_ok_on(self):
        self.assertNotIn("partial_ok", self.passed_on({"by": "policy", "text": "agreed", "policy": "repair_auto", "partial_ok": True}))

    def test_a_user_passes_partial_ok_on(self):
        self.assertIs(self.passed_on({"by": "user", "text": "Approved in chat.", "partial_ok": True}).get("partial_ok"), True)


class RivalTests(ProposalCase):
    def test_an_overlapping_proposal_from_a_later_call_waits_for_a_choice(self):
        _audit, _before, first = self.gap(key="1" * 24)
        second = self.propose(self.audit([self.finding(1, "black_flash", 90)], key="2" * 24), self.capture("before"))["proposals"][0]
        self.assertEqual(second["status"], "blocked")
        self.assertIn(first, self.doc(second["proposal"])["blocked_by"][-1])
        with self.assertRaises(ToolError):
            self.apply(second["proposal"])
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_apply_refuses_when_a_stored_proposal_overlaps_it(self):
        _audit, _before, first = self.gap()
        body = self.doc(first)
        twin = {key: body[key] for key in ("audit", "audit_key", "kind", "class", "code", "project", "status", "plan", "objective", "scope", "events",
                                           "baseline", "predicted", "blocked_by", "why")}
        twin.update(finding=2, alternatives=[])
        repair._store_proposal(Call(self.bridge, "cutbridge_repair", {"action": "status", "workspace": self.ws, "request": {}}, {"agent": "test"}, 0), twin)
        preview = self.call("preview", proposal=first)
        with self.assertRaises(ToolError) as caught:
            self.apply(first, preview_id=preview["preview_id"])
        self.assertIn("conflicts with stored proposal", str(caught.exception))
        self.assertEqual(self.vegas.sent.count("batch"), 0)


class RenderTests(ProposalCase):
    def repaired(self):
        _audit, before, proposal = self.gap()
        revision = self.vegas.revision()
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"])
        return proposal, before, self.capture("after"), revision

    def test_a_clean_fresh_render_of_the_after_state_supports_an_output_claim(self):
        proposal, before, after, _revision = self.repaired()
        render = self.audit([], link=self.link(), key="7" * 24)
        verdict = self.call("verify", proposal=proposal, before=before, after=after, render=render)
        self.assertEqual(verdict["recommendation"], "keep")
        self.assertTrue(verdict["output"].startswith("checked on render"), verdict["output"])
        self.assertIs(self.doc(verdict["verdict"])["output"], True)

    def test_a_render_that_still_shows_the_defect_is_unresolved_and_stops_the_run(self):
        proposal, before, after, _revision = self.repaired()
        render = self.audit([self.finding(1, "black_flash", 90)], link=self.link(), key="8" * 24)
        verdict = self.call("verify", proposal=proposal, before=before, after=after, render=render)
        self.assertEqual(verdict["recommendation"], "unresolved")
        self.assertIn("still shows the defect", verdict["output"])
        self.assertEqual(self.call("status", proposal=proposal)["stop"]["reason"], "render")

    def test_a_render_of_another_state_makes_no_output_claim(self):
        proposal, before, after, revision = self.repaired()
        render = self.audit([], link=self.link(revision=revision), key="6" * 24)   # the state before the repair
        verdict = self.call("verify", proposal=proposal, before=before, after=after, render=render)
        self.assertEqual(verdict["recommendation"], "keep")
        self.assertIn("not of the after state", verdict["output"])
        self.assertIs(self.doc(verdict["verdict"])["output"], False)


class MutedLayerTests(ProposalCase):
    def test_a_muted_upper_layer_leaves_a_one_frame_gap_that_is_repairable(self):
        self.vegas._make(self.vegas._track("video", 1), {"path": str(self.clip), "start": 3.0, "duration": 1.0, "offset": 0.0})
        self.vegas.muted = {1}
        reply = self.propose(self.audit([self.finding(1, "black_flash", 90)]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "ready", self.doc(reply["proposals"][0]["proposal"])["blocked_by"])

    def test_off_beat_cut_without_music_says_the_beat_was_not_checked(self):
        reply = self.propose(self.audit([self.finding(1, "cuts_off_beat", 51, domain="editing")]), self.capture("before"))
        self.assertEqual(reply["proposals"][0]["status"], "review")
        self.assertIn("no music map", self.doc(reply["proposals"][0]["proposal"])["blocked_by"][0])


class CaptionTests(ProposalCase):
    def test_box_outside_the_zone_moves_the_smallest_distance(self):
        self.assertEqual(repair.caption_fix({"x": 0.02, "y": 0.5, "w": 0.3, "h": 0.1}, ZONE),
                         {"dx": 0.03, "dy": 0.0, "after": {"x": 0.05, "y": 0.5}, "moved": True})
        self.assertEqual(repair.caption_fix({"x": 0.8, "y": 0.93, "w": 0.3, "h": 0.05}, ZONE)["dx"], -0.15)

    def test_burned_in_title_and_oversized_box_are_never_moved(self):
        self.assertIn("burned-in", repair.caption_fix(None, ZONE)["refused"])
        self.assertIn("larger", repair.caption_fix({"x": 0.1, "y": 0.1, "w": 0.95, "h": 0.1}, ZONE)["refused"])

    def test_inside_box_gives_no_proposal(self):
        reply = self.propose(self.audit([]), self.capture("before"), captions=[{"id": "sub1", "box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1}}], safe_zone=ZONE)
        self.assertEqual(reply["proposals_total"], 0)

    def test_outside_box_and_burned_in_title_are_proposed_by_their_own_rules(self):
        captions = [{"id": "sub1", "box": {"x": 0.02, "y": 0.5, "w": 0.3, "h": 0.1}}, {"id": "logo", "box": None}]
        reply = self.propose(self.audit([]), self.capture("before"), captions=captions, safe_zone=ZONE)
        rows = {row["n"]: row for row in reply["proposals"]}
        self.assertEqual((rows["sub1"]["status"], rows["logo"]["status"]), ("review", "unresolved"))
        self.assertEqual(self.doc(rows["sub1"]["proposal"])["predicted"]["dx"], 0.03)

    def test_captions_without_a_safe_zone_are_refused(self):
        with self.assertRaises(ToolError):
            self.propose(self.audit([]), self.capture("before"), captions=[{"id": "sub1", "box": None}])


class AdapterWalkTests(ProposalCase):
    """K12: a verified repair and a refused cyclic repair walked through the CLI and the MCP server. Each adapter is its own process on the
    same mailbox, so the fake connector of this module answers both."""

    def setUp(self):
        super().setUp()
        self.memory = tempfile.mkdtemp(prefix="cb-repair-walk-")
        self.addCleanup(shutil.rmtree, self.memory, True)
        self.environment = {**os.environ, "CUTBRIDGE_MEMORY": self.memory}
        for name in ("CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_CACHE_DIR"):
            self.environment.pop(name, None)
        self.mcp = McpServer(self.bridge.home, self.environment)
        self.addCleanup(self.mcp.close)
        self.vegas._make(self.vegas._track("video", 0), {"path": str(self.clip), "start": 5.68, "duration": 1.0, "offset": 12.0})   # a second hole, frame 141

    def cli(self, action, **request):
        """(returncode, stdout, stderr) of one `python -m cutbridge --call cutbridge_repair` process."""
        handle, path = tempfile.mkstemp(suffix=".json", dir=self.memory)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump({"action": action, "workspace": self.ws, "request": request}, file, ensure_ascii=False)
        process = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", "cutbridge_repair", "--arguments-file", path],
                                 capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT), env=self.environment, timeout=120)
        return process.returncode, process.stdout, process.stderr

    def cli_ok(self, action, **request):
        code, out, err = self.cli(action, **request)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def mcp_ok(self, action, **request):
        is_error, text = self.mcp.tool("cutbridge_repair", {"action": action, "workspace": self.ws, "request": request})
        self.assertFalse(is_error, text)
        return json.loads(text)

    def test_a_verified_repair_and_a_refused_cycle_walk_the_cli_and_the_mcp_server(self):
        state, before = self.vegas.revision(), self.capture("before")
        audit_b = self.audit([self.finding(2, "black_flash", 141)], key="b" * 24)    # the cycle: a state an earlier run already applied
        audit_c = self.audit([self.finding(1, "black_flash", 90)], key="c" * 24)     # the walk: a verified repair
        run = Call(self.bridge, "cutbridge_repair", {"action": "status", "workspace": self.ws, "request": {}}, {"agent": "test"}, 0)
        repair._write(run, None, {"key": "b" * 24, "budget": repair.BUDGET, "used": 1, "digests": [state], "proposals": [], "flat": 0})
        # Proposing reads the media index, which only this process has (its fake): the proposals are made here, every later phase goes through the adapters.
        cycle = self.propose(audit_b, before)["proposals"][0]
        self.assertEqual(cycle["status"], "ready", self.doc(cycle["proposal"])["blocked_by"])
        preview = self.cli_ok("preview", proposal=cycle["proposal"])
        refused = {"proposal": cycle["proposal"], "preview_id": preview["preview_id"], "project_token": TOKEN, "expected_revision": state,
                   "authorization": {"by": "user", "text": "Approved in chat."}}
        code, out, err = self.cli("apply", **refused)
        is_error, text = self.mcp.tool("cutbridge_repair", {"action": "apply", "workspace": self.ws, "request": refused})
        self.assertEqual(code, 1, out)
        self.assertTrue(is_error, text)
        self.assertIn("repeated_state", err)
        self.assertIn("repeated_state", text)
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        self.assertEqual(self.cli_ok("status", proposal=cycle["proposal"])["stop"]["reason"], "repeated_state")

        walk = self.propose(audit_c, before)["proposals"][0]
        self.assertEqual(walk["status"], "ready", walk)
        preview = self.cli_ok("preview", proposal=walk["proposal"])
        done = self.mcp_ok("apply", proposal=walk["proposal"], preview_id=preview["preview_id"], project_token=TOKEN, expected_revision=state,
                           authorization={"by": "user", "text": "Approved in chat."})
        self.assertEqual(done["state"], "completed", done)
        self.assertEqual((self.vegas.events[self.a]["duration"], self.vegas.sent.count("batch")), (3.64, 1))
        verdict = self.cli_ok("verify", proposal=walk["proposal"], before=before, after=self.capture("after"))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"], verdict["collateral"]), ("keep", True, 0), verdict)
        status = self.mcp_ok("status", proposal=walk["proposal"])
        self.assertEqual((status["used"], status["stop"], status["last"]["state"]), (1, None, "completed"), status)
        self.assertEqual(self.cli_ok("status", proposal=cycle["proposal"])["used"], 1)     # the refused cycle used no budget


if __name__ == "__main__":
    unittest.main()
