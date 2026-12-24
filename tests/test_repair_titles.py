"""Tests of repair_titles (lot K, K7) and the creative critique (K8): hand-worked boxes in 9:16 and 16:9, declared windows, a real 1.5
detail reply, a declared pause against an accidental hold, and a preference against a reference.

The connector is the fake of test_repair: a title is a generator event (Titles & Text) that the fake reports in its project read, and
set_effect is recorded. Memory is pinned to a temporary folder with CUTBRIDGE_MEMORY.
"""

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cutbridge import clocks, edit_plan, repair, repair_titles, revision_compare, schemas   # noqa: E402
from cutbridge.editorial import Call   # noqa: E402
from cutbridge.schemas import ToolError   # noqa: E402
from test_repair import ProposalCase   # noqa: E402

TICKS = clocks.TICKS
TITLE = ["Titles & Text", "(Default)"]
ZONE_PORTRAIT = {"x": 0.05, "y": 0.12, "w": 0.9, "h": 0.7}   # bottom edge at 0.82 of a 9:16 frame
ZONE_LANDSCAPE = {"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.9}


def ticks(seconds):
    return round(seconds * TICKS)


def row(event_id, start, duration, generator=TITLE, locked=False, group=""):
    return {"id": event_id, "track": 1, "start": ticks(start), "duration": ticks(duration), "path": "VEGAS Titles & Text 5",
            "generator": generator, "locked": locked, "group": group}


# The 1.5 detail reply of two events, as the connector writes it (trimmed to the keys the snapshot reads): a title with a generator and a
# burned-in lower third that is a file with no generator, locked, in group 3. The 1.5 keys are locked, group, the curves, gain_db,
# normalize, resample_mode and a fingerprint per effect.
DETAIL_15 = {"track_index": 1, "type": "video", "name": "CutBridge Overlay", "mute": False, "events": [
    {"track_index": 1, "event_index": 0, "event_id": "3458764513820540936", "name": "Subtitle", "start": 4, "duration": 1, "path": "VEGAS Titles & Text 5",
     "offset": 0, "mute": False, "fade_in": 0, "fade_out": 0, "playback_rate": 1, "locked": False, "group": 0, "fade_in_curve": "smooth",
     "fade_out_curve": "smooth", "gain_db": None, "normalize": None, "resample_mode": "smart",
     "motion": {"maintain_aspect_ratio": True, "scale_to_fill": True, "keyframes": [{"time": 0, "type": "Linear", "smoothness": 0, "rotation": 0,
                "top_left": [0, 0], "top_right": [1920, 0], "bottom_right": [1920, 1080], "bottom_left": [0, 1080]}]},
     "effects": [{"index": 0, "plugin": "Glow", "preset": "(Default)", "bypass": False, "fingerprint": "3f9a0c2b7d1e4a58"}],
     "transition_in": None, "transition_out": None, "velocity": None, "generator": {"plugin": "Titles & Text", "preset": "(Default)"}},
    {"track_index": 1, "event_index": 1, "event_id": "3458764513820540937", "name": "lower third", "start": 6, "duration": 1,
     "path": "C:\\overlays\\lower-third.png", "offset": 0, "mute": False, "fade_in": 0, "fade_out": 0, "playback_rate": 1, "locked": True, "group": 3,
     "fade_in_curve": "linear", "fade_out_curve": "linear", "gain_db": None, "normalize": None, "resample_mode": "smart",
     "motion": {"maintain_aspect_ratio": True, "scale_to_fill": True, "keyframes": [{"time": 0, "type": "Linear", "smoothness": 0, "rotation": 0,
                "top_left": [0, 0], "top_right": [1920, 0], "bottom_right": [1920, 1080], "bottom_left": [0, 1080]}]},
     "effects": [], "transition_in": None, "transition_out": None, "velocity": None}]}

BOX_PORTRAIT = {"x": 0.02, "y": 0.80, "w": 0.5, "h": 0.1}   # hand: centre (0.27, 0.15 from the bottom); under the zone's bottom edge 0.82
BOX_LANDSCAPE = {"x": 0.85, "y": 0.40, "w": 0.2, "h": 0.1}  # hand: centre (0.95, 0.55 from the bottom); past the right edge 0.95


class PortraitTitleTests(unittest.TestCase):
    """Pure decisions: hand-worked numbers, no connector."""

    def test_a_9_16_title_below_the_zone_moves_its_location_and_nothing_else(self):
        decision = repair_titles.title_decision(row("t1", 4.0, 1.0), BOX_PORTRAIT, ZONE_PORTRAIT)
        # dy = 0.82 - 0.90 = -0.08 (up); dx = 0.05 - 0.02 = +0.03. Location x 0.27 + 0.03 = 0.30; y 0.15 - (-0.08) = 0.23.
        self.assertEqual(decision["steps"], [{"action": "set_effect", "event_id": "t1", "plugin": "Titles & Text", "generator": True,
                                              "parameters": [{"name": "Location", "point": [0.3, 0.23]}]}])
        self.assertEqual(decision["kept"], list(repair_titles.KEPT))
        self.assertEqual(decision["after"]["box"], {"x": 0.05, "y": 0.72, "w": 0.5, "h": 0.1})

    def test_a_9_16_title_inside_the_zone_needs_nothing(self):
        self.assertEqual(repair_titles.title_decision(row("t1", 4.0, 1.0), {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.1}, ZONE_PORTRAIT), {"fine": True})


class LandscapeTitleTests(unittest.TestCase):
    def test_a_16_9_title_past_the_right_edge_moves_x_only(self):
        decision = repair_titles.title_decision(row("t1", 4.0, 1.0), BOX_LANDSCAPE, ZONE_LANDSCAPE)
        # dx = 0.95 - 1.05 = -0.10; dy = 0. Location x 0.95 - 0.10 = 0.85; y stays at 0.55 from the bottom.
        self.assertEqual(decision["steps"], [{"action": "set_effect", "event_id": "t1", "plugin": "Titles & Text", "generator": True,
                                              "parameters": [{"name": "Location", "point": [0.85, 0.55]}]}])
        self.assertEqual(decision["after"]["box"]["y"], 0.4)

    def test_a_box_larger_than_the_zone_is_resized_not_moved(self):
        self.assertIn("larger than the safe zone", repair_titles.title_decision(row("t1", 4.0, 1.0), {"x": 0, "y": 0, "w": 0.95, "h": 0.1}, ZONE_LANDSCAPE)["refused"])


class NeverEditableTests(unittest.TestCase):
    def test_a_burned_in_title_or_one_of_unknown_geometry_is_never_editable(self):
        burned = {"id": "b1", "start": ticks(6), "duration": ticks(1), "generator": None, "path": "C:/overlays/lower-third.png", "locked": False, "group": ""}
        self.assertIn("burned-in", repair_titles.title_decision(burned, BOX_PORTRAIT, ZONE_PORTRAIT)["refused"])
        self.assertIn("unknown geometry", repair_titles.title_decision(row("t1", 4.0, 1.0), None, ZONE_PORTRAIT)["refused"])
        self.assertIn("not a title", repair_titles.title_decision(row("s1", 4.0, 1.0, generator=["Solid Color", "(Default)"]), BOX_PORTRAIT, ZONE_PORTRAIT)["refused"])
        self.assertIn("locked", repair_titles.title_decision(row("t1", 4.0, 1.0, locked=True), BOX_PORTRAIT, ZONE_PORTRAIT)["refused"])
        self.assertIn("grouped", repair_titles.title_decision(row("t1", 4.0, 1.0, group="2"), BOX_PORTRAIT, ZONE_PORTRAIT)["refused"])
        self.assertEqual(repair_titles.title_decision(row("t1", 4.0, 1.0, locked=True), {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.1}, ZONE_PORTRAIT), {"fine": True})

    def test_the_real_1_5_reply_gives_the_title_and_the_burned_in_file_apart(self):
        title, burned = [revision_compare._row(raw, 1, "video") for raw in DETAIL_15["events"]]
        self.assertEqual(title["generator"][:2], TITLE)
        self.assertEqual((title["locked"], title["group"]), (False, ""))
        self.assertEqual((burned["generator"], burned["locked"], burned["group"]), (None, True, "3"))
        self.assertEqual(repair_titles.title_decision(title, BOX_PORTRAIT, ZONE_PORTRAIT)["steps"][0]["parameters"][0]["point"], [0.3, 0.23])
        self.assertIn("burned-in", repair_titles.title_decision(burned, BOX_PORTRAIT, ZONE_PORTRAIT)["refused"])


GLOW = ["Glow", "(Default)", "0" * 16]   # a generator event: the only kind of effect window a repair may change


class WindowTests(unittest.TestCase):
    def test_a_title_outside_its_declared_window_keeps_only_the_part_inside(self):
        decision = repair_titles.title_decision(row("t1", 2.0, 4.0), BOX_PORTRAIT, ZONE_PORTRAIT, [0.5, 5.0])
        self.assertEqual(decision["steps"][-1], {"action": "edit_event", "event_id": "t1", "duration": 3.0})   # start 2.0 stays, end 6.0 -> 5.0
        early = repair_titles.title_decision(row("t1", 0.2, 2.0), BOX_PORTRAIT, ZONE_PORTRAIT, [1.0, 10.0])
        self.assertEqual(early["steps"][-1], {"action": "edit_event", "event_id": "t1", "start": 1.0, "duration": 1.2})
        self.assertIn("nothing of it is left", repair_titles.title_decision(row("t1", 2.0, 4.0), BOX_PORTRAIT, ZONE_PORTRAIT, [6.0, 9.0])["refused"])

    def test_a_declared_glow_is_extended_to_the_measured_moment_plus_its_tail(self):
        glow = {"id": "g1", "start": ticks(2.0), "duration": ticks(1.0), "generator": GLOW, "locked": False, "group": ""}
        decision = repair_titles.window_decision(glow, 2.5, 1.0, True)   # the window ends at 3.0; the moment 2.5 plus the tail 1.0 is 3.5
        self.assertEqual(decision["steps"], [{"action": "edit_event", "event_id": "g1", "duration": 1.5}])
        self.assertEqual(decision["direction"], ["end later"])

    def test_a_glow_running_long_is_shortened_and_a_start_before_the_moment_is_moved_only_if_needed(self):
        long_glow = {"id": "g1", "start": ticks(2.0), "duration": ticks(4.0), "generator": GLOW, "locked": False, "group": ""}
        self.assertEqual(repair_titles.window_decision(long_glow, 3.0, 0.5, True)["steps"], [{"action": "edit_event", "event_id": "g1", "duration": 1.5}])
        self.assertEqual(repair_titles.window_decision(long_glow, 3.0, 0.5, True)["direction"], ["end earlier"])
        early = repair_titles.window_decision(long_glow, 1.5, 0.5, True)   # the moment is before the start: the start moves to it
        self.assertEqual(early["steps"], [{"action": "edit_event", "event_id": "g1", "start": 1.5, "duration": 0.5}])
        self.assertEqual(early["direction"], ["start earlier", "end earlier"])

    def test_a_window_that_already_covers_the_moment_with_its_tail_is_left_alone(self):
        self.assertEqual(repair_titles.window_decision({"id": "g1", "start": ticks(2.0), "duration": ticks(1.5), "generator": GLOW, "locked": False, "group": ""},
                                                       3.0, 0.5, True), {"fine": True})

    def test_an_undeclared_window_is_only_reported_and_a_locked_or_grouped_one_is_refused(self):
        glow = {"id": "g1", "start": ticks(2.0), "duration": ticks(1.0), "generator": GLOW, "locked": False, "group": ""}
        self.assertIn("not declared", repair_titles.window_decision(glow, 3.0, 0.5, False)["reported"])
        self.assertIn("locked", repair_titles.window_decision({**glow, "locked": True}, 3.0, 0.5, True)["refused"])
        self.assertIn("grouped", repair_titles.window_decision({**glow, "group": "2"}, 3.0, 0.5, True)["refused"])

    def test_a_window_on_a_plain_clip_is_refused_because_its_source_offset_would_not_move(self):
        clip = {"id": "c1", "start": ticks(10.0), "duration": ticks(2.0), "generator": None, "locked": False, "group": ""}
        self.assertEqual(repair_titles.window_decision(clip, 10.0, 2.0, True), {"fine": True})     # the window already holds the moment and its tail
        self.assertIn("generator", repair_titles.window_decision(clip, 9.5, 0.5, True)["refused"])  # a footage clip is never trimmed here

    def test_a_picture_is_offered_as_the_exact_snapshot_call_and_never_taken(self):
        offer = repair_titles.comparison("f" * 32, [4.0])
        self.assertEqual(offer, {"offer": {"tool": "vegas_snapshot", "arguments": {"times": [4.0], "project_token": "f" * 32}},
                                 "taken": False, "why": offer["why"]})

    def test_the_steps_are_valid_batch_steps_of_the_connector(self):
        steps = [{"action": "set_effect", "event_id": "3458764513820540936", "plugin": "Titles & Text", "generator": True,
                  "parameters": [{"name": "Location", "point": [0.85, 0.55]}]},
                 {"action": "edit_event", "event_id": "3458764513820540936", "start": 1.5, "duration": 0.5}]
        for index in range(len(steps)):
            schemas.validate_step(steps, index, "1" * 16)


class ProposalTitleTests(ProposalCase):
    """The stored proposals against the fake connector: a title and a glow as the project read reports them."""

    def setUp(self):
        super().setUp()
        track = self.vegas._track("video", 1)
        self.title = self.vegas._make(track, {"path": "", "start": 4.0, "duration": 1.0})["event_id"]
        self.burned = self.vegas._make(track, {"path": str(self.clip), "start": 6.0, "duration": 1.0})["event_id"]
        self.glow = self.vegas._make(track, {"path": "", "start": 2.0, "duration": 1.0}, kind="effect")["event_id"]
        self.vegas.events[self.title]["generator"] = list(TITLE)
        self.vegas.events[self.glow]["generator"] = ["Glow", "(Default)"]   # a glow is a generator event; a plain effect is never windowed
        self.vegas.events[self.title]["locked"] = False
        self.vegas.events[self.title]["group"] = 0
        self.sent_effects = []
        project, step = self.vegas._project, self.vegas._step

        def read(params):   # the 1.5 detail: a generator on a title, the lock and group of each event
            result = project(params)
            for entry in result["tracks"]:
                for event in entry.get("events", []):
                    meta = self.vegas.events[event["event_id"]]
                    event.update(locked=bool(meta.get("locked")), group=meta.get("group", 0))
                    if meta.get("generator"):
                        event["generator"] = {"plugin": meta["generator"][0], "preset": meta["generator"][1], "fingerprint": meta.get("print", "0" * 16)}
            return result

        def run(action, args, dry):
            if action == "set_effect":
                if not dry:   # a dry run changes nothing: only the real batch is recorded
                    self.sent_effects.append(args)
                    self.vegas.events[args["event_id"]]["print"] = "1" * 16      # another placement: the only trace that a read gives
                return {"event_ids": []}
            return step(action, args, dry)

        self.vegas._project, self.vegas._step = read, run
        self.snapshot = self.capture("before")
        self.zone = ZONE_LANDSCAPE

    def propose(self, **extra):
        return super().propose(self.audit([]), self.snapshot, **extra)

    def test_a_title_outside_the_zone_becomes_one_ready_plan_that_runs_once(self):
        reply = self.propose(titles=[{"event_id": self.title, "box": BOX_LANDSCAPE}], safe_zone=self.zone)
        stored = reply["proposals"][0]
        body = self.doc(stored["proposal"])
        self.assertEqual((stored["status"], body["kind"], body["code"]), ("ready", "title", "title_placement"))
        plan = self.doc(body["plan"])
        self.assertEqual([change["step"] for change in plan["changes"]],
                         [{"action": "set_effect", "event_id": self.title, "plugin": "Titles & Text", "generator": True,
                           "parameters": [{"name": "Location", "point": [0.85, 0.55]}]}])
        self.assertEqual(body["predicted"]["comparison"]["taken"], False)
        self.assertNotIn("snapshot", self.vegas.sent)
        preview = self.call("preview", proposal=stored["proposal"])
        self.apply(stored["proposal"], preview_id=preview["preview_id"], authorization={"by": "user", "text": "Approved in chat.", "partial_ok": True})
        self.assertEqual(self.vegas.sent.count("batch"), 1)
        self.assertEqual([effect["event_id"] for effect in self.sent_effects], [self.title])
        self.assertEqual(self.sent_effects[0]["parameters"], [{"name": "Location", "point": [0.85, 0.55]}])
        with self.assertRaises(ToolError):
            self.apply(stored["proposal"], preview_id=preview["preview_id"], authorization={"by": "user", "text": "Again.", "partial_ok": True})
        self.assertEqual(self.vegas.sent.count("batch"), 1)
        after = self.capture("after")
        self.assertEqual([change["kind"] for change in self.bridge.call("cutbridge_revision_compare", {"action": "compare", "workspace": self.ws, "request": {
            "before": self.snapshot, "after": after}}, default_wait=10)["changes"]], ["effect"])              # not "no change"
        verdict = self.call("verify", proposal=stored["proposal"], before=self.snapshot, after=after, render=self.audit([], key="e" * 24))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"]), ("keep", True), verdict)
        self.assertIn("look at the picture", verdict["output"])                                                                      # no audit measures a title's place

    def test_a_title_that_did_not_move_is_not_reported_as_corrected(self):
        proposal = self.propose(titles=[{"event_id": self.title, "box": BOX_LANDSCAPE}], safe_zone=self.zone)["proposals"][0]["proposal"]
        verdict = self.call("verify", proposal=proposal, before=self.snapshot, after=self.capture("same"))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"]), ("revert", False))

    def test_a_burned_in_title_and_one_of_unknown_geometry_are_unresolved_and_store_no_plan(self):
        burned = self.propose(titles=[{"event_id": self.burned, "box": BOX_LANDSCAPE}], safe_zone=self.zone)["proposals"][0]
        unknown = self.propose(titles=[{"event_id": self.title, "box": None}], safe_zone=self.zone)["proposals"][0]
        self.assertEqual(burned["status"], "unresolved")
        self.assertIn("burned-in", self.doc(burned["proposal"])["blocked_by"][0])
        self.assertIn("unknown geometry", self.doc(unknown["proposal"])["blocked_by"][0])
        self.assertNotIn("plan", self.doc(burned["proposal"]))

    def test_a_declared_glow_is_extended_and_an_undeclared_one_is_only_reported(self):
        reply = self.propose(effects=[{"event_id": self.glow, "moment": 2.5, "tail": 1.0, "declared": True}])
        body = self.doc(reply["proposals"][0]["proposal"])
        self.assertEqual((body["kind"], body["status"]), ("effect", "ready"))
        self.assertEqual(self.doc(body["plan"])["changes"][0]["step"], {"action": "edit_event", "event_id": self.glow, "duration": 1.5})
        quiet = self.propose(effects=[{"event_id": self.glow, "moment": 2.5, "tail": 1.0, "declared": False}])
        self.assertEqual((quiet["proposals"], quiet["reported"]), ([], [self.glow]))

    def test_titles_need_the_safe_zone_they_are_checked_against(self):
        with self.assertRaises(ToolError):
            self.call("propose", audit=self.audit([]), snapshot=self.snapshot, project={"rate": "25/1", "width": 320, "height": 180},
                      titles=[{"event_id": self.title, "box": BOX_LANDSCAPE}])


class CritiqueTests(ProposalCase):
    """K8: a declared pause is not a defect, an accidental hold is a note, and two sources of taste give one question."""

    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"CUTBRIDGE_MEMORY": str(Path(self.temp.name) / "memory")})
        environment.start()
        self.addCleanup(environment.stop)
        self.caller = Call(self.bridge, "cutbridge_repair", {"action": "status", "workspace": self.ws, "request": {}}, {"agent": "test"}, 0)

    def plan(self):
        body = {"title": "Critique: pause", "purpose": "repair", "timeline": {"rate": "25/1", "length": 200, "width": 320, "height": 180, "origin": 0},
                "sources": [], "tracks": [], "items": [], "sequences": [{"id": "s1", "role": "breathing", "purpose": "a pause before the climax",
                                                                        "start": 50, "end": 80}],
                "gaps": [{"start": 0, "end": 200, "why": "a pause plan: no picture is built here"}], "inputs": {}, "history": [{"what": "a declared pause"}]}
        return edit_plan.new_plan(self.caller, body)["id"]

    def case(self, case_id, parameter, value):
        Path(os.environ["CUTBRIDGE_MEMORY"]).mkdir(parents=True, exist_ok=True)
        (Path(os.environ["CUTBRIDGE_MEMORY"]) / f"{case_id}.json").write_text(json.dumps({
            "cutbridge_doc": {"type": "case", "version": 2}, "id": case_id, "created_utc": "2026-01-01T10:00:00.000Z", "author": {"agent": "test"},
            "applies_to": "always", "parameter": parameter, "value": value, "user_words": f"{parameter} {value}."}), encoding="utf-8")

    def departures(self, unintended, rows):
        return self.caller.put("reference_departures", {"reference": "ref0001", "analysis": "ana0001", "candidate": "cand0001", "rows": rows,
                                                         "unintended": unintended, "intentional": [], "not_chosen": [], "exceptions": {},
                                                         "note": "measured"})["id"]

    def test_a_declared_pause_is_not_a_defect_and_an_accidental_hold_is_a_note(self):
        audit = self.audit([self.finding(1, "still_picture", 60), self.finding(2, "still_picture", 120)])
        reply = self.call("critique", audit=audit, plan=self.plan())
        self.assertEqual(reply["declared"], [{"about": "long hold", "evidence": [1], "source": "plan sequence s1 (breathing)"}])
        self.assertEqual([note["about"] for note in reply["notes"]], ["long hold"])
        note = reply["notes"][0]
        self.assertEqual(note["evidence"], [2])
        self.assertTrue(note["alternative"] and note["trade_off"])
        self.assertEqual((reply["questions"], reply["executable"], self.vegas.sent), ([], False, []))

    def test_a_preference_against_a_reference_gives_exactly_one_question(self):
        self.case("pref1", "pacing", "fast")
        self.case("pref2", "loudness", "loud")
        dep = self.departures(["shot_seconds", "rms_db"], [{"measure": "shot_seconds", "distance": 0.5, "different": True},
                                                           {"measure": "rms_db", "distance": 0.4, "different": True}])
        reply = self.call("critique", audit=self.audit([]), reference_departures=dep, context={"project": "p1"})
        self.assertEqual(len(reply["disagreements"]), 2)
        self.assertEqual(len(reply["questions"]), 1)
        self.assertIn("pref1", reply["questions"][0])
        self.assertEqual([note["about"] for note in reply["notes"]], [])

    def test_the_sealed_brief_asks_where_a_long_take_is_and_an_unsealed_one_is_refused(self):
        drafted = self.bridge.call("cutbridge_brief", {"action": "draft", "workspace": self.ws, "request": {"text": "Garder une longue pause avant le climax, pas de spoilers."}}, default_wait=10)
        brief_id = self.bridge.call("cutbridge_brief", {"action": "store", "workspace": self.ws, "request": {"document": drafted["draft"]}}, default_wait=10)["id"]
        with self.assertRaises(ToolError) as caught:
            self.call("critique", audit=self.audit([self.finding(1, "still_picture", 60)], key="e" * 24), brief=brief_id)
        self.assertIn("not sealed", str(caught.exception))
        self.bridge.call("cutbridge_brief", {"action": "seal", "workspace": self.ws, "request": {"id": brief_id}}, default_wait=10)
        reply = self.call("critique", audit=self.audit([self.finding(2, "still_picture", 60)], key="f" * 24), brief=brief_id)
        self.assertEqual(reply["declared"], [])                                            # the brief names a pause, but no span places frame 60
        self.assertEqual([note["about"] for note in reply["notes"]], ["long hold"])
        self.assertEqual(len(reply["questions"]), 1)                                       # asked where the deliberate hold is, not assumed

    def test_a_reference_departure_no_preference_speaks_on_is_a_note_with_evidence(self):
        dep = self.departures(["shot_seconds"], [{"measure": "shot_seconds", "distance": 0.5, "different": True}])
        reply = self.call("critique", audit=self.audit([]), reference_departures=dep)
        self.assertEqual(reply["questions"], [])
        note = reply["notes"][0]
        self.assertEqual(note["about"], "reference: pacing")
        self.assertEqual(note["evidence"][0]["distance"], 0.5)
        self.assertTrue(note["alternative"] and note["trade_off"])


if __name__ == "__main__":
    unittest.main()
