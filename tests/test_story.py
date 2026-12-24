"""Story outline, frame budget, curve, arrangement, store and critique (lot E1-E7). Simulated: a temporary workspace, no media, no VEGAS.

Expected values are worked by hand in the comments (largest remainder, beat sheet, frame arithmetic), never read back from the code.
The arrangement is compared with an exhaustive enumeration of every assignment on small random instances.
"""

import itertools
import os
import random
from fractions import Fraction
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cutbridge import report, story
from cutbridge.bridge import Bridge
from cutbridge.direction import Workspace, put_server
from cutbridge.schemas import ToolError

DIMS = ("intensity", "readability", "quality", "relevance", "novelty", "emotion", "music_fit", "narrative")
SRC_A, SRC_B, SRC_C = "src_" + "a" * 12, "src_" + "b" * 12, "src_" + "c" * 12
NTSC = "30000/1001"
FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")


def cid(number):
    return f"cand_{number:012x}"


def dims(value=0.9, **overrides):
    values = {name: value for name in DIMS}
    values.update(overrides)
    return {name: {"value": values[name], "confidence": 0.9 if values[name] is not None else None,
                   "why": "test" if values[name] is not None else "not measured"} for name in DIMS}


def moment(number, source, start, end, value=0.9, flags=(), setup=None, payoff=None, **overrides):
    return {"id": cid(number), "source": source, "start": start, "end": end, "anchor": round((start + end) / 2, 3), "setup": setup, "payoff": payoff,
            "dimensions": dims(value, **overrides), "score": 0.5, "coverage": 1.0, "energy_db": None, "reasons": ["test"],
            "observations": ["obs_1"], "flags": list(flags)}


def two_frames(start):
    """A candidate of exactly two frames at 30 fps, from a start in seconds."""
    return moment(int(start * 10), SRC_C, start, round(start + 2 / 30, 7))


