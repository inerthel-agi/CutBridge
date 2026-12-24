"""Tests of the transition, fade and hole repairs (repair_fades, lot K4 and the holes of K3) on the fake connector.

Frame counts are worked by hand: 30/1 (a frame is 1/30 s) and 30000/1001 (a frame is 1001/30000 s, so 300 frames are 10.01 s). The
fake reads its events with grouping, locks and transition plug-ins (Connector2). Source identity comes from the fake media index.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_repair import Connector, ProposalCase   # noqa: E402


class Connector2(Connector):
    """The connector 1.5 reads on top of the fake: group numbers, locked events and transition plug-ins per event."""

    def __init__(self, home):
        self.groups, self.locked, self.transitions = {}, set(), {}
        super().__init__(home)

    def _project(self, params):
        result = super()._project(params)
        for track in result.get("tracks", []):
            for event in track.get("events", []):
                number = event["event_id"]
                event.update(group=self.groups.get(number, 0), locked=number in self.locked, **self.transitions.get(number, {}))
        return result


class FadeCase(ProposalCase):
    def setUp(self):
        super().setUp()
        self.vegas.stop()
        self.vegas = Connector2(self.bridge.home)
        self.addCleanup(self.vegas.stop)
        self.picture = self.vegas._track("video", 0)
        self.sound = self.vegas._track("audio", 0)
        self.runs = 0

    def event(self, start, duration, offset=0.0, track=None, group=0, fade_in=0.0, fade_out=0.0):
        number = self.vegas._make(track or self.picture, {"path": str(self.clip), "start": start, "duration": duration, "offset": offset,
                                                         "fade_in": fade_in, "fade_out": fade_out})["event_id"]
        if group:
            self.vegas.groups[number] = group
        return number

    def run_proposals(self, findings, rate="30/1", **extra):
        """Proposals for findings at a fresh snapshot of the timeline built so far (one audit per call)."""
        self.runs += 1
        snapshot = self.last = self.capture(f"snap{self.runs}")
        audit = self.audit(findings, key=format(self.runs, "024x"))
        return self.call("propose", audit=audit, snapshot=snapshot, project={"rate": rate, "width": 320, "height": 180}, **extra)

    def only(self, reply):
        self.assertEqual(len(reply["proposals"]), 1, reply)
        entry = reply["proposals"][0]
        return entry, self.doc(entry["proposal"])

    def items(self, doc):
        return {item["id"]: item for item in self.doc(doc["plan"])["items"]}


class RealProjectTests(FadeCase):
    """The shape of a real project: titles above the picture, music under it, each clip grouped with its own sound (found on VEGAS, 1.5.0)."""

    def test_a_hole_under_titles_and_over_music_is_closed_with_the_sound_of_its_clip(self):
        titles, picture = self.picture, self.vegas._track("video", 1)
        self.event(1.0, 2.0, track=titles)                                        # ends long before the hole
        left = self.event(0.0, 5.0, track=picture, group=1)
        own = self.event(0.0, 5.0, track=self.sound, group=1)
        right = self.event(5.0 + 1 / 30, 3.0, offset=8.0, track=picture)
        music = self.vegas._track("audio", 1)
        self.event(0.0, 8.0123, track=music)                                      # covers the hole, and ends off the frame grid
        entry, doc = self.only(self.run_proposals([self.finding(1, "gap", 150)]))
        self.assertEqual((entry["status"], doc["baseline"]["next_start"]), ("ready", 151), doc)
        self.assertEqual([item["event"] for item in doc["events"]], [left, own])
        plan = self.doc(doc["plan"])
        self.assertEqual([(track["order"], track["role"]) for track in plan["tracks"]], [(0, "overlay"), (1, "picture")])
        self.assertEqual([(change["step"]["event_id"], round(change["step"]["duration"] * 30)) for change in plan["changes"]], [(left, 151), (own, 151)])
        preview = self.call("preview", proposal=entry["proposal"])
        self.assertEqual(preview["verdict"], "ready", preview)
        self.assertEqual(right in [item["event"] for item in doc["events"]], False)

    def test_a_transition_on_a_lower_picture_track_is_repaired_there(self):
        picture = self.vegas._track("video", 1)
        self.event(20.0, 2.0, track=self.picture)
        left, right = self.event(0.0, 5.0, fade_out=0.2, track=picture), self.event(5.0, 5.0, fade_in=0.1, track=picture)
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual((entry["status"], doc["check"]), ("ready", {"left": left, "right": right, "overlap": 3}))


class TransitionTests(FadeCase):
    def test_zero_overlap_with_asymmetric_fades_extends_only_the_outgoing_side(self):
        left = self.event(0.0, 5.0, fade_out=0.2)    # 150 frames, a 6-frame fade out
        right = self.event(5.0, 5.0, fade_in=0.1)    # a 3-frame fade in: the shorter fade sets the overlap
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual((entry["status"], doc["check"]), ("ready", {"left": left, "right": right, "overlap": 3}))
        self.assertEqual((doc["predicted"]["extend"], doc["predicted"]["sides"]), ({"earlier": 3, "later": 0}, []))
        items = self.items(doc)
        self.assertEqual((items["e1"]["frames"], items["e1"]["fade_out"]), (153, {"frames": 6}))   # 150 + 3 frames; the 6-frame fade stays
        self.assertEqual((items["e2"]["start"], items["e2"]["frames"], items["e2"]["fade_in"]), (150, 150, {"frames": 3}))

    def test_only_the_incoming_side_has_a_fade_so_the_outgoing_side_gets_one_as_long(self):
        left = self.event(0.0, 5.0)
        self.event(5.0, 5.0, fade_in=0.2)            # 6 frames
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual(entry["status"], "ready")
        self.assertEqual(doc["predicted"]["sides"], [{"event": left, "side": "fade_out", "existing": 0, "proposed": 6}])
        self.assertEqual((self.items(doc)["e1"]["frames"], self.items(doc)["e1"]["fade_out"]), (156, {"frames": 6}))

    def test_the_later_side_moves_earlier_when_the_outgoing_side_has_no_handle(self):
        self.source["duration"] = 5.0                # the first clip ends at the source's end: no handle after it
        self.event(0.0, 5.0, fade_out=0.1)           # 3 frames
        right = self.event(5.0, 3.0, offset=2.0, fade_in=0.1)   # 60 frames of handle before its in point, its source ends at 5.0 s
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual((entry["status"], doc["predicted"]["extend"]), ("ready", {"earlier": 0, "later": 3}))
        item = self.items(doc)["e2"]
        self.assertEqual((item["event_id"], item["start"], item["frames"], item["in"]), (right, 147, 93, "19/10"))   # 1.9 s = 2 s less 3 frames

    def test_no_handle_on_either_side_is_unresolved_with_the_reason(self):
        self.source["duration"] = 5.0
        self.event(0.0, 5.0, fade_out=0.1)
        self.event(5.0, 3.0, offset=0.0, fade_in=0.1)
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual(entry["status"], "unresolved")
        self.assertIn("no source handle", doc["blocked_by"][0])

    def test_an_unknown_plug_in_transition_is_review_only(self):
        self.event(0.0, 5.0, fade_out=0.1)
        right = self.event(5.0, 5.0, fade_in=0.1)
        self.vegas.transitions[right] = {"transition_in": "Wipe X"}
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual((entry["status"], "unknown plug-in" in doc["blocked_by"][0]), ("review", True))

    def test_a_dissolve_declared_on_the_cut_is_ready(self):
        self.event(0.0, 5.0, fade_out=0.1)
        right = self.event(5.0, 5.0, fade_in=0.1)
        self.vegas.transitions[right] = {"transition_in": "Dissolve"}
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual((entry["status"], doc["check"]["overlap"]), ("ready", 3))

    def test_a_touching_cut_with_no_fade_is_a_hard_cut_and_stays(self):
        self.event(0.0, 5.0)
        self.event(5.0, 5.0)
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual(entry["status"], "review")
        self.assertIn("hard cut", doc["blocked_by"][0])

    def test_a_frame_the_plan_declares_as_a_hard_cut_is_never_changed(self):
        self.event(0.0, 5.0, fade_out=0.2)
        self.event(5.0, 5.0, fade_in=0.1)
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)], hard_cuts=[150]))
        self.assertEqual(entry["status"], "review")
        self.assertIn("declared hard cut", doc["blocked_by"][0])

    def test_a_fade_cut_short_lengthens_the_overlap_to_the_fade(self):
        self.event(0.0, 5.0, fade_out=0.2)           # 150 frames, a 6-frame fade out
        self.event(4.9, 5.0, fade_in=0.2)            # starts at frame 147: a 3-frame overlap, 6 frames of fade
        entry, doc = self.only(self.run_proposals([self.finding(1, "fade_cut_short", 147)]))
        self.assertEqual((entry["status"], doc["predicted"]["extend"], doc["check"]["overlap"]), ("ready", {"earlier": 3, "later": 0}, 6))
        self.assertEqual(self.items(doc)["e1"]["frames"], 153)

    def test_a_transition_on_grouped_events_moves_the_sound_partner_with_its_picture(self):
        self.event(0.0, 5.0, fade_out=0.2, group=1)
        self.event(5.0, 5.0, fade_in=0.1, group=2)
        left_sound = self.event(0.0, 5.0, track=self.sound, group=1)
        right_sound = self.event(5.0, 5.0, track=self.sound, group=2)
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual(entry["status"], "ready", doc)
        steps = [change["step"] for change in self.doc(doc["plan"])["changes"]]
        self.assertEqual(steps, [{"action": "edit_event", "event_id": left_sound, "duration": 5.1}])   # the sound follows: 153 frames
        self.assertIn(right_sound, {item["event"] for item in doc["events"]})   # and its unchanged partner is named, so a change to it would count as collateral

    def test_a_sound_partner_of_another_length_is_a_review_not_a_guess(self):
        self.event(0.0, 5.0, fade_out=0.2, group=1)
        self.event(5.0, 5.0, fade_in=0.1, group=2)
        self.event(0.0, 4.0, track=self.sound, group=1)   # shorter than its picture
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        self.assertEqual(entry["status"], "review")
        self.assertIn("does not share", doc["blocked_by"][0])

    def test_ntsc_frames_at_30000_1001_are_worked_by_hand(self):
        self.source["duration"] = 20.0                       # 599 frames at 29.97 fps: 299 frames after the first clip's end
        self.event(0.0, 10.01, fade_out=0.2002)              # 300 frames, a 6-frame fade out
        self.event(10.01, 5.005, fade_in=0.1001)             # 150 frames, a 3-frame fade in
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 300)], rate="30000/1001"))
        self.assertEqual((entry["status"], doc["predicted"]["overlap_frames"]), ("ready", 3))
        self.assertEqual((self.doc(doc["plan"])["timeline"]["rate"], self.items(doc)["e1"]["frames"]), ("30000/1001", 303))


class SoundClickTests(FadeCase):
    def test_a_click_gets_a_two_frame_fade_on_the_sound_side_that_has_none(self):
        left = self.event(0.0, 5.0, group=1)
        right = self.event(5.0, 5.0, group=2)
        left_sound = self.event(0.0, 5.0, track=self.sound, group=1)
        self.event(5.0, 5.0, track=self.sound, group=2)
        entry, doc = self.only(self.run_proposals([self.finding(1, "sound_click", 150)]))
        self.assertEqual(entry["status"], "ready", doc)
        step = self.doc(doc["plan"])["changes"][0]["step"]
        self.assertEqual(step["event_id"], left_sound)
        self.assertAlmostEqual(step["fade_out"], 2 / 30)     # two frames at 30 fps
        self.assertEqual(doc["check"], {"left": left, "right": right, "overlap": 0, "fade": {"event": left_sound, "side": "fade_out", "frames": 2}})

    def test_a_click_at_a_cut_without_sound_partners_is_a_review(self):
        self.event(0.0, 5.0)
        self.event(5.0, 5.0)
        entry, doc = self.only(self.run_proposals([self.finding(1, "sound_click", 150)]))
        self.assertEqual(entry["status"], "review")
        self.assertIn("no grouped sound", doc["blocked_by"][0])


class HoleTests(FadeCase):
    def hole(self):
        """A three-frame hole (frames 150 to 152) between a 5 s clip and a clip with 2 s of handle before its in point."""
        left = self.event(0.0, 5.0)
        right = self.event(5.1, 5.0, offset=2.0)
        return left, right

    def test_every_alternative_of_a_hole_is_a_stored_choice_and_only_the_keep_and_the_black_card_are_not_runs(self):
        left, right = self.hole()
        entry, doc = self.only(self.run_proposals([self.finding(1, "black_flash", 150)]))
        self.assertEqual((entry["status"], doc["predicted"]["gap_frames"]), ("review", 3))
        options = {item["option"].split(":")[0]: item for item in doc["alternatives"]}
        self.assertEqual(options["extend the earlier event into its source handle"]["status"], "ready")
        self.assertEqual(options["extend the later event back into its source handle"]["status"], "ready")
        self.assertEqual(options["extend both events into their handles"]["status"], "ready")
        self.assertEqual(options["ripple the later material back by the hole"]["status"], "ready")
        self.assertEqual(options["ripple the later material back by the hole"]["cost"]["moves"], 1)
        self.assertEqual(options["hard cut"]["status"], "kept")
        self.assertEqual(options["cover the hole with a black card or a title"]["status"], "not executable")
        for item in doc["alternatives"]:
            if item["proposal"]:
                stored = self.doc(item["proposal"])
                self.assertEqual((stored["kind"], stored["choice"]), ("gap", doc["choice"]))
        both = self.doc(options["extend both events into their handles"]["proposal"])
        self.assertEqual(both["check"], {"left": left, "right": right, "overlap": 0})
        self.assertEqual(self.items(both)["e1"]["frames"], 151)     # 1 frame into the earlier event: the split is as even as the handles allow
        self.assertEqual((self.items(both)["e2"]["start"], self.items(both)["e2"]["frames"]), (151, 152))

    def test_a_ripple_that_reaches_a_protected_range_is_refused_by_the_dry_run_policy(self):
        self.hole()
        entry, doc = self.only(self.run_proposals([self.finding(1, "black_flash", 150)]))
        ripple = [item for item in doc["alternatives"] if item["option"].startswith("ripple")][0]["proposal"]
        self.vegas.policy = {"state": "enforced", "eligible": False, "violations": [{"rule": "hud", "mode": "locked", "step": 0, "axis": "timing",
                                                                                      "message": "moves a locked range"}]}
        preview = self.call("preview", proposal=ripple)
        self.assertEqual(preview["verdict"], "blocked")
        self.assertIn("hud", preview["protection"]["policy"])
        self.assertEqual(self.vegas.sent.count("batch"), 0)

    def test_an_applied_hole_alternative_closes_the_gap_and_verify_keeps_it(self):
        self.hole()
        entry, doc = self.only(self.run_proposals([self.finding(1, "black_flash", 150)]))
        before = self.last
        extend = [item for item in doc["alternatives"] if item["option"].startswith("extend the earlier")][0]["proposal"]
        preview = self.call("preview", proposal=extend)
        self.assertEqual(preview["verdict"], "ready", preview)
        self.apply(extend, preview_id=preview["preview_id"])
        verdict = self.call("verify", proposal=extend, before=before, after=self.capture("after"))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"], verdict["collateral"]), ("keep", True, 0), verdict)

    def test_an_applied_transition_is_kept_by_verify_with_no_collateral(self):
        self.event(0.0, 5.0, fade_out=0.2)
        self.event(5.0, 5.0, fade_in=0.1)
        entry, doc = self.only(self.run_proposals([self.finding(1, "transition_without_overlap", 150)]))
        before = self.capture("before")
        preview = self.call("preview", proposal=entry["proposal"])
        self.assertEqual(preview["verdict"], "ready", preview)
        self.apply(entry["proposal"], preview_id=preview["preview_id"])
        verdict = self.call("verify", proposal=entry["proposal"], before=before, after=self.capture("after"))
        self.assertEqual((verdict["recommendation"], verdict["objective_met"], verdict["collateral"]), ("keep", True, 0), verdict)


if __name__ == "__main__":
    unittest.main()