class StoryTests(unittest.TestCase):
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
        self.ws = self.root / "edit" / "direction"
        self.ws.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.ws)})

    # helpers

    def ws_obj(self):
        return Workspace(self.ws, self.bridge.home)

    def call(self, action, request=None):
        return self.bridge.call("cutbridge_story", {"action": action, "workspace": str(self.ws), "request": dict(request or {})})

    def brief(self, deliveries, statements=(), sealed=True):
        ws = self.ws_obj()
        fields = {"request": "test request", "genre": "trailer", "deliveries": list(deliveries), "statements": list(statements)}
        if getattr(self, "live", None):   # one live brief per workspace: a second root names the unsealed one it replaces
            fields["supersedes"] = self.live
        brief_id = put_server(ws, "brief", fields, {"agent": "test"})["id"]
        self.live = brief_id
        if sealed:
            with ws.lock():
                ws.append({"kind": "seal", "refs": [brief_id], "ledger": {"digest": "0" * 64, "entries": 0}, "revision": "0" * 16}, {"agent": "test"})
        return brief_id

    def selection(self, candidates, decisions=(), groups=(), brief=None):
        fields = {"generation": "g1", "recipe": "vertical@1", "weights": {name: 0.125 for name in DIMS},
                  "sources": sorted({item["source"] for item in candidates}), "candidates": list(candidates), "decisions": list(decisions),
                  "groups": list(groups), "relations": [], "pool": {}, "normalisation": "test"}
        if brief:
            fields["brief"] = brief
        return put_server(self.ws_obj(), "selection", fields, {"agent": "test"})["id"]

    def story_doc(self, length, sequences, order, curve, brief=None, deliveries_name=None):
        fields = {"timeline": {"rate": "30/1", "length": length}, "structure": [{"id": seq["id"], "role": seq["role"], "preferred": 1.0} for seq in sequences],
                  "sequences": sequences, "curve": curve, "order": order, "discarded": [], "unresolved": [], "status": "solved"}
        if brief:
            fields["brief"] = brief
        return put_server(self.ws_obj(), "story", fields, {"agent": "test"})["id"]

    # Outline (E1)

    def test_outline_names_a_missing_select_a_dependency_cycle_and_contradictory_order(self):
        candidates = [moment(1, SRC_A, 0, 2), moment(2, SRC_A, 10, 12), moment(3, SRC_A, 20, 22), moment(4, SRC_B, 5, 7)]
        selection = self.selection(candidates)
        structure = [{"id": "hook", "role": "hook", "preferred": 2, "anchors": [cid(1)]},
                     {"id": "setup", "role": "context", "preferred": 2, "after": ["hook"], "anchors": [cid(2)]},
                     {"id": "payoff", "role": "climax", "preferred": 2, "after": ["setup"], "anchors": [cid(3), cid(99)]}]
        reply = self.call("outline", {"selection": selection, "structure": structure, "seconds": 6, "rate": "30"})
        self.assertFalse(reply["ok"])
        self.assertIn({"kind": "anchor_missing", "sequence": "payoff", "candidate": cid(99)}, reply["dangling"])
        self.assertEqual(reply["purposes"][2]["after"], ["setup"])
        cyclic = [{"id": "a", "role": "hook", "preferred": 1, "after": ["b"]}, {"id": "b", "role": "ending", "preferred": 1, "after": ["a"]}]
        self.assertEqual(set(self.call("outline", {"seconds": 2, "rate": "30", "structure": cyclic})["cycles"][0]["sequences"]), {"a", "b"})
        # payoff depends on hook, yet a constraint wants candidate 3 (payoff) before candidate 1 (hook): a cycle between the two sequences
        crossed = [{"id": "hook", "role": "hook", "preferred": 2, "anchors": [cid(1)]},
                   {"id": "payoff", "role": "climax", "preferred": 2, "after": ["hook"], "anchors": [cid(3)]}]
        reply = self.call("outline", {"selection": selection, "structure": crossed, "seconds": 4, "rate": "30",
                                      "constraints": [{"kind": "before", "a": cid(3), "b": cid(1), "why": "test"}]})
        self.assertEqual(set(reply["cycles"][0]["sequences"]), {"hook", "payoff"})
        both = self.call("outline", {"selection": selection, "structure": crossed[:1], "seconds": 2, "rate": "30",
                                     "constraints": [{"kind": "before", "a": cid(1), "b": cid(2), "why": "t"}, {"kind": "before", "a": cid(2), "b": cid(1)}]})
        self.assertEqual(both["contradictions"], [{"kind": "before_both_ways", "candidates": [cid(1), cid(2)]}])

    def test_a_conflict_reply_names_the_cycle_and_the_dangling_item(self):
        cyclic = [{"id": "a", "role": "hook", "preferred": 1, "after": ["b"]}, {"id": "b", "role": "ending", "preferred": 1, "after": ["a"]},
                  {"id": "c", "role": "climax", "preferred": 1, "after": ["ghost"]}]
        reply = self.call("allocate", {"seconds": 3, "rate": "30", "structure": cyclic})
        self.assertEqual(reply["status"], "conflict")
        self.assertIn("unknown_dependency c", reply["reason"])
        self.assertIn("cycle", reply["reason"])
        self.assertTrue(any(part in reply["reason"] for part in ("a > b", "b > a")))

    def test_a_pinned_moment_that_is_not_placed_is_dangling_and_a_rejected_one_is_named(self):
        candidates = [moment(1, SRC_A, 0, 2), moment(2, SRC_A, 10, 12)]
        selection = self.selection(candidates, decisions=[{"candidate": cid(1), "decision": "pin", "reason": "keep", "by": "user", "source": SRC_A},
                                                          {"candidate": cid(2), "decision": "reject", "reason": "no", "by": "user", "source": SRC_A}])
        structure = [{"id": "hook", "role": "hook", "preferred": 2, "anchors": [cid(2)]}]
        reply = self.call("outline", {"selection": selection, "structure": structure, "seconds": 2, "rate": "30"})
        kinds = {(row["kind"], row.get("candidate")) for row in reply["dangling"]}
        self.assertEqual(kinds, {("anchor_rejected", cid(2)), ("pin_not_anchored", cid(1))})

    def test_an_alternative_is_listed_per_sequence_and_a_rejected_or_missing_one_is_dangling(self):
        candidates = [moment(1, SRC_A, 0, 2), moment(2, SRC_A, 10, 12), moment(3, SRC_A, 20, 22), moment(4, SRC_B, 5, 7)]
        selection = self.selection(candidates, decisions=[{"candidate": cid(4), "decision": "reject", "reason": "no", "by": "user", "source": SRC_B}])
        structure = [{"id": "hook", "role": "hook", "preferred": 2, "anchors": [cid(1)], "alternatives": [cid(4), cid(99)]},
                     {"id": "setup", "role": "context", "preferred": 2, "after": ["hook"], "anchors": [cid(2)], "alternatives": [cid(3)]},
                     {"id": "payoff", "role": "climax", "preferred": 2, "after": ["setup"]}]
        reply = self.call("outline", {"selection": selection, "structure": structure, "seconds": 6, "rate": "30"})
        self.assertEqual(reply["purposes"][0]["alternatives"], [{"candidate": cid(4), "state": "rejected"}, {"candidate": cid(99), "state": "missing"}])
        self.assertEqual(reply["purposes"][1]["alternatives"], [{"candidate": cid(3), "state": "ok"}])
        self.assertEqual(reply["purposes"][2]["alternatives"], [])
        self.assertIn({"kind": "alternative_rejected", "sequence": "hook", "candidate": cid(4)}, reply["dangling"])
        self.assertIn({"kind": "alternative_missing", "sequence": "hook", "candidate": cid(99)}, reply["dangling"])
        self.assertFalse(reply["ok"])
        self.assertFalse([row for row in reply["dangling"] if row.get("candidate") == cid(3)])   # a usable alternative is not a defect

    # Roles (E2)

    def test_a_required_role_without_evidence_is_a_proven_conflict_that_names_it(self):
        candidates = [moment(1, SRC_A, 0, 2, intensity=None), moment(2, SRC_A, 5, 7, intensity=None)]
        selection = self.selection(candidates)
        reply = self.call("arrange", {"selection": selection, "structure": [{"id": "open", "role": "hook", "preferred": 2},
                                                                              {"id": "end", "role": "ending", "preferred": 2}],
                                      "seconds": 4, "rate": "30"})
        self.assertEqual(reply["status"], "conflict")
        self.assertIn("open", reply["reason"])
        self.assertTrue(reply["search"]["complete"])

    # Frame budget (E3)

    def sequences_of(self, reply):
        return [row["frames"] for row in reply["sequences"]]

    def test_forty_five_seconds_at_ntsc_is_1349_frames_by_the_largest_remainder_rule(self):
        # Preferred frames of the beat sheet at 0.5 x 90 s: 90, 210, 300, 225, 105, 330, 90 (sum 1350). Target 45 s = 1349 frames.
        # Ideal shares 1349 x w / 1350 have fractions .933 (hook), .822, .778, .833, .9 (breathing), .6, .933 (ending): six units go to
        # hook, ending, breathing, acceleration, introduction, development (ties: earlier first); climax keeps 329.
        reply = self.call("allocate", {"seconds": 45, "rate": NTSC})
        self.assertEqual(reply["budget"]["frames"], 1349)
        self.assertEqual(self.sequences_of(reply), [90, 210, 300, 225, 105, 329, 90])
        self.assertEqual((reply["visible_frames"], reply["matches_target"]), (1349, True))

    def test_the_beat_sheet_is_exact_at_ninety_seconds_and_thirty_seconds_of_vertical(self):
        self.assertEqual(self.sequences_of(self.call("allocate", {"seconds": 90, "rate": "30"})), [180, 420, 600, 450, 210, 660, 180])
        vertical = self.call("allocate", {"seconds": 30, "rate": "30"})
        self.assertEqual(self.sequences_of(vertical), [60, 140, 200, 150, 70, 220, 60])
        self.assertTrue(vertical["matches_target"])

    def test_an_overlap_is_counted_once_in_the_visible_span(self):
        # Two sequences of 5 s; the second overlaps the first by 1 s. Spans sum to 300 + 30 = 330 frames: 165 each.
        # The second starts at 165 - 30 = 135, so the visible span is 135 + 165 = 300 frames (10 s at 30 fps).
        reply = self.call("allocate", {"seconds": 10, "rate": "30", "structure": [
            {"id": "a", "role": "hook", "preferred": 5}, {"id": "b", "role": "climax", "preferred": 5, "overlap": 1}]})
        self.assertEqual(self.sequences_of(reply), [165, 165])
        self.assertEqual([row["start"] for row in reply["sequences"]], [0, 135])
        self.assertTrue(reply["matches_target"])

    def test_a_pinned_moment_longer_than_the_duration_is_a_shortfall_with_its_proven_minimal_set(self):
        # The pinned moment lasts 20 s = 600 frames; the target is 10 s = 300 frames. Alone it overflows by 300 frames.
        candidates = [moment(7, SRC_A, 0, 20)]
        selection = self.selection(candidates)
        reply = self.call("allocate", {"selection": selection, "seconds": 10, "rate": "30", "structure": [
            {"id": "open", "role": "hook", "preferred": 1}, {"id": "core", "role": "climax", "preferred": 2, "anchors": [cid(7)]}]})
        self.assertEqual(reply["status"], "conflict")
        self.assertEqual(reply["shortfall"], {"kind": "minimum", "frames": 300, "affected": ["core"], "minimal": True, "method": "exhaustive",
                                              "why": reply["shortfall"]["why"], "options": reply["shortfall"]["options"], "seconds": 10.0})
        self.assertEqual(reply["sequences"], [])

    def test_maxima_too_small_for_the_length_are_a_shortfall(self):
        reply = self.call("allocate", {"seconds": 100, "rate": "30", "structure": [
            {"id": "a", "role": "hook", "preferred": 10, "max": 10}, {"id": "b", "role": "ending", "preferred": 10, "max": 10}]})
        self.assertEqual((reply["status"], reply["shortfall"]["kind"], reply["shortfall"]["frames"]), ("conflict", "maximum", 2400))

    # Curve (E4)

    def test_the_curve_keeps_a_planned_pause_and_an_absent_measure_apart_from_a_defect(self):
        # length 300 frames. dev 0..150 (target .55 at .25, tolerance .15), a planned breathing pause 150..210 (target .2 at .6),
        # climax 210..300 (target 1.0 at .85). Measured: dev 0.9 (delta .35, a defect), the pause 0.95 (intended, not a defect),
        # the climax has no intensity measure (absent, never zero).
        sequences = [{"id": "dev", "role": "development", "start": 0, "end": 150}, {"id": "rest", "role": "breathing", "start": 150, "end": 210},
                     {"id": "climax", "role": "climax", "start": 210, "end": 300}]
        order = [{"candidate": cid(1), "sequence": "dev", "start": 0, "frames": 150}, {"candidate": cid(2), "sequence": "rest", "start": 150, "frames": 60},
                 {"candidate": cid(3), "sequence": "climax", "start": 210, "frames": 90}]
        cands = {cid(1): {"intensity": 0.9}, cid(2): {"intensity": 0.95}, cid(3): {"intensity": None}}
        curve = story._curve(None, sequences, order, 300, cands)
        self.assertEqual([row["at"] for row in curve["targets"]], [0.25, 0.6, 0.85])
        self.assertEqual(curve["pauses"], [{"at": 0.6, "why": "planned pause: breathing room"}])
        self.assertEqual(curve["absent"], 1)
        self.assertEqual(curve["deviations"], [{"at": 0.25, "candidate": cid(1), "measured": 0.9, "target": 0.55, "delta": 0.35}])

    def test_level_is_linear_between_points_and_flat_outside_them(self):
        points = [{"at": 0.0, "level": 0.2, "tolerance": 0.1}, {"at": 1.0, "level": 0.8, "tolerance": 0.3}]
        level, tolerance = story._level_at(points, 0.5)
        self.assertAlmostEqual(level, 0.5)
        self.assertEqual(tolerance, 0.3)
        self.assertEqual(story._level_at(points, 2.0), (0.8, 0.3))

    def test_points_given_to_curve_replace_the_targets(self):
        curve = story._curve([{"at": 0.9, "level": 0.3, "tolerance": 0.2}, {"at": 0.1, "level": 0.7, "tolerance": 0.2}],
                             [{"id": "x", "role": "hook", "start": 0, "end": 300}], [], 300, {})
        self.assertEqual([point["at"] for point in curve["targets"]], [0.1, 0.9])

    # Arrangement (E5, E6)

    def test_the_bounded_search_equals_exhaustive_enumeration_on_random_small_instances(self):
        rng = random.Random(20261223)
        roles = ("hook", "development", "climax", "ending", "breathing")
        checked = solved = 0
        for _ in range(40):
            count, sequences = rng.randint(2, 4), rng.randint(1, 3)   # at most 4 candidates: every subset the oracle sees is searched
            cands = {}
            for number in range(count):
                start = rng.randint(0, 40) / 4
                frames = rng.randint(1, 4)
                fits = {role: (round(rng.uniform(0.3, 1.0), 3) if rng.random() > 0.2 else None) for role in story.ROLE_FIT}
                cands[cid(number)] = {"source": rng.choice([SRC_A, SRC_B]), "start": start, "end": start + frames / 30, "frames": frames,
                                      "group": None, "fits": fits, "intensity": None, "rejected": False, "pinned": False, "review": False,
                                      "flags": [], "pinned_in": None}
            seqs, cursor = [], 0
            for index in range(sequences):
                span = rng.randint(2, 8)
                seqs.append({"id": f"s{index}", "role": rng.choice(roles), "optional": rng.random() < 0.5, "anchors": [], "lo": 1,
                             "span": span, "start": cursor, "pref": span, "max": span + 3, "overlap": 0, "min": 1})
                cursor += span
            constraints = []
            names = sorted(cands)
            for _ in range(rng.randint(0, 2)):
                first, second = rng.sample(names, 2)
                constraints.append((rng.choice(["before", "together", "non_linear"]), first, second))
            if rng.random() < 0.3:
                constraints.append(("exclude", rng.choice(names), None))
            best = oracle(seqs, cands, constraints)
            found = story._search(seqs, cands, constraints, 100000)
            if best is None:
                self.assertIsNotNone(found["failed"])
                self.assertTrue(found["complete"])
            else:
                self.assertIsNone(found["failed"])
                self.assertTrue(found["complete"])
                self.assertAlmostEqual(found["score"], best, places=6)
                solved += 1
            checked += 1
        self.assertEqual(checked, 40)
        self.assertGreater(solved, 10)   # both feasible and infeasible instances are compared

    def test_chronology_is_hard_and_a_declared_flashback_is_the_only_way_round_it(self):
        # Two sequences of 2 s. A (10 s) must come before B (4 s) in the story. Playing B before A is a flashback and needs non_linear.
        selection = self.selection([moment(1, SRC_A, 10, 12), moment(2, SRC_A, 4, 6)])
        base = {"selection": selection, "seconds": 4, "rate": "30", "structure": [{"id": "open", "role": "hook", "preferred": 2},
                                                                                  {"id": "core", "role": "development", "preferred": 2}]}
        refused = self.call("arrange", {**base, "constraints": [{"kind": "before", "a": cid(1), "b": cid(2), "why": "question then answer"}]})
        self.assertEqual(refused["status"], "conflict")
        allowed = self.call("arrange", {**base, "constraints": [{"kind": "before", "a": cid(1), "b": cid(2), "why": "question then answer"},
                                                                {"kind": "non_linear", "a": cid(1), "b": cid(2), "why": "declared flashback"}]})
        self.assertEqual(allowed["status"], "solved")
        self.assertEqual([(row["candidate"], row["sequence"], row["start"], row["in"]) for row in allowed["order"]],
                         [(cid(1), "open", 0, "10"), (cid(2), "core", 60, "4")])
        without = self.call("arrange", base)
        self.assertEqual([row["candidate"] for row in without["order"]], [cid(2), cid(1)])   # chronological: the source order wins

    def test_a_together_link_stays_in_one_sequence_and_an_excluded_moment_says_why(self):
        selection = self.selection([moment(1, SRC_A, 0, 1), moment(2, SRC_B, 20, 21), moment(3, SRC_B, 30, 31), moment(4, SRC_C, 40, 41)])
        reply = self.call("arrange", {"selection": selection, "seconds": 4, "rate": "30", "structure": [
            {"id": "one", "role": "development", "preferred": 3}, {"id": "two", "role": "ending", "preferred": 1}],
            "constraints": [{"kind": "together", "a": cid(1), "b": cid(2), "why": "reaction with its cause"},
                            {"kind": "exclude", "a": cid(4), "why": "unwanted"}]})
        self.assertEqual([(row["candidate"], row["sequence"], row["start"]) for row in reply["order"]],
                         [(cid(1), "one", 0), (cid(2), "one", 30), (cid(3), "two", 90)])
        excluded = next(row for row in self.call("arrange", {"selection": selection, "seconds": 4, "rate": "30", "structure": [
            {"id": "one", "role": "development", "preferred": 4}], "constraints": [{"kind": "exclude", "a": cid(4), "why": "unwanted"}]})["discarded"]
            if row["candidate"] == cid(4))
        self.assertEqual(excluded["why"], "excluded by a constraint")

    def test_repeats_and_duplicates_are_never_both_chosen_and_each_says_why(self):
        groups = [{"id": "grp_" + "d" * 12, "members": [cid(3), cid(4)], "state": "duplicate", "exact": True, "visual": None, "audio": None}]
        selection = self.selection([moment(1, SRC_A, 0, 2), moment(2, SRC_A, 1, 3), moment(3, SRC_B, 10, 12), moment(4, SRC_B, 20, 22)], groups=groups)
        reply = self.call("arrange", {"selection": selection, "seconds": 4, "rate": "30", "structure": [{"id": "one", "role": "development", "preferred": 4}]})
        picked = {row["candidate"] for row in reply["order"]}
        self.assertEqual(len(picked), 2)
        self.assertFalse({cid(1), cid(2)} <= picked)
        self.assertFalse({cid(3), cid(4)} <= picked)
        reasons = {row["candidate"]: row["why"] for row in self.call("arrange", {"selection": selection, "seconds": 4, "rate": "30", "structure": [
            {"id": "one", "role": "development", "preferred": 4}]})["discarded"] if row["candidate"] not in picked}
        self.assertTrue(all(reason.startswith(("overlaps", "duplicate")) for reason in reasons.values()))

    def test_a_speech_boundary_that_is_unknown_is_reviewed_and_cannot_anchor(self):
        selection = self.selection([moment(1, SRC_A, 0, 2, flags=["phrase_end_unknown"]), moment(2, SRC_A, 10, 12)])
        reply = self.call("arrange", {"selection": selection, "seconds": 2, "rate": "30", "structure": [{"id": "one", "role": "hook", "preferred": 2}]})
        self.assertEqual([row["candidate"] for row in reply["order"]], [cid(2)])
        self.assertTrue(any(cid(1) in line and "review" in line for line in reply["unresolved"]))
        anchored = self.call("outline", {"selection": selection, "seconds": 2, "rate": "30", "structure": [
            {"id": "one", "role": "hook", "preferred": 2, "anchors": [cid(1)]}]})
        self.assertEqual(anchored["dangling"], [{"kind": "anchor_needs_review", "sequence": "one", "candidate": cid(1)}])

    def test_a_setup_and_a_delayed_reaction_are_kept_with_their_response(self):
        selection = self.selection([moment(5, SRC_A, 10, 12, setup=[8, 10], payoff=[12, 14])])
        reply = self.call("arrange", {"selection": selection, "seconds": 6, "rate": "30", "structure": [{"id": "one", "role": "development", "preferred": 6}]})
        self.assertEqual(reply["status"], "solved")
        self.assertEqual((reply["order"][0]["in"], reply["order"][0]["frames"]), ("8", 180))
        self.assertEqual(reply["sequences"][0]["filled"], 180)

    def test_a_bounded_failure_is_exhausted_and_a_complete_failure_is_a_proof(self):
        proof = self.call("arrange", {"selection": self.selection([two_frames(i * 1.0) for i in range(3)]), "seconds": 1 / 30, "rate": "30",
                                      "structure": [{"id": "one", "role": "hook", "preferred": 1 / 30}]})
        self.assertEqual((proof["status"], proof["search"]["complete"]), ("conflict", True))
        self.assertTrue(proof["reason"].startswith("proven conflict"))
        bounded = self.call("arrange", {"selection": self.selection([two_frames(i * 1.0) for i in range(9)]), "seconds": 1 / 30, "rate": "30",
                                        "structure": [{"id": "one", "role": "hook", "preferred": 1 / 30}]})
        self.assertEqual((bounded["status"], bounded["search"]["complete"]), ("exhausted", False))
        self.assertIn("not a proof", bounded["reason"])

    def test_the_arrangement_does_not_depend_on_the_order_of_the_candidates(self):
        moments = [moment(number, [SRC_A, SRC_B][number % 2], number * 3.0, number * 3.0 + 2.0, value=0.5 + number / 20) for number in range(6)]
        structure = [{"id": "hook", "role": "hook", "preferred": 3}, {"id": "dev", "role": "development", "preferred": 3},
                     {"id": "climax", "role": "climax", "preferred": 3}]
        first = self.call("arrange", {"selection": self.selection(moments), "seconds": 9, "rate": "30", "structure": structure})
        second = self.call("arrange", {"selection": self.selection(list(reversed(moments))), "seconds": 9, "rate": "30", "structure": structure})
        self.assertEqual((first["order"], first["sequences"]), (second["order"], second["sequences"]))
        self.assertEqual(first["status"], second["status"])

    def test_every_pick_sits_inside_its_sequence_and_no_pick_is_repeated(self):
        moments = [moment(number, [SRC_A, SRC_B][number % 2], number * 2.0, number * 2.0 + 1.0 + (number % 3) / 2) for number in range(8)]
        reply = self.call("arrange", {"selection": self.selection(moments), "seconds": 12, "rate": "30", "structure": [
            {"id": "one", "role": "hook", "preferred": 4}, {"id": "two", "role": "development", "preferred": 4},
            {"id": "three", "role": "ending", "preferred": 4}]})
        ids = [row["candidate"] for row in reply["order"]]
        self.assertEqual(len(ids), len(set(ids)))
        for row in reply["order"]:
            seq = next(item for item in reply["sequences"] if item["id"] == row["sequence"])
            self.assertTrue(seq["start"] <= row["start"] and row["start"] + row["frames"] <= seq["end"])

    # Store and critique (E7)

    def test_a_story_needs_a_sealed_brief_and_a_solved_arrangement_is_stored(self):
        delivery = {"name": "main", "aspect": "16:9", "rate": "30/1", "duration_seconds": 4, "tolerance_seconds": 0.1}
        moments = [moment(1, SRC_A, 10, 12), moment(2, SRC_A, 4, 6)]
        structure = [{"id": "open", "role": "hook", "preferred": 2}, {"id": "core", "role": "development", "preferred": 2}]
        constraints = [{"kind": "non_linear", "a": cid(1), "b": cid(2), "why": "declared flashback"}]
        unsealed = self.brief([delivery], sealed=False)
        request = {"brief": unsealed, "selection": self.selection(moments, brief=unsealed), "structure": structure, "constraints": constraints}
        with self.assertRaisesRegex(ToolError, "not sealed"):
            self.call("store", request)
        sealed = self.brief([delivery])
        stored = self.call("store", {"brief": sealed, "selection": self.selection(moments, brief=sealed), "structure": structure,
                                     "constraints": constraints})
        self.assertEqual((stored["status"], stored["sequences"], stored["order"]), ("solved", 2, 2))
        review = self.call("critique", {"story": stored["id"]})
        self.assertEqual(review["delivery"], {"ok": True, "failures": []})

    def test_a_refused_arrangement_is_not_stored(self):
        brief = self.brief([{"name": "main", "aspect": "16:9", "rate": "30/1", "duration_seconds": 1}])
        with self.assertRaisesRegex(ToolError, "Nothing was stored: conflict"):
            self.call("store", {"brief": brief, "selection": self.selection([moment(1, SRC_A, 0, 2)], brief=brief),
                                "structure": [{"id": "a", "role": "hook", "preferred": 1, "anchors": [cid(9)]}]})

    def test_a_minimalist_outline_with_a_declared_pause_is_not_condemned(self):
        brief = self.brief([{"name": "main", "aspect": "16:9", "rate": "30/1", "duration_seconds": 30, "tolerance_seconds": 0.5}],
                           statements=[{"text": "Keep it calm", "topic": "pacing", "strength": "should", "origin": "quoted"}])
        sequences = [{"id": "hook", "role": "hook", "start": 0, "end": 150, "min": 0, "preferred": 150, "max": 225, "filled": 150},
                     {"id": "rest", "role": "breathing", "start": 150, "end": 600, "min": 0, "preferred": 450, "max": 675, "filled": 450},
                     {"id": "dev", "role": "development", "start": 600, "end": 750, "min": 0, "preferred": 150, "max": 225, "filled": 150},
                     {"id": "end", "role": "ending", "start": 750, "end": 900, "min": 0, "preferred": 150, "max": 225, "filled": 150}]
        order = [{"candidate": cid(1), "source": SRC_A, "in": "0", "sequence": "hook", "start": 0, "frames": 150, "why": "t"},
                 {"candidate": cid(2), "source": SRC_B, "in": "20", "sequence": "dev", "start": 600, "frames": 150, "why": "t"},
                 {"candidate": cid(3), "source": SRC_C, "in": "40", "sequence": "end", "start": 750, "frames": 150, "why": "t"}]
        curve = [{"at": 0.08, "level": 0.8, "tolerance": 0.15}, {"at": 0.5, "level": 0.2, "tolerance": 0.25, "pause": True},
                 {"at": 0.75, "level": 0.5, "tolerance": 0.15}, {"at": 0.92, "level": 0.45, "tolerance": 0.15}]
        story_id = self.story_doc(900, sequences, order, curve, brief=brief)
        review = self.call("critique", {"story": story_id})
        self.assertEqual((review["findings_total"], review["delivery"]["ok"]), (0, True))

    def test_the_review_page_draws_the_sequence_table_and_the_curve_of_a_stored_story(self):
        sequences = [{"id": "hook", "role": "hook", "start": 0, "end": 60, "min": 30, "preferred": 60, "max": 90, "filled": 60},
                     {"id": "rest", "role": "breathing", "start": 60, "end": 120, "min": 30, "preferred": 60, "max": 90, "filled": 30}]
        curve = [{"at": 0.25, "level": 0.8, "tolerance": 0.15}, {"at": 0.75, "level": 0.2, "tolerance": 0.25, "pause": True}]
        story_id = self.story_doc(120, sequences, [], curve)
        page, _count = report._page(self.ws_obj(), self.bridge, [])
        self.assertIn('id="sec-story"', page)
        self.assertIn('<th scope="row">rest</th><td>breathing</td><td>frame 60 to frame 120</td>', page)
        self.assertIn('aria-labelledby="curve-t"', page)
        self.assertAlmostEqual(report._sample(sorted(curve, key=lambda point: point["at"]), 0.5), 0.5)
        self.assertEqual(self.call("critique", {"story": story_id})["findings_total"], 0)

    def test_a_high_energy_outline_shows_its_structural_findings_with_their_brief_statement(self):
        brief = self.brief([{"name": "main", "aspect": "16:9", "rate": "30/1", "duration_seconds": 45, "tolerance_seconds": 0.5}],
                           statements=[{"text": "Keep it under forty-five seconds", "topic": "duration", "strength": "must", "origin": "quoted"}])
        sequences = [{"id": "hook", "role": "hook", "start": 0, "end": 300, "min": 0, "preferred": 300, "max": 450, "filled": 300},
                     {"id": "dev", "role": "development", "start": 300, "end": 600, "min": 0, "preferred": 300, "max": 450, "filled": 300},
                     {"id": "climax", "role": "climax", "start": 600, "end": 750, "min": 0, "preferred": 150, "max": 225, "filled": 150},
                     {"id": "end", "role": "ending", "start": 750, "end": 900, "min": 0, "preferred": 150, "max": 225, "filled": 150}]
        order = [{"candidate": cid(1), "source": SRC_A, "in": "0", "sequence": "hook", "start": 0, "frames": 300, "why": "t"},
                 {"candidate": cid(2), "source": SRC_A, "in": "20", "sequence": "dev", "start": 300, "frames": 150, "why": "t"},
                 {"candidate": cid(3), "source": SRC_B, "in": "25", "sequence": "dev", "start": 450, "frames": 150, "why": "t"},
                 {"candidate": cid(4), "source": SRC_A, "in": "30", "sequence": "climax", "start": 600, "frames": 150, "why": "t"},
                 {"candidate": cid(5), "source": SRC_A, "in": "35", "sequence": "end", "start": 750, "frames": 150, "why": "t"}]
        curve = [{"at": 0.17, "level": 0.8, "tolerance": 0.15}, {"at": 0.5, "level": 0.6, "tolerance": 0.15}, {"at": 0.75, "level": 1.0, "tolerance": 0.15},
                 {"at": 0.92, "level": 0.45, "tolerance": 0.15}]
        review = self.call("critique", {"story": self.story_doc(900, sequences, order, curve, brief=brief)})
        checks = {item["check"]: item for item in review["findings"]}
        self.assertTrue({"slow_opening", "repetitive_lengths", "source_overuse", "length_contract"} <= set(checks))
        self.assertEqual(checks["length_contract"]["kind"], "contract")
        self.assertEqual(checks["length_contract"]["brief"]["text"], "Keep it under forty-five seconds")
        self.assertEqual(checks["slow_opening"]["range"], {"domain": "timeline", "start": 0, "end": 300})
        self.assertFalse(review["delivery"]["ok"])
        self.assertEqual(checks["slow_opening"]["note"], "artistic, not a delivery failure")

    # Review of fixes found in the second pass (E3, E5, E6, E7)

    def indexed(self, name="interview.mkv", cues=None, clip=False, rate="30000/1001"):
        """A real index entry of a file in a temporary folder: scanned (hashed); with clip, a 6 s FFmpeg clip and its metadata."""
        media = self.root / "Media"
        media.mkdir(exist_ok=True)
        target = media / name
        if clip:
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate={rate}:duration=6", "-c:v", "mpeg4", "-q:v", "6",
                            str(target)], check=True, timeout=120)
        else:
            target.write_bytes(b"synthetic bytes: the index hashes them and never decodes them here")
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.ws), "request": {"roots": [str(media)]}})
        if clip:
            self.bridge.call("cutbridge_index", {"action": "analyze", "workspace": str(self.ws), "request": {"levels": ["metadata"]}})
        source = self.bridge.call("cutbridge_index", {"action": "sources", "workspace": str(self.ws), "request": {}})["sources"][0]["id"]
        if cues:
            self.bridge.call("cutbridge_index", {"action": "transcript", "workspace": str(self.ws), "request": {"source": source, "cues": cues}})
        return source

    def test_an_overlap_longer_than_the_shorter_sequence_is_refused_not_mistimed(self):
        # a is 9 s (270 frames); b is 1 s (30 frames) and overlaps a by 5 s (150 frames). b ends inside a, so the story runs 270 frames,
        # not the 150 asked for. Before the fix the plan reported a match with visible_frames 150.
        reply = self.call("allocate", {"seconds": 5, "rate": "30", "structure": [
            {"id": "a", "role": "hook", "preferred": 9, "min": 9, "max": 9}, {"id": "b", "role": "climax", "preferred": 1, "min": 1, "max": 1, "overlap": 5}]})
        self.assertEqual(reply["status"], "conflict")
        self.assertIn("overlaps the previous one by 150 frames: more than the shorter of the two (30 frames)", reply["reason"])
        self.assertEqual(reply["sequences"], [])

    def test_a_long_story_can_use_every_moment_of_a_small_pool(self):
        # Thirty moments of 1 s (30 frames); twelve sequences of 1 s (30 frames) with minimum 0.5 s (15 frames): one moment each.
        # The pool of eight was shared by every beam state, so the ninth sequence found nothing before the fix.
        moments = [moment(number, [SRC_A, SRC_B][number % 2], number * 2.0, number * 2.0 + 1.0) for number in range(30)]
        structure = [{"id": f"s{number}", "role": "development", "preferred": 1, "min": 0.5, "max": 1} for number in range(12)]
        reply = self.call("arrange", {"selection": self.selection(moments), "seconds": 12, "rate": "30", "structure": structure})
        self.assertEqual(reply["status"], "solved")
        self.assertEqual(len({row["candidate"] for row in reply["order"]}), 12)
        self.assertFalse(reply["search"]["complete"])   # a solution was found; the pool bound means optimality is not claimed

    def test_the_frame_budget_is_exact_at_film_and_ntsc_rates(self):
        # 45 s x 24000/1001 = 1078.92 -> 1079; 45 s x 60000/1001 = 2697.30 -> 2697; 30 s x 24000/1001 = 719.28 -> 719; 30 s x 60000/1001 = 1798.20 -> 1798
        for rate, seconds, frames in (("24000/1001", 45, 1079), ("60000/1001", 45, 2697), ("24000/1001", 30, 719), ("60000/1001", 30, 1798)):
            reply = self.call("allocate", {"seconds": seconds, "rate": rate})
            self.assertEqual(reply["budget"]["frames"], frames, rate)
            self.assertEqual((reply["visible_frames"], reply["matches_target"]), (frames, True), rate)
            self.assertEqual(sum(row["frames"] for row in reply["sequences"]), frames, rate)

    def test_a_short_joke_and_a_trailer_from_the_same_material_show_their_unused_and_unfilled_roles(self):
        # Material: four 2 s moments. M4 is calm and has no readable context (relevance 0, readability 0): it fits breathing only.
        def material():
            return [moment(1, SRC_A, 0, 2), moment(2, SRC_A, 10, 12), moment(3, SRC_B, 20, 22), moment(4, SRC_B, 30, 32, value=0.1, readability=0.0, relevance=0.0)]
        selection = self.selection(material())
        joke = self.call("arrange", {"selection": selection, "seconds": 4, "rate": "30", "structure": [
            {"id": "hook", "role": "hook", "preferred": 2, "min": 2, "max": 2}, {"id": "punchline", "role": "climax", "preferred": 2, "min": 2, "max": 2},
            {"id": "tag", "role": "ending", "preferred": 2, "min": 0, "max": 2, "optional": True}]})
        self.assertEqual((joke["status"], joke["unresolved"]), ("solved", []))
        self.assertEqual(joke["unused_roles"], [{"sequence": "tag", "role": "ending", "why": "optional sequence: no moment chosen"}])
        trailer = self.call("arrange", {"selection": selection, "seconds": 10, "rate": "30", "structure": [
            {"id": "hook", "role": "hook", "preferred": 2, "min": 2, "max": 2}, {"id": "intro", "role": "introduction", "preferred": 2, "min": 0, "max": 2, "optional": True},
            {"id": "dev", "role": "development", "preferred": 2, "min": 2, "max": 2}, {"id": "climax", "role": "climax", "preferred": 2, "min": 2, "max": 2},
            {"id": "rest", "role": "breathing", "preferred": 2, "min": 0, "max": 2, "optional": True}]})
        self.assertEqual(trailer["status"], "partial")
        self.assertEqual([row["sequence"] for row in trailer["unused_roles"]], ["intro"])
        self.assertTrue(any(line.startswith("intro: 60 of its 60 frames") for line in trailer["unresolved"]))
        self.assertIn(cid(4), {row["candidate"] for row in trailer["order"]})   # the calm moment is used for breathing, not dropped

    def test_fill_gives_the_time_a_sequence_cannot_hold_to_the_others_and_says_so(self):
        # 10 s asked as 6 + 4. Calm moments fit breathing only, so the climax holds its one moment, 2 s. The pause can hold 8 s of its four.
        material = [moment(number, SRC_A, number * 10, number * 10 + 2, value=0.1, readability=0.0, relevance=0.0) for number in range(1, 5)] + [moment(5, SRC_B, 30, 32)]
        request = {"selection": self.selection(material), "seconds": 10, "rate": "30", "structure": [
            {"id": "rest", "role": "breathing", "preferred": 6, "min": 2, "max": 8}, {"id": "peak", "role": "climax", "preferred": 4, "min": 1, "max": 5}]}
        self.assertEqual(self.call("arrange", request)["status"], "partial")
        filled = self.call("arrange", {**request, "fill": True})
        self.assertEqual((filled["status"], filled["unresolved"]), ("solved", []))
        self.assertEqual([(row["id"], row["filled"], row["end"] - row["start"]) for row in filled["sequences"]], [("rest", 240, 240), ("peak", 60, 60)])
        self.assertEqual(filled["lengths_changed"], [{"sequence": "rest", "from_frames": 180, "to_frames": 240}, {"sequence": "peak", "from_frames": 120, "to_frames": 60}])
        # A maximum is never passed: with 7 s at most in the pause, one second stays open and is told.
        request["structure"][0]["max"] = 7
        capped = self.call("arrange", {**request, "fill": True})
        self.assertEqual(capped["status"], "partial")
        self.assertLessEqual(capped["sequences"][0]["end"] - capped["sequences"][0]["start"], 210)

    def test_a_rising_trailer_and_a_calm_interview_are_compared_without_treating_silence_as_a_defect(self):
        # Trailer, 90 s = 2700 frames: targets rise 0.2 -> 0.6 at 0.7, a planned pause at 0.8 (level 0.3), 1.0 at 0.95.
        # Measured: 0.25 at 1/9 (target 0.26: within), 0.2 at 0.58 (target 0.53: a dip, not at a pause: a deviation),
        # 0.1 at 0.81 (inside the pause), no intensity at 0.94 (absent, not zero).
        trailer_points = [{"at": 0.0, "level": 0.2, "tolerance": 0.15}, {"at": 0.7, "level": 0.6, "tolerance": 0.15},
                          {"at": 0.8, "level": 0.3, "tolerance": 0.15, "pause": True, "note": "planned pause before the climax"},
                          {"at": 0.95, "level": 1.0, "tolerance": 0.15}]
        sequences = [{"id": "a", "role": "hook", "start": 0, "end": 600}, {"id": "b", "role": "development", "start": 1350, "end": 1800},
                     {"id": "c", "role": "breathing", "start": 2100, "end": 2250}, {"id": "d", "role": "climax", "start": 2400, "end": 2700}]
        order = [{"candidate": cid(1), "source": SRC_A, "in": "0", "sequence": "a", "start": 0, "frames": 600},
                 {"candidate": cid(2), "source": SRC_A, "in": "10", "sequence": "b", "start": 1350, "frames": 450},
                 {"candidate": cid(3), "source": SRC_B, "in": "20", "sequence": "c", "start": 2100, "frames": 150},
                 {"candidate": cid(4), "source": SRC_B, "in": "30", "sequence": "d", "start": 2400, "frames": 300}]
        cands = {cid(1): {"intensity": 0.25}, cid(2): {"intensity": 0.2}, cid(3): {"intensity": 0.1}, cid(4): {"intensity": None}}
        trailer = story._curve(trailer_points, sequences, order, 2700, cands)
        self.assertEqual([(row["candidate"], row["delta"]) for row in trailer["deviations"]], [(cid(2), -0.333)])
        self.assertEqual((trailer["absent"], trailer["pauses"][0]["at"]), (1, 0.8))
        # Calm interview: target 0.3 flat with tolerance 0.15. Silence (0.0) is a proxy outside the target, listed as such, never a defect.
        calm = story._curve([{"at": 0.0, "level": 0.3, "tolerance": 0.15}, {"at": 1.0, "level": 0.3, "tolerance": 0.15}],
                            [{"id": "i", "role": "development", "start": 0, "end": 2700}],
                            [{"candidate": cid(5), "source": SRC_A, "in": "0", "sequence": "i", "start": 0, "frames": 900},
                             {"candidate": cid(6), "source": SRC_A, "in": "30", "sequence": "i", "start": 900, "frames": 900},
                             {"candidate": cid(7), "source": SRC_A, "in": "60", "sequence": "i", "start": 1800, "frames": 900}],
                            2700, {cid(5): {"intensity": 0.0}, cid(6): {"intensity": 0.35}, cid(7): {"intensity": 0.25}})
        self.assertEqual([row["candidate"] for row in calm["deviations"]], [cid(5)])
        self.assertEqual((calm["deviations"][0]["measured"], calm["deviations"][0]["target"]), (0.0, 0.3))

    def test_a_pronoun_that_opens_a_kept_utterance_is_reviewed_when_its_predecessor_is_dropped(self):
        source = self.indexed(cues=[{"start": 0.0, "end": 4.0, "text": "We talked about the bridge."}, {"start": 4.0, "end": 7.0, "text": "It was built in 1932."},
                                    {"start": 10.0, "end": 13.0, "text": "Je vous présente la rivière."}, {"start": 13.0, "end": 16.0, "text": "Elle coule vers le nord."}])
        alone = self.selection([moment(1, source, 4.0, 7.0)])
        reply = self.call("arrange", {"selection": alone, "seconds": 3, "rate": "30", "structure": [{"id": "one", "role": "development", "preferred": 3}]})
        self.assertEqual(reply["status"], "partial")
        self.assertTrue(any(cid(1) in line and "opens with 'it'" in line and "review" in line for line in reply["unresolved"]))
        self.assertEqual([row["candidate"] for row in reply["order"]], [cid(1)])   # reviewed, never removed or moved
        self.assertEqual(reply["search"]["continuity"], {"checked": 1, "no_transcript": 0})
        both = self.selection([moment(2, source, 0.0, 4.0), moment(3, source, 4.0, 7.0)])
        kept = self.call("arrange", {"selection": both, "seconds": 7, "rate": "30", "structure": [{"id": "one", "role": "development", "preferred": 7}]})
        self.assertEqual((kept["status"], kept["unresolved"]), ("solved", []))
        # French, same file: the utterance before "Elle" (10-13 s) is dropped; the kept one opens with a pronoun.
        french = self.call("arrange", {"selection": self.selection([moment(4, source, 13.0, 16.0)]), "seconds": 3, "rate": "30",
                                       "structure": [{"id": "one", "role": "development", "preferred": 3}]})
        self.assertTrue(any(cid(4) in line and "opens with 'elle'" in line for line in french["unresolved"]))

    def test_without_a_transcript_the_continuity_check_says_it_did_not_run(self):
        reply = self.call("arrange", {"selection": self.selection([moment(1, SRC_A, 4.0, 7.0)]), "seconds": 3, "rate": "30",
                                      "structure": [{"id": "one", "role": "development", "preferred": 3}]})
        self.assertEqual((reply["status"], reply["search"]["continuity"]["checked"]), ("solved", 0))
        self.assertIn("no media index", reply["search"]["continuity"]["not_checked"])

    def test_a_minimalist_cut_of_equal_shots_gets_only_low_confidence_artistic_findings(self):
        # Four equal 3 s shots from four sources and a flat curve, no pause: a deliberate choice. Two findings are listed as artistic and low;
        # neither can fail the delivery. This is the known false positive of the critique on a minimalist cut.
        sequences = [{"id": f"s{number}", "role": "development", "start": number * 90, "end": number * 90 + 90, "min": 0, "preferred": 90, "max": 135,
                      "filled": 90} for number in range(4)]
        order = [{"candidate": cid(number + 1), "source": [SRC_A, SRC_B, SRC_C, SRC_A][number], "in": str(number * 10 if number < 3 else 20),
                  "sequence": f"s{number}", "start": number * 90, "frames": 90, "why": "t"} for number in range(4)]
        curve = [{"at": at, "level": 0.3, "tolerance": 0.15} for at in (0.125, 0.375, 0.625, 0.875)]
        review = self.call("critique", {"story": self.story_doc(360, sequences, order, curve)})
        self.assertEqual(sorted(item["check"] for item in review["findings"]), ["flat_progression", "repetitive_lengths"])
        self.assertEqual({item["confidence"] for item in review["findings"]}, {"low"})
        self.assertEqual(review["delivery"], {"ok": True, "failures": []})
        self.assertEqual(review["artistic"], 2)

    def test_a_brief_that_asks_for_a_minimalist_cut_switches_off_the_two_findings_it_contradicts(self):
        sequences = [{"id": f"s{number}", "role": "development", "start": number * 90, "end": number * 90 + 90, "min": 0, "preferred": 90, "max": 135,
                      "filled": 90} for number in range(4)]
        order = [{"candidate": cid(number + 1), "source": [SRC_A, SRC_B, SRC_C, SRC_A][number], "in": str(number * 10 if number < 3 else 20),
                  "sequence": f"s{number}", "start": number * 90, "frames": 90, "why": "t"} for number in range(4)]
        curve = [{"at": at, "level": 0.3, "tolerance": 0.15} for at in (0.125, 0.375, 0.625, 0.875)]
        brief = self.brief([{"name": "main", "aspect": "16:9", "rate": "30/1", "duration_seconds": 12, "tolerance_seconds": 0.5}],
                           statements=[{"text": "A minimalist cut, even lengths", "topic": "pacing", "strength": "should", "origin": "quoted"}])
        review = self.call("critique", {"story": self.story_doc(360, sequences, order, curve, brief=brief)})
        self.assertEqual(review["findings"], [])
        self.assertEqual(review["artistic"], 0)

    def test_a_story_is_stored_only_with_its_brief(self):
        with self.assertRaisesRegex(ToolError, "only with its brief"):
            self.call("store", {"selection": self.selection([moment(1, SRC_A, 0, 2)]), "seconds": 2, "rate": "30"})

    def test_a_shortened_moment_flags_a_payoff_it_no_longer_holds(self):
        # The moment runs 8 to 14 s (core 10 to 12.5 s, payoff to 14 s). Three seconds keep 3 s of its 6 s: the payoff's end is cut, the reply says so.
        # narrative=None: a spoken moment is kept whole, so only an unspoken one can be shortened
        selection = self.selection([moment(5, SRC_A, 8, 14, setup=[8, 10], payoff=[12, 14], narrative=None)])
        reply = self.call("arrange", {"selection": selection, "seconds": 3, "rate": "30", "structure": [{"id": "one", "role": "development", "preferred": 3}]})
        self.assertEqual(reply["status"], "solved", reply.get("reason"))
        self.assertIn("the payoff beyond the core is cut", reply["order"][0]["why"])

    def test_a_window_hint_names_the_order_rule_only_when_it_applies(self):
        seq = {"role": "hook", "lo": 60, "span": 90}
        cands = {"c1": {"fits": {"hook": 1.0}, "missing": {}, "frames": 30, "least": 15}}
        self.assertIn("the order of each source", story._blocked(seq, cands, ["c1"], Fraction(30)))
        self.assertNotIn("the order of each source", story._blocked(seq, cands, ["c1"], Fraction(30), non_linear=True))

    def edit_plan_from_story(self, rate):
        source = self.indexed(clip=True, rate=rate)
        brief = self.brief([{"name": "main", "aspect": "16:9", "rate": "30/1", "duration_seconds": 4, "tolerance_seconds": 0.5}])
        selection = self.selection([moment(1, source, 1.0, 3.0), moment(2, source, 3.0, 5.0)], brief=brief)
        stored = self.call("store", {"brief": brief, "selection": selection, "seconds": 4, "rate": "30", "structure": [
            {"id": "open", "role": "hook", "preferred": 2, "min": 2, "max": 2}, {"id": "core", "role": "development", "preferred": 2, "min": 2, "max": 2}]})
        plan = self.bridge.call("cutbridge_edit_plan", {"action": "store", "workspace": str(self.ws),
                                                        "request": {"story": stored["id"], "title": "Trailer", "width": 320, "height": 180}})
        document = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.ws), "id": plan["id"]})["document"]
        self.assertEqual([(item["in"], item["frames"], item["source"]) for item in document["items"]], [("1", 60, source), ("3", 60, source)])

    @unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe are needed for the source duration")
    def test_a_stored_story_is_accepted_by_the_edit_plan_draft_from_a_real_index(self):
        self.edit_plan_from_story("30000/1001")

    @unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe are needed for the source duration")
    def test_a_30_fps_source_from_the_index_is_accepted_by_the_edit_plan_draft(self):
        # analysis.clock writes an integer rate as "30/1", the N/D form edit_plan's source record needs.
        self.edit_plan_from_story("30/1")


class EffectClockTests(unittest.TestCase):
    """Effect density reads the plan's own clock: plan frames at 50 a second are not story frames at 25 (audit E7)."""

    class Docs:
        def __init__(self, docs):
            self.docs = docs

        def document(self, ident, kind):
            return self.docs[ident], {}

    def test_three_effects_in_one_plan_window_are_one_finding_on_the_story_timeline(self):
        items = [{"id": f"i{n}", "kind": "clip", "track": "v1", "start": start, "frames": 10, "effects": [{"plugin": "Glow"}]}
                 for n, start in enumerate([0, 50, 60])]   # 0 s, 1.0 s and 1.2 s of the plan: one 2 s window
        docs = self.Docs({"s": {"timeline": {"rate": "25/1", "length": 100}, "sequences": [], "order": [], "curve": []},
                          "p": {"timeline": {"rate": "50/1", "length": 200}, "items": items}})
        review = story._critique(docs, {"story": "s", "plan": "p"})
        found = [item for item in review["findings"] if item["check"] == "effect_density"]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["range"]["start"], found[0]["range"]["end"]), (0, 50))   # story frames at 25 a second
        self.assertIn("3 effects", found[0]["rationale"])


def oracle(seqs, cands, constraints):
    """Best total over every assignment of each candidate to one sequence or to none, checked by the same admission rule."""
    before = [(a, b) for kind, a, b in constraints if kind == "before"]
    together = [(a, b) for kind, a, b in constraints if kind == "together"]
    linked = {frozenset((a, b)) for kind, a, b in constraints if kind == "non_linear"}
    excluded = {a for kind, a, _b in constraints if kind == "exclude"}
    free = sorted(cid for cid, cand in cands.items() if cid not in excluded and not cand["rejected"] and not cand["review"])
    choices = [[None] + [i for i, seq in enumerate(seqs) if cands[cid]["fits"][seq["role"]] is not None and cands[cid]["fits"][seq["role"]] >= story.ROLE_FLOOR]
               for cid in free]
    best = None
    for pick in itertools.product(*choices):
        groups = [[] for _ in seqs]
        for cid_, where in zip(free, pick):
            if where is not None:
                groups[where].append(cid_)
        placed, total, valid = {}, 0.0, True
        for index, seq in enumerate(seqs):
            verdict = story._admit(seq, groups[index], placed, cands, before, together, linked)
            if verdict is None:
                valid = False
                break
            total += verdict[0]
            placed.update(dict.fromkeys(verdict[1], index))
        if valid and (best is None or total > best):
            best = total
    return best


if __name__ == "__main__":
    unittest.main()
